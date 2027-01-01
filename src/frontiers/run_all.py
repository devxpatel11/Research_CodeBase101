"""Reproduce every number and figure: python -m src.frontiers.run_all   (about 5 hours on 2 cores, 8 GB RAM)

The CamemBERT vectors that text_models reads are stored in data/frontiers/camembert.npz. embed_text.py makes them anew in an environment
of its own. Without that file the step is skipped and the stored text_models.json stays as it is.
"""
import subprocess
import sys
from .config import OUT_DATA

for m in ("tables", "build_pools", "experiments", "gate_experiments", "leakage_audit", "boe", "robustness", "activity_labels score", "external_history run", "registry_check score", "text_models", "text_models ablation", "objections", "figures"):
    if m.startswith("text_models") and not (OUT_DATA / "camembert.npz").exists():
        print("== text_models skipped: run embed_text.py first", flush=True)
        continue
    print("==", m, flush=True)
    a = m.split()
    subprocess.run([sys.executable, "-m", f"src.frontiers.{a[0]}", *a[1:]], check=True)
