import json,zlib,time,hashlib,random,sys
from pathlib import Path
from app.kernel.compute.crystal_tongue import compile_crystal_tongue,parse_crystal_tongue
from app.kernel.compute.crystal_tongue_codebook import shared_codebook,clear_shared_codebooks,decode_suffix,CrystalTongueCodebook,CodebookEntry

def wire(x): return json.dumps(x,sort_keys=True,separators=(',',':')).encode()
def sha(x): return hashlib.sha256(x).digest()
def run(n,unique,length,rep):
    rng=random.Random(rep); pool=[''.join(rng.choices('abcdefghijklmnopqrstuvwxyz',k=length)) for _ in range(unique)]
    irs=[compile_crystal_tongue(dict(task_family='normalize',failure='KeyError',symbol='parse',old=pool[i%unique],rules=['strip','lower'],constraints=['one_file'],verify='pytest')) for i in range(n)]
    lanes=['json','c1','zlib','c2_cold','c2_delta','c2_delta_zlib']; rng.shuffle(lanes)
    for lane in lanes:
        clear_shared_codebooks(); sent={}; received={}; total=0; enc=dec=0; peak=0
        for ir in irs:
            t=time.perf_counter_ns(); raw=wire(ir.to_dict())
            if lane=='json': body=raw
            elif lane=='c1': body=ir.encode().encode()
            elif lane=='zlib': body=zlib.compress(raw)
            else:
                book,_,_=shared_codebook(ir,tokenizer_id='lab-byte-cost'); entries=[(e.field,e.code,e.value) for e in book.entries if lane=='c2_cold' or e.code not in sent]; sent.update({e[1]:e for e in entries}); body=wire([entries,book.encode(ir)])
                if lane.endswith('zlib'): body=zlib.compress(body)
            packet=sha(raw)+body; enc+=time.perf_counter_ns()-t; total+=len(packet)
            t=time.perf_counter_ns(); digest,body=packet[:32],packet[32:]
            if lane=='json': result=json.loads(body)
            elif lane=='c1': result=parse_crystal_tongue(body.decode()).to_dict()
            elif lane=='zlib': result=json.loads(zlib.decompress(body))
            else:
                if lane.endswith('zlib'): body=zlib.decompress(body)
                entries,suffix=json.loads(body)
                if lane=='c2_cold': received={}
                for f,c,v in entries:
                    if c in received and received[c]!=(f,c,v): raise ValueError('alias conflict')
                    received[c]=(f,c,v)
                result=decode_suffix(suffix,CrystalTongueCodebook(tuple(CodebookEntry(*e) for e in received.values()))).to_dict()
            assert sha(wire(result))==digest and wire(result)==raw
            dec+=time.perf_counter_ns()-t; peak=max(peak,len(received))
        yield dict(n=n,unique=unique,length=length,rep=rep,lane=lane,bytes=total,encode_ns=enc,decode_verify_ns=dec,receiver_entries=peak,ok=True)

def main():
    out=Path(sys.argv[1]); out.mkdir(); rows=[]
    with (out/'trials.jsonl').open('w') as f:
        for n in (32,256,1024):
            for u in (1,8,32):
                for length in (32,256):
                    for rep in range(3):
                        for row in run(n,u,length,rep):
                            rows.append(row); f.write(json.dumps(row)+'\n'); f.flush()
    summary={l:{k:sum(r[k] for r in rows if r['lane']==l) for k in ('bytes','encode_ns','decode_verify_ns')} for l in sorted({r['lane'] for r in rows})}; result=dict(trials=len(rows),verified=sum(r['ok'] for r in rows),lanes=summary); (out/'summary.json').write_text(json.dumps(result,indent=2)); print(json.dumps(result,indent=2))
if __name__=='__main__': main()
