# Withdrawn first version

These files produced the version submitted to IEEE Access (Access-2026-55317, rejected 28 December 2026). They are kept as a record. **Do not cite their results.**

| Problem | Where |
|---|---|
| The repository holds no human-adjudicated benchmark. The "ground truth" was copied from the gate's own output, so 0% false clearance and 100% detection were true by definition. | `evaluation/run_experiments.py`, section 9 |
| The 14.85% false clearance rate was typed in as a constant. The 28.6% review rate in the paper does not match the computed 28.11%. | same file; `evaluation/generate_figures.py` |
| Debarment was a random 1.5% draw that depended on Python's per-process hash seed, so gated results changed between runs. | section 4 |
| CPV fields held graph node ids, all starting with "32", so category features did not describe categories. | `preprocessing/build_ranking_dataset.py` |
| Winners entered the history at publication, 123 days before the award on average, and lot by lot within a tender. | same file |
| Candidate pools were random samples plus the winners. Retrieval recall of 0.38% measured the sampling, not a retriever. | same file |
| "Pairwise RankNet" was pointwise logistic regression. | section 3 |
| "Unseen buyers" were defined by the first four characters of the tender id, not by buyer. | section 7 |
| The RCI was built from award count and text similarity, not from compliance evidence. | section 4 |
| 136 company identifiers were rejected as invalid. They had only lost leading zeros. | section 4 |
