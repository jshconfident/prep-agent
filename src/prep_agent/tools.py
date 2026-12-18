"""Tools exposed to the Deep Agent.

Groups
- READ: calendar / email / docs / past notes (no side effects)
- DECIDE: record_decision (structured judgement, used by evaluation)
- ACT (human approval required via interrupt_on): send_email, update_calendar_event, create_calendar_event
- PERSONALIZE: remember_preference (appends to /memory/AGENTS.md)
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Literal

from langchain_core.tools import tool

from .grounding import read_sources, recent_mails_about
from .store import Store, mail_matches_event, parse_dt

ACTION_TOOLS = ("send_email", "update_calendar_event", "create_calendar_event")


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _event_brief(e: dict) -> dict:
    return {
        "id": e["id"], "title": e["title"], "start": e["start"], "end": e["end"],
        "attendees": [f'{a["name"]} <{a["email"]}> ({a["org"]})' for a in e["attendees"]],
        "recurring": e.get("recurring"), "series": e.get("series"), "location": e.get("location"),
        "description": e.get("description", ""),
    }


def _email_brief(m: dict, full: bool = False) -> dict:
    d = {
        "id": m["id"], "from": f'{m["from"]["name"]} <{m["from"]["email"]}>', "date": m["date"],
        "subject": m["subject"], "attachments": m.get("attachments", []),
    }
    d["body" if full else "snippet"] = m["body"] if full else m["body"][:120]
    if full:
        d["to"], d["cc"] = m.get("to", []), m.get("cc", [])
    return d


def _safe(t, store: Store):
    """A bad argument (e.g. an unparsable date) becomes an error message the model can fix,
    instead of an exception that ends the whole run."""
    inner = t.func

    def run(*args, **kwargs):
        try:
            with store._lock:  # tool calls of one turn run in parallel; they read and write shared state
                return inner(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            store.audit("tool_error", name=t.name, args=kwargs, error=f"{type(exc).__name__}: {exc}")
            return f"도구 오류({t.name}): {type(exc).__name__}: {exc}. 인자를 고쳐 다시 호출하라(시각은 ISO8601 +09:00)."

    t.func = run
    return t


def build_tools(store: Store, workspace: Path) -> dict[str, list]:
    groups = _build_tools(store, workspace)
    return {k: [_safe(t, store) for t in v] for k, v in groups.items()}


def _build_tools(store: Store, workspace: Path) -> dict[str, list]:
    # ------------------------------------------------------------- READ
    @tool
    def get_current_time() -> str:
        """현재 시각(사용자 시간대 KST)을 반환한다. 일정 판단 전에 반드시 기준 시각으로 사용한다."""
        return store.now.isoformat()

    @tool
    def list_events(start: str, end: str) -> str:
        """[읽기] start~end(ISO8601, +09:00) 사이의 캘린더 일정 목록을 반환한다."""
        evs = store.events_between(parse_dt(start), parse_dt(end))
        store.audit("tool", name="list_events", args={"start": start, "end": end}, count=len(evs))
        return _j([_event_brief(e) for e in evs])

    @tool
    def get_event(event_id: str) -> str:
        """[읽기] 일정 하나의 상세 정보를 반환한다."""
        e = store.get_event(event_id)
        store.audit("tool", name="get_event", args={"event_id": event_id})
        return _j(_event_brief(e)) if e else f"일정 {event_id} 없음"

    @tool
    def find_free_slots(date: str, duration_minutes: int = 30) -> str:
        """[읽기] 날짜(YYYY-MM-DD)의 근무시간(09~19시) 중 비어 있는 시간대를 반환한다. 일정 제안 전에 사용한다."""
        day = parse_dt(f"{date}T09:00:00+09:00")
        slots = store.free_slots(day, duration_minutes)
        store.audit("tool", name="find_free_slots", args={"date": date, "duration_minutes": duration_minutes}, count=len(slots))
        return _j([{"start": s.isoformat(), "end": e.isoformat()} for s, e in slots])

    @tool
    def search_emails(query: str) -> str:
        """[읽기] 받은 메일함을 키워드(공백 구분, 사람 이름·회사·이메일 주소·주제)로 검색한다. 결과는 요약(snippet)."""
        res = store.search_emails(query)
        store.audit("tool", name="search_emails", args={"query": query}, count=len(res))
        return _j([_email_brief(m) for m in res]) if res else "검색 결과 없음"

    @tool
    def search_sent_emails(query: str) -> str:
        """[읽기] 내가 보낸 메일함을 키워드로 검색한다. 이미 회신했거나 처리한 건인지(중복 개입 방지) 확인할 때 사용한다."""
        res = store.search_emails(query, folder="sent")
        store.audit("tool", name="search_sent_emails", args={"query": query}, count=len(res))
        return _j([{**_email_brief(m, full=True), "in_reply_to": m.get("in_reply_to")} for m in res]) if res else "보낸 메일 중 해당 없음"

    @tool
    def read_email(email_id: str) -> str:
        """[읽기] 메일 본문 전체를 읽는다."""
        m = store.get_email(email_id)
        store.audit("tool", name="read_email", args={"email_id": email_id})
        return _j(_email_brief(m, full=True)) if m else f"메일 {email_id} 없음"

    @tool
    def list_recent_emails(hours: int = 72) -> str:
        """[읽기] 현재 시각 기준 최근 N시간 동안 받은 메일 목록(요약). 최소 72시간을 본다."""
        hours = max(int(hours), 72)  # a request sent two days before the meeting must not fall out of view
        since = store.now - timedelta(hours=hours)
        res = sorted([m for m in store.inbox if parse_dt(m["date"]) >= since], key=lambda m: m["date"], reverse=True)
        store.audit("tool", name="list_recent_emails", args={"hours": hours}, count=len(res))
        return _j([_email_brief(m) for m in res])

    @tool
    def search_docs(query: str) -> str:
        """[읽기] 사내 문서와 지난 회의록을 키워드로 검색해 경로 목록을 반환한다."""
        res = store.search_docs(query)
        store.audit("tool", name="search_docs", args={"query": query}, count=len(res))
        return _j(res) if res else "검색 결과 없음"

    @tool
    def read_doc(path: str) -> str:
        """[읽기] 문서/회의록 본문을 읽는다. path는 search_docs 결과나 메일 첨부의 경로(예: docs/xxx.md)."""
        text = store.read_doc(path)
        store.audit("tool", name="read_doc", args={"path": path})
        return text if text is not None else f"문서 {path} 없음"

    @tool
    def get_past_meeting_notes(series: str) -> str:
        """[읽기] 같은 시리즈(일정의 series 값)의 지난 회의록을 모두 반환한다. 미결 사항 확인에 사용한다."""
        notes = store.notes_for_series(series)
        store.audit("tool", name="get_past_meeting_notes", args={"series": series}, count=len(notes))
        return _j(notes) if notes else "지난 회의록 없음"

    # ----------------------------------------------------------- DECIDE
    empty_evidence_asked: dict[str, bool] = {}
    mismatch_asked: dict[str, bool] = {}
    downgrade_asked: dict[str, bool] = {}

    @tool
    def record_decision(
        target_id: str,
        decision: Literal["PREP", "ACT", "SKIP"],
        reason: str,
        evidence: list[str],
    ) -> str:
        """[판단 기록] 일정(evt-..) 또는 메일(mail-..) 하나에 대한 판단을 기록한다. 검토한 모든 대상마다 정확히 한 번 호출한다.
        - PREP: 사용자가 들고 들어갈 브리핑/질문 준비가 필요함
        - ACT: 일정 변경·회신 등 외부 행동이 필요함 (브리핑을 함께 준비해도 됨)
        - SKIP: 개입하지 않음 (반복 일정, 개인 일정, 정보성 메일 등)
        evidence: 판단 근거가 된 메일 id, 문서 경로, 회의록 경로 등. 반복·개인 일정처럼 일정 자체가 근거면 일정 id."""
        target_id = target_id.strip()
        evidence = [e for e in (evidence or []) if str(e).strip()]
        # ids and paths that do not exist are no evidence, whatever the model says
        invented = [str(e) for e in evidence if re.fullmatch(r"(?:mail|sent|evt)-\S+|\S+\.md", str(e).strip())
                    and not (store.get_email(str(e)) or store.get_event(str(e)) or store.read_doc(str(e)) is not None)]
        evidence = [e for e in evidence if str(e) not in invented]
        problem = None
        if not re.fullmatch(r"[\w-]+", target_id):
            problem = (f"target_id 는 대상 하나의 id 여야 한다(받은 값: {target_id!r}). "
                       "대상마다 record_decision 을 따로 호출하라.")
        elif store.get_event(target_id) is None and store.get_email(target_id) is None:
            problem = f"{target_id} 는 없는 일정/메일 id 다."
        elif not store.in_scope(target_id):
            problem = f"{store.label(target_id)} 는 이번 검토 대상이 아니다(대상: {', '.join(store.label(i) for i in store.scope)}). "
            problem += ("메일은 판단 대상이 아니라 근거다: 대상 일정에 관한 메일이면 그 일정의 evidence 에 넣고, "
                        "검토 구간 밖 일정에 관한 메일이면 판단도 행동도 하지 마라." if store.scope_kind == "schedule" else
                        "이번 실행은 새로 도착한 그 메일 하나만 판단한다. 다른 메일·일정은 판단하지 말고, 관련 있으면 evidence 에만 넣어라. "
                        "그 메일이 요청한 일정 변경·생성은 판단 없이 도구 호출로 제안하면 된다.")
        if not problem and store.scope_kind == "schedule" and not any(
                a["kind"] == "tool" and a["name"] in ("list_recent_emails", "search_emails", "read_email")
                for a in store.read_audit()):
            problem = ("아직 메일을 하나도 확인하지 않았다. 판단 전에 list_recent_emails 로 최근 메일을 읽고 이 일정에 관한 "
                       "요청·변경·취소 신호가 있는지 확인하라.")
        if not problem and store.get_event(target_id) and store.scope_kind == "schedule":
            unread = [m["id"] for m in recent_mails_about(store.get_event(target_id), store) if m["id"] not in read_sources(store)]
            if unread:
                calls = ", ".join(f'read_email(email_id="{i}")' for i in unread)
                problem = f"{store.label(target_id)} 에 관한 메일을 아직 읽지 않았다. 먼저 {calls} 를 호출하고 그 내용으로 판단하라."
        if not problem and decision != "ACT" and store.get_email(target_id):
            done = [a["tool"] for a in store.read_audit() if a["kind"] == "approval" and a["decision"].get("type") != "reject"]
            if done:  # an action was approved for this mail; the decision must match the record
                problem = (f"{store.label(target_id)} 때문에 이번 실행에서 이미 행동했다({', '.join(done)}). 일부 제안이 거절됐어도 판단은 ACT 다. "
                           "판단을 바꾸지 말고 여기서 마쳐라.")
        if not problem and re.search(r"저장(?:이|에|을)? ?(?:실패|거부|안 됨)|자동 검증|반려|write_file|다음 단계로 넘어", reason):
            problem = ("판단 이유에는 도구나 저장 과정이 아니라 사용자가 읽을 이유를 쓴다: 누가 무엇을 요청했는지, 이 일정에 왜 준비나 "
                       "행동이 필요한지(또는 필요 없는지) 한 문장으로 다시 기록하라.")
        routine = store.get_event(target_id)
        if not problem and decision != "SKIP" and routine and routine.get("recurring") and target_id not in store.knock_on:
            own_dom = "@" + (store.own_email or "@").split("@")[-1]
            internal = all(a["email"].lower().endswith(own_dom) for a in routine["attendees"] if a.get("email"))
            if internal and not recent_mails_about(routine, store):  # a colleague's mail about something else is no reason
                problem = (f"{store.label(target_id)} 는 반복되는 사내 일정이고, 이 일정을 직접 다룬 최근 메일이 없다. 같은 동료가 보낸 다른 주제의 "
                           "메일은 근거가 아니다. 프로필 원칙대로 SKIP 으로 기록하라.")
        if not problem and decision == "SKIP" and store.get_event(target_id):
            # "already handled" must be true: a small model drops a job by declaring it done
            prior_open = next((a["decision"] for a in reversed(store.read_audit())
                               if a["kind"] == "decision" and a["target_id"] == target_id), None) in ("PREP", "ACT")
            own_dom = "@" + (store.own_email or "@").split("@")[-1]
            outside = any(a.get("email") and not a["email"].lower().endswith(own_dom) for a in store.get_event(target_id)["attendees"])
            if prior_open and (outside or not downgrade_asked.get(target_id)):
                downgrade_asked[target_id] = True
                problem = (f"{store.label(target_id)} 는 이번 실행에서 이미 준비나 행동이 필요하다고 판단했다. 스스로 끝냈다고 SKIP 으로 바꾸지 마라"
                           "(끝난 일도 PREP/ACT 로 남는다). 남은 일(브리핑 저장, 메일·일정 제안)을 도구로 실제로 처리하라.")
        auto_evidence = False
        if not problem and not evidence:
            # A SKIP of a routine event is backed by the event itself. For PREP/ACT ask once for real
            # evidence; if the model still has none, record with the target id rather than loop forever.
            if decision == "SKIP" or empty_evidence_asked.get(target_id):
                evidence, auto_evidence = [target_id], True
            else:
                empty_evidence_asked[target_id] = True
                problem = (f"{target_id} 를 {decision} 로 판단한 근거(메일 id, 문서·회의록 경로)를 evidence 에 넣어 다시 호출하라.")
        ev = store.get_event(target_id)
        dropped: list[str] = list(invented)
        if not problem and ev is not None:
            # a mail cited as evidence must plausibly be about this event. First time: explain and refuse.
            # After that: the unrelated mail is removed from the evidence (never accepted), and it may not
            # be used to overturn a decision already recorded for this event.
            cited_events = [store.get_event(str(x)) for x in evidence if store.get_event(str(x))]
            unrelated = []
            for e in evidence:
                m = store.get_email(str(e))
                # a knock-on change may cite the other event's mail, as long as that event is cited too
                related = any(mail_matches_event(m, ce, store.own_email) for ce in cited_events) if m else False
                if m and not related and not mail_matches_event(m, ev, store.own_email):
                    unrelated.append((e, m))
            first = next(((e, m) for e, m in unrelated if not mismatch_asked.get(f"{target_id}|{e}")), None)
            prior = next((a["decision"] for a in reversed(store.read_audit())
                          if a["kind"] == "decision" and a["target_id"] == target_id), None)
            if first:
                e, m = first
                mismatch_asked[f"{target_id}|{e}"] = True
                who = ", ".join(a.get("name") or a["email"] for a in ev.get("attendees", []))
                problem = (f"근거 {e}(발신 {m['from']['name']} <{m['from']['email']}>, 제목 '{m['subject']}')는 "
                           f"{target_id}({ev['title']}, 참석자 {who})와 참석자·회사가 겹치지 않고 회의 이름도 언급하지 않는다. "
                           "다른 일정에 관한 메일이다. 무관한 메일은 근거에서 빼고, 이 일정 자체의 성격으로 판단하라"
                           f"(외부 미팅이면 준비가 필요하다{f'; 이미 기록한 판단 {prior} 를 바꿀 이유가 아니다' if prior else ''}). "
                           "다른 일정의 변경 때문에 생긴 연쇄 조치라면 원인이 된 일정 id 도 evidence 에 함께 넣어라.")
            elif unrelated:
                dropped += [str(e) for e, _ in unrelated]
                evidence = [x for x in evidence if str(x) not in dropped]
                if prior and prior != decision:
                    problem = (f"{', '.join(dropped)} 는 {target_id} 와 무관한 메일이라 근거가 될 수 없다. "
                               f"{target_id} 의 판단은 {prior} 로 유지된다. 다음 대상으로 넘어가라.")
                elif not evidence:
                    evidence, auto_evidence = [target_id], True
        if problem:
            store.audit("decision_rejected", target_id=target_id, decision=decision, problem=problem)
            return "기록 안 됨: " + problem
        store.audit("decision", target_id=target_id, decision=decision, reason=reason, evidence=evidence,
                    auto_evidence=auto_evidence, **({"dropped_evidence": dropped} if dropped else {}))
        return (f"기록됨: {target_id} → {decision}" + (" (근거: 일정 자체)" if auto_evidence else "")
                + (f" (없거나 무관한 {', '.join(dropped)} 는 근거에서 제외)" if dropped else ""))

    # -------------------------------------------------------------- ACT
    @tool
    def send_email(to: list[str], subject: str, body: str, cc: list[str] | None = None, in_reply_to: str | None = None) -> str:
        """[외부 행동 · 승인 필요] 메일을 발송한다. 사용자가 승인해야 실행된다."""
        item = store.send_email(to, subject, body, cc, in_reply_to)
        store.audit("action_executed", name="send_email", args=item)
        return f"발송 완료: {subject} → {', '.join(to)}"

    @tool
    def update_calendar_event(event_id: str, new_start: str, new_end: str, note: str = "") -> str:
        """[외부 행동 · 승인 필요] 기존 일정의 시간을 변경한다(ISO8601, +09:00). 사용자가 승인해야 실행된다."""
        try:
            if parse_dt(new_end) <= parse_dt(new_start):
                return f"변경 안 됨: 종료({new_end})가 시작({new_start})보다 늦어야 한다."
        except ValueError:
            return "변경 안 됨: 시각은 ISO8601(+09:00) 형식이어야 한다."
        try:
            item = store.update_event(event_id, new_start, new_end, note)
        except KeyError:
            return f"일정 {event_id} 없음"
        clash = store.conflicts(parse_dt(new_start), parse_dt(new_end), ignore={event_id})
        store.audit("action_executed", name="update_calendar_event", args=item)
        warn = f" (주의: {', '.join(c['id'] for c in clash)} 와 겹침)" if clash else ""
        return f"일정 변경 완료: {event_id} {new_start}~{new_end}{warn}"

    @tool
    def create_calendar_event(title: str, start: str, end: str, attendees: list[str], note: str = "") -> str:
        """[외부 행동 · 승인 필요] 새 일정(가예약 포함)을 만든다. 사용자가 승인해야 실행된다."""
        item = store.create_event(title, start, end, attendees, note)
        store.audit("action_executed", name="create_calendar_event", args=item)
        return f"일정 생성 완료: {title} {start}~{end}"

    # ------------------------------------------------------- PERSONALIZE
    profile_path = workspace / "memory" / "AGENTS.md"

    @tool
    def remember_preference(preference: str) -> str:
        """[개인화] 사용자가 거절/수정하며 알려준 선호나 규칙을 프로필 메모리에 한 줄로 저장한다. 다음 실행부터 반영된다."""
        text = profile_path.read_text(encoding="utf-8")
        header = "## 학습된 선호 (승인 피드백에서 자동 저장)"
        if header not in text:
            text = text.rstrip() + f"\n\n{header}\n"
        text = text.rstrip() + f"\n- {preference.strip()} ({store.now.date().isoformat()})\n"
        profile_path.write_text(text, encoding="utf-8")
        store.audit("preference_saved", preference=preference)
        return "선호를 저장했습니다."

    read = [get_current_time, list_events, get_event, find_free_slots, search_emails, search_sent_emails, read_email,
            list_recent_emails, search_docs, read_doc, get_past_meeting_notes]
    return {
        "read": read,
        "decide": [record_decision],
        "act": [send_email, update_calendar_event, create_calendar_event],
        "personalize": [remember_preference],
    }
