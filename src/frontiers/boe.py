"""Replication on the Spanish BOE notices (2014-2024). No company register is attached to these data,
so the gate cannot be evaluated here; the study covers retrieval and ranking only.

Query    = a call notice (Licitacion) with at least one later award notice (Contratacion) that has the same
           file number and institution. Decision time = call publication date.
Evidence = award notices published strictly before the decision time.
Hyperparameters are those selected on TenderKG; nothing is tuned on BOE except the fusion weights.
"""
import json
import re
import numpy as np
import pandas as pd
from .config import RAW_BOE, OUT_RES, SEEDS, N_BOOT, OUT_DATA
from .ledger import World, norm, FEATURES as BASE
from . import build_pools
from .metrics import per_query, boot_weights, ci

DATA = OUT_DATA / "boe"
ES_STOP = set("""a al ante con contra de del desde durante e el ella en entre es esta este la las lo los mas mediante no o para
por que se segun sin sobre su sus un una uno y ya lote lotes servicio servicios suministro contratacion contrato
objeto expediente""".split())
FORM = re.compile(r"\b(s\s?a\s?u?|s\s?l\s?u?|s\s?l\s?l|s\s?l\s?p|s\s?coop|sociedad anonima|sociedad limitada|unipersonal|sucursal en espana)\b\s*$")


def supplier_key(x):
    s = re.sub(r"[^a-z0-9]+", " ", __import__("unicodedata").normalize("NFKD", str(x)).encode("ascii", "ignore").decode().lower()).strip()
    for _ in range(2):
        s = FORM.sub("", s).strip()
    return s


def tables():
    DATA.mkdir(parents=True, exist_ok=True)
    b = pd.read_csv(RAW_BOE, low_memory=False).drop_duplicates()
    b["d"] = pd.to_datetime(b.Fecha, format="%d/%m/%Y")
    b["k"] = b.Expediente.astype(str).str.strip(" .").str.upper() + "|" + b.Institucion.astype(str).str.upper()
    b = b[~b.Expediente.astype(str).str.contains("No disponible")]
    b["cpv"] = b.Codigos_CPV.astype(str).str.extract(r"(\d{8})")[0].fillna("")
    b["txt"] = b.Objeto.astype(str) + " " + b.Materias_CPV.astype(str).str.replace("No disponible", "")
    b["buyer"] = b["Organismo responsable"].map(norm)
    C, Q = b[b.Tipo.str.startswith("Con")].copy(), b[b.Tipo.str.startswith("Lic")].sort_values("d").drop_duplicates("k")
    C["s"] = C.nombre_adjudicatario.map(supplier_key)
    n0 = len(C)
    C = C[(C.s.str.len() >= 3) & ~C.s.str.contains(r"no disponible|tribunal administrativo|desiert")]
    C = C.merge(Q[["k", "d"]].rename(columns={"d": "call"}), on="k", how="left")
    gap = (C.d - C.call).dt.days
    linked = C.call.notna() & (gap > 0) & (gap <= 730)
    A = C[linked].groupby("k").agg(award=("d", "max"), s=("s", lambda x: sorted(set(x)))).reset_index().merge(Q, on="k")
    A["split"] = "history"
    A = A.sort_values("d").reset_index(drop=True); n = len(A)
    A.loc[: int(.6 * n) - 1, "split"], A.loc[int(.6 * n): int(.8 * n) - 1, "split"], A.loc[int(.8 * n):, "split"] = "train", "validation", "test"
    H = C[~linked].assign(split="history", award=lambda x: x.d, s=lambda x: x.s.map(lambda v: [v]))
    R = pd.concat([A, H], ignore_index=True)
    R["lot_id"] = np.arange(len(R)).astype(str)
    sup = sorted({x for l in R.s for x in l}); sid = {x: str(i) for i, x in enumerate(sup)}
    nat = pd.Series(pd.NaT, index=range(len(sup)), dtype="datetime64[ns]")
    pd.DataFrame(dict(company_id=[sid[x] for x in sup], label=sup, naf_code="", naf_label="", dept="", region="", reg_date=nat)).to_parquet(DATA / "companies.parquet")
    pd.DataFrame(dict(tender_id=R.lot_id, pub=R.d, award=R.award, buyer_id=R.buyer, tender_title="", tender_depts="", usable=True, split=R.split)).to_parquet(DATA / "tenders.parquet")
    pd.DataFrame(dict(lot_id=R.lot_id, tender_id=R.lot_id, cpv=R.cpv, cpv_label="", title=R.txt, desc="", lot_depts="")).to_parquet(DATA / "lots.parquet")
    pd.DataFrame([(l, sid[x]) for l, ss in zip(R.lot_id, R.s) for x in ss], columns=["lot_id", "company_id"]).to_parquet(DATA / "awards.parquet")
    info = dict(rows_dedup=len(b), award_notices=n0, usable_award_notices=len(C), linked_calls=n, suppliers=len(sup),
                split={s: int((A.split == s).sum()) for s in ("train", "validation", "test")},
                test_range=[str(A[A.split == "test"].d.min().date()), str(A[A.split == "test"].d.max().date())])
    print(info); return info


