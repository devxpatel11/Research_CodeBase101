"""Two questions a reviewer may ask, answered with the frozen scores and the register answers of 30 December 2026.

  exposure   Who fills the ten places under each policy, and how concentrated are the places?
  order      With a fixed number of checks per lot, does it help to check firms by an estimated chance of passing, not by relevance alone?
             The chance comes from a logistic regression on firm age, past awards, legal form and trade, fitted on other firms (five folds).

  python -m src.frontiers.objections        # experiments/frontiers/objections.json
"""
import json
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from .config import OUT_DATA, OUT_RES
from .metrics import ci
from .registry_check import STORE
from .robustness import Data, lazy, order_in_query, per_lot

BUDGETS = (0, 1, 2, 3, 5)


def register(D):
    """The register's answer per firm: does it show employees, and from when was the firm closed?"""
    r = pd.DataFrame(map(json.loads, open(STORE))).drop_duplicates("siren", keep="last").set_index("siren").reindex(D.companies.siren.str.zfill(9))
    return ~r.staff.fillna("").isin(["", "NN", "00"]).to_numpy(), pd.to_datetime(r.closed, errors="coerce").to_numpy("datetime64[D]")


def check(q, s, g, ok, value, b, k=10):
    """Rows that end up cleared after b checks per lot. Each check goes to the open firm with the highest value(score, rank) among those
    that could still enter the k places; its rank assumes that every open firm passes."""
    have = g == 1; chk = np.zeros(len(q), bool)
    for _ in range(b):
        r = order_in_query(q, s, (g > -1) & ~(chk & ~ok))[0]; cl = order_in_query(q, s, have)[0]
        kth = pd.Series(np.where(cl == k - 1, s, -np.inf)).groupby(q).transform("max").to_numpy()
        cand = (g == 0) & ~chk & (s > kth); v = np.where(cand, value(s, r), -np.inf); i = pd.Series(v).groupby(q).idxmax().to_numpy(); i = i[cand[i]]
        chk[i] = True; have = have | (chk & ok)
    return have


