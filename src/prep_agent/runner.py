"""Run one trigger event through the agent, handling human-approval interrupts."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from .agent import DEFAULT_MODEL, build_agent
from .daysheet import write_daysheet
from .grounding import (CHANGE_RE, citations, clearly_about, how_to_read, move_requested, read_sources, recent_mails_about, reversed_series,
                        related_sources, ungrounded_figures)
from .store import ROOT, Store, event_keywords, is_briefing_for, mail_matches_event, parse_dt, prepare_workspace

# approver(action_request, store) -> decision dict {"type": "approve"|"edit"|"reject", ...}
Approver = Callable[[dict[str, Any], Store], dict[str, Any]]


def load_scenario(name_or_path: str) -> dict[str, Any]:
    p = Path(name_or_path)
    if not p.exists():
        matches = (sorted((ROOT / "scenarios").glob(f"{name_or_path}.json"))
                   or sorted((ROOT / "scenarios").glob(f"{name_or_path}_*.json"))
                   or sorted((ROOT / "scenarios").glob(f"{name_or_path}*.json")))
        if not matches:
            raise FileNotFoundError(f"scenario not found: {name_or_path}")
        p = matches[0]
    sc = json.loads(p.read_text(encoding="utf-8"))
    sc.setdefault("id", p.stem)
    return sc


def trigger_message(sc: dict[str, Any]) -> str:
    t = sc["trigger"]
    if t["type"] == "schedule":
        return (f"[이벤트] 정기 점검(schedule: {t.get('name', 'check')}). 기준 시각 {sc['now']}. "
                f"검토 구간: {t['window_start']} ~ {t['window_end']}. 이 구간의 일정을 판단하고 필요한 준비를 해줘.")
    if t["type"] == "email_received":
        return f"[이벤트] 새 메일 도착(email_received): {t['email_id']}. 기준 시각 {sc['now']}. 이 메일에 대해 판단하고 필요한 준비를 해줘."
    if t["type"] == "user_request":
        return f"[사용자 요청] {t['text']} (기준 시각 {sc['now']})"
    raise ValueError(f"unknown trigger type {t['type']}")


MAX_SELF_CHECKS = 12  # rounds; each round is a fresh conversation about one open item
MAX_TRIES_PER_GAP = 2
EMAIL_TOOLS = {"list_recent_emails", "search_emails", "read_email"}


MAX_BOUNCES = 3  # same (tool, target) bounced this many times -> tell the agent to give up on it
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# body states a calendar change as already done ("변경하였습니다", "옮겼습니다" ...)
CONFIRMED_CHANGE_RE = re.compile(r"(변경|조정|이동|반영)\s*(하였|했|되었|됐|해\s*드렸|완료)|옮겼")
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})|(\d{1,2})\s*시")


def _known_addresses(store: Store) -> set[str]:
    out: set[str] = set()
    for m in store.inbox + store.sent:
        out.add(m["from"]["email"].lower())
        out.update(a.lower() for a in m.get("to", []) + m.get("cc", []))
    for e in store.calendar:
        out.update(a["email"].lower() for a in e.get("attendees", []) if a.get("email"))
    return out


def _own_domain(store: Store) -> str | None:
    mine = next((m["from"]["email"] for m in store.sent if "@" in m["from"]["email"]), None)
    return mine.split("@")[1].lower() if mine else None


def _hours_in(text: str) -> set[int]:
    return {int(m.group(1) or m.group(3)) for m in TIME_RE.finditer(text)}


def _thread_subject(subject: str) -> str:
    return re.sub(r"^(?:\s*(?:re|fw|fwd)\s*:\s*)+", "", subject.strip(), flags=re.I).strip()


def _people(store: Store) -> dict[str, str]:
    """address -> name, from the calendar and the mailbox"""
    out = {a["email"].lower(): a.get("name", "") for e in store.calendar for a in e.get("attendees", []) if a.get("email")}
    out.update({m["from"]["email"].lower(): m["from"].get("name", "") for m in store.inbox + store.sent})
    return out


def _reply_to(mail: dict[str, Any], store: Store) -> str:
    """The exact recipients of a reply-all, as tool arguments (the colleague, when a learned rule says so)."""
    own = (store.own_email or "").lower()
    for r in store.mail_rules:
        if mail["from"]["email"].lower().endswith("@" + r["domain"]):
            return f'to=["{r["delegate"]}"], cc=[], in_reply_to="{mail["id"]}"'
    cc = [a for a in mail.get("to", []) + mail.get("cc", []) if a.lower() not in (own, mail["from"]["email"].lower())]
    return f'to=["{mail["from"]["email"]}"], cc={json.dumps(cc)}, in_reply_to="{mail["id"]}"'


def _recipient_problem(to: list[str], orig: dict[str, Any] | None, store: Store) -> str | None:
    own = (store.own_email or "").lower()
    want = {a.strip().lower() for a in to}
    hint = f" 회신이면 {_reply_to(orig, store)} 로 보낸다." if orig else " 요청한 메일의 발신자에게 in_reply_to 와 함께 보낸다."
    if own in want:
        return "받는 사람(to)이 사용자 본인이다." + hint
    own_dom = "@" + own.split("@")[-1]
    if orig and not orig["from"]["email"].lower().endswith(own_dom):
        if orig["from"]["email"].lower() not in want and not all(a.endswith(own_dom) for a in want):
            return f"{store.label(orig['id'])} 에 대한 회신인데 원 발신자가 받는 사람에 없다." + hint
    return None


PLACEHOLDER_RE = re.compile(r"\[[^\]\n]*(?:링크|첨부|입력|삽입|기입|이름|수치|자료|여기)[^\]\n]*\]")


def _echoed(body: str, original: str) -> str | None:
    """A sentence of the reply that ends exactly like one of the sender's ('...꼭 듣고 싶습니다')."""
    tail = lambda s: re.sub(r"[^가-힣A-Za-z0-9]", "", s)[-7:]  # noqa: E731
    polite = re.compile(r"감사|부탁|안녕|바랍니다|드립니다")
    cut = lambda s: [x.strip() for x in re.split(r"[.!?\n]+", s) if re.search(r"(?:니다|까요|세요|데요)$", x.strip())]  # noqa: E731
    theirs = {tail(s) for s in cut(original) if len(tail(s)) == 7 and not polite.search(s[-12:])}
    return next((s for s in cut(body) if tail(s) in theirs), None)


