"""Offline, paired worker-adapter benchmark. No live mode; JSONL rows are individual runs."""
import argparse
import csv
import json
import math
import os
import resource
import statistics
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import UUID


def summary(paths):
    writer = None
    for path in paths:
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for n,c in sorted({(r["pages"],r["concurrency"]) for r in rows}):
            cell = [r for r in rows if (r["pages"],r["concurrency"])==(n,c)]
            def med(nums): return round(statistics.median(nums),4)
            def p95(nums): return round(sorted(nums)[math.ceil(.95*len(nums))-1],4)
            wall = [r["transcription_s"] for r in cell]
            provider = [t for r in cell for t in r["mock_page_calls_s"]]
            line = dict(arm=path.stem,pages=n,concurrency=c,samples=len(cell),p50_s=med(wall),p95_s=p95(wall),
                        wall_per_page_s=med(x/n for x in wall),page_call_p50_s=med(provider),page_call_p95_s=p95(provider),
                        through_eval_s=med(r["through_evaluation_s"] for r in cell),
                        cpu_s=med(r["cpu_s"] for r in cell),process_peak_kib=max(r["process_highwater_kib"] for r in cell),
                        load_render_s=med(r["stages_s"]["load_render"] for r in cell),
                        preprocess_s=med(r["stages_s"]["preprocess"] for r in cell),merge_s=med(r["stages_s"]["merge"] for r in cell),
                        calls_per_run=len(provider)//len(cell),review_calls=sum(len(r["mock_page_calls_s"])-n for r in cell),
                        billed_usd=0,real_tokens="NA")
            if writer is None:
                writer=csv.DictWriter(sys.stdout,fieldnames=line.keys(),lineterminator="\n")
                writer.writeheader()
            writer.writerow(line)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--pages", type=int, choices=(1, 3, 5, 10, 20), nargs="+", default=[1, 3, 5, 10, 20])
    parser.add_argument("--concurrency", type=int, choices=(1, 2, 4, 8), nargs="+")
    parser.add_argument("--summary", type=Path, nargs="+", help="summarize existing JSONL runs to CSV")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--delay-ms", type=int, default=240)
    args = parser.parse_args()
    if args.summary:
        summary(args.summary)
        return
    if not args.concurrency:
        parser.error("--concurrency is required for measurements")
    os.environ["AI_MOCK"] = "1"
    sys.path.insert(0, str(args.repo.resolve() / "12_코드" / "pipeline"))
    import cv2
    import pymupdf
    import worker_adapter as wa
    import transcribe as tr

    cv2.setNumThreads(1)
    if hasattr(tr, "CHUNK"):
        tr.CHUNK = 1  # What the pinned server actually used (not the legacy CLI batch of five).
    meta = dict(zip(("submissionId", "transcriptionId", "evaluationId"), (str(UUID(int=n)) for n in (1, 2, 3))))

    def fixture(n):
        with pymupdf.open() as d:
            for i in range(n):
                p = d.new_page(width=420, height=595)
                p.insert_text((42, 60), f"1. (continued)  --  sheet {i+1}", fontsize=16)
                for j in range(5):
                    p.insert_text((48, 120 + 50*j), "f(x)=x^3-3x^2-9x+k", fontsize=15)
            return [{"fileId": str(UUID(int=4)), "mimeType": "application/pdf", "content": d.tobytes()}]

    def run(files, c):
        client = wa.make_client(mock=True)
        client.transcription_concurrency = c
        calls = []
        stage = {}
        lock = threading.Lock()
        original = client.ask_json

        def mock_call(name, *a, **kw):
            start = time.perf_counter()
            time.sleep(args.delay_ms / 1000)
            output, info = original(name, *a, **kw)
            if name == "transcription":
                # One continuing labelled solution. Same evaluation load for every comparison.
                output["items"][0]["printed_blocks"] = []
            with lock:
                calls.append((name, time.perf_counter() - start))
            return output, info

        def timed(fn, key):
            def wrapper(*a, **kw):
                start = time.perf_counter()
                try:
                    return fn(*a, **kw)
                finally:
                    with lock:
                        stage[key] = stage.get(key, 0) + time.perf_counter() - start
            return wrapper

        client.ask_json = mock_call
        with ExitStack() as stack:
            stack.enter_context(patch("urllib.request.urlopen", side_effect=AssertionError("network disabled")))
            for obj, attr, label in ((wa, "load_pages", "load_render"), (tr, "prepare_image", "preprocess"),
                                     (tr, "merge_chunks", "merge")):
                stack.enter_context(patch.object(obj, attr, timed(getattr(obj, attr), label)))
            cpu, start = time.process_time(), time.perf_counter()
            result = wa.run_transcription(files, meta, client=client)
            wall = time.perf_counter() - start
            if not result["ok"]:
                raise RuntimeError(result["failure"]["error"]["errorCode"])
            evaluation = wa.run_evaluation(result["transcription"], None, client=client)
            if not evaluation["results"] or any(r["status"] != "COMPLETED" for r in evaluation["results"]):
                raise RuntimeError("mock evaluation failed")
            total = time.perf_counter() - start
        timings = result.get("metrics", {})
        return dict(transcription_s=wall, through_evaluation_s=total, cpu_s=time.process_time()-cpu,
                    process_highwater_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    stages_s=stage, mock_page_calls_s=[t for name,t in calls if name == "transcription"],
                    evaluation_calls=sum(name == "evaluation" for name,_ in calls),
                    metrics=timings, billed_usd=0, real_tokens=None)

    run(fixture(1), 1)  # Exclude imports, schema and grader initialisation from both arms.
    for n in args.pages:
        files = fixture(n)
        for c in args.concurrency:
            for k in range(args.repeat):
                print(json.dumps(dict(pages=n, concurrency=c, rep=k+1, mock_delay_ms=args.delay_ms,
                                      **run(files, c)), separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
