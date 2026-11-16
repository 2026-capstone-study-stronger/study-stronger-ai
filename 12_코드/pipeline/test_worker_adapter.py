"""worker_adapter 시험 (키 없이, 가짜 모드) — 11/5 서버 연동 계약 검사 (A7)

  python3 12_코드/pipeline/test_worker_adapter.py
  SERVER_REPO=../study-stronger-server python3 12_코드/pipeline/test_worker_adapter.py   ← 서버 검사 코드로도 확인

시험 내용
  1. 사진 1장 → 전사 01(v1, OCR) 계약 통과 · 확인 필요(7+k 오독)
  2. 학생 확인 → 01(v2, USER_EDIT, confirmed) · 확인 항목 비움 · 없는 문항 번호는 거부
  3. 평가 → 02 계약 통과 · itemIndex/itemLabel · transcriptionVersion 2 · 같은 작업·시도면 같은 평가 ID · 쪽 이미지 · 실패 문항만 재시도 · 자체 검사
  4. PDF 7쪽 + 사진 1장 = 8쪽 → 5쪽씩 2번 전사 · 쪽 번호·블록 ID가 실제 쪽 · fileId/pageInFile 그대로
  5. 21쪽 · 깨진 PDF · 지원 안 하는 형식 → REJECTED UNREADABLE
  6. API 오류 → FAILED PROVIDER_ERROR · 출력 형식 오류 → FAILED LLM_OUTPUT_INVALID (전사·평가 모두)
  7. 학생 글씨 없음 → REJECTED NO_HANDWRITING · 정답 미입력이면 최종 답 상한 미적용(D4)
  8. 과정·단원 코드 → 개념 목록·단원 이름이 바뀜 · 모르는 코드는 거부 · 단원 없으면 전체 목록 + UNIT_NOT_SPECIFIED
  9. 평가 프롬프트 v0.5 → 자리표시자가 모두 채워짐
 10. (SERVER_REPO가 있을 때) 서버 prototype_contracts.validate 규칙으로 01·02·03 통과
"""
from __future__ import annotations

import copy
import importlib
import csv
import json
import os
import sys
import uuid
from pathlib import Path

os.environ["AI_MOCK"] = "1"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    import pymupdf  # noqa: F401
except ImportError:
    sys.exit("[준비] pymupdf가 없습니다: python3 -m pip install pymupdf   (PDF 시험 4·5에 필요)")
import pipeline as pl  # noqa: E402
import worker_adapter as wa  # noqa: E402
from ai_client import AIClient  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("통과" if cond else "실패"), name, detail if not cond else "")


def jpeg(text="f(x)=x^3"):
    import cv2
    import numpy as np
    img = np.full((1600, 1200, 3), 255, np.uint8)
    for i in range(6):
        cv2.putText(img, f"{text} line {i}", (80, 200 + i * 160), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (20, 20, 20), 4)
    return cv2.imencode(".jpg", img)[1].tobytes()


def pdf(n):
    import pymupdf
    d = pymupdf.open()
    for i in range(n):
        p = d.new_page(width=595, height=842)
        for j in range(8):
            p.insert_text((60, 120 + j * 70), f"page {i + 1}: f'(x)=3x^2-6x-9 = 3(x-3)(x+1)", fontsize=18)
    return d.tobytes()


def client_with(transcription=None, evaluation=None):
    """가짜 응답을 바꿔 끼운 클라이언트. 값이 'FAIL'이면 API 오류, 'BAD'면 형식 오류."""
    def responder(kind):
        v = transcription if kind == "transcription" else evaluation
        if v == "FAIL":
            return None                            # → AICallFailed
        if v == "BAD":
            return {"oops": True}                  # → AIOutputInvalid
        return copy.deepcopy(v) if v is not None else pl.mock_responder(kind)
    return AIClient(mock=True, mock_responder=responder)


def ids():
    return {"submissionId": str(uuid.uuid4()), "transcriptionId": str(uuid.uuid4()), "evaluationId": str(uuid.uuid4())}


def img_file(b=None):
    return {"fileId": str(uuid.uuid4()), "mimeType": "image/jpeg", "content": b or jpeg(), "pages": None}


# 1 ---------------------------------------------------------------------------
meta = ids()
t = wa.run_transcription([img_file()], meta)
tr1 = t.get("transcription") or {}
check("1. 사진 1장 전사 → 01 v1 OCR 계약 통과", t["ok"] and tr1["version"] == 1 and tr1["sourceKind"] == "OCR"
      and tr1["submissionId"] == meta["submissionId"] and tr1["transcriptionId"] == meta["transcriptionId"], t)
