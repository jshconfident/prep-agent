"""Run one trigger event through the agent, handling human-approval interrupts."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from .agent import DEFAULT_MODEL, build_agent
from .daysheet import write_daysheet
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


MAX_SELF_CHECKS = 3
EMAIL_TOOLS = {"list_recent_emails", "search_emails", "read_email"}


MAX_BOUNCES = 3  # same (tool, target) bounced this many times -> tell the agent to give up on it
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# body states a calendar change as already done ("변경하였습니다", "옮겼습니다" ...)
CONFIRMED_CHANGE_RE = re.compile(r"(변경|조정|이동|반영)\s*(하였|했|되었|됐|해\s*드렸|완료)|옮겼")
CITE_RE = re.compile(r"\b(?:mail|sent)-\d+\b|\b(?:docs|notes)/[\w.\-]+\.md\b")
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


def _validate_email(args: dict[str, Any], store: Store, pending: list[dict[str, Any]]) -> str | None:
    to, cc = args.get("to"), args.get("cc") or []
    for field_name, value in (("to", to), ("cc", cc)):
        if not isinstance(value, list) or not all(isinstance(a, str) for a in value):
            return f"{field_name} 는 이메일 주소 문자열의 리스트여야 한다 (받은 값: {json.dumps(value, ensure_ascii=False)})."
    if not to:
        return "수신자(to)가 비어 있다."
    # never send the same mail twice, never re-propose what the user just rejected
    want = {a.strip().lower() for a in to}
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
    recipients = [a.strip().lower() for a in to + cc]
    bad = [a for a in recipients if not EMAIL_RE.match(a)]
    if bad:
        return f"이메일 주소 형식이 아니다: {', '.join(bad)}."
    unknown = [a for a in recipients if a not in _known_addresses(store)]
    if unknown:
        return f"{', '.join(unknown)} 는 메일함·캘린더 어디에도 없는 주소다. 실제 주고받은 주소만 쓴다."
    orig = store.get_email(args["in_reply_to"]) if args.get("in_reply_to") else None
    if orig is not None:
        own = _own_domain(store)
        thread = {orig["from"]["email"].lower(), *(a.lower() for a in orig.get("to", []) + orig.get("cc", []))}
        outsiders = [a for a in recipients if a.split("@")[1] != own and a not in thread]
        if outsiders:
            return (f"{args['in_reply_to']} 회신에 원 메일 참여자가 아닌 외부 주소 {', '.join(outsiders)} 가 들어 있다(정보 유출 위험). "
                    f"원 메일의 발신자·수신자·참조({', '.join(sorted(thread))})만 넣는다.")
    body = args.get("body", "")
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
        mentioned = _hours_in(body)
        if mentioned and starts and not mentioned & starts:
            return (f"본문에 확정으로 적은 시간({', '.join(f'{h}시' for h in sorted(mentioned))})이 실제로 바꾼 시간"
                    f"({', '.join(f'{h}시' for h in sorted(starts))})과 다르다.")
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


def _scope_problem(name: str, args: dict[str, Any], store: Store) -> str | None:
    """Schedule triggers review a time window only. Outward actions must stay tied to the
    events under review; anything about other events is left alone (shown to the user as
    an out-of-scope action otherwise, which is exactly the over-intervention Prep avoids)."""
    if store.scope is None:
        return None
    if store.scope_kind == "email":
        # a new-mail trigger: answer that mail (calendar changes it asks for are fine)
        trig = store.get_email(store.scope[0])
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
        title = str(args.get("title", ""))
        people = {str(a).lower() for a in (args.get("attendees") or [])} - {(own or "").lower()}
        for e in store.calendar:
            same_people = people & {a["email"].lower() for a in e.get("attendees", []) if a.get("email")}
            same_name = any(w in title for w in event_keywords(e, own))
            if same_people or same_name:
                how = (f"시간을 바꿔야 하면 update_calendar_event(event_id=\"{e['id']}\") 를 쓴다."
                       if store.in_scope(e["id"]) else "그 일정은 이번 검토 구간 밖이므로 아무것도 하지 마라.")
                return f"새 일정 '{title}' 은 기존 일정 {store.label(e['id'])} 와 같은 회의로 보인다(중복 생성). {how}"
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
        return f"{s_key}/{e_key} 가 ISO8601(+09:00) 형식이 아니다."
    if end <= start:
        return f"종료 시각({args[e_key]})이 시작 시각({args[s_key]})보다 늦어야 한다."
    ignore: set[str] = set()
    if name == "update_calendar_event":
        ev = store.get_event(args.get("event_id", ""))
        if ev is None:
            return f"일정 {args.get('event_id')} 가 없다."
        orig = parse_dt(ev["end"]) - parse_dt(ev["start"])
        if end - start != orig:
            return (f"{ev['id']} 의 원래 길이({int(orig.total_seconds() // 60)}분)를 유지해야 한다 "
                    f"(제안: {int((end - start).total_seconds() // 60)}분).")
        ignore = {ev["id"]}
    clash = store.conflicts(start, end, ignore=ignore)
    if clash:
        names = ", ".join(f"{c['id']}({c['title']} {c['start'][11:16]}~{c['end'][11:16]})" for c in clash)
        return (f"{args[s_key][11:16]}~{args[e_key][11:16]} 는 {names} 와 겹친다. 회의 길이를 줄이거나 늘려서 피하지 마라."
                + _clash_advice(store, start, end, clash, args.get("event_id")))
    return None


CITE_PAREN_RE = re.compile(r"\((?:출처|근거)[^)]*\)")
LEAD_RE = re.compile(r"^(?:[-*]|\d+[.)])\s*(?:\[[ x]\]\s*)?(?:결정할 것\s*:\s*)?")


def _repetitive(text: str) -> bool:
    """True when the same point is pasted into 3+ sections (filler instead of analysis)."""
    seen: dict[str, set[str]] = {}
    section = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            section = s
            continue
        core = LEAD_RE.sub("", CITE_PAREN_RE.sub("", s)).strip()
        core = re.split(r"\s*(?:→|->|이 아직|가 아직|을 아직|를 아직)", core)[0].strip()[:14]
        if len(core) >= 6 and section:
            seen.setdefault(core, set()).add(section)
    return sum(1 for secs in seen.values() if len(secs) >= 3) >= 2


def _bounce_key(action: dict[str, Any]) -> str:
    a = action.get("args", {})
    target = a.get("event_id") or a.get("in_reply_to") or a.get("title") or ""
    return f"{action['name']}:{target}"


def review_targets(sc: dict[str, Any], store: Store) -> list[str]:
    """What this trigger asks the agent to judge (from the trigger alone)."""
    t = sc["trigger"]
    if t["type"] == "schedule":
        evs = store.events_between(parse_dt(t["window_start"]), parse_dt(t["window_end"]))
        return [e["id"] for e in evs if parse_dt(e["end"]) > store.now]
    if t["type"] == "email_received":
        return [t["email_id"]]
    return []


def completion_gaps(sc: dict[str, Any], store: Store, workspace: Path, t0: float,
                    proposed: list[dict[str, Any]]) -> list[str]:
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
        gaps.append(f"판단(record_decision)이 없는 대상: {lab(missing)}. 각각 근거를 확인하고 판단을 기록하라.")
    if sc["trigger"]["type"] == "schedule":
        stray = [t for t in decided if t not in targets]
        if stray:
            gaps.append(f"이번 검토 대상은 일정 {lab(targets)} 뿐이다. {lab(stray)} 는 검토 대상이 아니므로 그 판단은 "
                        "집계되지 않는다. 그 메일이 검토 대상 일정 중 하나에 직접 관한 것일 때만 그 일정의 판단에 반영하고"
                        "(메일 id 는 evidence 로), 검토 구간 밖 일정에 관한 것이면 아무것도 하지 마라.")
    acted_on = {p["args"].get("event_id") for p in proposed if p["name"] == "update_calendar_event"}
    inconsistent = [t for t in acted_on if t in decided and decided[t] != "ACT"]
    if inconsistent:
        gaps.append(f"{lab(inconsistent)} 에 외부 행동을 제안했는데 판단이 ACT 가 아니다. 판단을 ACT 로 다시 기록하라.")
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
    event_ids = {e["id"] for e in store.calendar}
    no_brief, off_topic, unsourced, bad_cites, no_sections, thin, repeated = [], [], [], [], [], [], []
    for target, decision in decided.items():
        if decision in ("PREP", "ACT") and target in event_ids:
            files = sorted((p for p in (workspace / "outputs").rglob(f"{target}_*briefing.md")
                            if is_briefing_for(p.name, target) and p.stat().st_mtime >= t0 - 1),
                           key=lambda p: p.stat().st_mtime, reverse=True)
            if not files:
                no_brief.append(target)
                continue
            words = event_keywords(store.get_event(target), store.own_email)
            text = files[0].read_text(encoding="utf-8")
            if words and not any(w in text for w in words):
                off_topic.append(target)
            if not ("리스크" in text and "결정" in text):
                no_sections.append(target)
            cited = set(CITE_RE.findall(text))
            fake = sorted(c for c in cited if store.get_email(c) is None and store.read_doc(c) is None)
            if not cited:
                unsourced.append(target)
            elif fake:
                bad_cites.append(f"{store.label(target)}: {', '.join(fake)}")
            elif all(c.startswith("notes/") for c in cited):
                thin.append(target)
            ev = store.get_event(target)
            stray_mail = sorted(c for c in cited if (m := store.get_email(c)) is not None
                                and not mail_matches_event(m, ev, store.own_email)
                                and not any(mail_matches_event(m, e, store.own_email) for e in store.calendar))
            if stray_mail:
                bad_cites.append(f"{store.label(target)}: {', '.join(store.label(c) for c in stray_mail)} 는 이 회의와 무관한 메일")
            if _repetitive(text):
                repeated.append(target)
    if no_sections:
        gaps.append(f"브리핑에 '⚠ 리스크·모순'과 '이번 회의에서 내릴 결정 → 추천 대응' 절이 없다: {lab(no_sections)}. "
                    "회의록의 미완료 약속([ ])·보낸 메일·문서 수치를 대조해 두 절을 채워 다시 써라.")
    if thin:
        gaps.append(f"브리핑 근거가 지난 회의록뿐이다: {lab(thin)}. 회의록의 미완료 약속은 '할 일'일 뿐 답이 아니다. "
                    "search_docs·search_emails 로 그 약속에 해당하는 실제 수치·문서·최근 메일을 찾아 read_doc/read_email 로 읽고, "
                    "구체적 숫자와 그 출처(docs/ 경로, 메일 id)를 넣어 브리핑을 다시 써라.")
    if repeated:
        gaps.append(f"브리핑의 여러 절에 같은 문장이 되풀이된다: {lab(repeated)}. 절마다 역할이 다르다 — 리스크·모순은 자료끼리 "
                    "어긋나는 점, 결정은 회의에서 고를 선택지와 추천, 숫자·자료는 실제 수치다. 겹치는 줄을 지우고 새 근거로 채워라.")
    if unsourced:
        gaps.append(f"브리핑에 출처(메일 id, docs/·notes/ 경로)가 하나도 없다: {lab(unsourced)}. 실제로 읽은 메일·문서·회의록의 "
                    "id 와 경로를 각 항목 옆에 붙여 다시 써라.")
    if bad_cites:
        gaps.append("브리핑에 존재하지 않거나 무관한 출처가 적혀 있다 — " + "; ".join(bad_cites) + ". 실제로 읽은 자료만 출처로 쓰고, "
                    "확인하지 않은 내용은 지워라.")
    if off_topic:
        gaps.append(f"브리핑이 해당 회의의 제목·참석자·회사를 전혀 언급하지 않는다(다른 회의 내용일 수 있음): {lab(off_topic)}. "
                    "그 회의의 참석자·관련 메일·회의록을 다시 읽고 브리핑을 새로 써라.")
    if no_brief:
        gaps.append(f"PREP/ACT 로 판단했지만 브리핑 파일이 실제로 없는 회의: {', '.join(no_brief)}. "
                    "write_file 로 /outputs/<회의 날짜>/<id>_briefing.md 를 작성하라(관련 메일·회의록·문서를 읽고 구체적 내용과 출처를 넣는다).")
    # external request mails that back an ACT decision but got no reply proposal (and were not answered before)
    own = _own_domain(store)
    evidence_of: dict[str, list[str]] = {}
    for a in audit:
        if a["kind"] == "decision":
            evidence_of[a["target_id"]] = a.get("evidence", [])
    replied = {p["args"].get("in_reply_to") for p in proposed if p["name"] == "send_email"}
    replied |= {m.get("in_reply_to") for m in store.sent}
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
        for ev_id in evidence_of.get(t, []) + ([t] if t.startswith("mail-") else []):
            m = store.get_email(ev_id) if isinstance(ev_id, str) else None
            if (m and m in store.inbox and m["from"]["email"].split("@")[-1] != own
                    and ev_id not in replied and ev_id not in unanswered):
                unanswered.append(ev_id)
    if unanswered and not delegated:
        gaps.append(f"ACT 의 근거인 외부 요청 메일 {lab(unanswered)} 에 회신이나 전달 제안이 없다. 상대가 답을 기다리면, "
                    "프로필·학습된 선호에 따라 회신(원 발신자, cc 유지, in_reply_to=메일 id)하거나 담당자에게 전달하는 send_email 을 제안하라. "
                    "학습된 선호가 직접 회신을 막으면 그 선호를 따른다. 일정 변경을 확정하는 내용은 그 변경이 승인된 뒤에만 쓴다.")
    trig = sc["trigger"]
    if trig["type"] == "email_received" and decided.get(trig["email_id"]) == "PREP" and not delegated:
        m = store.get_email(trig["email_id"])
        if m and m["from"]["email"].split("@")[-1] != own and trig["email_id"] not in replied:
            gaps.append(f"외부에서 온 메일 {lab([trig['email_id']])} 을 PREP 으로만 두면 상대는 답을 받지 못한다. 상대가 답을 기다리면 "
                        "프로필·학습된 선호가 정한 방식대로(직접 회신 또는 담당자에게 전달) send_email 을 제안하고 판단을 ACT 로 다시 "
                        "기록하라. 답할 필요가 없으면 SKIP 과 그 이유를 기록하라.")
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
    return gaps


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


def self_check_message(gaps: list[str]) -> str:
    lines = "\n".join(f"- {g}" for g in gaps)
    return (f"[자기 점검] 실행 기록을 확인해 보니 아직 끝나지 않은 일이 있다.\n{lines}\n"
            "이 항목들을 도구를 호출해 실제로 처리한 뒤, 마지막 요약을 다시 작성하라. "
            "요약에는 실제로 만든 파일과 실제로 호출한 행동만 적는다.")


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
    run_dir = ROOT / "runs" / run_id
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
    store.audit("run_start", run_id=run_id, scenario=sc["id"], trigger=sc["trigger"], now=sc["now"],
                model=os.getenv("PREP_MODEL", DEFAULT_MODEL), prior_runs=prior_runs or [],
                learned_preferences=learned)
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
    t0 = time.time()
    proposed: list[dict[str, Any]] = []
    bounces: dict[str, int] = {}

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
            interrupts = result.get("__interrupt__") or []
            if not interrupts:
                return result
            resume = {}
            for intr in interrupts:
                decisions = []
                batch_ok: list[dict[str, Any]] = []
                for action in intr.value.get("action_requests", []):
                    key = _bounce_key(action)
                    if bounces.get(key, 0) >= MAX_BOUNCES:
                        decision = {"type": "reject", "message": (
                            f"[자동 검증 — 중단] 이 행동({key})은 이미 {MAX_BOUNCES}번 반려됐다. 이번 실행에서는 더 제안하지 말고, "
                            "관련 판단의 이유에 '자동 검증을 통과하지 못해 행동 보류, 사용자 확인 필요'를 남긴 뒤 다음 일로 넘어가라.")}
                        store.audit("validation_giveup", tool=action["name"], args=action["args"], key=key)
                        decisions.append(decision)
                        continue
                    problem = validate_action(action, store, batch_ok)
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

    first = trigger_message(sc)
    if learned:
        # the memory file is in the system prompt too, but a small model misses it; repeat it where it looks
        first += ("\n\n[메모리의 학습된 선호 — 사용자가 이전에 거절하며 알려준 규칙. 외부 행동 전에 반드시 따른다]\n" + learned)
    result = drive({"messages": [HumanMessage(first)]})
    # Self-check: small local models tend to stop early. Look only at structural
    # gaps in this run's own record (never at expected answers) and ask the
    # agent to finish them, at most MAX_SELF_CHECKS times.
    for round_no in range(1, int(os.getenv("PREP_SELF_CHECKS", str(MAX_SELF_CHECKS))) + 1):
        gaps = completion_gaps(sc, store, workspace, t0, proposed)
        if not gaps:
            break
        store.audit("self_check", round=round_no, gaps=gaps)
        emit("self_check", gaps)
        if result.get("aborted"):
            break
        result = drive({"messages": [HumanMessage(self_check_message(gaps))]})

    # Fallback outside the model: a reason the user typed must not be lost just because the model forgot to save it.
    for reason in unlearned_rejections(store.read_audit()):
        text = prof.read_text(encoding="utf-8")
        if LEARNED_HEADER not in text:
            text = text.rstrip() + f"\n\n{LEARNED_HEADER}\n"
        prof.write_text(text.rstrip() + f"\n- {reason} (거절 사유 원문, {store.now.date().isoformat()})\n", encoding="utf-8")
        store.audit("preference_saved", preference=reason, by="runner_fallback")
    if appended:
        prof.write_text(prof.read_text(encoding="utf-8").replace("\n\n" + extra_profile.strip() + "\n", "\n", 1),
                        encoding="utf-8")
    final_text = _message_text(result["messages"][-1])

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
    (run_dir / "messages.json").write_text(json.dumps(_dump_messages(result["messages"]), ensure_ascii=False, indent=1),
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
