"""Second-pass checks: text leakage, neural baseline, ablations, later windows, review rules, reviewer error,
missing-evidence sweep, and outcomes for young firms. Reads the frozen pools; writes experiments/frontiers/robust_*.json.

  python -m src.frontiers.robustness [part ...]      parts: leak neural ensemble ablation windows review young
"""
import sys
import time
import numpy as np
import pandas as pd
import scipy.sparse as sp
from sklearn.preprocessing import StandardScaler
from .config import OUT_DATA, OUT_RES, SEEDS, N_BOOT, TOPK_RETRIEVE
from .experiments import load, groups, lgbm, J, FEATURES, REL, NEG_FRAC
from .metrics import per_query, boot_weights, ci
from .ledger import World, Ledger, CHANNELS, norm
from . import gate as G
import json

GROUPS = {"category history": ["cat2", "cat3", "cat4", "cat5", "total", "log_recency"], "buyer history": ["buyer_n", "buyer_div_n"],
          "text": ["knn_sum", "knn_max", "own_text"], "register": ["naf_given_cpv", "same_dept", "same_region", "log_age"]}


def cols(names):
    return [f for f in FEATURES if f in names or f.replace("rel_", "") in names]


class Data:
    def __init__(self):
        df, self.retr, self.L, self.nwin, self.companies = load()
        self.comp = G.prepare(self.companies)
        self.pub = self.L["pub"].to_numpy("datetime64[D]"); self.award = self.L["award"].to_numpy("datetime64[D]")
        df = df[df.retrieved].reset_index(drop=True)
        df["gB"] = G.combine(G.predicates(self.comp, df.c.to_numpy(), self.pub[df.q]))
        self.df, self.best = df, json.load(open(OUT_RES / "tuning.json"))["best"]
        rs = np.random.RandomState(0)
        self.keep = (df.y.to_numpy() == 1) | (rs.rand(len(df)) < NEG_FRAC)
        self.haspos = (df.groupby("q").y.transform("max") > 0).to_numpy()
        self.te = df[df.split == "test"].reset_index(drop=True)
        self.qs = pd.unique(self.te.q)
        self.codes, self.W = boot_weights(self.L.tender_id.to_numpy()[self.qs], N_BOOT)
        self.SC = np.load(OUT_DATA / "main_scores.npy")[:, pd.read_parquet(OUT_DATA / "test_pool.parquet", columns=["retrieved"]).retrieved.to_numpy()]

    def fit_rows(self, mask):
        return self.df[mask & self.keep & self.haspos]

    def ev(self, s, d=None, **k):
        d = self.te if d is None else d
        return per_query(d.q.to_numpy(), d.y.to_numpy(), np.asarray(s), self.nwin, **k)


# ------------------------------------------------------------------------------------------------ text leakage
def leak(D):
    """Does the lot text name the winner? If it did, own-text similarity would leak the outcome."""
    L, C = D.L, D.companies
    txt = (" " + (L.tender_title.fillna("") + " " + L.title.fillna("") + " " + L.desc.fillna("")).map(norm) + " ").to_numpy()
    name = C.label.map(norm).to_numpy()
    aw = pd.read_parquet(OUT_DATA / "awards.parquet")
    li, ci_ = {x: i for i, x in enumerate(L.lot_id)}, {x: i for i, x in enumerate(C.company_id)}
    aw = aw[aw.lot_id.isin(li)]; q, c = aw.lot_id.map(li).to_numpy(), aw.company_id.map(ci_).to_numpy()
    long_ = np.array([len(name[i]) >= 6 for i in c])
    rs = np.random.RandomState(0); r = rs.permutation(c)
    hit = lambda cc: np.array([len(name[j]) >= 6 and f" {name[j]} " in txt[i] for i, j in zip(q, cc)])
    h, h0 = hit(c), hit(r)
    attr = np.array(["attributaire" in t or "titulaire du marche" in t for t in txt])
    ex = [(name[j], txt[i][:160]) for i, j, x in zip(q, c, h) if x][:8]
    out = dict(pairs=len(c), names_tested=int(long_.sum()), winner_named_in_text=int(h.sum()), random_firm_named_in_text=int(h0.sum()),
               lots_mentioning_award_wording=int(attr.sum()))
    # effect of removing every such lot from the test metric
    bad = set(q[h]); f = sum(D.ev(s) for s in D.SC) / len(D.SC); m = ~f.index.isin(bad)
    out.update(test_lots_named=int((~m).sum()), ndcg_all=float(f.ndcg.mean()), ndcg_without_named=float(f.ndcg[m].mean()))
    J("robust_leak", out); print(out); print(*ex, sep="\n")


