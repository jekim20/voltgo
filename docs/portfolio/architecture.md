# VoltGO Agent Architecture

## 포트폴리오 한 줄 정의

VoltGO는 충전 완료 전에 실제로 다녀올 수 있는 활동을 찾도록, 사용자 자연어를 Tool 흐름으로 연결하고 왕복 보행시간·체류시간·복귀 마감을 결정론적으로 검증하는 팀 Agent 프로젝트다. 원래 요청이 불가능한 경우 대안을 제안하고 다음 사용자 응답에 따라 재계획한다.

## 평가 기준이 되는 계산

- 필요시간 = outbound_sec + dwell_sec + inbound_sec
- 가용시간 = return_deadline - current_time
- 실행 가능 = 필요시간 ≤ 가용시간

복귀 마감에는 충전 완료 예상시각, 사용자 제한, 복귀 안전 버퍼가 반영된다. 구체 계산은 src/voltgo/core/time_budget.py 및 src/voltgo/core/feasibility.py를 참조한다.

직선거리는 검색 반경에서 후보를 줄이는 용도다. 실제 도보 가능 판정은 양방향 경로가 모두 확인된 경우 경로 시간을 이용한다. 한 방향만 성공한 경로를 편도×2로 대체하지 않는다.

## 기존 Agent 흐름

1. find_station 및 get_charging_status로 출발·충전 조건 준비
2. calculate_time_budget으로 충전 완료, 제한 시각, 버퍼를 반영한 가용시간 구성
3. search_nearby_places로 후보 검색 및 1차 필터
4. get_walking_routes에서 출발→장소 및 장소→출발 경로 조회
5. select_feasible_plans로 왕복·체류와 현재 복귀 마감 비교
6. 통과한 plan만 응답에 조립
7. 시간 부족이 확인된 경우 assess_time_shortage_alternatives가 더 짧은 활동을 제안
8. 다음 사용자 응답에서 동의 또는 구체 활동이 주어지면 guard를 거쳐 기존 장소·경로·판정 Tool을 다시 실행
9. 기존 팀 confirm_plan이 선택 계획을 TTL·version과 최신 조건으로 점검

LLM은 자연어 의도 및 Tool 선택을 담당하고, 숫자 파싱 후 실제 복귀 가능 판정은 Python 로직에 둔다. 사용자 동의 의미 자체는 별도의 결정론적 intent classifier로 보장되지 않으며 시스템 프롬프트와 모델 행동에 의존한다.

## 코드와 역할

| 컴포넌트 | 핵심 코드 | 책임 및 귀속 |
|---|---|---|
| 시간 예산 | src/voltgo/core/time_budget.py | 기존 팀 계산 |
| 장소 정책 | src/voltgo/core/place_policy.py | 장소 카테고리, 기본 체류 정책 및 반경; 팀 구현 |
| TMAP 공용 HTTP/경로 | src/voltgo/clients/tmap_base.py, tmap_routes.py | D 역할; 개인 커밋에서 어댑터·파싱·오류 처리를 보강 |
| 후보 feasibility | src/voltgo/core/feasibility.py, src/voltgo/agent/tools.py | 팀 scaffold 위에서 개인이 D 담당 테스트·상태 처리를 보강 |
| 대체 활동 flow | src/voltgo/agent/alternative_agent.py, prompts.py | 9e82d1e에서 시간 부족 진단과 consent guard 흐름 추가 |
| Agent 조립·응답·상태 | src/voltgo/agent/agent.py, assembler.py, schemas.py, state.py | 기존 팀 구조 |
| 정책 실행·재시도 | src/voltgo/agent/middleware.py | 기존 공통 팀 middleware. 자동검색 guard와 사용자 의미 해석은 동일 개념이 아님 |
| 웹 UI | scripts/web.py, web/ | 기존 팀 산출물 |

## 실험에서 확인한 한계

실제 LLM + Mock 충전·장소·경로로 고정 12개를 최초 평가하고, 변경 뒤 선택된 7개만 다시 실행했다. B01의 실행 가능 후보는 0개→2개였고, B05 모호한 응답은 검색 없이 재질문했다. B09는 수정 후 첫 turn에서 user_limit_min=10, meal search/select dwell_min 미지정으로 처리됐으며 결과는 가용 5분·기본 체류 20분 기준이었다. 이후 동의한 convenience dwell_min=10은 정상 기본값이었고 14분10초가 필요해 후보가 없었다. B09 자동 check는 다른 turn의 convenience select까지 meal 조건 검사에 포함한 평가기 오류였으며, 자동 종합 4/7은 원본 그대로 유지한다. 두 고정 시간 사례 B01/B09는 최초 0/2, 수정 후 2/2지만 각 한 번의 결과라 일반화할 수 없다.

B11에서는 route status=partial 및 not_time_shortage 구조 분류가 있었으나 최종 자연어는 주로 시간 부족을 말해 오류와 제약을 명확히 안내하지 못했다. B12에서는 TTL 300초를 넘은 A:v1이 STALE_CANDIDATE로 차단됐다. 이어진 충전 Mock은 timestamp와 2400초 잔여시간을 다시 설정해 완료 예정을 연장했고, A:v2가 같은 turn에서 확정됐다. 따라서 TTL 보호는 확인됐으나 최신 충전시간 기준 재검증과 변경 계획에 대한 별도 재확인은 입증되지 않았다.

위 결과는 실제 운영 지표가 아니다. 제한적 종료 판단에 따라 추가 기능 개발은 진행하지 않는다.
