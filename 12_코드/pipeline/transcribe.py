"""One image per request; serial image preparation overlaps bounded network I/O."""
from __future__ import annotations

import json
import hashlib
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
ROOT = CODE.parent
sys.path.insert(0, str(CODE / "preprocess"))
sys.path.insert(0, str(HERE))

from ai_client import AIOutputInvalid, image_block, make_validator  # noqa: E402
from page_quality import inspect_reading, local_errors, signature
from page_requests import AICallFailed, Options, Run, TransientCall, active, retry_delay

PROMPT = ROOT / "02_프롬프트" / f"prompt_transcription_v{os.environ.get('AI_TRANSCRIBE_PROMPT', '0.3')}.md"
SCHEMA = ROOT / "03_JSON_Schema" / "06_llm_transcription_output.schema.json"
MAX_IMAGES = 20                     # 서버 제출 한도: 전체 합계 20쪽 (11/5 연동)
MAX_BYTES = 10 * 1024 * 1024        # 파일당 10MB
RETAKE_FLAGS = {"BLURRY", "LOW_RES"}   # 다시 찍기 권장 (나머지는 경고만, 채점은 계속)


def _cv2():
    import cv2
    import numpy as np
    return cv2, np


def load_image(src):
    from io import BytesIO
    from PIL import Image
    cv2, np = _cv2()
    raw = isinstance(src, (bytes, bytearray))
    if (len(src) if raw else Path(src).stat().st_size) > MAX_BYTES:
        raise ValueError("사진 한 장이 10MB를 넘습니다")
    try:
        with Image.open(BytesIO(src) if raw else src) as header:
            if header.format not in ("JPEG", "PNG") or header.width * header.height > 24_000_000:
                raise ValueError("지원하지 않는 사진 형식 또는 픽셀 수")
    except (OSError, Image.DecompressionBombError) as ex:
        raise ValueError("사진을 읽을 수 없습니다") from ex
    if raw:
        img = cv2.imdecode(np.frombuffer(bytes(src), np.uint8), cv2.IMREAD_COLOR)
    else:
        img = cv2.imread(str(src))
    if img is None:
        raise ValueError("사진을 읽을 수 없습니다 (JPG/PNG만 지원)")
    return img


