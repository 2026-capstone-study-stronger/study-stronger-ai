import base64
import copy
import io
import json
import sys
import threading
import unittest
import urllib.error
from uuid import uuid4
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transcribe as tr
from ai_client import AIClient, AIOutputInvalid
from page_requests import AICallFailed, Options, Run


def page(text, label="1", uncertain=False):
    return {"quality_flags": [], "items": [{"item_label": label, "printed_blocks": [], "student_blocks": [
        {"page": 1, "block_id": "p1-b1", "content": text, "low_confidence": uncertain}]}]}


class Wire:
    """Scripted urllib transport. No socket and no provider key; inspect actual image messages."""
    def __init__(self, script):
        self.script = {k: list(v) for k,v in script.items()}
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, req, timeout):
        body = json.loads(req.data)
        images = [b for b in body["messages"][0]["content"] if b["type"]=="image"]
        assert len(images)==1
        name = base64.b64decode(images[0]["source"]["data"]).decode()
        with self.lock:
            self.calls.append((name, body["model"], timeout))
            answer = self.script[name].pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return io.BytesIO(json.dumps({"content":[{"type":"text","text":answer if isinstance(answer,str)
                                                  else json.dumps(answer)}],"usage":{"output_tokens":3}}).encode())


def run(wire, names, *, options=None, cache=None, manifest=None):
    client = AIClient(mock=True, model="mock-base")
    # Exercise real JSON, HTTP error and retry handling through the in-memory wire only.
    client.mock = False
    client.key = None
    client.url = "https://offline.invalid"
    client.transcription_concurrency = 1
    preps = [dict(jpeg=n.encode(), quality_flags=[], has_ink=True, tokens_before=20, tokens_after=15) for n in names]
    with patch("urllib.request.urlopen", side_effect=wire), patch.object(tr, "prepare_image",
            side_effect=lambda n,**_: {**preps[names.index(n)], "jpeg":(n+"-detail").encode()}), patch(
            "page_requests.random.uniform", return_value=0):
        return tr.transcribe(names,client,preps=preps,manifest=manifest,run=Run(options or Options(), checkpoint=cache))


