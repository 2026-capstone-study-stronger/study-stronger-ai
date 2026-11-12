"""첨삭 모듈 시험 (키 없이 실행): python test_feedback.py

AI가 흔히 낼 수 있는 잘못(없는 블록 인용, 채점과 다른 진단, 틀린 고친 줄, 없는 오개념 ID,
출처·정답률 지어내기, 힌트에 정답)을 일부러 넣은 가짜 응답으로 검사 6가지가 잡아내는지 본다.
"""
import copy
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "pipeline"))
from ai_client import AIClient  # noqa: E402

import checks  # noqa: E402
import data  # noqa: E402
import feedback  # noqa: E402
import link  # noqa: E402
import viz  # noqa: E402
from run_feedback import changed_block, evaluation_from_expected  # noqa: E402

VT = HERE.parent / "variant_tests"
EXP = json.loads((VT / "expected.json").read_text(encoding="utf-8"))["cases"]
QB = HERE.parents[1] / "05_피드백자료" / "기출DB"
passed = failed = 0


def ok(cond, name):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name)
    else:
        failed += 1
        print("  ✗", name)


def case(cid):
    item = json.loads((VT / "cases" / f"{cid}.json").read_text(encoding="utf-8"))["items"][0]
    ev = evaluation_from_expected(EXP[cid], item, None if cid.endswith("V1") else changed_block(cid))
    return item, ev, EXP[cid]["answer_key"]


def run_with(cid, out):
    item, ev, key = case(cid)
    client = AIClient(mock=True, mock_responder=lambda name: copy.deepcopy(out))
    return feedback.build_feedback(item, ev, answer_key=key, client=client)[0]


def check(res, cid_):
    return next(c for c in res["checks"] if c["id"] == cid_)


print("1. 자료")
ok(all(data.verify_counterexample(m) for m in data.misconceptions().values()), f"오개념 사전 반례 {len(data.misconceptions())}개 SymPy 검산")
names = data.concept_names()
ok(all(c in names for n in data.graph().values() for c in n["prereq"] + n["next"]), "개념 그래프 코드가 모두 개념 사전에 있음")
ok(set(data.graph()) == set(names), f"개념 연결 그래프: 전 과목 {len(data.graph())}개 개념 모두 있음")
ok(all(m["conceptCode"] in names for m in data.misconceptions().values()), "오개념 개념 코드가 모두 개념 사전에 있음")

print("2. 기출 검사기")
r = subprocess.run([sys.executable, str(QB / "validate_questions.py"), str(QB / "example_questions.json"), "--images", str(QB)], capture_output=True, text=True)
ok(r.returncode == 0, "예시 문항 18개 통과")
r = subprocess.run([sys.executable, str(QB / "validate_questions.py"), str(QB / "example_questions_errors.json")], capture_output=True, text=True)
ok(r.returncode == 1 and r.stdout.count("오류 [") == 8, "일부러 틀린 5문항에서 오류 8개 검출")
ok("AI 추정" in r.stdout, "AI 추정 정답률 거부")
sys.path.insert(0, str(QB))
import to_server_import  # noqa: E402
items = json.loads((QB / "example_questions.json").read_text(encoding="utf-8"))
conv = to_server_import.convert(items)
ok(len(conv) == 16 and all(set(q) <= set(to_server_import.SERVER_FIELDS) for q in conv), "서버 형식 변환: ACTIVE 16개, 서버 필드 12개만")

print("3. 그림 (SymPy 계산)")
st = viz.sign_table("x^3-3x^2-9x+k")
ok([c["type"] for c in st["criticalPoints"]] == ["극대", "극소"] and st["criticalPoints"][0]["fValue"] == "k + 5", "증감표: x=-1 극대(k+5), x=3 극소")
ok(viz.sign_table("x^3")["criticalPoints"][0]["type"] == "극값 아님", "x³: x=0 극값 아님")
ok(viz.build({"kind": "function_plot", "expr": "x^3+k", "variable": "x", "range": None})[0] == [], "상수 남은 식은 그래프 안 그림")

