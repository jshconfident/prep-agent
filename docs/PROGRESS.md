# 진행 기록 / 인수인계

사람(사용자)과 개발 에이전트(Claude)가 쓰는 로그. **새 세션은 이 파일부터 읽는다.**
검증 에이전트("langchain 검증")는 이 파일을 읽지 않는다(블라인드 검증, docs/VERIFY.md 참고).
작업 후 맨 위에 항목을 추가한다.

---

## 2026-12-15 17:30 — Claude (노트북 → RTX 4060 Ti PC 인계)

### 대회 / 기준
- 2026 LangChain Personal Agent Hackathon. **제출 마감 2026-12-21(월) 20:00 KST.** 요구사항·심사 기준은 `docs/BRIEF.md`.
- 제출물: 10쪽 설명서, 3분 이내 영상, 저장소(고정 커밋/ZIP)+README+예제 데이터+실행법, 실행 기록 5건 이상(행동 + 침묵/보류/거절 사례), Deep Agents 수행 단계·기존/신규 범위·한계.

### 사용자와 정한 규칙 (중요)
- 주제: 회의 준비 비서 **Prep** (`docs/PLAN.md`).
- **외부 LLM API 사용 금지** → Ollama 로컬 모델 `qwen3:8b` (기본값). Gemini 등 API 키 쓰지 말 것.
- 검증: Antigravity의 **"langchain 검증"** 봇(neon 모델)이 아무 맥락 없이 블라인드 검증 → `docs/reviews/review_N.md` (PASS/FAIL).
  Claude는 지적 사항을 고치고 `docs/reviews/response_N.md`에 조치를 기록, **PASS가 나올 때까지 반복** 후 최종 제출물 준비. 봇과는 파일로만 소통(사용자가 중계).
- 사용자에게 최종적으로 보여줄 것: 결과물, 설명, 제출용 발표 자료(10쪽 설명서).
- 저장소: 비공개 https://github.com/jshconfident/prep-agent . 커밋 작성자는 GitHub noreply 주소 사용(실제 이메일 노출 금지).

### 완료
- 예제 데이터 `data/sample/` (가상 페르소나 김서연: 캘린더·받은/보낸 메일·문서·회의록·프로필)
- 코드 `src/prep_agent/`: store, tools(읽기 10·판단 1·승인 필요 행동 3·선호 1), prompts, agent(Deep Agents + write_todos + 서브에이전트 + memory + interrupt_on), runner(승인 루프, 실행 기록), trace, evaluate, cli
- 시나리오 11개 `scenarios/` (s0~s10: 행동, 침묵, 중복/이미 처리, 변경, 개인화 비교 s0↔s9, 거절 학습 s10)
- LLM 없는 배선 테스트 `tests/test_pipeline.py` — 8/8 통과
- README, Colab 노트북 `notebooks/colab_eval.ipynb`, 검증 프로토콜 `docs/VERIFY.md`

### 아직 안 된 것 (다음 할 일, 순서대로)
1. **실제 모델로 첫 실행**: `uv run prep run s1 --approve auto --fresh` → `runs/<id>/trace.md` 확인
2. 판단 오류·도구 호출 실패를 보고 프롬프트/도구 튜닝 (qwen3:8b가 약하면 `PREP_REASONING=true`, 또는 VRAM 16GB면 `qwen3:14b` 비교)
3. `uv run prep eval` → `reports/eval_*.md` 수치 확보 (가능하면 `--repeats 2`)
4. 대표 실행 기록 5건 이상을 `submission/traces/`로 복사 (s1 행동, s3 또는 s7 침묵, s8 중복 불개입, s10 거절, s9 개인화)
5. 제출 문서: 10쪽 설명서(발표 자료), 3분 영상 대본, 구현 범위·한계 → `submission/`
6. langchain 검증 봇 검증 요청 (`docs/VERIFY.md`) → 수정 반복 → PASS
7. 제출 패키징: 고정 커밋 링크 또는 ZIP. 제출 형식(ZIP 묶음 여부)은 aifactory Q&A No.0003 답변 확인 필요

### 환경 메모
- 노트북(Intel 내장 GPU)은 qwen3:8b가 CPU로만 돌아 사용 불가 → RTX 4060 Ti PC 또는 Colab(T4, 약 20CU 남음)에서 실행.
- 4060 Ti 8GB면 `.env`에 `PREP_NUM_CTX=16384` 권장 (기본 32768).
- Windows에서 deepagents FilesystemBackend 경로 버그 → `agent.py`의 `WorkspaceBackend`로 우회함.
- deepagents 0.7은 `write_todos`가 기본 포함이 아님 → `TodoListMiddleware` 직접 추가함.
- 사용자 확인 필요: aifactory + Luma 양쪽 등록 여부.
