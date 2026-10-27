# pipeline — AI 채점 모듈 (10/27 프로토타입)

사진 → 품질 검사·여백 자르기 → AI 전사 → 수식 연결 검사 → 최종 풀이 판단 → AI 평가 → 서버 등급 계산.
화면 연결·API 모양·DB 칸은 `../../17_프로토타입_채점연동(10.27).md`에 정리했다.

| 파일 | 하는 일 |
|---|---|
| `ai_client.py` | Messages API 호출 공통 (재시도, JSON 꺼내기, 스키마 검증 + 1회 재요청, 사진 보내기, 시스템 프롬프트 캐시, 가짜 모드) |
| `transcribe.py` | 사진 1~5장 → 전사 JSON (06 스키마). 블록 위치 bbox를 원본 사진 기준으로 되돌림 |
| `pipeline.py` | `transcribe_stage` · `apply_student_edits` · `evaluate_stage` · `grade_submission` + 명령줄 데모 |
| `api_router.py` | FastAPI 라우터 (`/ai/health`, `/ai/transcribe`, `/ai/evaluate`, `/ai/grade`) — 서버에 `include_router` 한 줄 |
| `test_pipeline.py` | 키 없이 전체 시험 (5/5) |
| `mock/` | 가짜 모드 응답 (극댓값 문제, `7+k` 오독 포함) |

```bash
python3 12_코드/pipeline/test_pipeline.py                         # 키 없이 시험
python3 12_코드/pipeline/pipeline.py 사진.jpg --answer 5 --mock    # 가짜 모드 데모
export ANTHROPIC_API_KEY=... && python3 12_코드/pipeline/pipeline.py 사진.jpg --answer 5   # 실제
```
설정: `ANTHROPIC_API_KEY`, `AI_MOCK=1`, `AI_MODEL`(기본 claude-sonnet-5-5), `AI_API_VERSION`(기본 2023-06-01)