print("4. 연결 로직")
bank = data.load_bank()
sims = link.similar(bank, "MATH-2022-CAL1-DIFF-006", ["MC-DIF-10"], grade="C", exclude="TEAM-2026-11-CAL-1")
ok(len(sims) == 3 and "TEAM-2026-11-CAL-1" not in [s["sourceKey"] for s in sims], "유사 기출 3개, 푼 문제 제외")
ok(all(s["sourceKey"] != "TEAM-2026-11-CAL-17" for s in link.similar(bank, "MATH-2022-CAL1-DIFF-006", [], k=10)), "DRAFT 문항은 추천 안 함")
ok(link.level_estimate(bank, "TEAM-2026-11-CAL-2", "B") is None, "틀린 문제는 등급 수준 표시 안 함")
ok(link.level_estimate(bank, "TEAM-2026-11-CAL-2", "A")["band"] == "약 5등급 이하", "맞힌 문제 + 정답률 → 약 ○등급")
ok(link.level_estimate(bank, None, "A") is None, "앱 밖 문제(출처 없음)는 등급 수준 없음")
ok(link.band_of(0.03) == "약 1등급" and link.band_of(0.2) == "약 3등급", "정답률 → 등급 구간")

import sqlite3, tempfile  # noqa: E402
_db = Path(tempfile.mkdtemp()) / "m.sqlite"
_c = sqlite3.connect(_db)
_c.executescript("""CREATE TABLE qm_questions(source_key,version,source_status);CREATE TABLE qm_jobs(id,source_key,version);
CREATE TABLE qm_question_concepts(job_id,concept_code,role,status);
INSERT INTO qm_questions VALUES('TEAM-2026-11-CAL-3',1,'ACTIVE'),('TEAM-2026-11-CAL-2',1,'ACTIVE'),('TEAM-2026-11-CAL-5',1,'DRAFT');
INSERT INTO qm_jobs VALUES('j3','TEAM-2026-11-CAL-3',1),('j2','TEAM-2026-11-CAL-2',1),('j5','TEAM-2026-11-CAL-5',1);
INSERT INTO qm_question_concepts VALUES('j3','MATH-2022-CAL1-DIFF-007','PRIMARY','CONFIRMED'),('j2','MATH-2022-CAL1-DIFF-006','PRIMARY','CANDIDATE'),
('j5','MATH-2022-CAL1-DIFF-008','PRIMARY','CONFIRMED');""")
_c.commit()
mb = data.load_bank(mapping_db=_db)
ok([(q["sourceKey"], q["conceptCodes"]) for q in mb] == [("TEAM-2026-11-CAL-3", ["MATH-2022-CAL1-DIFF-007"])],
   "자동연결 시스템 연결: 승인(CONFIRMED)·ACTIVE 문항만, 승인된 개념 코드로 추천")

print("5. 고친 줄 검산")
ok(checks.verify_line("$f(-1)=-1-3+9+k=5+k$") is True, "맞는 고친 줄 → True")
ok(checks.verify_line("$f(-1)=-1-3+9+k=7+k$") is False, "틀린 고친 줄 → False")
ok(checks.verify_line("$x=-1$에서 극대") is None, "비교할 식 없음 → None")
ok(checks.verify_line("$1+a+b=0$") is None and checks.verify_line("$k-27=10$") is None, "조건 방정식(1+a+b=0, k-27=10)은 틀렸다고 하지 않음 (실제 실행 오탐 수정)")
ok(checks.verify_line("$3x^2-6x-9=3(x-3)(x-1)$") is False, "틀린 인수분해는 여전히 잡음")
ok(checks.verify_line(r"$x=0,\ x=2$ 이고 $0<x<2 \text{ 에서 } x(x-2)<0$") is None, "쉼표 나열(x=0, x=2)·부등식은 틀렸다고 하지 않음 (P03_V2 오탐 수정)")
ok(checks.verify_line("$x=0$, $f(0)=1-3=-1$") is False, "나열 속 틀린 계산은 잡음")
ok(checks.verify_line("$M=f(3)=27-9=18$") is True, "함숫값 f(3)을 거친 계산(27-9=18)은 맞음 (P05_V4 오탐 수정)")
ok(checks.verify_line("$0<x<2$일 때 $x^2-2x<0$이므로 $|x^2-2x|=-(x^2-2x)$") is None, "구간 조건이 붙은 절댓값 식은 틀렸다고 하지 않음 (P03_V2 오탐 수정)")
ok(checks.verify_line("$M=f(3)=27-9=17$") is False, "함숫값 뒤 틀린 계산은 잡음")

