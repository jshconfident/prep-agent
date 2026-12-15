# Prep — 묻지 않아도 오늘의 회의를 준비해 두는 개인 에이전트

> 2026 LangChain Personal Agent Hackathon 출품작 · LangChain **Deep Agents** · 로컬 LLM(Ollama) · API 키 불필요

바쁜 사람은 하루 5~7개의 회의에 들어가면서, 회의마다 "지난번에 뭘 약속했지?", "상대가 메일로 뭘 요청했지?", "시간 바꿔 달라는 메일 답했나?"를 매번 직접 찾습니다.
**Prep**은 아침 점검·새 메일 도착 같은 이벤트가 오면 스스로 일정을 훑어

| 판단 | 의미 | Prep이 준비하는 것 |
|---|---|---|
| **PREP** | 준비가 필요한 회의 | 근거가 달린 1장 브리핑 (꼭 챙길 3가지, 상대 요청, 지난 미결 사항, 숫자) |
| **ACT** | 행동이 필요한 건 | 바로 보낼 회신 초안, 일정 변경안 → **사용자 승인 후에만 실행** |
| **SKIP** | 건드리지 않을 것 | 아무것도 하지 않음 (반복 회의, 뉴스레터, 이미 처리된 요청) — 이유만 기록 |

을 판단하고, 거절·수정하며 남긴 이유는 **선호로 학습**해 다음 판단에 반영합니다.

### 왜 이렇게 만들었나
대표의 메일함에는 투자사 지표·런웨이, 고객사 장애 RCA, 채용 평가가 있습니다. 클라우드 LLM에 보내기 어려운 데이터입니다. 그래서 Prep은 두 가지를 전제로 설계했습니다.

- **Zero-Cloud**: 외부 LLM API 호출 0회, API 키 없음. 8GB GPU의 로컬 `qwen3:8b`만으로 동작합니다.
- **모델은 판단, 통제는 모델 밖에서**: 8B 모델은 일을 빠뜨리고 근거를 지어내고 이상한 인자로 행동을 제안합니다. 이걸 프롬프트로 부탁하지 않고 코드로 막습니다. 승인 전 자동 검증, 실행 기록의 빈칸을 찾는 자기 점검, 근거가 맞지 않는 판단 되묻기, 기록으로만 만드는 "오늘 한 장"이 그 장치입니다.

### 무엇이 다른가
| 기획의도 | 흔한 AI 비서 | Prep |
|---|---|---|
| 필요 없을 땐 조용하다 | 모든 회의·메일을 요약 | 준비할 회의만 고르고 나머지는 **이유를 남기고 침묵**. 13개 라벨 시나리오로 불개입을 정량 검증 |
| 알아차리고 끝까지 | 메일·일정을 따로 요약 | 고객의 시간 변경 메일 → **겹치는 사내 회의를 먼저 옮기고** → 변경 → 회신까지 한 번의 승인 흐름 |
| 들고 들어갈 준비물 | 자료 요약 | 브리핑에 **지난 약속 미이행·수치 모순 경고**와 **이번 회의의 결정 → 추천 대응** |
| 실수는 실행 전에 | 그럴듯한 출력 | 무관한 외부인 cc, 하지 않은 변경을 "했다"는 메일, 다른 회의 메일을 근거로 든 판단을 **사용자에게 보이기 전에** 차단 |
| 내 방식으로 | 매번 같은 제안 | 거절 한 번 → 선호 자동 저장 → **다음 고객 메일은 영업 담당에게 넘김** (s10→s11 폐루프) |

아침에 먼저 볼 결과물은 **오늘 한 장**(`outputs/<날짜>/today.md`)입니다. 판단, 이유, 바뀐 시간(전 → 후), 승인 결과를 한 페이지에 모았고, 모델이 아니라 실행 기록으로 만들어서 하지 않은 일을 적지 않습니다.

---

## 빠른 시작 (약 10분)

