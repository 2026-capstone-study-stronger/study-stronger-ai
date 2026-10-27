"""전사 단계 — 사진 → (품질 검사·여백 자르기) → AI 전사 → 전사 JSON (10/27 프로토타입)

피그마 「산출물 제출」 다음 단계. 결과는 「읽은 내용 확인」 화면과 평가 단계의 입력이 된다.

  prepare_image(사진)        품질 검사(quality_flags) + 글씨 영역 자르기 + 모델 크기로 줄이기 → JPEG
  transcribe(사진들, client) 사진 여러 장(최대 5장)을 한 번에 전사 → 06 스키마로 검증한 전사 JSON
                             bbox(블록 위치)는 자른 사진 기준으로 오므로, 원본 사진 기준 비율로 되돌려 놓는다.

사진은 파일 경로 또는 bytes(업로드된 파일 내용) 둘 다 받는다. PDF는 아직 미지원 (서버가 쪽을 이미지로 바꿔 넘기면 됨).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
ROOT = CODE.parent
sys.path.insert(0, str(CODE / "preprocess"))
sys.path.insert(0, str(HERE))

from ai_client import image_block, make_validator  # noqa: E402

PROMPT = ROOT / "02_프롬프트" / "prompt_transcription_v0.1.md"
SCHEMA = ROOT / "03_JSON_Schema" / "06_llm_transcription_output.schema.json"
MAX_IMAGES = 5                      # 피그마 「산출물 제출」: 총 5개
MAX_BYTES = 10 * 1024 * 1024        # 파일당 10MB
RETAKE_FLAGS = {"BLURRY", "LOW_RES"}   # 다시 찍기 권장 (나머지는 경고만, 채점은 계속)


def _cv2():
    import cv2
    import numpy as np
    return cv2, np


def load_image(src):
    cv2, np = _cv2()
    if isinstance(src, (bytes, bytearray)):
        if len(src) > MAX_BYTES:
            raise ValueError("사진 한 장이 10MB를 넘습니다")
        img = cv2.imdecode(np.frombuffer(bytes(src), np.uint8), cv2.IMREAD_COLOR)
    else:
        if Path(src).stat().st_size > MAX_BYTES:
            raise ValueError(f"사진 한 장이 10MB를 넘습니다: {src}")
        img = cv2.imread(str(src))
    if img is None:
        raise ValueError("사진을 읽을 수 없습니다 (JPG/PNG만 지원)")
    return img


def prepare_image(src) -> dict:
    """품질 검사 + 여백 자르기 + 모델이 보는 크기로 줄이기. 결과 JPEG와 좌표 변환 정보를 돌려준다."""
    import preprocess as pp
    cv2, _ = _cv2()
    img = load_image(src)
    h, w = img.shape[:2]
    q = pp.measure(img)
    flags = pp.quality_flags(q)
    x0, y0, x1, y1 = pp.content_box(img)
    crop = img[y0:y1, x0:x1]
    mv = pp.model_view(x1 - x0, y1 - y0)
    if mv["scale"] < 1:
        crop = cv2.resize(crop, (mv["w"], mv["h"]), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise ValueError("사진 변환 실패")
    before = pp.model_view(w, h)["tokens"]
    return {"jpeg": buf.tobytes(), "width": w, "height": h, "box": [int(x0), int(y0), int(x1), int(y1)],
            "quality_flags": flags, "retake_recommended": bool(set(flags) & RETAKE_FLAGS),
            "quality": {k: q[k] for k in ("sharpness", "background", "contrast", "char_height_px")},
            "tokens_before": before, "tokens_after": mv["tokens"]}


def to_original_bbox(bbox, prep):
    """자른 사진 기준 비율 bbox → 원본 사진 기준 비율."""
    if not bbox or len(bbox) != 4:
        return None
    x0, y0, x1, y1 = prep["box"]
    cw, ch, W, H = x1 - x0, y1 - y0, prep["width"], prep["height"]
    out = [(x0 + bbox[0] * cw) / W, (y0 + bbox[1] * ch) / H, (x0 + bbox[2] * cw) / W, (y0 + bbox[3] * ch) / H]
    return [round(min(1.0, max(0.0, v)), 3) for v in out]


def load_system_prompt():
    text = PROMPT.read_text(encoding="utf-8")
    return text.split("## [System]", 1)[1].strip()


def transcribe(images, client, preps=None) -> tuple[dict, list[dict], dict]:
    """사진들 → (전사 JSON, 사진별 전처리 정보, 호출 정보)."""
    if not images:
        raise ValueError("사진이 없습니다")
    if len(images) > MAX_IMAGES:
        raise ValueError(f"사진은 최대 {MAX_IMAGES}장입니다")
    preps = preps or [prepare_image(x) for x in images]
    content = []
    for i, p in enumerate(preps, 1):
        content.append({"type": "text", "text": f"{i}쪽"})
        content.append(image_block(p["jpeg"]))
    content.append({"type": "text", "text": f"위 사진 {len(preps)}장을 규칙대로 전사하고 JSON만 출력하세요."})
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    # 사진 한 장 전사에 출력 약 5~6천 토큰 (10/27 실측) → 여유 있게 16000
    tr, info = client.ask_json("transcription", load_system_prompt(), content, make_validator(SCHEMA),
                               max_tokens=16000, schema=schema)

    # 서버 품질 검사 결과를 합치고, bbox를 원본 사진 기준으로 바꾼다
    flags = list(tr.get("quality_flags", []))
    for p in preps:
        for f in p["quality_flags"]:
            if f not in flags:
                flags.append(f)
    tr["quality_flags"] = flags
    for it in tr["items"]:
        for b in it["student_blocks"]:
            page = b.get("page", 1)
            if b.get("bbox") and 1 <= page <= len(preps):
                b["bbox"] = to_original_bbox(b["bbox"], preps[page - 1])
            # 빈 줄 정리 (전사가 줄 사이에 빈 줄을 넣는 경우가 있음 → 확인 화면 줄 번호가 어긋나지 않게)
            b["content"] = "\n".join(l for l in b["content"].split("\n") if l.strip())
            b.setdefault("role", "ATTEMPT")
            # 보기 체크는 답 표시 → SELF_MARK로 잘못 붙이면 최종 답을 못 찾으므로 바로잡는다 (10/27 실측)
            if b["role"] == "SELF_MARK" and re.search(r"\[보기[^\]]*(체크|동그라미|표시|V)", b["content"]):
                b["role"], b["role_evidence"] = "ATTEMPT", ""
            b.setdefault("role_evidence", "")
    info["tokens_image_saved"] = sum(p["tokens_before"] - p["tokens_after"] for p in preps)
    return tr, [{k: v for k, v in p.items() if k != "jpeg"} for p in preps], info
