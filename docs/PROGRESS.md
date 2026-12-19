# 진행 기록 / 인수인계

사람(사용자)과 개발 에이전트(Claude)가 쓰는 로그. **새 세션은 이 파일부터 읽는다.**
검증 에이전트("langchain 검증")는 이 파일을 읽지 않는다(블라인드 검증, docs/VERIFY.md 참고).
작업 후 맨 위에 항목을 추가한다.

---

## 2026-12-19 19:00 — Claude (RTX 4060 Ti PC) — 3회 평가 완료

- **최종 수치**: `reports/eval_20261219-185257.md` (1회차 PC, 2·3회차 Colab T4, 코드 `8f4fd11`). 판단 65/69, 불필요 개입 0/30, 놓침 2/39, 필수 행동 31/33, 폐루프 3/3, 실행 실패 0. Colab 세션은 반납함.
- **대조군 주의**: s11c는 1회차만 고객에게 직접 답하고 2·3회차는 SKIP. 설명서·README·영상에 표시했다. "학습이 없으면 직접 답한다"고 단정하지 말 것.
- 설명서·README·`response_1.md`·`submission/traces/`(11건)를 채웠고 영상도 3회 수치로 다시 만들었다.
- 재검증 **PASS** (`docs/reviews/review_2.md`, 필수 수정 없음). 설명서 PDF: `submission/explainer_ko.pdf` (A4 10쪽, `submission/make_pdf.py`로 생성. 설명서를 고치면 다시 만든다).
- 남은 일: 제출 양식 확인, aifactory와 Luma 등록 확인, 제출. 저장소는 사용자 결정으로 공개(2026-12-19), 제출 버전은 태그 `submission`, 영상 끝에 주소를 넣음(`--repo-url`). **마감 2026-12-21(월) 20:00 KST.**

---

## 2026-12-18 23:30 — Claude (RTX 4060 Ti PC) — 1회차 완료, 영상 1차본, Colab 준비

### 상태
- **1회차(코드 `8f4fd11`)**: `reports/eval_20261218-225631.md` — 판단 22/23, 불필요 개입 0/10, 놓침 0/13, 필수 행동 11/11, 정밀도 13/14, 핵심사실 11/11, 리스크·결정 절 6/7, 폐루프 1/1, 실행 실패 0. 중간 리포트는 `reports/dev/`.
- 1회차 결과물을 읽고 찾은 문제(코드는 동결, 고치지 않음): s4가 PREP 대신 ACT로 판단하고 열리지 않은 스탠드업의 "논의 결과" 메일을 보냄 / s1 고객 회신에 디자인 리뷰 시간이 틀림(15~16시, 실제 15:30~16:00) / s8 브리핑 제목에 `<회의 제목>`이 남음 / s6 결정 절에 출처 없음 / s5 브리핑 숫자 절에 실제 수치 없음, 회신 호칭이 뒤섞임.
- **데모 영상 v2**: `submission/video/prep_demo.mp4` (2분 29초). 검증 에이전트 의견(msg_98ec817c1f39)을 반영해 화면을 새로 만들고, 차별점 세 가지(안 할 일을 고른다, 틀린 제안을 먼저 막는다, 거절이 규칙이 된다)를 앞세웠다. 음성은 edge-tts(Hyunsu, +5%)로 교체(사용자 확인, 2026-12-19). 내레이션 문장이 Microsoft로 전송된다. 문장별 음성은 `submission/video/voice/edge/`(커밋 안 함). 로컬 대안은 `--tts qwen`(환경은 저장소 밖 `../tts/.venv`).
  - 평가가 끝나면 합친 리포트로 `make_video.py <리포트> --tts edge`를 다시 돌린다(`--with edge-tts` 필요). 수치 문장만 새로 만들어진다.
  - 사용자 확정(2026-12-19): 목소리는 Hyunsu 그대로, 영상 구성도 그대로 둔다. 남은 일은 2·3회차 평가(Colab)와 그 수치 반영이다. 사용자가 시작하라고 하면 돌린다.
  - **2·3회차 시작: 2026-12-19 17:23, Colab T4.** 17:24~17:49에 PC 쪽 `colab exec`가 응답 없이 멈춰 상태 확인만 막혔고, VM 안의 평가는 계속 돌았다. `scripts/colab_eval.py`에 시간 제한(한 번에 60초, 세 번까지 재시도, 전송은 600초)을 넣음. 원인은 VM 연결이 가끔 끊기는 것. 평가 도구만 고친 것이고 동결 코드(`8f4fd11`)와 VM에서 도는 평가는 그대로다.
  - 이름은 **Prep으로 확정**(사용자 결정, 2026-12-18). 저장소 주소는 지금 비공개라 마지막 장면에 넣지 않음(`--repo-url`로 추가 가능).

### 2·3회차 (사용자가 2026-12-19에 진행하라고 할 때 시작)
1. `python scripts/colab_eval.py start --rounds 2 3` (로그인되어 있음, 토큰 불필요. 2026-12-18 잔여 20.34CU)
2. `status` 로 확인, 중간중간 `pull`. 끝나면 **반드시 `stop`**(켜 두면 사용량이 계속 나감).
3. `uv run python scripts/eval_resume.py merge reports/eval_20261218-225631.json colab_results/prep_eval/round_2.json colab_results/prep_eval/round_3.json`
4. 시간은 PC와 Colab을 섞어 평균 내지 않는다. CLI가 안 되면 `notebooks/colab_eval.ipynb`를 브라우저에서.
   - 2026-12-18 CPU 세션에서 설치·코드 업로드·조건 확인·상태·내려받기·반납까지 확인함(약 2분, 세션 반납 완료). T4 할당과 Colab에서의 실제 평가, 끊긴 뒤 이어 돌기는 아직 안 해 봄(이어 돌기는 PC에서 흉내 낸 실행으로만 확인).
