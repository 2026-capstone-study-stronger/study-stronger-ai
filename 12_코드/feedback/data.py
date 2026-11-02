"""첨삭에 쓰는 자료 읽기: 개념 사전, 오개념 사전, 개념 연결 그래프, 기출 문항.

자료는 모두 05_피드백자료/ 에 있다 (기출 실제 데이터는 GitHub에 올리지 않으므로 경로를 따로 받는다).
"""
from __future__ import annotations

import csv
import json
from functools import lru_cache
from pathlib import Path

import sympy as sp

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "05_피드백자료"
CONCEPT_CSV = REPO / "04_개념사전" / "highschool_math_2022.csv"
MISCONCEPTIONS = DATA / "misconceptions_미적분1_v0.json"
GRAPH = DATA / "concept_graph_미적분1_v0.json"
EXAMPLE_BANK = DATA / "기출DB" / "example_questions.json"

ERROR_LABEL = {
    "CALCULATION_ERROR": "계산 실수",
    "CONCEPT_ERROR": "개념 오류",
    "REASONING_ERROR": "근거 생략",
    "NOTATION": "표기",
    "METHOD_SCOPE": "교과서 밖 방법",
    "OTHER": "기타",
}


@lru_cache
def concept_names() -> dict:
    with open(CONCEPT_CSV, encoding="utf-8-sig") as f:
        return {r["개념코드"]: r["개념명"] for r in csv.DictReader(f)}


@lru_cache
def misconceptions() -> dict:
    d = json.loads(MISCONCEPTIONS.read_text(encoding="utf-8"))
    return {m["id"]: m for m in d["items"]}


def misconceptions_for(concept_code: str) -> list:
    return [m for m in misconceptions().values() if m["conceptCode"] == concept_code]


@lru_cache
def graph() -> dict:
    return json.loads(GRAPH.read_text(encoding="utf-8"))["nodes"]


def load_bank(path=None, mapping_db=None) -> list:
    """검사기(validate_questions.py)를 통과한 기출 파일. 추천에는 ACTIVE(검수 완료)만 쓴다.
    mapping_db(승준 자동연결 시스템 sqlite)를 주면 사람이 승인한 문항–개념만 쓴다 (link.apply_confirmed)."""
    p = Path(path) if path else EXAMPLE_BANK
    items = json.loads(p.read_text(encoding="utf-8"))
    bank = [q for q in items if q.get("status") == "ACTIVE"]
    if mapping_db:
        import link
        bank = link.apply_confirmed(bank, link.confirmed_from_mapper(mapping_db))
    return bank


# --------------------------------------------------------------------------
# 반례 검증: 오개념 사전의 claims는 팀이 쓴 SymPy 식 (AI 출력은 여기로 오지 않는다)
# --------------------------------------------------------------------------
_x, _t, _h = sp.symbols("x t h")
_NS = {"x": _x, "t": _t, "h": _h, "oo": sp.oo, "Abs": sp.Abs, "sqrt": sp.sqrt, "Rational": sp.Rational,
       "Integer": sp.Integer, "limit": sp.limit, "diff": sp.diff, "integrate": sp.integrate, "solve": sp.solve,
       "real_roots": sp.real_roots, "Piecewise": sp.Piecewise, "expand": sp.expand, "Eq": sp.Eq, "Ne": sp.Ne,
       "len": len}


def verify_claim(expr: str) -> bool:
    try:
        r = eval(expr, {"__builtins__": {}}, dict(_NS))      # 팀이 쓴 사전 파일만 넣는다
    except Exception:
        return False
    if r is True or r is sp.true:
        return True
    if isinstance(r, sp.Equality):
        return sp.simplify(r.lhs - r.rhs) == 0
    return False


def verify_counterexample(mc: dict) -> bool:
    claims = mc.get("counterexample", {}).get("claims", [])
    return bool(claims) and all(verify_claim(c) for c in claims)


# --------------------------------------------------------------------------
# 개념 참고자료 (승준 성취기준·학습가이드 패키지에서 build_concept_reference.py로 뽑은 것)
# --------------------------------------------------------------------------
CONCEPT_REF = DATA / "concept_reference_미적분1.json"


@lru_cache
def concept_reference() -> dict:
    if not CONCEPT_REF.exists():
        return {"concepts": {}, "units": {}, "datasetVersion": None}
    return json.loads(CONCEPT_REF.read_text(encoding="utf-8"))


def standard_info(concept_code: str, standard_code: str | None = None):
    """→ (개념 정보, 성취기준 정보, 단원 안내) 또는 None."""
    ref = concept_reference()
    c = ref["concepts"].get(concept_code)
    if not c or not c["standards"]:
        return None
    s = next((s for s in c["standards"] if s["standardCode"] == standard_code), c["standards"][0])
    return c, s, ref["units"].get(c["unitCode"])
