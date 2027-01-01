"""Activity-fit test: does a recommended firm do the kind of work that the lot asks for?

Award records name winners only, so a suitable firm that did not win counts as an error in NDCG. This test asks a
different question about the same lists. THE LABELS SHIPPED HERE WERE WRITTEN BY AN AI MODEL (Claude), NOT BY PEOPLE.
The labeler saw the lot text, the firm's name and its registered activity. It did not see which system proposed the
firm, its rank, the gate outcome, or who won. Labels say nothing about legal eligibility.

  python -m src.frontiers.activity_labels make     # blinded sheet and key, round 1: 60 lots
  python -m src.frontiers.activity_labels extend   # round 2: 140 more lots, and the model with older history on all 200
  python -m src.frontiers.activity_labels score    # experiments/frontiers/activity_labels.json
Labels: 2 = registered activity covers the main work; 1 = related activity, or covers part of it; 0 = unrelated;
U = the name and the activity do not say. People can fill the same sheet: save it as labels_human1.csv and score again;
human files are compared with the model labels and are never mixed into them.
"""
import json
import sys
import numpy as np
import pandas as pd
from .config import OUT_DATA, OUT_RES

DIR = OUT_DATA / "activity_labels"
N_LOTS, DEPTH, N_RANDOM, SEED = 60, 5, 3, 2027
TOTAL = 200
SYS1 = ("LambdaMART, no gate", "LambdaMART, strict gate", "Similar-lot text", "Category history")
HIST = "LambdaMART with older history"
SYS = SYS1 + (HIST,)
ABC = "abcdefghijklmnopqrstuvwxyz"


def ranked(tie):
    """Test pool with one score column per system. Only retrieved firms can be listed."""
    te = pd.read_parquet(OUT_DATA / "test_pool.parquet"); S = np.load(OUT_DATA / "main_scores.npy")
    te["LambdaMART, no gate"] = S.mean(0) + tie(len(te))
    te["LambdaMART, strict gate"] = np.where(te.gB == 1, te["LambdaMART, no gate"], np.nan)
    te["Similar-lot text"] = te.knn_sum + te.knn_max + tie(len(te))
    te["Category history"] = te.cat2 + 2 * te.cat3 + 4 * te.cat4 + 8 * te.cat5 + tie(len(te))
    return te


def write_sheet(rows, name, L, c):
    cut = lambda s, n: " ".join(str(s or "").split())[:n]
    with open(DIR / name, "w") as f:
        for lot, g in rows.groupby("lot", sort=False):
            q = g.q.iloc[0]; f.write(f"## {lot:02d} [{cut(L.cpv_label[q], 90)}] {cut(L.title[q], 170)} || {cut(L.desc[q], 260)}\n")
            for r in g.itertuples():
                f.write(f"{r.item} {cut(c.label[r.c], 60)} | {cut(c.naf_label[r.c], 90)}\n")


