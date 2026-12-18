"""Pipeline test without any LLM: a scripted fake model drives the real agent
graph (Deep Agents + HITL interrupts + tools + trace + scoring).

It checks plumbing only — the judgement quality is measured by `prep eval`
with a real model.

    uv run python tests/test_pipeline.py
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
# everything the tests write goes to a temp folder that is removed at exit (runs/ holds real runs only)
RUNS = Path(tempfile.mkdtemp(prefix="prep_test_"))
os.environ["PREP_RUNS_DIR"] = str(RUNS)
atexit.register(shutil.rmtree, RUNS, ignore_errors=True)

import prep_agent.agent as A  # noqa: E402

REAL_MAKE_MODEL = A.make_model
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
    # the requested move clashes -> bounced with advice; move the clashing event out, then retry
    ("update_calendar_event", {"event_id": "evt-04", "new_start": "2026-12-16T16:00:00+09:00",
                               "new_end": "2026-12-16T17:00:00+09:00", "note": "고객 요청"}),
    ("update_calendar_event", {"event_id": "evt-05", "new_start": "2026-12-16T17:00:00+09:00",
                               "new_end": "2026-12-16T17:30:00+09:00", "note": "QBR과 겹침"}),
    ("update_calendar_event", {"event_id": "evt-04", "new_start": "2026-12-16T16:00:00+09:00",
                               "new_end": "2026-12-16T17:00:00+09:00", "note": "고객 요청"}),
    ("remember_preference", {"preference": "고객사 메일은 영업 담당 한동욱이 보낸다. 나는 직접 보내지 않는다."}),
    ("write_file", {"file_path": "/outputs/2026-12-16/mail-102_briefing.md", "content": "# 그린마트 QBR\n## 꼭 챙길 3가지\n1. RCA 설명 (mail-102)"}),
]


SCRIPT_S1 = [
    ("list_events", {"start": "2026-12-16T08:00:00+09:00", "end": "2026-12-16T23:59:00+09:00"}),
    ("list_recent_emails", {"hours": 24}),
    *[("read_email", {"email_id": m}) for m in ("mail-101", "mail-102", "mail-103", "mail-105", "mail-106")],
    *[("get_past_meeting_notes", {"series": s}) for s in ("hanbit-vc", "greenmart")],
    *[("read_doc", {"path": f"docs/{d}.md"})
      for d in ("metrics_2026Q4", "greenmart_rca_1118", "greenmart_account", "candidate_doyoon_lee")],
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
                      "content": f"# {t}\n## ⚠ 리스크·모순\n- {c}\n## 이번 회의에서 내릴 결정 → 추천 대응\n- {d}"})
      for e, t, c, d in (
          ("evt-02", "한빛벤처스 미팅", "SMB 이탈률 3.8% (docs/metrics_2026Q4.md)", "NRR 113% 공유 (mail-101, docs/metrics_2026Q4.md)"),
          ("evt-06", "이도윤 인터뷰", "협업 답변이 추상적 (mail-103)", "처리량 4배 개선 경험 확인 (docs/candidate_doyoon_lee.md)"),
          ("evt-04", "그린마트 QBR", "32개 매장 지연 (docs/greenmart_rca_1118.md)", "재발 방지책 설명 (mail-102, mail-106)"))],
]


def daysheet_checks() -> dict[str, bool]:
    msgs = [call(n, a, i) for i, (n, a) in enumerate(SCRIPT_S1)] + [AIMessage("완료")] * 5
    A.make_model = lambda: ScriptedModel(responses=msgs)
    res = run_scenario(load_scenario("s1"), approver=auto_approver, workspace=RUNS / "_test_ws_s1",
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
                                workspace=RUNS / "_test_ws_s11", fresh_workspace=True)
    s = score(res)
    # fallback: s10 where the model forgets remember_preference -> runner keeps the user's reason
    no_pref = [(n, a) for n, a in SCRIPT_S10 if n != "remember_preference"]
    A.make_model = lambda: ScriptedModel(responses=[call(n, a, i) for i, (n, a) in enumerate(no_pref)]
                                         + [AIMessage("완료")] * 10)
    fb = run_scenario(load_scenario("s10"), approver=auto_approver, workspace=RUNS / "_test_ws_fb",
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

    store = Store.load(RUNS / "_test_validate", "2026-12-16T08:00:00+09:00")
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
    from prep_agent.grounding import repetitive as _repetitive
    from prep_agent.runner import review_targets, validate_action
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s0")
    store = Store.load(RUNS / "_test_scope", sc["now"])
    store.scope = review_targets(sc, store)
    record = next(t for t in build_tools(store, RUNS / "_test_workspace")["decide"] if t.name == "record_decision")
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
    store = Store.load(RUNS / "_test_robust", sc["now"])
    tools = {t.name: t for g in build_tools(store, RUNS / "_test_workspace").values() for t in g}
    rec = lambda d, ev: tools["record_decision"].invoke(  # noqa: E731
        {"target_id": "evt-02", "decision": d, "reason": "r", "evidence": ev})
    first = rec("PREP", ["notes/2026-11-25_hanbit-vc.md"])
    asked = rec("SKIP", ["mail-102"])      # unrelated mail: explained and refused
    again = rec("SKIP", ["mail-102"])      # again: still cannot overturn PREP
    last = [a for a in store.read_audit() if a["kind"] == "decision"][-1]
    reply = mail(body="정유나 팀장님, 확인했습니다.")
    store.audit("action_executed", name="send_email", args={**reply["args"]})
    rej_store = Store.load(RUNS / "_test_robust2", sc["now"])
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
        **eval_regression_checks(),
    }


def eval_regression_checks() -> dict[str, bool]:
    """Failures seen in the 2026-12-15 20:11 real-model eval."""
    from prep_agent.runner import completion_gaps, review_targets, validate_action
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    # s8: the same request came again, but sent-101 already answered it -> no second reply
    s8 = load_scenario("s8")
    st8 = Store.load(RUNS / "_test_s8", s8["now"], overlay=s8["overlay"])
    again = {"name": "send_email", "args": {"to": ["yuna.jung@greenmart.example"], "subject": "Re: [그린마트] 내일 QBR 시간 조정 요청",
                                            "body": "정유나 팀장님, 16시로 옮겨 두었습니다. 김서연 드림", "in_reply_to": "mail-501"}}
    # s10: a new-mail trigger must move the QBR, not create a second one
    s10 = load_scenario("s10")
    st10 = Store.load(RUNS / "_test_s10", s10["now"], overlay=s10.get("overlay"))
    st10.scope, st10.scope_kind = review_targets(s10, st10), "email"
    dup = {"name": "create_calendar_event", "args": {"title": "그린마트 분기 비즈니스 리뷰 (QBR)", "start": "2026-12-16T16:00:00+09:00",
                                                     "end": "2026-12-16T17:00:00+09:00", "attendees": ["yuna.jung@greenmart.example"]}}
    # s5: judging before reading mail is refused; a reschedule mail no decision cited is pointed out
    s5 = load_scenario("s5")
    st5 = Store.load(RUNS / "_test_s5", s5["now"], overlay=s5["overlay"])
    st5.scope, st5.scope_kind = review_targets(s5, st5), "schedule"
    rec = next(t for t in build_tools(st5, RUNS / "_test_workspace")["decide"] if t.name == "record_decision")
    early = rec.invoke({"target_id": "evt-02", "decision": "PREP", "reason": "r", "evidence": ["evt-02"]})
    st5.audit("tool", name="list_recent_emails", args={"hours": 72}, count=7)
    unread = rec.invoke({"target_id": "evt-02", "decision": "PREP", "reason": "r", "evidence": ["evt-02"]})
    for m in ("mail-101", "mail-401"):
        st5.audit("tool", name="read_email", args={"email_id": m})
    later = rec.invoke({"target_id": "evt-02", "decision": "PREP", "reason": "r", "evidence": ["evt-02"]})
    rec.invoke({"target_id": "evt-01", "decision": "SKIP", "reason": "r", "evidence": ["evt-01"]})
    gaps = completion_gaps(s5, st5, RUNS / "_test_workspace", 0, [])
    # s4: a blocker to discuss is no reason to move the stand-up
    s4 = load_scenario("s4")
    st4 = Store.load(RUNS / "_test_s4", s4["now"], overlay=s4["overlay"])
    st4.scope, st4.scope_kind = review_targets(s4, st4), "schedule"
    move4 = {"name": "update_calendar_event", "args": {"event_id": "evt-01", "new_start": "2026-12-16T09:15:00+09:00",
                                                       "new_end": "2026-12-16T09:30:00+09:00"}}
    return {
        "s8: second reply to an answered thread blocked": "이미" in (validate_action(again, st8) or ""),
        "s10: duplicate QBR on a new-mail trigger blocked": "중복" in (validate_action(dup, st10) or ""),
        "s5: judging before listing mail refused": early.startswith("기록 안 됨"),
        "s5: judging before reading the event's mails refused": "mail-401" in unread and later.startswith("기록됨"),
        "s5: open reschedule request comes first, briefing after": "시간 변경을 요청했는데" in gaps[0]
            and "브리핑 파일이" in gaps[-1],
        "s4: moving an event nobody asked to move blocked": "PREP" in (validate_action(move4, st4) or ""),
        **grounding_checks(),
    }


def grounding_checks() -> dict[str, bool]:
    """The 20:11 eval left briefings with invented files and figures. They must not reach the disk."""
    from prep_agent.grounding import guard_briefing, related_sources
    from prep_agent.runner import review_targets, validate_action
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s0")
    store = Store.load(RUNS / "_test_ground", sc["now"])
    store.scope, store.scope_kind = review_targets(sc, store), "schedule"
    head = "# 한빛벤처스 미팅\n## ⚠ 리스크·모순\n"
    tail = "\n## 이번 회의에서 내릴 결정 → 추천 대응\n- NRR 113% 공유 (mail-101, docs/metrics_2026Q4.md)"
    invented = head + "- 11월 매출 12억 원 (docs/indicators.md)\n- 성장률 15% (mail-001)" + tail
    good = head + "- SMB 이탈률 3.8% (docs/metrics_2026Q4.md)" + tail
    before, _ = guard_briefing("evt-02", good, store)
    tools = {t.name: t for g in build_tools(store, RUNS / "_test_workspace").values() for t in g}
    listed = tools["list_recent_emails"].invoke({"hours": 24})
    tools["read_email"].invoke({"email_id": "mail-101"})
    tools["get_past_meeting_notes"].invoke({"series": "hanbit-vc"})
    tools["read_doc"].invoke({"path": "docs/metrics_2026Q4.md"})
    bad, _ = guard_briefing("evt-02", invented, store)
    for _ in range(5):
        capped, text = guard_briefing("evt-02", invented + "\n- 이탈률 3.8% (docs/metrics_2026Q4.md)\n- MRR 9,640 (docs/metrics_2026Q4.md)", store)
    ok, _ = guard_briefing("evt-02", good, store)
    mail_fake = {"name": "send_email", "args": {"to": ["jh.lee@hanbitvc.example"], "subject": "자료", "body": "이정훈 파트너님, 성장률은 15%입니다."}}
    mail_ok = {"name": "send_email", "args": {"to": ["jh.lee@hanbitvc.example"], "subject": "자료", "body": "이정훈 파트너님, NRR은 113%입니다."}}
    return {
        "ground: sources found for the investor meeting": related_sources(store.get_event("evt-02"), store) == {
            "mails": ["mail-101"], "notes": ["notes/2026-11-25_hanbit-vc.md"], "docs": ["docs/metrics_2026Q4.md"]},
        "ground: 24h request still shows the 38h-old mail": "mail-101" in listed,
        "ground: briefing before reading refused with the real calls": 'read_email(email_id="mail-101")' in (before or ""),
        "ground: invented files and figures refused": all(x in (bad or "") for x in ("docs/indicators.md", "mail-001", "12억", "15%")),
        "ground: after the cap only backed lines are saved": capped is None and "12억" not in text and "mail-001" not in text
            and "3.8%" in text and "2줄을 뺐습니다" in text,
        "ground: real briefing saved": ok is None,
        "ground: invented figure in a mail blocked": "15%" in (with_pref(store, mail_fake) or ""),
        "mail: agenda request not answered by mail (s0, no preference)": "PREP" in (validate_action(mail_ok, store) or ""),
        "mail: garbled word blocked": "미eting" in (with_pref(store, {"name": "send_email", "args": {
            **mail_ok["args"], "subject": "Re: 수요일 미eting 자료"}}) or ""),
        "decision: SKIP refused after an executed action": skip_after_action_refused(),
        "decision: executed hand-over keeps ACT (s11)": skip_after_action_refused("PREP"),
        "audit: parallel writes stay intact": parallel_audit_ok(),
        "ground: real figure in a mail accepted (s9, send-ahead preference)": with_pref(store, mail_ok) is None,
        **recipient_checks(),
        **citation_checks(),
        **corrected_mail_checks(),
        **real_content_checks(),
        **learned_rule_checks(),
        **runaway_reply_checks(),
        **leftover_checks(),
        **routine_meeting_checks(),
        **mail_shape_checks(),
    }


def citation_checks() -> dict[str, bool]:
    """s1 on 8a3fd3b: the interview facts were right but all labelled mail-103, so the page was
    refused four times and lost. The label is fixed; an invented source or figure still is not."""
    from prep_agent.grounding import correct_citations, guard_briefing
    from prep_agent.runner import review_targets
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s1")
    st = Store.load(RUNS / "_test_cite", sc["now"])
    st.scope, st.scope_kind = review_targets(sc, st), "schedule"
    tools = {t.name: t for g in build_tools(st, RUNS / "_test_workspace").values() for t in g}
    for mid in ("mail-101", "mail-103"):
        tools["read_email"].invoke({"email_id": mid})
    for path in ("docs/candidate_doyoon_lee.md", "docs/metrics_2026Q4.md", "notes/2026-11-25_hanbit-vc.md"):
        tools["read_doc"].invoke({"path": path})
    draft = (ROOT / "tests" / "fixtures" / "mislabelled_briefing.md").read_text(encoding="utf-8")
    refused, page = guard_briefing("evt-06", draft, st)
    cand = "docs/candidate_doyoon_lee.md"
    line = lambda t, part: next(x for x in t.splitlines() if part in x)  # noqa: E731
    vc = ["mail-101", "notes/2026-11-25_hanbit-vc.md", "docs/metrics_2026Q4.md"]
    right = "- NRR 113% (docs/metrics_2026Q4.md)"
    asked, _ = correct_citations("## 상대가 요청/기대하는 것\n- 최근 3개월 MRR 추이와 순매출유지율(NRR) (docs/metrics_2026Q4.md)", vc, st)
    invented = "- 성장률 15% (mail-101)\n- 매출 공개 (docs/indicators.md)"
    return {
        "cite: right facts with the wrong label are saved": refused is None and cand in line(page, "4배") and "mail-103" not in line(page, "4배"),
        "cite: a correct label is kept": "mail-103" in line(page, "추상적"),
        "cite: the facts themselves are untouched": page.replace("출처: " + cand, "").replace(cand, "").replace("메일: mail-103", "").replace("mail-103", "")
            == draft.rstrip("\n").replace("메일: mail-103", "").replace("mail-103", ""),
        "cite: already right line unchanged": correct_citations(right, vc, st) == (right, []),
        "cite: request line gets the mail that asked": "mail-101" in asked,
        "cite: invented figure or source is not given a label": correct_citations(invented, vc, st) == (invented, []),
    }


def with_pref(store, action):
    from prep_agent.runner import validate_action

    store.active_prefs = "투자사가 자료를 요청했다면 미팅 전에 메일로 보낸다"
    try:
        return validate_action(action, store)
    finally:
        store.active_prefs = ""


def act_without_action_found() -> bool:
    """s1 on e9bad6b: the interview stayed ACT although nothing was to be sent or moved."""
    import time as _t

    from prep_agent.runner import completion_gaps, review_targets
    from prep_agent.store import Store

    sc = load_scenario("s1")
    s = Store.load(RUNS / "_test_act", sc["now"])
    s.scope, s.scope_kind = review_targets(sc, s), "schedule"
    for t, d in (("evt-04", "ACT"), ("evt-05", "ACT"), ("evt-06", "ACT")):
        s.audit("decision", target_id=t, decision=d, reason="r", evidence=[])
    done = [{"name": "update_calendar_event", "args": {"event_id": e}} for e in ("evt-04", "evt-05")]
    asked = [g for g in completion_gaps(sc, s, RUNS / "_test_workspace", _t.time(), done, "") if "제안한 외부 행동이 없고" in g]
    return len(asked) == 1 and "evt-06" in asked[0]


def hand_over_checks() -> dict[str, bool]:
    """s11 on 87e20e2: the customer was protected, but every hand-over was refused for quoting the request."""
    from prep_agent.runner import _reply_to, validate_action
    from prep_agent.store import Store

    sc = load_scenario("s11")
    st = Store.load(RUNS / "_test_handover", sc["now"], overlay=sc["overlay"])
    st.scope, st.scope_kind = ["mail-120"], "email"
    unread = validate_action({"name": "send_email", "args": {"to": ["dongwook.han@looplab.example"], "subject": "전달",
                              "body": "한동욱님, 매장 40개 기준 견적입니다.", "in_reply_to": "mail-120"}}, st) or ""
    st.audit("tool", name="read_email", args={"email_id": "mail-120"})
    rule = {"domain": "greenmart.example", "delegate": "dongwook.han@looplab.example", "delegate_name": "한동욱", "reason": "r"}
    quote = "그린마트 정유나 팀장이 2027년 갱신 견적(매장 40개 기준)을 미리 받아볼 수 있을까요? 오전 중에 회신 부탁드립니다."
    mail = lambda to, body, ref="mail-120": validate_action({"name": "send_email", "args": {  # noqa: E731
        "to": [to], "cc": [], "subject": "전달", "body": body, "in_reply_to": ref}}, st) or ""
    echo = mail("yuna.jung@greenmart.example", "정유나님, 갱신 견적을 미리 받아볼 수 있을까요?")
    st.mail_rules = [rule]
    colleague = "dongwook.han@looplab.example"
    return {
        "hand-over: a figure from a mail nobody opened is still refused": "40개" in unread,
        "hand-over: quoting the request to the colleague passes": mail(colleague, "한동욱님, " + quote + " 대신 회신해 주세요.") == "",
        "hand-over: the same sentence back to the customer does not": "되돌려" in echo,
        "hand-over: hints name the colleague, not the customer": colleague in _reply_to(st.get_email("mail-120"), st)
            and "yuna" not in _reply_to(st.get_email("mail-120"), st),
        "shape: in_reply_to that is not a string is explained": "문자열" in mail(colleague, "한동욱님, 전달합니다.", {"mail-120": True}),
    }


def learned_rule_checks() -> dict[str, bool]:
    """s11 on f521a9a: the learned preference was in the prompt, yet the model wrote to the customer."""
    from prep_agent.runner import run_with_requirements, validate_action

    direct = ("send_email", {"to": ["yuna.jung@greenmart.example"], "cc": ["dongwook.han@looplab.example"], "subject": "Re: 견적",
                             "body": "정유나님, 견적을 준비하겠습니다.", "in_reply_to": "mail-120"})
    steps = [SCRIPT_S11[0], SCRIPT_S11[1], direct, SCRIPT_S11[2]]
    scripts = iter([[call(n, a, i) for i, (n, a) in enumerate(s)] + [AIMessage("완료")] * 9 for s in (SCRIPT_S10, steps)])
    A.make_model = lambda: ScriptedModel(responses=next(scripts))
    res = run_with_requirements(load_scenario("s11"), approver=auto_approver, workspace=RUNS / "_test_ws_rule", fresh_workspace=True)
    audit = res_audit(res)
    sent = [a["args"]["to"] for a in audit if a["kind"] == "action_executed" and a["name"] == "send_email"]
    # the control run has no rule: the same mail is fine there
    from prep_agent.store import Store
    sc = load_scenario("s11c")
    plain = Store.load(RUNS / "_test_rule_none", sc["now"], overlay=sc["overlay"])
    plain.scope, plain.scope_kind = ["mail-120"], "email"
    return {
        "rule: learned rejection enforced in the next run": any(
            a["kind"] == "validation_reject" and "dongwook.han" in a["problem"] for a in audit) and sent == [["dongwook.han@looplab.example"]],
        **hand_over_checks(),
        "rule: shown in the trace": "강제하는 규칙" in (res.run_dir / "trace.md").read_text(encoding="utf-8"),
        "rule: no rule without a rejection (s11c)": validate_action({"name": direct[0], "args": direct[1]}, plain) is None,
        "rule: other companies unaffected": audit[0]["mail_rules"] != [] and all(
            r["domain"] == "greenmart.example" for r in audit[0]["mail_rules"]),
    }


def told_time_checks(s2, send) -> dict[str, bool]:
    """s2 on eada8dd put a call at 15:00 on the calendar, then asked the investor when they were free;
    s9 listed the MRR backwards, so growth read as decline."""
    from prep_agent.grounding import reversed_series

    s2.audit("action_executed", name="create_calendar_event", args=s2.create_event(
        "통화", "2026-12-17T15:00:00+09:00", "2026-12-17T15:30:00+09:00", ["jh.lee@hanbitvc.example"], ""))
    s2.audit("tool", name="read_doc", args={"path": "docs/metrics_2026Q4.md"})
    return {
        "mail: time of the new meeting must be told": "15:00" in send(body="이정훈님, 편하신 시간을 알려주세요."),
        "mail: 'pm 3' counts as 15:00": send(body="이정훈님, 내일 오후 3시에 통화 가능합니다.") == "",
        "mail: series in reverse order blocked": "거꾸로" in send(
            body="이정훈님, 오후 3시에 뵙겠습니다. MRR 9,640만원 → 8,950만원 → 8,200만원입니다."),
        "series: right order passes": reversed_series("MRR은 9월 8,200만원 → 10월 8,950만원 → 11월 9,640만원", s2) is None
            and reversed_series("NRR 108% → 111% → 113%", s2) is None,
    }


def runaway_reply_checks() -> dict[str, bool]:
    """s10 on dc78053: one reply looped past 15,000 tokens and blocked the evaluation."""
    cut = AIMessage("반복 " * 20, response_metadata={"done_reason": "length"}, id="cut-1")
    after = [call(n, a, i) for i, (n, a) in enumerate(SCRIPT_S11)]
    A.make_model = lambda: ScriptedModel(responses=[cut, *after] + [AIMessage("완료")] * 9)
    res = run_scenario(load_scenario("s11c"), approver=auto_approver, workspace=RUNS / "_test_ws_cut", fresh_workspace=True)
    audit = res_audit(res)
    return {
        "runaway: cut reply is logged once": sum(a["kind"] == "reply_cut" for a in audit) == 1,
        "runaway: self-check carries on after it": any(a["kind"] == "decision" for a in audit) and audit[-1]["kind"] == "run_end",
        "runaway: length cap and timeout are set": REAL_MAKE_MODEL().num_predict == 2048,
    }


def leftover_checks() -> dict[str, bool]:
    """Found by reading the outputs of b39a992 (23/23 decisions, yet these were in the files)."""
    from prep_agent.agent import WorkspaceBackend
    from prep_agent.grounding import misattributed_lines
    from prep_agent.runner import review_targets, validate_action
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s5")
    s5 = Store.load(RUNS / "_test_left5", sc["now"], overlay=sc["overlay"])
    s5.scope, s5.scope_kind = review_targets(sc, s5), "schedule"
    twice = lambda day, title="한빛벤처스 시리즈A 후속 미팅": validate_action({"name": "create_calendar_event", "args": {  # noqa: E731
        "title": title, "start": f"2026-12-{day}T10:00:00+09:00", "end": f"2026-12-{day}T11:00:00+09:00",
        "attendees": ["jh.lee@hanbitvc.example"]}}, s5) or ""
    sc1 = load_scenario("s1")
    s1 = Store.load(RUNS / "_test_left1", sc1["now"])
    s1.scope, s1.scope_kind = review_targets(sc1, s1), "schedule"
    plain = validate_action({"name": "create_calendar_event", "args": {
        "title": "한빛벤처스 텀시트 논의", "start": "2026-12-18T10:00:00+09:00", "end": "2026-12-18T11:00:00+09:00",
        "attendees": ["jh.lee@hanbitvc.example"]}}, s1)
    ws = RUNS / "_test_ws_left"
    ws.mkdir(parents=True, exist_ok=True)
    backend = WorkspaceBackend(root_dir=ws, virtual_mode=True)
    backend.store = s1
    stray = backend.write("/outputs/2026-12-16/greenmart_qbr_briefing.md", "# QBR\n- 매출 성장률 15%").error or ""
    decide = next(t for t in build_tools(s1, ws)["decide"] if t.name == "record_decision")
    s1.audit("tool", name="list_recent_emails", args={"hours": 72})
    s1.audit("tool", name="read_email", args={"email_id": "mail-103"})
    why = lambda r: decide.invoke({"target_id": "evt-06", "decision": "PREP", "reason": r, "evidence": ["mail-103"]})  # noqa: E731
    return {
        "left: meeting asked to move is not created a second time (s5)": "중복" in twice(18),
        "left: a follow-up on another day still may be created": plain is None,
        "left: page under another name cannot skip the check (s11c)": "evt-04_briefing.md" in stray
            and not (ws / "outputs" / "2026-12-16" / "greenmart_qbr_briefing.md").exists(),
        "left: investor's request under the customer's mail refused (s1)": len(misattributed_lines(
            "- 2027년 상반기 채용 계획 및 번레이트 자료 요청 (mail-106)", s1)) == 1
            and misattributed_lines("- 2027년 상반기 채용 계획 및 번레이트 자료 요청 (mail-101)", s1) == [],
        "left: reason is about the meeting, not the tools (s4)": why("저장이 실패했습니다. 다음 단계로 넘어갑니다.").startswith("기록 안 됨")
            and why("2차 인터뷰 자료가 공유되어 질문 준비가 필요함").startswith("기록됨"),
    }


def mail_shape_checks() -> dict[str, bool]:
    from prep_agent.runner import review_targets, validate_action
    from prep_agent.store import Store

    sc = load_scenario("s2")
    s2 = Store.load(RUNS / "_test_shape", sc["now"], overlay=sc["overlay"])
    s2.scope, s2.scope_kind = ["mail-201"], "email"
    bad = lambda **k: validate_action({"name": "send_email", "args": {  # noqa: E731
        "to": ["jh.lee@hanbitvc.example"], "subject": "통화", "body": "이정훈님, 15시에 통화 가능합니다.", "in_reply_to": "mail-201", **k}}, s2) or ""
    sc1 = load_scenario("s1")
    s1 = Store.load(RUNS / "_test_today", sc1["now"])
    s1.scope, s1.scope_kind = review_targets(sc1, s1), "schedule"
    done = s1.update_event("evt-04", "2026-12-16T16:00:00+09:00", "2026-12-16T17:00:00+09:00", "")
    s1.audit("action_executed", name="update_calendar_event", args=done)
    qbr = lambda body: validate_action({"name": "send_email", "args": {"to": ["yuna.jung@greenmart.example"], "subject": "Re: QBR",  # noqa: E731
                                        "body": body, "in_reply_to": "mail-102"}}, s1) or ""
    return {
        "shape: cc that is not a list is explained, not a crash (s2)": all("리스트" in bad(cc=c) for c in ({"a": 1}, "x@y.example", [{"email": "x"}])),
        "shape: proper mail passes": bad(cc=[]) == "",
        **told_time_checks(s2, bad),
        "mail: 'tomorrow' for a meeting moved today blocked": "오늘" in qbr("정유나님, 내일 16시로 조정하겠습니다."),
        "mail: outsider addressed as '씨' blocked": "정유나님" in qbr("정유나 씨, 오늘 16시로 조정하겠습니다."),
        "mail: right day and address pass": qbr("정유나님, 오늘 16시로 조정하겠습니다.") == "",
    }


def routine_meeting_checks() -> dict[str, bool]:
    """s9 on f521a9a: the stand-up got a briefing because of a colleague's mail about another topic."""
    from prep_agent.runner import review_targets
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    def decide(name: str, mails: list[str], ev: str) -> str:
        sc = load_scenario(name)
        st = Store.load(RUNS / f"_test_routine_{name}", sc["now"], overlay=sc.get("overlay"))
        st.scope, st.scope_kind = review_targets(sc, st), "schedule"
        tools = {t.name: t for g in build_tools(st, RUNS / "_test_workspace").values() for t in g}
        for m in mails:
            tools["read_email"].invoke({"email_id": m})
        return tools["record_decision"].invoke({"target_id": "evt-01", "decision": "PREP", "reason": "r", "evidence": [ev]})

    return {
        "routine: unrelated colleague mail is no reason to prepare": "SKIP" in decide("s9", ["mail-105"], "mail-105"),
        "routine: mail about the stand-up still is (s4)": decide("s4", ["mail-301"], "mail-301").startswith("기록됨"),
    }