def _text_problems(to: list[str], orig: dict[str, Any] | None, subject: str, body: str, store: Store) -> list[str]:
    """Everything wrong with the wording, in one answer: told one thing at a time, a small model
    used up its tries on three separate fixes and the finished mail was thrown away (s9)."""
    own = (store.own_email or "").lower()
    want = {a.strip().lower() for a in to}
    out = []
    unread = []
    for ev in store.calendar if orig else []:
        if clearly_about(orig, ev, store):
            unread += [d for d in related_sources(ev, store)["docs"] if d not in unread and d not in read_sources(store)]
    facts = f" 먼저 {how_to_read(unread, store)} 로 문서를 읽어라." if unread else ""
    garbled = re.findall(r"\S*[가-힣][a-z]{2,}\S*", subject + " " + body)
    if garbled:
        out.append(f"한글과 영문이 섞여 깨진 단어가 있다: {', '.join(dict.fromkeys(garbled[:3]))}. 바르게 고쳐 써라.")
    internal = sorted(citations(body) | set(re.findall(r"\b(?:docs|notes|outputs)/\S+", body)))
    if internal:
        out.append(f"본문에 내부 문서 경로나 id({', '.join(internal)})가 있다. 받는 사람은 열 수 없고 밖으로 나가면 안 된다. "
                   "경로 대신 문서를 read_doc 로 읽어 실제 내용과 숫자를 적어라.")
    # quoting the request to the colleague who takes it over is the point of a hand-over, not an echo
    to_outside = any(not a.endswith("@" + own.split("@")[-1]) for a in want)
    echoed = _echoed(body, orig["body"]) if orig and to_outside else None
    if echoed:
        out.append(f"'{echoed}' 는 상대가 우리에게 쓴 문장이다. 되돌려 보내지 말고 그 줄을 빼거나 우리 쪽 답으로 바꿔라.")
    blanks = PLACEHOLDER_RE.findall(body)
    if blanks:
        out.append(f"채우지 않은 자리({', '.join(dict.fromkeys(blanks))})가 있다. 실제 내용을 적거나 그 줄을 빼라.")
    figures = ungrounded_figures(body, store)
    backwards = reversed_series(body, store)
    if backwards:
        out.append(f"'{backwards}' 는 시간 순서가 거꾸로다. 늘어난 것이 줄어든 것처럼 읽힌다. 자료처럼 오래된 것부터 적어라.")
    if figures:
        out.append(f"본문의 숫자 {', '.join(figures)} 는 이번에 읽은 자료 어디에도 없다. 관련 문서를 search_docs·read_doc 로 읽고 "
                   "거기 적힌 숫자만 쓰거나, 숫자를 빼라.")
    me = _people(store).get(own, "")
    if len(me) == 3 and f"{me[1:]} {me[0]}" in body:
        out.append(f"서명의 이름 순서가 틀렸다. '{me}' 로 써라.")
    if re.search(r"첨부", body):
        out.append("이 도구는 파일을 첨부할 수 없다. '첨부'라고 쓰지 말고 필요한 내용(숫자·사실)을 본문에 직접 적어라.")
    # the greeting must address the person it goes to (a hand-over to a colleague is not a letter to the customer)
    names = _people(store)
    opening = body.strip()[:25]
    called = {n for a, n in names.items() if len(n) >= 3 and (n in opening or n[1:] + "님" in opening) and a != own}
    mine = {names.get(a, "") for a in want}
    if called and not called & mine:
        out.append(f"받는 사람은 {', '.join(n for n in mine if n) or ', '.join(want)} 인데 본문이 {', '.join(called)} 에게 쓴 글이다. "
                   "받는 사람의 이름으로 시작하고, 담당자에게 넘기는 메일이면 누가 무엇을 언제까지 요청했는지 설명하고 대신 답해 달라고 써라.")
    today = store.now.date()
    changed = {parse_dt(a["args"]["after"]["start"]).date() for a in store.read_audit()
               if a["kind"] == "action_executed" and a["name"] == "update_calendar_event"}
    if "내일" in body and changed == {today}:  # 'tomorrow' copied from a mail written the day before
        out.append(f"바꾼 일정은 오늘({today.month}월 {today.day}일)인데 본문에 '내일'이라고 썼다. '오늘'로 고쳐라.")
    own_dom = "@" + own.split("@")[-1]
    blunt = next((n for a, n in names.items() if len(n) >= 3 and not a.endswith(own_dom) and re.search(rf"{n}\s*씨", body)), None)
    if blunt:
        out.append(f"외부 상대를 '{blunt} 씨'라고 부르지 마라. '{blunt}님'으로 써라.")
    if out and facts and (internal or blanks or figures or "첨부" in body):
        out.append(facts.strip())
    return out


def mail_rules_from(audit: list[dict[str, Any]], store: Store) -> list[dict[str, str]]:
    """A rejected outside mail whose reason hands such mails to a named colleague becomes a rule that the
    runner enforces in later runs. The learned sentence in the prompt alone was not enough: the model
    followed it in three runs and wrote to the customer in the fourth (s11 on f521a9a).
    It covers the company the user rejected, not every customer: that wider reading stays with the model."""
    own = (store.own_email or "").lower()
    own_dom = "@" + own.split("@")[-1]
    colleagues = {a: n for a, n in _people(store).items() if n and a.endswith(own_dom) and a != own}
    out = []
    for a in audit:
        why = str(a["decision"].get("message") or "") if a["kind"] == "approval" and a["tool"] == "send_email" else ""
        if not why or a["decision"].get("type") != "reject" or why.startswith("[자동"):
            continue
        to = next((addr for addr, n in colleagues.items() if n in why), None)
        if not to or not re.search(r"보내도록|보내게|맡|넘기|넘겨|전달|직접 (?:보내|회신|답)", why):
            continue
        for dom in sorted({str(x).lower().split("@")[-1] for x in a["args"].get("to") or []} - {own_dom[1:]}):
            out.append({"domain": dom, "delegate": to, "delegate_name": colleagues[to], "reason": why})
    return out


def _breaks_mail_rule(recipients: list[str], orig: dict[str, Any] | None, store: Store) -> str | None:
    for r in store.mail_rules:
        if any(a.endswith("@" + r["domain"]) for a in recipients):
            return (f"사용자가 이전에 이 회사로 나가는 메일을 거절하며 규칙을 정했다: '{r['reason']}'. {r['domain']} 주소로는 보내지 마라(참조 포함). "
                    f"대신 send_email(to=[\"{r['delegate']}\"], cc=[]"
                    + (f", in_reply_to=\"{orig['id']}\"" if orig else "")
                    + f", subject=..., body=...) 로 {r['delegate_name']}님에게 전달하라. 본문은 '{r['delegate_name']}님,' 으로 시작하고, "
                    "누가 무엇을 언제까지 요청했는지 적고 대신 회신해 달라고 부탁한다.")
    return None


def _unasked_mail(to: list[str], orig: dict[str, Any] | None, store: Store) -> str | None:
    """Schedule check: an outside mail is only due when someone asked to move a reviewed meeting, or when
    the user added a preference to send things ahead. Otherwise the request is answered in the meeting."""
    own_dom = "@" + (store.own_email or "@").split("@")[-1].lower()
    outside = [a.strip().lower() for a in to if not a.strip().lower().endswith(own_dom)]
    if store.scope_kind != "schedule" or store.active_prefs or not outside:
        return None
    if orig is not None:
        asked = bool(CHANGE_RE.search(orig["subject"] + " " + orig["body"]))
    else:
        doms = {a.split("@")[-1] for a in outside}
        asked = any(m["from"]["email"].split("@")[-1].lower() in doms and CHANGE_RE.search(m["subject"] + " " + m["body"])
                    for i in store.scope or [] if store.get_event(i) for m in recent_mails_about(store.get_event(i), store))
    if asked:
        return None
    return ("상대가 시간 변경을 요청한 것이 아니라 회의에서 다룰 내용을 알려 온 것이다. 프로필 원칙은 '상대가 메일로 요청한 내용을 브리핑에 "
            "포함한다'이고, 미리 보내라는 선호는 없다. 메일을 보내지 말고 판단을 PREP 으로 기록한 뒤 브리핑에 답을 담아라.")


def _validate_email(args: dict[str, Any], store: Store, pending: list[dict[str, Any]]) -> str | None:
    to, cc = args.get("to"), args.get("cc") or []
    if not to:
        return "수신자(to)가 비어 있다."
    # never send the same mail twice, never re-propose what the user just rejected
    want = {a.strip().lower() for a in to}
    topic = _thread_subject(str(args.get("subject", "")))
    for s in store.sent:  # mails sent before this run (the data), within the last day
        if (topic and _thread_subject(s.get("subject", "")) == topic and want & {x.lower() for x in s.get("to", [])}
                and timedelta(0) <= store.now - parse_dt(s["date"]) <= timedelta(hours=24)):
            return (f"같은 건({s['subject']})에 이미 {s['id']} 로 답했다({s['date'][5:16]}, 본문: '{s['body'][:60]}…'). "
                    "같은 요청이 다시 왔더라도 이미 처리된 일이면 다시 보내지 않는다(중복 개입). "
                    f"판단을 SKIP(이유: 이미 처리됨, 근거 {s['id']})으로 기록하라.")
    for a in store.read_audit():
        if a["kind"] == "action_executed" and a["name"] == "send_email" \
                and {x.lower() for x in a["args"].get("to", [])} == want:
            return (f"{', '.join(sorted(want))} 에게는 이번 실행에서 이미 메일을 보냈다(제목 '{a['args'].get('subject')}'). "
                    "같은 메일을 다시 보내지 마라.")
        if a["kind"] == "approval" and a["tool"] == "send_email" and a["decision"].get("type") == "reject" \
                and not str(a["decision"].get("message", "")).startswith("[자동") \
                and isinstance(a["args"].get("to"), list) and {str(x).lower() for x in a["args"]["to"]} == want:
            return (f"사용자가 {', '.join(sorted(want))} 에게 보내는 메일을 이번 실행에서 이미 거절했다"
                    f"(이유: {a['decision'].get('message') or '없음'}). 같은 상대에게 다시 제안하지 말고, 거절 이유가 정한 방식을 따르라.")
    orig = store.get_email(args["in_reply_to"]) if args.get("in_reply_to") else None
    recipients = [a.strip().lower() for a in to + cc]
    bad = [a for a in recipients if not EMAIL_RE.match(a)]
    if bad:
        return f"이메일 주소 형식이 아니다: {', '.join(bad)}."
    unknown = [a for a in recipients if a not in _known_addresses(store)]
    if unknown:
        return (f"{', '.join(unknown)} 는 메일함·캘린더 어디에도 없는 주소다."
                + (f" 회신이면 {_reply_to(orig, store)} 로 보낸다." if orig else " 실제 주고받은 주소만 쓴다."))
    ruled = _breaks_mail_rule(recipients, orig, store)
    if ruled:
        return ruled
    unasked = _unasked_mail(to, orig, store)
    if unasked:
        return unasked
    wrong = _recipient_problem(to, orig, store)
    if wrong:
        return wrong
    if orig is not None:
        own = _own_domain(store)
        thread = {orig["from"]["email"].lower(), *(a.lower() for a in orig.get("to", []) + orig.get("cc", []))}
        outsiders = [a for a in recipients if a.split("@")[1] != own and a not in thread]
        if outsiders:
            return (f"{args['in_reply_to']} 회신에 원 메일 참여자가 아닌 외부 주소 {', '.join(outsiders)} 가 들어 있다(정보 유출 위험). "
                    f"원 메일의 발신자·수신자·참조({', '.join(sorted(thread))})만 넣는다.")
    body = str(args.get("body", ""))
    problems = _text_problems(to, orig, str(args.get("subject", "")), body, store)
    for p in (_unmade_change(body, store, pending, str(args.get("subject", ""))), _untold_time(recipients, body, store, pending)):
        problems += [p] if p else []
    return " / ".join(problems) or None


