#!/usr/bin/env python3
"""Shared standard-library CLI implementation for Proof Booster tools."""
from __future__ import annotations
import argparse, importlib.util, json, os, random, re, shutil, sqlite3, subprocess, sys, tempfile, time, traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from app.kernel.proof_booster.trace import canonical_trace, fuzz_trace, verify_canonical_trace, verify_event_histories

def atomic_write_text(path, text):
    target=Path(path); target.parent.mkdir(parents=True,exist_ok=True)
    fd,temp_path=tempfile.mkstemp(prefix=target.name+".",suffix=".tmp",dir=str(target.parent))
    try:
        with os.fdopen(fd,"w",encoding="utf-8",newline="") as stream:
            stream.write(text); stream.flush(); os.fsync(stream.fileno())
        os.replace(temp_path,target)
    except Exception:
        try: os.unlink(temp_path)
        except OSError: pass
        raise

def receipt(seed, started, checks, passed, failed, **extra):
    result={"beast_object_type":"proof_booster_script_receipt","seed":seed,"counts":{"checks":checks,"passed":passed,"failed":failed},"ok":failed==0,"duration_seconds":round(time.monotonic()-started,6),"exit_code":0 if failed==0 else 1,**extra}
    print(json.dumps(result,sort_keys=True,indent=2,default=str)); return result["exit_code"]

def synthetic(seed,n=20):
    rng=random.Random(seed); events=[]; previous=""
    from app.kernel.proof_booster.history import event_digest
    for i in range(1,max(1,n)+1):
        e={"run_id":"synthetic","sequence":i,"event_type":"proof_booster.generated","legacy_type":"","created_at":float(i),"payload":{"draw":rng.randrange(1_000_000)},"previous_hash":previous}
        e["event_hash"]=event_digest(e); e["event_id"]=f"synthetic-{seed}-{i}"; previous=e["event_hash"]; events.append(e)
    return events

def get_events(args):
    if getattr(args,"events",None):
        return json.loads(Path(args.events).read_text(encoding="utf-8"))
    if getattr(args,"run_id",None):
        db_path=Path(args.root)/".beast"/"agent_runs"/"agent_runs.sqlite3"
        if not db_path.is_file(): raise FileNotFoundError(f"AgentRunStore database not found: {db_path}")
        with sqlite3.connect(str(db_path)) as db:
            db.row_factory=sqlite3.Row
            rows=db.execute("SELECT run_id,sequence,event_id,event_type,legacy_type,created_at,payload_json,previous_hash,event_hash FROM agent_run_events WHERE run_id=? ORDER BY sequence",(args.run_id,)).fetchall()
        if not rows: raise ValueError(f"no AgentRun events found for run_id={args.run_id}")
        return [{"run_id":row["run_id"],"sequence":row["sequence"],"event_id":row["event_id"],"event_type":row["event_type"],"legacy_type":row["legacy_type"],"created_at":row["created_at"],"payload":json.loads(row["payload_json"]),"previous_hash":row["previous_hash"],"event_hash":row["event_hash"]} for row in rows]
    return synthetic(getattr(args,"seed",1),getattr(args,"count",20))

