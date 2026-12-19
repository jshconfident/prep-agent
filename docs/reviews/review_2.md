# Review 2 — 2026-12-19

판정: **PASS**

Review 1(`review_1.md`)의 "반드시 고칠 것" 4건과 "고치면 좋은 것" 3건이 `response_1.md` 및 커밋 `4c59961`(평가 대상 에이전트 코드 동결: `8f4fd11`)에 반영되었음을 확인했다.

## 필수 요건 (5개)

1. **사용자 정의 / 이벤트 입력 1개 이상** — **충족**
   - 근거: `data/sample/profile/AGENTS.md`(페르소나 김서연·목표·선호 정의), `scenarios/s0~s11c.json`(13개 시나리오, `schedule`·`email_received` 이벤트), `src/prep_agent/runner.py`.
2. **LangChain Deep Agents로 판단 (읽기 도구 1개 이상)** — **충족**
   - 근거: `src/prep_agent/agent.py`(`create_deep_agent`, `write_todos`, `memory=["/memory/AGENTS.md"]`, `context-researcher` 서브에이전트), `src/prep_agent/tools.py`(읽기 11종 포함 총 16종). `uv run python tests/test_pipeline.py` 130여 개 회귀 테스트 전부 PASS, 실제 로컬 모델(`ollama:qwen3:8b`) 13개 시나리오 × 3회 완주(`reports/eval_20261219-185257.md`, 실행 실패 0건).
3. **바로 쓸 수 있는 결과물 1개** — **충족**
   - 근거: 실행 기록 기반 "오늘 한 장"(`submission/traces/01_s1_act_chain/outputs/2026-12-16/today.md`), 출처·리스크·결정→추천 대응이 포함된 1장 브리핑(`evt-02_briefing.md`, `evt-04_briefing.md` 등), 승인 대기 회신 초안 및 연쇄 일정 변경안. 브리핑 생성률 100%(21/21), 핵심사실 포함률 97%(32/33), 리스크·결정 절 포함률 90%(19/21).
4. **불필요한 개입 없이, 외부 행동은 승인 후 실행** — **충족**
   - 근거: `agent.py`의 `interrupt_on`(`send_email`, `update_calendar_event`, `create_calendar_event`)과 `runner.py`의 승인 전 자동 검증(`validate_action`). 3회 합계 불필요 개입 **0/30(0%)**, 일정 안전성 **39/39(100%)**, 거절한 행동 미실행 **3/3(100%)**, 거절 사유 선호 학습 **3/3(100%)**, 학습 규칙 폐루프 준수 **3/3(100%)**.
5. **실행 기록 추적 (LangSmith trace 등)** — **충족**
   - 근거: 외부 서비스 없이 `runs/<run_id>/`에 `trace.md`, `audit.jsonl`, `messages.json`, `outbox.json`, `calendar_changes.json`을 생성하며, `submission/traces/`에 대표 실행 기록 **11건**(행동 2, 침묵 3, 개인화 2, 거절·학습 2, 대조군 2 — 실패 1건 포함)이 원문 그대로 수록됨.

## 제출물 체크리스트

- **10쪽 설명서**: **있음** (`submission/explainer_ko.md` — 1~10쪽 구성, 작품명 **Prep**, 팀명 **bonvoyage**, 해결하는 문제, 사용 전후, 차별화 포인트, Deep Agents 수행 단계, 3회 평가 결과, 실제 출력 원문, 기존 자산 vs 신규 구현, 알려진 한계, 재현 방법 모두 포함)
- **3분 이내 데모 영상 / 대본**: **있음** (`submission/video/prep_demo.mp4` 2분 28.6초 · 1080p h264+AAC · 7.59MB, `submission/video/prep_demo.srt`, `submission/demo_script.md` — 권장 구성 충족, 실행 기록 재현 및 edge-tts 사용 사실 투명 명시)
- **소스 저장소 고정 커밋 + README + 예제 데이터 + 실행 방법**: **있음** (`README.md` 플레이스홀더·경로·도구 개수·모델 예시 모두 수정 완료, 평가 코드 동결 커밋 `8f4fd11`, 최신 커밋 `4c59961`, `data/sample/`, `scenarios/`)
- **핵심 실행 기록(trace) 5건 이상 (행동 + 침묵·보류·거절 포함)**: **있음** (`submission/traces/01~11`, 11건)
- **구현 범위 설명**: **있음** (`README.md` 및 `submission/explainer_ko.md` 4·9·10쪽)
- **평가 리포트 (`reports/eval_*.md`, `.json`)**: **있음** (`reports/eval_20261219-185257.md`, `.json` — JSON 요약과 MD·README·설명서 수치 100% 일치)

