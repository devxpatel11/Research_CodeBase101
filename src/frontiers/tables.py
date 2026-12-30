"""Extract relational tables from the TenderKG v1 Turtle files.

Differences from the original extraction (src/preprocessing/build_splits_and_tables.py):
  * CPV, NAF, legal-form, staffing and department values are resolved to their published
    codes. The original tables stored graph node ids (e.g. "3208746"), so "CPV prefix"
    and "CPV division" features compared arbitrary identifiers.
  * Company registration date and department are kept, because the gate needs them.
"""
import re
import pandas as pd
import rdflib
from .config import RAW_TKG, OUT_DATA

RDF = rdflib.RDF
NS = "http://intescia_kg.com/"


def _load(name):
    g = rdflib.Graph()
    g.parse(RAW_TKG / f"{name}.ttl", format="turtle")
    return g


def _local(u):
    return str(u).rstrip("/").split("/")[-1]


def _id(u):
    return str(u).split("#")[-1]


def _rows(g, cls):
    """One dict per subject of rdf:type cls; every property is a list."""
    for s in g.subjects(RDF.type, rdflib.URIRef(NS + cls)):
        d = {"_id": _id(s)}
        for p, o in g.predicate_objects(s):
            if p == RDF.type:
                continue
            v = _id(o) if isinstance(o, rdflib.URIRef) else str(o).strip()
            d.setdefault(_local(p), []).append(v)
        yield d


def _first(d, k, default=""):
    return sorted(d[k])[0] if d.get(k) else default


def _codebook(name, cls):
    return {d["_id"]: (_first(d, "HAS_CODE"), _first(d, "HAS_LABEL")) for d in _rows(_load(name), cls)}


def luhn_ok(s):
    """SIREN check digit (Luhn). True only for nine digits with a valid checksum."""
    if not re.fullmatch(r"\d{9}", s or ""):
        return False
    tot = 0
    for i, ch in enumerate(reversed(s)):
        n = int(ch)
        if i % 2:
            n *= 2
            n -= 9 * (n > 9)
        tot += n
    return tot % 10 == 0


def build():
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    cpv, naf = _codebook("CPV", "CPV"), _codebook("NAF", "NAF")
    lf, staff, dpt = _codebook("LF", "LegalForm"), _codebook("Staff", "Staff"), _codebook("DPT", "Department")
    g = _load("GEO")
    p = rdflib.URIRef(NS + "DPT_IN_REGION")
    region = {_id(s): _id(o) for s, o in g.subject_objects(p)}

    comp = []
    for d in _rows(_load("Company"), "Company"):
        n, s = naf.get(_first(d, "HAS_NAF"), ("", "")), _first(d, "HAS_SIREN")
        dep = _first(d, "LOCATED_AT")
        comp.append(dict(company_id=d["_id"], siren=s, siren_format=bool(re.fullmatch(r"\d{9}", s)),
                         siren_luhn=luhn_ok(s), label=_first(d, "HAS_LABEL"),
                         reg_date=_first(d, "HAS_REGISTRATION_DATE"), naf_code=n[0], naf_label=n[1],
                         lf_code=lf.get(_first(d, "HAS_LF"), ("", ""))[0],
                         lf_label=lf.get(_first(d, "HAS_LF"), ("", ""))[1],
                         staff_code=staff.get(_first(d, "HAS_SR"), ("", ""))[0],
                         dept=dpt.get(dep, ("", ""))[0], region=region.get(dep, "")))
    comp = pd.DataFrame(comp)
    comp["reg_date"] = pd.to_datetime(comp.reg_date, errors="coerce", utc=True).dt.tz_localize(None)

    tend, lot2t = [], {}
    for d in _rows(_load("Tender"), "Tender"):
        for l in d.get("COMPOSED_OF", []):
            lot2t[l] = d["_id"]
        tend.append(dict(tender_id=d["_id"], pub=_first(d, "HAS_PUBLICATION_DATE"), award=_first(d, "HAS_AWARDED_DATE"),
                         buyer_id=_first(d, "PUBLISHED_BY"), tender_title=_first(d, "HAS_TITLE"),
                         contract_type=_first(d, "HAS_TYPE"),
                         tender_depts="|".join(sorted(dpt.get(x, ("", ""))[0] for x in d.get("LOCATED_AT", [])))))
    tend = pd.DataFrame(tend)
    for c in ("pub", "award"):
        tend[c] = pd.to_datetime(tend[c], errors="coerce", utc=True).dt.tz_localize(None)

    lots, aw = [], []
    for d in _rows(_load("Lot"), "LOT"):
        c = sorted(cpv.get(x, ("", "")) for x in d.get("CLASSIFIED_BY", []))
        lots.append(dict(lot_id=d["_id"], tender_id=lot2t.get(d["_id"], ""), cpv=c[0][0] if c else "",
                         cpv_label=c[0][1] if c else "", n_cpv=len(c), title=_first(d, "HAS_TITLE"),
                         desc=_first(d, "HAS_DESCRIPTION"),
                         lot_depts="|".join(sorted(dpt.get(x, ("", ""))[0] for x in d.get("LOCATED_AT", [])))))
        aw += [dict(lot_id=d["_id"], company_id=x) for x in sorted(set(d.get("AWARDED_TO", [])))]
    lots, aw = pd.DataFrame(lots), pd.DataFrame(aw)

    # Parent-tender chronological split: identical rule and counts to the original manifest.
    ok = tend.pub.notna() & (tend.pub.dt.year < 2024) & (tend.award.isna() | (tend.award >= tend.pub))
    man = pd.read_csv("deliverables/split_manifest.csv", dtype=str)[["tender_id", "split"]]
    tend["usable"] = ok
    tend = tend.merge(man, on="tender_id", how="left")
    assert (tend.split.notna() == tend.usable).all(), "split manifest and usable-tender rule disagree"

    for n, df in (("companies", comp), ("tenders", tend), ("lots", lots), ("awards", aw)):
        df.to_parquet(OUT_DATA / f"{n}.parquet", index=False)
        print(n, df.shape)


if __name__ == "__main__":
    build()
