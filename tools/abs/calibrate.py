"""Iterate the rep-line fit so the engine's own 0% CPR run reproduces the printed note run-off."""
import sys, json, copy
import numpy as np
import os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent)); import gate
import ffelp
from scipy.optimize import nnls
eng=gate.Engine(os.environ.get('GATE_ENGINE','http://127.0.0.1:5200'))

def doc_points(f):
    cutoff=ffelp.d(f['cutoff']); out=[]
    for i,ym in enumerate(f['decrement_dates']):
        y,m=map(int,ym.split('-'))
        notes=sum(c['balance']*f['decrement'][c['name']]['0'][i]/100 for c in f['classes'])
        out.append((f"{y:04d}-{m:02d}", ffelp.months_between(cutoff, ffelp.dt.date(y,m,1))-1, notes))
    return out

def engine_paths(run):
    sc=run['scenarios'][0]
    col=eng.post('CalcCollateral', gate.merge(run['calcCollateral'], sc.get('calcCollateral')))
    body=gate.merge(run['waterfall'], sc.get('waterfall')); body['collateralCashflows']=col['cashflows']
    res=eng.post('Waterfall', body)
    notes={}
    names=[c for c in res['trancheCashflows'] if c not in('RESERVE','CERTIFICATE') and not c.endswith('Fee')]
    for c in names:
        for r in res['trancheCashflows'][c]:
            notes[r['cashflowDate'][:7]]=notes.get(r['cashflowDate'][:7],0)+r['balance']
    return notes, col['cashflows']

def call_offsets(f, colcf):
    """Months between each speed's call in the engine and its printed expected maturity. The pool
    at a constant CPR is the 0% loans times the survival (the capitalized interest account's cash
    is released before any call): the call is paid after the first collection month that ends
    below the threshold (month tc + 1 for a printed expected maturity in month tc + 1 + 1)."""
    thr=f['pool']*f['cleanup_pct']/100; out={}
    bal=np.array([r['balance'] for r in colcf]); ts=np.arange(1,len(bal)+1)
    loans=bal-ffelp.cap_int_after(f,ts)
    for c,em in (f.get('expected_maturity') or {}).items():
        sv=(1-float(c)/100)**(1/12)
        below=np.nonzero(loans*sv**ts<thr)[0]
        if not len(below): continue
        y,m=int(em[:4]),int(em[5:7]); tc=ffelp.months_between(ffelp.d(f['cutoff']),ffelp.dt.date(y,m,1))-1
        out[c]=int(ts[below[0]])-(tc+1)
    return out

def calibrate(f, iters=6, verbose=True):
    pts=doc_points(f)
    k=np.array([ffelp.note_to_pool_ratio(f, ffelp.d(f['first_dist']))]*len(pts))
    cands=ffelp.candidate_lines(); best=None
    for it in range(iters):
        ts=np.array([p[1] for p in pts]); notes=np.array([p[2] for p in pts])
        # The notes stand against the loans and the capitalized interest account's cash.
        pool=notes/k-ffelp.cap_int_after(f,ts); keep=pool>=f['pool']*f['cleanup_pct']/100
        # The printed 0% expected maturity is the clean-up call: the pool reaches the threshold
        # in the collection period before it (the engine pays the call at the distribution after
        # the period whose end balance is at or below the threshold: months tc and tc + 1 here).
        # Every speed's printed expected maturity is its call, and the pool at a constant CPR is the
        # 0% pool times the survival (1 - CPR)^(t/12): each one pins the 0% pool in the tail, where
        # the notes say little about the pool (below 40% of the Initial Pool Balance the Adjusted
        # Pool Balance drops the reserve, which the engine's one OC target does not run).
        thr=f['pool']*f['cleanup_pct']/100
        for c,em in (f.get('expected_maturity') or {}).items():
            y,m=int(em[:4]),int(em[5:7]); tc=ffelp.months_between(ffelp.d(f['cutoff']),ffelp.dt.date(y,m,1))-1
            sv=(1-float(c)/100)**(1/12)
            ts=np.append(ts,[tc,tc+1]); pool=np.append(pool,[thr*1.003/sv**tc, thr*0.997/sv**(tc+1)]); keep=np.append(keep,[True,True])
        A=np.stack([ffelp.line_balance(m,io,f['borrower_rate'],ts[keep]) for m,io in cands],axis=1)
        A=np.vstack([A,50*np.ones(len(cands))]); b=np.concatenate([pool[keep]/f['pool'],[50.0]])
        w,_=nnls(A,b); w/=w.sum()
        lines=[(m,io,f['pool']*wi) for (m,io),wi in zip(cands,w) if wi*f['pool']>1]
        ffelp.fit_replines=lambda f,_l=lines: _l
        run=ffelp.build_run(f)
        en,colcf=engine_paths(run)
        # engine pool at the same points: pool after t months at 0% (level pay)
        poolfit=np.array([sum(bal*ffelp.line_balance(m,io,f['borrower_rate'],np.array([p[1]]))[0] for m,io,bal in lines) for p in pts])
        ek=np.array([en.get(p[0],np.nan) for p in pts])/(poolfit+ffelp.cap_int_after(f,[p[1] for p in pts]))
        err=[(p[0],round(en.get(p[0],0)/1e6,2),round(p[2]/1e6,2)) for p in pts]
        worst=max(abs(a-b) for _,a,b in err if b>0)
        off=call_offsets(f,colcf)
        if verbose: print(it, 'max note err $M', worst, 'call months off', off)
        # The ratio update can overshoot (a first distribution that folds several collection months
        # moves with the fit): keep the iteration whose calls land on the printed expected maturities,
        # then whose notes came closest to the printed ones.
        key=(sum(abs(o) for o in off.values()),worst)
        if best is None or key<best[0]: best=(key,run)
        k=np.where(np.isfinite(ek)&(ek>0.5),ek,k)
    return best[1]
if __name__=='__main__':
    f=json.load(open(sys.argv[1])); run=calibrate(f)
    open(sys.argv[2],'w').write(json.dumps(run,indent=1))
