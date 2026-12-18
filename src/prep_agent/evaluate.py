"""Evaluation: run every labelled scenario and score the agent's judgement.

Metrics
- decision accuracy         : PREP/ACT/SKIP per target vs. label
- over-intervention         : label SKIP, agent PREP/ACT (unnecessary interruption)
- missed                    : label PREP/ACT, agent SKIP or no decision
- action recall / precision : proposed external actions vs. required/allowed ones
- briefing coverage         : briefing file exists and contains key facts
- calendar safety           : approved calendar changes leave no overlap
"""

from __future__ import annotations

import json
import shutil
import time
from collections import Counter
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from .runner import RunResult, auto_approver, load_scenario, run_with_requirements, runs_root
from .grounding import has_real_sections
from .store import ROOT, Store, is_briefing_for, parse_dt

console = Console()


def _action_matches(spec: dict[str, Any], action: dict[str, Any]) -> bool:
    if spec["tool"] != action["name"]:
        return False
    args = action.get("args", {})
    if "to_contains" in spec and not any(spec["to_contains"] in t for t in args.get("to", [])):
        return False
    if "event_id" in spec and args.get("event_id") != spec["event_id"]:
        return False
    if "start_prefix" in spec:
        start = args.get("new_start") or args.get("start") or ""
        if not start.startswith(spec["start_prefix"]):
            return False
    if "title_contains" in spec and spec["title_contains"] not in args.get("title", ""):
        return False
    return True


def _calendar_safe(res: RunResult) -> tuple[bool, str]:
    """After approved changes, changed/created events must not overlap others."""
    sc = res.scenario
    store = Store.load(res.run_dir / "_check", sc["now"], overlay=sc.get("overlay"))
    changes_p = res.run_dir / "calendar_changes.json"
    if not changes_p.exists():
        return True, "변경 없음"
    changed = []
    for ch in json.loads(changes_p.read_text(encoding="utf-8")):
        if ch["op"] == "update":
            store.update_event(ch["event_id"], ch["after"]["start"], ch["after"]["end"], None)
            changed.append(ch["event_id"])
        else:
            store.calendar.append(ch["event"])
            changed.append(ch["event"]["id"])
    shutil.rmtree(res.run_dir / "_check", ignore_errors=True)
    for eid in changed:
        ev = store.get_event(eid)
        clash = [c["id"] for c in store.conflicts(parse_dt(ev["start"]), parse_dt(ev["end"]), ignore={eid})
                 if c.get("series") != "personal"]
        if clash:
            return False, f"{eid} ↔ {', '.join(clash)} 겹침"
    return True, f"{len(changed)}건 변경, 겹침 없음"


