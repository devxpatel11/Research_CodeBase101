"""Retrieval evaluation and candidate pools for the ranker (award-date ledger only)."""
import json
import time
import itertools
import numpy as np
import pandas as pd
from .config import OUT_DATA, OUT_RES, TOPK_RETRIEVE, BURN_IN_DAYS
from .ledger import World, Ledger, CHANNELS, FEATURES

KS = (10, 25, 50, 100, 200, 500, 1000)


def main(w=None, data=OUT_DATA, tag=""):
    OUT_RES.mkdir(parents=True, exist_ok=True)
    w = w or World()
    val0, test0 = w.pub[w.split == "validation"].min(), w.pub[w.split == "test"].min()
    start = w.pub.min() + np.timedelta64(BURN_IN_DAYS, "D")
    # A label is used for fitting only if the award was already made when the next partition begins.
    use = ((w.split == "train") & (w.pub >= start) & (w.award < val0)) | ((w.split == "validation") & (w.award < test0)) | (w.split == "test")
    use &= np.diff(w.Y.indptr) > 0
    qs = np.flatnonzero(use)
    print("queries", {s: int((w.split[qs] == s).sum()) for s in ("train", "validation", "test")}, "of", w.n_l, flush=True)

    # 1. fusion weights: small grid, validation lots only, mean recall@200
    vq = qs[w.split[qs] == "validation"]
    vq = vq[:: max(1, len(vq) // 800)]
    grid = [dict(zip(CHANNELS, x)) for x in itertools.product((1.0,), (0.5, 1, 2), (0.5, 1, 2), (0.5, 1, 2))]
    L, acc = Ledger(w), np.zeros(len(grid))
    for q in vq:
        ch = L.channels(L.score(q)); win = w.winners(q)
        for i, g in enumerate(grid):
            s, _ = L.fuse(ch, g)
            acc[i] += np.isin(win, np.argsort(-(s + w.tie * 1e-3), kind="stable")[:200]).mean()
    best = grid[int(acc.argmax())]
    print("fusion", best, acc.max() / len(vq), acc.min() / len(vq), flush=True)

    # 2. stream every query once
    L, t0 = Ledger(w), time.time()
    rec, Xs, meta = [], [], []
    for n, q in enumerate(qs):
        f = L.score(q); ch = L.channels(f); s, ranked = L.fuse(ch, best)
        order = np.argsort(-(s + w.tie * 1e-3), kind="stable")
        win, sp_ = w.winners(q), w.split[q]
        if sp_ != "train":
            pos = np.empty(w.n_c, int); pos[order] = np.arange(w.n_c)
            r = dict(q=q, split=sp_, n_win=len(win), cold=int((L.total[win] == 0).sum()))
            for k in KS:
                r[f"fused@{k}"] = float((pos[win] < k).mean())
                for c in CHANNELS:
                    r[f"{c}@{k}"] = float(np.isin(win, ranked[c][:k]).mean())
            hist = L.total[win] > 0
            for k in (100, 200, 500, 1000):
                r[f"n_hit_cold@{k}"] = int((pos[win[~hist]] < k).sum()); r[f"n_hit_warm@{k}"] = int((pos[win[hist]] < k).sum())
            rec.append(r)
        pool = order[:TOPK_RETRIEVE]
        extra = np.setdiff1d(win, pool)                       # oracle-only rows, flagged
        ids = np.concatenate([pool, extra])
        Xs.append(L.matrix(q, f, s, ids))
        meta.append(pd.DataFrame(dict(q=q, c=ids, y=np.isin(ids, win).astype(np.int8),
                                      retrieved=np.r_[np.ones(len(pool), bool), np.zeros(len(extra), bool)])))
        if n % 2000 == 0:
            print(n, round(time.time() - t0), flush=True)
    df = pd.concat(meta, ignore_index=True)
    df[FEATURES] = np.vstack(Xs)
    df["split"] = pd.Categorical(w.split[df.q])
    df.to_parquet(data / "pools.parquet", index=False)
    r = pd.DataFrame(rec); r["tender"] = w.tender[r.q]
    r.to_parquet(OUT_RES / f"{tag}retrieval_per_query.parquet", index=False)
    json.dump(dict(weights=best, grid_best=acc.max() / len(vq), grid_worst=acc.min() / len(vq), n_val_grid=len(vq),
                   n_queries={s: int((w.split[qs] == s).sum()) for s in ("train", "validation", "test")},
                   n_catalogue=w.n_c, pool=TOPK_RETRIEVE), open(OUT_RES / f"{tag}retrieval_config.json", "w"), indent=1)
    print(r[r.split == "test"].filter(like="@").mean().round(4).to_string())


if __name__ == "__main__":
    main()
