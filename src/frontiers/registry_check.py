"""External check of the gate against the French business register. NOT part of the reported results:
it needs internet access to recherche-entreprises.api.gouv.fr (public, no key, at most 7 requests/s).

  python -m src.frontiers.registry_check fetch     # resumable; about 45 min for 13,033 awarded firms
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


def fetch():
    c = pd.read_parquet(OUT_DATA / "companies.parquet")
    aw = set(pd.read_parquet(OUT_DATA / "awards.parquet").company_id)
    todo = c[c.company_id.isin(aw)].siren.str.zfill(9)
    done = {json.loads(l)["siren"] for l in open(STORE)} if STORE.exists() else set()
    with open(STORE, "a") as f:
        for i, s in enumerate(x for x in todo if x not in done):
            for wait in (0, 5, 30, 120):
                time.sleep(wait or .2)
                try:
                    r = json.load(urllib.request.urlopen(URL.format(s), timeout=30))["results"]
                    break
                except Exception as e:
                    print("retry", s, e)
            else:
                sys.exit("register unreachable; run again to resume")
            h = next((x for x in r if x.get("siren") == s), None)
            f.write(json.dumps(dict(siren=s, found=h is not None, state=h and h.get("etat_administratif"),
                                    closed=h and h.get("date_fermeture"), created=h and h.get("date_creation"))) + "\n")
            if i % 200 == 0:
                f.flush(); print(i, flush=True)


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
