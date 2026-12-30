"""Does an older, independent award source help? FOPPA: French award notices published in TED, 2010 to 2020.

Potin, Labatut, Morand and Largeron (2023), Sci. Data 10:303; data v1.1.3, CC BY 4.0, https://doi.org/10.5281/zenodo.10879932.
Every FOPPA notice was published before the first TenderKG call (4 January 2021), so nothing here can reveal a later award.
Firms are linked by SIREN. TenderKG has no public buyer identifier, so buyers are used through their department only.

  python -m src.frontiers.external_history prepare <folder with the FOPPA csv files>   # data/frontiers/foppa_history.parquet
  python -m src.frontiers.external_history run                                          # experiments/frontiers/external_history.json
The protocol is that of the main experiment: fusion weights and the 12 LambdaMART trials are judged on validation lots only.
"""
import itertools
import json
import sys
import time
import numpy as np
import pandas as pd
from . import gate as G
from .config import OUT_DATA, OUT_RES, SEEDS, N_BOOT, TOPK_RETRIEVE
from .experiments import FEATURES as MAIN, NEG_FRAC, REL, groups, lgbm
from .ledger import CHANNELS, FEATURES as BASE, Ledger, World
from .metrics import boot_weights, ci, per_query

FILE = OUT_DATA / "foppa_history.parquet"
COUNTS = ["x_cat2", "x_cat3", "x_cat4", "x_cat5", "x_total", "x_dept", "x_dept_div"]
EXT = COUNTS + ["x_naf_given_cpv", "x_last"]
RELX = COUNTS + ["x_naf_given_cpv"]


def prepare(folder):
    rd = lambda n, c: pd.read_csv(f"{folder}/{n}.csv", dtype=str, usecols=c)
    A = rd("Agents", ["agentId", "siret", "department"])
    A["siren"] = A.siret.str.replace(r"\.0$", "", regex=True).str.zfill(14).str[:9]
    A["department"] = A.department.str.zfill(2)
    lots = rd("Lots", ["lotId", "tedCanId", "cancelled", "cpv"]); lots = lots[(lots.cancelled == "0") & lots.cpv.notna()]
    lots["year"] = lots.tedCanId.str[:4].astype(int)                     # year in which TED published the notice
    assert lots.year.between(2010, 2020).all()
    c = pd.read_parquet(OUT_DATA / "companies.parquet"); known = dict(zip(c.siren.str.zfill(9), c.company_id))
    s = rd("LotSuppliers", ["lotId", "agentId"]).merge(A[["agentId", "siren"]][A.siret.notna()], on="agentId")
    s = s[s.siren.isin(known)].drop_duplicates(["lotId", "siren"])
    b = rd("LotBuyers", ["lotId", "agentId"]).merge(A[["agentId", "department"]], on="agentId").dropna().drop_duplicates(["lotId", "department"]).drop_duplicates("lotId")
    d = s.merge(lots, on="lotId").merge(b[["lotId", "department"]], on="lotId", how="left")
    d["cpv"] = d.cpv.str.replace(r"\.0$", "", regex=True).str.zfill(8).str[:5]; d["company_id"] = d.siren.map(known); d["department"] = d.department.fillna("")
    o = d.groupby(["company_id", "cpv", "department", "year"]).size().rename("n").reset_index()
    o.to_parquet(FILE, index=False, compression="zstd"); print(o.shape, int(o.n.sum()), "awards", o.company_id.nunique(), "firms", FILE.stat().st_size)