def extend():
    """Round 2, written before any of its labels existed. The next 140 lots of the round 1 order, five systems, same rules."""
    from .experiments import load
    L = load()[2]; c = pd.read_parquet(OUT_DATA / "companies.parquet"); rs = np.random.RandomState(SEED + 1); tie = lambda n: 1e-9 * rs.rand(n)
    te = ranked(tie); ex = pd.read_parquet(OUT_DATA / "external_pool.parquet"); ex[HIST] = np.load(OUT_DATA / "external_scores.npy").mean(0) + tie(len(ex))
    qs = pd.Series(te.q.unique()); tid = pd.Series(L.tender_id.to_numpy()[qs])
    pick = qs.sample(frac=1, random_state=SEED); pick = pick[~tid.loc[pick.index].duplicated()].head(TOTAL).to_numpy()
    old = pd.read_csv(DIR / "key.csv").assign(round=1); assert list(old.groupby("lot").q.first()) == list(pick[:N_LOTS]) and "round" not in pd.read_csv(DIR / "key.csv")
    reg = c.reg_date.to_numpy("datetime64[D]"); new = []
    TE, EX = dict(list(te[te.q.isin(pick)].groupby("q"))), dict(list(ex[ex.q.isin(pick)].groupby("q"))); hist = {}
    for i, q in enumerate(pick):
        g = TE[q]; op = g[g.retrieved]; src = {}; top = EX[q].sort_values(HIST, ascending=False).c.head(DEPTH).tolist()
        if i < N_LOTS:                               # round 1 lots: only firms that nobody has labeled yet
            have = set(old.c[old.lot == i]); hist.update({(i, f): r + 1 for r, f in enumerate(top)}); src = {f: {HIST: r + 1} for r, f in enumerate(top) if f not in have}
        else:
            for s in SYS1:
                for r, f in enumerate(op.dropna(subset=[s]).sort_values(s, ascending=False).c.head(DEPTH)):
                    src.setdefault(int(f), {})[s] = r + 1
            for r, f in enumerate(top):
                src.setdefault(int(f), {})[HIST] = r + 1
            for f in g[g.y == 1].c:
                src.setdefault(int(f), {})["winner"] = 1
            ok = np.flatnonzero(reg <= L["pub"].to_numpy("datetime64[D]")[q]); ok = ok[~np.isin(ok, list(src))]
            for f in rs.choice(ok, N_RANDOM, replace=False):
                src.setdefault(int(f), {})["random"] = 1
        for k, f in enumerate(rs.permutation(list(src))):
            new.append(dict(item=f"{i:03d}.{k + 1:02d}", lot=i, q=int(q), c=int(f), round=2, **{s: src[f].get(s) for s in SYS + ("winner", "random")}))
    old[HIST] = [hist.get(k) for k in zip(old.lot, old.c)]; win = {(i, int(f)) for i, q in enumerate(pick[:N_LOTS]) for f in TE[q].c[TE[q].y == 1]}
    new = pd.DataFrame(new); new.loc[[k in win for k in zip(new.lot, new.c)], "winner"] = 1
    write_sheet(new, "sheet2.txt", L, c); pd.concat([old, new])[["item", "round", "lot", "q", "c", *SYS, "winner", "random"]].to_csv(DIR / "key.csv", index=False)
    print(len(new), "new pairs,", (new.lot < N_LOTS).sum(), "of them for round 1 lots")


def make():
    from .experiments import load
    L = load()[2]; c = pd.read_parquet(OUT_DATA / "companies.parquet")
    te = pd.read_parquet(OUT_DATA / "test_pool.parquet"); S = np.load(OUT_DATA / "main_scores.npy")
    rs = np.random.RandomState(SEED); tie = 1e-9 * rs.rand(len(te))
    te["LambdaMART, no gate"] = S.mean(0) + tie
    te["LambdaMART, strict gate"] = np.where(te.gB == 1, S.mean(0) + tie, np.nan)
    te["Similar-lot text"] = te.knn_sum + te.knn_max + tie
    te["Category history"] = te.cat2 + 2 * te.cat3 + 4 * te.cat4 + 8 * te.cat5 + tie
    qs = pd.Series(te.q.unique()); tid = pd.Series(L.tender_id.to_numpy()[qs])
    pick = qs.sample(frac=1, random_state=SEED); pick = pick[~tid.loc[pick.index].duplicated()].head(N_LOTS)   # one lot per tender
    reg = c.reg_date.to_numpy("datetime64[D]"); key = []
    for i, q in enumerate(pick):
        g = te[te.q == q]; op = g[g.retrieved]; src = {}
        for s in SYS1:
            for r, f in enumerate(op.dropna(subset=[s]).sort_values(s, ascending=False).c.head(DEPTH)):
                src.setdefault(int(f), {})[s] = r + 1
        for f in g[g.y == 1].c:
            src.setdefault(int(f), {})["winner"] = 1
        ok = np.flatnonzero(reg <= L["pub"].to_numpy("datetime64[D]")[q]); ok = ok[~np.isin(ok, list(src))]
        for f in rs.choice(ok, N_RANDOM, replace=False):
            src.setdefault(int(f), {})["random"] = 1
        for k, f in enumerate(rs.permutation(list(src))):
            key.append(dict(item=f"{i:02d}{ABC[k]}", lot=i, q=int(q), c=int(f), **{s: src[f].get(s) for s in SYS1 + ("winner", "random")}))
    key = pd.DataFrame(key); DIR.mkdir(exist_ok=True); key.to_csv(DIR / "key.csv", index=False)
    write_sheet(key, "sheet.txt", L, c)
    print(len(key), "pairs", key.groupby("lot").size().describe().round(1).to_dict())


def kappa(a, b):
    cats = sorted(set(a) | set(b)); po = np.mean(a == b); pe = sum(np.mean(a == x) * np.mean(b == x) for x in cats)
    return dict(agreement=float(po), kappa=float((po - pe) / (1 - pe)))


