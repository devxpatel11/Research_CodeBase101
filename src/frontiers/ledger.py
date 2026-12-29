"""Time-indexed supplier evidence and full-catalogue candidate retrieval.

Decision time t of a lot is the publication date of its parent tender. An award enters the
ledger only when its AWARD date is strictly before t. The original code added winners to the
ledger at PUBLICATION time, on average 123 days before the award was made, and did so lot by lot,
so sibling lots of one tender revealed each other's winners. `mode` reproduces those variants for
the leakage audit:
    "award"        award_date < t                       (correct; used everywhere else)
    "publication"  publication_date < t                 (future awards leak in)
    "sequential"   every lot earlier in file order      (the original behaviour)
"""
import re
import unicodedata
import numpy as np
import pandas as pd
import scipy.sparse as sp
from sklearn.feature_extraction.text import TfidfVectorizer
from .config import OUT_DATA

FR_STOP = set("""a au aux avec ce ces cet cette dans de des du elle en et eux il ils je la le les leur lui ma mais me
meme mes moi mon ne nos notre nous on ou par pas pour qu que qui sa se ses son sur ta te tes toi ton tu un une vos votre
vous c d j l m n s t y est sont ete etre avoir lot lots marche marches accord cadre objet present presente""".split())
CHANNELS = ("category", "buyer", "similar", "register")
FEATURES = ["cat2", "cat3", "cat4", "cat5", "total", "buyer_n", "buyer_div_n", "knn_sum", "knn_max", "own_text",
            "naf_given_cpv", "same_dept", "same_region", "log_age", "log_recency", "rrf"]


def norm(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z]+", " ", s).strip()


class World:
    """All static arrays. Index positions: lots in publication order, companies in file order."""

    def __init__(self, data=OUT_DATA, stop=FR_STOP):
        comp = pd.read_parquet(data / "companies.parquet")
        tend = pd.read_parquet(data / "tenders.parquet")
        lots = pd.read_parquet(data / "lots.parquet")
        aw = pd.read_parquet(data / "awards.parquet")
        L = lots.merge(tend[tend.usable], on="tender_id").sort_values(["pub", "tender_id", "lot_id"], kind="stable")
        self.L = L = L.reset_index(drop=True)
        self.C = comp = comp.reset_index(drop=True)
        ci = {c: i for i, c in enumerate(comp.company_id)}
        li = {l: i for i, l in enumerate(L.lot_id)}
        aw = aw[aw.lot_id.isin(li)]
        self.ev_lot = aw.lot_id.map(li).to_numpy()
        self.ev_comp = aw.company_id.map(ci).to_numpy()
        self.n_l, self.n_c = len(L), len(comp)
        self.Y = sp.csr_matrix((np.ones(len(aw), np.float32), (self.ev_lot, self.ev_comp)), (self.n_l, self.n_c))
        self.Y.data[:] = 1
        self.pub = L["pub"].to_numpy("datetime64[D]")
        self.award = L["award"].to_numpy("datetime64[D]")
        self.cpv = L.cpv.fillna("").to_numpy(str)
        self.buyer = L.buyer_id.fillna("").to_numpy(str)
        self.split = L.split.to_numpy(str)
        self.tender = L.tender_id.to_numpy(str)
        txt = (L.tender_title.fillna("") + " " + L.title.fillna("") + " " + L.desc.fillna("") + " " + L.cpv_label.fillna("")).map(norm)
        own = (comp.label.fillna("") + " " + comp.naf_label.fillna("")).map(norm)
        tf = TfidfVectorizer(max_features=40000, ngram_range=(1, 2), min_df=2, sublinear_tf=True, stop_words=list(stop))
        tf.fit(pd.concat([txt[self.split == "train"], own]))      # no validation/test text in the vocabulary
        self.T = tf.transform(txt).astype(np.float32).tocsr()
        self.TT = self.T.T.tocsr()
        self.own = tf.transform(own).astype(np.float32).T.tocsr()
        nafs = {n: i for i, n in enumerate(sorted(comp.naf_code.fillna("").unique()))}
        self.naf = comp.naf_code.fillna("").map(nafs).to_numpy()
        self.n_naf = len(nafs)
        self.dept = comp.dept.fillna("").to_numpy(str)
        self.region = comp.region.fillna("").to_numpy(str)
        d2r = dict(zip(self.dept, self.region))
        self.q_dept = [[d for d in str(x or y or "").split("|") if d] for x, y in zip(L.lot_depts, L.tender_depts)]
        self.q_reg = [sorted({d2r.get(d, "") for d in ds} - {""}) for ds in self.q_dept]
        self.reg = comp.reg_date.to_numpy("datetime64[D]")
        self.tie = np.random.RandomState(0).permutation(self.n_c).astype(np.float64) / self.n_c * 1e-6

    def winners(self, q):
        return self.Y.indices[self.Y.indptr[q]:self.Y.indptr[q + 1]]


