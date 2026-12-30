"""How much of the originally reported accuracy came from the evaluation design.

Each row changes one thing. The pool construction of the original code (all winners, 12 random
suppliers from the category, about 25 random suppliers) is kept for the first three rows.
"""
import json
import numpy as np
import pandas as pd
from .config import OUT_RES, SEEDS, N_BOOT, BURN_IN_DAYS
from .ledger import World, Ledger, FEATURES
from .experiments import lgbm, groups, J
from .metrics import per_query, boot_weights, ci


def pools(w, qs, mode, weights, seed=42):
    rs, L, X, M = np.random.RandomState(seed), Ledger(w, mode), [], []
    for q in qs:
        f = L.score(q); win = w.winners(q)
        cat = np.flatnonzero(f["cat2"] > 0)
        cat = rs.choice(cat, min(12, len(cat)), replace=False) if len(cat) else cat
        ids = np.unique(np.r_[win, cat, rs.choice(w.n_c, 25, replace=False)])
        rs.shuffle(ids)
        s, _ = L.fuse(L.channels(f), weights)
        X.append(L.matrix(q, f, s, ids)); M.append(pd.DataFrame(dict(q=q, y=np.isin(ids, win).astype(int))))
    d = pd.concat(M, ignore_index=True); d[FEATURES] = np.vstack(X); d["split"] = w.split[d.q]
    return d


def main():
    w = World(); cfg = json.load(open(OUT_RES / "retrieval_config.json"))["weights"]
    nwin = pd.Series(np.diff(w.Y.indptr))
    val0 = w.pub[w.split == "validation"].min(); test0 = w.pub[w.split == "test"].min()
    start = w.pub.min() + np.timedelta64(BURN_IN_DAYS, "D")
    res, per = {}, {}
    p = dict(num_leaves=31, learning_rate=.05, min_data_in_leaf=50, lambda_l2=1., feature_fraction=.9, bagging_fraction=1.)
    for mode in ("sequential", "publication", "award"):
        purge = mode == "award"
        use = (w.split == "test") | ((w.split == "train") & (w.pub >= start) & (~purge | (w.award < val0))) | ((w.split == "validation") & (~purge | (w.award < test0)))
        d = pools(w, np.flatnonzero(use), mode, cfg)
        a, v, t = (d[d.split == s] for s in ("train", "validation", "test"))
        fs, r = [], []
        for s in SEEDS:
            m = lgbm(p, a[FEATURES].to_numpy(), a.y.to_numpy(), groups(a), None, s, (v[FEATURES].to_numpy(), v.y.to_numpy(), groups(v)))
            fs.append(per_query(t.q.to_numpy(), t.y.to_numpy(), m.predict(t[FEATURES].to_numpy()), nwin))
        f = sum(fs) / len(fs); per[mode] = f
        c, W = boot_weights(w.tender[f.index], N_BOOT)
        res[mode] = dict(ndcg=ci(f.ndcg, c, W), recall=ci(f.recall, c, W), mrr=ci(f.mrr, c, W), pairs=len(t), queries=len(f),
                         seed_sd=float(np.std([x.ndcg.mean() for x in fs], ddof=1)),
                         winner_has_buyer_history=float((t[t.y == 1].buyer_n > 0).mean()), winner_cold=float((t[t.y == 1].total == 0).mean()))
        print(mode, res[mode], flush=True)
    J("leakage", res)


if __name__ == "__main__":
    main()