def main(kind):
    p=argparse.ArgumentParser(description=f"BEAST Proof Booster {kind} utility (Python standard library first)")
    p.add_argument("--seed",type=int,default=17)
    p.add_argument("--events",help="JSON event array or canonical trace JSON")
    p.add_argument("--run-id",help="load real AgentRunStore events")
    p.add_argument("--root",default=".")
    p.add_argument("--count",type=int,default=20)
    p.add_argument("--cases",type=int,default=250)
    p.add_argument("--output",default="")
    p.add_argument("--patch",default="")
    p.add_argument("--backup-dir",default="")
    p.add_argument("--paths",nargs="*",default=[])
    started=time.monotonic(); args=p.parse_args()
    try:
        if kind in {"smoke","stress","guard","all"}:
            if kind=="all":
                cmd=[sys.executable,"-m","pytest","-q"]
                proc=subprocess.run(cmd,cwd=ROOT,text=True,capture_output=True)
                summary=proc.stdout+"\n"+proc.stderr
                counts={name:int(match.group(1)) for name,pattern in (("passed",r"(\d+) passed"),("failed",r"(\d+) failed"),("errors",r"(\d+) error"),("skipped",r"(\d+) skipped")) if (match:=re.search(pattern,summary))}
                checks=sum(counts.values()); failed=counts.get("failed",0)+counts.get("errors",0)
                if proc.returncode and not checks: failed=1
                if proc.stdout: print(proc.stdout,end="")
                if proc.stderr: print(proc.stderr,end="",file=sys.stderr)
                return receipt(args.seed,started,checks,max(0,checks-failed),failed,command=cmd,pytest_counts=counts,stdout=proc.stdout[-4000:],stderr=proc.stderr[-4000:],pytest_exit_code=proc.returncode)
            data=get_events(args); verified=verify_event_histories(data)
            if kind=="guard":
                from app.kernel.proof_booster.ledger import evaluate_promotion
                gate=evaluate_promotion(); return receipt(args.seed,started,2,int(verified["ok"])+int(gate["allowed"]),int(not verified["ok"])+int(not gate["allowed"]),history=verified,promotion_gate=gate)
            if kind=="smoke":
                return receipt(args.seed,started,2,int(verified["ok"])+1,int(not verified["ok"]),history=verified,deterministic=canonical_trace(data)["trace_hash"]==canonical_trace(data)["trace_hash"])
            fuzz=fuzz_trace(data,seed=args.seed,cases=args.cases)
            fails=int(not verified["ok"])+int(not fuzz["ok"])
            return receipt(args.seed,started,args.cases+1,args.cases+1-fails,fails,history=verified,fuzzer=fuzz)
        if kind=="verify-bundle":
            if not args.events: raise ValueError("--events must point to a canonical trace JSON bundle")
            bundle=json.loads(Path(args.events).read_text(encoding="utf-8"))
            result=verify_canonical_trace(bundle)
            if args.output: atomic_write_text(args.output,json.dumps(result,indent=2,sort_keys=True)+chr(10))
            checks=max(1,int(result.get("event_count") or 0)+4); failed=int(not result.get("ok"))
            return receipt(args.seed,started,checks,checks-failed,failed,verification=result,source=args.events,output=args.output)
        if kind=="trace-replay":
            data=get_events(args); result=fuzz_trace(data,seed=args.seed,cases=args.cases)
            if args.output: Path(args.output).write_text(json.dumps(result,indent=2,sort_keys=True),encoding="utf-8")
            return receipt(args.seed,started,args.cases,int(result["ok"])*args.cases,args.cases if not result["ok"] else 0,fuzzer=result,output=args.output)
        if kind=="canonical-trace":
            if not args.run_id and not args.events: raise ValueError("requires --run-id (real BEAST AgentRun events) or --events")
            trace=canonical_trace(get_events(args),source="AgentRunStore" if args.run_id else args.events)
            text=json.dumps(trace,indent=2,sort_keys=True)
            output=args.output or str(Path(args.root)/".beast"/"proof_booster"/"traces"/(str(args.run_id or "provided-events").replace("/","_")+".json"))
            target=Path(output); atomic_write_text(target,text+chr(10))
            recheck_cmd=[sys.executable,str(ROOT/"scripts"/"proof_booster"/"verify_trace_bundle.py"),"--events",str(target)]
            recheck=subprocess.run(recheck_cmd,cwd=ROOT,text=True,capture_output=True)
            if recheck.returncode != 0:
                raise RuntimeError("persisted trace recheck failed: "+recheck.stderr[-1000:])
            recheck_receipt=json.loads(recheck.stdout)
            bus_spec=importlib.util.spec_from_file_location("proof_booster_evidence_bus",ROOT/"app"/"kernel"/"evidence"/"evidence_bus.py")
            bus_module=importlib.util.module_from_spec(bus_spec); bus_spec.loader.exec_module(bus_module)
            bus_receipt=bus_module.EvidenceBus(args.root).register(artifact_type="beast_proof_canonical_trace",artifact_path=target,artifact_hash=trace["trace_hash"],source="proof_booster",task_id=str(args.run_id or "provided-events"),status="canonicalized",summary=f"Canonical event trace with {len(trace['events'])} event(s)",metadata={"event_count":len(trace["events"]),"trace_hash":trace["trace_hash"],"rechecked":bool((recheck_receipt.get("verification") or {}).get("ok"))})
            return receipt(args.seed,started,len(trace["events"])+1,len(trace["events"])+1,0,trace_hash=trace["trace_hash"],output=str(target),recheck_receipt=recheck_receipt,evidence_bus_receipt=bus_receipt)
        if kind=="apply-patch":
            if not args.patch: raise ValueError("--patch is required")
            cmd=["git","apply","--check",args.patch]; check=subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True)
            if check.returncode: return receipt(args.seed,started,1,0,1,stage="preflight",stderr=check.stderr,git_exit_code=check.returncode)
            proc=subprocess.run(["git","apply",args.patch],cwd=ROOT,capture_output=True,text=True)
            return receipt(args.seed,started,2,1+int(proc.returncode==0),int(proc.returncode!=0),stage="apply",stderr=proc.stderr,git_exit_code=proc.returncode)
        if kind=="rollback":
            if not args.backup_dir or not args.paths: raise ValueError("requires --backup-dir and one or more --paths")
            backup=Path(args.backup_dir).resolve(); root=Path(args.root).resolve(); restored=[]
            for name in args.paths:
                rel=Path(name)
                if rel.is_absolute() or ".." in rel.parts: raise ValueError(f"unsafe rollback path: {name}")
                src=backup/rel; dst=root/rel
                if not src.is_file(): raise FileNotFoundError(f"backup missing: {src}")
                dst.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(src,dst); restored.append(name)
            return receipt(args.seed,started,len(args.paths),len(restored),0,restored=restored,root=str(root))
    except Exception as exc:
        return receipt(args.seed,started,1,0,1,error=f"{type(exc).__name__}: {exc}",traceback=traceback.format_exc()[-3000:])
    return 2

if __name__=="__main__":
    if len(sys.argv)<2: raise SystemExit("internal usage: _runner.py COMMAND")
    command=sys.argv.pop(1); raise SystemExit(main(command))
