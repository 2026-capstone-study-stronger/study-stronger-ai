# 학생 모델 (learner-v0.2)

계정마다 개념별 숙달 확률(BKT)과 오개념 이력을 쌓아, 다음 첨삭의 **길이·설명 방식·이력 언급**을 코드가 정한다. AI는 그 지시를 따르기만 한다. 학생 모델은 AI를 부르지 않는다.

설계 설명서: Google Drive 「학생 모델(지식 추적) 설계와 팀 연결 설명서」 (11/5, v0.1 기준)

## 파일

| 파일 | 하는 일 |
|---|---|
| `bkt.py` | 본체. `observe_evaluation`(채점 반영), `mastery`(망각 반영 숙달), `feedback_context`(첨삭 지시), `context_text`(프롬프트 문장), `enforce`(첨삭 뒤 C7·C8 검사), `record_feedback`(오개념 이력), `next_strategy`, 초기값용 `set_prior`·`estimate_grade`·`observe_diagnostic` |
| `store.py` | 로컬 `JsonStore(get/save/delete)`. 서버는 같은 모양으로 DB 저장소를 만든다 |
| `server_proposal.sql` | 서버 표 5개 제안 (승준 검토용, 미적용) |
| `simulate.py` | 가상 학생 3명(등급 입력 없음·2등급·7등급) 40일 |
| `test_learner.py` | 시험 45개 (키 없이) |
| `05_피드백자료/learner_params_<과목>_v0.json` | 7과목 120개 개념 기본값 + 개념별 쓸 수 있는 설명 방식 |
| `05_피드백자료/learner_priors_v0.json` | 등급 → 정답률 환산표 (등급 입력칸·진단 시험용) |

수정한 기존 파일: `feedback/feedback.py`(`learner_ctx` 인자), `pipeline/worker_adapter.py`(`run_feedback`의 `learner_store`·`learner_id`, `learner_set_prior`, `learner_observe_diagnostic`), `02_프롬프트/prompt_feedback_v0.1.md`(학생 이력 자리·규칙 12), `03_JSON_Schema/07_feedback_result.schema.json`(선택 필드 `personalization`).

```bash
cd 12_코드/learner
python test_learner.py      # 45개
python simulate.py          # 가상 학생 3명
```

## 제출 하나가 처리되는 순서 (서버 워커)

1. `observe_evaluation`: 개념 이해 수준(충족 1 · 부분충족 0.5 · 미충족 0, 개념 오류는 0)으로 BKT 갱신. 확인 필요·실패·이미 반영한 평가는 무시
2. `feedback_context`: 숙달·이력으로 길이(BRIEF/NORMAL/DETAILED)·설명 방식·이력 언급을 정함 → 프롬프트 `{{learner}}`
3. 첨삭 생성 (기존 그대로, 정확도 검사 C1~C6도 그대로)
4. `enforce`: C7 이력 문장(오늘 확정 오개념이 반복 목록에 없으면 이력 문장 삭제), C8 GRAPH인데 그림 없음 → `flags`에 기록
5. `record_feedback`: 확정 오개념과 설명 방식을 사건으로 기록 → 다음 채점에서 결과(IMPROVED/PARTIAL/NOT_YET)가 채워짐

학생 모델 인자를 주지 않으면 v0.1 이전과 완전히 같다 (`personalization` 키도 생기지 않음).

## 규칙

| 판단 | 규칙 |
|---|---|
| 망각 | 기본값보다 높은 숙달만 반감기(30일)마다 차이가 절반. 낮은 숙달은 그대로 |
| BRIEF | 숙달 ≥ 0.8 + **관찰 2번 이상** + 오류가 계산 실수·표기뿐 (등급 입력만으로는 안 됨) |
| DETAILED | 숙달 < 0.4 + (관찰 2번 이상 **또는** 초기값이 등급 입력·진단) |
| 설명 방식 | 개념마다 쓸 수 있는 것만: 반례 → 그래프(y=f(x) 그림이 되는 개념) → 선행 개념(선행 개념이 있을 때) → 단계별. 효과 없던 방식은 건너뛰고, 효과 있던 방식은 다시 씀 |
| 이력 언급 | 관찰 2번 이상 + 최근 60일 같은 개념의 오개념 + 이번에 개념·추론 오류 → 지시. 첨삭 뒤 확정 오개념이 반복 목록과 다르면 문장 삭제 |
| 반영 안 함 | NEEDS_REVIEW·FAILED 평가, needsReview 평가·첨삭, 이미 반영한 evaluationId |
| 계산 실수 | 개념 모름으로 보지 않음. slips만 셈 |

