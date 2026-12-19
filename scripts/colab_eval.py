"""Colab 평가를 이 PC의 명령줄에서 돌린다 (Google 공식 `colab` CLI 사용, GitHub 토큰 불필요).

    python scripts/colab_eval.py start --rounds 2 3   # T4 할당 → 코드 업로드 → 백그라운드 평가 시작
    python scripts/colab_eval.py status               # 진행 상황과 로그 끝부분
    python scripts/colab_eval.py pull                 # 지금까지의 결과를 colab_results/ 로 내려받기
    python scripts/colab_eval.py stop                 # 결과를 내려받고 VM 반납 (사용량 소모 중단)

VM이 중간에 사라지면 `start` 를 다시 실행한다. 내려받아 둔 결과를 올려서 끝난 시나리오는 건너뛴다.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "colab_results"
SESSION = "prep-eval"
ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def colab(*args, code: str | None = None, check: bool = True, timeout: int = 180) -> str:
    """colab CLI 한 번 실행. CLI 자체의 --timeout 이 듣지 않고 멈춘 적이 있어(2026-12-19) 여기서도 끊는다."""
    p = subprocess.Popen([shutil.which("colab") or "colab", *map(str, args)], env=ENV, encoding="utf-8", errors="replace",
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        raw, _ = p.communicate(code or "", timeout=timeout)
    except subprocess.TimeoutExpired:
        # Windows 의 colab.exe 는 자식 파이썬을 띄운다. 자식까지 끝내지 않으면 출력 파이프가 닫히지 않아 계속 기다린다.
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            p.kill()
        raise SystemExit(f"colab {args[0]} 실패: {timeout}초 동안 응답 없음 (VM 안의 평가는 따로 돌므로 다시 시도하면 된다)")
    out = "\n".join(x for x in raw.splitlines() if "new version" not in x and "colab update" not in x and "silence this" not in x)
    if check and p.returncode:
        raise SystemExit(f"colab {args[0]} 실패:\n{out}")
    return out


def python(code: str) -> str:
    # VM 과의 연결이 가끔 끊겨 응답이 없다. 여기서 보내는 코드는 두 번 실행돼도 되는 것뿐이라 다시 시도한다.
    for left in (2, 1, 0):
        try:
            return colab("exec", "-s", SESSION, "--timeout", "45", code=code, timeout=60)
        except SystemExit as e:
            if not left:
                raise
            print(f"다시 시도: {str(e).splitlines()[0]}", file=sys.stderr, flush=True)


def start(args) -> None:
    if subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True).stdout:
        raise SystemExit("커밋하지 않은 변경이 있다. 커밋된 코드만 올린다.")
    if SESSION not in colab("sessions"):
        print(colab("new", "-s", SESSION, *([] if args.check else ["--gpu", "T4"]), timeout=600))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        subprocess.run(["git", "bundle", "create", "-q", str(tmp / "prep.bundle"), "main"], cwd=ROOT, check=True)
        # Windows 에서 CRLF 로 체크아웃돼도 VM 에는 LF 로 올린다.
        (tmp / "job.sh").write_bytes((ROOT / "scripts/colab_job.sh").read_bytes().replace(b"\r\n", b"\n"))
        for name in ("prep.bundle", "job.sh"):
            colab("upload", "-s", SESSION, tmp / name, f"/content/{name}", timeout=600)
        if (LOCAL / "prep_eval").exists() and not args.check:
            with tarfile.open(tmp / "resume.tgz", "w:gz") as t:
                t.add(LOCAL / "prep_eval", "prep_eval")
            colab("upload", "-s", SESSION, tmp / "resume.tgz", "/content/resume.tgz", timeout=600)
            python("import subprocess; subprocess.run(['tar', 'xzf', '/content/resume.tgz', '-C', '/content'], check=True)")
    job = ["check"] if args.check else ["run", *map(str, args.rounds)]
    # 이미 도는 작업이 있으면 두 번 시작하지 않는다.
    print(python(f"""
import subprocess
if subprocess.run(['pgrep', '-f', '/content/job.sh']).returncode == 0:
    print('이미 실행 중')
else:
    subprocess.Popen(['bash', '/content/job.sh', *{job!r}], stdout=open('/content/job.log', 'a'),
                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    print('시작함')
"""))


def status(_args) -> None:
    print(python("""
import subprocess
from pathlib import Path
print('실행 중' if subprocess.run(['pgrep', '-f', '/content/job.sh'], stdout=subprocess.DEVNULL).returncode == 0 else '작업 없음(끝났거나 멈춤)')
for d in sorted(Path('/content/prep_eval').glob('round_?')):
    print(d.name, len(list(d.glob('*.json'))), '/ 13')
log = Path('/content/job.log')
print('\\n'.join(log.read_text(errors='replace').splitlines()[-15:]) if log.exists() else '로그 없음')
"""))
    print(colab("usage"))


def pull(_args) -> None:
    python("""
import subprocess
from pathlib import Path
Path('/content/prep_eval').mkdir(exist_ok=True)
subprocess.run(['tar', 'czf', '/content/out.tgz', '-C', '/content', 'prep_eval', 'job.log'], check=True)
""")
    LOCAL.mkdir(exist_ok=True)
    tgz = LOCAL / "out.tgz"
    colab("download", "-s", SESSION, "/content/out.tgz", tgz, timeout=600)
    with tarfile.open(tgz) as t:
        t.extractall(LOCAL, filter="data")
    tgz.unlink()
    print("받음:", *(f"{d.name} {len(list(d.glob('*.json')))}/13" for d in sorted((LOCAL / 'prep_eval').glob('round_?'))))


def stop(args) -> None:
    pull(args)
    print(colab("stop", "-s", SESSION))
    print(colab("sessions"))


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(required=True)
    s = sub.add_parser("start")
    s.add_argument("--rounds", type=int, nargs="+", default=[2, 3])
    s.add_argument("--check", action="store_true", help="GPU 없이 설치와 조건만 점검 (평가는 하지 않음)")
    s.set_defaults(func=start)
    for name, fn in (("status", status), ("pull", pull), ("stop", stop)):
        sub.add_parser(name).set_defaults(func=fn)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
