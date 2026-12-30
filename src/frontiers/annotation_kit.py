"""Prepares and scores a REAL human adjudication study. No labels ship with this repository.

  python -m src.frontiers.annotation_kit make       # two blinded sheets + a key, 400 stratified pairs
  python -m src.frontiers.annotation_kit score A.csv B.csv [resolved.csv]
Annotators fill `label` with ELIGIBLE, NOT_ELIGIBLE or CANNOT_TELL from outside sources (register, BODACC
insolvency notices, certificates). They never see the gate output, the ranking or the award.
"""
import json
import sys
import numpy as np
import pandas as pd
from .config import OUT_DATA, OUT_RES

DIR = OUT_DATA / "annotation"


def make(n=400, seed=2027):
    from .experiments import load
    L = load()[2]; te = pd.read_parquet(OUT_DATA / "test_pool.parquet"); te = te[te.retrieved]
    c = pd.read_parquet(OUT_DATA / "companies.parquet")
    te["div"] = L.cpv.to_numpy(str)[te.q]; te["div"] = te["div"].str[:2]
    te["stratum"] = te.gB.astype(str) + "|" + te.y.astype(str)
    parts = [x.sample(min(len(x), max(20, n // te.stratum.nunique())), random_state=seed) for _, x in te.groupby("stratum")]
    s = pd.concat(parts).sample(frac=1, random_state=seed).reset_index(drop=True)
    s["pair_id"] = [f"P{i:04d}" for i in range(len(s))]
    N = te.stratum.value_counts()
    s["weight"] = s.stratum.map(N) / s.stratum.map(s.stratum.value_counts())
    DIR.mkdir(parents=True, exist_ok=True)
    s[["pair_id", "q", "c", "gA", "gB", "y", "stratum", "weight"]].to_csv(DIR / "KEY_do_not_share.csv", index=False)
    v = pd.DataFrame(dict(pair_id=s.pair_id, decision_date=L["pub"].to_numpy()[s.q], cpv=L.cpv.to_numpy()[s.q], lot_title=L.title.to_numpy()[s.q],
                          siren=c.siren.str.zfill(9).to_numpy()[s.c], firm=c.label.to_numpy()[s.c], label="", source_url="", note=""))
    for k, a in enumerate("AB"):
        v.sample(frac=1, random_state=seed + k).to_csv(DIR / f"annotator_{a}.csv", index=False)
    print(len(s), "pairs;", s.stratum.value_counts().to_dict())


def score(a, b, resolved=None):
    k = pd.read_csv(DIR / "KEY_do_not_share.csv")
    A, B = (pd.read_csv(p).set_index("pair_id").label.reindex(k.pair_id).str.strip().str.upper() for p in (a, b))
    if A.isna().any() or B.isna().any():
        sys.exit("every pair needs a label from both annotators")
    cats = sorted(set(A) | set(B)); po = (A == B).mean(); pe = sum((A == x).mean() * (B == x).mean() for x in cats)
    f = A.where(A == B)
    if resolved:
        f = f.fillna(pd.read_csv(resolved).set_index("pair_id").label.str.strip().str.upper())
    k["truth"] = f.to_numpy()
    out = dict(pairs=len(k), agreement=po, cohen_kappa=(po - pe) / (1 - pe), unresolved=int(k.truth.isna().sum()),
               matrix={p: pd.crosstab(k[p], k.truth, values=k.weight, aggfunc="sum").fillna(0).to_dict() for p in ("gA", "gB")},
               counts={p: pd.crosstab(k[p], k.truth).to_dict() for p in ("gA", "gB")})
    json.dump(out, open(OUT_RES / "human_adjudication.json", "w"), indent=1); print(json.dumps(out, indent=1))


if __name__ == "__main__":
    make() if sys.argv[1] == "make" else score(*sys.argv[2:])