check("1b. 7+k 오독 → 학생 확인 필요", t.get("needsStudentCheck") is True and len(tr1.get("checkItems", [])) >= 1)

# 2 ---------------------------------------------------------------------------
c = tr1["checkItems"][0]
tr2 = wa.apply_confirmation(tr1, [{"blockId": c["blockId"], "lineIndex": c["lineIndex"], "content": "$f(-1)=-1-3+9+k=5+k=10$"}],
                            [{"itemIndex": 0, "finalAnswer": "5"}])
edited = [b for it in tr2["items"] for b in it["studentBlocks"] if b["blockId"] == c["blockId"]][0]
check("2. 확인 반영 → 01 v2 USER_EDIT confirmed", tr2["version"] == 2 and tr2["sourceKind"] == "USER_EDIT" and tr2["confirmed"]
      and tr2["pages"] == tr1["pages"] and tr2["transcriptionId"] == tr1["transcriptionId"])
check("2b. 고친 줄 반영 · edited · 확인 항목 비움 · 답 CONFIRMED", "5+k=10" in edited["content"] and edited["edited"]
      and tr2["checkItems"] == [] and tr2["finalSelection"][0]["decision"] == "CONFIRMED" and tr2["finalSelection"][0]["finalAnswer"] == "5")
try:
    wa.apply_confirmation(tr1, [], [{"itemIndex": 9, "finalAnswer": "1"}])
    check("2c. 없는 문항 번호 거부", False)
except ValueError:
    check("2c. 없는 문항 번호 거부", True)

# 3 ---------------------------------------------------------------------------
job = str(uuid.uuid4())
ev = wa.run_evaluation(tr2, [{"itemLabel": "1", "answer": "5"}], unit_code="MATH-2022-CAL1-DIFF", meta={"jobId": job})
r = ev["results"][0]
e = r["evaluation"]["evaluation"]
check("3. 평가 → 02 COMPLETED 계약 통과 · LEVEL_3", r["status"] == "COMPLETED" and e["scoreScale"] == "LEVEL_3" and ev["contractVersion"] == "AI_20261027")
check("3b. itemIndex 0 · itemLabel · 확인한 전사 버전(2) · 전사 ID · attemptNo", e["itemIndex"] == 0 and r["itemIndex"] == 0 and e["itemLabel"] == "1"
      and r["attemptNo"] == 1 and e["transcriptionVersion"] == 2 and e["transcriptionId"] == tr2["transcriptionId"])
check("3i. 문항 난이도(채점 AI 추정) → evaluation.difficulty (11/16, 학생 모델용)", e.get("difficulty") == {"value": "MEDIUM", "basis": "AI_ESTIMATE"})
by_label = wa.apply_confirmation(tr1, [], [{"itemLabel": "1", "finalAnswer": "5"}])
check("3f. 번호가 하나로 정해지면 itemLabel로 답해도 됨", by_label["finalSelection"][0]["decision"] == "CONFIRMED" and by_label["finalSelection"][0]["itemIndex"] == 0)
check("3g. 확인 화면용 쪽 이미지(pageImages) 함께 돌려줌", len(t["pageImages"]) == len(tr1["pages"]) == 1 and isinstance(t["pageImages"][0]["content"], bytes)
      and t["pageImages"][0]["fileId"] == tr1["pages"][0]["fileId"])
only = wa.run_evaluation(tr2, None, meta={"jobId": job, "attempt": 2}, only_items=[0])["results"]
check("3h. 실패 문항만 다시(only_items, attempt 2)", len(only) == 1 and only[0]["itemIndex"] == 0 and only[0]["attemptNo"] == 2)
bad = copy.deepcopy(r["evaluation"])
bad["evaluation"].update({"score": 0, "grade": "A", "gradeCapped": True, "normalizedScore": 0})
bad2 = copy.deepcopy(r["evaluation"])
bad2["evaluation"]["criteria"][0].update({"score": 0, "level": "미충족"})
fails = 0
for x in (bad, bad2):
    try:
        wa.check_contract("evaluation", x)
    except wa.ContractViolation:
        fails += 1
check("3i. 자체 검사: 상한인데 0점·A, 항목 합≠총점 → 거부 (009 v2와 같은 규칙)", fails == 2)
check("3c. 학생이 답했으니 '최종 풀이 확인 필요' 사유 없음", not any("최종 풀이" in x for x in e["reviewReasons"]))
again = wa.run_evaluation(tr2, None, meta={"jobId": job})["results"][0]["evaluation"]["evaluationId"]
other = wa.run_evaluation(tr2, None, meta={"jobId": job, "attempt": 2})["results"][0]["evaluation"]["evaluationId"]
check("3d. 같은 작업·시도 = 같은 평가 ID, 다시 시도 = 다른 ID", again == r["evaluation"]["evaluationId"] and other != again)
check("3e. raw_output(03) 함께 돌려줌", isinstance(r["rawOutput"], dict) and "criteria" in r["rawOutput"])

