"""Validate model rankings and aggregate with deterministic anonymous-ID tie-break."""
import argparse, hashlib, json, re
from datetime import datetime, timezone
from pathlib import Path
LOG = Path(__file__).resolve().parent

def load_submission(path, ids):
    data=json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data,dict) or set(data)!={"ranking","factors"}: raise ValueError("JSON must contain exactly ranking and factors")
    ranking=data["ranking"]
    if not isinstance(ranking,list) or len(ranking)!=len(ids): raise ValueError("ranking must list all IDs")
    if any(not isinstance(x,dict) or set(x)!={"id","rank"} for x in ranking): raise ValueError("ranking row schema invalid")
    got=[x["id"] for x in ranking]
    if set(got)!=ids or len(set(got))!=len(got): raise ValueError("missing, duplicate, or unexpected IDs")
    if any(type(x["rank"]) is not int for x in ranking) or sorted(x["rank"] for x in ranking)!=list(range(1,len(ids)+1)):
        raise ValueError("rank values must be unique integers 1..N")
    factors=data["factors"]
    if not isinstance(factors,dict) or set(factors)!=ids: raise ValueError("factors must contain each ID exactly once")
    if any(not isinstance(v,str) or len(v)>500 or re.search(r"[<>`]",v) for v in factors.values()): raise ValueError("unsafe or oversized factor")
    return {x["id"]:x["rank"] for x in ranking},factors

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--business",nargs="+",required=True); ap.add_argument("--direct",nargs="+",required=True); ap.add_argument("--freeze-kst",required=True); a=ap.parse_args()
    freeze=datetime.fromisoformat(a.freeze_kst)
    if freeze.utcoffset() is None or freeze.utcoffset().total_seconds()!=32400: raise SystemExit("freeze timestamp must include +09:00")
    manifest=json.loads((LOG/"027_manifest.json").read_text(encoding="utf-8"))
    ids=set(manifest["input_order"])
    out={"freeze_kst":freeze.isoformat(),"freeze_utc":freeze.astimezone(timezone.utc).isoformat(),
         "manifest_sha256":hashlib.sha256((LOG/"027_manifest.json").read_bytes()).hexdigest(),"arms":{}}
    for arm,paths in (("business",a.business),("direct",a.direct)):
        if len(paths) not in (2,3): raise SystemExit("each arm requires 2 or 3 independent model JSON files")
        models=[]
        for i,p in enumerate(paths,1):
            ranks,factors=load_submission(p,ids); models.append({"model_slot":i,"input_sha256":hashlib.sha256(Path(p).read_bytes()).hexdigest(),"ranks":ranks,"factors":factors})
        mean={i:sum(m["ranks"][i] for m in models)/len(models) for i in sorted(ids)}
        ordered=sorted(ids,key=lambda i:(mean[i],i))
        out["arms"][arm]={"valid_models":len(models),"models":models,"mean_rank":mean,"aggregate_order":ordered,"top3":ordered[:3],"top5":ordered[:5],"tie_break":"anonymous ID ascending"}
    p=LOG/"027_aggregate_result.json"; p.write_text(json.dumps(out,ensure_ascii=True,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({k:{"top3":v["top3"],"top5":v["top5"]} for k,v in out["arms"].items()},ensure_ascii=True,indent=2))
if __name__=="__main__": main()
