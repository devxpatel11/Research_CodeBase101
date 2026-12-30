"""All TenderKG experiments reported in the Frontiers manuscript. Writes experiments/frontiers/*.json."""
import json
import time
import numpy as np
import pandas as pd
import lightgbm as lgb
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from .config import OUT_DATA, OUT_RES, SEEDS, N_BOOT
from .ledger import FEATURES as BASE
from .metrics import per_query, boot_weights, ci
from . import gate as G

J = lambda name, o: json.dump(o, open(OUT_RES / f"{name}.json", "w"), indent=1, default=float)
MONO = {"cat2": 1, "cat3": 1, "cat4": 1, "cat5": 1, "buyer_n": 1, "buyer_div_n": 1, "knn_sum": 1, "knn_max": 1,
        "own_text": 1, "naf_given_cpv": 1, "same_dept": 1, "same_region": 1}
REL = ["cat2", "cat3", "cat4", "cat5", "total", "buyer_n", "buyer_div_n", "knn_sum", "knn_max", "own_text", "naf_given_cpv", "rrf"]
FEATURES = BASE + ["rel_" + c for c in REL]                  # value divided by the best value in the retrieved pool
MONO.update({"rel_" + c: 1 for c in REL if c not in ("total", "rrf")})
NEG_FRAC = 0.35                                              # share of retrieved non-winners kept for fitting


def logistic(C, X, y, **kw):
    """Logistic regression solved to full precision. The default solver stops early, and its result then depends on thread timing."""
    return LogisticRegression(C=C, solver="newton-cholesky", tol=1e-8, max_iter=100, **kw).fit(X, y)


def scaler(X):
    return StandardScaler().fit(X.astype(np.float64))


def load():
    df = pd.read_parquet(OUT_DATA / "pools.parquet")
    df["split"] = df.split.astype(str)
    for c in REL:
        mx = df[c].where(df.retrieved).groupby(df.q).transform("max")
        df["rel_" + c] = (df[c] / mx.where(mx > 0, 1)).astype(np.float32)
    r = pd.read_parquet(OUT_RES / "retrieval_per_query.parquet")
    lots = pd.read_parquet(OUT_DATA / "lots.parquet")
    tend = pd.read_parquet(OUT_DATA / "tenders.parquet")
    L = lots.merge(tend[tend.usable], on="tender_id").sort_values(["pub", "tender_id", "lot_id"], kind="stable").reset_index(drop=True)
    aw = pd.read_parquet(OUT_DATA / "awards.parquet")
    nwin = L.lot_id.map(aw.groupby("lot_id").company_id.nunique())
    return df, r, L, nwin, pd.read_parquet(OUT_DATA / "companies.parquet")


def groups(d):
    return d.groupby("q", sort=False).size().to_numpy()


class PairRankNet:
    """Linear RankNet: logistic loss on within-query score differences (truly pairwise)."""

    def __init__(self, C=1.0, neg=20, seed=0):
        self.C, self.neg, self.seed = C, neg, seed

    def fit(self, X, y, g):
        rs = np.random.RandomState(self.seed)
        self.sc = scaler(X)
        X, D, s = self.sc.transform(X.astype(np.float64)), [], 0
        for n in g:
            p, m = np.flatnonzero(y[s:s + n] == 1) + s, np.flatnonzero(y[s:s + n] == 0) + s
            for i in p:
                D.append(X[i] - X[rs.choice(m, min(self.neg, len(m)), replace=False)])
            s += n
        D = np.vstack(D)
        sg = rs.choice([-1, 1], len(D))
        self.m = logistic(self.C, D * sg[:, None], sg, fit_intercept=False)
        return self

    def predict(self, X):
        return self.sc.transform(X.astype(np.float64)) @ self.m.coef_.ravel()


def lgbm(params, X, y, g, rounds, seed, val=None):
    p = dict(objective="lambdarank", metric="ndcg", eval_at=[10], label_gain=[0, 1], verbosity=-1, num_threads=2,
             lambdarank_truncation_level=20, seed=seed, bagging_freq=1, deterministic=True, force_row_wise=True, **params)
    ds = lgb.Dataset(X, y, group=g)
    if val is None:
        return lgb.train(p, ds, rounds)
    return lgb.train(p, ds, 800, valid_sets=[lgb.Dataset(val[0], val[1], group=val[2], reference=ds)],
                     callbacks=[lgb.early_stopping(100, verbose=False)])


