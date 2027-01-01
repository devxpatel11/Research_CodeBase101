import itertools
import json
import numpy as np
import pandas as pd
import pytest
from src.frontiers import gate as G
from src.frontiers.config import OUT_DATA
from src.frontiers.metrics import per_query, boot_weights, ci
from src.frontiers.tables import luhn_ok


def test_luhn_and_leading_zero():
    assert luhn_ok("434085395") and not luhn_ok("434085396") and not luhn_ok("73806226")
    c = pd.DataFrame(dict(siren=["73806226", "434085395", "DE123", ""], reg_date=pd.to_datetime(["2000-01-01"] * 4), staff_code=["12", "0", "NN", ""]))
    p = G.prepare(c)
    assert list(p["_ident"]) == [1, 1, 0, 0]          # foreign or missing id is UNKNOWN, never FAIL
    assert list(p["_staff"]) == [1, 0, 0, 0]


def test_gate_truth_table():
    for o in itertools.product((-1, 0, 1), repeat=3):
        g = G.combine(np.array(o)[:, None])[0]
        assert g == (-1 if -1 in o else 0 if 0 in o else 1)
    with pytest.raises(ValueError):
        G.combine(np.empty((0, 3)))


def test_unknown_never_cleared_by_improving_other_predicates():
    assert G.combine(np.array([[1], [0], [1]]))[0] == 0


def test_rci_monotone():
    rs = np.random.RandomState(0)
    for _ in range(200):
        w = rs.dirichlet(np.ones(4)); l = rs.rand(4); j = rs.randint(4); l2 = l.copy(); l2[j] = rs.uniform(l[j], 1)
        f = lambda v: G.rci_bounds([(np.array([x]), np.array([1.])) for x in v], w)[0][0]
        assert f(l2) >= f(l) - 1e-12


def _case(rs, n=9):
    lo = rs.rand(n); hi = lo + rs.rand(n) * .4; st = rs.choice([-1, 0, 1], n, p=[.15, .45, .4])
    hi = np.where(st == 1, lo, hi)
    return lo, hi, st, np.where(st == 0, lo + rs.rand(n) * (hi - lo), lo), rs.rand(n) < .7


def test_lazy_equals_exhaustive():
    rs = np.random.RandomState(1)
    for _ in range(2000):
        lo, hi, st, val, ok = _case(rs)
        acc, rev = G.lazy_review(lo, hi, st, 3, lambda i: (ok[i], val[i]))
        fin = [i for i in range(len(lo)) if st[i] == 1 or (st[i] == 0 and ok[i])]
        assert acc == sorted(fin, key=lambda i: -val[i])[:3]
        assert len(set(rev)) == len(rev) and all(st[i] == 0 for i in rev)


def test_lazy_reviews_are_necessary():
    """Each reviewed item could have entered the final list: its upper bound beats the k-th accepted value."""
    rs = np.random.RandomState(2)
    for _ in range(2000):
        lo, hi, st, val, ok = _case(rs)
        acc, rev = G.lazy_review(lo, hi, st, 3, lambda i: (ok[i], val[i]))
        if len(acc) == 3:
            assert all(hi[i] >= val[acc[-1]] for i in rev)
            assert all(hi[i] <= val[acc[-1]] for i in range(len(lo)) if st[i] == 0 and i not in rev)


def test_metric_counts_missed_winners():
    q = np.array([5, 5, 5]); y = np.array([0, 1, 0]); n = pd.Series({5: 2})
    m = per_query(q, y, np.array([3., 2., 1.]), n)
    assert m.recall[5] == .5 and np.isclose(m.ndcg[5], (1 / np.log2(3)) / (1 + 1 / np.log2(3)))
    m = per_query(q, y, np.array([3., 2., 1.]), n, keep=np.array([False, True, True]))
    assert m.mrr[5] == 1 and m.shown[5] == 2


def test_bootstrap_difference_matches_table():
    rs = np.random.RandomState(0); a, b = rs.rand(50), rs.rand(50); c, W = boot_weights(rs.randint(0, 9, 50), 200)
    assert np.isclose(ci(a, c, W, b)["mean"], a.mean() - b.mean())


def test_ledger_uses_only_awards_before_decision():
    if not (OUT_DATA / "lots.parquet").exists():
        pytest.skip("run src.frontiers.tables first")
    from src.frontiers.ledger import World, Ledger
    w = World(); L = Ledger(w)
    for q in np.flatnonzero(w.split == "test")[::700]:
        f = L.score(q)
        past = w.award[w.ev_lot] < w.pub[q]
        assert np.array_equal(f["total"], np.bincount(w.ev_comp[past], minlength=w.n_c))
        sib = np.flatnonzero(w.tender == w.tender[q])
        assert not L.available(q)[sib].any()


def test_vectorized_review_equals_algorithm():
    from src.frontiers.robustness import lazy
    rs = np.random.RandomState(4)
    for _ in range(300):
        q = np.repeat([3, 1, 7], [6, 9, 4]); s = rs.rand(19); g = rs.choice([-1, 0, 1], 19, p=[.1, .5, .4]); ok = rs.rand(19) < .6
        shown, rev = lazy(q, s, g, ok, 3)
        for x in (3, 1, 7):
            i = np.flatnonzero(q == x); a, r = G.lazy_review(s[i], s[i], g[i], 3, lambda j: (ok[i[j]], s[i[j]]))
            assert set(i[a]) == set(i[shown[i]]) and set(i[r]) == set(i[rev[i]])


