# Review 1 — 2026-12-15

판정: **FAIL**

## 필수 요건 (5개)

1. **사용자 정의 / 이벤트 입력 1개 이상** — **충족 (코드·데이터 기준)**
   - 근거: `data/sample/profile/AGENTS.md`(페르소나·목표·선호 정의), `scenarios/s0~s10.json`(정기 점검 `schedule`, 새 메일 도착 `email_received` 이벤트 11종), `src/prep_agent/runner.py`.
2. **LangChain Deep Agents로 판단 (읽기 도구 1개 이상)** — **부분 충족 (배선만 검증됨, 실제 LLM 실행 미검증)**
   - 근거: `src/prep_agent/agent.py`에서 `create_deep_agent`, `TodoListMiddleware`, `memory=["/memory/AGENTS.md"]`, `context-researcher` 서브에이전트, 읽기 도구 11종(`src/prep_agent/tools.py`)이 정상 구성되어 있으며 `uv run python tests/test_pipeline.py`는 통과함.
   - 한계: 실제 LLM(`ollama:qwen3:8b` 등)으로 완료된 실행 기록이 없어 실제 판단·도구 호출 동작은 미검증 상태임.
3. **바로 쓸 수 있는 결과물 1개** — **미충족 (실제 생성물 없음)**
   - 근거: `runs/` 내 완료된 실행은 가짜 스크립트 모델(`ScriptedModel`)로 생성한 테스트용 3줄짜리 더미 브리핑(`runs/20261215-171113-s10_rejection_learning-cc85/outputs/2026-12-16/mail-102_briefing.md`)뿐이며, 실제 모델이 생성한 브리핑·회신 초안·일정 변경 결과물이 없음.
4. **불필요한 개입 없이, 외부 행동은 승인 후 실행** — **부분 충족 (메커니즘 구현됨, 실제 LLM 행동 미검증)**
   - 근거: `agent.py`의 `interrupt_on`으로 `send_email`, `update_calendar_event`, `create_calendar_event`가 승인 게이트 뒤에 배치되어 있고, `tests/test_pipeline.py`에서 거절 시 미실행 및 `remember_preference` 저장이 통과함. 다만 침묵 시나리오(`s3`, `s7`, `s8`) 및 거절 학습(`s10`)의 실제 LLM 동작은 미검증.
5. **실행 기록 추적 (LangSmith trace 등)** — **부분 충족 (생성기 구현됨, 실제 제출 trace 없음)**
   - 근거: `src/prep_agent/trace.py`가 `trace.md`, `audit.jsonl`, `messages.json`을 생성하는 구조는 잘 갖춰져 있으나, 실제 LLM으로 생성된 제출용 실행 기록이 전무함.

## 제출물 체크리스트

- **10쪽 설명서**: **없음** (작품명, 팀명, 해결하는 문제, 사용 전후, Deep Agents 수행 단계, 기존 자산 vs 신규 구현, 알려진 한계 포함 필요)
- **3분 이내 데모 영상 / 대본**: **없음** (영상 녹화는 사람이 진행하더라도 권장 구성에 맞춘 데모 대본/실행 시나리오가 없음)
- **소스 저장소 + README + 예제 데이터 + 실행 방법**: **부족** (코드·예제 데이터·Colab 노트북은 있으나, README에 플레이스홀더(`<this repo>`)와 존재하지 않는 경로(`reports/`, `submission/traces/`)가 남아 있음)
- **핵심 실행 기록(trace) 5건 이상 (행동 + 침묵·보류·거절 포함)**: **없음** (`submission/traces/` 디렉터리 자체가 없음)
- **구현 범위 설명 (Deep Agents 단계, 기존 자산 vs 신규 구현, 한계)**: **있음** (`README.md` 하단에 요약 기재됨. 설명서 본문에도 반영 필요)
- **평가 리포트 (`reports/eval_*.md`)**: **없음** (`uv run prep eval` 실제 실행 결과 없음)

## 심사 점수 예상 (현재 상태 기준)

