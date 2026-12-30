"""Reproduce every number and figure: python -m src.frontiers.run_all   (about 2 hours on 2 cores, 8 GB RAM)"""
import subprocess
import sys

for m in ("tables", "build_pools", "experiments", "gate_experiments", "leakage_audit", "boe", "robustness", "activity_labels score", "external_history run", "registry_check score", "figures"):
    print("==", m, flush=True)
    a = m.split()
    subprocess.run([sys.executable, "-m", f"src.frontiers.{a[0]}", *a[1:]], check=True)