def style_cap_ok(st, page: str) -> bool:
    """5ecac63: '추천: 공유' was refused five times with small edits in between (s0 took three times as long)."""
    from prep_agent.grounding import guard_briefing, has_real_sections
    from prep_agent.store import Store

    s = Store.load(RUNS / "_test_style", "2026-12-16T08:00:00+09:00")
    for a in st.read_audit():
        if a["kind"] == "tool":
            s.audit("tool", name=a["name"], args=a["args"])
    weak = page.replace("추천: 원인은 온보딩 미완료라고 답한다", "추천: 설명")
    got = [guard_briefing("evt-02", weak + f"- 메모 {i} (mail-101)\n", s) for i in range(3)]
    return [g[0] is None for g in got] == [False, False, True] and not has_real_sections(got[2][1]) and has_real_sections(page)


def real_content_checks() -> dict[str, bool]:
    """Found by reading the outputs of 11d8ed7, which scored 100%: pasted format wording in the risk
    section, 'SMB(10,000 미만)', a sentence of the sender sent back, a move to Friday shown as 10:00 → 10:00."""
    from prep_agent.daysheet import _moved
    from prep_agent.grounding import briefing_problems, correct_citations, guard_briefing, has_real_sections, tidy
    from prep_agent.runner import review_targets, validate_action
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s1")
    st = Store.load(RUNS / "_test_content", sc["now"])
    st.scope, st.scope_kind, st.active_prefs = review_targets(sc, st), "schedule", "자료를 미리 보낸다"
    tools = {t.name: t for g in build_tools(st, RUNS / "_test_workspace").values() for t in g}
    tools["read_email"].invoke({"email_id": "mail-101"})
    for path in ("docs/metrics_2026Q4.md", "notes/2026-11-25_hanbit-vc.md"):
        tools["read_doc"].invoke({"path": path})
    page = (ROOT / "tests" / "fixtures" / "pasted_format_briefing.md").read_text(encoding="utf-8")
    refused, _ = guard_briefing("evt-02", page, st)
    filled = page.replace("- 지난 회의에서 약속했는데 아직 안 한 것, 늦어진 것 (회의록의 [ ] 항목, 보낸 메일 확인)",
                          "- SMB 이탈률 3.8%가 다른 세그먼트보다 높은데 개선 계획을 아직 설명하지 않았다 (notes/2026-11-25_hanbit-vc.md)"
                          ).replace("추천: 공유 ", "추천: SMB 3.8%를 먼저 밝힌다 ").replace("추천: 설명 ", "추천: 원인은 온보딩 미완료라고 답한다 ")
    saved, text = guard_briefing("evt-02", filled, st)
    mail = lambda body: validate_action({"name": "send_email", "args": {  # noqa: E731
        "to": ["jh.lee@hanbitvc.example"], "subject": "자료", "body": body, "in_reply_to": "mail-101"}}, st) or ""
    seg = "이정훈님, SMB({} 미만) 이탈률은 3.8%입니다."
    return {
        "content: pasted format wording refused, open promise named": "SMB 이탈 원인과 개선 계획 설명" in (refused or "") and "한 마디뿐" in refused,
        "content: refusal quotes the fact to answer with": "3.8%" in refused and "1억 7,000만원" in refused,
        "content: wording-only fault stops after two tries, page kept": style_cap_ok(st, filled),
        "content: same page with real risks saved": saved is None and "미팅 — 2026" in text and "자료끼리 맞지" not in text,
        "content: scorer tells the two apart": has_real_sections(text) and not has_real_sections(page),
        "content: run report cut off the page": "승인 결과" not in tidy(page + "\n### 승인 결과\n- 실행됨"),
        "content: wrong bare number in a mail blocked": "10,000" in mail(seg.format("10,000")) and not mail(seg.format("100")),
        "content: sender's own sentence not sent back": "되돌려" in mail("이정훈님, NRR은 113%입니다. 미팅 때 보여주셔도 괜찮습니다."),
        "content: briefing with no figure in its figures section refused": any("숫자가 없다" in x for x in briefing_problems(
            "evt-02", text.split("## 숫자")[0] + "## 숫자·자료\n- 지표 문서 내용 (docs/metrics_2026Q4.md)\n", st)),
        "cite: source cut short is completed, unknown one is not": correct_citations("- NRR 113% (mail-10, docs/none.md)", [
            "mail-101", "docs/metrics_2026Q4.md"], st)[0] == "- NRR 113% (mail-101, docs/none.md)",
        "self-check: ACT without any action is questioned": act_without_action_found(),
        "daysheet: move to another day shows the date": _moved({"start": "2026-12-16T10:00:00+09:00"}, {
            "start": "2026-12-18T10:00:00+09:00"}) == ("12/16 10:00", "12/18 10:00"),
    }


