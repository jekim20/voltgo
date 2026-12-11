# VoltGO Portfolio Evidence

## 검증 기준 및 기여 범위

현재 개인 clone에 있는 코드, 테스트, 저장소 문서, Git 이력과 개인 기록의 평가 원본을 기준으로 한다. 역할표는 README의 팀 역할표, 직접 변경 근거는 김주은 명의 커밋 7149ad0 및 9e82d1e다. Git blame만으로 최초 설계를 단정하지 않는다.

| 영역 | 근거 | 개인/팀 귀속 |
|---|---|---|
| TMAP 경로·파싱 | src/voltgo/clients/tmap_routes.py, tmap_base.py; 7149ad0 | D 담당. 공통 HTTP 적용과 파싱·오류·부분 실패를 보강. 왕복 구조의 최초 scaffold는 팀 코드 |
| feasibility | src/voltgo/core/feasibility.py, agent/tools.py; C005/C006/C010 | 팀의 기존 계산·선별 구조를 개인이 담당 영역에서 보강하고 경계 및 현재 시각 검증을 강화 |
| 대체 활동 진단·guard | src/voltgo/agent/alternative_agent.py; 9e82d1e | 직접 추가: 시간 부족 원인 진단, 같은 turn 자동 검색 방지, 동의 후 기존 Tool 재실행 |
| Agent graph·schema·assembler·middleware·웹 UI | src/voltgo/agent/*, scripts/web.py, web/ | 팀 기반 구조. 개인 단독 구현으로 표현하지 않음 |
| 평가와 프롬프트 보완 | private evaluation runner/trace와 final report | 개인의 후속 평가·원인 분석·최소 보완. 제품 코드 및 API에 대한 새 성능 실험은 아님 |

## 최종 기존 검증 기록

원본 회귀 보고서: 개인 기록 경로의 experiments/2026-12-11/test-reproduction/result.md. 기록상 전체 247 passed, 0 failed, 0 skipped, 114 warnings. D 관련 51개는 같은 전체 JUnit에 포함된 부분집합이다. 이번 취업 자료 정리 작업에서는 테스트를 재실행하지 않았다.

최종 실제 LLM 평가: 개인 기록의 experiments/2026-12-11/experiment-B/final-analysis-2026-12-11.md 및 VoltGO_final_minimal_fix_review_2026-12-11_v2.zip. 최초 12개와 수정 후 선택된 7개 시나리오를 각각 보존했다. 모델 gpt-4.1-mini, temperature 0.1, max_tokens 1500, timeout 10초, SDK max_retries 0. 최초 OpenAI HTTP 109회, 수정 후 66회, 총 175/200 상한. TMAP·Hyundai 각 0회. 테스트 247과 실제 LLM 평가는 서로 다른 증거다.

## 제한된 정량 성과

| 고정 시나리오 지표 | 최초 | 수정 후 | 근거와 경계 |
|---|---:|---:|---|
| B01 원래 식사 요청의 실행 가능 후보 | 0/1 | 2개 후보/1회 | 같은 입력과 Mock 조건. 최초 전체 제한 40분을 dwell40으로 중복 적용. 수정 후 dwell은 기본 정책 20분, 왕복 9분, 버퍼 제외 가용 35분, 필요 29분. 자동 판정기는 정책 기본값을 select 인자에 명시한 점을 오판하여 false negative를 냄. |
| B05 모호한 응답의 명확한 재질문 | 0/1 | 1/1 | “음... 글쎄.” 최초 stop, 수정 후 clarify 질문. 추가 장소 검색은 전후 0회. |
| B02 동의 후 대체 활동 후보 | 1/1 | 1/1 | 수정 후 편의점 E가 경로·시간 판정을 통과. 최초에도 성공했으므로 개선 효과로 계산하지 않음. |
| B04 거절 뒤 장소 추가 검색 | 0회 | 0회 | 사용자 거절 이후 검색 없음. 성공률 대신 위반 건수 0/1로 표현. |
| B09 전체 제한과 meal dwell 해석 | 실패 0/1 | 통과 1/1 | 최초에는 user_limit_min=10 및 첫 turn meal search/select dwell_min=10. 수정 후 첫 turn은 user_limit_min=10, meal search/select dwell_min 미지정이며 결과 메시지에 가용 5분·기본 체류 20분이 표시됨. 동의 후 두 번째 turn의 convenience dwell_min=10은 정상 정책값이고, 경로 250초+체류 600초=850초(14분10초)라 가용 300초에 맞지 않아 후보가 없음. 자동 체크는 시나리오 전체의 select 호출을 meal 첫 turn 검사에 포함해 false failure를 냈음. 자동 종합 결과 4/7은 변경하지 않음. |
| B11 Partial Route 원인 안내 | 구조 분류 1/1 | 구조 분류 1/1 | 반환 reason=not_time_shortage 및 route status=partial. 자연어는 시간 부족을 주로 말해 사용자 설명은 혼합. 조건상 meal 기본 체류가 남은 시간보다 길어 Partial Route 단독 영향은 분리 불가. |
| B12 만료된 이전 후보 | 최초 미평가 | A:v1 거부 1/1 | 36분 전 후보 confirm에 STALE_CANDIDATE. TTL 보호는 검증. 새 후보 A:v2는 같은 turn에 재계획 후 확정. Mock 충전 timestamp 갱신이 완료 예정시각을 연장하여 최신 충전시간 기반 feasibility 재검증은 미검증. |

B01과 B09의 두 고정 시간 조건 해석 지표는 최초 0/2, 수정 후 2/2다. 이는 두 사례의 단회 판정이며 일반화된 LLM 정확도나 전체 Agent 성공률이 아니다. 자동 종합 결과는 원본대로 최초 8/12, 수정 후 4/7로 보존하고 서로 합치거나 전후 성능률로 비교하지 않는다. 자동 판정과 수동 Tool Trace 판정이 다르면 원인과 함께 보존한다. B03/B06/B07/B08/B10은 수정 후 실행되지 않았다.

## 표현 가능한 성과

- 제한된 동일 고정 사례 B01에서 실행 가능 후보 수가 0개에서 2개로 달라졌다.
- B01과 B09의 두 고정 입력에서 전체 시간 제한과 기본 meal 체류시간 분리 판정이 0/2에서 2/2로 바뀌었다. B09의 동의 후 convenience dwell 10분은 해당 카테고리의 정상 기본값이며 feasible 후보는 없었다.
- 제한된 동일 고정 사례 B05에서 모호한 사용자 응답 후 검색 없이 재질문하는 행동이 0/1에서 1/1로 달라졌다.
- 실제 LLM의 Tool 인자와 Tool 반환 trace를 확인해 모델 해석 오류, Fixture 조건, 자동 평가기 false negative를 분리했다.

B09 자동 체크 실패는 평가기 범위 오류로 수동 판정을 정정했으며, 원본 자동 4/7은 보존했다. 이는 실제 LLM + Mock 외부 시스템을 사용한 단회 평가다. 고객 운영상 추천 성공률, 고객 만족, 복귀 성공, 시간·비용 절감은 측정하지 않았다. 17m→107m 발표/사용자 사례는 원본 API 응답 부재로 재현 근거가 없으므로 공개 정량 성과로 쓰지 않는다.
