"""External check of the gate against the French business register.
The answers read on the date in the file are kept in data/frontiers/registry.jsonl, so "score" needs no internet. To read the register
again, delete that file and run "fetch" (recherche-entreprises.api.gouv.fr: public, no key, at most 7 requests/s).

  python -m src.frontiers.registry_check fetch     # resumable; about an hour for 15,340 firms
  python -m src.frontiers.registry_check score     # writes experiments/frontiers/registry_check.json

Truth: a firm is not eligible at t when the register shows it closed on or before t (date_fermeture <= t).
TenderKG has no closure field, so the gate can wrongly clear such firms; this measures how often.
"""
import json
import sys
import time
import urllib.request
import numpy as np
import pandas as pd
from .config import OUT_DATA, OUT_RES

STORE = OUT_DATA / "registry.jsonl"            # Licence Ouverte 2.0, source: Annuaire des Entreprises (INSEE Sirene)
URL = "https://recherche-entreprises.api.gouv.fr/search?q={}&minimal=true&per_page=1"


FIELDS = dict(state="etat_administratif", closed="date_fermeture", created="date_creation", staff="tranche_effectif_salarie",
              staff_year="annee_tranche_effectif_salarie", open_sites="nombre_etablissements_ouverts", legal_form="nature_juridique")
RATE = 5                                                         # requests per second; the service allows 7


