"""Embed lot and firm texts with a pretrained French transformer (CamemBERT, Martin et al., 2020).

The weights come from spaCy's fr_dep_news_trf 3.8.0 package on GitHub, whose encoder was tuned further for parsing. Mean of the
last layer, no tuning on our data. Runs in an environment of its own, because spaCy 3.8 needs an older PyTorch:
  pip install spacy==3.8.21 spacy-curated-transformers torch==2.6.0 pandas pyarrow scikit-learn \\
      https://github.com/explosion/spacy-models/releases/download/fr_dep_news_trf-3.8.0/fr_dep_news_trf-3.8.0-py3-none-any.whl
  python src/frontiers/embed_text.py data/frontiers        # writes camembert.npz (128 dimensions, about 50 minutes on 2 cores)
The reduction to 128 dimensions is a whitened PCA fitted on training lots only.
"""
import sys
import time
from pathlib import Path
import numpy as np
import pandas as pd


def texts(data):
    t = pd.read_parquet(data / "tenders.parquet"); L = pd.read_parquet(data / "lots.parquet").merge(t[["tender_id", "tender_title", "split"]], on="tender_id")
    cut = lambda s: " ".join(str(s).split())
    q = (L.cpv_label.fillna("") + ". " + L.tender_title.fillna("") + ". " + L.title.fillna("") + ". " + L.desc.fillna("")).map(cut).str[:256]
    c = pd.read_parquet(data / "companies.parquet"); f = (c.label.fillna("") + ". " + c.naf_label.fillna("")).map(cut)
    return L.lot_id.to_numpy(str), q.to_numpy(str), (L.split == "train").to_numpy(), c.company_id.to_numpy(str), f.to_numpy(str)


def main(data):
    import spacy
    lid, q, train, cid, f = texts(data); nlp = spacy.load("fr_dep_news_trf"); p = nlp.get_pipe("transformer")
    u, inv = np.unique(np.r_[q, f], return_inverse=True); o = np.argsort([len(x) for x in u]); Z = np.zeros((len(u), 768), np.float32); t0 = time.time()
    for i in range(0, len(o), 512):
        b = o[i:i + 512]
        for j, d in zip(b, p.pipe((nlp.make_doc(str(x) if x.strip(" .") else "vide") for x in u[b]), batch_size=32)):
            Z[j] = d._.trf_data.last_hidden_layer_state.dataXd.mean(0)
        print(i + len(b), len(o), round(time.time() - t0), flush=True)
    Q, F = Z[inv[:len(q)]], Z[inv[len(q):]]
    m = Q[train].mean(0); U, s, V = np.linalg.svd(Q[train] - m, full_matrices=False); P = V[:128].T / s[:128] * np.sqrt(train.sum())
    np.savez_compressed(data / "camembert.npz", lot_id=lid, lots=((Q - m) @ P).astype(np.float16), company_id=cid, firms=((F - F.mean(0)) @ P).astype(np.float16))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