class QualityTests(unittest.TestCase):
    def test_detail_pdf_render_only_for_candidate_on_producer_thread(self):
        import pymupdf
        import preprocess as pp
        import worker_adapter as wa
        with pymupdf.open() as doc:
            for text in ("one","skip","three"):
                doc.new_page(width=220,height=240).insert_text((40,80),text,fontsize=28)
            files=[dict(fileId=str(uuid4()),mimeType="application/pdf",content=doc.tobytes(),pages=[3,1])]
        seen=[]
        renderer=pp.render_page
        def capture(p,**kwargs):
            seen.append((p.number,kwargs['dpi'],threading.get_ident()))
            return renderer(p,**kwargs)
        replies=iter([page("$1+1=3$"),{"quality_flags":[],"items":[]},page("$x=7$")])
        client=AIClient(mock=True,mock_responder=lambda _:next(replies))
        client.transcription_concurrency=1
        with patch.object(pp,'render_page',side_effect=capture):
            result=wa.run_transcription(files,{"submissionId":str(uuid4()),"transcriptionId":str(uuid4())},client=client)
        self.assertTrue(result['ok'])
        self.assertEqual([(p,dpi) for p,dpi,_ in seen],[(0,150),(2,150),(2,300)])
        self.assertEqual({tid for _,_,tid in seen},{threading.get_ident()})
        self.assertEqual([p['imageMimeType'] for p in result['pageImages']],['image/jpeg']*2)

    def test_429_and_malformed_json_retry_only_the_failed_page_and_bill_actual_attempts(self):
        error=urllib.error.HTTPError("offline",429,"limited",{"Retry-After":"0"},io.BytesIO())
        w=Wire({"a":[page("$1+1=3$")],"b":[error,"bad-json",page(r"$\frac{1}{2}$")]})
        reading,_,info=run(w,["a","b"],options=Options(retries=2))
        self.assertEqual([x[0] for x in w.calls],["a","b","b","b"])
        self.assertEqual(info["usage"],{"output_tokens":9})
        self.assertEqual(reading["items"][0]["student_blocks"][0]["content"],"$1+1=3$")
        self.assertEqual(info["calls"],4)

    def test_timeout_exhaustion_retry_after_deadline_and_permanent_failure(self):
        w=Wire({"a":[TimeoutError(),TimeoutError()]})
        with self.assertRaises(AICallFailed):
            run(w,["a"],options=Options(request_seconds=3))
        self.assertEqual([x[2] for x in w.calls],[3,3])
        for code,header in [(429,{"Retry-After":"1000"}),(401,{})]:
            w=Wire({"a":[urllib.error.HTTPError("offline",code,"failure",header,io.BytesIO())]})
            with self.assertRaises(AICallFailed):
                run(w,["a"])
            self.assertEqual(len(w.calls),1)

    def test_unreadable_or_damaged_page_only_rechecked_no_conflict_overwrite(self):
        bad = page(r"$\frac{1}{2$",uncertain=True)
        w=Wire({"a":[page("$2+2=5$")],"b":[bad],"b-detail":[page("$1/2$")]})
        reading,_,info=run(w,["a","b"],options=Options(review_model="mock-detail"))
        self.assertEqual([(x[0],x[1]) for x in w.calls],[("a","mock-base"),("b","mock-base"),("b-detail","mock-detail")])
        self.assertEqual(info["pages"][1]["status"],"conflict")
        b=reading["items"][0]["student_blocks"][-1]
        self.assertEqual(b["content"],bad["items"][0]["student_blocks"][0]["content"])
        self.assertTrue(b["low_confidence"])

    def test_empty_inked_page_recovers_or_fails_closed(self):
        empty={"quality_flags":["BLANK"],"items":[]}
        w=Wire({"a":[empty],"a-detail":[page(r"$x^2=5$")]})
        self.assertEqual(run(w,["a"])[2]["pages"][0]["status"],"recovered_empty")
        for n in [0,1]:
            with self.assertRaises(AIOutputInvalid):
                run(Wire({"a":[empty],"a-detail":[empty]}),["a"],options=Options(review_pages=n))
        w=Wire({"a":[page("$?$",uncertain=True)],"a-detail":[page("$?$",uncertain=True)],
                "b":[page("$?$",uncertain=True)]})
        self.assertEqual(run(w,["a","b"],options=Options(review_pages=1))[2]["calls"],3)

    def test_invalid_page_identity_retried_and_not_renumbered_into_a_valid_page(self):
        invalid=page("a"); invalid["items"][0]["student_blocks"][0]["page"]=2
        w=Wire({"a":[invalid,invalid]})
        with self.assertRaises(AIOutputInvalid):
            run(w,["a"])
        self.assertEqual(len(w.calls),2)

    def test_manifest_constrains_continuations_and_preserves_repeated_labels(self):
        parts=[page("a"),page("b",None),page("c"),page("d")]
        parts[1]["items"][0]["continues_previous"]=True
        manifest=[dict(fileId=f,pageInFile=n,mimeType="application/pdf")
                  for f,n in [("book",2),("book",3),("book",7),("other",1)]]
        output=tr.merge_chunks(parts,manifest)
        self.assertEqual([[b["content"] for b in i["student_blocks"]] for i in output["items"]],[["a","b"],["c"],["d"]])

    def test_same_label_and_identical_heading_only_deduplicate_print_not_handwriting(self):
        parts=[page("again") for _ in range(3)]
        for i,part in enumerate(parts):
            part["items"][0]["printed_blocks"]=[dict(block_id=f"p{i+1}-b2",page=i+1,content="Q" if i<2 else "new Q")]
        items=tr.merge_chunks(parts)["items"]
        self.assertEqual([(len(it["printed_blocks"]),len(it["student_blocks"])) for it in items],[(1,2),(1,1)])

    def test_failed_job_resumes_page_local_checkpoint_not_partial_success(self):
        saved={}
        class Cache:
            def load(self,profile): return copy.deepcopy(saved.get(profile,{}))
            def save(self,profile,idx,value): saved.setdefault(profile,{})[idx]=copy.deepcopy(value)
        cache=Cache()
        with self.assertRaises(AIOutputInvalid):
            run(Wire({"a":[page("first")],"b":["bad","bad"]}),["a","b"],cache=cache)
        w=Wire({"b":[page("second")]})
        reading,_,info=run(w,["a","b"],cache=cache)
        self.assertEqual(info["pages"][0]["status"],"cached")
        self.assertEqual(info["calls"],1)
        self.assertEqual([b["block_id"] for b in reading["items"][0]["student_blocks"]],["p1-b1","p2-b1"])


if __name__=="__main__":
    unittest.main()