| 항목 | 예상 점수 / 배점 | 감점 사유 |
|---|---:|---|
| 실제 유용성 | 8 / 30 | 시나리오·브리핑 형식 설계는 좋으나 실제 모델이 생성한 쓸 만한 브리핑·회신 초안 결과물이 전혀 없음 |
| 판단 정확성 | 5 / 25 | 11개 평가 시나리오와 평가기(`evaluate.py`)는 잘 설계되었으나 실제 `prep eval` 수치가 없어 정확도·불필요 개입률·중복 방지를 증명할 수 없음 |
| 작업 완수 | 8 / 20 | Deep Agents 파이프라인·배선 테스트(`test_pipeline.py`)는 통과하나 실제 LLM 기반 end-to-end 완주 기록이 없음 |
| 개인화 | 4 / 15 | `s0↔s9` 비교 설계와 `remember_preference` 도구는 구현되었으나 실제 모델에서 선호 변경 → 행동 변화가 재현된 증거가 없음 |
| 통제·추적 | 6 / 10 | `interrupt_on` 승인 루프와 `trace.md`/`audit.jsonl` 구조는 우수하나 실제 실행 기반의 대표 trace 5건 이상이 없음 |
| **합계** | **31 / 100** | 아키텍처·배선·테스트 기반은 탄탄하지만, **실제 LLM 실행·평가 결과와 핵심 제출물(trace 5건+, 설명서, 대본)이 미완성 상태** |

## 반드시 고칠 것 (FAIL 사유)

1. **실제 LLM으로 전체 평가(`uv run prep eval`) 실행 및 결과 포함**
   - 현재 상태: `reports/` 폴더가 없으며, `runs/`의 `s1` 실행 4건(`20261215-163522`~`170124`)은 모두 `run_start`만 기록되고 중단됨.
   - 재현 방법: `reports/` 디렉터리 확인 → 존재하지 않음.
   - 조치: 실제 모델(GPU 환경의 Ollama 또는 Colab `notebooks/colab_eval.ipynb`)로 `uv run prep eval`을 완주해 `reports/eval_*.md` 및 `.json`을 생성하고, 판단 정확도·불필요 개입률·놓침률·개인화(`s0`↔`s9`)·거절 학습(`s10`) 결과를 확인·튜닝할 것.
2. **제출용 핵심 실행 기록(trace) 5건 이상 생성 (`submission/traces/`)**
   - 현재 상태: `README.md` 123행은 `submission/traces/`를 안내하지만 해당 폴더가 없음.
   - 조치: 실제 LLM 실행 결과에서 **행동 사례(PREP/ACT) + 침묵 사례(SKIP: 뉴스레터/청구서/이미 처리된 건) + 개인화 비교(s0 vs s9) + 승인 거절 및 학습 사례(s10)** 를 포함한 5건 이상의 `trace.md`(및 생성된 브리핑 파일)를 `submission/traces/`에 정리할 것.
3. **10쪽 설명서 및 3분 데모 영상 대본 작성**
   - 현재 상태: 저장소에 설명서 문서와 데모 영상 대본이 없음.
   - 조치: `docs/BRIEF.md` 요구사항(작품명, 팀명, 해결하는 문제, 사용 전후, Deep Agents 수행 단계, 기존 자산과 신규 구현 범위, 평가 결과, 알려진 한계)을 담은 설명서(마크다운/문서)와 3분 이내 데모 영상 대본("사용자와 문제 → 정상 작동 → 중복·정정·거절 중 한 장면 → 결과")을 작성할 것.
4. **`README.md` 플레이스홀더 및 깨진 경로 수정**
   - 재현 방법: `README.md` 23행(`git clone <this repo> && cd <repo>`), 107행(`reports/`), 123행(`submission/traces/`) 확인.
   - 조치: 실제 저장소 URL로 교체하고, 실제 생성된 `reports/` 및 `submission/traces/` 경로와 일치시킬 것. 또한 76행·129행의 도구 개수 표기(읽기 10종/총 15종 → 실제 `tools.py`는 읽기 11종/총 16종)와 38행 모델명 예시(`anthropic:claude-sonnet-5-5`)를 정확하게 수정할 것.

## 고치면 좋은 것

1. **`cli.py` 수정(`e`) 입력 예외 처리**: `src/prep_agent/cli.py` 41행에서 `json.loads(Prompt.ask("patch", default="{}"))` 호출 시 사용자가 잘못된 JSON을 입력하면 예외로 실행이 즉시 종료됨. `try/except json.JSONDecodeError`로 재입력 받도록 보완 권장.
2. **시나리오 실행 간 `workspace/memory/AGENTS.md` 오염 방지**: `runner.py` 108~113행에서 `s9`처럼 `profile_append`가 있는 시나리오를 `--fresh` 없이 실행하면 기본 `workspace/memory/AGENTS.md`에 선호가 영구 추가되어 이후 `s0` 등 다른 시나리오 실행에 영향을 줄 수 있음. 안내 문구 추가 또는 시나리오 오버레이의 격리 처리 고려.
3. **Colab 노트북(`notebooks/colab_eval.ipynb`) 검증**: 현재 모든 셀의 `execution_count`가 `null`인 미실행 상태임. 실제 Colab T4에서 셀 1~6이 에러 없이 끝까지 도는지 1회 이상 실행 검증 권장.