## 심사 점수 예상 (현재 제출물 기준)

| 항목 | 예상 점수 / 배점 | 평가 및 감점 사유 |
|---|---:|---|
| 실제 유용성 | 27 / 30 | "오늘 한 장"(기록 기반 변경점 일정표)과 리스크·결정→추천 대응 브리핑, 연쇄 충돌 해결(디자인 리뷰 15:30 이동→QBR 16:00 이동→회신)이 실무에 바로 쓸 수준. 다만 8B 모델 특성상 일부 회신 문장(사내 일정 시간 오기·내부 계획 노출 등)은 사람 승인 시 수정 필요(-3) |
| 판단 정확성 | 23 / 25 | 3회 합계 판단 정확도 94%(65/69), **불필요 개입 0%(0/30)**로 "필요 없을 땐 조용함"을 정량 입증. 대조군 `s11c` 2·3회차 놓침(2/39) 및 소규모 자체 라벨 시나리오 한계(-2) |
| 작업 완수 | 19 / 20 | Deep Agents 8단계 파이프라인(계획→읽기→서브에이전트→판단→브리핑→HITL→선호 학습)과 모델 밖 통제 구조(근거 검증·승인 전 자동 검증·자기 점검)가 완결됨. 8B 실행 시간(최대 11~12분)과 Colab 노트북 미직접 실행(CLI 대체) 소폭 감점(-1) |
| 개인화 | 14 / 15 | `s0↔s9` 선호 변경→행동 변화 3/3, `s10→s11` 거절→학습→다음 실행 규칙 준수 폐루프 3/3 달성. 대조군 `s11c`가 3회 중 1회만 직접 회신해 대조 안정성이 완벽하지 않음(-1) |
| 통제·추적 | 10 / 10 | `interrupt_on` 승인 게이트, 사전 자동 검증 반려 로그, 근거 없는 브리핑 저장 거부, 실패 사례까지 투명 공개한 11건의 `trace.md`·`audit.jsonl`이 매우 우수 |
| **합계** | **93 / 100** | Zero-Cloud + "모델은 판단, 통제는 모델 밖에서" + 침묵 0/30 정량 검증 + 거절→학습 폐루프라는 차별화 포인트가 구현·trace·10쪽 설명서·데모 영상 전반에 일관되게 드러남 |

## 반드시 고칠 것 (FAIL 사유)

- 없음 (PASS)

## 고치면 좋은 것

1. **제출 직전 패키징 확인**: 대회 제출 형식(aifactory 업로드 규격 — 설명서 PDF 변환 필요 여부, ZIP 또는 고정 커밋 URL, 영상 업로드 제한)을 최종 확인해 제출 번들을 준비할 것.
2. **Colab 노트북(`notebooks/colab_eval.ipynb`)**: 평가는 `scripts/colab_eval.py`로 T4에서 2·3회차 완주 검증되었으나, 심사자가 노트북을 직접 열 경우를 대비해 시간 여유가 있으면 셀 1회 스모크 실행을 권장(필수 아님).
3. **리뷰 문서 커밋**: 이 `docs/reviews/review_2.md`를 포함할지 제외할지 정리해 최종 제출 커밋을 깔끔하게 마감할 것.
