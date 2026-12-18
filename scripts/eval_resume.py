"""끊겨도 이어서 도는 평가 (Colab용).

채점과 집계는 `prep eval` 과 같은 코드(prep_agent.evaluate)를 그대로 쓴다.
다른 점은 시나리오 하나가 끝날 때마다 --out 에 저장하고, 다시 실행하면 끝난 것은 건너뛴다는 것뿐이다.

    uv run python scripts/eval_resume.py run --rounds 2 3 --out /content/drive/MyDrive/prep_eval
    uv run python scripts/eval_resume.py merge reports/eval_A.json round_2.json round_3.json
"""

import argparse
import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

FROZEN = "8f4fd11"  # 1회차를 돌린 코드
FROZEN_PATHS = ["src", "scenarios", "data", "pyproject.toml", "uv.lock"]
MODEL = "qwen3:8b"
MODEL_DIGEST = "500a1f067a9f"
# 1회차와 같은 설정. prep_agent 를 불러오기 전에 정한다.
os.environ["PREP_MODEL"] = f"ollama:{MODEL}"
os.environ["PREP_NUM_CTX"] = "16384"

from prep_agent import evaluate  # noqa: E402
from prep_agent.runner import runs_root  # noqa: E402
from prep_agent.store import ROOT  # noqa: E402


class SavedError(Exception):
    """저장해 둔 실행 실패를 집계에 그대로 다시 넣는다."""

    def __repr__(self) -> str:
        return str(self)


def ollama_model() -> str | None:
    """설치된 모델의 digest. 서버가 응답하지 않으면 None."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=10) as r:
            models = json.load(r)["models"]
    except OSError:
        return None
    return next((m["digest"].removeprefix("sha256:") for m in models if m["name"] == MODEL), "")


def check_same_conditions() -> None:
    if subprocess.run(["git", "diff", "--quiet", FROZEN, "--", *FROZEN_PATHS], cwd=ROOT).returncode:
        raise SystemExit(f"에이전트 코드나 시나리오가 1회차({FROZEN})와 다르다. 섞어서 집계할 수 없다.")
    digest = ollama_model()
    if digest is None:
        raise SystemExit("Ollama 서버가 응답하지 않는다. 노트북의 1번 셀을 다시 실행하라.")
    if not digest.startswith(MODEL_DIGEST):
        raise SystemExit(f"{MODEL} 이 없거나 1회차와 다른 버전이다 (digest: {digest[:12] or '없음'}).")


def save_json(path: Path, data) -> None:
    """쓰다가 끊겨도 반쪽 파일이 '완료'로 보이지 않게 한다."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def run_one(stem: str) -> tuple[dict, list[Path]]:
    """시나리오 하나를 `prep eval --only` 와 똑같이 돌리고 채점 결과와 실행 폴더를 돌려준다."""
    before = set(runs_root().glob("2*"))
    report = evaluate.run_eval(only=[stem], repeats=1)
    score = json.loads(report.with_suffix(".json").read_text(encoding="utf-8"))["scores"][0]
    report.unlink()  # 한 건짜리 리포트는 남기지 않는다
    report.with_suffix(".json").unlink()
    return score, sorted(set(runs_root().glob("2*")) - before)


def merge(score_lists: list[list[dict]]) -> Path:
    """저장된 점수들을 evaluate.run_eval 의 집계·리포트 코드에 통과시킨다(모델은 부르지 않는다)."""
    stems = sorted(p.stem for p in (ROOT / "scenarios").glob("*.json"))
    for i, scores in enumerate(score_lists, 1):
        if sorted(s["scenario"] for s in scores) != stems:
            raise SystemExit(f"{i}번째 입력이 전체 시나리오 {len(stems)}개와 맞지 않는다.")
    queue = iter([next(s for s in scores if s["scenario"] == stem) for scores in score_lists for stem in stems])

    def replay(sc, **_):
        saved = next(queue)
        assert saved["scenario"] == sc["id"], (saved["scenario"], sc["id"])
        if "error" in saved:
            raise SavedError(saved["error"])
        return saved

    original = evaluate.run_with_requirements, evaluate.score
    evaluate.run_with_requirements, evaluate.score = replay, lambda saved: saved
    try:
        return evaluate.run_eval(repeats=len(score_lists))
    finally:
        evaluate.run_with_requirements, evaluate.score = original


def cmd_run(args) -> None:
    check_same_conditions()
    out = Path(args.out)
    stems = sorted(p.stem for p in (ROOT / "scenarios").glob("*.json"))
    for rnd in args.rounds:
        done = out / f"round_{rnd}"
        done.mkdir(parents=True, exist_ok=True)
        for stem in stems:
            target = done / f"{stem}.json"
            if target.exists():
                print(f"{rnd}회차 {stem}: 이미 끝남, 건너뜀", flush=True)
                continue
            score, run_dirs = run_one(stem)
            if "error" in score and ollama_model() is None:
                raise SystemExit("Ollama 서버가 멈췄다. 이 시나리오는 저장하지 않았다. 1번 셀부터 다시 실행하면 이어서 돈다.")
            for d in run_dirs:
                shutil.copytree(d, out / "runs" / d.name, dirs_exist_ok=True)
            save_json(target, score)  # 실행 기록을 다 복사한 뒤에 완료로 표시
        scores = [json.loads((done / f"{s}.json").read_text(encoding="utf-8")) for s in stems]
        report = merge([scores])
        shutil.copy(report, out / f"round_{rnd}.md")
        shutil.copy(report.with_suffix(".json"), out / f"round_{rnd}.json")
        print(f"{rnd}회차 완료 → {out / f'round_{rnd}.md'}", flush=True)


def cmd_merge(args) -> None:
    merge([json.loads(Path(p).read_text(encoding="utf-8"))["scores"] for p in args.reports])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(required=True)
    r = sub.add_parser("run", help="회차별로 평가하고 하나씩 저장")
    r.add_argument("--rounds", type=int, nargs="+", required=True)
    r.add_argument("--out", required=True)
    r.set_defaults(func=cmd_run)
    c = sub.add_parser("check", help="코드와 모델이 1회차와 같은지만 확인")
    c.set_defaults(func=lambda _: (check_same_conditions(), print("1회차와 같은 조건")))
    m = sub.add_parser("merge", help="회차별 리포트(.json)를 하나로 집계")
    m.add_argument("reports", nargs="+")
    m.set_defaults(func=cmd_merge)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
