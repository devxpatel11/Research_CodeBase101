"""Do newer text models beat TF-IDF? BM25, a pretrained French transformer, and a dense retriever trained on past awards.

Each model replaces the similarity in the similar-lot channel: the 100 closest lots whose award was known at t vote for their winners.
  bm25       BM25 (k1 = 1.2, b = 0.75) on the same words as TF-IDF; document frequencies from training lots
  camembert  cosine of CamemBERT vectors (embed_text.py), not tuned on our data
  dense      a two-layer encoder trained so that lots won by the same firm, and a lot and its winner's own text, lie close together
             (in-batch contrastive loss). Test lots use an encoder fitted on training and validation awards made before the test
             period, validation lots one fitted on training awards. Each training lot uses one of five encoders that never saw its tender.
Then all nine new text features go into LambdaMART, on the main candidates and on top of the older award history (which also gets the
best new model as a retrieval channel). Every choice is made on validation lots.

  python -m src.frontiers.text_models            # experiments/frontiers/text_models.json
  python -m src.frontiers.text_models ablation   # adds one new model at a time to the same file
"""
import itertools
import json
import sys
import time
import numpy as np
import pandas as pd
import torch
from . import gate as G
from .config import N_BOOT, OUT_DATA, OUT_RES, TOPK_RETRIEVE
from .experiments import FEATURES as MAIN, REL
from .external_history import EXT, RELX, History, fit
from .ledger import CHANNELS, FEATURES as BASE, World
from .metrics import boot_weights, ci, per_query

NEW = ("bm25", "camembert", "dense")
TXT = [f"{m}_{k}" for m in NEW for k in ("sum", "max", "own")]
KNN, EPOCHS, BATCH, DIM, TEMP = 100, (1, 2, 5, 10), 512, 128, 0.05


class Encoder(torch.nn.Module):
    def __init__(self, n):
        super().__init__(); self.a = torch.nn.EmbeddingBag(n, 256, mode="sum"); self.b = torch.nn.Linear(256, DIM)
        torch.nn.init.normal_(self.a.weight, std=0.1)

    def forward(self, X):
        z = self.a(torch.from_numpy(X.indices.astype(np.int64)), torch.from_numpy(X.indptr[:-1].astype(np.int64)), per_sample_weights=torch.from_numpy(X.data))
        return torch.nn.functional.normalize(self.b(torch.tanh(z)), dim=1)


def encode(m, X):
    m.eval()
    with torch.no_grad():
        return np.vstack([m(X[i:i + 4096]).numpy() for i in range(0, X.shape[0], 4096)])


def train(w, own, ev, epochs, seed=0):
    """ev: indices of the award events that may be used. Returns lot and firm vectors after each number of epochs asked for."""
    torch.manual_seed(seed); torch.set_num_threads(2); rs = np.random.RandomState(seed)
    l, c = w.ev_lot[ev], w.ev_comp[ev]; ten = w.tender[l]; by = pd.Series(np.arange(len(l))).groupby(c).indices
    m = Encoder(w.T.shape[1]); opt = torch.optim.Adam(m.parameters(), 1e-3); out = {}
    for e in range(1, max(epochs) + 1):
        m.train(); p = rs.permutation(len(l)); mate = np.full(len(l), -1)
        for i in p:                                    # another lot won by the same firm in a different tender, if there is one
            o = by[c[i]]; o = o[rs.permutation(len(o))[:8]]; o = o[ten[o] != ten[i]]; mate[i] = o[0] if len(o) else -1
        for k in range(0, len(p), BATCH):
            b = p[k:k + BATCH]; loss = 0
            for x, y in ((b[mate[b] >= 0], "lot"), (b, "firm")):
                if len(x) < 8:
                    continue
                za = m(w.T[l[x]]); zb = m(w.T[l[mate[x]]]) if y == "lot" else m(own[c[x]])
                s = za @ zb.T / TEMP; same = torch.from_numpy(c[x][:, None] == c[x][None, :]); same.fill_diagonal_(False)
                s = s.masked_fill(same, -1e9); t = torch.arange(len(x)); loss = loss + torch.nn.functional.cross_entropy(s, t) + torch.nn.functional.cross_entropy(s.T, t)
            opt.zero_grad(); loss.backward(); opt.step()
        if e in epochs:
            out[e] = encode(m, w.T), encode(m, own)
    return out