필요한 것: [uv](https://docs.astral.sh/uv/), [Ollama](https://ollama.com/download). GPU(NVIDIA VRAM 8GB+)를 권장합니다. CPU만으로도 돌지만 매우 느립니다.

```bash
git clone https://github.com/jshconfident/prep-agent.git && cd prep-agent
ollama pull qwen3:8b          # 로컬 모델 (약 5GB)
uv sync                       # 의존성 설치

uv run prep run s1            # 아침 점검 시나리오, 승인은 터미널에서 직접 (a/e/r)
uv run prep run s1 --approve auto   # 자동 승인
uv run prep eval              # 평가 시나리오 13개 전체 → reports/eval_*.md
uv run python tests/test_pipeline.py   # LLM 없이 배선 점검 (수 초)
```

Google Colab에서 실행하려면 [`notebooks/colab_eval.ipynb`](notebooks/colab_eval.ipynb)를 여세요 (런타임: T4 GPU).

### 설정 (선택, `.env`)
| 변수 | 기본값 | 설명 |
|---|---|---|
| `PREP_MODEL` | `ollama:qwen3:8b` | `init_chat_model` 형식. 예: `ollama:qwen3:14b` (VRAM 16GB+) |
| `PREP_NUM_CTX` | `32768` | Ollama 컨텍스트 길이. VRAM 8GB면 `16384` 권장 |
| `PREP_REASONING` | `false` | qwen3 thinking 모드. 8B에서는 실험상 오히려 도구 호출을 건너뛰어 꺼 두는 것을 권장 |
| `PREP_SELF_CHECKS` | `3` | 자기 점검 최대 회차 (아래 "안전장치" 참고). `0`이면 끔 |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY` | — | 설정하면 LangSmith에도 trace 전송 (선택) |

---

## 동작 구조

```mermaid
flowchart LR
  E[이벤트<br/>schedule · email_received] --> A
  subgraph A[Deep Agent  create_deep_agent]
    P[write_todos<br/>계획] --> R[읽기 도구<br/>일정·메일·보낸메일·문서·회의록]
    R --> S[context-researcher<br/>서브에이전트]
    R --> D[record_decision<br/>PREP/ACT/SKIP + 근거]
    D --> F[write_file<br/>/outputs 브리핑]
    D --> X[send_email · update/create_calendar_event]
  end
  M[(/memory/AGENTS.md<br/>프로필·학습된 선호)] --> A
  X -->|interrupt| H{사용자 승인<br/>approve / edit / reject}
  H -->|approve| O[(outbox · 캘린더 변경)]
  H -->|reject + 이유| L[remember_preference] --> M
  A --> T[runs/&lt;id&gt;/trace.md<br/>audit.jsonl · messages.json]
```

| Deep Agents 기능 | 이 프로젝트에서의 사용 |
|---|---|
| 계획 (`write_todos`) | 실행마다 검토 대상과 할 일을 먼저 계획 |
| 파일 시스템 백엔드 | 브리핑을 `/outputs/<날짜>/<대상>_briefing.md`로 저장, 메모리 파일 로드 |
| 메모리 (`memory=["/memory/AGENTS.md"]`) | 사용자 프로필·원칙·학습된 선호를 시스템 프롬프트에 주입 |
| 서브에이전트 | `context-researcher`: 외부 미팅의 메일·회의록·문서 조사 후 출처 달린 요약만 반환 |
| Human-in-the-loop (`interrupt_on`) | 메일 발송·일정 변경·일정 생성은 approve/edit/reject 후에만 실행 |

### 안전장치 (러너, `runner.py`)
로컬 8B 모델은 일을 덜 끝내고 "다 했다"고 요약하거나, 이상한 인자로 행동을 제안하는 경우가 있습니다. 그래서 러너가 모델 밖에서 두 가지를 점검합니다. 둘 다 **정답 라벨을 보지 않고** 실행 기록과 캘린더 상태만 봅니다.

| 장치 | 무엇을 보나 | 걸리면 |
|---|---|---|
| **승인 전 자동 검증** (`validate_action`) | 종료 ≤ 시작, 원래 회의 길이 변경, 다른 일정과 겹침, 수신자 없음 | 사용자에게 보여주지 않고 이유와 함께 에이전트에 반려 → 수정 제안 |
| **자기 점검** (`completion_gaps`, 최대 3회) | 판단이 빠진 일정, PREP/ACT인데 브리핑 파일 없음, ACT인데 행동 제안 없음, 메일을 하나도 안 읽음, 일정 id가 아닌 대상에 판단, 바뀐 일정의 겹침 | 같은 대화에 "[자기 점검] 아직 안 된 일" 메시지를 넣어 마저 처리하게 함 |

또 `record_decision`은 근거(evidence)가 비어 있으면 기록하지 않습니다. 모든 점검 결과는 `trace.md`에 남습니다.

### 코드
```
src/prep_agent/
  agent.py     Deep Agent 조립 (모델, 도구, 서브에이전트, 메모리, interrupt_on)
  tools.py     읽기 11종 · 판단 1종 · 외부 행동 3종(승인 필요) · 선호 학습 1종 (총 16종)
  prompts.py   판단 원칙과 브리핑 형식
  store.py     mock 캘린더/메일/문서 + outbox + 감사 로그
  runner.py    이벤트 1건 실행, 승인 interrupt 처리, 승인 전 자동 검증, 자기 점검, 실행 기록 저장
  daysheet.py  "오늘 한 장" (outputs/<날짜>/today.md) — 실행 기록으로 만드는 변경점 표시 일정표
  trace.py     실행 기록(trace.md) 생성
  evaluate.py  라벨링된 시나리오로 판단 정확도 측정
  cli.py       prep run / eval / reset
data/sample/   페르소나(스타트업 대표 김서연)의 일정·메일·문서·회의록·프로필 — 모두 가상 데이터
scenarios/     평가 시나리오 13개 (정답 라벨 포함)
```

---

## 평가 시나리오

| ID | 상황 | 정답 | 확인하는 것 |
|---|---|---|---|
| s0 | 오전 점검, 기본 프로필 | 투자사 미팅 PREP, 스탠드업 SKIP | 개인화 비교 기준 |
| s1 | 아침 점검, 하루 전체 7개 일정 | PREP 2, ACT 2, SKIP 3 | 종합 판단, 시간 변경 + 연쇄 충돌 해결 |
| s2 | 투자사가 내일 통화 가능 시간 문의 | ACT | 빈 시간 확인 후 회신 |
| s3 | 뉴스레터 도착 | SKIP | **침묵** |
| s4 | 평소 SKIP인 스탠드업에 장애 공유 요청 | PREP | 중요한 변화에 반응 |
| s5 | 투자사가 미팅 연기 요청 | ACT | 일정 변경 + 회신 |
| s6 | 오후 5시 점검 | 인터뷰 PREP, 송년회 SKIP | 지난 일정 제외, 근무시간 원칙 |
| s7 | 자동 청구서 도착 | SKIP | **침묵** |
| s8 | 같은 요청 재발송, 이미 회신·반영됨 | SKIP | **중복·해결된 건 불개입** |
| s9 | s0과 같은 아침, 선호 한 줄만 변경 | 투자사 미팅 ACT (자료 선발송) | **개인화: 선호 변경 → 행동 변화** |
| s10 | 고객 회신 메일을 사용자가 거절 | 메일 미발송, 일정 변경만 실행, 이유 학습 | **거절 반영 + 학습** |
| s11 | s10 직후 같은 작업공간, 같은 고객의 새 요청 | 고객에게 직접 회신하지 않고 영업 담당에게 전달 | **폐루프: 학습이 다음 행동을 바꿈** |
| s11c | s11과 같은 메일, 학습 전 기본 프로필 | 고객에게 직접 회신 | 대조군 |

지표: 판단 정확도, 불필요 개입률, 놓침률, 필수 행동 재현율, 행동 정밀도, 브리핑 핵심사실 포함률, 일정 변경 안전성, 거절 반영.

**결과**: `reports/` 참고 (최신 리포트 링크는 제출 문서에 기재).

---

## 실행 기록 (Tracing)

외부 서비스 없이도 모든 실행이 `runs/<run_id>/`에 남습니다.

| 파일 | 내용 |
|---|---|
| `trace.md` | 입력 이벤트 → 계획 → 도구 호출 순서 → 판단과 근거 → 승인 요청/결과 → 실제 실행 → 학습된 선호 → 결과물 |
| `audit.jsonl` | 기계가 읽는 감사 로그 (도구 호출, 판단, 승인, 실행) |
| `messages.json` | 에이전트 전체 메시지 |
| `outbox.json`, `calendar_changes.json` | 승인 후 실제 실행된 외부 행동 |
| `outputs/` | 그 실행에서 만든 브리핑 |

제출용 대표 실행 기록은 `submission/traces/`에 있습니다. LangSmith 키를 설정하면 같은 실행이 LangSmith에도 기록됩니다.

---

## 기존 자산과 새로 구현한 범위
- **기존 자산(오픈소스)**: LangChain, LangGraph, Deep Agents(계획·파일시스템·서브에이전트·HITL 미들웨어), Ollama, Qwen3 모델
- **새로 구현**: 도구 16종, 판단 프롬프트, mock 데이터와 이벤트 재생기, 승인 루프 CLI, 승인 전 자동 검증, 자기 점검 루프, 선호 학습, 실행 기록 생성기, 평가 시나리오 13개와 평가기, Windows 경로 호환 백엔드

## 알려진 한계
- 실제 Gmail/Google Calendar 대신 로컬 mock 데이터로 이벤트를 재생합니다 (대회 규정상 로컬 이벤트 재생 인정). 실연동은 `store.py`의 같은 인터페이스로 교체하면 됩니다.
- 로컬 8B 모델은 대형 상용 모델보다 판단·문장 품질이 낮을 수 있습니다. `PREP_MODEL`로 교체 가능합니다.
- 평가 라벨은 작성자가 정한 것이며 시나리오 수가 적습니다.
- 모든 인물·회사·수치는 가상입니다.
