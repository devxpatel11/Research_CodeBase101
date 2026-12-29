"""Per-query ranking metrics with the number of true winners, not retrieved winners, as denominator."""
import numpy as np
import pandas as pd

DISC = 1 / np.log2(np.arange(2, 1002))


def per_query(q, y, score, nwin, keep=None, k=10, extra=None):
    """q: query id per row (any order). nwin: dict/Series q -> number of awarded suppliers.
    keep: rows allowed in the list; removed rows take no rank. extra: dict of row flags whose
    share among the shown top-k is reported. Queries whose list is empty score zero."""
    allq = pd.Index(pd.unique(q))
    if keep is not None:
        q, y, score = q[keep], y[keep], score[keep]
        extra = {n: v[keep] for n, v in (extra or {}).items()}
    o = np.lexsort((-score, q))
    q, y = q[o], y[o]
    first = np.r_[True, q[1:] != q[:-1]] if len(q) else np.array([], bool)
    start = np.maximum.accumulate(np.where(first, np.arange(len(q)), 0))
    r = np.arange(len(q)) - start
    m = r < k
    d = pd.DataFrame(dict(q=q[m], g=y[m] * DISC[r[m]], h=y[m], n=1))
    for n, v in (extra or {}).items():
        d[n] = v[o][m]
    a = d.groupby("q").sum().reindex(allq).fillna(0)
    nw = nwin.reindex(allq).to_numpy()
    idcg = np.cumsum(DISC)[np.minimum(nw, k).astype(int) - 1]
    out = pd.DataFrame({"ndcg": a.g / idcg, "recall": a.h / nw, "hit": (a.h > 0).astype(float), "shown": a.n}, index=allq)
    hit = pd.Series(r[y > 0] + 1, index=q[y > 0]).groupby(level=0).min()
    out["mrr"] = (1 / hit).reindex(allq).fillna(0)
    for n in (extra or {}):
        out[n] = a[n]
    return out


def boot_weights(tenders, B, seed=0):
    """Multinomial resampling of parent tenders; returns (codes, weights[B, n_tenders])."""
    codes, u = pd.factorize(tenders)
    n = len(u)
    return codes, np.random.RandomState(seed).multinomial(n, np.full(n, 1 / n), size=B).astype(np.float32)


def ci(x, codes, W, base=None):
    """Lot-weighted mean (or paired difference to `base`) with a parent-tender bootstrap 95% CI.
    The point estimate equals the difference of the tabulated means by construction."""
    x = np.asarray(x, float) - (0 if base is None else np.asarray(base, float))
    n = W.shape[1]
    s, c = np.bincount(codes, x, n), np.bincount(codes, minlength=n)
    b = (W @ s) / (W @ c)
    lo, hi = np.percentile(b, [2.5, 97.5])
    return dict(mean=float(x.mean()), lo=float(lo), hi=float(hi))