class Text(History):
    """The older-history ledger plus similar-lot votes under each new text model."""

    def __init__(self, w, V):
        super().__init__(w); self.V = V; self.ycsr = w.Y

    def votes(self, sims):
        top = np.argpartition(-sims, KNN)[:KNN]; top = top[sims[top] > 0]; ks, km = np.zeros(self.w.n_c, np.float32), np.zeros(self.w.n_c, np.float32)
        if len(top):
            sub = self.ycsr[top].tocoo(); v = sims[top][sub.row]; np.add.at(ks, sub.col, v); np.maximum.at(km, sub.col, v)
        return ks, km

    def sims(self, name, q):
        V = self.V[name]
        if name == "bm25":
            s = np.asarray((V["q"][q] @ V["lots"]).todense()).ravel(); o = np.asarray((V["q"][q] @ V["firms"]).todense()).ravel(); return s / max(s.max(), 1e-9), o
        k = V["use"][q]; return V["lots"][k] @ V["lots"][k][q], V["firms"][k] @ V["lots"][k][q]

    def new(self, q, names=NEW):
        f, dead = {}, ~self.available(q)
        for n in names:
            s, own = self.sims(n, q); s = np.array(s, np.float32); s[dead] = 0; f[f"{n}_sum"], f[f"{n}_max"] = self.votes(s); f[f"{n}_own"] = np.asarray(own, np.float32)
        return f


def known_awards(w):
    """Award events that may train the retriever used on validation lots (a) and on test lots (b): only those made before the period starts."""
    val0, test0 = w.pub[w.split == "validation"].min(), w.pub[w.split == "test"].min(); es, ea = w.split[w.ev_lot], w.award[w.ev_lot]
    return np.flatnonzero((es == "train") & (ea < val0)), np.flatnonzero((es != "test") & (ea < test0))


def vectors(w):
    own = w.own.T.tocsr().astype(np.float32); own.sort_indices(); w.T.sort_indices(); V = {}
    B, F = (x.tocsr(copy=True) for x in (w.T, own)); from sklearn.feature_extraction.text import CountVectorizer
    from .ledger import FR_STOP, norm
    L, C = w.L, w.C; txt = (L.tender_title.fillna("") + " " + L.title.fillna("") + " " + L.desc.fillna("") + " " + L.cpv_label.fillna("")).map(norm); ot = (C.label.fillna("") + " " + C.naf_label.fillna("")).map(norm)
    cv = CountVectorizer(max_features=40000, min_df=2, stop_words=list(FR_STOP)); tr = w.split == "train"; cv.fit(pd.concat([txt[tr], ot])); A, O = cv.transform(txt).tocsr().astype(np.float32), cv.transform(ot).tocsr().astype(np.float32)
    n = tr.sum(); df = np.asarray((A[tr] > 0).sum(0)).ravel(); idf = np.log(1 + (n - df + .5) / (df + .5)).astype(np.float32); avg = float(A[tr].sum() / n)
    def bm(X, av):
        X = X.copy(); d = np.repeat(np.asarray(X.sum(1)).ravel(), np.diff(X.indptr)); X.data = X.data * 2.2 / (X.data + 1.2 * (.25 + .75 * d / av)); return X.multiply(idf).tocsr().T.tocsr().astype(np.float32)
    q = A.copy(); q.data[:] = 1; V["bm25"] = dict(q=q, lots=bm(A, avg), firms=bm(O, float(O.sum() / O.shape[0])))
    z = np.load(OUT_DATA / "camembert.npz"); u = lambda x: (x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)).astype(np.float32)
    ix = {x: i for i, x in enumerate(z["lot_id"])}; E = u(z["lots"][[ix[x] for x in L.lot_id]].astype(np.float32)); assert list(z["company_id"]) == list(C.company_id)
    V["camembert"] = dict(lots=[E], firms=[u(z["firms"].astype(np.float32))], use=np.zeros(w.n_l, int))
    return V, own, *known_awards(w)


def alone(w, L, qs, names, split):
    """Ranking of the whole catalogue by one text model: NDCG@10, Recall@10, Recall@200 per lot."""
    R = {n: [] for n in names}; disc = 1 / np.log2(np.arange(2, 12))
    for q in qs[w.split[qs] == split]:
        win = w.winners(q); f = L.new(q, [n for n in names if n != "tfidf"])
        if "tfidf" in names:
            g = L.score(q); f["tfidf_sum"], f["tfidf_max"] = g["knn_sum"], g["knn_max"]
        for n in names:
            s = (f[n + "_sum"] + f[n + "_max"]).astype(np.float64); o = np.argsort(-(s + w.tie * 1e-3 - 9 * (s == 0)), kind="stable")[:200]; h = np.isin(o, win) & (s[o] > 0)
            R[n].append((float(h[:10] @ disc / disc[:min(10, len(win))].sum()), h[:10].sum() / len(win), h.sum() / len(win)))
    return {n: np.array(x) for n, x in R.items()}


