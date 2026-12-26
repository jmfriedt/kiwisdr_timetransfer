import numpy as np, pandas as pd, reedsolo
rs=reedsolo.RSCodec(15,nsize=31,c_exp=5,prim=0x29,fcr=1,generator=2)
br=lambda v:int(format(int(v),'05b')[::-1],2)
T=0.0599
d=pd.read_csv('ninth_pulse_symbols.csv')
def decode(word,eras):  # word: 24 received symbols after coset removal
    c=[br(v) for v in word]; full=c[:9]+[0]*7+c[9:]
    ep=[i if i<9 else i+7 for i in eras]
    try: msg,cw,err=rs.decode(bytearray(full),erase_pos=ep)
    except Exception: return None
    cw=list(cw)
    if any(cw[9:16]): return None
    out=[br(v) for v in cw[:9]+cw[16:]]
    return out, sum(a!=b for i,(a,b) in enumerate(zip(out,word)) if i not in eras)
def stream(st):
    s=d[d.station==st]; t=s.gps_sec_of_week.values
    g=np.round((t-t[0])/T).astype(int)
    n=g.max()+1; sym=np.zeros(n,int); ok=np.zeros(n,bool); sus=np.zeros(n,bool)
    sym[g]=s.symbol; ok[g]=True; sus[g]=s.suspect==1
    return sym,ok,sus,t[0]

# Frame search: 24 symbols per message, coset (symbol index) removed mod 32
for st in ('master','secondary_1','secondary_2'):
    sym,ok,sus,t0=stream(st); best=[]
    for off in range(24):
        good=[]
        for a in range(off,len(sym)-23,24):
            er=[i for i in range(24) if not ok[a+i] or sus[a+i]]
            if len(er)>15: continue
            r=decode([(sym[a+i]-i)%32 for i in range(24)],er)
            if r and 2*r[1]+len(er)<=15: good.append(''.join(format(v,'05b') for v in r[0][:9]))
        if len(good)>len(best): best=good
    for b in best: print(st,b[:4],b[4:7],b[7],int(b[8:14],2),int(b[14:],2))