# 4 ---------------------------------------------------------------------------
calls = []
base = client_with()
orig = base.ask_json
def counting(name, *a, **k):
    calls.append(name)
    return orig(name, *a, **k)
base.ask_json = counting
pdf_file = {"fileId": str(uuid.uuid4()), "mimeType": "application/pdf", "content": pdf(9), "pages": [1, 2, 3, 5, 6, 8, 9]}
photo = img_file()
t4 = wa.run_transcription([pdf_file, photo], ids(), base)
tr4 = t4.get("transcription") or {}
pages = tr4.get("pages", [])
check("4. PDF 7쪽 + 사진 1장 = 8쪽 · 전사 2번(5+3)", t4["ok"] and len(pages) == 8 and calls.count("transcription") == 2, (t4.get("failure"), calls))
check("4b. pageInFile = 고른 PDF 쪽 번호 · 사진은 1", [p["pageInFile"] for p in pages] == [1, 2, 3, 5, 6, 8, 9, 1]
      and pages[-1]["fileId"] == photo["fileId"] and pages[-1]["mimeType"] == "image/jpeg")
blk = [b for it in tr4["items"] for b in it["printedBlocks"] + it["studentBlocks"]]
check("4c. 두 번째 묶음 블록이 실제 쪽(6쪽~)으로 바뀜", any(b["page"] >= 6 and b["blockId"].startswith(f"p{b['page']}-") for b in blk))

# 5 ---------------------------------------------------------------------------
too_many = wa.run_transcription([{"fileId": str(uuid.uuid4()), "mimeType": "application/pdf", "content": pdf(21), "pages": None}], ids())
broken = wa.run_transcription([{"fileId": str(uuid.uuid4()), "mimeType": "application/pdf", "content": b"%PDF-1.4 broken", "pages": None}], ids())
heic = wa.run_transcription([{"fileId": str(uuid.uuid4()), "mimeType": "image/heic", "content": b"x", "pages": None}], ids())
bad_img = wa.run_transcription([img_file(b"not an image")], ids())
codes = [(x["failure"]["status"], x["failure"]["error"]["errorCode"]) for x in (too_many, broken, heic, bad_img) if not x["ok"]]
check("5. 21쪽·깨진 PDF·HEIC·깨진 사진 → REJECTED UNREADABLE", codes == [("REJECTED", "UNREADABLE")] * 4, codes)

# 6 ---------------------------------------------------------------------------
m = ids()
f1 = wa.run_transcription([img_file()], m, client_with(transcription="FAIL"))
f2 = wa.run_transcription([img_file()], m, client_with(transcription="BAD"))
check("6. 전사 API 오류 → FAILED PROVIDER_ERROR (evaluationId 유지)", not f1["ok"] and f1["failure"]["status"] == "FAILED"
      and f1["failure"]["error"]["errorCode"] == "PROVIDER_ERROR" and f1["failure"]["evaluationId"] == m["evaluationId"])
check("6b. 전사 형식 오류 → FAILED LLM_OUTPUT_INVALID", not f2["ok"] and f2["failure"]["error"]["errorCode"] == "LLM_OUTPUT_INVALID")
e1 = wa.run_evaluation(tr2, None, client=client_with(evaluation="FAIL"))["results"][0]
e2 = wa.run_evaluation(tr2, None, client=client_with(evaluation="BAD"))["results"][0]
check("6c. 평가 API 오류 → 문항 FAILED PROVIDER_ERROR", e1["status"] == "FAILED" and e1["evaluation"]["error"]["errorCode"] == "PROVIDER_ERROR"
      and e1["rawOutput"] is None)
check("6d. 평가 형식 오류 → 문항 FAILED LLM_OUTPUT_INVALID", e2["status"] == "FAILED" and e2["evaluation"]["error"]["errorCode"] == "LLM_OUTPUT_INVALID")

# 7 ---------------------------------------------------------------------------
blank = pl.mock_responder("transcription")
for it in blank["items"]:
    it["student_blocks"] = []
f3 = wa.run_transcription([img_file()], ids(), client_with(transcription=blank))
check("7. 학생 글씨 없음 → REJECTED NO_HANDWRITING", not f3["ok"] and f3["failure"]["error"]["errorCode"] == "NO_HANDWRITING")

