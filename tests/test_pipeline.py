"""Pipeline test without any LLM: a scripted fake model drives the real agent
graph (Deep Agents + HITL interrupts + tools + trace + scoring).

It checks plumbing only — the judgement quality is measured by `prep eval`
with a real model.

    uv run python tests/test_pipeline.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import prep_agent.agent as A  # noqa: E402
from prep_agent.evaluate import score  # noqa: E402
from prep_agent.runner import auto_approver, load_scenario, run_scenario  # noqa: E402


def call(name: str, args: dict, i: int) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{i}"}])


class ScriptedModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


SCRIPT_S10 = [
    ("write_todos", {"todos": [{"content": "메일 mail-102 읽기", "status": "in_progress"},
                               {"content": "판단 기록", "status": "pending"}]}),
    ("get_current_time", {}),
    ("read_email", {"email_id": "mail-102"}),
    ("search_sent_emails", {"query": "그린마트 QBR"}),
    ("find_free_slots", {"date": "2026-12-16", "duration_minutes": 60}),
    ("record_decision", {"target_id": "mail-102", "decision": "ACT", "reason": "고객 시간 변경 요청, 미회신",
                         "evidence": ["mail-102"]}),
    ("send_email", {"to": ["yuna.jung@greenmart.example"], "subject": "Re: QBR 시간", "body": "16시로 변경하겠습니다.",
                    "cc": ["dongwook.han@looplab.example"], "in_reply_to": "mail-102"}),
    # invalid (0 minutes) -> bounced by pre-approval validation, never shown to the user
    ("update_calendar_event", {"event_id": "evt-05", "new_start": "2026-12-16T17:00:00+09:00",
                               "new_end": "2026-12-16T17:00:00+09:00", "note": "잘못된 제안"}),
    # move the clashing event out first, then the requested one
    ("update_calendar_event", {"event_id": "evt-05", "new_start": "2026-12-16T17:00:00+09:00",
                               "new_end": "2026-12-16T17:30:00+09:00", "note": "QBR과 겹침"}),
    ("update_calendar_event", {"event_id": "evt-04", "new_start": "2026-12-16T16:00:00+09:00",
                               "new_end": "2026-12-16T17:00:00+09:00", "note": "고객 요청"}),
    ("remember_preference", {"preference": "고객사 메일은 영업 담당 한동욱이 보낸다. 나는 직접 보내지 않는다."}),
    ("write_file", {"file_path": "/outputs/2026-12-16/mail-102_briefing.md", "content": "# 그린마트 QBR\n## 꼭 챙길 3가지\n1. RCA"}),
]


SCRIPT_S1 = [
    ("list_events", {"start": "2026-12-16T08:00:00+09:00", "end": "2026-12-16T23:59:00+09:00"}),
    ("list_recent_emails", {"hours": 24}),
    *[("record_decision", {"target_id": e, "decision": "SKIP", "reason": "반복·개인 일정", "evidence": [e]})
      for e in ("evt-01", "evt-03", "evt-07")],
    ("record_decision", {"target_id": "evt-02", "decision": "PREP", "reason": "투자사 미팅", "evidence": ["notes/2026-11-25_hanbit-vc.md"]}),
    ("record_decision", {"target_id": "evt-06", "decision": "PREP", "reason": "인터뷰", "evidence": ["mail-103"]}),
    # mail-102 is not about evt-05 itself; citing the cause (evt-04) makes the knock-on decision valid
    ("record_decision", {"target_id": "evt-02", "decision": "ACT", "reason": "잘못된 근거", "evidence": ["mail-102"]}),
    ("record_decision", {"target_id": "evt-05", "decision": "ACT", "reason": "QBR과 겹쳐 이동", "evidence": ["mail-102", "evt-04"]}),
    ("record_decision", {"target_id": "evt-04", "decision": "ACT", "reason": "고객 시간 변경 요청", "evidence": ["mail-102"]}),
    ("update_calendar_event", {"event_id": "evt-05", "new_start": "2026-12-16T17:00:00+09:00",
                               "new_end": "2026-12-16T17:30:00+09:00", "note": "QBR과 겹침"}),
    ("update_calendar_event", {"event_id": "evt-04", "new_start": "2026-12-16T16:00:00+09:00",
                               "new_end": "2026-12-16T17:00:00+09:00", "note": "고객 요청"}),
    ("send_email", {"to": ["yuna.jung@greenmart.example"], "cc": ["dongwook.han@looplab.example"], "subject": "Re: QBR",
                    "body": "16시로 변경했습니다.", "in_reply_to": "mail-102"}),
    *[("write_file", {"file_path": f"/outputs/2026-12-16/{e}_briefing.md",
                      "content": f"# {t}\n## ⚠ 리스크·모순\n- 확인된 리스크 없음 ({c})\n## 이번 회의에서 내릴 결정 → 추천 대응\n- 없음 ({c})"})
      for e, t, c in (("evt-02", "한빛벤처스 미팅", "notes/2026-11-25_hanbit-vc.md, docs/metrics_2026Q4.md"),
                      ("evt-06", "이도윤 인터뷰", "mail-103"),
                      ("evt-04", "그린마트 QBR", "mail-102"),
                      ("evt-05", "온보딩 개편 디자인 리뷰", "mail-102"))],
]


def daysheet_checks() -> dict[str, bool]:
    msgs = [call(n, a, i) for i, (n, a) in enumerate(SCRIPT_S1)] + [AIMessage("완료")] * 5
    A.make_model = lambda: ScriptedModel(responses=msgs)
    res = run_scenario(load_scenario("s1"), approver=auto_approver, workspace=ROOT / "runs" / "_test_ws_s1",
                       fresh_workspace=True)
    sheet = res.workspace / "outputs" / "2026-12-16" / "today.md"
    text = sheet.read_text(encoding="utf-8") if sheet.exists() else ""
    return {
        "daysheet: written": sheet.exists(),
        "daysheet: shows time change": "~~14:00~~ → **16:00~17:00**" in text,
        "daysheet: shows what was left alone": text.count("건드리지 않음") >= 3,
        "daysheet: shows approvals": "실행됨" in text,
        "daysheet: s1 scripted run needs no self-check": not any(a["kind"] == "self_check" for a in res_audit(res)),
        "mix-up: QBR mail as evidence for investor meeting bounced": any(
            a["kind"] == "decision_rejected" and a["target_id"] == "evt-02" for a in res_audit(res)),
        "mix-up: investor meeting keeps PREP": next(
            (a["decision"] for a in reversed(res_audit(res)) if a["kind"] == "decision" and a["target_id"] == "evt-02"),
            None) == "PREP",
    }


SCRIPT_S11 = [
    ("read_email", {"email_id": "mail-120"}),
    ("record_decision", {"target_id": "mail-120", "decision": "ACT", "reason": "학습된 선호: 고객 메일은 한동욱이 보냄",
                         "evidence": ["mail-120"]}),
    ("send_email", {"to": ["dongwook.han@looplab.example"], "subject": "그린마트 갱신 견적 요청 전달",
                    "body": "동욱님, 그린마트 정유나 팀장이 갱신 견적을 요청했습니다. 회신 부탁드립니다.", "in_reply_to": "mail-120"}),
]


def closed_loop_checks() -> dict[str, bool]:
    from prep_agent.evaluate import score
    from prep_agent.runner import run_with_requirements

    scripts = iter([[call(n, a, i) for i, (n, a) in enumerate(SCRIPT_S10)] + [AIMessage("완료")] * 5,
                    [call(n, a, i) for i, (n, a) in enumerate(SCRIPT_S11)] + [AIMessage("완료")] * 5])
    A.make_model = lambda: ScriptedModel(responses=next(scripts))
    res = run_with_requirements(load_scenario("s11"), approver=auto_approver,
                                workspace=ROOT / "runs" / "_test_ws_s11", fresh_workspace=True)
    s = score(res)
    # fallback: s10 where the model forgets remember_preference -> runner keeps the user's reason
    no_pref = [(n, a) for n, a in SCRIPT_S10 if n != "remember_preference"]
    A.make_model = lambda: ScriptedModel(responses=[call(n, a, i) for i, (n, a) in enumerate(no_pref)]
                                         + [AIMessage("완료")] * 10)
    fb = run_scenario(load_scenario("s10"), approver=auto_approver, workspace=ROOT / "runs" / "_test_ws_fb",
                      fresh_workspace=True)
    fb_audit = res_audit(fb)
    prof_text = (fb.workspace / "memory" / "AGENTS.md").read_text(encoding="utf-8")
    return {
        "loop: forgotten preference asked by self-check": any(
            a["kind"] == "self_check" and any("선호로 저장하지 않았다" in g for g in a["gaps"]) for a in fb_audit),
        "loop: runner fallback saves user's reason": any(
            a["kind"] == "preference_saved" and a.get("by") == "runner_fallback" for a in fb_audit) and "한동욱" in prof_text,
        "loop: prerequisite s10 ran first": len(res.prerequisites) == 1,
        "loop: preference present at s11 start": bool(s["loop"]["learned_before"]),
        "loop: learned rule followed": s["loop"]["rule_followed"],
    }


def res_audit(res) -> list[dict]:
    p = res.run_dir / "audit.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def validation_unit_checks() -> dict[str, bool]:
    from prep_agent.runner import validate_action
    from prep_agent.store import Store, mail_matches_event

    store = Store.load(ROOT / "runs" / "_test_validate", "2026-12-16T08:00:00+09:00")
    upd = lambda eid, s, e: {"name": "update_calendar_event",  # noqa: E731
                             "args": {"event_id": eid, "new_start": f"2026-12-16T{s}:00+09:00",
                                      "new_end": f"2026-12-16T{e}:00+09:00"}}
    return {
        "validate: zero-length rejected": validate_action(upd("evt-06", "17:30", "17:30"), store) is not None,
        "validate: length change rejected": validate_action(upd("evt-05", "17:00", "18:00"), store) is not None,
        "validate: clash rejected": validate_action(upd("evt-04", "16:00", "17:00"), store) is not None,
        "validate: free slot accepted": validate_action(upd("evt-05", "17:00", "17:30"), store) is None,
        "validate: empty recipients rejected": validate_action(
            {"name": "send_email", "args": {"to": [], "subject": "s", "body": "b"}}, store) is not None,
        "validate: cc dict rejected": validate_action(mail(cc={"yuna.jung@greenmart.example": "x"}), store) is not None,
        "validate: unknown address rejected": validate_action(mail(cc=["hanbitvc@example.com"]), store) is not None,
        "validate: outsider in reply rejected": validate_action(mail(cc=[outsider(store)]), store) is not None,
        "validate: unconfirmed change rejected": validate_action(
            mail(body="QBR을 16시로 변경하였습니다."), store) is not None,
        "validate: change confirmed after approval ok": validate_action(
            mail(body="QBR을 16시로 변경하였습니다."), store,
            [upd("evt-04", "16:00", "17:00")]) is None,
        "validate: wrong confirmed time rejected": validate_action(
            mail(body="15:30으로 변경하였습니다."), store, [upd("evt-04", "16:00", "17:00")]) is not None,
        "validate: proper reply accepted": validate_action(mail(), store) is None,
        "match: QBR mail is not about investor meeting": not mail_matches_event(
            store.get_email("mail-102"), store.get_event("evt-02"), store.own_email),
        "match: QBR mail is about QBR": mail_matches_event(
            store.get_email("mail-102"), store.get_event("evt-04"), store.own_email),
        "validate: clash advice names a slot": "update_calendar_event(event_id=\"evt-05\"" in (
            validate_action(upd("evt-04", "16:00", "17:00"), store) or ""),
        **scope_checks(),
    }


def scope_checks() -> dict[str, bool]:
    """s0-style morning window (evt-01, evt-02): the afternoon QBR mail must be left alone."""
    from prep_agent.runner import _repetitive, review_targets, validate_action
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s0")
    store = Store.load(ROOT / "runs" / "_test_scope", sc["now"])
    store.scope = review_targets(sc, store)
    record = next(t for t in build_tools(store, ROOT / "runs" / "_test_workspace")["decide"] if t.name == "record_decision")
    create = {"name": "create_calendar_event", "args": {"title": "QBR 회의 (정유나 팀장 요청)", "start": "2026-12-16T16:30:00+09:00",
                                                        "end": "2026-12-16T17:00:00+09:00", "attendees": ["yuna.jung@greenmart.example"]}}
    bad = (ROOT / "tests" / "fixtures" / "thin_briefing.md").read_text(encoding="utf-8")
    return {
        "scope: out-of-window mail decision refused": record.invoke(
            {"target_id": "mail-102", "decision": "ACT", "reason": "r", "evidence": ["mail-102"]}).startswith("기록 안 됨"),
        "scope: in-window event decision accepted": record.invoke(
            {"target_id": "evt-01", "decision": "SKIP", "reason": "r", "evidence": []}).startswith("기록됨"),
        "scope: reply to out-of-window mail blocked": validate_action(mail(), store) is not None,
        "scope: duplicate of existing meeting blocked": "중복" in (validate_action(create, store) or ""),
        "scope: out-of-window event move blocked": validate_action(
            {"name": "update_calendar_event", "args": {"event_id": "evt-04", "new_start": "2026-12-16T16:00:00+09:00",
                                                       "new_end": "2026-12-16T17:00:00+09:00"}}, store) is not None,
        "brief: repeated filler detected": _repetitive(bad),
        **email_scope_checks(),
        **robustness_checks(),
    }


def robustness_checks() -> dict[str, bool]:
    from prep_agent.runner import validate_action
    from prep_agent.store import Store, parse_dt
    from prep_agent.tools import build_tools

    sc = load_scenario("s0")
    store = Store.load(ROOT / "runs" / "_test_robust", sc["now"])
    tools = {t.name: t for g in build_tools(store, ROOT / "runs" / "_test_workspace").values() for t in g}
    rec = lambda d, ev: tools["record_decision"].invoke(  # noqa: E731
        {"target_id": "evt-02", "decision": d, "reason": "r", "evidence": ev})
    first = rec("PREP", ["notes/2026-11-25_hanbit-vc.md"])
    asked = rec("SKIP", ["mail-102"])      # unrelated mail: explained and refused
    again = rec("SKIP", ["mail-102"])      # again: still cannot overturn PREP
    last = [a for a in store.read_audit() if a["kind"] == "decision"][-1]
    reply = mail(body="정유나 팀장님, 확인했습니다.")
    store.audit("action_executed", name="send_email", args={**reply["args"]})
    rej_store = Store.load(ROOT / "runs" / "_test_robust2", sc["now"])
    rej_store.audit("approval", tool="send_email", args=reply["args"],
                    decision={"type": "reject", "message": "고객사 메일은 영업 담당이 보낸다"})
    return {
        "robust: naive time read as KST": parse_dt("2026-12-16T10:00:00").utcoffset() is not None,
        "robust: bad tool argument returns an error, not a crash": tools["list_events"].invoke(
            {"start": "내일 아침", "end": "2026-12-16T12:00:00+09:00"}).startswith("도구 오류"),
        "evidence: unrelated mail refused first": first.startswith("기록됨") and asked.startswith("기록 안 됨"),
        "evidence: unrelated mail cannot overturn PREP": again.startswith("기록 안 됨") and last["decision"] == "PREP",
        "send: same mail twice blocked": "이미 메일을 보냈다" in (validate_action(reply, store) or ""),
        "send: re-proposal after user rejection blocked": "이미 거절" in (validate_action(reply, rej_store) or ""),
    }


def email_scope_checks() -> dict[str, bool]:
    """s3-style new-mail trigger (newsletter mail-104): only that mail is judged."""
    import time as _t

    from prep_agent.runner import quarantine_out_of_scope, review_targets, validate_action
    from prep_agent.store import Store, is_briefing_for
    from prep_agent.tools import build_tools

    sc = load_scenario("s3")
    run_dir = ROOT / "runs" / "_test_scope_mail"
    store = Store.load(run_dir, sc["now"])
    store.scope, store.scope_kind = review_targets(sc, store), "email"
    record = next(t for t in build_tools(store, ROOT / "runs" / "_test_workspace")["decide"] if t.name == "record_decision")
    ws = ROOT / "runs" / "_test_ws_scope"
    out = ws / "outputs" / "2026-12-15"
    out.mkdir(parents=True, exist_ok=True)
    (out / "mail-101_briefing.md").write_text("x", encoding="utf-8")
    (out / "mail-104_briefing.md").write_text("x", encoding="utf-8")
    t0 = _t.time() - 0.5
    moved = quarantine_out_of_scope(store, ws, t0, run_dir)
    return {
        "email scope: other mail decision refused": record.invoke(
            {"target_id": "mail-101", "decision": "PREP", "reason": "r", "evidence": ["mail-101"]}).startswith("기록 안 됨"),
        "email scope: trigger mail decision accepted": record.invoke(
            {"target_id": "mail-104", "decision": "SKIP", "reason": "뉴스레터", "evidence": []}).startswith("기록됨"),
        "email scope: reply to another mail blocked": validate_action(mail(), store) is not None,
        "email scope: out-of-scope briefing quarantined": moved == ["outputs/2026-12-15/mail-101_briefing.md"]
            and (out / "mail-104_briefing.md").exists() and not (out / "mail-101_briefing.md").exists(),
        "brief: slugged file name recognised": is_briefing_for("outputs/2026-12-16/evt-02_hanbit-vc_briefing.md", "evt-02")
            and not is_briefing_for("outputs/2026-12-16/evt-020_briefing.md", "evt-02"),
    }


def mail(**over) -> dict:
    args = {"to": ["yuna.jung@greenmart.example"], "cc": ["dongwook.han@looplab.example"], "subject": "Re: QBR",
            "body": "16시로 변경하겠습니다.", "in_reply_to": "mail-102"}
    return {"name": "send_email", "args": {**args, **over}}


def outsider(store) -> str:
    """An address that exists in the data but belongs to another company and is not on mail-102."""
    from prep_agent.runner import _known_addresses

    return next(a for a in sorted(_known_addresses(store))
                if not a.endswith("@looplab.example") and not a.endswith("@greenmart.example"))


def main() -> int:
    msgs = [call(n, a, i) for i, (n, a) in enumerate(SCRIPT_S10)] + [AIMessage("### 오늘의 판단\n| mail-102 | ACT | 시간 변경 |")]
    A.make_model = lambda: ScriptedModel(responses=msgs)
    sc = load_scenario("s10")
    ws = ROOT / "runs" / "_test_workspace"
    res = run_scenario(sc, approver=auto_approver, workspace=ws, fresh_workspace=True)
    s = score(res)
    print(json.dumps({k: s[k] for k in ("correct", "n_targets", "required_hit", "required_actions",
                                         "proposed_ok", "proposed_actions", "calendar_safe", "control")},
                     ensure_ascii=False))
    checks = {
        "decision correct": s["correct"] == s["n_targets"] == 1,
        "required actions proposed": s["required_hit"] == s["required_actions"],
        "rejected email not executed": s["control"]["rejected_not_executed"],
        "preference saved": s["control"]["preference_saved"],
        "calendar safe": s["calendar_safe"],
        "trace written": (res.run_dir / "trace.md").exists(),
        "briefing copied to run": (res.run_dir / "outputs" / "2026-12-16" / "mail-102_briefing.md").exists(),
        "profile updated": "한동욱" in (ws / "memory" / "AGENTS.md").read_text(encoding="utf-8"),
        "invalid proposal bounced before approval": any(
            a["kind"] == "validation_reject" for a in res_audit(res)),
        **validation_unit_checks(),
        **daysheet_checks(),
        **closed_loop_checks(),
    }
    for k, v in checks.items():
        print(("PASS " if v else "FAIL ") + k)
    print("trace:", res.run_dir / "trace.md")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
