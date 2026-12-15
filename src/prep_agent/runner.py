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
from .store import ROOT, Store, parse_dt, prepare_workspace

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


def validate_action(action: dict[str, Any], store: Store) -> str | None:
    """Pre-approval sanity check. Returns a problem description, or None if the
    proposal may be shown to the user. Invalid proposals never reach the user."""
    name, args = action["name"], action.get("args", {})
    if name == "send_email":
        if not args.get("to"):
            return "수신자(to)가 비어 있다."
        return None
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
        return (f"{args[s_key][11:16]}~{args[e_key][11:16]} 는 {names} 와 겹친다. 겹치는 일정을 먼저 find_free_slots 로 "
                "확인한 빈 시간으로 옮기는 제안을 하거나, 다른 시간을 골라라.")
    return None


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
    if sc["trigger"]["type"] == "schedule" and not tools_used & EMAIL_TOOLS:
        gaps.append("메일을 하나도 확인하지 않았다. list_recent_emails 로 최근 메일을 읽고, 일정과 관련된 요청·변경·취소 신호가 있는지 "
                    "확인한 뒤 판단이 바뀌면 record_decision 을 다시 호출하라.")
    targets = review_targets(sc, store)
    missing = [t for t in targets if t not in decided]
    if missing:
        gaps.append(f"판단(record_decision)이 없는 대상: {', '.join(missing)}. 각각 근거를 확인하고 판단을 기록하라.")
    if sc["trigger"]["type"] == "schedule":
        stray = [t for t in decided if t not in targets]
        if stray:
            gaps.append(f"이번 검토 대상은 일정 {', '.join(targets)} 뿐이다. {', '.join(stray)} 는 검토 대상이 아니므로 그 판단은 "
                        "집계되지 않는다. 그 메일이 검토 대상 일정 중 하나에 직접 관한 것일 때만 그 일정의 판단에 반영하고"
                        "(메일 id 는 evidence 로), 검토 구간 밖 일정에 관한 것이면 아무것도 하지 마라.")
    acted_on = {p["args"].get("event_id") for p in proposed if p["name"] == "update_calendar_event"}
    inconsistent = [t for t in acted_on if t in decided and decided[t] != "ACT"]
    if inconsistent:
        gaps.append(f"{', '.join(inconsistent)} 에 외부 행동을 제안했는데 판단이 ACT 가 아니다. 판단을 ACT 로 다시 기록하라.")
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
    no_brief = []
    for target, decision in decided.items():
        if decision in ("PREP", "ACT") and target in event_ids:
            files = [p for p in (workspace / "outputs").rglob(f"{target}_briefing.md") if p.stat().st_mtime >= t0 - 1]
            if not files:
                no_brief.append(target)
    if no_brief:
        gaps.append(f"PREP/ACT 로 판단했지만 브리핑 파일이 실제로 없는 회의: {', '.join(no_brief)}. "
                    "write_file 로 /outputs/<회의 날짜>/<id>_briefing.md 를 작성하라(관련 메일·회의록·문서를 읽고 구체적 내용과 출처를 넣는다).")
    acts = [t for t, d in decided.items() if d == "ACT"]
    if acts and not proposed:
        gaps.append(f"ACT 로 판단한 대상({', '.join(acts)})에 외부 행동 도구 호출이 없다. ACT 는 '사용자 승인을 받아 실행할 행동을 제안한다'는 뜻이다. "
                    "요청 메일에 회신해야 하면 send_email(원 발신자에게, cc 유지, in_reply_to=메일 id), 일정을 옮겨야 하면 "
                    "find_free_slots 로 확인 후 update_calendar_event 를 지금 호출하라. 승인 전에는 실행되지 않는다. "
                    "외부 행동이 필요 없다면 판단을 PREP 또는 SKIP 으로 다시 기록하라.")
    return gaps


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
    store.audit("run_start", run_id=run_id, scenario=sc["id"], trigger=sc["trigger"], now=sc["now"],
                model=os.getenv("PREP_MODEL", DEFAULT_MODEL))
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

    def drive(payload: Any) -> Any:
        """Invoke until the agent stops, answering every approval interrupt."""
        while True:
            result = agent.invoke(payload, config)
            interrupts = result.get("__interrupt__") or []
            if not interrupts:
                return result
            resume = {}
            for intr in interrupts:
                decisions = []
                for action in intr.value.get("action_requests", []):
                    problem = validate_action(action, store)
                    if problem:
                        # never bother the user with an invalid proposal; bounce it back to the agent
                        decision = {"type": "reject", "message": f"[자동 검증 실패 — 사용자에게 보이지 않음] {problem} "
                                    "수정해서 다시 제안하라. 이것은 사용자 선호가 아니므로 remember_preference 하지 않는다."}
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
                resume[intr.id] = {"decisions": decisions}
            payload = Command(resume=resume)

    result = drive({"messages": [HumanMessage(trigger_message(sc))]})
    # Self-check: small local models tend to stop early. Look only at structural
    # gaps in this run's own record (never at expected answers) and ask the
    # agent to finish them, at most MAX_SELF_CHECKS times.
    for round_no in range(1, int(os.getenv("PREP_SELF_CHECKS", str(MAX_SELF_CHECKS))) + 1):
        gaps = completion_gaps(sc, store, workspace, t0, proposed)
        if not gaps:
            break
        store.audit("self_check", round=round_no, gaps=gaps)
        emit("self_check", gaps)
        result = drive({"messages": [HumanMessage(self_check_message(gaps))]})

    if appended:
        prof.write_text(prof.read_text(encoding="utf-8").replace("\n\n" + extra_profile.strip() + "\n", "\n", 1),
                        encoding="utf-8")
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
