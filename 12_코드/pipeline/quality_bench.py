"""Generate original synthetic pages, score a 01 payload, or replay scripted readings. No live mode."""
import argparse
import base64
from collections import Counter
from difflib import SequenceMatcher
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
TRUTH = json.loads((HERE / "fixtures/math_pages.json").read_text(encoding="utf8"))


def draw(row):
    from matplotlib import mathtext
    from PIL import Image, ImageDraw, ImageFilter
    img = Image.new("RGB", (930, 1200), "white")
    pen = ImageDraw.Draw(img)
    style = row["style"]
    pen.text((45, 50), ("continued: " if style == "continued" else "") + row["label"] + ".", fill="black", font_size=36)
    for i, line in enumerate(([row["printed"]] if "printed" in row else []) + row["steps"]):
        y = 145 + 220*i
        color = "#b1aaa8" if style == "faint" else "#20469c" if style == "blue" or style == "mixed" and i else "#202028"
        if style == "matrix":
            pen.text((70,y+20),"A =",fill=color,font_size=43)
            for at, cell in [((175,y),"1"),((238,y),"0"),((162,y+50),"-2"),((238,y+50),"3")]:
                pen.text(at,cell,fill=color,font_size=35)
            pen.arc((145,y-5,175,y+98),85,275,fill=color,width=3)
            pen.arc((266,y-5,295,y+98),-90,90,fill=color,width=3)
        else:
            buf = io.BytesIO()
            mathtext.math_to_image(line[line.index("$"):], buf, dpi=230, format="png", color=color)
            glyph = Image.open(buf).convert("RGB")
            glyph.thumbnail((800,180))
            img.paste(glyph,(80,y))
            if style == "correction" and i == 0:
                pen.line((76,y+glyph.height//2,90+glyph.width,y+glyph.height//2-5),fill="#943235",width=4)
    if style == "graph":
        pen.line((120,830,720,830),fill="black",width=3)
        pen.line((250,920,250,410),fill="black",width=3)
        pen.line((250,830,350,630),fill="#2453aa",width=4)
        pen.ellipse((345,625,355,635),fill="black")
        for at, text in [((357,585),"A (1,2)"),((704,842),"x"),((208,405),"y")]:
            pen.text(at,text,fill="black",font_size=29)
    if style == "faint":
        img=img.rotate(.8,fillcolor="white").filter(ImageFilter.GaussianBlur(1.1))
    out=io.BytesIO()
    img.save(out,format="PNG")
    return out.getvalue()


def distance(a,b):
    last=list(range(len(b)+1))
    for x in a:
        row=[last[0]+1]
        for j,y in enumerate(b,1):
            row.append(min(row[-1]+1,last[j]+1,last[j-1]+(x!=y)))
        last=row
    return last[-1]


def tokens(expr):
    # Ignore typesetting size/spacing, never simplify, evaluate or rearrange operands.
    return [r"\frac" if t in (r"\dfrac",r"\tfrac") else t for t in re.findall(r"\\[A-Za-z]+|\\.|[^\s]",expr)
            if t not in (r"\left",r"\right",r"\,",r"\;")]


def skeleton(expr):
    return tuple(t if t.startswith("\\") or t in "{}^_()[]|&" else "#" for t in tokens(expr))


def score(api):
    observed={}
    for item in api["items"]:
        for b in item["studentBlocks"]:
            observed.setdefault(b["page"],[]).extend(b["content"].splitlines())
    counts=Counter()
    for i,row in enumerate(TRUTH,1):
        want,got=row["steps"],observed.pop(i,[])
        counts["missing_pages"]+=not got
        counts["steps"]+=len(want)
        counts["chars"]+=len("\n".join(want))
        counts["char_errors"]+=distance("\n".join(want),"\n".join(got))
        counts["output_steps"]+=len(got)
        for tag,a,b,x,y in SequenceMatcher(None,want,got,autojunk=False).get_opcodes():
            counts["missing_steps"]+=max(0,(b-a)-(y-x))
            counts["inserted_steps"]+=max(0,(y-x)-(b-a))
            for j,ref in enumerate(want[a:b]):
                candidate=got[x+j] if x+j<y else ""
                r=re.findall(r"\$(.*?)\$",ref)
                h=re.findall(r"\$(.*?)\$",candidate)
                counts["formulas"]+=len(r)
                for k,expr in enumerate(r):
                    ht=h[k] if k<len(h) else ""
                    counts["exact"]+=tokens(expr)==tokens(ht)
                    counts["structure"]+=skeleton(expr)==skeleton(ht)
                    def symbols(s):return [t for t in tokens(s) if t.startswith("\\") or t in "+-=<>_^|"]
                    counts["symbols"]+=len(symbols(expr))
                    counts["symbol_errors"]+=distance(symbols(expr),symbols(ht))
                if a+j in row.get("wrong",[]):
                    counts["wrong"]+=1
                    counts["wrong_preserved"]+=tokens(ref)==tokens(candidate)
    counts["inserted_steps"]+=sum(len(v) for v in observed.values())
    counts["output_steps"]+=sum(len(v) for v in observed.values())
    def ratio(a,b):return round(counts[a]/max(1,b),4)
    return dict(counts=dict(counts),CER=ratio("char_errors",counts["chars"]),
                formula_exact=ratio("exact",counts["formulas"]),symbol_error=ratio("symbol_errors",counts["symbols"]),
                structure=ratio("structure",counts["formulas"]),step_omission=ratio("missing_steps",counts["steps"]),
                page_omission=ratio("missing_pages",len(TRUTH)),extra_steps=ratio("inserted_steps",counts["output_steps"]),
                wrong_preserved=ratio("wrong_preserved",counts["wrong"]),graph_review="manual; not scored")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",type=Path,default=HERE.parents[1])
    p.add_argument("--score",type=Path,help="score an existing 01 payload instead of scripted responses")
    p.add_argument("--images",type=Path,help="write generated PNGs here for visual inspection")
    args=p.parse_args()
    if args.score:
        print(json.dumps(score(json.loads(args.score.read_text())),ensure_ascii=False)); return
    os.environ["AI_MOCK"]="1"
    sys.path.insert(0,str(args.repo.resolve()/"12_코드/pipeline"))
    import cv2
    import pipeline as pl
    import pymupdf
    import transcribe as tr
    import preprocess as pp
    cv2.setNumThreads(1)
    if hasattr(tr,"CHUNK"):tr.CHUNK=1  # reproduce the pinned server's chunk size
    images=[draw(row) for row in TRUTH]
    if args.images:
        args.images.mkdir(parents=True,exist_ok=True)
        for row,image in zip(TRUTH,images):
            (args.images/(row["id"]+".png")).write_bytes(image)
    preps=[tr.prepare_image(s) for s in images]
    index={hashlib.sha256(b["jpeg"]).digest():i for i,b in enumerate(preps)}
    if hasattr(tr,"Options"):
        for i in (1,4,6):
            index[hashlib.sha256(tr.prepare_image(images[i],detail=True)["jpeg"]).digest()]=i
    calls=Counter()
    client=pl.make_client(mock=True)
    client.transcription_concurrency=2
    if hasattr(tr,"Options"):client.transcription_options=tr.Options(review_pages=3)
    def scripted(name,system,content,validate,**kw):
        i=index[hashlib.sha256(base64.b64decode(content[1]["source"]["data"])).digest()]
        calls[i]+=1
        row=TRUTH[i]
        steps=list(row["steps"])
        if calls[i]==1 and i==1:
            return {"quality_flags":[],"items":[]},{"usage":{}}
        if calls[i]==1 and i==4:steps[0]=steps[0].replace(r"\to0}",r"\to0")
        if calls[i]==1 and i==6:steps[0]="[판독 불가: 분모]"
        item=dict(item_label=row["label"],printed_blocks=[],student_blocks=[
            dict(block_id=f"p1-b{k+1}",page=1,content=s,low_confidence="판독 불가" in s) for k,s in enumerate(steps)])
        if "printed" in row:item["printed_blocks"]=[dict(block_id="p1-b9",page=1,content=row["printed"])]
        return {"quality_flags":[],"items":[item]},{"usage":{}}
    client.ask_json=scripted
    with patch("urllib.request.urlopen",side_effect=AssertionError("offline only")):
        result,_,info=tr.transcribe(images,client,preps=preps)
    api=pl.to_api_transcription(result,[],[])
    data=dict(kind="scripted responses, not OCR accuracy",score=score(api),calls=sum(calls.values()),
              second_read_pages=sum(v>1 for v in calls.values()),pages=len(images),billed_usd=0)
    if hasattr(pp,"render_page"):
        with pymupdf.open() as doc:
            for image in images:
                pg=doc.new_page(width=446,height=576); pg.insert_image(pg.rect,stream=image)
            dpi_results={}
            for dpi in (150,200,300):
                t=time.perf_counter()
                rasters=[pp.render_page(pg,dpi=dpi,max_side=3400,quality=95) for pg in doc]
                dpi_results[dpi]=dict(seconds=time.perf_counter()-t,bytes=sum(map(len,rasters)))
            data["dpi"]=dpi_results
    print(json.dumps(data,ensure_ascii=False))


if __name__=="__main__":main()