def main():
    t0 = time.time()
    df, retr, L, nwin, comp = load()
    P = G.prepare(comp)
    t = L["pub"].to_numpy("datetime64[D]")[df.q]
    pr = G.predicates(P, df.c.to_numpy(), t)
    df["gA"], df["gB"] = G.combine(pr[:2]), G.combine(pr)
    df["p1"], df["p2"], df["p3"] = pr
    tr, va, te = (df[df.split == s] for s in ("train", "validation", "test"))
    # Fit only on what the operational ranker will see: retrieved rows, with non-winners down-sampled.
    rs0 = np.random.RandomState(0)
    fit_rows = lambda d: d[d.retrieved & ((d.y == 1) | (rs0.rand(len(d)) < NEG_FRAC))]
    has_pos = lambda d: d[d.groupby("q").y.transform("max") > 0]
    va_op, te_op = va[va.retrieved], te[te.retrieved]
    nd = lambda d, s, **k: per_query(d.q.to_numpy(), d.y.to_numpy(), np.asarray(s), nwin, **k)

    # ------------------------------------------------------------------ tuning: 12 trials each, validation NDCG@10
    T = has_pos(fit_rows(tr))
    Xt, yt, gt = T[FEATURES].to_numpy(), T.y.to_numpy(), groups(T)
    Xv, yv, gv = va_op[FEATURES].to_numpy(), va_op.y.to_numpy(), groups(va_op)
    rs, log = np.random.RandomState(7), []
    best = {}
    def note(name, cfg, score, **kw):
        log.append(dict(model=name, cfg=cfg, val_ndcg10=score, **kw))
        if name not in best or score > best[name]["val_ndcg10"]:
            best[name] = log[-1]
    for i in range(12):
        c = dict(num_leaves=int(rs.choice([7, 15, 31, 63])), learning_rate=float(rs.choice([.03, .05, .1])),
                 min_data_in_leaf=int(rs.choice([50, 200, 500])), lambda_l2=float(rs.choice([0, 1, 10])),
                 feature_fraction=float(rs.choice([.6, .8, 1])), bagging_fraction=float(rs.choice([.7, 1])))
        for name, mono in (("LambdaMART", None), ("LambdaMART (monotone)", [MONO.get(f, 0) for f in FEATURES])):
            cc = dict(c, **({"monotone_constraints": mono} if mono else {}))
            m = lgbm(cc, Xt, yt, gt, None, 42, (Xv, yv, gv))
            note(name, cc, nd(va_op, m.predict(Xv)).ndcg.mean(), rounds=m.best_iteration)
        d, l, f = int(rs.choice([6, 10, 16])), int(rs.choice([5, 20, 100])), float(rs.choice([.3, .5, .8]))
        m = RandomForestClassifier(150, max_depth=d, min_samples_leaf=l, max_features=f, max_samples=.3, n_jobs=2, random_state=42).fit(Xt, yt)
        note("Random forest (pointwise)", dict(max_depth=d, min_samples_leaf=l, max_features=f), nd(va_op, m.predict_proba(Xv)[:, 1]).ndcg.mean())
        C = float(10 ** rs.uniform(-4, 1))
        m = PairRankNet(C).fit(Xt, yt, gt); note("Linear RankNet (pairwise)", dict(C=C), nd(va_op, m.predict(Xv)).ndcg.mean())
        sc = scaler(Xt); m = logistic(C, sc.transform(Xt.astype(np.float64)), yt)
        note("Logistic regression (pointwise)", dict(C=C), nd(va_op, m.decision_function(sc.transform(Xv.astype(np.float64)))).ndcg.mean())
        print("trial", i, round(time.time() - t0), {k: round(v["val_ndcg10"], 4) for k, v in best.items()}, flush=True)
    J("tuning", dict(best=best, log=log))

    # ------------------------------------------------------------------ refit on train+validation (all awarded before test starts)
    FV = pd.concat([T, has_pos(fit_rows(va))])
    Xf, yf, gf = FV[FEATURES].to_numpy(), FV.y.to_numpy(), groups(FV)
    Xe = te[FEATURES].to_numpy()
    S = {}
    def seeds(name, fn):
        S[name] = np.array([fn(s) for s in SEEDS])
        print("fit", name, round(time.time() - t0), flush=True)
    for name in ("LambdaMART", "LambdaMART (monotone)"):
        b = best[name]; seeds(name, lambda s: lgbm(b["cfg"], Xf, yf, gf, b["rounds"], s).predict(Xe))
    b = best["Random forest (pointwise)"]["cfg"]
    seeds("Random forest (pointwise)", lambda s: RandomForestClassifier(150, n_jobs=2, max_samples=.3, random_state=s, **b).fit(Xf, yf).predict_proba(Xe)[:, 1])
    seeds("Linear RankNet (pairwise)", lambda s: PairRankNet(best["Linear RankNet (pairwise)"]["cfg"]["C"], seed=s).fit(Xf, yf, gf).predict(Xe))
    sc = scaler(Xf)
    lr = logistic(best["Logistic regression (pointwise)"]["cfg"]["C"], sc.transform(Xf.astype(np.float64)), yf)
    S["Logistic regression (pointwise)"] = lr.decision_function(sc.transform(Xe.astype(np.float64)))[None]
    te = te.assign(noise=np.random.RandomState(1).rand(len(te)))
    S["Random order"] = te.noise.to_numpy()[None]
    S["Supplier popularity"] = (te.total + 1e-6 * te.noise).to_numpy()[None]
    S["Category history"] = (te.cat2 + 2 * te.cat3 + 4 * te.cat4 + 8 * te.cat5 + 1e-6 * te.noise).to_numpy()[None]
    S["Buyer incumbency"] = (te.buyer_n + 3 * te.buyer_div_n + 1e-3 * te.total + 1e-6 * te.noise).to_numpy()[None]
    S["Similar-lot text kNN"] = (te.knn_sum + te.knn_max + 1e-6 * te.noise).to_numpy()[None]
    S["Rank fusion (no learning)"] = te.rrf.to_numpy()[None]

    op = te.retrieved.to_numpy()
    qs = pd.unique(te.q)
    codes, W = boot_weights(L.tender_id.to_numpy()[qs], N_BOOT)
    def ev(s, mask, **k):
        d = te[mask]
        return per_query(d.q.to_numpy(), d.y.to_numpy(), s[mask], nwin, **{a: (b[mask] if a == "keep" else {x: y[mask] for x, y in b.items()} if a == "extra" else b) for a, b in k.items()}).reindex(qs)
    def avg(name, mask, **k):
        f = [ev(s, mask, **k) for s in S[name]]
        return sum(f) / len(f), [x.ndcg.mean() for x in f]

    # ------------------------------------------------------------------ Table: ranking, operational and oracle-seeded
    rank, per = {}, {}
    for name in S:
        for setting, mask in (("operational", op), ("oracle", np.ones(len(te), bool))):
            f, sd = avg(name, mask); per[name, setting] = f
            rank.setdefault(name, {})[setting] = dict(ndcg=ci(f.ndcg, codes, W), recall=ci(f.recall, codes, W), hit=ci(f.hit, codes, W),
                                                      mrr=ci(f.mrr, codes, W), seed_sd=float(np.std(sd, ddof=1)) if len(sd) > 1 else None)
    main_name = max(("LambdaMART", "LambdaMART (monotone)"), key=lambda n: best[n]["val_ndcg10"])
    ref = per[main_name, "operational"].ndcg
    for name in S:
        if name != main_name:
            rank[name]["diff_main_minus_this"] = ci(ref, codes, W, per[name, "operational"].ndcg)
    J("ranking", dict(main=main_name, n_queries=len(qs), n_tenders=W.shape[1], pairs_operational=int(op.sum()), pairs_oracle=len(te),
                      winners=int(nwin[qs].sum()), systems=rank))
    print(pd.DataFrame({n: {s + "_" + m: rank[n][s][m]["mean"] for s in ("operational", "oracle") for m in ("ndcg", "recall", "mrr")} for n in rank}).T.round(4).to_string(), flush=True)
    imp = lgbm(best[main_name]["cfg"], Xf, yf, gf, best[main_name]["rounds"], 42).feature_importance("gain")
    J("importance", dict(sorted(zip(FEATURES, (imp / imp.sum()).round(4)), key=lambda x: -x[1])))

    np.save(OUT_DATA / "main_scores.npy", S[main_name])
    te.drop(columns=["noise"]).to_parquet(OUT_DATA / "test_pool.parquet", index=False)
    # validation scores of the train-only model, for beta / penalty selection
    vm = lgbm(best[main_name]["cfg"], Xt, yt, gt, best[main_name]["rounds"], 42)
    va_op.assign(score=vm.predict(Xv)).to_parquet(OUT_DATA / "val_pool.parquet", index=False)
    # gate-status-as-feature and eligible-only training baselines
    for prof in ("gB",):
        X2 = np.c_[Xf, FV[prof]]; e2 = np.c_[Xe, te[prof]]
        cfg = {k: v for k, v in best["LambdaMART"]["cfg"].items()}; r = best["LambdaMART"]["rounds"]
        a = np.array([lgbm(cfg, X2, yf, gf, r, s).predict(e2) for s in SEEDS])
        E = FV[FV[prof] == 1]; E = has_pos(E)
        cfgm, rm = best[main_name]["cfg"], best[main_name]["rounds"]
        b = np.array([lgbm(cfgm, E[FEATURES].to_numpy(), E.y.to_numpy(), groups(E), rm, s).predict(Xe) for s in SEEDS])
        np.savez(OUT_DATA / "constraint_baselines.npz", status_feature=a, eligible_only=b)
    print("done", round(time.time() - t0))


if __name__ == "__main__":
    main()