class Ledger:
    """Streams lots in decision order and exposes features built from evidence available at t."""

    def __init__(self, w, mode="award", knn=100):
        self.w, self.mode, self.knn = w, mode, knn
        z = lambda: np.zeros(w.n_c, np.float32)
        self.total, self.last = z(), np.full(w.n_c, np.datetime64("1900-01-01"), "datetime64[D]")
        self.cat, self.buy, self.buydiv = {}, {}, {}
        self.nafdiv = {}
        self.zero = z()
        key = w.award if mode == "award" else w.pub
        self.order = np.argsort(key, kind="stable") if mode != "sequential" else np.arange(w.n_l)
        self.key = key[self.order]
        self.ptr = 0

    def _add(self, l):
        w = self.w
        s = w.winners(l)
        if not len(s):
            return
        self.total[s] += 1
        self.last[s] = np.maximum(self.last[s], w.award[l] if self.mode == "award" else w.pub[l])
        c, b = w.cpv[l], w.buyer[l]
        for k in (2, 3, 4, 5):
            if len(c) >= k:
                self.cat.setdefault(c[:k], self.zero.copy())[s] += 1
        if c:
            np.add.at(self.nafdiv.setdefault(c[:2], np.zeros(w.n_naf, np.float32)), w.naf[s], 1)
        if b:
            self.buy.setdefault(b, self.zero.copy())[s] += 1
            if c:
                self.buydiv.setdefault((b, c[:2]), self.zero.copy())[s] += 1

    def advance(self, q):
        """Bring the ledger to the state available for lot q."""
        if self.mode == "sequential":
            while self.ptr < q:
                self._add(self.order[self.ptr]); self.ptr += 1
        else:
            t = self.w.pub[q]
            while self.ptr < len(self.order) and self.key[self.ptr] < t:
                self._add(self.order[self.ptr]); self.ptr += 1

    def available(self, q):
        if self.mode == "sequential":
            m = np.zeros(self.w.n_l, bool); m[:q] = True; return m
        return (self.w.award if self.mode == "award" else self.w.pub) < self.w.pub[q]

    def score(self, q):
        """Dense evidence arrays over the whole supplier catalogue for lot q."""
        w = self.w
        self.advance(q)
        c, b = w.cpv[q], w.buyer[q]
        f = {f"cat{k}": self.cat.get(c[:k], self.zero) if len(c) >= k else self.zero for k in (2, 3, 4, 5)}
        f["total"], f["buyer_n"] = self.total, self.buy.get(b, self.zero)
        f["buyer_div_n"] = self.buydiv.get((b, c[:2]), self.zero)
        sims = np.asarray((w.T[q] @ w.TT).todense()).ravel()
        sims[~self.available(q)] = 0
        top = np.argpartition(-sims, self.knn)[:self.knn]
        top = top[sims[top] > 0]
        ks, km = np.zeros(w.n_c, np.float32), np.zeros(w.n_c, np.float32)
        if len(top):
            sub = w.Y[top].tocoo()
            v = sims[top][sub.row]
            np.add.at(ks, sub.col, v); np.maximum.at(km, sub.col, v)
        f["knn_sum"], f["knn_max"] = ks, km
        f["own_text"] = np.asarray((w.T[q] @ w.own).todense()).ravel()
        nd = self.nafdiv.get(c[:2])
        f["naf_given_cpv"] = (nd / nd.sum())[w.naf] if nd is not None and c else self.zero
        f["same_dept"] = np.isin(w.dept, w.q_dept[q]).astype(np.float32) if w.q_dept[q] else self.zero
        f["same_region"] = np.isin(w.region, w.q_reg[q]).astype(np.float32) if w.q_reg[q] else self.zero
        return f

    def channels(self, f):
        cat = f["cat2"] + 2 * f["cat3"] + 4 * f["cat4"] + 8 * f["cat5"]
        return dict(category=cat, buyer=f["buyer_n"] + 3 * f["buyer_div_n"], similar=f["knn_sum"] + f["knn_max"],
                    register=(f["naf_given_cpv"] + 0.05 * f["own_text"]) * (1 + 3 * f["same_dept"] + f["same_region"]))

    def fuse(self, ch, weights, depth=2000, k0=60):
        """Weighted reciprocal-rank fusion; returns fused score and per-channel ranked ids."""
        w, s, ranked = self.w, np.zeros(self.w.n_c), {}
        for name, x in ch.items():
            pos = np.flatnonzero(x > 0)
            o = pos[np.argsort(-(x[pos].astype(np.float64) + w.tie[pos]), kind="stable")][:depth]
            ranked[name] = o
            s[o] += weights[name] / (k0 + 1 + np.arange(len(o)))
        return s, ranked

    def matrix(self, q, f, rrf, ids):
        w, X = self.w, np.empty((len(ids), len(FEATURES)), np.float32)
        t = w.pub[q]
        for j, n in enumerate(FEATURES):
            if n in ("cat2", "cat3", "cat4", "cat5", "total", "buyer_n", "buyer_div_n"):
                X[:, j] = np.log1p(f[n][ids])
            elif n == "log_age":
                X[:, j] = np.log1p(np.maximum((t - w.reg[ids]).astype(int), 0))
            elif n == "log_recency":
                X[:, j] = np.log1p(np.maximum((t - self.last[ids]).astype(int), 0))
            elif n == "rrf":
                X[:, j] = rrf[ids]
            else:
                X[:, j] = f[n][ids]
        return X
