"""Reproduce every number and figure: python -m src.frontiers.run_all   (about 75 min on 2 cores, 8 GB RAM)"""
import subprocess
import sys

for m in ("tables", "build_pools", "experiments", "gate_experiments", "leakage_audit", "boe", "robustness", "figures"):
    print("==", m, flush=True)
    subprocess.run([sys.executable, "-m", f"src.frontiers.{m}"], check=True)