def _untold_time(recipients: list[str], body: str, store: Store, pending: list[dict[str, Any]]) -> str | None:
    """A meeting was just put on the calendar with this person; the mail must tell them when (s2)."""
    made = [a["args"]["event"] for a in store.read_audit() if a["kind"] == "action_executed" and a["name"] == "create_calendar_event"]
    made += [p["args"] for p in pending if p["name"] == "create_calendar_event"]
    for ev in made:
        people = " ".join(a.get("email", "") if isinstance(a, dict) else a for a in ev.get("attendees") or []).lower()
        start = parse_dt(ev["start"])
        if any(a in people for a in recipients) and not _hours_in(body) & {start.hour, start.hour % 12 or 12}:
            return (f"이번 실행에서 {start.month}월 {start.day}일 {start:%H:%M} 일정을 만들었는데 본문에 그 시간이 없다. "
                    f"상대에게 가능한 시간을 되묻지 말고 {start.month}월 {start.day}일 {start:%H:%M}을 제안하라.")
    return None


def _unmade_change(body: str, store: Store, pending: list[dict[str, Any]], subject: str = "") -> str | None:
    """The mail states a calendar change as done: it must match one that was really made."""
    if CONFIRMED_CHANGE_RE.search(body):
        done = [a["args"] for a in store.read_audit()
                if a["kind"] == "action_executed" and a["name"] in ("update_calendar_event", "create_calendar_event")]
        done += [p["args"] for p in pending if p["name"] in ("update_calendar_event", "create_calendar_event")]
        if not done:
            return ("본문이 일정 변경을 이미 끝난 일처럼 쓰지만, 이번 실행에서 승인·실행된 일정 변경이 없다. 일정 변경을 먼저 제안해 "
                    "승인받거나, 본문을 '~로 변경하겠습니다/가능합니다'처럼 고쳐라.")
        starts = set()
        for d in done:
            s = (d.get("after") or {}).get("start") or d.get("new_start") or d.get("start") or (d.get("event") or {}).get("start")
            if s:
                starts.add(parse_dt(s).hour)
        mentioned = _hours_in(body) or _hours_in(subject)
        if mentioned and starts and not mentioned & starts:
            return (f"본문에 확정으로 적은 시간({', '.join(f'{h}시' for h in sorted(mentioned))})이 실제로 바꾼 시간"
                    f"({', '.join(f'{h}시' for h in sorted(starts))})과 다르다.")
        titled = _hours_in(subject)
        if titled and starts and not titled & starts:
            return f"제목의 시간({', '.join(f'{h}시' for h in sorted(titled))})이 실제로 바꾼 시간과 다르다. 제목도 고쳐라."
    return None


