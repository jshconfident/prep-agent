"""Turn a run directory into a human-readable execution record (trace.md).

The record answers the competition's tracing requirement without any external
service: input event -> plan -> every tool call (with args and result excerpt)
-> judgement + evidence -> approval decisions -> executed actions / reasons for
holding back -> final summary.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ACTION_TOOLS = {"send_email", "update_calendar_event", "create_calendar_event"}


def _load_jsonl(p: Path) -> list[dict[str, Any]]:
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _short(v: Any, n: int = 160) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def write_trace(run_dir: Path) -> Path:
    audit = _load_jsonl(run_dir / "audit.jsonl")
    msgs_p = run_dir / "messages.json"
    msgs = json.loads(msgs_p.read_text(encoding="utf-8")) if msgs_p.exists() else []
    start = next((a for a in audit if a["kind"] == "run_start"), {})
    end = next((a for a in audit if a["kind"] == "run_end"), {})

    L = [f"# 실행 기록 — {start.get('scenario', run_dir.name)}", ""]
    L += [f"- run_id: `{start.get('run_id', run_dir.name)}`",
          f"- 기준 시각: {start.get('now', '')}",
          f"- 모델: {start.get('model', '')}",
          f"- 소요: {end.get('seconds', '?')}초"]
    if start.get("prior_runs"):
        L.append(f"- 선행 실행(같은 작업공간): {', '.join(start['prior_runs'])}")
    if start.get("learned_preferences"):
        L.append("- 실행 시작 시 메모리에 있던 학습된 선호:")
        L += [f"  {line}" for line in start["learned_preferences"].splitlines()]
        L += [f"  - 승인 전 검증이 강제하는 규칙: {r['domain']} 로는 보내지 않고 {r['delegate_name']}({r['delegate']})에게 전달"
              for r in start.get("mail_rules", [])]
    aborted = [a for a in audit if a["kind"] in ("run_aborted", "reply_cut")]
    if aborted:
        L.append(f"- ⚠ 중단: {aborted[0]['reason']} — 그 시점까지의 기록")
    for a in audit:
        if a["kind"] == "out_of_scope_output":
            L.append(f"- ⚠ 검토 대상 밖 브리핑 {len(a['files'])}건을 결과물에서 빼서 out_of_scope/ 에 보관: "
                     f"{', '.join(a['files'])} (대상: {', '.join(a['scope'])})")
    L.append("")

    L += ["## 1. 입력 이벤트", "", "```json", json.dumps(start.get("trigger", {}), ensure_ascii=False, indent=2), "```", ""]
    human = next((m for m in msgs if m["type"] == "human"), None)
    if human:
        L += [f"> {human['text']}", ""]

    # plan
    todos = [c for m in msgs for c in m.get("tool_calls", []) if c["name"] == "write_todos"]
    if todos:
        L += ["## 2. 계획 (write_todos, 마지막 상태)", ""]
        for t in todos[-1]["args"].get("todos", []):
            L.append(f"- [{'x' if t.get('status') == 'completed' else ' '}] {t.get('content', '')}")
        L.append("")

    # tool calls
    results = {m.get("tool_call_id"): m for m in msgs if m["type"] == "tool"}
    L += ["## 3. 도구 호출 순서", "", "| # | 도구 | 인자 | 결과(요약) |", "|---|---|---|---|"]
    n = 0
    for m in msgs:
        for c in m.get("tool_calls", []):
            n += 1
            r = results.get(c.get("id"), {})
            name = c["name"] + (" 🔒" if c["name"] in ACTION_TOOLS else "")
            L.append(f"| {n} | {name} | `{_short(c['args'], 90)}` | {_short(r.get('text', ''), 90)} |")
    L += ["", "🔒 = 외부 행동(사용자 승인 필요)", ""]

    checks = [a for a in audit if a["kind"] == "self_check"]
    if checks:
        L += ["### 자기 점검 (러너가 실행 기록의 빈칸을 찾아 다시 지시)", ""]
        for c in checks:
            L.append(f"- {c['round']}회차:")
            L += [f"  - {'**이번 회차에 시킨 일** ' if g == c.get('focus') else ''}{g}" for g in c["gaps"]]
        L.append("")

    unresolved = [g for a in audit if a["kind"] == "self_check_unresolved" for g in a["gaps"]]
    if unresolved:
        L += ["- ⚠ 두 번씩 시켰지만 끝내 처리되지 않은 일:"] + [f"  - {g}" for g in unresolved] + [""]
    refused = [a for a in audit if a["kind"] in ("briefing_rejected", "briefing_giveup")]
    if refused:
        L += ["### 저장이 거부된 브리핑 (읽은 자료로 뒷받침되지 않음)", ""]
        L += [f"- {a['target_id']}{' (중단)' if a['kind'] == 'briefing_giveup' else ''}: {' / '.join(a['problems'])}" for a in refused]
        L.append("")

    relabelled = [(a["target_id"], x) for a in audit if a["kind"] == "briefing_saved" for x in a.get("fixed_citations", [])]
    if relabelled:
        L += ["### 출처 표기를 바로잡은 줄 (내용은 그대로, 실제로 그 사실이 있는 자료로 교체)", ""]
        L += [f"- {t}: {x}" for t, x in relabelled] + [""]

    # decisions
    decisions = [a for a in audit if a["kind"] == "decision"]
    L += ["## 4. 판단과 근거 (record_decision)", "", "| 대상 | 판단 | 이유 | 근거 |", "|---|---|---|---|"]
    for d in decisions:
        ev = ", ".join(d.get("evidence", [])) + (" (자동 보충)" if d.get("auto_evidence") else "")
        L.append(f"| {d['target_id']} | **{d['decision']}** | {_short(d['reason'], 120)} | {ev} |")
    if not decisions:
        L.append("| — | — | 판단 기록 없음 | |")
    L.append("")

    # approvals and executions
    approvals = [a for a in audit if a["kind"] == "approval"]
    executed = [a for a in audit if a["kind"] == "action_executed"]
    L += ["## 5. 승인 요청과 결과", ""]
    bounced = [a for a in audit if a["kind"] == "validation_reject"]
    if bounced:
        L += ["사전 자동 검증에서 걸러져 사용자에게 보이지 않은 제안:", ""]
        L += [f"- {b['tool']} `{_short(b['args'], 140)}` — {b['problem']}" for b in bounced]
        L.append("")
    if not approvals:
        L += ["- 외부 행동 제안 없음 (개입하지 않음)", ""]
    for a in approvals:
        d = a["decision"]
        extra = f" — 사유: {d.get('message')}" if d.get("message") else ""
        L.append(f"- **{a['tool']}** → `{d['type']}`{extra}")
        L.append(f"  - 제안 내용: `{_short(a['args'], 220)}`")
    L.append("")
    L += ["## 6. 실제 실행된 행동", ""]
    L += [f"- {e['name']}: `{_short(e['args'], 220)}`" for e in executed] or ["- 없음"]
    prefs = [a for a in audit if a["kind"] == "preference_saved"]
    if prefs:
        L += ["", "## 7. 학습된 선호 (메모리 저장)", ""] + [
            f"- {p['preference']}" + (" — 에이전트가 저장하지 않아 러너가 거절 사유 원문을 보완 저장" if p.get("by") == "runner_fallback" else "")
            for p in prefs]
    outputs = end.get("outputs", [])
    L += ["", "## 8. 생성된 결과물", ""] + ([f"- `{o}`" for o in outputs] or ["- 없음"])
    final_p = run_dir / "final.md"
    if final_p.exists():
        L += ["", "## 9. 최종 요약", "", final_p.read_text(encoding="utf-8")]
    out = run_dir / "trace.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out
