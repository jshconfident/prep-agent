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
    }
    for k, v in checks.items():
        print(("PASS " if v else "FAIL ") + k)
    print("trace:", res.run_dir / "trace.md")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