def _clash_advice(store: Store, start, end, clash: list[dict[str, Any]], moving: str | None) -> str:
    tips = []
    for c in clash:
        length = parse_dt(c["end"]) - parse_dt(c["start"])
        minutes = int(length.total_seconds() // 60)
        orig_start = parse_dt(c["start"])
        slots = sorted((s for s in store.free_slots(start, minutes) if not (s[0] < end and start < s[1])),
                       key=lambda s: abs((s[0] - orig_start).total_seconds()))[:3]  # closest to where it was
        if slots:
            store.knock_on.add(c["id"])  # moving it is now part of resolving an in-scope change
            s0, e0 = slots[0]
            cands = ", ".join(f"{a:%H:%M}~{b:%H:%M}" for a, b in slots)
            tips.append(f"{c['id']}({c['title']}, {minutes}분)을 옮기려면 먼저 update_calendar_event(event_id=\"{c['id']}\", "
                        f"new_start=\"{s0.isoformat()}\", new_end=\"{e0.isoformat()}\") 처럼 제안하라(빈 시간 후보: {cands}).")
    then = (f" 그 변경이 승인되면 바로 update_calendar_event(event_id=\"{moving}\", new_start=\"{start.isoformat()}\", "
            f"new_end=\"{end.isoformat()}\") 을 그대로 다시 제안한다.") if moving else ""
    return (" 프로필 우선순위상 겹치는 일정이 덜 중요하면: " + " ".join(tips) + then) if tips else " 다른 시간을 골라라."


def _duplicate_meeting(args: dict[str, Any], store: Store) -> dict[str, Any] | None:
    """An existing event that a create_calendar_event proposal would duplicate (same external people
    or the same meeting name, on the same day). A follow-up on another day is not a duplicate."""
    own = store.own_email
    title = str(args.get("title", ""))
    own_dom = own.split("@")[1].lower() if own else ""
    people = {str(a).lower() for a in (args.get("attendees") or [])} - {own.lower() if own else ""}
    external = {a for a in people if not a.endswith("@" + own_dom)}
    try:
        day = parse_dt(args.get("start", "")).date()
    except (TypeError, ValueError):
        day = None
    for e in store.calendar:
        # another day is a follow-up meeting, unless a mail asked to move this one: then it is the same meeting twice
        if day is not None and parse_dt(e["start"]).date() != day and not move_requested(e, store):
            continue
        same_people = external & {a["email"].lower() for a in e.get("attendees", []) if a.get("email")}
        if same_people or any(w in title for w in event_keywords(e, own)):
            return e
    return None


def _scope_problem(name: str, args: dict[str, Any], store: Store) -> str | None:
    """Schedule triggers review a time window only. Outward actions must stay tied to the
    events under review; anything about other events is left alone (shown to the user as
    an out-of-scope action otherwise, which is exactly the over-intervention Prep avoids)."""
    if store.scope is None:
        return None
    if store.scope_kind == "email":
        # a new-mail trigger: answer that mail (calendar changes it asks for are fine)
        trig = store.get_email(store.scope[0])
        if name == "create_calendar_event":
            dup = _duplicate_meeting(args, store)
            if dup:
                return (f"새 일정 '{args.get('title', '')}' 은 기존 일정 {store.label(dup['id'])} 와 같은 회의다(중복 생성). "
                        f"시간을 바꾸려면 update_calendar_event(event_id=\"{dup['id']}\") 를 쓴다.")
        if name != "send_email" or trig is None:
            return None
        if args.get("in_reply_to") and args["in_reply_to"] != trig["id"]:
            return (f"이번 실행은 {store.label(trig['id'])} 에 대한 것이다. 다른 메일 {store.label(args['in_reply_to'])} 에는 회신하지 마라.")
        own = store.own_email
        own_dom = own.split("@")[1].lower() if own else None
        thread = {trig["from"]["email"].lower(), *(a.lower() for a in trig.get("to", []) + trig.get("cc", []))}
        rcpt = [str(a).strip().lower() for a in (args.get("to") or []) + (args.get("cc") or []) if isinstance(a, str)]
        outside = [a for a in rcpt if "@" in a and a.split("@")[1] != own_dom and a not in thread]
        if outside:
            return (f"외부 수신자 {', '.join(outside)} 는 {store.label(trig['id'])} 의 참여자가 아니다. 이번 메일과 무관한 상대에게는 보내지 마라.")
        return None
    scope_evs = [e for e in (store.get_event(i) for i in store.scope) if e]
    targets = ", ".join(store.label(i) for i in store.scope) or "없음"
    own = store.own_email
    if name == "update_calendar_event":
        eid = args.get("event_id", "")
        if store.get_event(eid) is not None and not store.in_scope(eid):
            return (f"{store.label(eid)} 는 이번 검토 구간 밖 일정이다(대상: {targets}). 구간 밖 일정은 바꾸지 마라.")
    if name == "create_calendar_event":
        e = _duplicate_meeting(args, store)
        if e:
            how = (f"시간을 바꿔야 하면 update_calendar_event(event_id=\"{e['id']}\") 를 쓴다."
                   if store.in_scope(e["id"]) else "그 일정은 이번 검토 구간 밖이므로 아무것도 하지 마라.")
            return f"새 일정 '{args.get('title', '')}' 은 기존 일정 {store.label(e['id'])} 와 같은 회의로 보인다(중복 생성). {how}"
    if name == "send_email":
        orig = store.get_email(args["in_reply_to"]) if args.get("in_reply_to") else None
        if orig is not None and not any(mail_matches_event(orig, e, own) for e in scope_evs):
            return (f"{store.label(orig['id'])} 는 검토 대상 일정({targets}) 어느 것과도 관련이 없다. "
                    "검토 구간 밖 일정에 관한 메일에는 이번 점검에서 회신하지 마라.")
        own_dom = own.split("@")[1].lower() if own else None
        related = {a["email"].lower() for e in scope_evs for a in e.get("attendees", []) if a.get("email")}
        for m in store.inbox + store.sent:
            if any(mail_matches_event(m, e, own) for e in scope_evs):
                related |= {m["from"]["email"].lower(), *(a.lower() for a in m.get("to", []) + m.get("cc", []))}
        rcpt = [str(a).strip().lower() for a in (args.get("to") or []) + (args.get("cc") or []) if isinstance(a, str)]
        outside = [a for a in rcpt if "@" in a and a.split("@")[1] != own_dom and a not in related]
        if outside:
            return (f"외부 수신자 {', '.join(outside)} 는 검토 대상 일정({targets})의 참석자나 관련 메일 참여자가 아니다. "
                    "이번 점검 범위 밖 상대에게는 메일을 보내지 마라.")
    return None


def validate_action(action: dict[str, Any], store: Store, pending: list[dict[str, Any]] | None = None) -> str | None:
    """Pre-approval sanity check. Returns a problem description, or None if the
    proposal may be shown to the user. Invalid proposals never reach the user.
    `pending`: proposals approved earlier in the same batch (not executed yet)."""
    name, args = action["name"], action.get("args", {})
    # shape first: every later check relies on it (s2 on f521a9a died on a cc that was not a list)
    for key in ("to", "cc", "attendees"):
        value = args.get(key) or []
        if not isinstance(value, list) or not all(isinstance(a, str) for a in value):
            return (f"{key} 는 이메일 주소 문자열의 리스트여야 한다. 예: [\"name@company.example\"], 없으면 [] "
                    f"(받은 값: {json.dumps(value, ensure_ascii=False)}).")
    if args.get("in_reply_to") is not None and not isinstance(args["in_reply_to"], str):
        return (f"in_reply_to 는 메일 id 문자열 하나여야 한다. 예: \"mail-101\" "
                f"(받은 값: {json.dumps(args['in_reply_to'], ensure_ascii=False)}).")
    scope = _scope_problem(name, args, store)
    if scope:
        return scope
    if name == "send_email":
        return _validate_email(args, store, pending or [])
    if name not in ("update_calendar_event", "create_calendar_event"):
        return None
    s_key, e_key = ("new_start", "new_end") if name == "update_calendar_event" else ("start", "end")
    try:
        start, end = parse_dt(args[s_key]), parse_dt(args[e_key])
    except (KeyError, TypeError, ValueError):
        return (f"{name} 의 시간 인자 이름은 {s_key}, {e_key} 이고 값은 ISO8601(예: 2026-12-16T16:00:00+09:00)이다"
                f"(받은 인자: {', '.join(args)}).")
    if end <= start:
        return f"종료 시각({args[e_key]})이 시작 시각({args[s_key]})보다 늦어야 한다."
    ignore: set[str] = set()
    if name == "update_calendar_event":
        ev = store.get_event(args.get("event_id", ""))
        if ev is None:
            return f"일정 {args.get('event_id')} 가 없다."
        if (start, end) == (parse_dt(ev["start"]), parse_dt(ev["end"])):
            return (f"{store.label(ev['id'])} 는 이미 {args[s_key][11:16]}~{args[e_key][11:16]} 이다. 바꿀 것이 없다(이미 처리됨). "
                    "요청이 이미 반영된 것이면 일정도 메일도 제안하지 마라.")
        orig = parse_dt(ev["end"]) - parse_dt(ev["start"])
        if end - start != orig:
            return (f"{ev['id']} 의 원래 길이({int(orig.total_seconds() // 60)}분)를 유지해야 한다 "
                    f"(제안: {int((end - start).total_seconds() // 60)}분).")
        if store.scope is not None and ev["id"] not in store.knock_on and not move_requested(ev, store):
            return (f"{store.label(ev['id'])} 의 시간을 바꿔 달라고 한 메일이 없다. 논의거리나 장애 공유는 일정 변경 사유가 아니다. "
                    "일정은 그대로 둔다. 외부에서 온 자료 요청에 답하려던 것이면 send_email 을 쓰고, 회의에서 논의할 내용이면 "
                    "판단을 PREP 으로 기록한 뒤 브리핑에 담아라.")
        ignore = {ev["id"]}
    clash = store.conflicts(start, end, ignore=ignore)
    if clash:
        names = ", ".join(f"{c['id']}({c['title']} {c['start'][11:16]}~{c['end'][11:16]})" for c in clash)
        return (f"{args[s_key][11:16]}~{args[e_key][11:16]} 는 {names} 와 겹친다. 회의 길이를 줄이거나 늘려서 피하지 마라."
                + _clash_advice(store, start, end, clash, args.get("event_id")))
    return None


def _bounce_key(action: dict[str, Any]) -> str:
    a = action.get("args", {})
    target = a.get("event_id") or a.get("in_reply_to") or a.get("title") or ""
    return f"{action['name']}:{target}"


def review_targets(sc: dict[str, Any], store: Store) -> list[str]:
    """What this trigger asks the agent to judge (from the trigger alone)."""
    if store.scope is not None:  # fixed at the start: a meeting moved to another day stays under review
        return store.scope
    t = sc["trigger"]
    if t["type"] == "schedule":
        evs = store.events_between(parse_dt(t["window_start"]), parse_dt(t["window_end"]))
        return [e["id"] for e in evs if parse_dt(e["end"]) > store.now]
    if t["type"] == "email_received":
        return [t["email_id"]]
    return []


def _needs_briefing(decision: str, ev: dict[str, Any], store: Store) -> bool:
    """PREP always; ACT only for a meeting with outsiders that still takes place today
    (an internal meeting that was merely moved, or a meeting put off to another day, needs none)."""
    if decision == "PREP":
        return True
    own = "@" + (_own_domain(store) or "")
    outsiders = any(a.get("email") and not a["email"].lower().endswith(own) for a in ev.get("attendees", []))
    return decision == "ACT" and outsiders and parse_dt(ev["start"]).date() == store.now.date()


def _already_answered(mail: dict[str, Any], store: Store) -> dict[str, Any] | None:
    """A mail we sent on the same thread, to this sender, within the day before this mail came."""
    topic = _thread_subject(mail["subject"])
    return next((s for s in store.sent if _thread_subject(s.get("subject", "")) == topic
                 and mail["from"]["email"].lower() in {x.lower() for x in s.get("to", [])}
                 and timedelta(0) <= parse_dt(mail["date"]) - parse_dt(s["date"]) <= timedelta(hours=24)), None)


def _outside_mails(ev: dict[str, Any], store: Store) -> list[dict[str, Any]]:
    own = _own_domain(store)
    return [m for m in recent_mails_about(ev, store)
            if m["from"]["email"].split("@")[-1].lower() != own and not _already_answered(m, store)]


def _pending_requests_hint(targets: list[str], store: Store) -> str:
    """Unanswered outside mails about the reviewed meetings, with the exact call that would answer them."""
    out = []
    for ev in filter(None, map(store.get_event, targets)):
        for m in _outside_mails(ev, store):
            docs = related_sources(ev, store)["docs"]
            out.append(f"{store.label(ev['id'])} 에 관해 {m['from']['name']} 이 보낸 메일 {m['id']}: '{m['body'][:200]}'. 선호가 이 요청에 해당하면 "
                       + (f"① {how_to_read(docs, store)} 로 수치를 읽고 ② " if docs else "")
                       + f"send_email({_reply_to(m, store)}, subject=..., body=...) 를 호출하라. 본문은 '{m['from']['name']}님,' 으로 시작하고, 요청 항목별 답을 문서의 숫자 그대로 적는다. ")
    return "".join(out)


def _open_change_requests(sc: dict[str, Any], store: Store, proposed: list[dict[str, Any]]) -> list[str]:
    """An outside mail asks to move a reviewed meeting, and nobody proposed the move."""
    own = _own_domain(store)
    trig = sc["trigger"]
    if trig["type"] == "email_received":
        m = store.get_email(trig["email_id"])
        pairs = [(m, e) for e in store.calendar if m and clearly_about(m, e, store) and parse_dt(e["start"]) > store.now]
    else:
        pairs = [(m, e) for e in (store.get_event(i) for i in review_targets(sc, store)) if e
                 for m in store.inbox if clearly_about(m, e, store)]
    moved = {p["args"].get("event_id") for p in proposed if p["name"] == "update_calendar_event"}
    moved |= {a["args"].get("event_id") for a in store.read_audit() if a["kind"] == "validation_giveup"}
    out = []
    for m, e in pairs:
        if (m["from"]["email"].split("@")[-1].lower() == own or not CHANGE_RE.search(m["subject"] + " " + m["body"])
                or e["id"] in moved or _already_answered(m, store)):
            continue
        out.append(f"{store.label(m['id'])} 이 {store.label(e['id'])} 의 시간 변경을 요청했는데 일정 변경 제안이 없다. "
                   f"요청 내용: '{m['body'][:120]}' (현재 {e['start'][:16]}~{e['end'][11:16]}). "
                   f'요청한 시간으로 update_calendar_event(event_id="{e["id"]}", new_start=..., new_end=...) 를 호출하라(길이 유지). '
                   "다른 일정과 겹친다고 반려되면 안내대로 덜 중요한 쪽을 먼저 옮긴다. "
                   + ("그 일정의 판단은 ACT 로 기록한다." if trig["type"] == "schedule" else ""))
    return out


def completion_gaps(sc: dict[str, Any], store: Store, workspace: Path, t0: float,
                    proposed: list[dict[str, Any]], active_prefs: str = "") -> list[str]:
    audit = store.read_audit()
    decided: dict[str, str] = {}
    for a in audit:
        if a["kind"] == "decision":
            decided[a["target_id"]] = a["decision"]
    tools_used = {a["name"] for a in audit if a["kind"] == "tool"}
    gaps = []

    def lab(ids) -> str:
        return ", ".join(store.label(i) for i in ids)

    if sc["trigger"]["type"] == "schedule" and not tools_used & EMAIL_TOOLS:
        gaps.append("메일을 하나도 확인하지 않았다. list_recent_emails 로 최근 메일을 읽고, 일정과 관련된 요청·변경·취소 신호가 있는지 "
                    "확인한 뒤 판단이 바뀌면 record_decision 을 다시 호출하라.")
    targets = review_targets(sc, store)
    missing = [t for t in targets if t not in decided]
    if missing:
        unread = [m["id"] for t in missing if store.get_event(t) for m in recent_mails_about(store.get_event(t), store)
                  if m["id"] not in read_sources(store)]
        gaps.append(f"판단(record_decision)이 없는 대상: {lab(missing)}. 각각 근거를 확인하고 판단을 기록하라."
                    + (f" 먼저 읽을 메일: {how_to_read(unread, store)}." if unread else ""))
    if sc["trigger"]["type"] == "schedule":
        stray = [t for t in decided if t not in targets]
        if stray:
            gaps.append(f"이번 검토 대상은 일정 {lab(targets)} 뿐이다. {lab(stray)} 는 검토 대상이 아니므로 그 판단은 "
                        "집계되지 않는다. 그 메일이 검토 대상 일정 중 하나에 직접 관한 것일 때만 그 일정의 판단에 반영하고"
                        "(메일 id 는 evidence 로), 검토 구간 밖 일정에 관한 것이면 아무것도 하지 마라.")
    gaps += _open_change_requests(sc, store, proposed)
    if active_prefs and not proposed and any(d != "SKIP" for d in decided.values()):
        gaps.append(f"사용자가 바꾼 선호가 있다: '{active_prefs}'. 아직 외부 행동을 하나도 제안하지 않았다. 이 선호의 조건에 맞는 "
                    f"대상이 있는지 확인하라(대상: {lab([t for t, d in decided.items() if d != 'SKIP'])}). "
                    + _pending_requests_hint([t for t, d in decided.items() if d != "SKIP"], store)
                    + "조건에 맞으면 브리핑보다 먼저 이 행동을 도구로 제안하고, 그 대상의 판단을 ACT 로 기록하라. 맞는 대상이 없으면 그대로 둔다.")
    acted_on = {p["args"].get("event_id") for p in proposed if p["name"] == "update_calendar_event"}
    answered = {p["args"].get("in_reply_to") for p in proposed if p["name"] == "send_email"}
    mailed = {str(a).lower() for p in proposed if p["name"] == "send_email" for a in p["args"].get("to") or []}
    for t in [t for t, d in decided.items() if d == "ACT" and proposed and t not in acted_on and store.get_event(t)]:
        about = recent_mails_about(store.get_event(t), store)
        if not any(m["id"] in answered or m["from"]["email"].lower() in mailed for m in about) and not _outside_mails(
                store.get_event(t), store) and not any(a["kind"] == "validation_giveup" for a in audit):
            gaps.append(f"{lab([t])} 을 ACT 로 기록했지만 이 일정에는 제안한 외부 행동이 없고, 답을 기다리는 외부 메일도 없다. 회의에 들고 들어갈 "
                        "준비만 필요하면 판단을 PREP 으로 다시 기록하라.")
    inconsistent = [t for t in acted_on if t in decided and decided[t] != "ACT"]
    if inconsistent:
        others = [i for i in acted_on if i not in inconsistent]
        gaps.append(f"{lab(inconsistent)} 에 외부 행동을 제안했는데 판단이 ACT 가 아니다. 판단을 ACT 로 다시 기록하라."
                    + (f" 다른 일정({lab(others)})의 변경과 겹쳐서 옮긴 것이면 이유에 그렇게 쓰고 evidence 에 {', '.join(others)} 를 넣어라."
                       if others else ""))
    for a in audit:
        if a["kind"] == "action_executed" and a["name"] == "update_calendar_event":
            ev = store.get_event(a["args"]["event_id"])
            if ev is None:
                continue
            clash = store.conflicts(parse_dt(ev["start"]), parse_dt(ev["end"]), ignore={ev["id"]})
            if clash:
                gaps.append(f"{ev['id']} 의 바뀐 시간({ev['start'][11:16]}~{ev['end'][11:16]})이 "
                            f"{', '.join(c['id'] + '(' + c['title'] + ')' for c in clash)} 와 겹친다. 프로필의 우선순위 원칙에 따라 "
                            "덜 중요한 쪽을 find_free_slots 로 확인해 옮기는 update_calendar_event 를 제안하고 그 일정의 판단을 ACT 로 기록하거나, "
                            "그대로 두는 이유를 판단 이유에 남겨라.")
    for target, decision in decided.items():
        ev = store.get_event(target)
        if ev is None or not _needs_briefing(decision, ev, store):
            continue
        files = sorted((p for p in (workspace / "outputs").rglob(f"{target}_*briefing.md")
                        if is_briefing_for(p.name, target) and p.stat().st_mtime >= t0 - 1),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        # only grounded briefings can be saved (grounding.guard_briefing), so a file on disk is done
        if not files and not any(a["kind"] == "briefing_giveup" and a["target_id"] == target for a in audit):
            rel = related_sources(ev, store)
            src = rel["mails"] + rel["notes"] + rel["docs"]
            unread = [s for s in src if s not in read_sources(store)]
            path = f"/outputs/{ev['start'][:10]}/{target}_briefing.md"
            gaps.append(f"브리핑 파일이 실제로 없는 회의: {store.label(target)}. "
                        + (f"순서대로 하라. ① 자료 읽기: {how_to_read(src, store)} (모두 다시 읽어라). ② " if src else "")
                        + f'write_file(file_path="{path}", content=...) 로 브리핑을 저장하라. 읽은 자료의 사실과 숫자만 쓰고, '
                        "줄마다 출처를 괄호로 붙이고, 정해진 브리핑 형식의 절을 모두 채워라. 다른 일은 하지 마라."
                        + (f" 아직 읽지 않은 자료: {', '.join(unread)}." if unread else ""))
    # external request mails that back an ACT decision but got no reply proposal (and were not answered before)
    own = _own_domain(store)
    evidence_of: dict[str, list[str]] = {}
    for a in audit:
        if a["kind"] == "decision":
            evidence_of[a["target_id"]] = a.get("evidence", [])
    replied = {p["args"].get("in_reply_to") for p in proposed if p["name"] == "send_email"}
    replied |= {m.get("in_reply_to") for m in store.sent}
    replied |= {m["id"] for m in store.inbox if _already_answered(m, store)}
    # a mail proposed (approved or rejected) to the original sender in this run also counts:
    # the model often omits in_reply_to, and a rejected reply must not be pushed again
    addressed = {str(a).strip().lower() for p in proposed if p["name"] == "send_email"
                 for a in (p["args"].get("to") or []) if isinstance(p["args"].get("to"), list)}
    for m in store.inbox:
        if m["from"]["email"].lower() in addressed:
            replied.add(m["id"])
    # handing it to a colleague (e.g. a learned "the sales lead replies to customers") also counts as handled
    delegated = any(p["name"] == "send_email" and isinstance(p["args"].get("to"), list) and p["args"]["to"]
                    and all(str(a).lower().endswith("@" + (own or "")) for a in p["args"]["to"]) for p in proposed)
    unanswered = []
    for t, d in decided.items():
        if d != "ACT":
            continue
        about = [m["id"] for m in _outside_mails(store.get_event(t), store)] if store.get_event(t) else []
        cited = list(dict.fromkeys(evidence_of.get(t, []) + about + ([t] if t.startswith("mail-") else [])))
        # the meeting is being moved: answer the request to move it, not every older mail about it
        moving = [i for i in cited if (m := store.get_email(str(i))) and CHANGE_RE.search(m["subject"] + " " + m["body"])]
        for ev_id in moving or cited:
            m = store.get_email(ev_id) if isinstance(ev_id, str) else None
            if (m and m in store.inbox and m["from"]["email"].split("@")[-1] != own
                    and ev_id not in replied and ev_id not in unanswered):
                unanswered.append(ev_id)
    trig_type = sc["trigger"]["type"]
    for mid in unanswered if not delegated else []:
        m = store.get_email(mid)
        asks_change = bool(CHANGE_RE.search(m["subject"] + " " + m["body"]))
        if trig_type == "schedule" and not asks_change and not active_prefs:
            # the profile's rule for outside meetings: what they asked for goes into the briefing
            gaps.append(f"외부 요청 메일 {lab([mid])} 은 시간 변경 요청이 아니라 회의에서 다룰 내용이다. 프로필 원칙은 '상대가 메일로 요청한 내용을 "
                        "브리핑에 포함한다'이고, 미리 보내라는 선호는 없다. 메일을 보내지 말고, 그 일정의 판단을 PREP 으로 다시 기록하라"
                        f"(evidence 에 {mid}).")
            continue
        done = [a["args"] for a in audit if a["kind"] == "action_executed" and a["name"] == "update_calendar_event"]
        gaps.append(f"ACT 의 근거인 외부 요청 메일 {lab([mid])} 에 회신이나 전달 제안이 없다. 발신 {m['from']['name']}, 내용: '{m['body'][:150]}'. "
                    f"프로필·학습된 선호에 따라 send_email({_reply_to(m, store)}, subject=..., body=...) 로 회신하거나, 학습된 선호가 직접 회신을 "
                    "막으면 정해진 담당자에게 전달하라. "
                    + (f"실행된 일정 변경: {json.dumps(done, ensure_ascii=False)[:300]}. 실행된 변경만 확정으로 쓴다."
                       if asks_change else "회의에서 답하면 되는 요청이면 회신하지 말고, 그 일정의 판단을 PREP 으로 다시 기록하라."))
    trig = sc["trigger"]
    if trig["type"] == "email_received" and decided.get(trig["email_id"]) == "PREP" and not delegated:
        m = store.get_email(trig["email_id"])
        if m and m["from"]["email"].split("@")[-1] != own and trig["email_id"] not in replied:
            gaps.append(f"외부에서 온 메일 {lab([trig['email_id']])} 을 PREP 으로만 두면 상대는 답을 받지 못한다. 상대가 답을 기다리면 "
                        "프로필·학습된 선호가 정한 방식대로(직접 회신 또는 담당자에게 전달) send_email 을 제안하고 판단을 ACT 로 다시 "
                        "기록하라. 답할 필요가 없으면 SKIP 과 그 이유를 기록하라.")
    if trig["type"] == "email_received" and decided.get(trig["email_id"]) in ("PREP", "ACT") and not proposed:
        m = store.get_email(trig["email_id"])
        s = _already_answered(m, store) if m else None
        if s:
            gaps = [g for g in gaps if "행동 도구 호출이 없다" not in g]
            gaps.append(f"{lab([m['id']])} 과 같은 건에 이미 {s['id']} 로 답했다: '{s['body'][:80]}'. list_events 로 캘린더에도 "
                        "반영됐는지 확인하라. 새로운 요청이 없으면 이미 처리된 일이므로 판단을 SKIP(근거에 "
                        f"{s['id']})으로 다시 기록하고, 메일을 또 보내지 마라.")
            return gaps
    pending = unlearned_rejections(audit)
    if pending:
        gaps.append("사용자가 제안을 거절하며 이유를 남겼는데 선호로 저장하지 않았다: "
                    + " / ".join(f"'{r}'" for r in pending)
                    + ". 앞으로도 적용될 규칙이면 remember_preference 로 한 문장 규칙(누가·무엇을·어떻게)으로 저장하라.")
    acts = [t for t, d in decided.items() if d == "ACT"]
    gave_up = any(a["kind"] == "validation_giveup" for a in audit)
    if acts and not proposed and not gave_up:
        gaps.append(f"ACT 로 판단한 대상({', '.join(acts)})에 외부 행동 도구 호출이 없다. ACT 는 '사용자 승인을 받아 실행할 행동을 제안한다'는 뜻이다. "
                    "요청 메일에 회신해야 하면 send_email(원 발신자에게, cc 유지, in_reply_to=메일 id), 일정을 옮겨야 하면 "
                    "find_free_slots 로 확인 후 update_calendar_event 를 지금 호출하라. 승인 전에는 실행되지 않는다. "
                    "외부 행동이 필요 없다면 판단을 PREP 또는 SKIP 으로 다시 기록하라.")
    # a small model works top-down and the rounds are limited: decisions and outward actions first,
    # briefing polish last (s1 once spent all rounds on briefings and never proposed the reschedule)
    return sorted(gaps, key=lambda g: next((i for i, k in enumerate(GAP_PRIORITY) if k in g), len(GAP_PRIORITY)))


GAP_PRIORITY = ("메일을 하나도", "판단(record_decision)이 없는", "이번 검토 대상은", "같은 건에 이미", "시간 변경을 요청했는데",
                "사용자가 바꾼 선호가", "회신이나 전달 제안이 없다", "회의에서 다룰 내용이다", "외부 행동 도구 호출이 없다", "PREP 으로만 두면", "바뀐 시간",
                "외부 행동을 제안했는데", "제안한 외부 행동이 없고", "선호로 저장하지", "브리핑 파일이 실제로 없는")


DEFAULT_REJECT_MESSAGES = {"사용자가 거절함", ""}
LEARNED_HEADER = "## 학습된 선호 (승인 피드백에서 자동 저장)"


def unlearned_rejections(audit: list[dict[str, Any]]) -> list[str]:
    """Reasons the user gave when rejecting, if nothing was saved as a preference in this run."""
    if any(a["kind"] == "preference_saved" for a in audit):
        return []
    out = []
    for a in audit:
        if a["kind"] == "approval" and a["decision"].get("type") == "reject":
            msg = (a["decision"].get("message") or "").strip()
            if msg not in DEFAULT_REJECT_MESSAGES and not msg.startswith("[자동") and msg not in out:
                out.append(msg)
    return out


def learned_preferences(prof: Path) -> str:
    if not prof.exists():
        return ""
    text = prof.read_text(encoding="utf-8")
    if "## 학습된 선호" not in text:
        return ""
    return text.split("## 학습된 선호", 1)[1].split("\n", 1)[-1].strip()


def active_preferences(prof: Path) -> str:
    """Preference sections the user added to the profile (e.g. '## 이번 주 변경된 선호'), learned ones excluded."""
    text = prof.read_text(encoding="utf-8") if prof.exists() else ""
    parts = re.findall(r"^## ([^\n]*선호[^\n]*)\n(.*?)(?=^## |\Z)", text, flags=re.M | re.S)
    return " ".join(" ".join(body.split()) for head, body in parts if not head.startswith("학습된")).strip()


def record_summary(store: Store) -> str:
    """What this run has done so far, from the audit log only."""
    audit = store.read_audit()
    last = {a["target_id"]: a for a in audit if a["kind"] == "decision"}
    L = ["### 판단"] + [f"- {store.label(t)}: {a['decision']} — {a['reason']}" for t, a in last.items()]
    L += ["### 저장된 브리핑"] + (sorted({f"- {store.label(a['target_id'])}" for a in audit if a["kind"] == "briefing_saved"}) or ["- 없음"])
    L.append("### 외부 행동")
    acts = [a for a in audit if a["kind"] == "approval"]
    for a in acts:
        what = a["args"].get("event_id") or ", ".join(map(str, a["args"].get("to") or [])) or a["args"].get("title", "")
        when = f" → {a['args']['new_start'][:16]}" if a["args"].get("new_start") else ""
        done = "거절됨" if a["decision"]["type"] == "reject" else "승인·실행됨"
        L.append(f"- {a['tool']} {what}{when}: {done}" + (f" ({a['decision'].get('message')})" if a["decision"].get("message") else ""))
    if not acts:
        L.append("- 없음")
    return "\n".join(L)


def last_try_problem(audit: list[dict[str, Any]], focus: str) -> str:
    """Why the previous round on the same item failed. At temperature 0 the same message gives the
    same failure again, so the second try must be told what went wrong in the first."""
    start = next((i for i in range(len(audit) - 1, -1, -1)
                  if audit[i]["kind"] == "self_check" and audit[i]["focus"][:60] == focus[:60]), None)
    if start is None:
        return ""
    round_log = audit[start + 1:]
    stop = next((i for i, a in enumerate(round_log) if a["kind"] == "self_check"), len(round_log))
    round_log = round_log[:stop]
    why = []
    for a in round_log:
        if a["kind"] in ("validation_reject", "validation_giveup"):
            why.append(a.get("problem", ""))
        elif a["kind"] in ("briefing_rejected", "briefing_giveup"):
            why += a["problems"]
    if why:
        return "지난번 시도가 반려된 이유(이번에는 처음부터 모두 지켜라): " + " / ".join(dict.fromkeys(w for w in why if w))[:900]
    if "write_file" in focus:
        return "지난번에는 자료만 읽고 write_file 을 호출하지 않아 아무것도 저장되지 않았다. 이번에는 읽은 뒤 반드시 write_file 을 호출하라."
    return "지난번에는 필요한 도구를 호출하지 않고 끝냈다. 이번에는 위에 적힌 도구를 반드시 호출하라."


def self_check_message(gaps: list[str], last_problem: str = "") -> str:
    lines = "\n".join(f"- {g}" for g in gaps) + (f"\n{last_problem}" if last_problem else "")
    return (f"[자기 점검] 실행 기록을 확인해 보니 아직 끝나지 않은 일이 있다. 아래 한 가지만 지금 처리하라.\n{lines}\n"
            "설명만 하지 말고 도구를 실제로 호출하라. 이미 끝난 일은 다시 하지 않는다. 끝나면 한 문장으로 답한다.")


def auto_approver(action: dict[str, Any], store: Store) -> dict[str, Any]:
    return {"type": "approve"}


def auto_rejecter(action: dict[str, Any], store: Store) -> dict[str, Any]:
    return {"type": "reject", "message": "사용자가 거절함"}


def scripted_approver(rules: list[dict[str, Any]], fallback: Approver = auto_approver) -> Approver:
    """rules: [{"tool": "send_email", "match": "yuna", "decision": {"type": "reject", "message": "..."}}]"""

    def _approve(action: dict[str, Any], store: Store) -> dict[str, Any]:
        blob = json.dumps(action.get("args", {}), ensure_ascii=False)
        for r in rules:
            if r["tool"] == action["name"] and r.get("match", "") in blob:
                return r["decision"]
        return fallback(action, store)

    return _approve


@dataclass
class RunResult:
    run_id: str
    scenario: dict[str, Any]
    run_dir: Path
    workspace: Path
    final_text: str
    decisions: list[dict[str, Any]] = field(default_factory=list)
    proposed_actions: list[dict[str, Any]] = field(default_factory=list)
    executed_actions: list[dict[str, Any]] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    seconds: float = 0.0
    prerequisites: list["RunResult"] = field(default_factory=list)


def run_with_requirements(sc: dict[str, Any], approver: "Approver" = None, workspace: Path | None = None,
                          fresh_workspace: bool = False, **kw: Any) -> RunResult:
    """Run a scenario; if it `requires` another one (closed-loop demos such as s10 -> s11),
    run that first in the same workspace so what it learned carries over."""
    pre: list[RunResult] = []
    if sc.get("requires") and fresh_workspace:
        req = load_scenario(sc["requires"])
        pre.append(run_scenario(req, approver=auto_approver, workspace=workspace, fresh_workspace=True, **kw))
        fresh_workspace = False
    res = run_scenario(sc, approver=approver or auto_approver, workspace=workspace, fresh_workspace=fresh_workspace,
                       prior_runs=[p.run_id for p in pre], **kw)
    res.prerequisites = pre
    return res


def _message_text(msg) -> str:
    text = getattr(msg, "text", None)  # str subclass in langchain-core 1.x
    if isinstance(text, str) and text:
        return str(text)
    content = msg.content
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


def runs_root() -> Path:
    return Path(os.getenv("PREP_RUNS_DIR") or ROOT / "runs")


def run_scenario(
    sc: dict[str, Any],
    approver: Approver = auto_approver,
    workspace: Path | None = None,
    fresh_workspace: bool = False,
    data_dir: Path | None = None,
    on_event: Callable[[str, Any], None] | None = None,
    use_policy: bool = True,
    prior_runs: list[str] | None = None,
) -> RunResult:
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + sc["id"] + "-" + uuid.uuid4().hex[:4]
    run_dir = runs_root() / run_id
    workspace = prepare_workspace(workspace or ROOT / "workspace", data_dir, fresh=fresh_workspace)
    # scenario-level profile change (personalization tests): append once
    # (removed again after the run so it does not leak into other scenarios)
    extra_profile = (sc.get("overlay") or {}).get("profile_append")
    prof = workspace / "memory" / "AGENTS.md"
    appended = False
    if extra_profile:
        text = prof.read_text(encoding="utf-8")
        if extra_profile.strip() not in text:
            prof.write_text(text.rstrip() + "\n\n" + extra_profile.strip() + "\n", encoding="utf-8")
            appended = True
    # scenario-level simulated user decisions (e.g. "reject this email, because ...")
    if use_policy and sc.get("approval_policy"):
        approver = scripted_approver(sc["approval_policy"], fallback=approver)
    store = Store.load(run_dir, sc["now"], data_dir, overlay=sc.get("overlay"))
    if sc["trigger"]["type"] in ("schedule", "email_received"):
        store.scope = review_targets(sc, store)
        store.scope_kind = "schedule" if sc["trigger"]["type"] == "schedule" else "email"
    learned = learned_preferences(prof)
    rules_file = workspace / "memory" / "mail_rules.json"
    store.mail_rules = json.loads(rules_file.read_text(encoding="utf-8")) if rules_file.exists() and learned else []
    store.audit("run_start", run_id=run_id, scenario=sc["id"], trigger=sc["trigger"], now=sc["now"],
                model=os.getenv("PREP_MODEL", DEFAULT_MODEL), prior_runs=prior_runs or [],
                learned_preferences=learned, mail_rules=store.mail_rules)
    agent = build_agent(store, workspace)
    emit = on_event or (lambda kind, payload: None)

    config = {
        "configurable": {"thread_id": run_id},
        "recursion_limit": 200,
        "run_name": f"prep:{sc['id']}",
        "tags": ["prep-agent", sc["id"], sc["trigger"]["type"]],
        # "run_id" is reserved by LangGraph: with it, a 2nd invoke on the thread is silently skipped
        "metadata": {"prep_run_id": run_id, "scenario": sc["id"], "now": sc["now"]},
    }
    prefs_now = store.active_prefs = active_preferences(prof)
    log: list[Any] = []  # messages of every conversation in this run, in order
    t0 = time.time()
    proposed: list[dict[str, Any]] = []
    bounces: dict[str, int] = {}
    cut_replies: set[str | None] = set()

    def drive(payload: Any) -> Any:
        """Invoke until the agent stops, answering every approval interrupt.
        If the agent loops past recursion_limit, keep what it did so far instead of crashing."""
        while True:
            try:
                result = agent.invoke(payload, config)
            except GraphRecursionError:
                store.audit("run_aborted", reason=f"recursion_limit {config['recursion_limit']} 초과 (에이전트 반복 루프)")
                emit("run_aborted", None)
                state = agent.get_state(config).values
                return {"messages": state.get("messages", []), "aborted": True}
            for m in result.get("messages", []):
                if (getattr(m, "response_metadata", None) or {}).get("done_reason") == "length" and m.id not in cut_replies:
                    cut_replies.add(m.id)
                    store.audit("reply_cut", reason="한 번의 응답이 길이 상한에 걸려 중단됨(반복 생성). 남은 일은 자기 점검이 새 대화에서 이어간다")
            interrupts = result.get("__interrupt__") or []
            if not interrupts:
                return result
            resume = {}
            for intr in interrupts:
                decisions = []
                batch_ok: list[dict[str, Any]] = []
                for action in intr.value.get("action_requests", []):
                    key = _bounce_key(action)
                    problem = validate_action(action, store, batch_ok)
                    # the cap only stops proposals that are still wrong; a corrected one always goes through
                    if problem and bounces.get(key, 0) >= MAX_BOUNCES:
                        decision = {"type": "reject", "message": (
                            f"[자동 검증 — 중단] 이 행동({key})은 이미 {MAX_BOUNCES}번 반려됐다. 이번 실행에서는 더 제안하지 말고, "
                            "관련 판단의 이유에 '자동 검증을 통과하지 못해 행동 보류, 사용자 확인 필요'를 남긴 뒤 다음 일로 넘어가라.")}
                        store.audit("validation_giveup", tool=action["name"], args=action["args"], key=key, problem=problem)
                        decisions.append(decision)
                        continue
                    if problem:
                        # never bother the user with an invalid proposal; bounce it back to the agent
                        bounces[key] = bounces.get(key, 0) + 1
                        left = MAX_BOUNCES - bounces[key]
                        decision = {"type": "reject", "message": f"[자동 검증 실패 — 사용자에게 보이지 않음] {problem} "
                                    f"수정해서 다시 제안하라(남은 기회 {left}번). 이것은 사용자 선호가 아니므로 remember_preference 하지 않는다."}
                        store.audit("validation_reject", tool=action["name"], args=action["args"], problem=problem)
                        emit("validation_reject", problem)
                        decisions.append(decision)
                        continue
                    emit("approval_request", action)
                    decision = approver(action, store)
                    proposed.append({"name": action["name"], "args": action["args"], "decision": decision})
                    store.audit("approval", tool=action["name"], args=action["args"], decision=decision)
                    emit("approval_decision", decision)
                    decisions.append(decision)
                    if decision["type"] in ("approve", "edit"):
                        batch_ok.append({"name": action["name"], "args": decision.get("edited_action", {}).get("args", action["args"])})
                resume[intr.id] = {"decisions": decisions}
            payload = Command(resume=resume)

    base = trigger_message(sc)
    if prefs_now:
        base += "\n\n[프로필에서 사용자가 바꾼 선호 — 조건에 맞으면 기본 원칙보다 먼저 따른다]\n" + prefs_now
    if learned:
        # the memory file is in the system prompt too, but a small model misses it; repeat it where it looks
        base += ("\n\n[메모리의 학습된 선호 — 사용자가 이전에 거절하며 알려준 규칙. 외부 행동 전에 반드시 따른다]\n" + learned)
    result = drive({"messages": [HumanMessage(base)]})
    log += result["messages"]
    # Self-check: look only at structural gaps in this run's own record (never at expected answers).
    # Each round is a NEW conversation about ONE open item: a small model with a 16k context loses
    # the instructions when several items pile up at the end of a long conversation.
    tries: dict[str, int] = {}
    rounds = 0
    for round_no in range(1, int(os.getenv("PREP_SELF_CHECKS", str(MAX_SELF_CHECKS))) + 1):
        gaps = completion_gaps(sc, store, workspace, t0, proposed, prefs_now)
        todo = next((g for g in gaps if tries.get(g[:60], 0) < MAX_TRIES_PER_GAP), None)
        if todo is None:
            if gaps:
                store.audit("self_check_unresolved", gaps=gaps)
            break
        again = last_try_problem(store.read_audit(), todo)
        tries[todo[:60]] = tries.get(todo[:60], 0) + 1
        rounds = round_no
        store.audit("self_check", round=round_no, gaps=gaps, focus=todo)
        emit("self_check", [todo])
        bounces.clear()
        config["configurable"] = {"thread_id": f"{run_id}-check{round_no}"}
        result = drive({"messages": [HumanMessage(
            f"{base}\n\n[지금까지의 실행 기록]\n{record_summary(store)}\n\n{self_check_message([todo], again)}")]})
        log += result["messages"]

    # Fallback outside the model: a reason the user typed must not be lost just because the model forgot to save it.
    for reason in unlearned_rejections(store.read_audit()):
        text = prof.read_text(encoding="utf-8")
        if LEARNED_HEADER not in text:
            text = text.rstrip() + f"\n\n{LEARNED_HEADER}\n"
        prof.write_text(text.rstrip() + f"\n- {reason} (거절 사유 원문, {store.now.date().isoformat()})\n", encoding="utf-8")
        store.audit("preference_saved", preference=reason, by="runner_fallback")
    new_rules = [r for r in mail_rules_from(store.read_audit(), store) if r not in store.mail_rules]
    if new_rules:
        store.audit("mail_rule_saved", rules=new_rules)
        rules_file.write_text(json.dumps(store.mail_rules + new_rules, ensure_ascii=False, indent=2), encoding="utf-8")
    if appended:
        prof.write_text(prof.read_text(encoding="utf-8").replace("\n\n" + extra_profile.strip() + "\n", "\n", 1),
                        encoding="utf-8")
    final_text = _message_text(log[-1])
    if rounds:  # the last conversation covered one item only: summarise the whole run from the record
        final_text = record_summary(store)

    def produced() -> list[str]:
        return sorted(str(p.relative_to(workspace)).replace("\\", "/") for p in (workspace / "outputs").rglob("*.md")
                      if p.stat().st_mtime >= t0 - 1)

    # A briefing about something outside this run's scope is over-intervention: keep it out of the
    # user's outputs (moved into the run record so the trace still shows what the model did).
    quarantine_out_of_scope(store, workspace, t0, run_dir)
    # '오늘 한 장': built from the record, not by the model (see daysheet.py)
    write_daysheet(sc, store, workspace, review_targets(sc, store), proposed, produced())
    audit = store.read_audit()
    outputs = produced()
    res = RunResult(
        run_id=run_id, scenario=sc, run_dir=run_dir, workspace=workspace, final_text=final_text,
        decisions=[a for a in audit if a["kind"] == "decision"],
        proposed_actions=proposed,
        executed_actions=[a for a in audit if a["kind"] == "action_executed"],
        outputs=outputs, seconds=round(time.time() - t0, 1),
    )
    store.audit("run_end", seconds=res.seconds, outputs=outputs)
    (run_dir / "final.md").write_text(final_text, encoding="utf-8")
    # self-contained run record: full message log, produced files, human-readable trace
    (run_dir / "messages.json").write_text(json.dumps(_dump_messages(log), ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    for rel in outputs:
        dst = run_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(workspace / rel, dst)
    from .trace import write_trace

    write_trace(run_dir)
    return res


BRIEF_ID_RE = re.compile(r"^((?:evt|mail)-\d+)(?:_.*)?_briefing\.md$")


def allowed_briefing_ids(store: Store) -> set[str] | None:
    if store.scope is None:
        return None
    ok = set(store.scope) | store.knock_on
    if store.scope_kind == "email":
        trig = store.get_email(store.scope[0])
        if trig:  # the meeting the new mail is about may get a briefing too
            ok |= {e["id"] for e in store.calendar if mail_matches_event(trig, e, store.own_email)}
    ok |= {a["args"].get("event_id") for a in store.read_audit()
           if a["kind"] == "action_executed" and a["name"] == "update_calendar_event"}
    return ok


def quarantine_out_of_scope(store: Store, workspace: Path, t0: float, run_dir: Path) -> list[str]:
    ok = allowed_briefing_ids(store)
    if ok is None:
        return []
    moved = []
    for p in (workspace / "outputs").rglob("*_briefing.md"):
        m = BRIEF_ID_RE.match(p.name)
        if not m or m.group(1) in ok or p.stat().st_mtime < t0 - 1:
            continue
        rel = str(p.relative_to(workspace)).replace("\\", "/")
        dst = run_dir / "out_of_scope" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), dst)
        moved.append(rel)
    if moved:
        store.audit("out_of_scope_output", files=moved, scope=sorted(ok))
    return moved


def _dump_messages(messages) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        item: dict[str, Any] = {"type": m.type, "text": _message_text(m)}
        if getattr(m, "tool_calls", None):
            item["tool_calls"] = [{"name": c["name"], "args": c["args"], "id": c.get("id")} for c in m.tool_calls]
        if m.type == "tool":
            item["name"] = getattr(m, "name", None)
            item["tool_call_id"] = getattr(m, "tool_call_id", None)
        out.append(item)
    return out
