"""Gate, constraint-handling baselines, lazy review, RCI and subgroup experiments."""
import json
import numpy as np
import pandas as pd
from .config import OUT_DATA, OUT_RES, SEEDS, N_BOOT
from .experiments import load, J
from .metrics import per_query, boot_weights, ci
from . import gate as G

K = 10
CRIT = ["trading history (Annex XII, I.c)", "reference in same CPV division (Annex XII, II.a.ii)",
        "manpower bracket on file (Annex XII, II.h)", "registered activity seen in division (Art. 58.2)"]


def within(q, x):
    """Min-max scale inside each query; LambdaMART scores have no meaning across queries."""
    g = pd.Series(x).groupby(np.asarray(q))
    lo, hi = g.transform("min").to_numpy(), g.transform("max").to_numpy()
    return (x - lo) / np.where(hi > lo, hi - lo, 1)


def criteria(d, comp):
    """Lower/upper evidence bounds of the four optional criteria."""
    age = np.expm1(d.log_age.to_numpy()) / 365.25
    P = comp["_staff"][d.c.to_numpy()]
    c1 = np.minimum(age / 3, 1)
    obs = [d.cat2.to_numpy() > 0, P == G.PASS, d.naf_given_cpv.to_numpy() > 0]
    return [(c1, c1)] + [(o.astype(float), np.ones(len(d))) for o in obs]


