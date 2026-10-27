# study-stronger AI 채점 (공부해야 강해짐 · 2026 캡스톤디자인)

학생이 올린 수학 풀이 사진을 읽고(전사), 루브릭 v1.1(3단계)로 평가해 등급·피드백을 만드는 모듈입니다.
서버(`study-stronger-server`)의 워커가 `worker_adapter.py` 함수를 불러 결과를 DB에 저장하고, 앱(`study-stronger-app`)은 서버 API 응답을 화면에 씁니다.
세 저장소 연동에 필요한 수정 사항 전체: [`study-stronger-integration`](https://github.com/2026-capstone-study-stronger/study-stronger-integration)
담당: 황대경 (AI 채점)

```
사진 ─▶ 품질 검사·여백 자르기 ─▶ AI 전사 ─▶ 수식 연결 검사(SymPy) ─▶ 최종 풀이 판단
     ─▶ [학생 확인·수정] ─▶ AI 평가(항목별 수준) ─▶ 서버 등급 계산 ─▶ 등급·피드백·EXP용 점수
```

## 빠른 시작 (키 없이)

```bash
python3 -m pip install -r requirements.txt
AI_MOCK=1 python3 12_코드/pipeline/test_pipeline.py        # 전체 흐름 시험 5/5
python3 12_코드/pipeline/pipeline.py 사진.jpg --answer 5 --mock
```
실제 실행: `.env.example`을 참고해 `ANTHROPIC_API_KEY`를 **환경 변수**로 넣는다 (`.env`는 커밋하지 않음).

## 서버에 붙이기 (11/5 연동 — 워커 어댑터)

서버 워커(작업 큐)가 아래 함수를 직접 부릅니다. HTTP로 AI를 따로 띄우지 않습니다. 계약 버전 `AI_20261027` (스키마 `$id …ai_20261027`).

```python
import sys; sys.path.insert(0, "<이 저장소>/12_코드/pipeline")
import worker_adapter as ai
client = ai.make_client(key=settings.anthropic_api_key)      # 워커가 설정에서 읽은 키를 직접 넘김 (.env 자동 전달 가정 X)

# ① 전사 작업 (job_kind=TRANSCRIPTION)
t = ai.run_transcription(files, {"submissionId": sid, "transcriptionId": tid}, client)   # files: 원본 바이트(PDF·사진) + 고른 쪽
if not t["ok"]:   save_failure(t["failure"])                                     # REJECTED UNREADABLE / NO_HANDWRITING, FAILED …
else:
    save_transcription(t["transcription"]); save_page_images(t["pageImages"])     # 01 v1 + 확인 화면용 쪽 이미지
    # needsStudentCheck면 전사 작업은 여기서 끝(SUCCEEDED) → 학생 확인 후 평가 작업을 새로 만든다 (lease 만료 방지)
    #   v2 = ai.apply_confirmation(저장된 01, edits, answers=[{"itemIndex": 0, "finalAnswer": "5"}]); save_transcription(v2)

# ② 평가 작업 (job_kind=EVALUATION)
ev = ai.run_evaluation(확정 01, None, "PROBLEM_SOLVING", unit_code, {"jobId": job_id, "attempt": n}, client)   # 정답 입력 없음 (10/28 팀 결정, D4)
for r in ev["results"]:          # 문항마다 1개. 저장 키 = (jobId, itemIndex, attemptNo)
    if r["status"] == "COMPLETED": save_result(r["evaluation"], raw_output=r["rawOutput"])
    else:                          save_failure(r["evaluation"])
# 실패 문항만 다시: ai.run_evaluation(…, {"jobId": job_id, "attempt": n + 1}, client, only_items=[실패한 itemIndex])
```
- 사진(JPEG/PNG)·PDF 섞어서 최대 20쪽. 5쪽씩 나눠 전사해 합칩니다. 단원 코드(`MATH-2022-CAL1-DIFF` 등)로 그 과정의 개념 목록을 씁니다. 단원이 없으면 미적분Ⅰ로 가정하지 않고 전체 개념 목록으로 평가하며 `appliedRules`에 `UNIT_NOT_SPECIFIED`를 붙입니다.
- 문항은 `itemIndex`(전사 items 안 순서, 0부터 = 서버 `transcription_blocks.item_index`)로 구분합니다. `itemLabel`은 표시용입니다.
- `save_*`는 서버의 **워커용 저장 함수**를 뜻합니다. 지금 `prototype_storage`의 함수는 외부 결과 가져오기용이라 실행 중 작업과 충돌합니다 (integration §3 S4).
- 결과는 돌려주기 전에 `check_contract()`로 서버와 같은 규칙(스키마 + 쪽·블록·점수 규칙)을 검사합니다. 예시: `03_JSON_Schema/examples/*.example.json`
- **지금 서버의 W4 스키마(1~5점)로는 저장되지 않습니다.** 서버 009 마이그레이션·계약 교체가 필요합니다 (integration 저장소 §3 S1~S4).
- `api_router.py`(`/ai/...`)는 시연·시험용으로만 남깁니다. 화면 ↔ 필드 설명: [`docs/17_프로토타입_채점연동(10.27).md`](docs/17_프로토타입_채점연동(10.27).md)

## 폴더

| 폴더 | 내용 |
|---|---|
| `01_루브릭/` | 루브릭 v1.1 (3단계: 충족 2 · 부분충족 1 · 미충족 0, 합계 4 A · 2~3 B · 0~1 C) |
| `02_프롬프트/` | 전사 v0.1, 평가 **v0.5(기본, 10/27 밤 비교에서 채택)** · v0.4(이전판, `AI_EVAL_PROMPT=0.4`) |
| `03_JSON_Schema/` | 01 전사 응답 · 02 평가 결과 · 03 평가 모델 출력 · 04·05 · 06 전사 모델 출력, `llm_to_api.py`(서버 등급 계산) |
| `04_개념사전/` | 2022 개정 고등 수학 개념 코드 120개(DB와 동일), 미적분Ⅰ 평가요소표 |
| `12_코드/pipeline/` | **채점 모듈** (API 호출, 전사, 흐름, **서버 워커 어댑터**, 시연용 FastAPI 라우터, 가짜 모드) |
| `12_코드/line_check/` | 수식 연결 검사 (앞뒤 줄을 SymPy로 비교 → 의심 줄) |
| `12_코드/final_select/` | 오답 정리 제출의 최종 풀이 판단 |
| `12_코드/preprocess/` | 사진 품질 검사·여백 자르기 |
| `12_코드/config/decisions.json` | 팀 협의 결정값 (등급 규칙 스위치) |
| `12_코드/grading/`, `variant_tests/`, `reference_set/`, `analysis/`, `run_eval/` | 등급 계산 시험, 변형 시험 86건, 기준 세트, 분석, 평가 일괄 실행기 |
| `docs/` | 개발 설명(16), 연동 안내(17), 첫 실제 실행 결과(18) |


## 시험 (GitHub Actions, 키 없이 PR마다)
스키마 예시 11/11 · 등급 계산 12/12 · 최종 풀이 판단 6/6 · 변형 시험 SymPy 정답 10/10 · 채점 흐름 5/5 · 서버 연동 어댑터 30/30
(`SERVER_REPO=../study-stronger-server`를 주면 서버 `prototype_contracts.validate` 규칙으로도 검사 → 31/31)

## 실제 실행 결과 (claude-sonnet-5-5, 100건 × 2회)

| 지표 | v0.4 (10/27 오전) | **v0.5 (10/27 밤, 기본값)** |
|---|---|---|
| 기준 사례 14건 등급 일치 | 12/14 · 12/14 (QWK 0.90 · 0.89) | **13/14 · 13/14 (QWK 0.95 · 0.95)** |
| 변형 시험 규칙 준수 (80건) | 81% · 76% | **84% · 83%** |
| 근거 생략(V2)을 잡음 | 30% · 30% | **60% · 70%** |
| 맞는 풀이에 표기 오류 오탐 | 1건 · 3건 | **0건 · 1건** |
| 별해 같은 등급 (V6=V1) | 10/10 · 10/10 | 10/10 · 10/10 |
| 두 번 채점 등급 일치 | 97% | 95% |

자세한 분석과 남은 약점: [`docs/18_평가실행결과(10.27).md`](docs/18_평가실행결과(10.27).md) §5
