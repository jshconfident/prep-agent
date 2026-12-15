"""Command line entry point.

  uv run prep run s1                 # 시나리오 실행, 승인은 터미널에서 직접
  uv run prep run s1 --approve auto  # 모두 자동 승인 (데모/평가용)
  uv run prep eval                   # 전체 평가 시나리오 실행 → reports/eval_*.md
  uv run prep reset                  # 개인화 메모리 초기화
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from .runner import auto_approver, auto_rejecter, load_scenario, run_with_requirements
from .store import ROOT, Store, prepare_workspace

console = Console()


def interactive_approver(action: dict, store: Store) -> dict:
    args = action.get("args", {})
    body = json.dumps(args, ensure_ascii=False, indent=2)
    console.print(Panel(body, title=f"[bold yellow]승인 요청: {action['name']}[/]", subtitle="a=승인 / e=수정 / r=거절"))
    choice = Prompt.ask("결정", choices=["a", "e", "r"], default="a")
    if choice == "a":
        return {"type": "approve"}
    if choice == "r":
        reason = Prompt.ask("거절 이유(선호로 학습됩니다, 비워도 됨)", default="")
        return {"type": "reject", "message": reason or "사용자가 거절함"}
    console.print("수정할 필드를 JSON으로 입력하세요 (예: {\"subject\": \"새 제목\"})")
    while True:
        try:
            patch = json.loads(Prompt.ask("patch", default="{}"))
            if isinstance(patch, dict):
                break
            console.print("[red]JSON 객체({...})여야 합니다.[/]")
        except json.JSONDecodeError as e:
            console.print(f"[red]JSON 형식 오류: {e.msg}. 다시 입력하세요.[/]")
    return {"type": "edit", "edited_action": {"name": action["name"], "args": {**args, **patch}}}


def _print_result(res) -> None:
    t = Table(title="판단 기록 (record_decision)")
    for col in ("대상", "판단", "이유", "근거"):
        t.add_column(col)
    for d in res.decisions:
        t.add_row(d["target_id"], d["decision"], d["reason"][:80], ", ".join(d.get("evidence", []))[:60])
    console.print(t)
    if res.proposed_actions:
        a = Table(title="외부 행동 제안 → 승인 결과")
        for col in ("도구", "핵심 인자", "결정"):
            a.add_column(col)
        for p in res.proposed_actions:
            key = p["args"].get("event_id") or ", ".join(p["args"].get("to", [])) or p["args"].get("title", "")
            a.add_row(p["name"], str(key), p["decision"]["type"])
        console.print(a)
    console.print(Panel("\n".join(res.outputs) or "(없음)", title="생성된 결과물 (workspace/)"))
    console.print(Panel(Markdown(res.final_text), title="에이전트 최종 요약"))
    console.print(f"[dim]run_id={res.run_id}  소요 {res.seconds}s  감사로그: {res.run_dir / 'audit.jsonl'}[/]")
    if os.getenv("LANGSMITH_TRACING", "").lower() == "true" and os.getenv("LANGSMITH_API_KEY"):
        console.print(f"[dim]LangSmith project: {os.getenv('LANGSMITH_PROJECT', 'default')} (run name: prep:{res.scenario['id']})[/]")


def cmd_run(args) -> None:
    sc = load_scenario(args.scenario)
    approver = {"auto": auto_approver, "reject": auto_rejecter, "ask": interactive_approver}[args.approve]
    console.rule(f"[bold]{sc.get('title', sc['id'])}")

    def on_event(kind, payload):
        if kind == "approval_decision" and args.approve != "ask":
            console.print(f"[dim]  ↳ 자동 결정: {payload['type']}[/]")

    console.print("[dim]에이전트 실행 중... (1~3분)[/]")
    if sc.get("requires"):
        console.print(f"[dim]선행 시나리오 {sc['requires']}를 같은 작업공간에서 먼저 실행합니다"
                      f"{'' if args.fresh else ' (--fresh 가 없으면 건너뜀: 이미 실행했다고 가정)'}.[/]")
    res = run_with_requirements(sc, approver=approver, fresh_workspace=args.fresh, on_event=on_event,
                                use_policy=args.approve != "ask")
    _print_result(res)


def cmd_eval(args) -> None:
    from .evaluate import run_eval

    run_eval(args.only, repeats=args.repeats)


def cmd_reset(args) -> None:
    prepare_workspace(ROOT / "workspace", fresh=True)
    console.print("workspace/ 초기화 완료 (프로필 메모리 원복, 결과물 삭제)")


def main(argv=None) -> None:
    load_dotenv(ROOT / ".env")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="prep", description="Prep — 회의 준비 개인 에이전트")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="시나리오(이벤트) 실행")
    r.add_argument("scenario", help="scenarios/ 아래 파일명 접두어 (예: s1) 또는 경로")
    r.add_argument("--approve", choices=["ask", "auto", "reject"], default="ask")
    r.add_argument("--fresh", action="store_true", help="workspace(메모리·결과물) 초기화 후 실행")
    r.set_defaults(func=cmd_run)
    e = sub.add_parser("eval", help="평가 시나리오 전체 실행")
    e.add_argument("--only", nargs="*", default=None)
    e.add_argument("--repeats", type=int, default=1)
    e.set_defaults(func=cmd_eval)
    s = sub.add_parser("reset", help="workspace 초기화")
    s.set_defaults(func=cmd_reset)
    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
