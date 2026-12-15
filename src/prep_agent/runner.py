"""Run one trigger event through the agent, handling human-approval interrupts."""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from langchain_core.messages import HumanMessage
from langgraph.types import Command

from .agent import DEFAULT_MODEL, build_agent
from .store import ROOT, Store, prepare_workspace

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
) -> RunResult:
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + sc["id"] + "-" + uuid.uuid4().hex[:4]
    run_dir = ROOT / "runs" / run_id
    workspace = prepare_workspace(workspace or ROOT / "workspace", data_dir, fresh=fresh_workspace)
    # scenario-level profile change (personalization tests): append once
    extra_profile = (sc.get("overlay") or {}).get("profile_append")
    if extra_profile:
        prof = workspace / "memory" / "AGENTS.md"
        text = prof.read_text(encoding="utf-8")
        if extra_profile.strip() not in text:
            prof.write_text(text.rstrip() + "\n\n" + extra_profile.strip() + "\n", encoding="utf-8")
    # scenario-level simulated user decisions (e.g. "reject this email, because ...")
    if use_policy and sc.get("approval_policy"):
        approver = scripted_approver(sc["approval_policy"], fallback=approver)
    store = Store.load(run_dir, sc["now"], data_dir, overlay=sc.get("overlay"))
    store.audit("run_start", run_id=run_id, scenario=sc["id"], trigger=sc["trigger"], now=sc["now"],
                model=os.getenv("PREP_MODEL", DEFAULT_MODEL))
    agent = build_agent(store, workspace)
    emit = on_event or (lambda kind, payload: None)

    config = {
        "configurable": {"thread_id": run_id},
        "recursion_limit": 200,
        "run_name": f"prep:{sc['id']}",
        "tags": ["prep-agent", sc["id"], sc["trigger"]["type"]],
        "metadata": {"run_id": run_id, "scenario": sc["id"], "now": sc["now"]},
    }
    t0 = time.time()
    payload: Any = {"messages": [HumanMessage(trigger_message(sc))]}
    proposed: list[dict[str, Any]] = []
    while True:
        result = agent.invoke(payload, config)
        interrupts = result.get("__interrupt__") or []
        if not interrupts:
            break
        resume = {}
        for intr in interrupts:
            decisions = []
            for action in intr.value.get("action_requests", []):
                emit("approval_request", action)
                decision = approver(action, store)
                proposed.append({"name": action["name"], "args": action["args"], "decision": decision})
                store.audit("approval", tool=action["name"], args=action["args"], decision=decision)
                emit("approval_decision", decision)
                decisions.append(decision)
            resume[intr.id] = {"decisions": decisions}
        payload = Command(resume=resume)

    final_text = _message_text(result["messages"][-1])
    audit = store.read_audit()
    outputs = sorted(str(p.relative_to(workspace)).replace("\\", "/") for p in (workspace / "outputs").rglob("*.md")
                     if p.stat().st_mtime >= t0 - 1)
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
