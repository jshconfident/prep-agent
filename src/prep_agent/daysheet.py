"""'오늘 한 장' — one page the user reads first after a schedule check.

Built deterministically by the runner from what the agent actually recorded
(decisions, approved/rejected actions, executed calendar changes, briefing
files). The model writes nothing here, so the page cannot claim work that was
not done: it shows what was decided, what changed (before → after), what is
waiting for approval, and what Prep deliberately left alone and why.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .store import Store, is_briefing_for, parse_dt

MARK = {"PREP": "📝 준비", "ACT": "⚡ 조치", "SKIP": "— 건드리지 않음"}


def _hm(s: str) -> str:
    return s[11:16]


def _moved(before: dict[str, str], after: dict[str, str]) -> tuple[str, str]:
    """Start before and after; the date is shown when the meeting went to another day."""
    if before["start"][:10] == after["start"][:10]:
        return _hm(before["start"]), _hm(after["start"])
    md = lambda s: f"{int(s[5:7])}/{int(s[8:10])} {_hm(s)}"  # noqa: E731
    return md(before["start"]), md(after["start"])


def write_daysheet(sc: dict[str, Any], store: Store, workspace: Path, targets: list[str],
                   proposed: list[dict[str, Any]], outputs: list[str]) -> str | None:
    t = sc["trigger"]
    if t["type"] != "schedule" or not targets:
        return None
    audit = store.read_audit()
    decisions: dict[str, dict[str, Any]] = {}
    for a in audit:
        if a["kind"] == "decision":
            decisions[a["target_id"]] = a
    changes: dict[str, dict[str, Any]] = {}
    for a in audit:
        if a["kind"] == "action_executed" and a["name"] == "update_calendar_event":
            eid = a["args"]["event_id"]
            first = changes.get(eid, {}).get("before") or a["args"]["before"]
            changes[eid] = {"before": first, "after": a["args"]["after"]}
    held = {a["args"].get("event_id") for a in audit if a["kind"] == "validation_giveup"}
    day = parse_dt(t["window_start"]).date().isoformat()

    rows = []
    for eid in sorted(targets, key=lambda i: (store.get_event(i) or {}).get("start", "")):
        ev = store.get_event(eid)
        d = decisions.get(eid)
        if eid in changes:
            c = changes[eid]
            old, new = _moved(c["before"], c["after"])
            when = f"~~{old}~~ → **{new}~{_hm(c['after']['end'])}**"
        else:
            when = f"{_hm(ev['start'])}~{_hm(ev['end'])}"
        brief = next((o for o in outputs if is_briefing_for(o, eid)), None)
        link = f"[브리핑]({Path(brief).name})" if brief else ""
        status = "⚠ 자동 검증 실패로 보류" if eid in held else ""
        label = MARK.get(d["decision"], d["decision"]) if d else "❓ 판단 없음"
        reason = (d["reason"] if d else "").replace("|", "/").replace("\n", " ")
        rows.append(f"| {when} | {ev['title']} | {label} | {reason if len(reason) <= 90 else reason[:89] + '…'} | {link} {status} |")

    approvals = [a for a in audit if a["kind"] == "approval"]
    L = [f"# 오늘 한 장 — {day}", "",
         f"Prep이 {sc['now'][11:16]} 점검에서 일정 {len(targets)}개를 확인했습니다. "
         f"준비 {sum(1 for d in decisions.values() if d['target_id'] in targets and d['decision'] == 'PREP')}개 · "
         f"조치 {sum(1 for d in decisions.values() if d['target_id'] in targets and d['decision'] == 'ACT')}개 · "
         f"건드리지 않음 {sum(1 for d in decisions.values() if d['target_id'] in targets and d['decision'] == 'SKIP')}개.",
         "", "| 시간 | 일정 | 판단 | 이유 | 준비물 |", "|---|---|---|---|---|", *rows, ""]
    if changes:
        L += ["## 바뀐 일정", ""]
        for eid, c in changes.items():
            ev = store.get_event(eid)
            old, new = _moved(c["before"], c["after"])
            L.append(f"- {ev['title']}: {old}~{_hm(c['before']['end'])} → {new}~{_hm(c['after']['end'])}")
        L.append("")
    if approvals:
        L += ["## 승인 결과", ""]
        for a in approvals:
            args, dec = a["args"], a["decision"]["type"]
            what = (f"메일 → {', '.join(args.get('to', []))} ({args.get('subject', '')})" if a["tool"] == "send_email"
                    else f"일정 {(store.get_event(args.get('event_id', '')) or args).get('title', '')} → "
                         f"{(args.get('new_start') or args.get('start', ''))[5:16].replace('T', ' ')}")
            word = {"approve": "실행됨", "edit": "수정 후 실행됨", "reject": "거절됨 (실행 안 함)"}.get(dec, dec)
            msg = f" — {a['decision'].get('message')}" if dec == "reject" and a["decision"].get("message") else ""
            L.append(f"- {word}: {what}{msg}")
        L.append("")
    L += ["---", "이 페이지는 에이전트의 판단 기록과 실제 실행 결과로 자동 생성됩니다. 근거와 전체 과정은 실행 기록(trace.md)에 있습니다."]
    rel = f"outputs/{day}/today.md"
    p = workspace / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    return rel
