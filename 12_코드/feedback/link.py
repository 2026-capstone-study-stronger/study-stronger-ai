"""연결 로직: 진단 결과 → 유사 기출, 이전·다음 개념, 등급 수준.

규칙 (AI를 쓰지 않는다. 출처·정답률·등급은 모두 기출 DB 값 그대로)
  유사 기출 2~3개  같은 오개념 +3, 같은 개념 +2, 같은 유형 +1 → 2점 이상만.
                   점수 순, 같으면 목표 정답률에 가까운 순 (C: 0.6, B: 0.4, A: 0.25 → 틀렸을수록 쉬운 문제부터)
  이전 개념        개념 그래프 prereq. 문항은 그 개념에서 정답률 0.8에 가장 가까운 것 (쉬운 문제)
  다음 개념        개념 그래프 next. 문항은 정답률 0.3에 가장 가까운 것 (발전 문제)
  등급 수준        앱에 있는 기출을 풀었고(sourceKey가 DB에 있음) 정답률이 있을 때만. 맞혔을 때(A)만 표시
"""
from __future__ import annotations

import data

TARGET_RATE = {"A": 0.25, "B": 0.4, "C": 0.6, None: 0.4}
# 수능 누적 비율 (1등급 4%, 2등급 11%, 3등급 23%, 4등급 40%). 정답률이 이보다 낮을수록 어려운 문항. 항상 '약'으로 표시
BANDS = [(0.04, "약 1등급"), (0.11, "약 2등급"), (0.23, "약 3등급"), (0.40, "약 4등급")]


def band_of(rate):
    if rate is None:
        return None
    for cut, name in BANDS:
        if rate < cut:
            return name
    return "약 5등급 이하"


def title_of(q: dict) -> str:
    s = q["sourceMetadata"]
    if s["org"] == "TEAM":
        return f"팀 예시 문항 {s['number']}번"
    return f"{s['schoolYear']}학년도 {s['exam']} {s['section']} {s['number']}번"


def as_ref(q: dict, reason: str) -> dict:
    r = q.get("correctRate")
    return {"sourceKey": q["sourceKey"], "title": title_of(q), "typeCode": q["typeCode"],
            "band": band_of(r), "correctRate": r, "rateSource": q.get("correctRateSource"),
            "reason": reason}


def _rate_gap(q, target):
    r = q.get("correctRate")
    return 0.5 if r is None else abs(r - target)


def similar(bank, concept, mc_ids=(), type_code=None, grade=None, exclude=None, k=3):
    mcs = data.misconceptions()
    names = data.concept_names()
    scored = []
    for q in bank:
        if q["sourceKey"] == exclude:
            continue
        overlap = [m for m in q.get("misconceptionIds", []) if m in mc_ids]
        s = 3 * bool(overlap) + 2 * (concept in q["conceptCodes"]) + (type_code is not None and q["typeCode"] == type_code)
        if s < 2:
            continue
        if overlap:
            reason = f"같은 착각({mcs[overlap[0]]['name']})을 다시 확인하는 문제"
        else:
            reason = f"같은 개념({names.get(concept, concept)})을 쓰는 문제"
        scored.append((-s, _rate_gap(q, TARGET_RATE.get(grade, 0.4)), q["sourceKey"], q, reason))
    scored.sort(key=lambda t: t[:3])
    return [as_ref(q, r) for *_, q, r in scored[:k]]


def _pick(bank, concept, target, exclude=()):
    cands = [q for q in bank if concept in q["conceptCodes"] and q["sourceKey"] not in exclude]
    if not cands:
        return None
    return min(cands, key=lambda q: (_rate_gap(q, target), q["sourceKey"]))


def next_steps(bank, concept, exclude=()):
    node = data.graph().get(concept)
    names = data.concept_names()
    if not node:
        return {"prereq": [], "next": []}
    out = {"prereq": [], "next": []}
    for key, target, why in (("prereq", 0.8, "이전 개념 확인 (쉬운 문제)"), ("next", 0.3, "고치고 나면 풀 수 있는 발전 문제")):
        for c in node[key]:
            q = _pick(bank, c, target, exclude)
            out[key].append({"conceptCode": c, "name": names.get(c, c), "question": as_ref(q, why) if q else None})
    return out


def level_estimate(bank_all, source_key, grade):
    """'약 ○등급 수준': DB에 정답률이 있는 기출을 맞혔을 때만."""
    if not source_key or grade != "A":
        return None
    q = next((q for q in bank_all if q["sourceKey"] == source_key), None)
    if not q:
        return None
    r, src = q.get("correctRate"), q.get("correctRateSource")
    if r is None or not src:
        return None
    return {"band": band_of(r), "correctRate": r, "rateSource": src, "sourceKey": source_key}


# --------------------------------------------------------------------------
# 승준 자동연결 시스템과 연결: 사람이 승인한 문항–개념만 추천에 쓴다
# --------------------------------------------------------------------------
def confirmed_from_mapper(db_path) -> dict:
    """mapped_questions.sqlite → {sourceKey: [승인된 개념 코드]}.
    조건: 최신 문항 버전 · 원본 ACTIVE · 문항–개념 CONFIRMED (시스템의 find(concept=…) 기본 조건과 같음)."""
    import sqlite3
    c = sqlite3.connect(str(db_path))
    rows = c.execute(
        "SELECT q.source_key, qc.concept_code, qc.role FROM qm_questions q "
        "JOIN qm_jobs j ON j.source_key=q.source_key AND j.version=q.version "
        "JOIN qm_question_concepts qc ON qc.job_id=j.id "
        "WHERE q.version=(SELECT max(q2.version) FROM qm_questions q2 WHERE q2.source_key=q.source_key) "
        "AND q.source_status='ACTIVE' AND qc.status='CONFIRMED' "
        "ORDER BY q.source_key, qc.role DESC").fetchall()
    out = {}
    for key, code, role in rows:
        out.setdefault(key, [])
        (out[key].insert(0, code) if role == "PRIMARY" else out[key].append(code))
    return out


def apply_confirmed(bank, confirmed: dict) -> list:
    """추천 후보를 승인된 문항으로 줄이고, 개념 코드를 승인된 것으로 바꾼다 (수집 태그는 쓰지 않음)."""
    return [{**q, "conceptCodes": confirmed[q["sourceKey"]]} for q in bank if q["sourceKey"] in confirmed]
