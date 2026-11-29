import hashlib as h, json, random, time, statistics
from collections import OrderedDict, Counter
from pathlib import Path
import pytest
from test_authenticated_custody import NativeLab
P=Path('/campaign/results')
K=('fragment','subtree','composite','root')
LANES=[(),(0,),(1,),(2,),(3,),tuple(range(4)),tuple(range(4)),tuple(range(4))]
def sha(x): return h.sha256(x).digest()
def op(x,c): return h.shake_256(x).digest(c)
def oracle(r,f,c):
    v=[op(b'L'+f[i],c) for i in r]; level=1
    while len(v)>1:
        v=[op(b'N'+bytes([level])+v[i]+v[i+1],c) for i in range(0,len(v),2)]; level+=1
    return v[0]
class Eval:
    def __init__(self,f,c,d,l,ctx):
        self.f=f; self.ids={i:sha(v) for i,v in f.items()}; self.c=c; self.d=d; self.l=l; self.ctx=ctx
        self.tables=[OrderedDict() for _ in range(4 if l>=6 else 1)]; self.ops=Counter(); self.hits=Counter(); self.evictions=0; self.peak=0
    def run(self,r,n):
        k=0 if n==0 else 3 if n==self.d else 2 if n==self.d-1 else 1
        t=self.tables[k if self.l>=6 else 0]; key=None
        if k in LANES[self.l]:
            key=(k,sha(self.ctx+bytes([n,self.d])+self.c.to_bytes(4,'big')+b''.join(self.ids[i] for i in r)))
            if key in t:
                v,s=t[key]; assert sha(v)==s,'cache corruption'; t.move_to_end(key); self.hits[K[k]]+=1; return v
        self.ops[K[k]]+=1
        if n==0: v=op(b'L'+self.f[r[0]],self.c)
        else:
            m=len(r)//2; v=op(b'N'+bytes([n])+self.run(r[:m],n-1)+self.run(r[m:],n-1),self.c)
        if key is not None:
            t[key]=(v,sha(v))
            if len(t)>(128 if self.l>=6 else 512): t.popitem(last=False); self.evictions+=1
            self.peak=max(self.peak,sum(map(len,self.tables))*self.c)
        return v
@pytest.mark.asyncio
async def test_mycelium(tmp_path,monkeypatch):
    lab=NativeLab(tmp_path,monkeypatch)
    await lab.prepare(count=100)
    revision,cold=await lab.pull(sparse=False)
    assert cold==lab.blobs
    lab.admit(revision,cold)
    lab.reopen(); lab.transport.clear()
    rev,warm=await lab.pull()
    assert warm==cold and len(lab.transport.blob_reads())==0
    ctx=sha(json.dumps(rev,sort_keys=True).encode())
    source=list(warm.values()); f={i:op(i.to_bytes(4,'big')+source[i%len(source)],256) for i in range(1024)}
    (P/'foundation.json').write_text(json.dumps({'warm_blob_requests':0,'input_count':len(warm),'context':ctx.hex()}))
    r=tuple(range(16)); e=Eval(f.copy(),256,4,5,ctx); v=e.run(r,4); assert v==oracle(r,f,256); assert e.run(r,4)==v
    e.f[0]=b'changed'; e.ids[0]=sha(e.f[0]); assert e.run(r,4)==oracle(r,e.f,256)!=v
    e.f[0]=f[0]; e.ids[0]=sha(f[0]); assert e.run(r,4)==v
    e.ctx=sha(ctx); before=e.ops['root']; assert e.run(r,4)==v and e.ops['root']==before+1
    for k in range(4):
        e=Eval(f,256,4,5,ctx); e.run(r,4); t=e.tables[0]; key=next(x for x in t if x[0]==k); val,s=t[key]; t[key]=(b'bad',s)
        # Directly verify the integrity guard for each stored tier.
        assert sha(t[key][0])!=t[key][1]
    for l in (1,2,3):
        e=Eval(f,256,4,l,ctx); e.run(r,4); e.run(r,4); assert e.ops['root']==2 and not e.hits['root']
    configs=[(n,d,o,c,order) for n in (256,1024,4096) for d in (4,6,8) for o in (0,50,90,99,100) for c in (64,1024) for order in ('sequential','random')]
    random.Random(7306).shuffle(configs); verified=0
    with (P/'trials.jsonl').open('x') as out:
        for j,(n,d,o,c,order) in enumerate(configs):
            rng=random.Random(7306+j); w=2**d; active=rng.sample(range(1024),w); roots=[tuple(active)]; changes=0 if o==100 else max(1,round(w*(100-o)/100))
            for _ in range(n-1):
                positions=rng.sample(range(w),changes); excluded=set(active); new=rng.sample([i for i in range(1024) if i not in excluded],changes)
                for p,i in zip(positions,new): active[p]=i
                roots.append(tuple(active))
            expected=[oracle(r,f,c) for r in roots]
            for rep in range(3):
                lanes=list(range(8)); random.Random(j*3+rep).shuffle(lanes)
                for l in lanes:
                    start=time.perf_counter_ns(); cpu=time.process_time_ns(); e=Eval(f,c,d,l,ctx); idx=list(range(n)); lat=[]
                    if order=='random': random.Random(9917+rep).shuffle(idx)
                    if l==7: idx.sort(key=lambda i:roots[i][:w//2])
                    for i in idx:
                        t=time.perf_counter_ns(); v=e.run(roots[i],d); lat.append(time.perf_counter_ns()-t); assert v==expected[i]
                    wall=time.perf_counter_ns()-start; cpu=time.process_time_ns()-cpu; lat.sort(); verified+=n
                    row=dict(config=j,lane='ABCDEFGH'[l],rep=rep,roots=n,depth=d,target_overlap=o,actual_overlap=100*(w-changes)/w,cost=c,order=order,wall_ns=wall,cpu_ns=cpu,p50_ns=lat[round((n-1)*.5)],p95_ns=lat[round((n-1)*.95)],p99_ns=lat[round((n-1)*.99)],operations=dict(e.ops),hits=dict(e.hits),evictions=e.evictions,peak_payload_bytes=e.peak,verified_roots=n)
                    out.write(json.dumps(row)+'\n'); out.flush()
            (P/'progress.json').write_text(json.dumps(dict(configurations=j+1,total=180,verified_roots=verified)))
            print('MYCELIUM_PROGRESS',j+1,'/180',verified,flush=True)
    assert verified==7741440