print("6. 정확도 검사 (일부러 틀린 AI 응답)")
item, ev, key = case("P01_V3")
base = feedback.mock_output(item, ev, key)
res = run_with("P01_V3", base)
ok(not res["needsReview"] and all(c["passed"] for c in res["checks"]), "정상 응답은 6가지 모두 통과")

bad = copy.deepcopy(base)
bad["diagnoses"][0]["blockId"] = "p9-b9"
res = run_with("P01_V3", bad)
ok(not check(res, "C1_EVIDENCE")["passed"] and res["needsReview"], "C1: 없는 블록 진단 → 제외·검토")

item_lc = copy.deepcopy(item)
for b in item_lc["student_blocks"]:
    b["low_confidence"] = True
client = AIClient(mock=True, mock_responder=lambda n: copy.deepcopy(base))
res = feedback.build_feedback(item_lc, ev, answer_key=key, client=client)[0]
ok(res["diagnoses"] == [] and res["modelFeedback"] is None, "C1: 불확실 블록은 진단하지 않음")

bad = copy.deepcopy(base)
bad["diagnoses"][0]["errorType"] = "CONCEPT_ERROR"
res = run_with("P01_V3", bad)
ok(not check(res, "C2_CONSISTENT")["passed"], "C2: 채점(계산 실수)과 다른 진단(개념 오류) → 실패")

a_item, a_ev, a_key = case("P01_V1")
bad = copy.deepcopy(base)
client = AIClient(mock=True, mock_responder=lambda n: copy.deepcopy(bad))
res = feedback.build_feedback(a_item, a_ev, answer_key=a_key, client=client)[0]
ok(res["diagnoses"] == [] and res["hints"] == [] and not check(res, "C2_CONSISTENT")["passed"], "C2: A 등급에 오류 첨삭 → 지움")

good = copy.deepcopy(base)
good["modelFeedback"]["fixedLines"] = [{"blockId": "p1-b4", "original": "$f(-1)=-1-3+9+k=7+k$", "fixed": "$f(-1)=-1-3+9+k=5+k$"}]
res = run_with("P01_V3", good)
ok(res["modelFeedback"]["fixedLines"][0]["verified"] is True, "C3: 맞는 고친 줄 verified=True")
bad = copy.deepcopy(base)
bad["modelFeedback"]["fixedLines"] = [{"blockId": "p1-b4", "original": "$f(-1)=7+k$", "fixed": "$f(-1)=-1-3+9+k=6+k$"}]
res = run_with("P01_V3", bad)
ok(res["modelFeedback"]["fixedLines"] == [] and not check(res, "C3_FIXED_LINES")["passed"], "C3: 틀린 고친 줄 → 지움")

c_item, c_ev, c_key = case("P01_V4")
c_base = feedback.mock_output(c_item, c_ev, c_key)
for mid, why in (("MC-DIF-99", "없는 ID"), ("MC-INT-03", "다른 개념의 ID")):
    bad = copy.deepcopy(c_base)
    bad["diagnoses"][0]["misconceptionId"] = mid
    client = AIClient(mock=True, mock_responder=lambda n, b=bad: copy.deepcopy(b))
    res = feedback.build_feedback(c_item, c_ev, answer_key=c_key, client=client)[0]
    ok(res["diagnoses"][0]["misconception"] is None and not check(res, "C4_MISCONCEPTION")["passed"], f"C4: {why} → 없앰")
