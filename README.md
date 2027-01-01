# Supplier ranking when eligibility is uncertain

Code, processed tables, and result files for a study of supplier ranking in public procurement when evidence of eligibility is often missing.

The system ranks firms by relevance, holds back any firm whose mandatory evidence is missing or failed, and asks a person to check a firm only when the answer can still change the shortlist. The review rule adapts minimal probing (Chang and Hwang, 2002) to eligibility checks.

> **Results from the first version of this repository are withdrawn.** They included a compliance benchmark that did not exist and features that leaked future awards. See [`legacy/README.md`](legacy/README.md).

## Results

| Measure | Value [95% CI] |
|---|---|
| French test lots, full catalogue of 15,340 firms | 5,247 |
| Awarded firms found in the top 200 | 60.4% |
| LambdaMART NDCG@10, no gate | 0.240 [0.218, 0.264] |
| Strict gate NDCG@10 | 0.217 [0.195, 0.243] |
| Gate with lazy review NDCG@10 (simulated; checked firms assumed to pass) | 0.240 [0.218, 0.264] |
| Simulated checks per lot: lazy / all unresolved firms | 1.84 / 47.1 |
| Checks per lot when half of checked firms fail: lazy / top 20 once | 2.11 / 3.91 |
| Lots where checking the top 10 once gives a wrong list, half failing | 11.9% |
| Retrieved winners under 3 years old in the top 10: no gate / strict gate / review with register answers | 66% / 5% / 42% |
| Top-5 firms that do the kind of work asked for, 200 lots, **labels by an AI model** (actual winners in those places: 6%) | 48% [44%, 53%] |
| Text models alone, NDCG@10: TF-IDF / BM25 / trained dense retriever / CamemBERT (not tuned) | 0.157 / 0.153 / 0.146 / 0.062 |
| LambdaMART with features from the three newer text models, NDCG@10 | 0.260 [0.239, 0.281] |
| The same with older award notices as well, NDCG@10 (best result) | 0.316 [0.293, 0.339] |
| Firms without an earlier award: share of awards / of top-10 places without a gate, with the strict gate, with review and register answers | 52% / 31%, 25%, 29% |
| Combining LambdaMART with the neural model, change in NDCG@10 | +0.003 [−0.002, 0.008] |
| Adding ten years of older award notices (FOPPA, 2010 to 2020), NDCG@10 | 0.298 [0.275, 0.322] |
| Closed firms among cleared pairs, checked against the business register: without / with manpower evidence | 0.22% / 0.02% |
| Review with answers from the register: checks per lot, NDCG@10 | 1.97, 0.236 [0.212, 0.261] |
| Spanish test calls, LambdaMART NDCG@10 | 0.332 [0.319, 0.344] |

**Not measured:** how often the gate would clear a firm that is debarred, insolvent, or behind on tax. Neither TenderKG nor the register check covers these. `annotation_kit.py` prepares a review by people, which has not been run. No human labels exist for this study.

## Reproduce

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-frontiers.txt
python -m src.frontiers.run_all                    # about 5 hours on 2 cores
python -m pytest tests -q
python tests/recompute_check.py                    # recomputes headline numbers with separate code
```

The CamemBERT vectors for the step `text_models` are stored in `data/frontiers/camembert.npz`. To make them anew, follow the first lines of `src/frontiers/embed_text.py`, which needs an environment of its own.

## Layout

| Path | Content |
|---|---|
| `src/frontiers/` | The pipeline: tables, ledger and retrieval, gate and lazy review, experiments, robustness checks, newer text models, checking order and visibility of firms, figures |
| `experiments/frontiers/` | Result files behind every table and figure |
| `data/frontiers/activity_labels/` | Rules, two blinded sheets, key, and two label files for 3,580 pairs, written by an AI model (Claude). People can fill the same sheets |
| `data/frontiers/foppa_history.parquet` | Older award counts per firm, product code, department, and year, derived from FOPPA |
| `data/frontiers/camembert.npz` | Vectors of lot and firm texts from CamemBERT (weights from spaCy's `fr_dep_news_trf` 3.8.0) |
| `data/frontiers/registry.jsonl` | Answers of the French business register, read on 30 December 2026. No names |
| `tests/` | Unit tests, a leakage test, and the separate recomputation |
| `deliverables/split_manifest.csv` | Tender-level date split |
| `legacy/` | Withdrawn first version |

## Licenses

Code: MIT. TenderKG: CC BY 4.0. FOPPA 1.1.3 (Potin et al., 2023, https://doi.org/10.5281/zenodo.10879932): CC BY 4.0. Business register answers (Annuaire des Entreprises, INSEE Sirene): Licence Ouverte 2.0. Spanish gazette notices: CC0 1.0. Latvian validation data (not used in the study): CC BY-NC-SA 4.0.
