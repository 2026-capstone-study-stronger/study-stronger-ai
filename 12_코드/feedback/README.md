# 첨삭 AI (feedback-v0.1, 11/01)

채점이 끝난 문항 하나를 받아 첨삭 결과(`03_JSON_Schema/07_feedback_result.schema.json`)를 만든다. 결과는 위에 짧은 요약, 아래에 자세한 서술 순서다.

```
채점 결과 + 학생 블록 + 정답
  → AI (prompt_feedback_v0.1): 진단·힌트 3단계·모범 피드백 말·그림 스펙
  → checks.py  정확도 검사 6가지 (고치거나 지움, 실패 시 needsReview)
  → 보강: 반례·원리·습관 문장(오개념 사전) / 고칠 내용 카드(성취기준 패키지) / 증감표·그래프 값(viz.py, SymPy)
          / 유사 기출·이전·다음 개념·약 ○등급(link.py, 기출 DB ACTIVE만)
  → 07 스키마 검증
```

| 파일 | 하는 일 |
|---|---|
| feedback.py | 전체 흐름 `build_feedback(item_tr, evaluation, answer_key, client, bank, source_key)` |
| checks.py | C1 근거 줄 · C2 채점과 일치 · C3 고친 줄 SymPy 검산 · C4 오개념 사전 · C5 출처·수치 금지 · C6 힌트에 정답 금지 (+ 불확실 줄 진단 금지) |
| link.py | 유사 기출 2~3개, 이전·다음 개념 문제, 등급 수준 (AI 미사용) |
| viz.py | sign_table(증감표), function_plot(그래프 점·극점). AI는 식만 주고 값은 코드가 계산 |
| data.py | 사전·그래프·기출 읽기, 반례 검산 |
| run_feedback.py | 변형 사례 42건 일괄 실행 |
| build_concept_reference.py | 승준 성취기준 패키지 → concept_reference_미적분1.json |
| quality_sheet.py | 첨삭 품질 사람 채점 시트(기준 6개 0~2점) 만들기·집계 |
| server_proposal.sql | 첨삭 결과 저장 표 제안 (승준 검토용) |
| test_feedback.py | 53개 시험 (일부러 틀린 AI 응답으로 검사 6가지 확인) |

## 실행
```bash
cd 12_코드/feedback
python test_feedback.py                    # 키 없이
AI_MOCK=1 python run_feedback.py           # 키 없이 42건 (가짜 응답: 연결·검사 확인용)
export ANTHROPIC_API_KEY=...               # 실제 AI. 키는 환경 변수로만 (코드·채팅·GitHub 금지)
python run_feedback.py --out ~/fb_results  # 결과 json은 GitHub에 올리지 않음
```

## 서버(승준)용
- 워커: 평가 저장 직후 `12_코드/pipeline/worker_adapter.run_feedback(transcription, run_evaluation()["results"], bank_path=…, mapping_db=…)` → 문항별 07. 저장 표 제안 `server_proposal.sql`
- `mapping_db`(자동연결 시스템 sqlite)를 주면 사람이 승인한 문항–개념(ACTIVE·CONFIRMED)만 추천에 쓴다 (`link.confirmed_from_mapper`)

## 앱(지환)용
- 예시: `03_JSON_Schema/examples/07_feedback_result.live_example.json` (실제 AI 출력, P01_V4 개념 오류 극대·극소 뒤바꿈, 11/1 실행) · `07_feedback_result.example.json` (손으로 쓴 AI 출력)
- 표시 순서: summary(headline, strength, nextAction, levelEstimate) → marks(사진 위 표시, blockId의 bbox는 전사 결과에서) → diagnoses → hints(1번만 펼침, 2·3은 collapsed) → modelFeedback(인용 → 착각 → 반례 → 원리 → 고친 줄 → 자기 설명 질문 → 습관) → conceptCard(고치려면 볼 내용: 성취기준·해설·공부 순서·L1~L3·대표 예시) → visuals → similarQuestions → nextSteps
- `needsReview=true`면 "선생님 확인 중" 표시
- `fixedLines[].verified`: true면 검산됨, null이면 검산 대상 아님(근거 문장 등). false인 줄은 이미 지워져 있다.

## 한계 (v0.1)
- 실제 AI 실행(변형 42건): 11/1 1차 36건 → 2차 39건 → 11/2 3차 **42건 모두** 검사 6종 통과 (모두 시도 1회, 형식 재요청 없음). 넓이 공식 별해(V7) 3건에도 '교과서 방법 안내' 진단이 붙음. 나머지 3건(P03_V2·P05_V4·P08_V7)도 모두 검사기 오탐으로 확인해 고쳤다(조건 방정식, 쉼표 나열, 함숫값 f(3), 구간 조건 절댓값, 넓이 공식 METHOD_SCOPE, 문제 조건과 같은 정답 값). 첨삭 품질은 4건(P01·P04·P05·P07 V4)을 사람이 읽어 확인한 수준이며, 기준표로 여러 건을 채점하는 품질 평가는 아직이다.
- conceptCard 내용(해설·L1~L3·공부 순서·예시)은 승준 패키지 초안이다. L1~L3는 앱 A/B/C와 대응시키지 않는다.
- 오개념 사전·개념 그래프는 대경 초안이고 승준 검토 전이다. 기출 예시의 정답률은 시험용 가짜 값이다.
- 서버 연결(워커에서 평가 뒤 첨삭 호출, 결과 저장 테이블)은 승준과 정해야 한다.