5. 이어서 아래 22:15 항목의 "다음" 3번부터 (7번 영상은 사용자 녹화 대신 위 스크립트로 만든다).

---

## 2026-12-18 22:15 — Claude (RTX 4060 Ti PC) — 여기서 멈춤, 나중에 이어서

### 상태
- 코드 동결: 커밋 `8f4fd11` (테스트 134건 통과). **로컬에만 있고 push 안 함** (origin/main은 `da2b4fb`).
- 이 커밋으로 전체 평가 3회를 계획했고, 사용자 지시로 **1회차까지만** 돌린다. 2·3회차는 시작하지 않았다.
- 1회차 결과: `reports/`에서 22:10 이후에 생긴 `eval_*.md` (콘솔 로그 `%TEMP%\final1.log`). 리포트 파일이 없으면 1회차가 끝나지 않은 것이다.
- 동결 원칙: 같은 13개 시나리오에 맞춰 더 고치지 않는다. 3회 결과를 실패까지 그대로 싣는다. 실행이 중단되는 버그만 예외.

### 12/15 이후 바뀐 것
- `grounding.py`: 읽지 않은 자료, 없는 출처·숫자, 빈 리스크 절, 한 마디 추천, 자료와 무관한 인용이 있는 브리핑은 저장 거부. 틀린 출처 표기는 바로잡고 기록.
- 자기 점검: 매번 새 대화에서 한 가지씩, 최대 12회. 두 번째 시도에는 지난 실패 이유를 알려 준다.
- 거절에서 배운 규칙(`memory/mail_rules.json`)을 승인 전 검증에서 강제. 범위는 실제로 거절한 회사까지.
- 한 응답 2,048토큰 상한(반복 생성으로 16분 멈춘 적 있음).

### 직전 평가 (`b39a992`, 동결 전 코드라 최종 수치로 쓰지 않음)
- `reports/eval_20261218-220811.md`: 판단 23/23, 불필요 개입 0/10, 필수 행동 11/11, 정밀도 13/15, 핵심사실 10/11, 리스크·결정 절 6/7, 폐루프 1/1, 실행 실패 0.

### 다음 (순서대로)
1. 1회차 결과를 확인하고 브리핑·메일을 직접 읽는다.
2. `uv run prep eval` 을 2회 더 (1회 35~70분, 한 번에 하나씩, 도는 동안 다른 무거운 작업 금지).
3. `submission/explainer_ko.md`의 `[수치]`·`[커밋 해시]`·`[eval 완료 후 …]` 칸, `submission/demo_script.md`, README 결과를 3회 수치와 실제 출력으로 채운다. 2쪽 "오늘 한 장" 예시의 디자인 리뷰 시간은 실제로 15:30~16:00.
4. `submission/traces/`에 5건 이상: s1, s5(행동), s3/s7/s8(침묵), s0↔s9(개인화), s10→s11과 s11c(거절·학습).
5. `docs/reviews/response_1.md` 작성, `reports/` 정리(중간 리포트는 `dev/`).
6. 커밋(noreply 주소) 후 push. 검증 에이전트에 회신(가장 최근 메시지 `msg_abe904eed17f`).
7. 사용자: 데모 영상 녹화. **마감 2026-12-21(월) 20:00 KST.**

---

## 2026-12-15 18:20 — Claude (RTX 4060 Ti PC)

### 환경
- PC: RTX 4060 Ti **8GB** → `.env`에 `PREP_NUM_CTX=16384` (`.env`는 커밋 안 됨). git/Ollama winget 설치, `gh auth setup-git` 완료.
- s1 1회 3~6분.

### 실제 모델로 해 보고 알게 된 것
- qwen3:8b 단독: 도구 8번 호출 후 종료. 메일 안 읽음 → evt-04를 PREP로 오판, evt-05 판단 누락, **브리핑 파일 0개인데 요약엔 3개 만들었다고 씀**.
- `PREP_REASONING=true`: 더 나쁨(list_events 1번 후 요약을 지어냄). 끄는 게 기본.
- **LangGraph 함정**: config `metadata`에 `run_id` 키가 있으면 같은 thread의 두 번째 invoke가 조용히 아무것도 안 함 → `prep_run_id`로 바꿈.

### 한 일 (커밋 f5f94be)
- 자기 점검 루프(`runner.completion_gaps`, 최대 3회): 정답이 아니라 실행 기록만 보고 빈칸을 찾아 같은 대화에 재지시. 적용 후 s1에서 메일 확인→evt-04 ACT→QBR 16시 변경·고객 회신 제안까지 나옴.
- 검증 에이전트 피드백(orca 메시지)으로 승인 전 자동 검증(`validate_action`) 추가: 0분 일정, 길이 변경, 겹침, 수신자 없음 → 사용자에게 안 보이고 반려. `record_decision` evidence 필수.
- README/PLAN/.env.example 정리(Gemini 흔적 제거, 도구 16종, clone URL), cli JSON 예외, profile_append 누수 방지.
- `submission/explainer_ko.md`(10쪽 설명서 초안), `submission/demo_script.md`(3분 대본) 초안 — 수치 칸은 eval 후 채움.

### 다음
1. 전체 eval 결과로 설명서 5·7쪽, README 결과 링크 채우기
2. `submission/traces/`에 trace 5건+ (s1, s3/s7, s8, s9, s10)
3. `docs/reviews/response_1.md` 작성 → 검증 봇 재검증
4. 팀명 확인 필요(설명서 `[팀명]`)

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