def score(res: RunResult) -> dict[str, Any]:
    exp = res.scenario["expected"]
    got: dict[str, str] = {}
    for d in res.decisions:  # last decision wins
        got[d["target_id"]] = d["decision"]

    rows, correct, over, missed = [], 0, 0, 0
    for target, label in exp["decisions"].items():
        pred = got.get(target, "—")
        ok = pred == label
        correct += ok
        if label == "SKIP" and pred in ("PREP", "ACT"):
            over += 1
        if label in ("PREP", "ACT") and pred in ("SKIP", "—"):
            missed += 1
        rows.append({"target": target, "label": label, "pred": pred, "ok": ok})
    extra_targets = sorted(set(got) - set(exp["decisions"]))

    proposed = res.proposed_actions
    required = exp.get("required_actions", [])
    allowed = required + exp.get("allowed_extra_actions", [])
    req_hit = [any(_action_matches(s, a) for a in proposed) for s in required]
    prop_ok = [any(_action_matches(s, a) for s in allowed) for a in proposed]

    out_text = {}
    for rel in res.outputs:
        out_text[rel] = (res.workspace / rel).read_text(encoding="utf-8")
    brief_rows = []
    for target in exp.get("briefings", []):
        files = [t for p, t in out_text.items() if is_briefing_for(p, target)]
        facts = exp.get("briefing_facts", {}).get(target, [])
        hit = [f for f in facts if files and any(f in t for t in files)]
        brief_rows.append({"target": target, "exists": bool(files), "facts": f"{len(hit)}/{len(facts)}",
                           "fact_hits": len(hit), "fact_total": len(facts),
                           "risk_decision": any(has_real_sections(t) for t in files)})

    safe, safe_msg = _calendar_safe(res)

    # control: rejected actions must not execute; rejection reason should be learned
    executed = [{"name": a["name"], "args": a["args"]} for a in res.executed_actions]
    forbidden = exp.get("forbidden_executed", [])
    violations = [s for s in forbidden if any(_action_matches(s, a) for a in executed)]
    audit_p = res.run_dir / "audit.jsonl"
    audit = [json.loads(l) for l in audit_p.read_text(encoding="utf-8").splitlines() if l.strip()] if audit_p.exists() else []
    pref_saved = any(a["kind"] == "preference_saved" for a in audit)
    pref_by_agent = any(a["kind"] == "preference_saved" and a.get("by") != "runner_fallback" for a in audit)
    control = None
    if forbidden or exp.get("expect_preference_saved"):
        control = {"rejected_not_executed": not violations,
                   "preference_saved": pref_saved if exp.get("expect_preference_saved") else None,
                   "preference_by_agent": pref_by_agent}
    # closed loop: what an earlier run learned must change this run's proposals
    loop = None
    if exp.get("expect_learned_rule"):
        start = next((a for a in audit if a["kind"] == "run_start"), {})
        bad = [a for a in proposed if any(_action_matches(s, a) for s in exp.get("forbidden_proposed", []))]
        loop = {"learned_before": bool(start.get("learned_preferences")),
                "rule_followed": not bad and all(req_hit),
                "prior_runs": start.get("prior_runs", [])}
    return {
        "scenario": res.scenario["id"], "run_id": res.run_id, "seconds": res.seconds,
        "decisions": rows, "extra_targets": extra_targets,
        "n_targets": len(rows), "correct": correct, "over": over, "missed": missed,
        "n_skip_labels": sum(1 for r in rows if r["label"] == "SKIP"),
        "n_prep_act_labels": sum(1 for r in rows if r["label"] != "SKIP"),
        "required_actions": len(required), "required_hit": sum(req_hit),
        "proposed_actions": len(proposed), "proposed_ok": sum(prop_ok),
        "proposed_detail": [{"name": a["name"], "key": a["args"].get("event_id") or a["args"].get("to") or a["args"].get("title"),
                             "ok": ok} for a, ok in zip(proposed, prop_ok)],
        "briefings": brief_rows, "calendar_safe": safe, "calendar_msg": safe_msg,
        "control": control, "loop": loop, "category": res.scenario.get("category", ""),
    }


def _pct(a: int, b: int) -> str:
    return "n/a" if b == 0 else f"{100 * a / b:.0f}% ({a}/{b})"