## 초기값 (앱 등급 입력칸·초기 진단 시험: 구현 예정)

- **등급 입력칸** → `worker_adapter.learner_set_prior(store, 계정, "MATH-2022-CAL1", 등급, scale="MOCK_9"|"SCHOOL_5", learned_units=[배운 단원])`
  - 처음 숙달 p₀ = (정답률 − pGuess) / (1 − pSlip − pGuess), 0.05~0.95. 정답률은 `learner_priors_v0.json` (모의고사 1등급 0.84 → p₀ 0.91, 7등급 0.32 → 0.17)
  - 이미 채점이 반영된 개념은 덮어쓰지 않음. 안 배운 단원은 0.15 이하
- **초기 진단 시험** → `worker_adapter.learner_observe_diagnostic(store, 계정, 과정, [{"conceptCode", "correct", "correctRate"}])`
  - 응답한 개념: pLearn 없이 BKT 갱신, 관찰 수에 넣음 (가르치지 않고 재기만 한 관찰)
  - 정답률이 있는 문항으로 과목 수준을 추정(1PL, θ~N(0,1), 기울기 1.5 — 중간발표 부록과 같은 가정) → 응답하지 않은 개념의 처음 값
  - 정답률 없는 문항만 있으면 수준 추정은 건너뜀

## 서버·앱 연결 (기존 첨삭 연결 뒤)

- 승준: `server_proposal.sql`의 표, `get/save` 저장소, 워커에서 `run_feedback(..., learner_store, learner_id)`, 같은 계정 제출은 순서대로(행 잠금).
  **서버 `contracts/feedback_20261101/07_feedback_result.schema.json` 사본에 `personalization`을 추가해야 학생 모델을 켤 수 있다** (지금 사본은 additionalProperties=false라 키가 있으면 거부. 끈 상태는 그대로 통과 확인).
- 지환: `personalization.verbosity`(BRIEF면 요약·표시만 펼침, DETAILED면 모범 피드백 펼침), `strategy`가 GRAPH면 그림을 모범 피드백 아래. 수치는 보이지 않음.

## 한계

- 기본값·환산표는 실제 학생 데이터로 잡은 값이 아니다 (등급별 정답률은 중간발표 모형 추산, 8·9등급은 외삽 가정, 내신 5등급 비율은 확인 필요).
- 설명 방식의 효과는 "다음에 같은 개념을 맞혔나"로만 본다.
- 관찰값은 '개념 이해' 기준만 쓴다. 근거 생략(풀이 근거 기준)은 숙달에 넣지 않는다 (팀 결정 필요).
- 실제 AI가 지시(길이·방식·이력 문장)를 지키는지는 아직 실행하지 않았다.

## 문제은행 Rating (`rating.py`, 11/14 · rating-v1.0-draft)

10/30 중간발표 22·23쪽의 팀 수식(이승준 설계)을 그대로 옮긴 것입니다. 발표 자료에 "아직 검증 전, 사용자 테스트로 조정 예정"으로 되어 있으므로 계수는 파일 위 상수에 모아 두었습니다.

- 문제 Rating: `D = round(clamp(1000 + (round(0.7·L(P) + 0.3·S(P)) − 1000)·G, 1000, 3500))`
  - L(P) = 2250 + 1250·ln((101−P)/(P+1))/ln101
  - S(P) = 3500 − 2500(3x² − 2x³), x = P/100
- 학생 Rating (과목별):
  - C = ⌊clamp((4 + 0.01(D−R))·W(P), M(D), 18)⌋
  - H = ⌊clamp(4 + 0.004(R−D), 1, 8)⌋
  - R ← clamp(R + yC − (1−y)H, 1000, 4500)
  - W(P) = 1.5 − 0.5·clamp((P−2)/68, 0, 1)^0.6
  - M(D) = [D ≥ 3000]
- 시작값: 24쪽 등급별 추산표를 씁니다(1등급 3100 … 7등급 1800). 진단 시험 추정 등급에도 같은 표를 씁니다. 8·9등급과 입력 없음은 자료에 없어 1000으로 두었습니다(팀 결정 필요).
- 이 모듈이 덧붙인 규칙(팀 확인 필요):
  - 같은 문항은 처음 푼 것만 반영합니다.
  - 정답 비교(RULE_DIRECT)만 반영하고, AI 평가는 반영하지 않습니다.
  - 정답률이 없으면 제외합니다. AI 추정 난이도로 대신하는 것은 `allow_ai_estimate=True`일 때만입니다.
- 시험: `python test_rating.py` (25개). 기대값은 발표 그래프의 표시값(D=3005/2620/2250/1495, C·H 계단)입니다.