class History(Ledger):
    """The award-date ledger plus fixed 2010 to 2020 counts."""

    def __init__(self, w):
        super().__init__(w)
        h = pd.read_parquet(FILE); ix = {c: i for i, c in enumerate(w.C.company_id)}
        self.h, self.c, self.cache = h, h.company_id.map(ix).to_numpy(), {}
        n = h.n.to_numpy(np.float32); self.n = n
        self.x_total = np.bincount(self.c, n, w.n_c).astype(np.float32)
        last = np.zeros(w.n_c); np.maximum.at(last, self.c, h.year.to_numpy()); self.x_last = np.where(last > 0, 2021 - last, 99).astype(np.float32)
        self.code, self.dep = h.cpv.to_numpy(str), h.department.to_numpy(str)
        self.rows = {k: pd.Series(np.arange(len(h))).groupby(np.array([x[:k] for x in self.code])).indices for k in (2, 3, 4, 5)}
        self.drows = pd.Series(np.arange(len(h))).groupby(self.dep).indices
        self.none = np.zeros(w.n_c, np.float32)

    def count(self, key, idx):
        if key not in self.cache:
            self.cache[key] = np.bincount(self.c[idx], self.n[idx], self.w.n_c).astype(np.float32)
        return self.cache[key]

    def score(self, q):
        f = super().score(q); w, c = self.w, self.w.cpv[q]
        for k in (2, 3, 4, 5):
            i = self.rows[k].get(c[:k]) if len(c) >= k else None
            f[f"x_cat{k}"] = self.none if i is None else self.count(c[:k], i)
        f["x_total"], f["x_last"], f["x_dept"], f["x_dept_div"] = self.x_total, self.x_last, self.none, self.none
        for d in w.q_dept[q]:
            i = self.drows.get(d)
            if i is not None:
                f["x_dept"] = f["x_dept"] + self.count(("d", d), i)
                j = i[np.array([x[:2] == c[:2] for x in self.code[i]])] if c and ("dd", d, c[:2]) not in self.cache else i
                if c:
                    f["x_dept_div"] = f["x_dept_div"] + self.count(("dd", d, c[:2]), j)
        nd = np.bincount(w.naf, f["x_cat2"], w.n_naf); f["x_naf_given_cpv"] = ((nd / nd.sum())[w.naf] if nd.sum() else self.none).astype(np.float32)
        return f

    def channels(self, f):
        ch = super().channels(f)
        ch["history"] = f["x_cat2"] + 2 * f["x_cat3"] + 4 * f["x_cat4"] + 8 * f["x_cat5"] + 3 * f["x_dept_div"]
        return ch

    def extra(self, f, ids):
        return np.column_stack([np.log1p(f[n][ids]) if n in COUNTS else f[n][ids] for n in EXT]).astype(np.float32)