def main():
    D = Data(); d = D.te; q, y, c = d.q.to_numpy(), d.y.to_numpy(), d.c.to_numpy(); g, t = d.gB.to_numpy(), D.pub[q]
    staffed, closed = register(D); ok = staffed[c] & ~(~np.isnat(closed[c]) & (closed[c] <= t)); K = lambda x, b=None: ci(x, D.codes, D.W, b)
    out = {}
    ten = lambda s, m: order_in_query(q, s, m)[0] < 10

    # who is shown
    ex = pd.read_parquet(OUT_DATA / "external_pool.parquet"); ES = np.load(OUT_DATA / "external_scores.npy"); eq, ec = ex.q.to_numpy(), ex.c.to_numpy()
    w0 = pd.read_parquet(OUT_DATA / "awards.parquet"); ix = {x: i for i, x in enumerate(D.companies.company_id)}; li = {x: i for i, x in enumerate(D.L.lot_id)}
    w0 = w0[w0.lot_id.isin(li)]; wl, wc = w0.lot_id.map(li).to_numpy(), w0.company_id.map(ix).to_numpy()
    first = np.full(len(D.companies), np.datetime64("2100-01-01"), "datetime64[D]"); np.minimum.at(first, wc, D.award[wl])
    def groups(cc, tt):
        a = (tt - D.companies.reg_date.to_numpy("datetime64[D]")[cc]).astype(int) / 365.25; return {"under 3 years old": a < 3, "no earlier award in TenderKG": first[cc] >= tt}
    def describe(shown, qq, cc):
        """shown: one mask per seed over the rows (qq, cc)."""
        gr = groups(cc, D.pub[qq]); o = {}
        for n, m in gr.items():
            o[n] = K(np.mean([per_lot(qq, x & m, D.qs) / np.maximum(per_lot(qq, x, D.qs), 1) for x in shown], axis=0))
        cnt = [np.sort(np.bincount(cc[x], minlength=len(D.companies)))[::-1] for x in shown]; top = len(D.companies) // 100
        o["distinct_firms"] = float(np.mean([(n > 0).sum() for n in cnt])); o["share_of_top_1_percent"] = float(np.mean([n[:top].sum() / n.sum() for n in cnt])); return o
    P = {"no gate": [ten(s, g > -9) for s in D.SC], "strict gate": [ten(s, g == 1) for s in D.SC], "lazy review, all pass": [lazy(q, s, g, np.ones(len(q), bool), 10)[0] for s in D.SC], "lazy review, register answers": [lazy(q, s, g, ok, 10)[0] for s in D.SC]}
    out["exposure"] = {n: describe(x, q, c) for n, x in P.items()}
    out["exposure"]["no gate, with older history"] = describe([order_in_query(eq, s, np.ones(len(eq), bool))[0] < 10 for s in ES], eq, ec)
    te = np.isin(wl, D.qs); tt, tc = D.pub[wl[te]], wc[te]; gr = groups(tc, tt); n = np.bincount(tc, minlength=len(D.companies)); n = np.sort(n)[::-1]
    out["exposure"]["actual awards"] = dict({k: float(m.mean()) for k, m in gr.items()}, n=int(te.sum()), distinct_firms=int((n > 0).sum()), share_of_top_1_percent=float(n[:len(D.companies) // 100].sum() / n.sum()))

    # which firm to check first
    un = np.unique(c[g == 0]); t0 = D.pub[D.qs].min(); C = D.companies; past = np.bincount(wc[D.award[wl] < t0], minlength=len(C))
    X = pd.DataFrame(dict(age=np.log1p(np.maximum((t0 - C.reg_date.to_numpy("datetime64[D]")).astype(int), 0)), past=np.log1p(past), form=C.lf_code.fillna("").astype(str).str[:2], trade=C.naf_code.fillna("").astype(str).str[:2])).iloc[un]
    Y = staffed[un]; fold = np.random.RandomState(0).permutation(len(un)) % 5; p = np.zeros(len(un))
    for k in range(5):
        m = make_pipeline(ColumnTransformer([("n", StandardScaler(), ["age", "past"]), ("c", OneHotEncoder(handle_unknown="ignore", min_frequency=20), ["form", "trade"])]), LogisticRegression(C=1.0, max_iter=2000))
        p[fold == k] = m.fit(X[fold != k], Y[fold != k]).predict_proba(X[fold == k])[:, 1]
    pc = np.zeros(len(C)); pc[un] = p; out["pass_model"] = dict(firms=len(un), base_rate=float(Y.mean()), auc=float(roc_auc_score(Y, p)))
    order = {"relevance": lambda s, r: s, "relevance and chance of passing": lambda s, r: pc[c] / np.log2(r + 2), "knows the answer (upper limit)": lambda s, r: ok / np.log2(r + 2)}
    out["order"] = {}; keep = {}
    for n, f in order.items():
        out["order"][n] = {}
        for b in BUDGETS:
            m = sum(D.ev(s, keep=check(q, s, g, ok, f, b)).reindex(D.qs) for s in D.SC) / len(D.SC); keep[n, b] = m
            out["order"][n][str(b)] = dict(ndcg=K(m.ndcg), recall=K(m.recall), ndcg_vs_relevance=K(m.ndcg, keep["relevance", b].ndcg), recall_vs_relevance=K(m.recall, keep["relevance", b].recall))
            print(n, b, {k: [round(v[z], 4) for z in ("mean", "lo", "hi")] for k, v in out["order"][n][str(b)].items()}, flush=True)
    z = sum(D.ev(s, keep=lazy(q, s, g, ok, 10)[0]).reindex(D.qs) for s in D.SC) / len(D.SC); out["order"]["unlimited checks"] = dict(ndcg=K(z.ndcg), recall=K(z.recall))
    json.dump(out, open(OUT_RES / "objections.json", "w"), indent=1); print(json.dumps(out["exposure"], indent=1), out["pass_model"])


if __name__ == "__main__":
    main()
