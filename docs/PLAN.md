# 구현 계획 — 회의 준비 비서 "Prep"

## 한 줄 컨셉
아침(또는 새 메일 도착) 이벤트가 오면, 다가오는 일정을 스스로 훑어 **준비할 회의(PREP) / 조치가 필요한 회의(ACT) / 건드리지 않을 회의(SKIP)** 를 판단하고,
PREP에는 바로 들고 들어갈 브리핑 문서를, ACT에는 회신 초안·일정 변경안을 준비한다. 메일 발송·일정 변경은 **사용자 승인 후에만** 실행한다.
사용자가 거절·수정하며 남긴 이유는 선호(메모리)로 저장되어 다음 판단에 반영된다.

## 심사 기준 매핑
| 기준 | 배점 | 대응 |
|---|---|---|
| 실제 유용성 | 30 | 1장짜리 브리핑(지난 회의 미결 사항·관련 메일·문서 근거 링크) + 바로 보낼 수 있는 회신 초안 |
| 판단 정확성 | 25 | `record_decision` 도구로 판단을 구조화 → 라벨링된 평가 시나리오로 정확도·불필요 개입률 측정 (`eval`) |
| 작업 완수 | 20 | 이벤트 → 판단 → 산출물 → 승인 → 실행(outbox 반영)까지 한 번에 끝남 |
| 개인화 | 15 | `workspace/memory/AGENTS.md` 프로필(Deep Agents memory) + 거절 사유 학습(`remember_preference`) |
| 통제·추적 | 10 | HITL interrupt(approve/edit/reject), 로컬 감사 로그(JSONL), LangSmith trace |

## 아키텍처
- 모델: 로컬 Ollama `qwen3:8b` (외부 LLM API 미사용, `PREP_MODEL`로 교체 가능)
- `create_deep_agent`
  - 계획: `write_todos` (내장)
  - 파일: `FilesystemBackend(root_dir=workspace/, virtual_mode=True)` → 브리핑을 `/outputs/...`에 저장, `/memory/AGENTS.md` 로드
  - 서브에이전트: `context-researcher` — 회의 하나의 관련 메일·문서·지난 회의록을 조사해 요약만 반환 (메인 맥락 보호)
  - 읽기 도구: 일정 목록/상세, 메일 검색/읽기, 문서 검색/읽기, 지난 회의록 조회
  - 판단 도구: `record_decision(event_id, decision, reason, evidence)`
  - 외부 행동(승인 필요): `send_email`, `update_calendar_event`, `create_calendar_event`
  - 개인화: `remember_preference`
- 데이터: `data/sample/` mock 캘린더·메일·문서·회의록 (실계정 없이 재현 가능)
- 실행 기록: `runs/<run_id>/audit.jsonl` + LangSmith (키가 있으면 자동)

## 단계
1. [ ] 환경/프로젝트 골격 (uv, 의존성, .env.example)
2. [ ] 예제 데이터 (페르소나·일정·메일·문서·회의록) + 이벤트 정의
3. [ ] 도구 계층 (읽기/판단/승인 필요 행동/선호)
4. [ ] 에이전트 조립 (프롬프트, 서브에이전트, interrupt_on, memory)
5. [ ] CLI 실행기 (이벤트 실행, 승인 UI, 감사 로그, 결과 요약)
6. [ ] 평가 (라벨링 시나리오 → 정확도·불필요 개입률·행동 재현율 리포트)
7. [ ] 개인화 데모 (거절 사유 → 선호 저장 → 재실행 시 반영)
8. [ ] 문서: README, 설명서(10쪽), 데모 영상 대본, trace 5건 목록
9. [ ] neon 블라인드 검증 → 수정 반복 → PASS
10. [ ] 제출 패키징 (ZIP / 고정 커밋)

## 사용자가 직접 해야 하는 것
- LangSmith API 키 발급 후 `.env`에 입력 (trace 5건 제출용)
- 데모 영상 녹화 (대본 제공)
- aifactory + Luma 양쪽 등록 확인, 최종 제출