# 7b (결정 D4) -----------------------------------------------------------------
allA = pl.mock_responder("evaluation")
for cr in allA["criteria"]:
    cr["level"] = "미충족" if cr["criterion_id"] == "FINAL_ANSWER" else "충족"
cl = client_with(evaluation=allA)
with_key = wa.run_evaluation(tr2, {"1": "5"}, client=cl)["results"][0]["evaluation"]["evaluation"]
no_key = wa.run_evaluation(tr2, None, client=cl)["results"][0]["evaluation"]["evaluation"]
check("7b. D4 정답 있음: 최종 답 오답이면 A→B 상한", with_key["grade"] == "B" and with_key["gradeCapped"] and "FINAL_ANSWER_CAP" in with_key["appliedRules"])
check("7c. D4 정답 없음(10/28 재결정): AI 판정 오답이면 A→B 상한 · NO_ANSWER_KEY · 확인 필요",
      no_key["grade"] == "B" and no_key["gradeCapped"] and no_key["score"] == 4
      and "NO_ANSWER_KEY" in no_key["appliedRules"] and "FINAL_ANSWER_CAP" in no_key["appliedRules"]
      and no_key["resultStatus"] == "NEEDS_REVIEW" and any("정답 미입력" in r for r in no_key["reviewReasons"]))
check("7c-2. 정답 있음: 상한은 확인 필요를 붙이지 않음", with_key["resultStatus"] == "VALID")

# 7g (11/13 1,000건 검증) -------------------------------------------------------
# 모델이 프롬프트대로 낸 '채점 불가' 출력(배열 비움·null)이 스키마에 막혀 FAILED(LLM_OUTPUT_INVALID)가 되던 문제
unread = {"gradable": False, "reject_code": "UNREADABLE", "solved_steps": None, "student_final_answer": None,
          "main_concept_code": None, "element_checks": [], "method_scope": None, "answer_only": False, "criteria": [],
          "errors": [], "concepts": [], "feedback": {"strengths": [], "error_causes": [], "concepts": [], "next_questions": []},
          "feedback_summary": {"strength": "", "improvement": "", "next_action": ""}, "uncertainty": []}
r7d = wa.run_evaluation(tr2, None, client=client_with(evaluation=unread))["results"][0]
check("7g. 채점 불가 출력 → FAILED가 아니라 REJECTED UNREADABLE (다시 찍기 안내)",
      r7d["status"] == "REJECTED" and r7d["evaluation"]["error"]["errorCode"] == "UNREADABLE", r7d["status"])
half = dict(unread, gradable=True, reject_code=None)
r7e = wa.run_evaluation(tr2, None, client=client_with(evaluation=half))["results"][0]
check("7h. 채점 가능인데 평가 요소가 비면 여전히 형식 오류 (조건은 그대로)", r7e["status"] == "FAILED", r7e["status"])
import ai_client as _ac
_s = _ac.to_strict_schema(json.loads(pl.EVAL_SCHEMA.read_text(encoding="utf-8")), require_all=True)
def _opt(o):
    n = 0
    if isinstance(o, dict):
        if "properties" in o:
            n += len(set(o["properties"]) - set(o.get("required", [])))
        n += sum(_opt(v) for v in o.values())
    elif isinstance(o, list):
        n += sum(_opt(v) for v in o)
    return n
_s0 = _ac.to_strict_schema(json.loads(pl.EVAL_SCHEMA.read_text(encoding="utf-8")))
check("7i. 구조화 출력용 채점 스키마: 선택 키 0개 (공식 한도 24개, 문법 크기 줄이기) · 조건부 규칙은 보내지 않음",
      _opt(_s) == 0 and "if" not in _s and _opt(_s0) > 0, f"선택 키 {_opt(_s0)} → {_opt(_s)}")
uncA = json.loads(json.dumps(allA))
bid = next(b for c in uncA["criteria"] for b in c.get("evidence_block_ids", []))
for cr in uncA["criteria"]:
    if cr["criterion_id"] == "FINAL_ANSWER":
        cr["evidence_block_ids"] = [bid]
uncA["uncertainty"] = [{"block_ids": [bid], "note": "숫자 판독 불확실"}]
unc_ev = wa.run_evaluation(tr2, None, client=client_with(evaluation=uncA))["results"][0]["evaluation"]["evaluation"]
check("7d. 정답 없음 + 최종 답 판독 불확실: 상한 보류(A) · 확인 필요", unc_ev["grade"] == "A" and not unc_ev["gradeCapped"]
      and "FINAL_ANSWER_CAP" not in unc_ev["appliedRules"] and unc_ev["resultStatus"] == "NEEDS_REVIEW")