bad = copy.deepcopy(base)
bad["diagnoses"][0]["misconceptionId"] = "MC-DIF-09"
res = run_with("P01_V3", bad)
ok(res["diagnoses"][0]["misconception"] is None, "C4: 계산 실수에 오개념 → 없앰")
client = AIClient(mock=True, mock_responder=lambda n: copy.deepcopy(c_base))
res = feedback.build_feedback(c_item, c_ev, answer_key=c_key, client=client)[0]
mf = res["modelFeedback"]
ok(mf["refutation"]["verified"] and mf["principle"] and mf["habit"], "개념 오류: 반례(검산됨)·원리·습관 문장이 사전에서 붙음")

bad = copy.deepcopy(base)
bad["summary"]["headline"] = "2024학년도 6월 모의평가에 나온 유형이에요. 이 줄의 계산을 다시 보세요."
bad["diagnoses"][0]["explanation"] = "정답률 23% 문제라 어려워요. 부호를 다시 보세요."
res = run_with("P01_V3", bad)
ok("모의평가" not in res["summary"]["headline"] and "계산" in res["summary"]["headline"]
   and "정답률" not in res["diagnoses"][0]["explanation"] and not check(res, "C5_NO_INVENTED_SOURCE")["passed"],
   "C5: 지어낸 출처·정답률 문장만 지움")

bad = copy.deepcopy(base)
bad["hints"][1] = "결국 k = 5 가 나와야 해요."
res = run_with("P01_V3", bad)
ok(res["hints"][1]["text"] == checks.GENERIC_HINT and not check(res, "C6_HINT_NO_ANSWER")["passed"], "C6: 힌트에 정답 → 바꿈")
ok(checks._answer_patterns("5")[0].search("f(-1)=5+k") is None, "C6: '5+k' 같은 식은 정답 노출로 보지 않음")
ok(checks._answer_patterns("3")[0].search("f'(x)=3x^2-3") is None, "C6: '=3x^2' 은 정답 3 노출 아님 (실제 실행 오탐 수정)")
ok(checks._answer_patterns("3")[0].search("정수 k는 3개예요") is not None, "C6: '3개'는 정답 노출로 잡음")

ok(mf and res["conceptCard"]["standardCode"] == "12미적Ⅰ-02-07" and res["conceptCard"]["studySteps"], "고칠 내용 카드: 오개념의 성취기준(12미적Ⅰ-02-07)·공부 순서 연결")
client = AIClient(mock=True, mock_responder=lambda n: feedback.mock_output(a_item, a_ev, a_key))
ok(feedback.build_feedback(a_item, a_ev, answer_key=a_key, client=client)[0]["conceptCard"] is None, "A 등급은 고칠 내용 카드 없음")
ok("성취기준 참고자료" in feedback.build_user(c_item, c_ev, c_key) and "도함수의 영점을 모두 극값으로 처리" in feedback.build_user(c_item, c_ev, c_key),
   "AI 입력에 성취기준 해설·대표 오류가 참고자료로 들어감")
ref = data.concept_reference()
ok(len(ref["concepts"]) == len(names) == 120 and all(m["standardCode"] in {s["standardCode"] for s in ref["concepts"][m["conceptCode"]]["standards"]}
   for m in data.misconceptions().values()), f"전 과목 개념 120개 참고자료 · 오개념 {len(data.misconceptions())}개의 성취기준이 그 개념의 성취기준과 일치")
by_course = {}
for m in data.misconceptions().values():
    by_course.setdefault(m["conceptCode"].split("-")[2], set()).add(m["conceptCode"])
ok(sorted(by_course) == ["ALG", "CAL1", "CAL2", "CM1", "CM2", "GEO", "PROB"] and len(set().union(*by_course.values())) >= 115,
   f"7과목 모두 오개념 사전 있음 ({', '.join(f'{k} {len(v)}개념' for k, v in sorted(by_course.items()))})")
ok(len([m for m in data.misconceptions().values() if m["conceptCode"].startswith("MATH-2022-CAL1-")]) == 33
   and len([c for c in ref["concepts"] if c.startswith("MATH-2022-CAL1-")]) == 17, "미적분Ⅰ: 오개념 33개 · 참고자료 개념 17개 그대로")