def pools(w, qs, new_channel):
    base = json.load(open(OUT_RES / "retrieval_config.json"))["weights"]; info = {}
    if new_channel:
        vq = qs[w.split[qs] == "validation"]; vq = vq[:: max(1, len(vq) // 800)]
        grid = [dict(zip((*CHANNELS, "history"), (1.0, *x))) for x in itertools.product((.5, 1, 2), (.5, 1, 2), (.5, 1, 2), (.5, 1, 2))]
        L, acc = History(w), np.zeros(len(grid))
        for q in vq:
            ch = L.channels(L.score(q)); win = w.winners(q)
            for i, g in enumerate(grid):
                s, _ = L.fuse(ch, g); acc[i] += np.isin(win, np.argsort(-(s + w.tie * 1e-3), kind="stable")[:TOPK_RETRIEVE]).mean()
        base = grid[int(acc.argmax())]; info = dict(weights=base, val_recall=float(acc.max() / len(vq)))
        print("fusion", info, flush=True)
    L, rec, meta, X = History(w), [], [], []
    for q in qs:
        f = L.score(q); ch = L.channels(f)
        if not new_channel:
            ch.pop("history")
        s, _ = L.fuse(ch, base); order = np.argsort(-(s + w.tie * 1e-3), kind="stable"); win = w.winners(q)
        if w.split[q] == "test":
            pos = np.empty(w.n_c, int); pos[order] = np.arange(w.n_c); cold = L.total[win] == 0
            rec.append(dict(q=q, **{f"r{k}": float((pos[win] < k).mean()) for k in (50, 100, 200, 500, 1000)}, cold=int(cold.sum()), cold_hit=int((pos[win[cold]] < TOPK_RETRIEVE).sum()), warm=int((~cold).sum()), warm_hit=int((pos[win[~cold]] < TOPK_RETRIEVE).sum())))
        ids = order[:TOPK_RETRIEVE]; X.append(np.column_stack([L.matrix(q, f, s, ids), L.extra(f, ids)]))
        meta.append(pd.DataFrame(dict(q=q, c=ids, y=np.isin(ids, win).astype(np.int8), first_time=L.total[ids] == 0)))
    d = pd.concat(meta, ignore_index=True); d[BASE + EXT] = np.vstack(X); d["split"] = w.split[d.q]
    for c in REL + RELX:
        mx = d[c].groupby(d.q).transform("max"); d["rel_" + c] = (d[c] / mx.where(mx > 0, 1)).astype(np.float32)
    return d, pd.DataFrame(rec).set_index("q"), info


def fit(d, feats, nwin, tune):
    """Twelve trials with the configurations of the main experiment, chosen on validation NDCG@10, then five seeds."""
    rs = np.random.RandomState(0); keep = (d.y.to_numpy() == 1) | (rs.rand(len(d)) < NEG_FRAC); pos = (d.groupby("q").y.transform("max") > 0).to_numpy()
    tr, va, te = (d.split == s for s in ("train", "validation", "test"))
    a, v = d[tr & keep & pos], d[va]; Xv = v[feats].to_numpy(); best = None
    for i, cfg in enumerate(tune):
        m = lgbm(cfg, a[feats].to_numpy(), a.y.to_numpy(), groups(a), None, 42, (Xv, v.y.to_numpy(), groups(v)))
        s = float(per_query(v.q.to_numpy(), v.y.to_numpy(), m.predict(Xv), nwin).ndcg.mean())
        if best is None or s > best[0]:
            best = (s, cfg, m.best_iteration)
    b = d[(tr | va) & keep & pos]; e = d[te]; X, y, g = b[feats].to_numpy(), b.y.to_numpy(), groups(b)
    S = np.array([lgbm(best[1], X, y, g, best[2], s).predict(e[feats].to_numpy()) for s in SEEDS])
    print("validation", round(best[0], 4), best[1:], flush=True)
    return dict(val=best[0], cfg=best[1], rounds=best[2]), S, e


def run():
    t0, w = time.time(), World(); d0 = pd.read_parquet(OUT_DATA / "pools.parquet", columns=["q"]); qs = pd.unique(d0.q)
    nwin = pd.Series(np.diff(w.Y.indptr), index=np.arange(w.n_l)); comp = G.prepare(w.C)
    tune = [x["cfg"] for x in json.load(open(OUT_RES / "tuning.json"))["log"] if x["model"] == "LambdaMART"]
    te = pd.read_parquet(OUT_DATA / "test_pool.parquet", columns=["q", "c", "y", "retrieved"]); SC = np.load(OUT_DATA / "main_scores.npy")[:, te.retrieved]; te = te[te.retrieved]
    tq = pd.unique(te.q); codes, W = boot_weights(w.tender[tq], N_BOOT); K = lambda x, b=None: ci(x, codes, W, b)
    ev = lambda e, S, keep=None: sum(per_query(e.q.to_numpy(), e.y.to_numpy(), s, nwin, keep=keep).reindex(tq) for s in S) / len(S)
    main = ev(te, SC); h = pd.read_parquet(FILE); covered = np.isin(w.C.company_id, h.company_id.unique())
    tw = w.split[w.ev_lot] == "test"; first = np.full(w.n_c, np.datetime64("2100-01-01"), "datetime64[D]"); np.minimum.at(first, w.ev_comp, w.award[w.ev_lot])
    cold = first[w.ev_comp[tw]] >= w.pub[w.ev_lot[tw]]; cc = covered[w.ev_comp[tw]]
    P = w.pub[tq]; cut = [P.min(), *(np.sort(P)[int(len(P) * x)] for x in (1 / 3, 2 / 3)), P.max() + np.timedelta64(1, "D")]     # the parts used in robustness.windows
    parts = [(m, boot_weights(w.tender[tq[m]], N_BOOT)) for a, z in zip(cut[:-1], cut[1:]) for m in [(P >= a) & (P < z)]]
    out = dict(source="FOPPA 1.1.3", awards=int(h.n.sum()), firms=int(covered.sum()), catalogue=w.n_c,
               test_awards_first_time=float(cold.mean()), first_time_with_history=float(cc[cold].mean()), systems={})

    def report(name, info, S, e, r):
        f = ev(e, S); g = G.combine(G.predicates(comp, e.c.to_numpy(), w.pub[e.q])); st = ev(e, S, g == 1)
        o = dict(info, **{m: K(f[m]) for m in ("ndcg", "recall", "mrr")}, **{m + "_diff": K(f[m], main[m]) for m in ("ndcg", "recall", "mrr")},
                 strict_ndcg=K(st.ndcg), strict_minus_none=K(st.ndcg, f.ndcg), first_time={}, unknown_share=float((g == 0).mean()))
        from .robustness import lazy, per_lot
        o["lazy_checks"] = K(np.mean([per_lot(e.q.to_numpy(), lazy(e.q.to_numpy(), s, g, np.ones(len(e), bool), 10)[1], tq) for s in S], axis=0))
        o["periods"] = [dict(start=str(P[m].min()), end=str(P[m].max()), lots=int(m.sum()), ndcg=ci(f.ndcg.to_numpy()[m], *bw), diff=ci(f.ndcg.to_numpy()[m], *bw, main.ndcg.to_numpy()[m])) for m, bw in parts]
        q, y, c = e.q.to_numpy(), e.y.to_numpy(), e.c.to_numpy(); ft, old = first[c] >= w.pub[q], covered[c]
        for lab, m, a in (("first-time winners", ft, cold), ("winners with a record", ~ft, ~cold),        # share of all such awards placed in the top 10
                          ("first-time, with older history", ft & old, cold & cc), ("first-time, no older history", ft & ~old, cold & ~cc)):
            n = np.bincount(codes[pd.Index(tq).get_indexer(w.ev_lot[tw])], a.astype(float), W.shape[1]); top = []
            for s in S:
                rk = pd.Series(-s).groupby(q).rank(method="first").to_numpy(); top.append((rk <= 10) & (y == 1) & m)
            k = np.bincount(codes[pd.Index(tq).get_indexer(q)], np.mean(top, axis=0), W.shape[1]); b = (W @ k) / (W @ n)
            o["first_time"][lab] = dict(mean=float(k.sum() / n.sum()), lo=float(np.percentile(b, 2.5)), hi=float(np.percentile(b, 97.5)), n=int(n.sum()))
        if r is not None:
            o["retrieval"] = {k: K(r[k].reindex(tq)) for k in r if k.startswith("r")}; o["retrieval"]["first_time@200"] = float(r.cold_hit.sum() / r.cold.sum()); o["retrieval"]["with_record@200"] = float(r.warm_hit.sum() / r.warm.sum())
        out["systems"][name] = o; print(name, round(time.time() - t0), json.dumps({k: (round(v["mean"], 4), round(v["lo"], 4), round(v["hi"], 4)) for k, v in o.items() if isinstance(v, dict) and "mean" in v}), {k: round(v["mean"], 3) for k, v in o["first_time"].items()}, flush=True)

    X2 = MAIN + EXT + ["rel_" + c for c in RELX]
    report("TenderKG only", {}, SC, te, None)
    d, r, _ = pools(w, qs, False); report("History as features", *fit(d, X2, nwin, tune), r)
    d, r, i = pools(w, qs, True); a, S, e = fit(d, MAIN, nwin, tune); report("History for retrieval", {**i, **a}, S, e, r)
    a, S, e = fit(d, X2, nwin, tune); report("History for both", {**i, **a}, S, e, r)
    np.save(OUT_DATA / "external_scores.npy", S); e[["q", "c", "y"]].to_parquet(OUT_DATA / "external_pool.parquet", index=False)
    json.dump(out, open(OUT_RES / "external_history.json", "w"), indent=1, default=float); print("done", round(time.time() - t0))


if __name__ == "__main__":
    prepare(sys.argv[2]) if sys.argv[1] == "prepare" else run()