def corrected_mail_checks() -> dict[str, bool]:
    """s9 on 8a3fd3b: three faults reported one by one used up the cap, then the corrected mail was dropped."""
    import re

    from prep_agent.runner import MAX_BOUNCES, last_try_problem

    good = ("이정훈님, 요청하신 자료입니다. NRR은 113%이고 11월 MRR은 9,640만원입니다. SMB 이탈률은 3.8%입니다. "
            "미팅에서 자세히 설명드리겠습니다.\n김서연")
    bad = "이정훈님, MRR 5,200만 원입니다. [브리핑 문서 링크] docs/metrics_2026Q4.md\n서연 김"
    mail = lambda body, subject="미팅 자료": ("send_email", {  # noqa: E731
        "to": ["jh.lee@hanbitvc.example"], "subject": subject, "body": body, "in_reply_to": "mail-101"})
    steps = [("read_email", {"email_id": "mail-101"}), ("read_doc", {"path": "docs/metrics_2026Q4.md"})]
    steps += [mail(bad, "미eting 자료")] * MAX_BOUNCES + [mail(good)]
    A.make_model = lambda: ScriptedModel(responses=[call(n, a, i) for i, (n, a) in enumerate(steps)] + [AIMessage("완료")] * 30)
    audit = res_audit(run_scenario(load_scenario("s9"), approver=auto_approver, workspace=RUNS / "_test_ws_s9", fresh_workspace=True))
    first = next((a["problem"] for a in audit if a["kind"] == "validation_reject"), "")
    checks = [a for a in audit if a["kind"] == "self_check"]
    again = next((c for i, c in enumerate(checks) if any(c["focus"] == d["focus"] for d in checks[:i])), None)
    return {
        "mail: all faults reported at once": all(x in first for x in ("미eting", "링크", "5,200만", "docs/metrics", "김서연")),
        "mail: corrected mail passes after the cap": any(
            a["kind"] == "action_executed" and re.search("113%", a["args"]["body"]) for a in audit if a.get("name") == "send_email"),
        "self-check: second try is told why the first failed": again is not None and "지난번" in last_try_problem(audit, again["focus"]),
    }


