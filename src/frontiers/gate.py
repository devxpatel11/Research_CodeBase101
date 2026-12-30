"""Three-outcome eligibility gate on evidence that actually exists in TenderKG, the
documentation index (RCI), and the lazy-review selection rule.

Predicates
  P1 identity   SIREN restored to nine digits (the export dropped leading zeros) and Luhn-valid.
                Otherwise UNKNOWN, never FAIL: a foreign bidder has no SIREN and may lawfully bid.
  P2 existence  registration date <= t PASS, > t FAIL, missing UNKNOWN.
  P3 manpower   a headcount bracket of at least one employee is on file PASS, otherwise UNKNOWN,
                never FAIL: missing or zero headcount does not show lack of capacity.
Profile A = P1+P2. Profile B = P1+P2+P3.
Debarment, tax, insolvency and licence evidence is NOT in TenderKG and is not evaluated. ELIGIBLE
therefore means "no gap on the configured predicates", not legal clearance.
"""
import heapq
import numpy as np
from .tables import luhn_ok

PASS, UNKNOWN, FAIL = 1, 0, -1            # predicate outcomes
ELIGIBLE, REVIEW, REJECT = 1, 0, -1       # gate decisions


def combine(outcomes):
    """Any FAIL -> REJECT; else any UNKNOWN -> REVIEW; else ELIGIBLE. `outcomes`: (n_pred, n)."""
    o = np.asarray(outcomes)
    if o.shape[0] == 0:
        raise ValueError("empty rule set: refusing to clear by default")
    return o.min(axis=0)


def predicates(comp, idx, t):
    """Outcomes for company rows `idx` at decision dates `t` (same length)."""
    ident = comp["_ident"][idx]
    reg = comp["_reg"][idx]
    p2 = np.where(np.isnat(reg), UNKNOWN, np.where(reg <= t, PASS, FAIL))
    return np.vstack([ident, p2, comp["_staff"][idx]]).astype(np.int8)


def prepare(companies):
    s = companies.siren.fillna("")
    fixed = s.where(~s.str.fullmatch(r"\d{7,8}"), s.str.zfill(9))
    return dict(_ident=np.where(fixed.map(luhn_ok), PASS, UNKNOWN),
                _reg=companies.reg_date.to_numpy("datetime64[D]"),
                _staff=np.where(~companies.staff_code.fillna("").isin(["", "NN", "0"]), PASS, UNKNOWN))


def rci_bounds(L, w):
    """L: list of (lower, upper) arrays per optional criterion; w: non-negative weights summing to 1."""
    w = np.asarray(w, float)
    assert (w >= 0).all() and abs(w.sum() - 1) < 1e-9
    return sum(wi * l for wi, (l, _) in zip(w, L)), sum(wi * u for wi, (_, u) in zip(w, L))


def lazy_review(lo, hi, status, k, review):
    """Best-first selection that asks for a review only when it can change the top k.

    lo, hi  : utility bounds; equal where nothing is unresolved
    status  : ELIGIBLE / REVIEW / REJECT
    review  : callable(i) -> (passed: bool, utility within [lo[i], hi[i]])
    Returns (accepted indices in order, reviewed indices in order).
    """
    heap = [(-hi[i], status[i] != ELIGIBLE, i, status[i] == ELIGIBLE and hi[i] - lo[i] < 1e-12)
            for i in range(len(hi)) if status[i] != REJECT]
    heapq.heapify(heap)
    acc, rev = [], []
    while heap and len(acc) < k:
        u, _, i, settled = heapq.heappop(heap)
        if settled:
            acc.append(i)
            continue
        rev.append(i)
        ok, val = review(i)
        if ok:
            heapq.heappush(heap, (-val, False, i, True))
    return acc, rev
