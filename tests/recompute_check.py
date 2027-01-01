"""Naive re-derivation of headline numbers, sharing no metric or ledger code with the pipeline."""
import math, os, numpy as np, pandas as pd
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

# the older award history: fused model, naive metric, and counts from the raw history table
ex = pd.read_parquet(D + "external_pool.parquet"); XS = np.load(D + "external_scores.npy"); h = pd.read_parquet(D + "foppa_history.parquet"); N, R = [], []
for q, g in ex.groupby("q", sort=False).indices.items():
    w = win[L.lot_id[q]]; c = ex.c.to_numpy()[g]; ids = cid[c]; R.append(sum(x in w for x in ids) / len(w))
    for s in XS:                                   # mean over the five seeds, as in the paper
        ids = cid[c[np.argsort(-s[g], kind="stable")]]
        N.append(sum(1 / math.log2(i + 2) for i, x in enumerate(ids[:10]) if x in w) / sum(1 / math.log2(i + 2) for i in range(min(10, len(w)))))
t = L.iloc[ex.q.unique()][["lot_id", "pub"]].merge(aw, on="lot_id"); first = W.groupby("company_id").award.min(); new = t.company_id.map(first) >= t["pub"]
print({"extended ndcg": round(float(np.mean(N)), 4), "extended pool recall": round(float(np.mean(R)), 4), "first-time awards": round(float(new.mean()), 4), "with older history": round(float(t.company_id[new].isin(h.company_id).mean()), 4)})

# the activity-fit labels, straight from the key and the two label files
k = pd.read_csv(D + "activity_labels/key.csv"); fit = sum((pd.read_csv(f"{D}activity_labels/labels_pass{i}.csv").set_index("item").label.astype(str).reindex(k["item"]) == "2").to_numpy() / 2 for i in (1, 2))
k["fit"] = fit; sysc = [c for c in k.columns if c.startswith(("LambdaMART", "Similar", "Category"))]
print({c: round(float((k[k[c] <= 5].groupby("lot").fit.sum() / 5).mean()), 4) for c in sysc})

# who fills the ten places without a gate, and the models with newer text features
fa = W.groupby("company_id").award.min().reindex(cid).to_numpy()[te.c]; te["new"] = ~(fa < L["pub"].to_numpy()[te.q])
S5 = S[:, pd.read_parquet(D + "test_pool.parquet", columns=["retrieved"]).retrieved]
print({"places held by firms without an earlier award": round(float(np.mean([te.assign(s=x).sort_values(["q", "s"], ascending=[True, False], kind="stable").groupby("q").head(10).groupby("q").new.mean().mean() for x in S5])), 4)})
for f in ("main", "history"):
    if os.path.exists(D + f"text_scores_{f}.npy"):
        ex = pd.read_parquet(D + f"text_pool_{f}.parquet"); XS = np.load(D + f"text_scores_{f}.npy"); N = []
        for q, g in ex.groupby("q", sort=False).indices.items():
            w = win[L.lot_id[q]]; c = ex.c.to_numpy()[g]
            for s in XS:
                ids = cid[c[np.argsort(-s[g], kind="stable")]]; N.append(sum(1 / math.log2(i + 2) for i, x in enumerate(ids[:10]) if x in w) / sum(1 / math.log2(i + 2) for i in range(min(10, len(w)))))
        print({f"newer text features on the {f} model, ndcg": round(float(np.mean(N)), 4)})