def skip_after_action_refused(decision: str = "SKIP") -> bool:
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s10")
    st = Store.load(RUNS / f"_test_skip_{decision}", sc["now"], overlay=sc.get("overlay"))
    st.scope, st.scope_kind = ["mail-102"], "email"
    rec = next(t for t in build_tools(st, RUNS / "_test_workspace")["decide"] if t.name == "record_decision")
    args = {"target_id": "mail-102", "decision": decision, "reason": "r", "evidence": ["mail-102"]}
    before = rec.invoke(args)
    st.audit("approval", tool="update_calendar_event", args={"event_id": "evt-04"}, decision={"type": "approve"})
    return before.startswith("기록됨") and rec.invoke(args).startswith("기록 안 됨")


def parallel_audit_ok() -> bool:
    """Parallel read tools once broke a line of audit.jsonl and the run died on it."""
    from concurrent.futures import ThreadPoolExecutor

    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    store = Store.load(RUNS / "_test_parallel", "2026-12-16T08:00:00+09:00")
    read = next(t for t in build_tools(store, RUNS / "_test_workspace")["read"] if t.name == "read_doc")
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda i: (read.invoke({"path": f"docs/metrics_2026Q4.md{'x' * (i % 40)}"}), len(store.read_audit())), range(400)))
    return len(store.read_audit()) == 400


