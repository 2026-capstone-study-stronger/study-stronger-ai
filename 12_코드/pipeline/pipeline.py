"""AI 채점 흐름 한 번에 — 서버(FastAPI)가 불러 쓰는 함수 모음 (10/27 프로토타입)

피그마 10/25 검토안 화면 순서와 같다.

  ① 산출물 제출  ─▶ transcribe_stage(사진들)
                     품질 검사 → 여백 자르기 → AI 전사 → 수식 연결 검사 → 최종 풀이 판단
                     돌려줌: 전사(01 스키마 모양), checkItems(확인할 줄 ≤3), finalSelection(ASK면 질문)
  ② 읽은 내용 확인·수정 ─▶ apply_student_edits(전사, 학생이 고친 줄들)
  ③ 평가 결과·상세 피드백 ─▶ evaluate_stage(확인된 전사, 정답, 유형, 학생 확인 여부)
                     최종 풀이 표시 → AI 평가(문항별) → 서버 등급 계산(llm_to_api) → 02 스키마 결과
  (한 번에)        grade_submission(사진들) = ① + ③ (확인 단계 없이, 데모·시험용)

화면 ↔ 결과 필드
  (evaluations[i] = {itemLabel, result(02 스키마), rawOutput(모델 출력)} — 아래 evaluation은 result.evaluation)
  평가 결과    잘한 점 / 보완할 점 / 다음에 할 일 = evaluation.feedbackSummary.strength / improvement(없으면 카드 숨김) / nextAction
  상세 피드백  evaluation.errors[] (description, evidenceBlockIds → 블록의 page·bbox로 '위치') + feedbackDetail
  개념 노트    같은 feedbackSummary (improvement는 null일 수 있음)
  등급·EXP     evaluation.grade · normalizedScore — 화면 표시 여부는 팀 결정, EXP 계산은 서버(승준) 몫

AI 호출: ANTHROPIC_API_KEY (환경 변수). 키가 없으면 AI_MOCK=1 로 가짜 모드 (예시 응답).

명령줄 데모:
  python3 12_코드/pipeline/pipeline.py 사진.jpg [사진2.jpg] --answer 5 [--type CONCEPT_NOTE] [--mock] [--out 결과.json]
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
ROOT = CODE.parent
for p in (HERE, CODE / "line_check", CODE / "final_select", ROOT / "03_JSON_Schema", CODE / "preprocess"):
    sys.path.insert(0, str(p))

from ai_client import AIClient, AIOutputInvalid, AICallFailed, make_validator  # noqa: E402
from llm_to_api import convert, load_decisions, load_names  # noqa: E402

EVAL_PROMPT = ROOT / "02_프롬프트" / "prompt_eval_v0.4.md"
EVAL_SCHEMA = ROOT / "03_JSON_Schema" / "03_llm_eval_output.schema.json"
CONCEPTS = ROOT / "04_개념사전" / "highschool_math_2022.csv"
ELEMENTS = ROOT / "04_개념사전" / "평가요소표_미적분1_v0.json"
MOCK_DIR = HERE / "mock"
UNIT = "미적분Ⅰ"
MAX_CHECK_ITEMS = 3            # 피그마 「읽은 내용 확인」: 최대 3개


# ---------------------------------------------------------------------------
# 가짜 모드 응답
# ---------------------------------------------------------------------------
def mock_responder(kind):
    f = MOCK_DIR / ("transcription.json" if kind == "transcription" else "evaluation.json")
    return json.loads(f.read_text(encoding="utf-8"))


def make_client(mock=None, **kw):
    return AIClient(mock=mock, mock_responder=mock_responder, **kw)


# ---------------------------------------------------------------------------
# ① 전사 단계
# ---------------------------------------------------------------------------
def find_check_items(tr: dict) -> list[dict]:
    """「읽은 내용 확인」에 띄울 줄: 수식 연결 검사 의심 줄 먼저, 다음 전사 불확실 블록. 최대 3개."""
    import line_check as lc
    blocks = {b["block_id"]: b for it in tr["items"] for b in it["student_blocks"]}
    out, seen = [], set()
    try:
        _, pairs = lc.check_transcription("submission", tr)
    except Exception:                      # antlr4 없음 등 → 검사 생략 (채점은 계속)
        pairs = []
    for r in pairs:
        if r.status != "FLAG":
            continue
        # 한 블록에 하나만: 앞 줄을 잘못 읽으면 뒤 줄도 연달아 어긋나므로 첫 의심 줄만 보여 준다
        if r.b_block in seen or r.b_block not in blocks:
            continue
        seen.add(r.b_block)
        b = blocks[r.b_block]
        lines = b["content"].split("\n")
        idx = r.b_line - 1
        out.append({"checkId": f"c{len(out) + 1}", "blockId": r.b_block, "page": b.get("page", 1), "bbox": b.get("bbox"),
                    "aiReading": lines[idx] if 0 <= idx < len(lines) else b["content"], "lineIndex": idx,
                    "reason": "CALC_MISMATCH", "_note": f"{r.a} → {r.b}: {r.note}"})
    for bid, b in blocks.items():
        # 그림 설명·표시([그림: …], [보기 ④에 체크])는 학생이 고칠 '읽은 내용'이 아니므로 띄우지 않는다 (10/27 실측)
        if b["content"].lstrip().startswith("["):
            continue
        if b.get("low_confidence") and not any(c["blockId"] == bid for c in out):
            lines = [l for l in b["content"].split("\n")]
            idx = next((i for i, l in enumerate(lines) if "판독 불가" in l), None)   # 읽지 못한 줄이 있으면 그 줄만
            out.append({"checkId": f"c{len(out) + 1}", "blockId": bid, "page": b.get("page", 1), "bbox": b.get("bbox"),
                        "aiReading": lines[idx] if idx is not None else b["content"], "lineIndex": idx, "reason": "LOW_CONFIDENCE"})
    return out[:MAX_CHECK_ITEMS]


def to_api_transcription(tr, checks, selections, meta=None) -> dict:
    """내부 전사(snake_case) → 01 스키마 API 응답(camelCase)."""
    meta = meta or {}
    pages = sorted({b.get("page", 1) for it in tr["items"] for b in it["printed_blocks"] + it["student_blocks"]} or {1})
    file_ids = meta.get("fileIds") or [str(uuid.uuid4()) for _ in pages]
    api = {
        "submissionId": meta.get("submissionId") or str(uuid.uuid4()),
        "transcriptionId": meta.get("transcriptionId") or str(uuid.uuid4()),
        "transcriptionStatus": "COMPLETED", "version": meta.get("version", 1), "sourceKind": meta.get("sourceKind", "OCR"),
        "qualityFlags": tr.get("quality_flags", []),
        "pages": [{"page": p, "fileId": file_ids[min(i, len(file_ids) - 1)], "pageInFile": 1, "mimeType": "image/jpeg"}
                  for i, p in enumerate(pages)],
        "items": [{"itemLabel": it.get("item_label"),
                   "printedBlocks": [{"blockId": b["block_id"], "page": b.get("page", 1), "content": b["content"]} for b in it["printed_blocks"]],
                   "studentBlocks": [{k: v for k, v in {
                       "blockId": b["block_id"], "page": b.get("page", 1), "content": b["content"],
                       "lowConfidence": bool(b.get("low_confidence")), "edited": bool(b.get("edited")),
                       "role": b.get("role"), "roleEvidence": b.get("role_evidence"), "bbox": b.get("bbox")}.items() if v is not None}
                       for b in it["student_blocks"]]} for it in tr["items"]],
        "lowConfidenceCount": sum(1 for it in tr["items"] for b in it["student_blocks"] if b.get("low_confidence")),
        "confirmed": bool(meta.get("confirmed", False)),
        "checkItems": [{k: v for k, v in c.items() if not k.startswith("_")} for c in checks],
        "finalSelection": [{"itemLabel": s["item_label"], "decision": s["decision"], "finalAnswer": s["final_answer"],
                            "answerOnlyCorrection": s["answer_only_correction"], "confirmQuestion": s["confirm_question"]}
                           for s in selections],
        "error": None,
    }
    return api


def transcribe_stage(images, client=None, meta=None) -> dict:
    import final_select as fs
    from transcribe import transcribe
    client = client or make_client()
    t0 = time.time()
    tr, preps, info = transcribe(images, client)
    checks = find_check_items(tr)
    selections = fs.select(tr)
    return {
        "mode": client.mode,
        "transcription": tr,                                       # 내부용 (평가 단계 입력, DB raw 저장)
        "transcriptionApi": to_api_transcription(tr, checks, selections, meta),   # 화면용 (01 스키마)
        "checkItems": checks,
        "finalSelection": selections,
        "retakeRecommended": any(p["retake_recommended"] for p in preps),
        "preprocess": preps,
        "usage": info.get("usage", {}), "seconds": round(time.time() - t0, 1),
    }


# ---------------------------------------------------------------------------
# ② 학생 확인·수정 반영
# ---------------------------------------------------------------------------
def apply_student_edits(tr: dict, edits: list[dict]) -> dict:
    """edits: [{"blockId": "p1-b4", "lineIndex": 0 또는 None(블록 전체), "content": "학생이 고친 내용"}]
    「고칠게요」로 고친 줄을 전사에 반영. 고친 블록은 edited=true, low_confidence=false."""
    out = copy.deepcopy(tr)
    blocks = {b["block_id"]: b for it in out["items"] for b in it["student_blocks"]}
    for e in edits or []:
        b = blocks.get(e["blockId"])
        if b is None:
            raise ValueError(f"없는 블록: {e['blockId']}")
        if e.get("lineIndex") is None:
            b["content"] = e["content"]
        else:
            lines = b["content"].split("\n")
            if not 0 <= e["lineIndex"] < len(lines):
                raise ValueError(f"줄 번호가 범위를 벗어남: {e}")
            lines[e["lineIndex"]] = e["content"]
            b["content"] = "\n".join(lines)
        b["edited"], b["low_confidence"] = True, False
    return out


# ---------------------------------------------------------------------------
# ③ 평가 단계
# ---------------------------------------------------------------------------
_FIXED = {}


def _fixed():
    if not _FIXED:
        text = EVAL_PROMPT.read_text(encoding="utf-8")
        _FIXED["sys"] = text.split("## [System]", 1)[1].split("## [User]", 1)[0].strip()
        _FIXED["user"] = text.split("## [User]", 1)[1].strip()
        rows = [r for r in csv.DictReader(open(CONCEPTS, encoding="utf-8-sig")) if "-CAL1-" in r["개념코드"]]
        concepts = "\n".join(f"{r['개념코드']} | {r['개념명']}" for r in rows)
        el = json.loads(ELEMENTS.read_text(encoding="utf-8"))["rows"]
        elements = "\n".join(f"{r['concept_code']} | {r['concept_name']} | {' ｜ '.join(r['elements'])} | {r.get('allowed_omission', '—')} | "
                             f"{r.get('outside_method', '—')} | {r.get('common_error', '—')}" for r in el)
        _FIXED["system"] = _FIXED["sys"].replace("{{concept_list}}", concepts).replace("{{evaluation_elements}}", elements)
        _FIXED["names"] = load_names(CONCEPTS)
        _FIXED["validate"] = make_validator(EVAL_SCHEMA)
        _FIXED["schema"] = json.loads(EVAL_SCHEMA.read_text(encoding="utf-8"))
    return _FIXED


def build_eval_user(item_tr, answer_key, sub_type):
    f = _fixed()
    u = (f["user"].replace("{{type}}", sub_type).replace("{{unit_name}}", UNIT)
         .replace("{{answer_key}}", answer_key or "없음")
         .replace("{{transcription_json}}", json.dumps(item_tr, ensure_ascii=False, indent=1)))
    left = re.findall(r"\{\{\w+\}\}", u)
    if left:
        raise ValueError(f"채우지 못한 자리표시자 {left}")
    return u


def evaluate_stage(tr: dict, answer_key=None, sub_type="PROBLEM_SOLVING", student_confirmed=False,
                   final_answers=None, client=None, meta=None) -> dict:
    """확인된 전사 → 문항별 평가 결과(02 스키마).
    student_confirmed: 최종 풀이 질문(ASK)에 학생이 답했으면 True → '확인 필요' 사유를 붙이지 않음
    final_answers: {item_label: 학생이 확인한 최종 답} (선택)
    answer_key: 문자열(모든 문항 같음) 또는 {item_label: 정답}"""
    import final_select as fs
    client = client or make_client()
    f = _fixed()
    d = load_decisions()
    meta = meta or {}
    sels = fs.select(tr)
    ev_in = fs.to_eval_input(tr, sels)
    results, usage, t0 = [], {}, time.time()
    for it, sel in zip(ev_in["items"], sels):
        label = it.get("item_label")
        if final_answers and label in final_answers:
            it["final_answer"] = final_answers[label]
        needs_confirm = sel["decision"] == "ASK" and not student_confirmed
        it["needs_confirm"] = needs_confirm
        key = answer_key.get(label) if isinstance(answer_key, dict) else answer_key
        item_tr = {"quality_flags": ev_in.get("quality_flags", []), "items": [it]}
        try:
            o, info = client.ask_json("evaluation", f["system"], build_eval_user(item_tr, key, sub_type), f["validate"],
                                      max_tokens=8000, schema=f["schema"])
        except AIOutputInvalid as ex:
            for k, v in ex.usage.items():
                usage[k] = usage.get(k, 0) + v
            results.append({"itemLabel": label, "result": {"status": "FAILED", "evaluation": None,
                            "error": {"errorCode": "LLM_OUTPUT_INVALID", "message": str(ex)[:300]}}, "rawOutput": None,
                            "debugTries": ex.tries})        # 실패한 응답 원문(앞 2000자) — 원인 확인용
            continue
        for k, v in info.get("usage", {}).items():
            usage[k] = usage.get(k, 0) + v
        m = {"submissionId": meta.get("submissionId") or str(uuid.uuid4()), "evaluationId": str(uuid.uuid4()),
             "completedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "_tid": meta.get("transcriptionId") or str(uuid.uuid4()), "_model": client.model}
        api = convert(o, f["names"], m, d, needs_confirm)
        # result = 02 스키마 그대로 (화면용) · rawOutput = 모델 출력 (DB raw_output 저장용, 화면에는 안 씀)
        results.append({"itemLabel": label, "result": api, "rawOutput": o})
    return {"mode": client.mode, "evaluations": results, "usage": usage, "seconds": round(time.time() - t0, 1)}


def grade_submission(images, answer_key=None, sub_type="PROBLEM_SOLVING", client=None, meta=None) -> dict:
    """사진 → 전사 → (확인 없이) 평가. 데모·시험용."""
    client = client or make_client()
    st1 = transcribe_stage(images, client, meta)
    st2 = evaluate_stage(st1["transcription"], answer_key, sub_type, False, None, client,
                         {"submissionId": st1["transcriptionApi"]["submissionId"],
                          "transcriptionId": st1["transcriptionApi"]["transcriptionId"]})
    return {**st1, **{"evaluations": st2["evaluations"]},
            "usage": {"transcription": st1["usage"], "evaluation": st2["usage"]},
            "seconds": {"transcription": st1["seconds"], "evaluation": st2["seconds"]}}


# ---------------------------------------------------------------------------
# 명령줄 데모
# ---------------------------------------------------------------------------
def print_summary(r):
    print(f"\n=== 모드: {r['mode']} ===")
    print("품질:", r["transcription"]["quality_flags"] or "문제 없음", "· 다시 찍기 권장" if r["retakeRecommended"] else "")
    print("\n[읽은 내용]")
    for it in r["transcription"]["items"]:
        for b in it["printed_blocks"]:
            print(f"  (문제) {b['content'][:80]}")
        for b in it["student_blocks"]:
            tag = f" [{b.get('role')}]" if b.get("role") and b.get("role") != "ATTEMPT" else ""
            print(f"  {b['block_id']}{tag}: {b['content'].replace(chr(10), ' / ')[:100]}")
    print("\n[읽은 내용 확인] " + (f"{len(r['checkItems'])}곳" if r["checkItems"] else "없음"))
    for c in r["checkItems"]:
        print(f"  {c['blockId']} {c['reason']}: {c['aiReading']}  ({c.get('_note', '')})")
    for s in r["finalSelection"]:
        if s["decision"] == "ASK":
            print(f"  학생에게 질문: {s['confirm_question']}")
    for e in r["evaluations"]:
        ev = e["result"].get("evaluation")
        print(f"\n[평가 결과] 문항 {e.get('itemLabel')}")
        if not ev:
            print("  실패:", e["result"].get("error"))
            continue
        print(f"  등급 {ev['grade']} (합계 {ev['score']}/4, EXP용 {ev['normalizedScore']}) {ev['resultStatus']} {ev['appliedRules']}")
        if ev.get("reviewReasons"):
            print(f"  확인 필요 사유: {ev['reviewReasons']}")
        if ev.get("methodScope") and ev["methodScope"] != "IN_CURRICULUM":
            print(f"  방법 범위: {ev['methodScope']}")
        for c in ev["criteria"]:
            print(f"   - {c['label']}: {c['level']}")
        fsum = ev["feedbackSummary"]
        print(f"  잘한 점: {fsum['strength']}")
        if fsum.get("improvement"):
            print(f"  보완할 점: {fsum['improvement']}")
        print(f"  다음에 할 일: {fsum['nextAction']}")
        for er in ev["errors"]:
            print(f"   · 오류 {er['type']}: {er['description']} {er['evidenceBlockIds']}")
    print(f"\n시간(초): {r['seconds']}  토큰: {r['usage']}")


def main():
    ap = argparse.ArgumentParser(description="AI 채점 흐름 데모 (사진 → 전사 → 평가)")
    ap.add_argument("images", nargs="+")
    ap.add_argument("--answer", default=None, help="정답 (없으면 모델이 직접 풂)")
    ap.add_argument("--type", default="PROBLEM_SOLVING", choices=["PROBLEM_SOLVING", "CONCEPT_NOTE"])
    ap.add_argument("--mock", action="store_true", help="가짜 모드 (키 없이)")
    ap.add_argument("--out", default=None, help="결과 JSON 저장 위치")
    a = ap.parse_args()
    try:
        client = make_client(mock=True if a.mock else None)
        r = grade_submission(a.images, a.answer, a.type, client)
    except (AICallFailed, AIOutputInvalid, ValueError) as ex:
        sys.exit(f"[오류] {ex}")
    print_summary(r)
    if a.out:
        Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"결과 저장: {a.out}")


if __name__ == "__main__":
    main()
