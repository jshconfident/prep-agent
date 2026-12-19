# [그린마트] QBR 회의 브리핑

## 꼭 챙길 3가지
1. 2027 갱신 견적 요청 (매장 40개 기준)
2. 11월 재고 동기화 지연 RCA 및 해결 방안
3. 12월 인보이스 상태 확인

## ⚠ 리스크·모순
- [ ] 2027 갱신 견적 요청 미응답 (출처: mail-120)
- [ ] 11월 재고 동기화 지연 사유와 해결 방안 미공유 (출처: docs/greenmart_rca_1118.md)
- [ ] 리포트 내보내기 기능 요청 미반영 (출처: notes/2026-09-20_greenmart.md)

## 이번 회의에서 내릴 결정 → 추천 대응
- 결정할 것: 견적 요청 처리 및 RCA 공유 → 추천: 견적 요청 승인 및 RCA 자료 공유 (근거: mail-120, docs/greenmart_rca_1118.md)
- 결정할 것: 리포트 내보내기 기능 요청 처리 → 추천: 기능 개발 일정 공유 및 2027 Q1 예정 (근거: notes/2026-09-20_greenmart.md)

## 상대가 요청/기대하는 것
- 2027 갱신 견적 제공 (출처: mail-120)
- 11월 재고 동기화 지연 사유 및 해결 방안 (출처: mail-102, docs/greenmart_rca_1118.md)
- 리포트 내보내기 기능 제공 (출처: notes/2026-09-20_greenmart.md)

## 숫자·자료
- 재고 동기화 지연: 2시간 40분 (출처: docs/greenmart_rca_1118.md)
- 해결 방안: 지수 백오프 + 최대 재시도 횟수 제한 (출처: docs/greenmart_rca_1118.md)
- 재발 여부: 배포 후 2주간 지연 0건 (출처: docs/greenmart_rca_1118.md)
- 사용 매장: 32개 (출처: docs/greenmart_account.md)
- 연 계약금액: 1억 2,000만원 (출처: docs/greenmart_account.md)
- 갱신 시 제안: 매장 40개 확대 + 리포트 모듈 애드온 (출처: docs/greenmart_account.md)
- 11월 재고 동기화 지연 RCA: 배치 큐 적체(외부 POS API 응답 지연 + 재시도 폭주) (출처: mail-106)