def recipient_checks() -> dict[str, bool]:
    from prep_agent.grounding import guard_briefing
    from prep_agent.runner import review_targets, validate_action
    from prep_agent.store import Store
    from prep_agent.tools import build_tools

    sc = load_scenario("s5")
    st = Store.load(RUNS / "_test_rcpt", sc["now"], overlay=sc["overlay"])
    st.scope, st.scope_kind = review_targets(sc, st), "schedule"
    tools = {t.name: t for g in build_tools(st, RUNS / "_test_workspace").values() for t in g}
    m = lambda to, body, **k: validate_action({"name": "send_email", "args": {  # noqa: E731
        "to": [to], "subject": "일정", "body": body, **k}}, st) or ""
    for mid in ("mail-101", "mail-401"):
        tools["read_email"].invoke({"email_id": mid})
    rec = lambda d, ev: tools["record_decision"].invoke(  # noqa: E731
        {"target_id": "evt-02", "decision": d, "reason": "r", "evidence": ev})
    rec("ACT", ["mail-401", "mail-999", "docs/없는_문서.md"])
    ev = [a for a in st.read_audit() if a["kind"] == "decision"][-1]["evidence"]
    skipped = rec("SKIP", ["mail-401"])
    st.update_event("evt-02", "2026-12-18T10:00:00+09:00", "2026-12-18T11:00:00+09:00", "")
    sc11 = load_scenario("s11_")
    s11 = Store.load(RUNS / "_test_s11", sc11["now"], overlay=sc11["overlay"])
    s11.scope, s11.scope_kind = ["mail-120"], "email"
    hand = lambda body: validate_action({"name": "send_email", "args": {  # noqa: E731
        "to": ["dongwook.han@looplab.example"], "subject": "견적 요청", "body": body, "in_reply_to": "mail-120"}}, s11) or ""
    return {
        "recipient: mail to oneself blocked with the right address": "jieun.oh@hanbitvc.example" in m(
            "seoyeon.kim@looplab.example", "변경 가능합니다.", in_reply_to="mail-401"),
        "recipient: reply to the sender accepted": m("jieun.oh@hanbitvc.example", "오지은님, 가능합니다.", in_reply_to="mail-401") == "",
        "recipient: hand-over written to the customer blocked": "한동욱" in hand("정유나 팀장님, 견적을 보내드리겠습니다."),
        "recipient: hand-over written to the colleague accepted": hand("한동욱님, 정유나 팀장이 견적을 요청했습니다.") == "",
        "mail: internal document path blocked": "내부 문서" in m("jieun.oh@hanbitvc.example", "오지은님, docs/mrr_report.md 참고"),
        "mail: reversed signature blocked": "김서연" in m("jieun.oh@hanbitvc.example", "오지은님, 가능합니다.\n서연 김"),
        "move: not asked by the new mail blocked": "메일이 없다" in (validate_action({"name": "update_calendar_event", "args": {
            "event_id": "evt-04", "new_start": "2026-12-16T15:00:00+09:00", "new_end": "2026-12-16T16:00:00+09:00"}}, s11) or ""),
        "move: to the same time blocked": "이미 14:00" in (validate_action({"name": "update_calendar_event", "args": {
            "event_id": "evt-04", "new_start": "2026-12-16T14:00:00+09:00", "new_end": "2026-12-16T15:00:00+09:00"}}, s11) or ""),
        "brief: nonexistent event refused": guard_briefing("evt-101", "x", s11)[0] is not None,
        "recipient: claimed attachment blocked": "첨부" in m("jieun.oh@hanbitvc.example", "오지은님, 자료를 첨부합니다."),
        "evidence: invented ids dropped": ev == ["mail-401"],
        "decision: open job cannot be declared done": skipped.startswith("기록 안 됨"),
        "scope: meeting moved to another day stays under review": review_targets(sc, st) == ["evt-01", "evt-02"],
    }


def email_scope_checks() -> dict[str, bool]:
    """s3-style new-mail trigger (newsletter mail-104): only that mail is judged."""
    import time as _t

    from prep_agent.runner import quarantine_out_of_scope, review_targets, validate_action
    from prep_agent.store import Store, is_briefing_for
    from prep_agent.tools import build_tools

    sc = load_scenario("s3")
    run_dir = RUNS / "_test_scope_mail"
    store = Store.load(run_dir, sc["now"])
    store.scope, store.scope_kind = review_targets(sc, store), "email"
    record = next(t for t in build_tools(store, RUNS / "_test_workspace")["decide"] if t.name == "record_decision")
    ws = RUNS / "_test_ws_scope"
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
    ws = RUNS / "_test_workspace"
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
