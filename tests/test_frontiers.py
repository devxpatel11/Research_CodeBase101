import itertools
import numpy as np
import pandas as pd
import pytest
from src.frontiers import gate as G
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
    from src.frontiers.config import OUT_DATA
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