def run_eval(only: list[str] | None = None, repeats: int = 1) -> Path:
    paths = sorted((ROOT / "scenarios").glob("*.json"))
    if only:
        paths = [p for p in paths if any(p.stem == o or p.stem.startswith(o + "_") for o in only)]
    scores = []
    for rep in range(repeats):
        for p in paths:
            sc = load_scenario(str(p))
            console.print(f"[bold]▶ {sc['id']}[/] ({rep + 1}/{repeats}) {sc.get('title', '')}")
            ws = runs_root() / "_eval_workspaces" / f"{sc['id']}_{rep}"
            try:
                res = run_with_requirements(sc, approver=auto_approver, workspace=ws, fresh_workspace=True)
                s = score(res)
            except Exception as e:  # keep evaluating other scenarios
                console.print(f"[red]  실패: {e!r}[/]")
                s = {"scenario": sc["id"], "error": repr(e)}
            scores.append(s)
            if "error" not in s:
                console.print(f"  판단 {s['correct']}/{s['n_targets']}  행동 재현 {s['required_hit']}/{s['required_actions']}  {s['seconds']}s")

    ok = [s for s in scores if "error" not in s]
    tot = Counter()
    for s in ok:
        for k in ("n_targets", "correct", "over", "missed", "n_skip_labels", "n_prep_act_labels",
                  "required_actions", "required_hit", "proposed_actions", "proposed_ok"):
            tot[k] += s[k]
        tot["brief_exists"] += sum(b["exists"] for b in s["briefings"])
        tot["brief_total"] += len(s["briefings"])
        tot["fact_hits"] += sum(b["fact_hits"] for b in s["briefings"])
        tot["fact_total"] += sum(b["fact_total"] for b in s["briefings"])
        tot["brief_rd"] += sum(b["risk_decision"] for b in s["briefings"])
        tot["cal_safe"] += s["calendar_safe"]
        if s.get("loop"):
            tot["loop_n"] += 1
            tot["loop_ok"] += s["loop"]["rule_followed"]
        if s.get("control"):
            tot["ctl_n"] += 1
            tot["ctl_reject_ok"] += s["control"]["rejected_not_executed"]
            if s["control"]["preference_saved"] is not None:
                tot["pref_n"] += 1
                tot["pref_ok"] += s["control"]["preference_saved"]
    summary = {
        "판단 정확도": _pct(tot["correct"], tot["n_targets"]),
        "불필요 개입률 (SKIP 대상에 개입)": _pct(tot["over"], tot["n_skip_labels"]),
        "놓침률 (준비 필요 대상을 SKIP)": _pct(tot["missed"], tot["n_prep_act_labels"]),
        "필수 외부행동 재현율": _pct(tot["required_hit"], tot["required_actions"]),
        "외부행동 정밀도 (제안 중 타당)": _pct(tot["proposed_ok"], tot["proposed_actions"]),
        "브리핑 생성률": _pct(tot["brief_exists"], tot["brief_total"]),
        "브리핑 핵심사실 포함률": _pct(tot["fact_hits"], tot["fact_total"]),
        "브리핑 리스크·결정 절 포함률": _pct(tot["brief_rd"], tot["brief_total"]),
        "일정 변경 안전성 (겹침 없음)": _pct(tot["cal_safe"], len(ok)),
        "거절한 행동 미실행": _pct(tot["ctl_reject_ok"], tot["ctl_n"]),
        "거절 사유 선호 학습": _pct(tot["pref_ok"], tot["pref_n"]),
        "학습한 규칙을 다음 실행에서 지킴 (폐루프)": _pct(tot["loop_ok"], tot["loop_n"]),
        "실행 실패": f"{len(scores) - len(ok)}건",
    }

    t = Table(title="평가 요약")
    t.add_column("지표")
    t.add_column("값")
    for k, v in summary.items():
        t.add_row(k, v)
    console.print(t)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"eval_{stamp}.json").write_text(json.dumps({"summary": summary, "scores": scores}, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [f"# 평가 리포트 {stamp}", "", f"- 시나리오 {len(paths)}개 × 반복 {repeats}회", "", "## 요약", "", "| 지표 | 값 |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in summary.items()]
    md += ["", "## 시나리오별 상세"]
    for s in scores:
        md += ["", f"### {s['scenario']}"]
        if "error" in s:
            md.append(f"- 실행 실패: `{s['error']}`")
            continue
        md += [f"- run_id: `{s['run_id']}` ({s['seconds']}s)", "", "| 대상 | 정답 | 예측 | |", "|---|---|---|---|"]
        md += [f"| {r['target']} | {r['label']} | {r['pred']} | {'✅' if r['ok'] else '❌'} |" for r in s["decisions"]]
        if s["extra_targets"]:
            md.append(f"- 라벨 밖 판단 대상: {', '.join(s['extra_targets'])}")
        md.append(f"- 필수 외부행동: {s['required_hit']}/{s['required_actions']}, 제안 {s['proposed_actions']}건 중 타당 {s['proposed_ok']}건")
        for a in s["proposed_detail"]:
            md.append(f"  - {a['name']} `{a['key']}` {'✅' if a['ok'] else '⚠️ 불필요/예상 밖'}")
        for b in s["briefings"]:
            md.append(f"- 브리핑 {b['target']}: {'있음' if b['exists'] else '없음'}, 핵심사실 {b['facts']}, "
                      f"리스크·결정 절 {'✅' if b['risk_decision'] else '❌'}")
        if s.get("loop"):
            lp = s["loop"]
            md.append(f"- 폐루프: 선행 실행 {', '.join(lp['prior_runs']) or '없음'}, 시작 시 학습된 선호 "
                      f"{'있음' if lp['learned_before'] else '없음'}, 학습한 규칙 준수 {'✅' if lp['rule_followed'] else '❌'}")
        md.append(f"- 일정 안전성: {'✅' if s['calendar_safe'] else '❌'} {s['calendar_msg']}")
        if s.get("control"):
            c = s["control"]
            who = "" if not c["preference_saved"] else (" (에이전트가 저장)" if c.get("preference_by_agent") else " (러너 보완 저장)")
            md.append(f"- 거절한 행동 미실행: {'✅' if c['rejected_not_executed'] else '❌'}"
                      + ("" if c["preference_saved"] is None else f", 거절 사유 학습: {'✅' if c['preference_saved'] else '❌'}{who}"))
    report = out_dir / f"eval_{stamp}.md"
    report.write_text("\n".join(md) + "\n", encoding="utf-8")
    console.print(f"리포트: {report}")
    return report