def score():
    """Fixed before the key was joined: fit = label 2, U counts as not fit, rates averaged over raters, bootstrap over lots.
    The planned comparisons are each system against the main model (fit_minus_no_gate). Round 1 is also reported alone."""
    k = pd.read_csv(DIR / "key.csv", dtype={"item": str}).set_index("item"); N_LOTS = k.lot.nunique(); assert N_LOTS == k.lot.max() + 1
    R = {f.stem: pd.read_csv(f, dtype=str, keep_default_na=False).set_index("item").label.replace("", np.nan).reindex(k.index) for f in sorted(DIR.glob("labels_*.csv"))}
    for n, r in R.items():                           # people may label whole lots only; the model files must be complete
        assert r.dropna().isin(list("012U")).all() and ("human" in n or r.notna().all()), f"{n}: labels must be 2, 1, 0 or U"
    ai = {n: r for n, r in R.items() if "human" not in n}
    k["fit"] = sum((r == "2").astype(float) for r in ai.values()) / len(ai)
    k["related"] = sum(r.isin(["1", "2"]).astype(float) for r in ai.values()) / len(ai)
    B = np.random.RandomState(SEED).multinomial(N_LOTS, np.ones(N_LOTS) / N_LOTS, 10000)
    def ci(x, n):                                    # ratio of sums over resampled lots
        x, n = np.asarray(x, float), np.asarray(n, float); b = (B @ x) / (B @ n)
        return dict(mean=float(x.sum() / n.sum()), lo=float(np.percentile(b, 2.5)), hi=float(np.percentile(b, 97.5)))
    lots = range(N_LOTS); by = lambda m, c: k[m].groupby("lot")[c].sum().reindex(lots, fill_value=0)
    out = dict(lots=N_LOTS, pairs=len(k), depth=DEPTH, raters=list(ai), labels={n: r.value_counts().to_dict() for n, r in R.items()}, systems={}, controls={})
    five = np.full(N_LOTS, DEPTH); ref = by(k[SYS[0]].notna(), "fit")
    for s in SYS:
        m = k[s].notna(); w = m & k.winner.notna(); n = m & k.winner.isna()
        out["systems"][s] = dict(fit_at5=ci(by(m, "fit"), five), related_at5=ci(by(m, "related"), five),
                                 winners_at5=float(w.sum() / five.sum()), fit_among_nonwinners=ci(by(n, "fit"), k[n].groupby("lot").size().reindex(lots, fill_value=0)),
                                 fit_minus_no_gate=ci(by(m, "fit") - ref, five))
    for s in ("winner", "random"):
        m = k[s].notna(); c = k[m].groupby("lot").size().reindex(lots, fill_value=0)
        out["controls"][s] = dict(n=int(m.sum()), fit=ci(by(m, "fit"), c), related=ci(by(m, "related"), c))
    def agree(a, b):
        m = (a.notna() & b.notna()).to_numpy(); a, b = a[m].to_numpy(str), b[m].to_numpy(str)
        return dict(all_labels=kappa(a, b), fit=kappa(a == "2", b == "2"), **({} if m.all() else {"items": int(m.sum())}))
    out["by_round"] = {d: {s: float(k.fit[m & k[s].notna()].mean()) for s in (*SYS, "winner", "random")} for d, m in (("first 60 lots", k.lot < 60), ("next 140 lots", k.lot >= 60))}
    out["agreement_round_2"] = {f"{a} / {b}": agree(R[a][k["round"] == 2], R[b][k["round"] == 2]) for i, a in enumerate(ai) for b in list(ai)[i + 1:]}
    n = list(R); out["agreement"] = {f"{a} / {b}": agree(R[a], R[b]) for i, a in enumerate(n) for b in n[i + 1:]}
    for h in (x for x in R if "human" in x):         # controls judged by each person, on the lots that they labeled
        v = R[h]; out["controls"][h] = {s: dict(n=int(m.sum()), fit=float((v[m] == "2").mean())) for s in ("winner", "random") for m in [k[s].notna() & v.notna()]}
    json.dump(out, open(OUT_RES / "activity_labels.json", "w"), indent=1); print(json.dumps(out, indent=1))


if __name__ == "__main__":
    {"make": make, "extend": extend, "score": score}[sys.argv[1]]()