def main():
    from .experiments import FEATURES, REL, NEG_FRAC, lgbm, groups, J
    info = tables()
    w = World(DATA, ES_STOP)
    build_pools.main(w, DATA, "boe_")
    nwin = pd.Series(np.diff(w.Y.indptr))
    d = pd.read_parquet(DATA / "pools.parquet"); d["split"] = d.split.astype(str)
    for c in REL:
        mx = d[c].where(d.retrieved).groupby(d.q).transform("max")
        d["rel_" + c] = (d[c] / mx.where(mx > 0, 1)).astype(np.float32)
    rs = np.random.RandomState(0)
    fit = d[(d.split != "test") & d.retrieved & ((d.y == 1) | (rs.rand(len(d)) < NEG_FRAC))]
    fit = fit[fit.groupby("q").y.transform("max") > 0]
    t = d[(d.split == "test") & d.retrieved].reset_index(drop=True)
    b = json.load(open(OUT_RES / "tuning.json"))["best"]["LambdaMART"]
    qs = pd.unique(t.q); codes, W = boot_weights(w.tender[qs], N_BOOT)
    ev = lambda s: per_query(t.q.to_numpy(), t.y.to_numpy(), np.asarray(s), nwin).reindex(qs)
    tie = 1e-6 * rs.rand(len(t))
    S = {"Supplier popularity": [t.total + tie], "Category history": [t.cat2 + 2 * t.cat3 + 4 * t.cat4 + 8 * t.cat5 + tie],
         "Buyer incumbency": [t.buyer_n + 3 * t.buyer_div_n + 1e-3 * t.total + tie], "Similar-lot text kNN": [t.knn_sum + t.knn_max + tie],
         "Rank fusion (no learning)": [t.rrf],
         "LambdaMART": [lgbm(b["cfg"], fit[FEATURES].to_numpy(), fit.y.to_numpy(), groups(fit), b["rounds"], s).predict(t[FEATURES].to_numpy()) for s in SEEDS]}
    F = {n: sum(ev(s) for s in v) / len(v) for n, v in S.items()}
    r = pd.read_parquet(OUT_RES / "boe_retrieval_per_query.parquet"); r = r[r.split == "test"].set_index("q").loc[qs]
    out = dict(info=info, retrieval={k: ci(r[f"fused@{k}"], codes, W) for k in (10, 50, 100, 200, 500, 1000)},
               cold_share=float(r.cold.sum() / r.n_win.sum()),
               systems={n: dict(ndcg=ci(f.ndcg, codes, W), recall=ci(f.recall, codes, W), mrr=ci(f.mrr, codes, W), hit=ci(f.hit, codes, W),
                                diff_main_minus_this=ci(F["LambdaMART"].ndcg, codes, W, f.ndcg)) for n, f in F.items()})
    J("boe", out)
    print(pd.DataFrame({n: {m: v[m]["mean"] for m in ("ndcg", "recall", "mrr")} for n, v in out["systems"].items()}).T.round(4).to_string(), out["retrieval"], out["cold_share"])


if __name__ == "__main__":
    main()