def ablation():
    """Which new text model helps? The candidates and features of the main model come from build_pools; only the text features differ."""
    t0, w = time.time(), World(); say = lambda *x: print(round(time.time() - t0), *x, flush=True)
    from .experiments import load
    V, own, a, b = vectors(w); f = OUT_RES / "text_models.json"; out = json.load(open(f)); ep = out["dense_epochs"]["chosen"]; fold = pd.factorize(w.tender)[0] % 5
    enc = [train(w, own, a, (ep,))[ep], train(w, own, b, (ep,))[ep]] + [train(w, own, a[fold[w.ev_lot[a]] != k], (ep,), k + 1)[ep] for k in range(5)]; say("encoders")
    V["dense"] = dict(lots=[x[0] for x in enc], firms=[x[1] for x in enc], use=np.where(w.split == "test", 1, np.where(w.split == "validation", 0, 2 + fold)))
    d = load()[0]; d = d[d.retrieved].reset_index(drop=True); L = Text(w, V); X = np.zeros((len(d), len(TXT)), np.float32)
    for q, i in d.groupby("q", sort=False).indices.items():
        n = L.new(q); c = d.c.to_numpy()[i]; X[i] = np.column_stack([n[k][c] for k in TXT])
    d[TXT] = X; del X; say("features")
    for c in TXT:
        mx = d[c].groupby(d.q).transform("max"); d["rel_" + c] = (d[c] / mx.where(mx > 0, 1)).astype(np.float32)
    nwin = pd.Series(np.diff(w.Y.indptr), index=np.arange(w.n_l)); te = pd.unique(d.q[d.split == "test"]); codes, W = boot_weights(w.tender[te], N_BOOT)
    tune = [x["cfg"] for x in json.load(open(OUT_RES / "tuning.json"))["log"] if x["model"] == "LambdaMART"]
    p = pd.read_parquet(OUT_DATA / "test_pool.parquet", columns=["q", "c", "y", "retrieved"]); SC = np.load(OUT_DATA / "main_scores.npy")[:, p.retrieved]; p = p[p.retrieved]
    ev = lambda e, S: sum(per_query(e.q.to_numpy(), e.y.to_numpy(), s, nwin).reindex(te) for s in S) / len(S); ref = ev(p, SC); out["ablation"] = {}
    for name, use in (("BM25 only", ("bm25",)), ("CamemBERT only", ("camembert",)), ("Dense retriever only", ("dense",)), ("All three", NEW)):
        t = [c for c in TXT if c.split("_")[0] in use]; info, S, e = fit(d, MAIN + t + ["rel_" + c for c in t], nwin, tune); r = ev(e, S)
        out["ablation"][name] = dict(info, **{m: ci(r[m], codes, W) for m in ("ndcg", "recall")}, ndcg_diff=ci(r.ndcg, codes, W, ref.ndcg)); say(name, out["ablation"][name])
        json.dump(out, open(f, "w"), indent=1, default=float)


