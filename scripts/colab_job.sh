#!/bin/bash
# Colab VM 안에서 도는 작업. scripts/colab_eval.py 가 올리고 백그라운드로 실행한다.
# 사용: colab_job.sh check | run <회차>...
set -eo pipefail
mode=$1; shift
cd /content
command -v zstd > /dev/null || { apt-get -qq update; apt-get -qq install -y zstd; } > /dev/null 2>&1
[ "$(ollama --version 2>/dev/null | grep -o '0\.40\.23' | head -1)" = 0.40.23 ] \
  || curl -fsSL https://ollama.com/install.sh | OLLAMA_VERSION=0.40.23 sh > /dev/null 2>&1
alive() { curl -fs http://127.0.0.1:11434/api/version > /dev/null; }
# `alive || … &` 로 쓰면 이 스크립트의 복사본이 남아 끝난 뒤에도 "실행 중"으로 보인다.
if ! alive; then
  setsid nohup ollama serve > /content/ollama.log 2>&1 < /dev/null &
fi
for _ in $(seq 60); do alive && break; sleep 1; done
ollama --version
ollama pull qwen3:8b > /content/pull.log 2>&1 || { tail -c 500 /content/pull.log; exit 1; }
rm -rf prep && git clone -q -b main prep.bundle prep  # 결과는 /content/prep_eval 에 따로 있다
cd prep
git log --oneline -1
command -v uv > /dev/null || pip -q install uv
uv sync -q
export PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1
uv run python tests/test_pipeline.py | tail -3
uv run python scripts/eval_resume.py check
if [ "$mode" = run ]; then
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
  uv run python scripts/eval_resume.py run --rounds "$@" --out /content/prep_eval
fi
echo JOB_DONE