o = {"hints": ["극한값이 3이 되려면 분자가 0으로 가야 해요.", "b", "c"]}
ck = checks.Checker(); checks.check_hint_leak(o, "3", ck, "$\\lim_{x\\to1}\\frac{x^2+ax+b}{x-1}=3$일 때 a-b의 값")
ok(ck.results[0]["passed"], "C6: 문제 조건의 값(극한값 3)을 인용한 힌트는 노출 아님 (P02_V4 오탐 수정)")
o = {"hints": ["답은 3이에요", "b", "c"]}
ck = checks.Checker(); checks.check_hint_leak(o, "3", ck, "$\\lim_{x\\to1}\\frac{x^2+ax+b}{x-1}=3$일 때 a-b의 값")
ok(not ck.results[0]["passed"], "C6: 그래도 '답은 3'은 잡음")

v7_item, v7_ev, v7_key = case("P08_V7")
v7 = {"summary": {"headline": "결과는 맞아요. 넓이 공식 대신 교과서 방법도 써 보세요.", "nextAction": "t=1부터 3까지 적분을 직접 계산해 보세요."},
      "strengthNote": "", "diagnoses": [{"errorType": "METHOD_SCOPE", "blockId": v7_item["student_blocks"][1]["block_id"],
      "studentQuote": "거리", "misconceptionId": None, "explanation": "1/6 공식은 교과서 밖이에요."}],
      "hints": ["a", "b", "c"], "modelFeedback": None, "visual": None}
client = AIClient(mock=True, mock_responder=lambda n: copy.deepcopy(v7))
res = feedback.build_feedback(v7_item, v7_ev, answer_key=v7_key, client=client)[0]
ok(res["diagnoses"] and check(res, "C2_CONSISTENT")["passed"], "C2: 넓이 공식(AREA_FORMULA) 풀이의 METHOD_SCOPE 진단 허용 (P08_V7 오탐 수정)")

print("7. AI 실패 시")
from ai_client import AIOutputInvalid  # noqa: E402
client = AIClient(mock=True, mock_responder=lambda n: {"wrong": 1})
res, info = feedback.build_feedback(item, ev, answer_key=key, client=client)
ok("AI_FAILED_FALLBACK" in res["flags"] and res["needsReview"], "형식 틀린 응답 → 기본 첨삭 + 검토")

print("8. 42건 일괄 (가짜 응답)")
r = subprocess.run([sys.executable, str(HERE / "run_feedback.py")], capture_output=True, text=True, env={**__import__("os").environ, "AI_MOCK": "1"})
ok("42건 · 검사 전부 통과 42건" in r.stdout, "변형 42건 모두 07 스키마·검사 통과")

print("9. 서버 워커 연결 (worker_adapter.run_feedback)")
import worker_adapter as wa  # noqa: E402
import pipeline as pl  # noqa: E402
SCH = HERE.parents[1] / "03_JSON_Schema" / "examples"
tr01 = json.loads((SCH / "01_transcription.confirmed_v2.example.json").read_text(encoding="utf-8"))
ev02 = json.loads((SCH / "02_evaluation_result.completed.example.json").read_text(encoding="utf-8"))
ev02["evaluation"]["itemIndex"] = 0
_bid = tr01["items"][0]["studentBlocks"][0]["blockId"]
for _c in ev02["evaluation"]["criteria"] + ev02["evaluation"]["errors"]:
    _c["evidenceBlockIds"] = [_bid]
_item = pl.from_api_transcription(tr01)["items"][0]
_cl = AIClient(mock=True, mock_responder=lambda n: feedback.mock_output(_item, ev02["evaluation"], None))
_r = wa.run_feedback(tr01, [{"itemIndex": 0, "evaluation": ev02, "rawOutput": {"solved_steps": {"answer": "5"}}},
                            {"itemIndex": 1, "evaluation": {"status": "FAILED", "evaluation": None}}], client=_cl)
ok(_r["results"][0]["status"] == "COMPLETED" and _r["results"][0]["feedback"]["contractVersion"] == "FEEDBACK_20261101"
   and _r["results"][1]["status"] == "SKIPPED", "서버 01·02 형식 그대로 넣으면 첨삭 07, 실패한 평가는 건너뜀")

print(f"\n{passed}개 통과, {failed}개 실패")
sys.exit(1 if failed else 0)