# 8 ---------------------------------------------------------------------------
fx = pl._fixed("MATH-2022-PROB-STAT")
u = pl.build_eval_user({"items": []}, None, "PROBLEM_SOLVING", "MATH-2022-PROB-STAT")
check("8. 확률과 통계 → 그 과정 개념 목록·평가 요소표·단원 이름", "MATH-2022-PROB-STAT-" in fx["system"] and "MATH-2022-CAL1-" not in fx["system"]
      and pl.NO_ELEMENTS not in fx["system"] and "MATH-2022-PROB-STAT-001" in fx["system"].split("{{evaluation_elements}}")[-1]
      and "확률과 통계 · 통계" in u and "미적분Ⅰ" not in fx["system"])
rows = pl.element_rows()
codes = [r["개념코드"] for r in csv.DictReader(open(pl.CONCEPTS, encoding="utf-8-sig"))]
check("8e. 전 과목 평가 요소표: 120개 개념 모두 · 개념사전 순서 · 중복 없음",
      [r["concept_code"] for r in rows] == codes and len(codes) == 120)
cal = pl._fixed("MATH-2022-CAL1")
check("8b. 미적분Ⅰ → 요소표 있음", "MATH-2022-CAL1-DIFF-006" in cal["system"] and pl.NO_ELEMENTS not in cal["system"])
anyc = pl._fixed(None)
nounit = wa.run_evaluation(tr2, {"1": "5"})["results"][0]["evaluation"]["evaluation"]
check("8d. 단원 없음 → 미적분Ⅰ로 가정하지 않음(전체 개념 목록) · UNIT_NOT_SPECIFIED", "MATH-2022-CM1-POLY-001" in anyc["system"]
      and "MATH-2022-CAL1-DIFF-006" in anyc["system"] and "과정 미지정" in anyc["system"] and "UNIT_NOT_SPECIFIED" in nounit["appliedRules"]
      and "UNIT_NOT_SPECIFIED" not in e["appliedRules"])
try:
    pl._fixed("SCIENCE-1")
    check("8c. 모르는 단원 코드 거부", False)
except ValueError:
    check("8c. 모르는 단원 코드 거부", True)

# 9 ---------------------------------------------------------------------------
os.environ["AI_EVAL_PROMPT"] = "0.5"
pl5 = importlib.reload(pl)
s5 = pl5._fixed("MATH-2022-CAL1")["system"]
check("9. 프롬프트 v0.5 자리표시자 모두 채움 · 새 규칙 들어감", "{{" not in s5 and "직접 적혀 있을 때만" in s5 and "answer_key와 같은 값인지만" in s5
      and pl5.EVAL_PROMPT.name == "prompt_eval_v0.5.md")
os.environ.pop("AI_EVAL_PROMPT")
importlib.reload(pl)

# 10 --------------------------------------------------------------------------
srv = os.environ.get("SERVER_REPO")
if srv:
    sys.path.insert(0, str(Path(srv).resolve()))
    import prototype_contracts as pc
    from jsonschema import Draft202012Validator, FormatChecker
    mine = {k: wa.SCHEMA_DIR / v for k, v in wa.SCHEMAS.items()}

    def my_validator(kind):                     # 서버 검사 함수를 그대로 쓰되 스키마만 새 계약(ai_20261027)으로
        return Draft202012Validator(json.loads(mine[kind].read_text(encoding="utf-8")), format_checker=FormatChecker())
    w4 = pc.validator
    pc.validator = my_validator
    ok = True
    try:
        for kind, payload in [("transcription", tr1), ("transcription", tr2), ("transcription", tr4), ("evaluation", r["evaluation"]),
                              ("llm", r["rawOutput"]), ("evaluation", f1["failure"]), ("evaluation", e2["evaluation"])]:
            pc.validate(kind, payload)
    except Exception as ex:
        ok = False
        print("   ", ex)
    check("10. 서버 validate 규칙 + 새 계약 스키마로 01·02·03 통과", ok)
    pc.validator = w4
    try:
        pc.validate("evaluation", r["evaluation"])
        old = "통과(?)"
    except Exception as ex:
        old = f"거부 — {ex}"
    print(f"   참고: 지금 서버 W4 스키마로는 {old}  → 서버 S2(계약 교체) 필요")
else:
    print("건너뜀 10. 서버 검사 (SERVER_REPO 환경 변수 없음)")

print(f"\n결과: {len(PASS)}/{len(PASS) + len(FAIL)}")
sys.exit(1 if FAIL else 0)
