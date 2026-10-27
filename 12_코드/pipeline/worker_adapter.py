"""서버 워커가 import 해서 부르는 AI 채점 어댑터 (11/5 서버·앱 연동용)

연동 문서: study-stronger-integration README (§1 목표 구조, §4 A1·A2·A5)

서버 워커 흐름 (승준 님 S6)과 이 파일의 함수
  ① 작업(processing_jobs) 가져오기
  ② 제출 파일 바이트 읽기 ─────────────▶ load_pages(files)            PDF는 쪽마다 JPEG, 사진은 그대로 + pages 목록
  ③ 전사 ─────────────────────────────▶ run_transcription(...)        01 payload (version 1, OCR) 또는 02 실패 payload
  ④ save_transcription(01)
  ⑤ needsStudentCheck면 stage=WAITING_CONFIRM 으로 멈춤
     학생 확인(POST …/transcription/confirm) ─▶ apply_confirmation(...)  01 payload (version+1, USER_EDIT, confirmed)
     save_transcription(새 버전) → 작업 재개
  ⑥ 평가 ─────────────────────────────▶ run_evaluation(...)           문항별 [02 payload + 03 raw_output]
  ⑦ 문항마다 save_evaluation(02, raw_output=03)  ← 실패 문항은 save_evaluation_failure(02)

원칙
  - ID는 서버가 준다(submissionId, transcriptionId, fileId). 어댑터는 서버 ID를 그대로 쓴다.
  - 결과는 모두 계약 스키마(03_JSON_Schema, $id …ai_20261027)를 통과한다. check_contract()로 서버와 같은 규칙을 미리 검사한다.
  - DB에는 손대지 않는다. 키는 환경 변수 ANTHROPIC_API_KEY (서버 .env). 키 없이 시험: AI_MOCK=1
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

import pipeline as pl
from ai_client import AICallFailed, AIOutputInvalid

CONTRACT_VERSION = "AI_20261027"          # DB evaluation_results.contract_version (009 마이그레이션)
SCHEMA_DIR = pl.ROOT / "03_JSON_Schema"
SCHEMAS = {"transcription": "01_transcription.schema.json", "evaluation": "02_evaluation_result.schema.json",
           "llm": "03_llm_eval_output.schema.json"}
IMAGE_TYPES = {"image/jpeg", "image/png"}
_NS = uuid.UUID("6f1c3a52-1d0b-4c55-9d3e-0a7b2f9c1e11")   # 평가 ID를 작업·문항에서 정해진 값으로 만들 때 (같은 시도 = 같은 ID)


class ContractViolation(ValueError):
    """어댑터가 만든 결과가 계약을 어김 — 코드 버그. 서버에 저장하지 말고 작업을 FAILED로."""


# ---------------------------------------------------------------------------
# 계약 검사 (서버 prototype_contracts.validate 와 같은 규칙 + 스키마)
# ---------------------------------------------------------------------------
_VALIDATORS: dict = {}


def check_contract(kind: str, payload: dict) -> None:
    if kind not in _VALIDATORS:                  # 서버와 같이 형식(uuid·date-time)까지 검사
        from jsonschema import Draft202012Validator, FormatChecker
        schema = json.loads((SCHEMA_DIR / SCHEMAS[kind]).read_text(encoding="utf-8"))
        _VALIDATORS[kind] = Draft202012Validator(schema, format_checker=FormatChecker())
    errs = sorted(_VALIDATORS[kind].iter_errors(payload), key=lambda e: str(list(e.path)))
    if errs:
        raise ContractViolation(f"{kind}: {'.'.join(map(str, errs[0].path)) or '$'} {errs[0].message[:150]}")
    if kind == "transcription":
        pages = payload["pages"]
        nums = [p["page"] for p in pages]
        if nums != list(range(1, len(pages) + 1)):
            raise ContractViolation("pages must be consecutive from 1")
        if len({(p["fileId"], p["pageInFile"]) for p in pages}) != len(pages):
            raise ContractViolation("duplicate source page")
        ids, low = [], 0
        for it in payload["items"]:
            for group in ("printedBlocks", "studentBlocks"):
                for b in it[group]:
                    ids.append(b["blockId"])
                    if b["page"] not in nums or int(b["blockId"].split("-")[0][1:]) != b["page"]:
                        raise ContractViolation(f"block/page mismatch: {b['blockId']}")
                    low += int(b.get("lowConfidence", False))
        if len(ids) != len(set(ids)):
            raise ContractViolation("duplicate blockId")
        if payload.get("lowConfidenceCount", low) != low:
            raise ContractViolation("lowConfidenceCount mismatch")
    if kind == "evaluation":
        ev = payload.get("evaluation")
        if payload["status"] == "COMPLETED" and (not ev or "completedAt" not in payload):
            raise ContractViolation("completed result requires evaluation and time")
        if payload["status"] in ("REJECTED", "FAILED") and (ev is not None or not payload.get("error")):
            raise ContractViolation("failure requires error and null evaluation")
        if ev:
            ids = [c["criterionId"] for c in ev["criteria"]]
            if len(ids) != len(set(ids)):
                raise ContractViolation("duplicate criterionId")
            if len({c["conceptId"] for c in ev["weakConcepts"]}) != len(ev["weakConcepts"]):
                raise ContractViolation("duplicate weak concept")
            if ev["scoreScale"] == "LEVEL_3":           # 009 DB 제약과 같은 규칙
                if not (0 <= ev["score"] <= 4 and ev["score"] == int(ev["score"])):
                    raise ContractViolation("LEVEL_3 score must be integer 0..4")
                if any(not 0 <= c["score"] <= 2 for c in ev["criteria"]):
                    raise ContractViolation("LEVEL_3 criterion score must be 0..2")
                if round(ev["score"] / 4, 4) != round(ev["normalizedScore"], 4):
                    raise ContractViolation("normalizedScore must be score/4")
                want = "A" if ev["score"] == 4 else "B" if ev["score"] >= 2 else "C"
                if not ev.get("gradeCapped") and ev["grade"] != want:
                    raise ContractViolation("grade does not match score")
    if kind == "llm" and payload is None:
        raise ContractViolation("llm raw output missing")


# ---------------------------------------------------------------------------
# ② 제출 파일 → 쪽 이미지
# ---------------------------------------------------------------------------
def load_pages(files: list[dict]) -> tuple[list[bytes], list[dict]]:
    """files: 서버 submission_files 순서대로
         [{"fileId": uuid, "mimeType": "application/pdf"|"image/jpeg"|"image/png", "content": bytes,
           "pages": [1, 2, 5] 또는 None(전체·사진)}]
    → (쪽 이미지 bytes 목록, 01 pages 목록[{page, fileId, pageInFile, mimeType}]). 전체 최대 20쪽."""
    import preprocess as pp
    images, manifest = [], []
    for f in files:
        mime = f["mimeType"]
        if mime == "application/pdf":
            nums = f.get("pages")
            if not nums:
                import pymupdf
                with pymupdf.open(stream=bytes(f["content"]), filetype="pdf") as d:
                    nums = list(range(1, d.page_count + 1))
            imgs = pp.pdf_to_images(f["content"], nums)
            for n, img in zip(nums, imgs):
                images.append(img)
                manifest.append({"page": len(manifest) + 1, "fileId": f["fileId"], "pageInFile": n, "mimeType": mime})
        elif mime in IMAGE_TYPES:
            images.append(bytes(f["content"]))
            manifest.append({"page": len(manifest) + 1, "fileId": f["fileId"], "pageInFile": 1, "mimeType": mime})
        else:
            raise ValueError(f"지원하지 않는 파일 형식: {mime}")
    if not images:
        raise ValueError("제출 파일이 없습니다")
    if len(images) > 20:
        raise ValueError(f"전체 {len(images)}쪽 — 최대 20쪽입니다")
    return images, manifest


# ---------------------------------------------------------------------------
# ③ 전사
# ---------------------------------------------------------------------------
def _fail(meta, status, code, message):
    out = pl.failure_result(meta, status, code, message)
    check_contract("evaluation", out)
    return {"ok": False, "failure": out}


def run_transcription(files: list[dict], meta: dict, client=None) -> dict:
    """meta: {"submissionId", "transcriptionId", "evaluationId"(실패 결과용, 선택)}
    성공: {"ok": True, "transcription": 01(v1, OCR), "needsStudentCheck": bool, "retakeRecommended": bool, "usage", "seconds"}
    실패: {"ok": False, "failure": 02 실패 payload}  → save_evaluation_failure
      REJECTED UNREADABLE     파일을 못 읽음 / 사진이 흐려 거의 못 읽음 (다시 제출)
      REJECTED NO_HANDWRITING 학생이 쓴 내용이 없음
      FAILED LLM_OUTPUT_INVALID 전사 출력이 2회 연속 형식 오류 (다시 시도 가능)
      FAILED PROVIDER_ERROR   API 오류·시간 초과 (다시 시도 가능)"""
    client = client or pl.make_client()
    t0 = time.time()
    try:
        images, manifest = load_pages(files)
    except Exception as ex:                       # 깨진 PDF·이미지, 형식 오류, 쪽 수 초과
        return _fail(meta, "REJECTED", "UNREADABLE", f"파일을 읽을 수 없습니다: {ex}")
    try:
        st = pl.transcribe_stage(images, client, {"submissionId": meta["submissionId"], "transcriptionId": meta["transcriptionId"],
                                                  "pages": manifest, "version": 1, "sourceKind": "OCR"})
    except ValueError as ex:                      # 사진 디코딩 실패·10MB 초과
        return _fail(meta, "REJECTED", "UNREADABLE", str(ex))
    except AIOutputInvalid as ex:
        return _fail(meta, "FAILED", "LLM_OUTPUT_INVALID", f"전사 출력 형식 오류: {ex}")
    except AICallFailed as ex:
        return _fail(meta, "FAILED", "PROVIDER_ERROR", str(ex))

    student = [b for it in st["transcription"]["items"] for b in it["student_blocks"]]
    if not student:
        return _fail(meta, "REJECTED", "NO_HANDWRITING", "학생이 쓴 풀이를 찾지 못했습니다")
    if st["retakeRecommended"] and all(b.get("low_confidence") for b in student):
        return _fail(meta, "REJECTED", "UNREADABLE", "사진이 흐리거나 작아서 읽을 수 없습니다. 다시 찍어 주세요")
    api = st["transcriptionApi"]
    check_contract("transcription", api)
    return {"ok": True, "transcription": api, "needsStudentCheck": pl.needs_student_check(api),
            "retakeRecommended": st["retakeRecommended"], "usage": st["usage"], "seconds": round(time.time() - t0, 1)}


# ---------------------------------------------------------------------------
# ⑤ 학생 확인 반영
# ---------------------------------------------------------------------------
def apply_confirmation(transcription: dict, edits: list[dict] | None = None, answers: list[dict] | None = None) -> dict:
    """transcription: 서버에 저장된 01 (최신 버전)
    edits:   [{"blockId": "p1-b4", "lineIndex": 0 또는 None, "content": "고친 내용"}]   (「고칠게요」)
    answers: [{"itemLabel": "1", "finalAnswer": "5"}]                               (최종 답 질문 ASK에 대한 답)
    → 01 새 버전 (version+1, sourceKind USER_EDIT, confirmed=true). checkItems는 비우고(학생이 확인함),
      답한 문항은 finalSelection.decision=CONFIRMED."""
    import final_select as fs
    tr = pl.apply_student_edits(pl.from_api_transcription(transcription), edits or [])
    sels = fs.select(tr)
    by_label = {a["itemLabel"]: a["finalAnswer"] for a in answers or []}
    labels = {s["item_label"] for s in sels}
    unknown = set(by_label) - labels
    if unknown:
        raise ValueError(f"없는 문항 번호: {sorted(unknown)}")
    for s in sels:
        if s["item_label"] in by_label:
            s["decision"], s["final_answer"] = "CONFIRMED", by_label[s["item_label"]]
    meta = {"submissionId": transcription["submissionId"], "transcriptionId": transcription["transcriptionId"],
            "pages": transcription["pages"], "version": transcription["version"] + 1, "sourceKind": "USER_EDIT", "confirmed": True}
    api = pl.to_api_transcription(tr, [], sels, meta)
    check_contract("transcription", api)
    return api


# ---------------------------------------------------------------------------
# ⑥ 평가
# ---------------------------------------------------------------------------
def _answer_map(answer_keys):
    if not answer_keys:
        return None
    if isinstance(answer_keys, (str, dict)):
        return answer_keys
    return {a["itemLabel"]: a["answer"] for a in answer_keys}


def run_evaluation(transcription: dict, answer_keys=None, sub_type: str = "PROBLEM_SOLVING", unit_code: str | None = None,
                   meta: dict | None = None, client=None) -> dict:
    """transcription: 서버에 저장된 01 (확인했으면 확인한 버전)
    answer_keys: [{"itemLabel": "1", "answer": "5"}] / {"1": "5"} / "5" / None (결정 D4)
    unit_code: 세션 단원 코드 (MATH-2022-CAL1 또는 MATH-2022-CAL1-DIFF, 결정 D9)
    meta: {"jobId": 작업 ID(선택), "attempt": 시도 번호(선택, 기본 1)}
    → {"results": [{"itemLabel", "status", "evaluation": 02, "rawOutput": 03 또는 None}], "usage", "seconds"}
      status COMPLETED → save_evaluation(evaluation, raw_output=rawOutput) / 그 밖 → save_evaluation_failure(evaluation)"""
    meta = meta or {}
    client = client or pl.make_client()
    tr = pl.from_api_transcription(transcription)
    confirmed = {s["itemLabel"]: s["finalAnswer"] for s in transcription.get("finalSelection", []) if s.get("decision") == "CONFIRMED"}
    still_ask = any(s.get("decision") == "ASK" for s in transcription.get("finalSelection", []))
    labels = [it.get("item_label") for it in tr["items"]]
    eids = None
    if meta.get("jobId"):
        eids = {lb: str(uuid.uuid5(_NS, f"{meta['jobId']}:{meta.get('attempt', 1)}:{lb}")) for lb in labels}
    st = pl.evaluate_stage(tr, _answer_map(answer_keys), sub_type, student_confirmed=not still_ask,
                           final_answers=confirmed or None, client=client, unit_code=unit_code,
                           meta={"submissionId": transcription["submissionId"], "transcriptionId": transcription["transcriptionId"],
                                 "transcriptionVersion": transcription["version"], "evaluationIds": eids})
    out = []
    for e in st["evaluations"]:
        r = e["result"]
        check_contract("evaluation", r)
        if r["status"] == "COMPLETED":
            check_contract("llm", e["rawOutput"])
        out.append({"itemLabel": e["itemLabel"], "status": r["status"], "evaluation": r, "rawOutput": e.get("rawOutput")})
    return {"results": out, "usage": st["usage"], "seconds": st["seconds"], "contractVersion": CONTRACT_VERSION}


if __name__ == "__main__":                       # AI_MOCK=1 python3 worker_adapter.py 사진.jpg
    import sys
    paths = sys.argv[1:]
    files = [{"fileId": str(uuid.uuid4()), "mimeType": "application/pdf" if p.lower().endswith(".pdf") else "image/jpeg",
              "content": Path(p).read_bytes(), "pages": None} for p in paths]
    t = run_transcription(files, {"submissionId": str(uuid.uuid4()), "transcriptionId": str(uuid.uuid4())})
    print(json.dumps({k: v for k, v in t.items() if k != "transcription"}, ensure_ascii=False, indent=1))
    if t["ok"]:
        ev = run_evaluation(t["transcription"], None, meta={"jobId": str(uuid.uuid4())})
        for r in ev["results"]:
            e = r["evaluation"].get("evaluation") or {}
            print(r["itemLabel"], r["status"], e.get("grade"), e.get("score"), (r["evaluation"].get("error") or {}).get("errorCode"))