def prepare_image(src, *, detail=False) -> dict:
    """Trim only near-white margins. No binarisation, deskew or denoising of model pixels."""
    import preprocess as pp
    cv2, np = _cv2()
    img = load_image(src)
    h, w = img.shape[:2]
    q = pp.measure(img)
    flags = pp.quality_flags(q)
    # Inspect colour channels, not a binarised grayscale mask that can discard faint annotations.
    mask = cv2.inRange(img, (249, 249, 249), (255, 255, 255))
    ink = cv2.bitwise_not(mask)
    x, y, cw, ch = cv2.boundingRect(ink)
    x0, y0, x1, y1 = 0, 0, w, h
    if cw and not detail and "LOW_CONTRAST" not in flags:
        dx, dy = max(4, w//40), max(4, h//40)
        x0, y0, x1, y1 = max(0, x-dx), max(0, y-dy), min(w, x+cw+dx), min(h, y+ch+dy)
    crop = img[y0:y1, x0:x1]
    mv = pp.model_view(x1 - x0, y1 - y0)
    width, height = mv["w"], mv["h"]
    if detail:
        scale = min(1., 2400 / max(w, h), (3_000_000 / (w*h))**.5)
        width, height = max(1, int(w*scale)), max(1, int(h*scale))
    if crop.shape[:2] != (height, width):
        crop = cv2.resize(crop, (width, height), interpolation=cv2.INTER_AREA)
    # Lossless for sparse line art; photographic pages stay bounded JPEG.
    png = cv2.countNonZero(mask) > .55*w*h or detail
    ok, buf = cv2.imencode(".png" if png else ".jpg", crop,
                           [cv2.IMWRITE_PNG_COMPRESSION, 2] if png else [cv2.IMWRITE_JPEG_QUALITY, 95])
    if ok and png and buf.nbytes > 3_500_000:
        png = False
        ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise ValueError("사진 변환 실패")
    before = pp.model_view(w, h)["tokens"]
    return {"jpeg": buf.tobytes(), "media_type": "image/png" if png else "image/jpeg",
            "has_ink": bool(cw or np.ptp(img) > 3), "width": w, "height": h, "box": [int(x0), int(y0), int(x1), int(y1)],
            "quality_flags": flags, "retake_recommended": bool(set(flags) & RETAKE_FLAGS),
            "quality": {k: q[k] for k in ("sharpness", "background", "contrast", "char_height_px")},
            "tokens_before": before, "tokens_after": mv["tokens"]}


def to_original_bbox(bbox, prep):
    """자른 사진 기준 비율 bbox → 원본 사진 기준 비율."""
    if not bbox or len(bbox) != 4 or not (0 <= bbox[0] < bbox[2] <= 1 and 0 <= bbox[1] < bbox[3] <= 1):
        return None
    x0, y0, x1, y1 = prep["box"]
    cw, ch, W, H = x1 - x0, y1 - y0, prep["width"], prep["height"]
    out = [(x0 + bbox[0] * cw) / W, (y0 + bbox[1] * ch) / H, (x0 + bbox[2] * cw) / W, (y0 + bbox[3] * ch) / H]
    return [round(min(1.0, max(0.0, v)), 3) for v in out]


def load_system_prompt():
    text = PROMPT.read_text(encoding="utf-8")
    return text.split("## [System]", 1)[1].strip()


def _transcribe_chunk(preps, client, schema, validate) -> tuple[dict, dict]:
    """사진 최대 CHUNK장 → 전사 1회 (page·block_id는 이 묶음 안에서 1부터)."""
    content = []
    for i, p in enumerate(preps, 1):
        content.append({"type": "text", "text": f"{i}쪽"})
        content.append(image_block(p["jpeg"], p.get("media_type", "image/jpeg")))
    content.append({"type": "text", "text": f"위 사진 {len(preps)}장을 규칙대로 전사하고 JSON만 출력하세요."})
    # 사진 한 장 전사에 출력 약 5~6천 토큰 (10/27 실측) → 여유 있게 16000
    tr, info = client.ask_json("transcription", load_system_prompt(), content, validate, max_tokens=16000, schema=schema)
    for it in tr["items"]:
        for b in it["student_blocks"]:
            page = b.get("page", 1)
            if b.get("bbox") and 1 <= page <= len(preps):
                box = to_original_bbox(b["bbox"], preps[page - 1])
                if box is None:
                    del b["bbox"]
                else:
                    b["bbox"] = box
    return tr, info


def _renumber(tr, offset):
    """묶음 안 쪽 번호 → 실제 쪽 번호."""
    if not offset:
        return
    for it in tr["items"]:
        for b in it["printed_blocks"] + it["student_blocks"]:
            page = b.get("page", 1) + offset
            b["page"] = page
            b["block_id"] = re.sub(r"^p\d+-", f"p{page}-", b["block_id"])


def merge_chunks(parts: list[dict], manifest=None) -> dict:
    """Only link adjacent boundaries with evidence. Never match a label anywhere in the submission."""
    out = {"quality_flags": [], "items": []}
    for k, tr in enumerate(parts):
        for f in tr.get("quality_flags", []):
            if f not in out["quality_flags"]:
                out["quality_flags"].append(f)
        for j, it in enumerate(tr["items"]):
            label = it.get("item_label")
            target = None
            if k and j == 0 and parts[k-1]["items"] and out["items"]:
                last = out["items"][-1]
                consecutive = True
                if manifest:
                    a, b = manifest[k-1:k+1]
                    consecutive = (a["fileId"] == b["fileId"] and a["pageInFile"] + 1 == b["pageInFile"])
                    if a["mimeType"].startswith("image/") and b["mimeType"].startswith("image/"):
                        consecutive = bool(it.get("continues_previous"))
                same_heading = (label is not None and [p["content"] for p in it["printed_blocks"]]
                                == [p["content"] for p in last["printed_blocks"]])
                if (consecutive and (not it["printed_blocks"] or same_heading) and
                        ((label is not None and label == last.get("item_label"))
                         or (label is None and it.get("continues_previous")))):
                    target = last
            if target is None:
                out["items"].append(it)
            else:
                # An identical printed heading at the seam is not a second question.
                # All student blocks are retained, even if the student repeats a line.
                target["student_blocks"] += it["student_blocks"]
                if it.get("in_frame", "FULL") == "FULL":     # 다음 장으로 이어진 문항: 한쪽이라도 온전하면 온전한 문항
                    target["in_frame"], target["cut_reason"] = "FULL", None
    return out


def split_cut_off(tr: dict) -> dict:
    """사진 경계에 걸린 조각(in_frame=CUT_OFF, 규칙 12)과 학생 풀이가 없는 인쇄물 문항을 채점 대상(items)에서 빼 excluded_items로 옮긴다 (11/26).
    모든 문항이 CUT_OFF이면 아무것도 빼지 않는다 (채점할 문항이 하나도 없어지는 것보다 채점하고 확인 필요로 두는 편이 낫다).
    서버는 items만 채점하므로 서버 코드를 바꾸지 않아도 잘린 조각이 C를 받지 않는다."""
    def why(it):
        if it.get("in_frame") == "CUT_OFF":
            return "CUT_OFF"
        if not it["student_blocks"]:              # 인쇄된 글만 있고 학생이 쓴 것이 없음 (예: 사진 아래 '대표 기출 문제', 11/26 실측)
            return "NO_STUDENT_WORK"              # → 채점하면 REJECTED NO_HANDWRITING인데, 서버는 실패 문항이 하나라도 있으면 작업 전체를 실패 처리
        return None
    cut = [it for it in tr["items"] if why(it)]
    keep = [it for it in tr["items"] if not why(it)]
    tr.setdefault("excluded_items", [])
    if cut and keep:
        tr["items"] = keep
        tr["excluded_items"] += [{"item_label": it.get("item_label"), "reason": why(it),
                                  "note": it.get("cut_reason") or ("학생이 쓴 풀이가 없음" if why(it) == "NO_STUDENT_WORK" else ""),
                                  "pages": sorted({b.get("page", 1) for b in it["printed_blocks"] + it["student_blocks"]}) or [1],
                                  "student_block_count": len(it["student_blocks"])} for it in cut]
    for it in tr["items"]:
        it.setdefault("in_frame", "FULL")
    return tr


def _read_page(index, prep, original, client, schema, validate, run):
    started = time.monotonic()
    usage, calls, wait_s, provider_s = Counter(), 0, 0., 0.

    def call(view, review=False):
        nonlocal calls, provider_s
        run.remaining()
        token = active.set((run, run.options.review_model if review else None))
        t = time.monotonic()
        try:
            calls += 1
            reading, info = _transcribe_chunk([view], client, schema, validate)
            usage.update(info.get("usage", {}))
            run.remaining()
            return reading
        except AIOutputInvalid as ex:
            usage.update(ex.usage)
            raise
        finally:
            provider_s += time.monotonic() - t
            active.reset(token)

    for attempt in range(run.options.retries + 1):
        try:
            reading = call(prep)
            break
        except (AIOutputInvalid, TransientCall) as ex:
            if attempt == run.options.retries:
                raise
            if isinstance(ex, TransientCall):
                t = time.monotonic()
                run.wait(retry_delay(attempt, ex.retry_after))
                wait_s += time.monotonic() - t

    quality_start = time.monotonic()
    reasons, flagged = inspect_reading(reading, prep)
    status, reviewed = "needs_review" if reasons else "first", False
    if reasons and run.reserve_review():
        reviewed = True
        source = run.detail_source(index, original)
        with run.image_lock:
            run.remaining()
            detail = prepare_image(source, detail=True)
        # Exactly one additional provider call per reserved page; no nested retry budget.
        try:
            second = call(detail, review=True)
        except (AIOutputInvalid, TransientCall):
            status = "review_failed"
        else:
            second_reasons, second_flags = inspect_reading(second, prep)
            if "EMPTY_READING" in reasons and "EMPTY_READING" not in second_reasons:
                reading, flagged = second, second_flags
                status = "recovered_empty"
            elif signature(second) == signature(reading):
                status = "agreed"
            else:
                status = "conflict"
                # Retain original text. Without a trusted region, request human review of this page.
                flagged.update(b["block_id"] for it in reading["items"] for b in it["student_blocks"])
    remaining_reasons, _ = inspect_reading(reading, prep)
    if "EMPTY_READING" in remaining_reasons or "EMPTY_BLOCK" in remaining_reasons:
        raise AIOutputInvalid("transcription", [{"errors": ["missing page content"]}], dict(usage))
    for it in reading["items"]:
        for b in it["student_blocks"]:
            if b["block_id"] in flagged:
                b["low_confidence"] = True
                b["_review"] = True
    metrics = dict(page=index+1, attempts=calls, reviewed=reviewed, reasons=reasons, status=status,
                   seconds=time.monotonic()-started, provider_s=provider_s, backoff_s=wait_s,
                   quality_s=time.monotonic()-quality_start)
    return reading, dict(usage), metrics


def transcribe(images, client, preps=None, *, manifest=None, run=None) -> tuple[dict, list[dict], dict]:
    """Return the legacy result triple; only content-free metrics are added to info."""
    if not images:
        raise ValueError("사진이 없습니다")
    if len(images) > MAX_IMAGES:
        raise ValueError(f"사진(쪽)은 최대 {MAX_IMAGES}장입니다")
    concurrency = getattr(client, 'transcription_concurrency', 2)
    if type(concurrency) is not int or not 1 <= concurrency <= 8:
        raise ValueError('transcription_concurrency must be an integer from 1 to 8')
    if preps is not None and len(preps) != len(images):
        raise ValueError("image/metadata count mismatch")
    run = run or Run(getattr(client, "transcription_options", Options()))
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    schema_errors = make_validator(SCHEMA, required=True)

    def validate(obj):
        return schema_errors(obj) or local_errors(obj)

    started = time.monotonic()
    parts, summaries, pages = [None]*len(images), [], [None]*len(images)
    usage, pending = Counter(), {}
    cache = run.checkpoint
    if cache is not None:
        profile = hashlib.sha256(json.dumps([PROMPT.read_text(encoding="utf8"), schema, run.options.dpi,
            run.options.review_pages, run.options.review_model, client.mode, client.model],
            sort_keys=True).encode()).hexdigest()
        saved = cache.load(profile)
    pool = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="ai-transcribe")

    def collect():
        run.service_detail_requests()
        done, _ = wait(pending, timeout=min(.1, run.remaining()), return_when=FIRST_COMPLETED)
        failure = None
        for f in done:
            idx = pending.pop(f)
            if f.exception() is not None:
                failure = f.exception()
                continue
            part, used, metrics = f.result()
            if cache is not None:
                cache.save(profile, idx+1, part)
            _renumber(part, idx)
            parts[idx], pages[idx] = part, metrics
            usage.update(used)
        if failure is not None:
            raise failure
    try:
        for i, src in enumerate(images):
            while len(pending) >= concurrency:
                collect()
            run.remaining()
            t = time.monotonic()
            with run.image_lock:
                prep = preps[i] if preps is not None else prepare_image(src)
            summary = {k: v for k, v in prep.items() if k != "jpeg"}
            summary["preprocess_s"] = time.monotonic() - t
            summaries.append(summary)
            if cache is not None and i+1 in saved:
                part = saved[i+1]
                if validate(part):
                    raise AIOutputInvalid("transcription", [{"errors": ["invalid page checkpoint"]}])
                _renumber(part, i)
                parts[i], pages[i] = part, dict(page=i+1, attempts=0, reviewed=False, reasons=[],
                                                status="cached", seconds=0., provider_s=0., backoff_s=0., quality_s=0.)
                continue
            future = pool.submit(copy_context().run, _read_page, i, prep, src, client, schema, validate, run)
            pending[future] = i
        while pending:
            collect()
    finally:
        if pending:
            run.stop.set()
        # Never publish late results. In-flight synchronous I/O holds its provider slot
        # until its own timeout; queued work is cancelled, not detached and retried.
        pool.shutdown(wait=not pending, cancel_futures=True)
    run.remaining()
    join = time.monotonic()
    tr = merge_chunks(parts, manifest)

    # 서버 품질 검사 결과를 합친다
    flags = tr["quality_flags"]
    for p in summaries:
        for f in p["quality_flags"]:
            if f not in flags:
                flags.append(f)
    for it in tr["items"]:
        for b in it["student_blocks"]:
            # 빈 줄 정리 (전사가 줄 사이에 빈 줄을 넣는 경우가 있음 → 확인 화면 줄 번호가 어긋나지 않게)
            b["content"] = "\n".join(l for l in b["content"].split("\n") if l.strip())
            b.setdefault("role", "ATTEMPT")
            # 보기 체크는 답 표시 → SELF_MARK로 잘못 붙이면 최종 답을 못 찾으므로 바로잡는다 (10/27 실측)
            if b["role"] == "SELF_MARK" and re.search(r"\[보기[^\]]*(체크|동그라미|표시|V)", b["content"]):
                b["role"], b["role_evidence"] = "ATTEMPT", ""
            b.setdefault("role_evidence", "")
    split_cut_off(tr)
    tr["page_count"] = len(images)
    info = dict(usage=dict(usage), calls=sum(p["attempts"] for p in pages), pages=pages,
                merge_s=time.monotonic()-join, parallel_s=join-started,
                preprocess_s=sum(s["preprocess_s"] for s in summaries), prompt=PROMPT.stem,
                model=getattr(client, "model", None), review_model=run.options.review_model,
                tokens_image_saved=sum(p["tokens_before"]-p["tokens_after"] for p in summaries))
    return tr, summaries, info