def fetch():
    """Every firm in the catalogue. Stores no names. Resumable."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock
    todo = pd.read_parquet(OUT_DATA / "companies.parquet").siren.str.zfill(9).drop_duplicates()
    done = {json.loads(l)["siren"] for l in open(STORE)} if STORE.exists() else set()
    todo = [x for x in todo if x not in done]; lock, slot = Lock(), [time.monotonic()]

    def one(s):
        for wait in (0, 5, 30, 120):
            time.sleep(wait)
            with lock:
                slot[0] = max(slot[0] + 1 / RATE, time.monotonic()); at = slot[0]
            time.sleep(max(0, at - time.monotonic()))
            try:
                r = json.load(urllib.request.urlopen(URL.format(s), timeout=30))["results"]
            except Exception as e:
                print("retry", s, e, flush=True); continue
            h = next((x for x in r if x.get("siren") == s), None)
            return dict(siren=s, found=h is not None, read=time.strftime("%Y-%m-%d"), **{k: h and h.get(v) for k, v in FIELDS.items()})

    missed = 0
    with open(STORE, "a") as f, ThreadPoolExecutor(4) as ex:
        for i in range(0, len(todo), 100):                       # small batches keep the file complete if stopped
            for o in ex.map(one, todo[i:i + 100]):
                if o is None:
                    missed += 1
                else:
                    f.write(json.dumps(o) + "\n")
            f.flush()
            if missed > 50:
                sys.exit("register unreachable; run again to resume")
            if i % 1000 == 0:
                print(i, "of", len(todo), flush=True)
    print("done;", missed, "not read, run again to retry")


def score():
    """Parts 1 to 4 were written before the register answers were seen. Closed = the register dates the closure on or before the call.
    A closure without a date is counted apart and never as closed. Intervals resample parent tenders."""
    from .robustness import Data, lazy, fixed, order_in_query, per_lot
    from .metrics import boot_weights, ci
    from . import gate as G
    D = Data(); d, q, y, C = D.te, D.te.q.to_numpy(), D.te.y.to_numpy(), D.companies
    r = pd.DataFrame(map(json.loads, open(STORE))).drop_duplicates("siren", keep="last").set_index("siren").reindex(C.siren.str.zfill(9))
    day = lambda x: pd.to_datetime(x, errors="coerce").to_numpy("datetime64[D]")
    closed, made, reg = day(r.closed), day(r.created), C.reg_date.to_numpy("datetime64[D]")
    found = (r.found == True).to_numpy(); undated = ((r.state == "C") & r.closed.isna()).to_numpy()  # noqa: E712
    staffed = ~r.staff.fillna("").isin(["", "NN", "00"]).to_numpy()
    c, t = d.c.to_numpy(), D.pub[q]
    gone = lambda k, when: ~np.isnat(closed[k]) & (closed[k] <= when)
    bad = gone(c, t); gA, gB = G.combine(G.predicates(D.comp, c, t)[:2]), d.gB.to_numpy(); ten = lambda s, ok: order_in_query(q, s, ok)[0] < 10

    def ratio(a, b):
        n = D.W.shape[1]; a, b = per_lot(q, a, D.qs), per_lot(q, b, D.qs)
        v = (D.W @ np.bincount(D.codes, a, n)) / (D.W @ np.bincount(D.codes, b, n)); lo, hi = np.percentile(v, [2.5, 97.5])
        return dict(mean=float(a.sum() / b.sum()), lo=float(lo), hi=float(hi), k=float(a.sum()), n=float(b.sum()))

    out = dict(read=sorted(set(r["read"].dropna())), firms=len(C), found=int(found.sum()), closed_today=int((r.state == "C").sum()), closed_undated=int(undated.sum()),
               creation_date_agrees=float((made == reg)[found & ~np.isnat(made)].mean()))
    # 1. does the gate clear firms that had closed?
    F = {"No gate": gA > -9, "Profile A": gA == 1, "Profile B": gB == 1}
    out["cleared_pairs"] = {n: dict(**ratio(bad & m, m), undated=int(undated[c][m].sum()), closed_firms=int(len(np.unique(c[bad & m])))) for n, m in F.items()}
    out["shown"] = {}
    for n, m in F.items():
        T = [ten(s, m) for s in D.SC]; k = len(T)
        out["shown"][n] = dict(slots_closed=ratio(sum(x & bad for x in T) / k, sum(x.astype(float) for x in T) / k),
                               lots_with_closed=ci(np.mean([per_lot(q, x & bad, D.qs) > 0 for x in T], axis=0), D.codes, D.W))
    if bad.any():
        gap = (t - closed[c])[bad].astype(int) / 365.25; out["years_closed_at_call"] = dict(median=float(np.median(gap)), under_1=float((gap < 1).mean()), over_3=float((gap > 3).mean()))
    # 2. sanity: awarded firms should almost never have closed before the call
    aw = pd.read_parquet(OUT_DATA / "awards.parquet"); li, ix = {x: i for i, x in enumerate(D.L.lot_id)}, {x: i for i, x in enumerate(C.company_id)}
    aw = aw[aw.lot_id.isin(li)]; wq, wc = aw.lot_id.map(li).to_numpy(), aw.company_id.map(ix).to_numpy(); te = D.L.split.to_numpy(str)[wq] == "test"
    out["awarded_pairs"] = {n: dict(n=int(m.sum()), closed_before_call=int(gone(wc, D.pub[wq])[m].sum()), closed_before_award=int(gone(wc, D.award[wq])[m].sum()))
                            for n, m in (("test", te), ("all", np.ones(len(te), bool)))}
    # 3. the gate with closure as a further mandatory check
    run = lambda m: sum(D.ev(s, keep=m).reindex(D.qs) for s in D.SC) / len(D.SC)
    out["with_closure_check"] = {}
    for n, m in F.items():
        a, b = run(m), run(m & ~bad)
        out["with_closure_check"][n] = dict(ndcg_before=ci(a.ndcg, D.codes, D.W), ndcg_after=ci(b.ndcg, D.codes, D.W), diff=ci(b.ndcg, D.codes, D.W, a.ndcg), recall_after=ci(b.recall, D.codes, D.W))
    # 4. what would a manpower check find? The register's headcount today stands in for the reviewer's answer
    u = np.unique(c[(gB == 0) & found[c]]); cat = np.where(staffed[u], "staff on file", np.where(r.staff.to_numpy()[u] == "00", "zero staff", "nothing on file"))
    out["unresolved_firms"] = dict(n=len(u), **{k: int((cat == k).sum()) for k in np.unique(cat)}, closed_today=int((r.state.to_numpy()[u] == "C").sum()),
                                   staff_years={str(k): int(v) for k, v in r.staff_year[staffed].value_counts().items()})
    known = np.unique(c[(gB == 1) & found[c]]); out["resolved_firms_staff_on_file_today"] = float(staffed[known].mean())
    ok = staffed[c] & ~bad; age = (t - reg[c]).astype(int) / 365.25; un = gB == 0
    out["pass_rate_unresolved_pairs"] = {"all": ratio(ok & un, un), "under 3 years": ratio(ok & un & (age < 3), un & (age < 3)), "awarded": ratio(ok & un & (y == 1), un & (y == 1))}
    R = {"lazy review": lambda s: lazy(q, s, gB, ok, 10), "top 10 once": lambda s: fixed(q, s, gB, ok, 10, 10), "top 20 once": lambda s: fixed(q, s, gB, ok, 10, 20)}
    full = [lazy(q, s, gB, ok, 10)[0] for s in D.SC]; st = run(gB == 1); no = run(gB > -9); out["register_as_reviewer"] = {}
    for n, fn in R.items():
        A = [fn(s) for s in D.SC]; f = sum(D.ev(s, keep=a).reindex(D.qs) for s, (a, _) in zip(D.SC, A)) / len(A); m = lambda g: np.mean([g(*x) for x in zip(A, full)], axis=0)
        out["register_as_reviewer"][n] = dict(checks=ci(m(lambda x, _: per_lot(q, x[1], D.qs)), D.codes, D.W), passed=float(np.mean([ok[x[1]].mean() for x in A])),
                                              same_list=ci(m(lambda x, z: per_lot(q, x[0] != z, D.qs) == 0), D.codes, D.W), ndcg=ci(f.ndcg, D.codes, D.W), recall=ci(f.recall, D.codes, D.W),
                                              vs_strict=ci(f.ndcg, D.codes, D.W, st.ndcg), vs_no_gate=ci(f.ndcg, D.codes, D.W, no.ndcg))
    # 5. added after parts 1 to 4 were read: do retrieved winners come back when the register answers instead of an assumption?
    out["winners_in_top10"] = {}
    for n, m in {"under 3 years": age < 3, "3 to 10 years": (age >= 3) & (age < 10), "over 10 years": age >= 10}.items():
        w = m & (y == 1); from_t = pd.factorize(D.L.tender_id.to_numpy()[q[w]])[0]; W = boot_weights(from_t, D.W.shape[0])[1]
        v = {k: np.mean([x[w] for x in z], axis=0) for k, z in (("no gate", [ten(s, gB > -9) for s in D.SC]), ("strict gate", [ten(s, gB == 1) for s in D.SC]), ("register as reviewer", [lazy(q, s, gB, ok, 10)[0] for s in D.SC]))}
        out["winners_in_top10"][n] = dict(n=int(w.sum()), unresolved=int((gB[w] == 0).sum()), pass_by_register=int((ok & un & w).sum()), **{k: ci(x, from_t, W) for k, x in v.items()}, gain_over_strict=ci(v["register as reviewer"], from_t, W, v["strict gate"]))
    json.dump(out, open(OUT_RES / "registry_check.json", "w"), indent=1); print(json.dumps(out, indent=1))


if __name__ == "__main__":
    {"fetch": fetch, "score": score}[sys.argv[1]]()