def test_registry_score_counts_only_firms_closed_before_the_call(tmp_path, monkeypatch):
    """Synthetic register: the script must flag a closure on or before the call and ignore a later one."""
    if not (OUT_DATA / "test_pool.parquet").exists():
        pytest.skip("run src.frontiers.experiments first")
    from src.frontiers import registry_check as R
    c = pd.read_parquet(R.OUT_DATA / "companies.parquet"); te = pd.read_parquet(R.OUT_DATA / "test_pool.parquet")
    te = te[te.retrieved & (te.gA == 1)]
    from src.frontiers.experiments import load
    pub = load()[2]["pub"]; n = te.c.value_counts(); once = n[n == 1].index[:2]
    rows = te[te.c.isin(once)].set_index("c"); a, b = once
    day = lambda f, d: str((pub.iloc[rows.q[f]] + pd.Timedelta(days=d)).date())
    S = c.siren.str.zfill(9)
    base = dict(found=True, state="A", closed=None, created=None, staff=None, staff_year=None, read="2000-01-01")
    rows_ = {s: dict(base, siren=s) for s in S}
    rows_[S[a]].update(state="C", closed=day(a, 0)); rows_[S[b]].update(state="C", closed=day(b, 1))
    (tmp_path / "r.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows_.values()))
    monkeypatch.setattr(R, "STORE", tmp_path / "r.jsonl"); monkeypatch.setattr(R, "OUT_RES", tmp_path); R.score()
    o = json.load(open(tmp_path / "registry_check.json"))
    assert o["closed_today"] == 2 and o["cleared_pairs"]["Profile A"]["k"] == 1 and o["cleared_pairs"]["Profile A"]["n"] == len(te)
    assert o["register_as_reviewer"]["lazy review"]["passed"] == 0


def test_older_history_predates_every_call():
    h = pd.read_parquet(OUT_DATA / "foppa_history.parquet"); t = pd.read_parquet(OUT_DATA / "tenders.parquet")
    assert h.year.between(2010, 2020).all() and t["pub"].min() > pd.Timestamp("2020-12-31") and (h.n > 0).all()
    assert h.company_id.isin(pd.read_parquet(OUT_DATA / "companies.parquet").company_id).all()


def test_older_history_counts_match_a_plain_sum():
    from src.frontiers.external_history import History
    from src.frontiers.ledger import World
    w = World(); L = History(w); h = L.h.assign(c=L.c); q = int(np.flatnonzero([len(x) == 5 for x in w.cpv])[-1]); f = L.score(q)
    for k in (2, 5):
        x = h[h.cpv.str[:k] == w.cpv[q][:k]].groupby("c").n.sum()
        assert np.array_equal(np.flatnonzero(f[f"x_cat{k}"]), x.index) and np.allclose(f[f"x_cat{k}"][x.index], x)


def test_enough_checks_in_relevance_order_give_the_lazy_shortlist():
    from src.frontiers.objections import check
    from src.frontiers.robustness import lazy, order_in_query
    rs = np.random.RandomState(5)
    for _ in range(100):
        q = np.repeat([3, 1, 7], [12, 9, 14]); s = rs.rand(35); g = rs.choice([-1, 0, 1], 35, p=[.1, .5, .4]); ok = rs.rand(35) < .6
        have = check(q, s, g, ok, lambda a, r: a, 14, 3)
        assert np.array_equal(order_in_query(q, s, have)[0] < 3, lazy(q, s, g, ok, 3)[0])


def test_activity_labels_are_complete_and_the_sheets_are_blind():
    d = OUT_DATA / "activity_labels"; k = pd.read_csv(d / "key.csv", dtype={"item": str}); assert k.item.is_unique and k.lot.nunique() == 200
    for n in ("labels_pass1", "labels_pass2"):
        r = pd.read_csv(d / f"{n}.csv", dtype=str); assert set(r.item) == set(k.item) and r.label.isin(list("012U")).all()
    text = (d / "sheet.txt").read_text() + (d / "sheet2.txt").read_text()
    assert not any(w in text for w in ("LambdaMART", "winner", "rank")) and sum(x.count("\n") for x in [text]) == len(k) + 60 + (d / "sheet2.txt").read_text().count("## ")


def test_text_models_use_only_awards_before_decision():
    from src.frontiers.ledger import World
    from src.frontiers.text_models import Text, known_awards
    w = World(); a, b = known_awards(w); tst = w.split == "test"
    assert (w.award[w.ev_lot[a]] < w.pub[w.split == "validation"].min()).all() and (w.award[w.ev_lot[b]] < w.pub[tst].min()).all() and not tst[w.ev_lot[b]].any()
    rs = np.random.RandomState(0); V = dict(dense=dict(lots=[rs.rand(w.n_l, 4).astype(np.float32)], firms=[rs.rand(w.n_c, 4).astype(np.float32)], use=np.zeros(w.n_l, int)))
    L = Text(w, V)
    for q in rs.choice(np.flatnonzero(tst), 20, replace=False):      # every firm with a vote has an award made before the call
        known = np.unique(w.ev_comp[w.award[w.ev_lot] < w.pub[q]]); assert np.isin(np.flatnonzero(L.new(q, ["dense"])["dense_sum"]), known).all()
