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
| Top-5 firms that do the kind of work asked for, 60 lots, **labels by an AI model** (actual winners in those places: 8%) | 53% [44%, 62%] |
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
python -m src.frontiers.run_all                    # about 2 hours on 2 cores
python -m pytest tests -q
python tests/recompute_check.py                    # recomputes headline numbers with separate code
```

## Layout

| Path | Content |
|---|---|
| `src/frontiers/` | The pipeline: tables, ledger and retrieval, gate and lazy review, experiments, robustness checks, figures |
| `experiments/frontiers/` | Result files behind every table and figure |
| `data/frontiers/activity_labels/` | Rules, blinded sheet, key, and two label files written by an AI model (Claude). People can fill the same sheet |
| `data/frontiers/foppa_history.parquet` | Older award counts per firm, product code, department, and year, derived from FOPPA |
| `data/frontiers/registry.jsonl` | Answers of the French business register, read on 30 December 2026. No names |
| `tests/` | Unit tests, a leakage test, and the separate recomputation |
| `deliverables/split_manifest.csv` | Tender-level date split |
| `legacy/` | Withdrawn first version |

## Licenses

Code: MIT. TenderKG: CC BY 4.0. FOPPA 1.1.3 (Potin et al., 2023, https://doi.org/10.5281/zenodo.10879932): CC BY 4.0. Business register answers (Annuaire des Entreprises, INSEE Sirene): Licence Ouverte 2.0. Spanish gazette notices: CC0 1.0. Latvian validation data (not used in the study): CC BY-NC-SA 4.0.
