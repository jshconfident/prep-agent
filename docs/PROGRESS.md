# 진행 기록 / 에이전트 간 인계

사람(사용자)과 개발 에이전트(Claude)가 쓰는 로그. 검증 에이전트("langchain 검증")는 이 파일을 읽지 않는다(블라인드 검증, docs/VERIFY.md 참고).
작업 전 최신 항목을 읽고, 작업 후 맨 위에 항목을 추가한다.

---

## 2026-12-15 17:05 — Claude (다른 PC로 이동 전 인계)
### 결정 사항
- 주제: 회의 준비 비서 **Prep** (docs/PLAN.md)
- LLM: 사용자 지시로 **외부 API 미사용** → Ollama 로컬 모델 `qwen3:8b` (기본값, `PREP_MODEL`로 교체 가능)
- 검증: Antigravity의 "langchain 검증" 봇이 블라인드 검증 → docs/reviews/review_N.md, PASS까지 반복

### 완료
- 요구사항 정리 docs/BRIEF.md (hackable + aifactory 정보 반영)
- 예제 데이터 data/sample (캘린더·메일·보낸메일·문서·회의록·프로필)
- 코드 src/prep_agent: store / tools / prompts / agent(Deep Agents) / runner(HITL 승인 루프) / cli / evaluate
- 시나리오 11개 scenarios/ (행동, 침묵, 중복·이미 처리, 변경, 개인화 비교 s0↔s9, 거절 학습 s10)

### 확인된 문제
- 이 PC(Core Ultra 5 225H, RAM 16GB, Intel Arc 내장 GPU)에서는 qwen3:8b가 100% CPU로 동작 → 첫 모델 호출(약 1만 토큰 프롬프트)만 2분 이상. 시나리오 1개에 수십 분 예상 → 평가 불가. **GPU 있는 PC로 이동.**
- Gemini 무료 티어는 하루 20회 한도라 사용 불가 (사용자 지시로 API 미사용).
- Windows에서 deepagents FilesystemBackend 경로 버그 → agent.py WorkspaceBackend로 우회 완료.

### 새 PC에서 재개 절차
1. 이 폴더 전체 복사 (`.venv`, `runs/`, `workspace/` 제외해도 됨)
2. uv 설치: `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"` (mac/linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`)
3. Ollama 설치 후 `ollama pull qwen3:8b` (VRAM 16GB 이상이면 `qwen3:14b`도 시험)
4. `uv sync` → `uv run prep run s1 --approve auto --fresh` 로 동작 확인
5. Claude 세션에서 "docs/PROGRESS.md 읽고 이어서 진행" 이라고 요청

### 다음 할 일
- 로컬 모델로 s1 실행 → 프롬프트/도구 튜닝 → `uv run prep eval`
- 실행 기록 5건 이상(행동 + 침묵/보류/거절) 마크다운 export
- README, 10쪽 설명서, 3분 영상 대본, 발표 자료
- langchain 검증 봇 검증 요청 → 수정 반복 → 제출 ZIP
- 사용자 확인 필요: git 미설치(제출은 ZIP으로도 가능), aifactory+Luma 등록 여부
