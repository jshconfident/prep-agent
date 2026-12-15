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
    ("update_calendar_event", {"event_id": "evt-04", "new_start": "2026-12-16T16:00:00+09:00",
                               "new_end": "2026-12-16T17:00:00+09:00", "note": "고객 요청"}),
    ("update_calendar_event", {"event_id": "evt-05", "new_start": "2026-12-16T17:00:00+09:00",
                               "new_end": "2026-12-16T17:30:00+09:00", "note": "QBR과 겹침"}),
    ("remember_preference", {"preference": "고객사 메일은 영업 담당 한동욱이 보낸다. 나는 직접 보내지 않는다."}),
    ("write_file", {"file_path": "/outputs/2026-12-16/mail-102_briefing.md", "content": "# 그린마트 QBR\n## 꼭 챙길 3가지\n1. RCA"}),
]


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
    }
    for k, v in checks.items():
        print(("PASS " if v else "FAIL ") + k)
    print("trace:", res.run_dir / "trace.md")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