def main():
    _, retr, L, nwin, companies = load()
    comp = G.prepare(companies)
    te = pd.read_parquet(OUT_DATA / "test_pool.parquet")
    SC = np.load(OUT_DATA / "main_scores.npy")
    bl = np.load(OUT_DATA / "constraint_baselines.npz")
    op = te.retrieved.to_numpy()
    d = te[op].reset_index(drop=True)
    SC, SF, EO = SC[:, op], bl["status_feature"][:, op], bl["eligible_only"][:, op]
    q, y = d.q.to_numpy(), d.y.to_numpy()
    qs = pd.unique(q)
    codes, W = boot_weights(L.tender_id.to_numpy()[qs], N_BOOT)
    out = {}

    # ---------------------------------------------------------------- 1. evidence census
    pubq = L["pub"].to_numpy("datetime64[D]")
    aw = pd.read_parquet(OUT_DATA / "awards.parquet")
    ci_ = {c: i for i, c in enumerate(companies.company_id)}
    li = {l: i for i, l in enumerate(L.lot_id)}
    aw = aw[aw.lot_id.isin(li)]
    wq, wc = aw.lot_id.map(li).to_numpy(), aw.company_id.map(ci_).to_numpy()
    test_lot = L.split.to_numpy(str)[wq] == "test"
    pops = {"catalogue at test start": (np.arange(len(companies)), np.full(len(companies), pubq[qs].min())),
            "retrieved test pairs": (d.c.to_numpy(), pubq[q]),
            "awarded test pairs": (wc[test_lot], pubq[wq[test_lot]]),
            "awarded pairs, all lots": (wc, pubq[wq])}
    cen = {}
    for n, (c, t) in pops.items():
        pr = G.predicates(comp, c, t)
        rows = {f"P{i+1}": pr[i] for i in range(3)} | {"Profile A": G.combine(pr[:2]), "Profile B": G.combine(pr)}
        cen[n] = {"n": len(c), **{k: {o: int((v == s).sum()) for o, s in (("PASS", 1), ("UNKNOWN", 0), ("FAIL", -1))} for k, v in rows.items()}}
    raw_bad = ~companies.siren_format.to_numpy()
    cen["leading_zero"] = dict(companies=int(raw_bad.sum()), valid_after_padding=int((comp["_ident"][raw_bad] == 1).sum()),
                               awarded_pairs=int(raw_bad[wc].sum()), awarded_test_pairs=int(raw_bad[wc[test_lot]].sum()))
    late = companies.reg_date.to_numpy("datetime64[D]")[wc] > pubq[wq]
    late2 = companies.reg_date.to_numpy("datetime64[D]")[wc] > L.award.to_numpy("datetime64[D]")[wq]
    cen["winner_registered_after"] = dict(publication=int(late.sum()), award=int(late2.sum()), companies=int(len(set(wc[late]))))
    J("census", cen)

    # ---------------------------------------------------------------- 2. policies
    def run(scores, keep=None, extra=None):
        f = [per_query(q, y, s, nwin, keep=keep, extra=extra).reindex(qs) for s in scores]
        return sum(f) / len(f)
    pol, perq = {}, {}
    for prof in ("gA", "gB"):
        g = d[prof].to_numpy()
        ex = {"unk": (g == 0).astype(int), "fail": (g == -1).astype(int)}
        def post(s):       # truncate to ten, then delete non-eligible rows
            o = np.lexsort((-s, q)); qq = q[o]
            first = np.r_[True, qq[1:] != qq[:-1]]
            r = np.arange(len(qq)) - np.maximum.accumulate(np.where(first, np.arange(len(qq)), 0))
            m = np.zeros(len(q), bool); m[o[r < K]] = True
            return m & (g == 1)
        P = {"No gate": run(SC, None, ex),
             "Relaxed gate (UNKNOWN as PASS)": run(SC, g >= 0, ex),
             "Post-filter of top 10": sum(per_query(q, y, s, nwin, keep=post(s), extra=ex).reindex(qs).fillna(0) for s in SC) / len(SC),
             "Strict gate": run(SC, g == 1, ex)}
        if prof == "gB":
            P["Gate status as ranker feature"] = run(SF, None, ex)
            P["Strict gate, trained on eligible pairs only"] = run(EO, g == 1, ex)
        sd = pd.Series(SC.mean(0)).groupby(q).transform("std").to_numpy()
        for lam in (.1, .25, .5, 1, 2, 4, 8):
            P[f"Soft penalty, {lam:g} SD"] = run(SC - lam * sd * (g < 1), None, ex)
        for n, f in P.items():
            pol.setdefault(prof, {})[n] = dict(ndcg=ci(f.ndcg, codes, W), recall=ci(f.recall, codes, W), mrr=ci(f.mrr, codes, W),
                                               shown=float(f.shown.mean()), unk=float(f.unk.mean()), fail=float(f.fail.mean()),
                                               lots_with_nonclear=float(((f.unk + f.fail) > 0).mean()),
                                               empty=float((f.shown == 0).mean()), diff_vs_nogate=ci(f.ndcg, codes, W, P["No gate"].ndcg))
            perq[prof, n] = f
    J("policies", pol)
    for p in pol:
        print(p, pd.DataFrame({n: {m: (v[m]["mean"] if isinstance(v[m], dict) else v[m]) for m in ("ndcg", "recall", "mrr", "shown", "unk", "fail")} for n, v in pol[p].items()}).T.round(4).to_string(), flush=True)

    # ---------------------------------------------------------------- 3. RCI: beta, weights, masking
    va = pd.read_parquet(OUT_DATA / "val_pool.parquet")
    w0, betas = np.full(4, .25), [0, .05, .1, .2, .3, .5]
    Cv, Ct = criteria(va, comp), criteria(d, comp)
    lov, _ = G.rci_bounds(Cv, w0)
    av, A = within(va.q, va.score.to_numpy()), np.array([within(q, s) for s in SC])
    nv = lambda s, k: per_query(va.q.to_numpy(), va.y.to_numpy(), s, nwin, keep=k).ndcg.mean()
    kv, kt = va.gA.to_numpy() == 1, d.gA.to_numpy() == 1
    val = {b: nv((1 - b) * av + b * lov, kv) for b in betas}
    beta = max(b for b in betas if val[b] >= .99 * val[0])
    lo, hi = G.rci_bounds(Ct, w0)
    rc = dict(criteria=CRIT, val_ndcg={str(b): v for b, v in val.items()}, beta=beta, test={}, prevalence_observed=[float((l == u).mean()) for l, u in Ct],
              winner_mean_lower=float(100 * lo[y == 1].mean()), other_mean_lower=float(100 * lo[y == 0].mean()),
              mean_lower=float(100 * lo.mean()), mean_upper=float(100 * hi.mean()))
    base = run(A, kt)
    for b in betas:
        f = run((1 - b) * A + b * lo, kt, {"lo": lo})
        rc["test"][str(b)] = dict(ndcg=ci(f.ndcg, codes, W), recall=ci(f.recall, codes, W), diff=ci(f.ndcg, codes, W, base.ndcg),
                                  mean_rci_top10=float(100 * (f.lo / f.shown.clip(lower=1)).mean()))
    rs = np.random.RandomState(3)
    ws = rs.dirichlet(np.ones(4), 100)
    b_ = beta if beta > 0 else .1
    vals = [run([(1 - b_) * A[2] + b_ * G.rci_bounds(Ct, w)[0]], kt).ndcg.mean() for w in ws]
    rc["weight_sensitivity"] = dict(beta=b_, draws=100, equal=float(run([(1 - b_) * A[2] + b_ * lo], kt).ndcg.mean()), min=min(vals), max=max(vals), sd=float(np.std(vals)))
    rc["masking"] = {}
    for p in (0, .1, .3, .5):
        v = []
        for r in range(10 if p else 1):
            rr = np.random.RandomState(100 + r)
            Cm = [(np.where(rr.rand(len(d)) < p, 0, l), u) for l, u in Ct]
            v.append(run([(1 - b_) * A[2] + b_ * G.rci_bounds(Cm, w0)[0]], kt).ndcg.mean())
        rc["masking"][str(p)] = dict(mean=float(np.mean(v)), sd=float(np.std(v)))
    J("rci", rc); print(json.dumps({k: rc[k] for k in ("val_ndcg", "beta", "weight_sensitivity", "masking", "prevalence_observed")}, indent=0), flush=True)

    # ---------------------------------------------------------------- 4. lazy review against exhaustive review
    bounds = np.r_[0, np.flatnonzero(q[1:] != q[:-1]) + 1, len(q)]
    lz = {}
    for prof in ("gA", "gB"):
        g = d[prof].to_numpy()
        for bb in sorted({0.0, float(b_)}):
            for p in (1., .8, .5):
                R, X, nd_, rc_, same = [], [], [], [], 0
                for si in range(len(SEEDS)):
                    rr = np.random.RandomState(1000 + si)
                    okp = (rr.rand(len(d)) < p) | (y == 1)            # an awarded supplier was accepted by the buyer
                    res = rr.rand(len(d))
                    ul, uh = (1 - bb) * A[si] + bb * lo, (1 - bb) * A[si] + bb * hi
                    tru = np.where(g == 0, ul + res * (uh - ul), ul)
                    uh = np.where(g == 1, ul, uh)                      # eligible rows are scored at their floor
                    for a, z in zip(bounds[:-1], bounds[1:]):
                        acc, rev = G.lazy_review(ul[a:z], uh[a:z], g[a:z], K, lambda i: (okp[a + i], tru[a + i]))
                        fin = np.flatnonzero((g[a:z] == 1) | ((g[a:z] == 0) & okp[a:z]))
                        full = fin[np.argsort(-tru[a:z][fin], kind="stable")][:K]
                        same += np.allclose(np.sort(tru[a:z][acc]), np.sort(tru[a:z][full]))
                        R.append(len(rev)); X.append(int((g[a:z] == 0).sum()))
                        yy = y[a:z][acc]; n = nwin.loc[q[a]]
                        nd_.append((yy / np.log2(np.arange(2, len(yy) + 2))).sum() / (1 / np.log2(np.arange(2, min(n, K) + 2))).sum()); rc_.append(yy.sum() / n)
                m = lambda v: np.array(v, float).reshape(len(SEEDS), -1).mean(0)
                lz[f"{prof}|beta={bb:g}|pass={p:g}"] = dict(reviews=ci(m(R), codes, W), median=float(np.median(R)), p95=float(np.percentile(R, 95)),
                    exhaustive=ci(m(X), codes, W), identical=same / len(R), ndcg=ci(m(nd_), codes, W), recall=ci(m(rc_), codes, W))
                print(prof, bb, p, {k: (round(v["mean"], 4) if isinstance(v, dict) else v) for k, v in lz[f"{prof}|beta={bb:g}|pass={p:g}"].items()}, flush=True)
    J("lazy_review", lz)

    # budgeted review: B reviews per lot, winners pass, everyone else passes too (they compete for slots)
    g, bud = d.gB.to_numpy(), {}
    rr = np.random.RandomState(5)
    for name in ("model order", "retrieval order", "random order"):
        for B in (0, 1, 2, 3, 5, 10, 20):
            fs = []
            for si in range(len(SEEDS)):
                pri = {"model order": A[si], "retrieval order": d.rrf.to_numpy(), "random order": rr.rand(len(d))}[name]
                pri = np.where(g == 0, pri, -np.inf)
                o = np.lexsort((-pri, q)); qq = q[o]; first = np.r_[True, qq[1:] != qq[:-1]]
                r = np.arange(len(qq)) - np.maximum.accumulate(np.where(first, np.arange(len(qq)), 0))
                k = np.zeros(len(q), bool); k[o[r < B]] = True
                fs.append(per_query(q, y, SC[si], nwin, keep=(g == 1) | (k & (g == 0))).reindex(qs))
            f = sum(fs) / len(fs)
            bud.setdefault(name, {})[B] = dict(ndcg=ci(f.ndcg, codes, W), recall=ci(f.recall, codes, W))
    J("budget", bud)

    # ---------------------------------------------------------------- 5. controlled simulation of evidence quality (SYNTHETIC)
    sim, pi = [], .05
    sc = SC[2]
    for miss in (0., .1, .3, .5):
        for err in (0., .01, .02, .05, .1):
            z = {k: [] for k in ("strict", "relaxed", "soft")}
            for r in range(10):
                rr = np.random.RandomState(r)
                bad = (rr.rand(len(companies)) < pi)[d.c]
                u = rr.rand(len(companies))[d.c]
                rec = np.where(u < miss, 0, np.where(u < miss + (1 - miss) * err, np.where(bad, 1, -1), np.where(bad, -1, 1)))
                e = {"bad": bad.astype(int)}
                sd = pd.Series(sc).groupby(q).transform("std").to_numpy()
                for n, (s, k) in dict(strict=(sc, rec == 1), relaxed=(sc, rec >= 0), soft=(sc - sd * (rec < 1), None)).items():
                    f = per_query(q, y, s, nwin, keep=k, extra=e)
                    z[n].append(f.bad.sum() / f.shown.sum())
            sim.append(dict(missing=miss, error=err, prevalence=pi, **{n: float(np.mean(v)) for n, v in z.items()}, **{n + "_sd": float(np.std(v)) for n, v in z.items()}))
    J("simulation", sim)

    # ---------------------------------------------------------------- 6. subgroups and who lands in UNKNOWN
    sub = {}
    f0, fB = perq["gB", "No gate"], perq["gB", "Strict gate"]
    seen = set(L.buyer_id[L.split == "train"])
    b = L.buyer_id.to_numpy()[qs]
    s_ = np.array([x in seen for x in b])
    rq = retr[retr.split == "test"].set_index("q").loc[qs]
    slices = {"buyer in training partition": s_, "buyer not in training partition": ~s_,
              "all winners have prior awards": (rq.cold == 0).to_numpy(), "all winners are first-time": (rq.cold == rq.n_win).to_numpy(),
              "CPV missing": (L.cpv.to_numpy(str)[qs] == "")}
    for n, m in slices.items():
        cd, Wd = boot_weights(L.tender_id.to_numpy()[qs][m], N_BOOT)
        sub[n] = dict(lots=int(m.sum()), tenders=int(len(set(L.tender_id.to_numpy()[qs][m]))),
                      retrieval=ci(rq["fused@200"].to_numpy()[m], cd, Wd), ndcg=ci(f0.ndcg.to_numpy()[m], cd, Wd), recall=ci(f0.recall.to_numpy()[m], cd, Wd),
                      gated_ndcg=ci(fB.ndcg.to_numpy()[m], cd, Wd))
    J("subgroups", sub)
    st = comp["_staff"]; aw_n = np.bincount(wc, minlength=len(companies))
    age = (pubq[qs].min() - companies.reg_date.to_numpy("datetime64[D]")).astype(int) / 365.25
    lf = companies.lf_code.fillna("").str[:1].to_numpy()
    eq = {}
    def rate(n, m):
        k, N = int((st[m] == 0).sum()), int(m.sum())
        if N < 30: return
        ph, zc = k / N, 1.96
        c = (ph + zc**2 / (2 * N)) / (1 + zc**2 / N); h = zc * np.sqrt(ph * (1 - ph) / N + zc**2 / (4 * N * N)) / (1 + zc**2 / N)
        eq[n] = dict(n=N, unknown=ph, lo=c - h, hi=c + h)
    sup = aw_n > 0
    rate("all awarded firms", sup)
    for a, z_, n in ((-5, 3, "age under 3 years"), (3, 10, "age 3-10 years"), (10, 25, "age 10-25 years"), (25, 200, "age over 25 years")):
        rate(n, sup & (age >= a) & (age < z_))
    for a, z_, n in ((1, 2, "1 award"), (2, 5, "2-4 awards"), (5, 10**6, "5 or more awards")):
        rate(n, sup & (aw_n >= a) & (aw_n < z_))
    for code, n in (("5", "commercial company"), ("9", "association or foundation"), ("1", "sole trader"), ("7", "public-law body"), ("3", "foreign legal form"), ("", "legal form missing")):
        rate(n, sup & (lf == code))
    J("equity", eq)
    print(pd.DataFrame(eq).T.round(3).to_string()); print(pd.DataFrame({n: {"lots": v["lots"], "ret": v["retrieval"]["mean"], "nd": v["ndcg"]["mean"], "g": v["gated_ndcg"]["mean"]} for n, v in sub.items()}).T.round(3).to_string())


if __name__ == "__main__":
    main()
