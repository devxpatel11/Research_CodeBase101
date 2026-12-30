"""Paths and frozen settings for the Frontiers revision."""
from pathlib import Path

RAW_TKG = Path("data/raw/tenderkg")
RAW_BOE = Path("data/raw/boe/licitaciones_contrataciones_BOE_2014_2024.csv")
OUT_DATA = Path("data/frontiers")
OUT_RES = Path("experiments/frontiers")
FIGS = Path("figures/frontiers")

SEEDS = [11, 23, 42, 77, 101]
N_BOOT = 2000
TOPK_RETRIEVE = 200          # operational pool size passed to the ranker
BURN_IN_DAYS = 180          # training queries start once the ledger holds some awards