# ------------------------------------------------------------------------------------------------ neural baseline
def neural_trainer(D):
    """RankNet as a multilayer perceptron (two hidden layers) on the same features, rows and 12-trial budget."""
    import torch
    torch.set_num_threads(2)

    def train(a, cfg, seed, epochs, val=None):
        torch.manual_seed(seed); rs = np.random.RandomState(seed)
        sc = StandardScaler().fit(a[FEATURES].to_numpy())
        X = torch.tensor(sc.transform(a[FEATURES].to_numpy()), dtype=torch.float32)
        y = a.y.to_numpy(); g = groups(a); st = np.r_[0, np.cumsum(g)[:-1]]
        pos = np.flatnonzero(y == 1); qi = np.repeat(np.arange(len(g)), g)
        h = cfg["hidden"]
        net = torch.nn.Sequential(torch.nn.Linear(X.shape[1], h), torch.nn.ReLU(), torch.nn.Dropout(cfg["dropout"]),
                                  torch.nn.Linear(h, h // 2), torch.nn.ReLU(), torch.nn.Dropout(cfg["dropout"]), torch.nn.Linear(h // 2, 1))
        opt = torch.optim.AdamW(net.parameters(), lr=cfg["lr"], weight_decay=cfg["wd"])
        hist, bestv, state = [], -1, None
        for ep in range(epochs):
            net.train(); p = rs.permutation(np.repeat(pos, 20))
            j = st[qi[p]] + (rs.rand(len(p)) * g[qi[p]]).astype(int)
            ok = y[j] == 0; p, j = p[ok], j[ok]
            for b in range(0, len(p), 4096):
                loss = torch.nn.functional.softplus(-(net(X[p[b:b + 4096]]) - net(X[j[b:b + 4096]]))).mean()
                opt.zero_grad(); loss.backward(); opt.step()
            if val is not None:
                net.eval()
                with torch.no_grad():
                    v = D.ev(net(torch.tensor(sc.transform(val[FEATURES].to_numpy()), dtype=torch.float32)).numpy().ravel(), val).ndcg.mean()
                hist.append(v)
                if v > bestv: bestv, state = v, ep + 1
                if ep + 1 - state >= 6: break
        net.eval()
        return (lambda d: net(torch.tensor(sc.transform(d[FEATURES].to_numpy()), dtype=torch.float32)).detach().numpy().ravel()), bestv, state
    return train


def neural(D):
    df, train = D.df, neural_trainer(D)
    a, v = D.fit_rows(df.split.to_numpy() == "train"), df[df.split == "validation"]
    rs, log = np.random.RandomState(7), []
    for i in range(12):
        c = dict(hidden=int(rs.choice([32, 64, 128])), dropout=float(rs.choice([0, .2, .4])), lr=float(rs.choice([3e-4, 1e-3, 3e-3])), wd=float(rs.choice([1e-4, 1e-2])))
        _, s, e = train(a, c, 42, 40, v); log.append(dict(cfg=c, val_ndcg10=s, epochs=e)); print(i, log[-1], flush=True)
    b = max(log, key=lambda x: x["val_ndcg10"])
    fv = D.fit_rows(df.split.to_numpy() != "test")
    S = np.array([train(fv, b["cfg"], s, b["epochs"])[0](D.te) for s in SEEDS])
    np.save(OUT_DATA / "neural_scores.npy", S)
    f = [D.ev(s) for s in S]; m = sum(f) / len(f); ref = sum(D.ev(s) for s in D.SC) / len(D.SC)
    out = dict(best=b, log=log, ndcg=ci(m.ndcg, D.codes, D.W), recall=ci(m.recall, D.codes, D.W), mrr=ci(m.mrr, D.codes, D.W),
               seed_sd=float(np.std([x.ndcg.mean() for x in f], ddof=1)), diff_main_minus_this=ci(ref.ndcg, D.codes, D.W, m.ndcg))
    J("robust_neural", out); print({k: out[k] for k in ("best", "ndcg", "recall", "diff_main_minus_this")})


# ------------------------------------------------------------------------------------------------ model combination
def ensemble(D):
    """Equal-weight mean of per-lot standardized scores. The member set is chosen on validation NDCG@10 only."""
    from itertools import combinations
    from sklearn.ensemble import RandomForestClassifier
    N = ("LambdaMART", "LambdaMART (monotone)", "Random forest (pointwise)", "Neural RankNet (pairwise)")
    a, v = D.fit_rows(D.df.split.to_numpy() == "train"), D.df[D.df.split == "validation"]
    fv = D.fit_rows(D.df.split.to_numpy() != "test")
    nb = json.load(open(OUT_RES / "robust_neural.json"))["best"]; train = neural_trainer(D)

    def z(s, d):
        g = pd.Series(np.asarray(s, float)).groupby(d.q.to_numpy())
        return ((s - g.transform("mean")) / g.transform("std").replace(0, 1)).to_numpy()

    def scores(fit, d, seed):
        X, y, g = fit[FEATURES].to_numpy(), fit.y.to_numpy(), groups(fit); Z = d[FEATURES].to_numpy(); o = {}
        for n in N[:2]:
            o[n] = lgbm(D.best[n]["cfg"], X, y, g, D.best[n]["rounds"], seed).predict(Z)
        o[N[2]] = RandomForestClassifier(150, n_jobs=2, max_samples=.3, random_state=seed, **D.best[N[2]]["cfg"]).fit(X, y).predict_proba(Z)[:, 1]
        o[N[3]] = train(fit, nb["cfg"], seed, nb["epochs"])[0](d)
        return {n: z(s, d) for n, s in o.items()}

    sv = scores(a, v, 42); val = {c: float(D.ev(sum(sv[n] for n in c), v).ndcg.mean()) for k in range(1, 5) for c in combinations(N, k)}
    pick = max(val, key=val.get); print(pick, val, flush=True)
    st = [scores(fv, D.te, s) for s in SEEDS]
    S = np.array([sum(o[n] for n in pick) for o in st]); np.save(OUT_DATA / "ensemble_scores.npy", S)
    f = [D.ev(s) for s in S]; m = sum(f) / len(f); ref = sum(D.ev(s) for s in D.SC) / len(D.SC)
    J("robust_ensemble", dict(validation={" + ".join(k): x for k, x in val.items()}, chosen=list(pick),
                              **{k: ci(m[k], D.codes, D.W) for k in ("ndcg", "recall", "mrr")},
                              diff_vs_main=ci(m.ndcg, D.codes, D.W, ref.ndcg), diff_vs_main_recall=ci(m.recall, D.codes, D.W, ref.recall)))
    print(m[["ndcg", "recall", "mrr"]].mean(), ci(m.ndcg, D.codes, D.W, ref.ndcg))


# ------------------------------------------------------------------------------------------------ ablations
def ablation(D):
    b = D.best["LambdaMART"]; fv = D.fit_rows(D.df.split.to_numpy() != "test")
    ref = sum(D.ev(s) for s in D.SC) / len(D.SC)
    sets = {"all features": FEATURES, "without fused score": [f for f in FEATURES if f not in ("rrf", "rel_rrf")]}
    base = sets["without fused score"]
    for n, g in GROUPS.items():
        sets[f"without fused score and {n}"] = [f for f in base if f not in cols(g)]
        sets[f"{n} only"] = cols(g)
    out = {}
    for n, fs in sets.items():
        fs = list(fs)
        s = [lgbm(b["cfg"], fv[fs].to_numpy(), fv.y.to_numpy(), groups(fv), b["rounds"], x).predict(D.te[fs].to_numpy()) for x in SEEDS]
        f = sum(D.ev(x) for x in s) / len(s)
        out[n] = dict(n_features=len(fs), ndcg=ci(f.ndcg, D.codes, D.W), recall=ci(f.recall, D.codes, D.W), diff_vs_full=ci(f.ndcg, D.codes, D.W, ref.ndcg))
        print(n, len(fs), round(out[n]["ndcg"]["mean"], 4), round(out[n]["diff_vs_full"]["mean"], 4), flush=True)
    # retrieval: leave one channel out, same weights otherwise
    w = World(); L = Ledger(w); wt = json.load(open(OUT_RES / "retrieval_config.json"))["weights"]; rec = []
    for q in D.qs:
        ch = L.channels(L.score(q)); win = w.winners(q); r = {}
        for drop in (None,) + CHANNELS:
            s, _ = L.fuse(ch, {c: (0 if c == drop else v) for c, v in wt.items()})
            r[str(drop)] = np.isin(win, np.argsort(-(s + w.tie * 1e-3), kind="stable")[:200]).mean()
        rec.append(r)
    r = pd.DataFrame(rec); full = r["None"]
    out["retrieval"] = {("all channels" if c == "None" else f"without {c}"): dict(recall200=ci(r[c], D.codes, D.W), diff=ci(r[c], D.codes, D.W, full)) for c in r}
    print({k: round(v["recall200"]["mean"], 4) for k, v in out["retrieval"].items()})
    J("robust_ablation", out)


# ------------------------------------------------------------------------------------------------ vectorized review rules
def order_in_query(q, s, valid):
    """Rank of each valid row inside its query by descending score (0-based); others get a large rank."""
    o = np.lexsort((-np.where(valid, s, -np.inf), q)); qq = q[o]
    first = np.r_[True, qq[1:] != qq[:-1]]
    r = np.empty(len(q), int); r[o] = np.arange(len(q)) - np.maximum.accumulate(np.where(first, np.arange(len(q)), 0))
    return np.where(valid, r, 10**6), o


def lazy(q, s, g, ok, k):
    """beta = 0 form of Algorithm 1. Returns (shown mask, reviewed mask). Checked against gate.lazy_review in the tests."""
    valid = g >= 0; acc = valid & ((g == 1) | ok)
    _, o = order_in_query(q, s, valid)
    a = acc[o].astype(int); cs = np.cumsum(a); qq = q[o]; first = np.r_[True, qq[1:] != qq[:-1]]
    base = np.maximum.accumulate(np.where(first, cs - a, 0))
    before = cs - a - base                                    # accepted ahead of this row
    m = np.zeros(len(q), bool); m[o] = before < k
    return acc & m, (g == 0) & m


def fixed(q, s, g, ok, k, m):
    """Check once every UNKNOWN firm among the first m; unchecked UNKNOWN firms stay withheld."""
    r, _ = order_in_query(q, s, g >= 0); rev = (g == 0) & (r < m)
    a = (g == 1) | (rev & ok); r2, _ = order_in_query(q, s, a)
    return a & (r2 < k), rev


def per_lot(q, x, qs):
    return pd.Series(x.astype(float)).groupby(q).sum().reindex(qs).to_numpy()


def review(D):
    d, q, y, g = D.te, D.te.q.to_numpy(), D.te.y.to_numpy(), D.te.gB.to_numpy()
    out = dict(rules={}, sizes={}, errors={}, missing={})
    avg = lambda fn: np.mean([fn(i) for i in range(len(SEEDS))], axis=0)
    C = lambda v: ci(v, D.codes, D.W)
    okp = lambda i, p: (np.random.RandomState(1000 + i).rand(len(d)) < p) | (y == 1)
    same = lambda a, b: 1 - (per_lot(q, a != b, D.qs) > 0)
    # 1. review rules
    for p in (1., .8, .5):
        for name, fn in {"lazy review": lambda s, ok: lazy(q, s, g, ok, 10), **{f"top {m} once": (lambda s, ok, m=m: fixed(q, s, g, ok, 10, m)) for m in (10, 15, 20, 50, TOPK_RETRIEVE)}}.items():
            def one(i):
                ok = okp(i, p); full, _ = lazy(q, D.SC[i], g, ok, 10); a, r = fn(D.SC[i], ok)
                return np.array([per_lot(q, r, D.qs), same(a, full), per_lot(q, a, D.qs)])
            v = avg(one); out["rules"][f"{name}|pass={p:g}"] = dict(checks=C(v[0]), same_list=C(v[1]), shown=float(v[2].mean()))
            print(name, p, round(v[0].mean(), 3), round(v[1].mean(), 4), flush=True)
    # 2. shortlist length and pool size
    for k in (5, 10, 20):
        for M in (50, 100, 200):
            inp = order_in_query(q, d.rrf.to_numpy(), np.ones(len(d), bool))[0] < M; gg = np.where(inp, g, -1)
            v = avg(lambda i: np.array([per_lot(q, lazy(q, D.SC[i], gg, okp(i, 1.), k)[1], D.qs), per_lot(q, gg == 0, D.qs)]))
            out["sizes"][f"k={k}|pool={M}"] = dict(lazy=C(v[0]), all=C(v[1]))
    # 3. reviewer error: true pass rate 80%, reviewer wrongly passes / wrongly fails with the same rate e
    for e in (0, .05, .1, .2):
        for name in ("lazy", "all"):
            def one(i):
                ok = okp(i, .8); u = np.random.RandomState(2000 + i).rand(len(d)); seen = np.where(u < e, ~ok, ok)
                a, r = lazy(q, D.SC[i], g, seen, 10); ideal, _ = lazy(q, D.SC[i], g, ok, 10)
                rr = r if name == "lazy" else (g == 0)
                return np.array([per_lot(q, a & (g == 0) & ~ok, D.qs), per_lot(q, a & ideal, D.qs) / np.maximum(per_lot(q, ideal, D.qs), 1), per_lot(q, rr, D.qs)])
            v = avg(one); out["errors"][f"{name}|e={e:g}"] = dict(ineligible_shown=C(v[0]), overlap_with_ideal=C(v[1]), checks=C(v[2]))
    # 4. hide manpower evidence for a further share of firms (synthetic)
    n = len(D.companies)
    for h in (0, .1, .3, .5, .7, .9):
        def one(i):
            hid = np.random.RandomState(3000 + i).rand(n)[d.c] < h; gg = np.where((g == 1) & hid, 0, g)
            a, r = lazy(q, D.SC[i], gg, okp(i, 1.), 10); st = D.ev(D.SC[i], keep=gg == 1).reindex(D.qs).ndcg.to_numpy(); lz_ = D.ev(D.SC[i], keep=a).reindex(D.qs).ndcg.to_numpy()
            return np.array([per_lot(q, r, D.qs), per_lot(q, gg == 0, D.qs), st, lz_])
        v = avg(one); out["missing"][str(h)] = dict(unknown_share=float(v[1].mean() / per_lot(q, g >= 0, D.qs).mean()), lazy=C(v[0]), all=C(v[1]), strict_ndcg=C(v[2]), lazy_ndcg=C(v[3]))
        print("missing", h, {k: (round(x["mean"], 3) if isinstance(x, dict) else round(x, 3)) for k, x in out["missing"][str(h)].items()}, flush=True)
    # 5. checks remembered: distinct firms a buyer platform would check over the whole test period
    out["distinct"] = {n: float(np.mean([len(np.unique(d.c.to_numpy()[fn(i)])) for i in range(len(SEEDS))]))
                       for n, fn in {"lazy review": lambda i: lazy(q, D.SC[i], g, okp(i, .8), 10)[1], "top 20 once": lambda i: fixed(q, D.SC[i], g, okp(i, .8), 10, 20)[1], "all": lambda i: g == 0}.items()}
    print(out["distinct"])
    J("robust_review", out); print(json.dumps({k: v["lazy"]["mean"] for k, v in out["sizes"].items()})); print({k: (round(v["ineligible_shown"]["mean"], 3), round(v["overlap_with_ideal"]["mean"], 3)) for k, v in out["errors"].items()})


# ------------------------------------------------------------------------------------------------ later windows
def windows(D):
    """Three consecutive thirds of the test period; the model is refitted before each on every lot already awarded."""
    b, df = D.best["LambdaMART"], D.df; P = D.pub[D.qs]
    cut = [P.min()] + [np.sort(P)[int(len(P) * x)] for x in (1 / 3, 2 / 3)] + [P.max() + np.timedelta64(1, "D")]
    out = []
    for a, z in zip(cut[:-1], cut[1:]):
        m = ((D.pub[D.te.q] >= a) & (D.pub[D.te.q] < z)); t = D.te[m]; qs = pd.unique(t.q); c, W = boot_weights(D.L.tender_id.to_numpy()[qs], N_BOOT)
        fr = D.fit_rows(((df.split != "test") | (D.pub[df.q] < a)).to_numpy() & (D.award[df.q] < a))
        X, yy, gg = fr[FEATURES].to_numpy(), fr.y.to_numpy(), groups(fr)
        s = [lgbm(b["cfg"], X, yy, gg, b["rounds"], x).predict(t[FEATURES].to_numpy()) for x in SEEDS]
        e = lambda S, **k: sum(D.ev(x, t, **k).reindex(qs) for x in S) / len(S)
        re, fx, kn = e(s), e(D.SC[:, m]), e([(t.knn_sum + t.knn_max).to_numpy()]); st = e(s, keep=t.gB.to_numpy() == 1)
        rv = np.mean([per_lot(t.q.to_numpy(), lazy(t.q.to_numpy(), x, t.gB.to_numpy(), np.ones(len(t), bool), 10)[1], qs) for x in s], axis=0)
        out.append(dict(start=str(a), end=str(z - np.timedelta64(1, "D")), lots=len(qs), tenders=W.shape[1], fit_lots=int(fr.q.nunique()), refit=ci(re.ndcg, c, W), frozen=ci(fx.ndcg, c, W),
                        text=ci(kn.ndcg, c, W), diff_refit_text=ci(re.ndcg, c, W, kn.ndcg), strict=ci(st.ndcg, c, W), diff_strict=ci(st.ndcg, c, W, re.ndcg), checks=ci(rv, c, W)))
        print(out[-1], flush=True)
    J("robust_windows", out)


# ------------------------------------------------------------------------------------------------ outcomes for young and new firms
def young(D):
    d, q, y, g = D.te, D.te.q.to_numpy(), D.te.y.to_numpy(), D.te.gB.to_numpy()
    age = (D.pub[q] - D.companies.reg_date.to_numpy("datetime64[D]")[d.c]).astype(int) / 365.25
    fam = {"under 3 years": age < 3, "3 to 10 years": (age >= 3) & (age < 10), "over 10 years": age >= 10, "no earlier award": d.total.to_numpy() == 0, "earlier award": d.total.to_numpy() > 0}
    ok = np.ones(len(d), bool); ten = D.L.tender_id.to_numpy()[q]; out = {}
    top = lambda s, k: order_in_query(q, s, k)[0] < 10
    show = {"no gate": [top(s, g > -9) for s in D.SC], "strict gate": [top(s, g == 1) for s in D.SC], "lazy review": [lazy(q, s, g, ok, 10)[0] for s in D.SC]}
    for n, m in fam.items():
        w = m & (y == 1); cd, W = boot_weights(ten[w], N_BOOT); r = {p: np.mean([x[w] for x in v], axis=0) for p, v in show.items()}
        out[n] = dict(retrieved_winners=int(w.sum()), unknown_share=float((g[w] == 0).mean()), share_of_slots={p: float(np.mean([x[m].sum() / x.sum() for x in v])) for p, v in show.items()},
                      top10={p: ci(v, cd, W) for p, v in r.items()}, strict_minus_none=ci(r["strict gate"], cd, W, r["no gate"]), lazy_minus_none=ci(r["lazy review"], cd, W, r["no gate"]))
        print(n, out[n]["retrieved_winners"], {p: round(v["mean"], 3) for p, v in out[n]["top10"].items()}, {p: round(v, 3) for p, v in out[n]["share_of_slots"].items()}, flush=True)
    J("robust_young", out)


PARTS = dict(leak=leak, neural=neural, ensemble=ensemble, ablation=ablation, windows=windows, review=review, young=young)

if __name__ == "__main__":
    D = Data(); t0 = time.time()
    for p in sys.argv[1:] or PARTS:
        print("==", p, flush=True); PARTS[p](D); print("time", round(time.time() - t0), flush=True)
