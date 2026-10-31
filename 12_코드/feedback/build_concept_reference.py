"""승준 '고등수학 전범위 성취기준·학습가이드' 패키지 → 첨삭용 개념 참고자료 (미적분Ⅰ).

    python build_concept_reference.py <math_2022_package 폴더>

기존 120개 개념 코드(서버 DB에 있는 코드) 기준으로 묶는다. 연결 열쇠는 평가요소표의 성취기준 코드.
패키지의 새 세부 개념 코드(…-101~)는 아직 서버에 없으므로 쓰지 않는다.
결과: 05_피드백자료/concept_reference_미적분1.json (첨삭의 '고치려면 볼 내용' 카드와 AI 참고자료)
"""
import csv
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ELEMENTS = REPO / "04_개념사전" / "평가요소표_미적분1_v0.json"
OUT = REPO / "05_피드백자료" / "concept_reference_미적분1.json"


def read_csv(p):
    with open(p, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def as_list(v):
    if isinstance(v, list):
        return v
    return json.loads(v.replace("'", '"')) if isinstance(v, str) and v.startswith("[") else [v]


def main(pkg):
    pkg = Path(pkg)
    meta = json.loads((pkg / "curriculum.json").read_text(encoding="utf-8"))["metadata"]
    std = {r["성취기준코드"]: r for r in read_csv(pkg / "csv" / "official_standards.csv")}
    kn = {r["성취기준코드"]: r for r in read_csv(pkg / "csv" / "concepts_and_processes.csv")}
    guides = {r["단원코드"]: r for r in read_csv(pkg / "csv" / "unit_learning_guides.csv")}
    subs = read_csv(pkg / "csv" / "subunits.csv")
    examples = read_csv(pkg / "csv" / "worked_examples.csv")
    rows = json.loads(ELEMENTS.read_text(encoding="utf-8"))["rows"]

    concepts = {}
    for r in rows:
        code = r["concept_code"]
        unit = code.rsplit("-", 1)[0]
        stds = []
        for s in as_list(r["standards"]):
            if s not in std:
                raise SystemExit(f"패키지에 없는 성취기준 {s} ({code})")
            k = kn[s]
            stds.append({"standardCode": s, "statement": std[s]["성취기준_표시문"], "pdfPage": std[s]["PDF쪽"],
                         "coreConcepts": [c.strip() for c in k["핵심개념"].split(";")],
                         "explanation": k["해설_공식_조건"], "commonError": k["대표오류"],
                         "subunits": [{"name": x["소단원"], "goal": x["학습목표"]} for x in subs if x["성취기준코드"] == s]})
        concepts[code] = {"name": r["concept_name"], "unitCode": unit, "standards": stds}
    units = {}
    for u in sorted({c["unitCode"] for c in concepts.values()}):
        g = guides[u]
        ex = [e for e in examples if e["단원코드"] == u]
        units[u] = {"prerequisites": g["선수학습"], "goal": g["학습목표"],
                    "levelGoals": {"L1": g["L1_기초확인"], "L2": g["L2_독립적적용"], "L3": g["L3_설명전이"]},
                    "studySteps": [s.split(". ", 1)[-1] for s in g["공부순서"].split("\n") if s.strip()],
                    "checkArtifact": g["확인산출물"],
                    "workedExamples": [{"id": e["예시ID"], "task": e["과제"], "steps": e["풀이과정"].split("\n"),
                                        "answer": e["정답결론"], "check": e["검산근거"]} for e in ex]}
    out = {"_설명": "승준 성취기준·학습가이드 패키지에서 미적분Ⅰ 부분만 뽑아 기존 120개 개념 코드로 묶은 것. "
                    "성취기준 문구·쪽은 교육부 고시 원문 대조, 해설·대표오류·L1~L3·공부순서·예시는 패키지 자체 작성 초안(교과 전문가 검토 전). "
                    "L1~L3는 앱 A/B/C와 대응시키지 않는다.",
           "datasetVersion": meta.get("dataset_version") or meta.get("version"),
           "builtBy": "12_코드/feedback/build_concept_reference.py", "status": "DRAFT",
           "concepts": concepts, "units": units}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"개념 {len(concepts)}개 · 단원 {len(units)}개 · 버전 {out['datasetVersion']} → {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
