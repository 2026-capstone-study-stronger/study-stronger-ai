# study-stronger AI 채점 (공부해야 강해짐 · 2026 캡스톤디자인)

학생이 올린 수학 풀이 사진을 읽고(전사), 루브릭 v1.1(3단계)로 평가해 등급·피드백을 만드는 모듈입니다.
서버(`study-stronger-server`, FastAPI)에 라우터 한 줄로 붙이고, 앱(`study-stronger-app`)은 그 API 응답을 화면에 씁니다.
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

## 서버에 붙이기

```python
import sys; sys.path.insert(0, "<이 저장소>/12_코드/pipeline")
from api_router import router as ai_router
app.include_router(ai_router)   # /ai/health · /ai/transcribe · /ai/evaluate · /ai/grade
```
화면 ↔ API ↔ 응답 필드, 오류 코드, DB 칸 제안: [`docs/17_프로토타입_채점연동(10.27).md`](docs/17_프로토타입_채점연동(10.27).md)

## 폴더

| 폴더 | 내용 |
|---|---|
| `01_루브릭/` | 루브릭 v1.1 (3단계: 충족 2 · 부분충족 1 · 미충족 0, 합계 4 A · 2~3 B · 0~1 C) |
| `02_프롬프트/` | 전사 v0.1, 평가 v0.4 (v0은 기록용) |
| `03_JSON_Schema/` | 01 전사 응답 · 02 평가 결과 · 03 평가 모델 출력 · 04·05 · 06 전사 모델 출력, `llm_to_api.py`(서버 등급 계산) |
| `04_개념사전/` | 2022 개정 고등 수학 개념 코드 120개(DB와 동일), 미적분Ⅰ 평가요소표 |
| `12_코드/pipeline/` | **채점 모듈** (API 호출, 전사, 흐름, FastAPI 라우터, 가짜 모드) |
| `12_코드/line_check/` | 수식 연결 검사 (앞뒤 줄을 SymPy로 비교 → 의심 줄) |
| `12_코드/final_select/` | 오답 정리 제출의 최종 풀이 판단 |
| `12_코드/preprocess/` | 사진 품질 검사·여백 자르기 |
| `12_코드/config/decisions.json` | 팀 협의 결정값 (등급 규칙 스위치) |
| `12_코드/grading/`, `variant_tests/`, `reference_set/`, `analysis/`, `run_eval/` | 등급 계산 시험, 변형 시험 86건, 기준 세트, 분석, 평가 일괄 실행기 |
| `docs/` | 개발 설명(16), 연동 안내(17) |

## 저장소에 없는 것

- API 키 (`.env`) — 환경 변수로만
- 실제 학생 자료: 사전검증 사진, 실제 풀이 전사(기준 세트 R07~R14), 실측 결과(`line_check/out` 등). 팀 Drive의 원본으로 로컬에서 만든다
  (`python3 12_코드/reference_set/build_reference.py <사전검증 전사 폴더> <samples.csv>`)
- 발표 자료·회의 문서 — 팀 Drive

## 시험 (GitHub Actions, 키 없이 PR마다)

스키마 예시 5/5 · 등급 계산 12/12 · 최종 풀이 판단 6/6 · 변형 시험 SymPy 정답 10/10 · 채점 흐름 5/5
