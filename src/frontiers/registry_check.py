"""External check of the gate against the French business register. NOT part of the reported results:
it needs internet access to recherche-entreprises.api.gouv.fr (public, no key, at most 7 requests/s).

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
from . import gate as G

STORE = OUT_DATA / "registry.jsonl"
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


def wilson(k, n, z=1.96):
    p = k / n; c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return dict(k=int(k), n=int(n), rate=p, lo=c - h, hi=c + h)


def score():
    c = pd.read_parquet(OUT_DATA / "companies.parquet")
    r = pd.DataFrame(map(json.loads, open(STORE))).drop_duplicates("siren", keep="last").set_index("siren")
    s = c.siren.str.zfill(9)
    closed = pd.to_datetime(s.map(r.closed), errors="coerce").to_numpy("datetime64[D]")
    found = s.map(r.found).fillna(False).to_numpy(bool)
    te = pd.read_parquet(OUT_DATA / "test_pool.parquet"); te = te[te.retrieved]
    from .experiments import load
    L = load()[2]; t = L["pub"].to_numpy("datetime64[D]")[te.q]
    k = found[te.c]; bad = ~np.isnat(closed[te.c]) & (closed[te.c] <= t)
    out = dict(firms_found=int(found.sum()), firms_closed=int((~np.isnat(closed)).sum()))
    for p in ("gA", "gB"):
        g = te[p].to_numpy()
        out[p] = {n: dict(eligible_in_register=int((k & ~bad & (g == v)).sum()), closed_in_register=int((k & bad & (g == v)).sum()))
                  for n, v in (("ELIGIBLE", 1), ("REVIEW", 0), ("REJECT", -1))}
        out[p]["false_clearance"] = wilson((k & bad & (g == 1)).sum(), (k & (g == 1)).sum())
        if (k & bad).any():
            out[p]["closed_firms_stopped"] = wilson((k & bad & (g < 1)).sum(), (k & bad).sum())
    w = te.y.to_numpy() == 1
    out["winners_closed_before_call"] = int((k & bad & w).sum())
    json.dump(out, open(OUT_RES / "registry_check.json", "w"), indent=1); print(json.dumps(out, indent=1))


if __name__ == "__main__":
    {"fetch": fetch, "score": score}[sys.argv[1]]()