def main():
    t0, w = time.time(), World(); say = lambda *x: print(round(time.time() - t0), *x, flush=True)
    qs = pd.unique(pd.read_parquet(OUT_DATA / "pools.parquet", columns=["q"]).q); nwin = pd.Series(np.diff(w.Y.indptr), index=np.arange(w.n_l)); V, own, a, b = vectors(w); out = {}
    # epochs of the trained retriever, on validation lots
    val, te = qs[w.split[qs] == "validation"], qs[w.split[qs] == "test"]; T = train(w, own, a, EPOCHS); sc = {}
    for e in EPOCHS:
        V["dense"] = dict(lots=[T[e][0]], firms=[T[e][1]], use=np.zeros(w.n_l, int)); sc[e] = float(alone(w, Text(w, V), val, ["dense"], "validation")["dense"][:, 0].mean())
    ep = max(sc, key=sc.get); say("epochs", sc, ep); out["dense_epochs"] = dict(validation=sc, chosen=ep)
    fold = pd.factorize(w.tender)[0] % 5; enc = [T[ep]] + [train(w, own, b, (ep,))[ep]] + [train(w, own, a[fold[w.ev_lot[a]] != k], (ep,), k + 1)[ep] for k in range(5)]; say("encoders")
    V["dense"] = dict(lots=[x[0] for x in enc], firms=[x[1] for x in enc], use=np.where(w.split == "test", 1, np.where(w.split == "validation", 0, 2 + fold)))
    codes, W = boot_weights(w.tender[te], N_BOOT); K = lambda x, y=None: ci(x, codes, W, y); names = ("tfidf", *NEW)
    va, tt = alone(w, Text(w, V), qs, names, "validation"), alone(w, Text(w, V), qs, names, "test")
    out["alone"] = {n: dict(val_ndcg=float(va[n][:, 0].mean()), val_recall200=float(va[n][:, 2].mean()), ndcg=K(tt[n][:, 0]), recall=K(tt[n][:, 1]), recall200=K(tt[n][:, 2]), vs_tfidf=K(tt[n][:, 0], tt["tfidf"][:, 0])) for n in names}
    for n, o in out["alone"].items(): say(n, {k: v if isinstance(v, float) else (round(v["mean"], 4), round(v["lo"], 4), round(v["hi"], 4)) for k, v in o.items()})
    best = max(NEW, key=lambda n: va[n][:, 2].mean()); out["channel"] = best

    comp = G.prepare(w.C); tune = [x["cfg"] for x in json.load(open(OUT_RES / "tuning.json"))["log"] if x["model"] == "LambdaMART"]
    p = pd.read_parquet(OUT_DATA / "test_pool.parquet", columns=["q", "c", "y", "retrieved"]); SC = np.load(OUT_DATA / "main_scores.npy")[:, p.retrieved]; p = p[p.retrieved]
    ev = lambda e, S, keep=None: sum(per_query(e.q.to_numpy(), e.y.to_numpy(), s, nwin, keep=keep).reindex(te) for s in S) / len(S)
    ref = {"main": ev(p, SC), "history": ev(pd.read_parquet(OUT_DATA / "external_pool.parquet"), np.load(OUT_DATA / "external_scores.npy"))}
    hw = json.load(open(OUT_RES / "external_history.json"))["systems"]["History for both"]["weights"]; mw = json.load(open(OUT_RES / "retrieval_config.json"))["weights"]
    chan = lambda f: f[best + "_sum"] + f[best + "_max"]
    L, vq = Text(w, V), val[::max(1, len(val) // 400)]; grid = [dict(zip((*CHANNELS, "history", "text"), (1., *x))) for x in itertools.product((.5, 1), (.5, 1), (1, 2), (1, 2), (.5, 1, 2))]; acc = np.zeros(len(grid))
    for q in vq:
        ch = L.channels(L.score(q)); ch["text"] = chan(L.new(q, [best])); win = w.winners(q)
        for i, g in enumerate(grid):
            acc[i] += np.isin(win, np.argsort(-(L.fuse(ch, g)[0] + w.tie * 1e-3), kind="stable")[:TOPK_RETRIEVE]).mean()
    tw = grid[int(acc.argmax())]; say("fusion", tw, acc.max() / len(vq))
    out["systems"] = {}
    for name, wt, feats, base in (("Main model + new text models", mw, MAIN + TXT + ["rel_" + c for c in TXT], "main"),
                                  ("Older history + new text models", tw, MAIN + EXT + ["rel_" + c for c in RELX] + TXT + ["rel_" + c for c in TXT], "history")):
        L, meta, X, rec = Text(w, V), [], [], []
        for q in qs:
            f = L.score(q); n = L.new(q); ch = L.channels(f); ch["text"] = chan(n); ch = {k: ch[k] for k in wt}; s, _ = L.fuse(ch, wt); o = np.argsort(-(s + w.tie * 1e-3), kind="stable"); ids = o[:TOPK_RETRIEVE]; win = w.winners(q)
            rec.append(np.isin(win, ids).mean()); X.append(np.column_stack([L.matrix(q, f, s, ids), L.extra(f, ids), np.column_stack([n[c][ids] for c in TXT])])); meta.append(pd.DataFrame(dict(q=q, c=ids, y=np.isin(ids, win).astype(np.int8))))
        d = pd.concat(meta, ignore_index=True); d[BASE + EXT + TXT] = np.vstack(X); del X; d["split"] = w.split[d.q]
        for c in REL + RELX + TXT:
            mx = d[c].groupby(d.q).transform("max"); d["rel_" + c] = (d[c] / mx.where(mx > 0, 1)).astype(np.float32)
        info, S, e = fit(d, feats, nwin, tune); f = ev(e, S); g = G.combine(G.predicates(comp, e.c.to_numpy(), w.pub[e.q])); r = pd.Series(rec, qs).reindex(te).to_numpy()
        out["systems"][name] = dict(info, weights=wt, recall200=K(r), **{m: K(f[m]) for m in ("ndcg", "recall", "mrr")}, ndcg_diff=K(f.ndcg, ref[base].ndcg), recall_diff=K(f.recall, ref[base].recall), vs_main=K(f.ndcg, ref["main"].ndcg), strict_minus_none=K(ev(e, S, g == 1).ndcg, f.ndcg))
        say(name, {k: (round(v["mean"], 4), round(v["lo"], 4), round(v["hi"], 4)) for k, v in out["systems"][name].items() if isinstance(v, dict) and "mean" in v})
        np.save(OUT_DATA / f"text_scores_{base}.npy", S); e[["q", "c", "y"]].to_parquet(OUT_DATA / f"text_pool_{base}.parquet", index=False); del d
    json.dump(out, open(OUT_RES / "text_models.json", "w"), indent=1, default=float); say("done")


if __name__ == "__main__":
    ablation() if sys.argv[1:] == ["ablation"] else main()
