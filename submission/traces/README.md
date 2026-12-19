# 대표 실행 기록 11건

01~10은 1회차 평가(2026-12-18, PC), 11은 2회차 평가(2026-12-19, Colab T4)의 실제 실행이다. 코드 `8f4fd11`과 모델 `qwen3:8b`는 같다. 결과를 고치거나 다듬지 않았다. 승인·거절은 시나리오에 정해 둔 응답이 들어간다.

| 폴더 | 유형 | 무슨 일이 있었나 |
|---|---|---|
| [01_s1_act_chain](01_s1_act_chain/trace.md) | 행동 | 아침 점검, 일정 7개. 3개는 건드리지 않고, 겹치는 디자인 리뷰를 먼저 15:30으로 옮긴 뒤 고객 회의를 16:00으로 변경하고 회신 |
| [02_s5_act_reschedule](02_s5_act_reschedule/trace.md) | 행동 | 투자사의 연기 요청에 따라 12/18 10:00으로 변경하고 회신 |
| [03_s3_silence_newsletter](03_s3_silence_newsletter/trace.md) | 침묵 | 뉴스레터. 이유만 기록 |
| [04_s7_silence_invoice](04_s7_silence_invoice/trace.md) | 침묵 | 자동 청구서. 이유만 기록 |
| [05_s8_silence_resolved](05_s8_silence_resolved/trace.md) | 침묵 | 이미 회신하고 일정도 바꾼 요청이 다시 옴. 다시 답하지 않음 |
| [06_s0_profile_default](06_s0_profile_default/trace.md) | 개인화 | 기본 프로필: 투자사 미팅은 브리핑만 준비 |
| [07_s9_profile_changed](07_s9_profile_changed/trace.md) | 개인화 | 선호 한 줄을 추가하자, 같은 아침에 요청 자료를 메일로 먼저 보냄 |
| [08_s10_reject_learn](08_s10_reject_learn/trace.md) | 거절·학습 | 고객 회신을 거절 → 메일은 나가지 않고 이유가 선호로 저장됨. 자동 검증이 제안 3건을 먼저 반려 |
| [09_s11_learned_next_day](09_s11_learned_next_day/trace.md) | 거절·학습 | 08의 작업공간에서 이어 실행. 같은 고객의 새 요청을 영업 담당에게 전달 |
| [10_s11c_control](10_s11c_control/trace.md) | 대조군 | 09와 같은 메일, 학습 없음. 고객에게 직접 회신 |
| [11_s11c_control_missed](11_s11c_control_missed/trace.md) | 대조군(실패) | 10과 같은 조건. 답을 기다리는 고객 메일을 SKIP으로 놓침. 3회차도 같았다 |

각 폴더의 `trace.md`부터 읽으면 된다. `audit.jsonl`은 기계가 읽는 로그, `outputs/`는 만든 브리핑과 오늘 한 장, `outbox.json`·`calendar_changes.json`은 승인 후 실행된 행동이다.

## 이 기록에서 보이는 문제

- 01: 고객 회신에 디자인 리뷰가 15~16시로 옮겨졌다고 적었다. 실제는 15:30~16:00이고, 고객에게 알릴 필요도 없는 사내 일정이다.
- 02: 회신의 호칭과 이름이 섞였다(오지은에게 보내면서 이정훈의 요청이라고 씀). 브리핑의 숫자 절에 실제 수치가 없다.
- 05: 재요청에는 답하지 않았지만 관련 회의의 브리핑을 만들었고, 제목에 `<회의 제목>`이 남았다.
- 09: 담당자에게 전달은 했지만, 고객의 문장을 거의 그대로 옮겨 누가 무엇을 해야 하는지 분명하지 않다.
