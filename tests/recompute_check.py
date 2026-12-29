"""Naive re-derivation of headline numbers, sharing no metric or ledger code with the pipeline."""
import math, numpy as np, pandas as pd
D = "data/frontiers/"
lots, ten, aw, com = (pd.read_parquet(D + f + ".parquet") for f in ("lots", "tenders", "awards", "companies"))
L = lots.merge(ten[ten.usable], on="tender_id").sort_values(["pub", "tender_id", "lot_id"], kind="stable").reset_index(drop=True)
win = aw.groupby("lot_id").company_id.apply(set).to_dict()
te = pd.read_parquet(D + "test_pool.parquet"); S = np.load(D + "main_scores.npy")
te["s"] = S[2]; te = te[te.retrieved]
cid = com.company_id.to_numpy(); staff = dict(zip(com.company_id, com.staff_code)); reg = dict(zip(com.company_id, com.reg_date))
A = dict(ndcg=[], strict=[], rec=[], pool=[], lazy=[], unk=[])
W = L[["lot_id", "award", "cpv", "buyer_id"]].merge(aw, on="lot_id")
bad = 0
for n, (q, g) in enumerate(te.groupby("q", sort=False)):
    lot = L.iloc[q]; w = win[lot.lot_id]; g = g.sort_values("s", ascending=False)
    ids = cid[g.c]; idcg = sum(1 / math.log2(i + 2) for i in range(min(10, len(w))))
    A["ndcg"].append(sum(1 / math.log2(i + 2) for i, x in enumerate(ids[:10]) if x in w) / idcg)
    A["rec"].append(sum(x in w for x in ids[:10]) / len(w)); A["pool"].append(sum(x in w for x in ids) / len(w))
    st = [-1 if reg[x] > lot["pub"] else (1 if staff[x] not in ("", "NN", "0") else 0) for x in ids]
    e = [x for x, k in zip(ids, st) if k == 1][:10]
    A["strict"].append(sum(1 / math.log2(i + 2) for i, x in enumerate(e) if x in w) / idcg)
    got = r = 0
    for k in st:
        if got == 10: break
        if k == 0: r += 1; got += 1
        elif k == 1: got += 1
    A["lazy"].append(r); A["unk"].append(sum(k == 0 for k in st))
    if n % 500 == 0:   # features against the raw award table
        past = W[W.award < lot["pub"]]; row = g.iloc[:20]
        for c, t, c2, b in zip(row.c, row.total, row.cat2, row.buyer_n):
            h = past[past.company_id == cid[c]]
            bad += not (np.isclose(np.log1p(len(h)), t, atol=1e-4) and np.isclose(np.log1p(len(h[h.cpv.str[:2] == lot.cpv[:2]]) if lot.cpv else 0), c2, atol=1e-4)
                        and np.isclose(np.log1p((h.buyer_id == lot.buyer_id).sum()), b, atol=1e-4))
print({k: round(float(np.mean(v)), 4) for k, v in A.items()}, "feature mismatches", bad)
