"""Draws every manuscript figure from experiments/frontiers/*.json. No number is typed in."""
import json
from PIL import Image
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
import numpy as np
import pandas as pd
from .config import OUT_RES, FIGS
from .metrics import boot_weights, ci

BLUE, ORANGE, GREEN, GREY, DARK, PURPLE = "#0B5FA5", "#C8500A", "#1B7F5C", "#7A7A7A", "#222222", "#7B4FA3"
W2 = 7.09
J = lambda n: json.load(open(OUT_RES / f"{n}.json"))


def style():
    plt.rcParams.update({"font.family": "sans-serif", "font.sans-serif": ["Arial", "Liberation Sans", "DejaVu Sans"], "font.size": 9,
                         "axes.labelsize": 9, "axes.titlesize": 9, "xtick.labelsize": 8, "ytick.labelsize": 8, "legend.fontsize": 8,
                         "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False, "lines.linewidth": 2,
                         "axes.titlelocation": "left", "savefig.dpi": 300, "pdf.fonttype": 42})


def letter(ax, s, dx=-0.02, dy=1.04):
    ax.text(dx, dy, f"({s.upper()})", transform=ax.transAxes, fontweight="bold", fontsize=10, ha="right", va="bottom")


def err(v):
    return np.array([[x["mean"] - x["lo"] for x in v], [x["hi"] - x["mean"] for x in v]])


def fig1():
    fig, ax = plt.subplots(figsize=(W2, 3.35)); ax.set(xlim=(0, 100), ylim=(0, 48)); ax.axis("off")
    def box(x, y, w, h, title, body, c):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.2,rounding_size=1.2", fc="white", ec=c, lw=1.8))
        ax.text(x + w / 2, y + h - 1.6, title, ha="center", va="top", fontsize=9, fontweight="bold", color=c)
        ax.text(x + w / 2, y + h - 5.6, body, ha="center", va="top", fontsize=8, color=DARK, linespacing=1.25)
    def arr(a, b, c=DARK, ls="-"):
        ax.annotate("", b, a, arrowprops=dict(arrowstyle="-|>", color=c, lw=1.5, ls=ls, shrinkA=0, shrinkB=0))
    box(1, 28, 17, 19, "Evidence at t", "awards dated\nbefore t; register\nentry of each firm;\nlot text, CPV,\nplace, buyer", GREY)
    box(24, 28, 19, 19, "Retrieval", "four channels over\nthe full catalogue,\nrank fusion,\ntop 200 firms", BLUE)
    box(49, 28, 19, 19, "Relevance", "LambdaMART\nscores the pool;\nnever sees gate\nevidence", BLUE)
    box(74, 28, 25, 19, "Eligibility gate", "identity, existence,\nmanpower predicates:\nPASS, UNKNOWN\nor FAIL", ORANGE)
    box(1, 2, 28, 17, "Shortlist of k firms", "every firm cleared on file\nor cleared by a reviewer", GREEN)
    box(37, 2, 31, 17, "Lazy review", "a reviewer checks a firm only\nif its upper bound can still\nenter the top k", PURPLE)
    box(77, 2, 22, 17, "Rejected", "a mandatory\npredicate failed;\nreason is logged", GREY)
    arr((18.6, 37.5), (23.5, 37.5)); arr((43.6, 37.5), (48.5, 37.5)); arr((68.6, 37.5), (73.5, 37.5))
    arr((92, 27.5), (92, 19.6), GREY)
    for x0, y0, x1, c, lab in ((77, 25.6, 15, GREEN, "PASS"), (84, 22.4, 52, PURPLE, "UNKNOWN")):
        ax.plot([x0, x0, x1], [27.6, y0, y0], color=c, lw=1.5, solid_joinstyle="miter"); arr((x1, y0 + .05), (x1, 19.6), c)
        ax.text(x1 + 1.5, y0 - .5, lab, fontsize=8, color=c, ha="left", va="top")
    ax.text(91.2, 22.4, "FAIL", fontsize=8, color="#5A5A5A", ha="right")
    arr((36.5, 10.5), (29.7, 10.5), PURPLE)
    return fig


def fig2():
    fig, ax = plt.subplots(1, 2, figsize=(W2, 3.1), layout="constrained", sharey=True)
    ks = [10, 25, 50, 100, 200, 500, 1000]
    r = pd.read_parquet(OUT_RES / "retrieval_per_query.parquet"); r = r[r.split == "test"]
    c, W = boot_weights(r.tender.to_numpy(), 2000)
    f = [ci(r[f"fused@{k}"], c, W) for k in ks]
    ax[0].fill_between(ks, [x["lo"] for x in f], [x["hi"] for x in f], color=BLUE, alpha=.18, lw=0)
    ax[0].plot(ks, [x["mean"] for x in f], "-o", color=BLUE, ms=5, label="All four, fused")
    for n, lab, col, ls, mk in (("register", "Register match", ORANGE, "--", "s"), ("category", "Category history", GREEN, "-.", "^"),
                                ("similar", "Similar-lot text", PURPLE, ":", "D"), ("buyer", "Buyer history", GREY, (0, (6, 1)), "v")):
        ax[0].plot(ks, [r[f"{n}@{k}"].mean() for k in ks], ls=ls, marker=mk, color=col, ms=4, label=lab)
    ax[0].axvline(200, color=GREY, lw=1, ls=":"); ax[0].legend(loc="upper left")
    k2 = [100, 200, 500, 1000]
    b = pd.read_parquet(OUT_RES / "boe_retrieval_per_query.parquet"); b = b[b.split == "test"]
    for d, nm, col in ((r, "France", BLUE), (b, "Spain", ORANGE)):
        warm = d.n_win.sum() - d.cold.sum()
        ax[1].plot(k2, [d[f"n_hit_warm@{k}"].sum() / warm for k in k2], "-o", color=col, ms=5, label=f"{nm}, earlier award on file")
        ax[1].plot(k2, [d[f"n_hit_cold@{k}"].sum() / d.cold.sum() for k in k2], "--s", color=col, ms=5, mfc="white", label=f"{nm}, first-time winner")
    ax[1].legend(loc="upper left", bbox_to_anchor=(0, .74))
    for a, t in zip(ax, ("a", "b")):
        a.set_xscale("log"); a.set(xlabel="Pool size K (firms)", ylim=(0, 1)); letter(a, t)
    ax[0].set_xticks([10, 50, 200, 1000], ["10", "50", "200", "1000"]); ax[1].set_xticks(k2, map(str, k2)); ax[1].set_xlim(90, 1150)
    for a in ax: a.minorticks_off()
    ax[0].set_ylabel("Recall@K of awarded firms")
    return fig


def fig3():
    l, r = J("leakage"), J("ranking")["systems"]["LambdaMART"]
    rows = [("Winners revealed lot by lot,\nsibling lots included", l["sequential"]["ndcg"], ORANGE),
            ("Winners known from publication date", l["publication"]["ndcg"], ORANGE),
            ("Winners known from award date,\nsampled pool of about 38 firms", l["award"]["ndcg"], GREEN),
            ("Top 200 from full catalogue,\nmissed winners added back", r["oracle"]["ndcg"], BLUE),
            ("Top 200 from full catalogue,\nnothing added (operational)", r["operational"]["ndcg"], BLUE)]
    fig, ax = plt.subplots(figsize=(W2, 2.9), layout="constrained")
    y = np.arange(len(rows))[::-1]
    for yi, (n, v, c) in zip(y, rows):
        ax.barh(yi, v["mean"], color=c, height=.6, alpha=.9)
        ax.errorbar(v["mean"], yi, xerr=err([v]), color=DARK, capsize=3, lw=1.5)
        ax.text(v["hi"] + .015, yi, f"{v['mean']:.3f}", va="center", fontsize=9)
    ax.set_yticks(y, [x[0] for x in rows]); ax.set(xlabel="NDCG@10 on the same 5,247 test lots", xlim=(0, 1)); ax.tick_params(axis="y", length=0)
    return fig


def fig4():
    p, b, z = J("policies")["gB"], J("budget"), J("lazy_review")["gB|beta=0|pass=1"]
    fig, ax = plt.subplots(1, 2, figsize=(W2, 3.2), layout="constrained")
    s = [(float(n.split()[2]), v) for n, v in p.items() if n.startswith("Soft")]
    ax[0].plot([v["unk"] + v["fail"] for _, v in s], [v["ndcg"]["mean"] for _, v in s], "--o", color=GREY, ms=5, lw=1.5, label="Soft penalty, 0.1 to 8 SD")
    for n, lab, c, m in (("No gate", "No gate", ORANGE, "s"), ("Gate status as ranker feature", "Status as feature", PURPLE, "D"),
                         ("Post-filter of top 10", "Post-filter", GREY, "v"), ("Strict gate", "Strict gate", BLUE, "^")):
        ax[0].plot(p[n]["unk"] + p[n]["fail"], p[n]["ndcg"]["mean"], m, color=c, ms=8, label=lab, ls="none")
    ax[0].plot(0, z["ndcg"]["mean"], "*", color=GREEN, ms=14, label="Gate + lazy review", ls="none", clip_on=False, zorder=5)
    ax[0].set(xlabel="Uncleared firms shown in top 10 (mean per lot)", ylabel="NDCG@10", xlim=(-.08, 2.05), ylim=(.205, .2475)); ax[0].legend(loc="lower right")
    for n, c, m, ls, lab in (("model order", GREEN, "o", "-", "Relevance order"), ("retrieval order", BLUE, "s", "--", "Retrieval order"), ("random order", GREY, "^", ":", "Random order")):
        x = [int(k) for k in b[n]]; v = [q["recall"]["mean"] for q in b[n].values()]
        ax[1].plot(x, v, ls=ls, marker=m, color=c, ms=5, label=lab)
    ax[1].axhline(p["No gate"]["recall"]["mean"], color=ORANGE, lw=1.2, ls=(0, (6, 2))); ax[1].text(20, p["No gate"]["recall"]["mean"] + .0012, "No gate", color=ORANGE, fontsize=8, ha="right")
    ax[1].set(xlabel="Reviews per lot", ylabel="Recall@10", ylim=(.31, .377)); ax[1].legend(loc="lower right"); ax[1].set_xticks([0, 5, 10, 15, 20])
    letter(ax[0], "a", -.1); letter(ax[1], "b", -.1)
    return fig


def fig5():
    s, h = pd.DataFrame(J("simulation")), J("robust_review")["missing"]
    fig, ax = plt.subplots(1, 2, figsize=(W2, 3.1), layout="constrained")
    for n, c, lab in (("strict", BLUE, "UNKNOWN withheld"), ("relaxed", ORANGE, "UNKNOWN cleared")):
        for m, ls, mk in ((.1, ":", "^"), (.3, "--", "s"), (.5, "-", "o")):
            d = s[s.missing == m]
            ax[0].errorbar(100 * d.error, 100 * d[n], 100 * d[n + "_sd"], ls=ls, marker=mk, color=c, ms=4, lw=1.5, capsize=2, label=f"{lab}, {100*m:.0f}% missing")
    ax[0].set(xlabel="Wrong entries among recorded evidence (%)", ylabel="Ineligible firms in top 10 (%)", ylim=(-.1, 6.6)); ax[0].legend(loc="upper left", fontsize=8, labelspacing=.25)
    v = list(h.values()); x = [100 * r["unknown_share"] for r in v]
    for k, c, mk, ls, lab in (("lazy_ndcg", GREEN, "o", "-", "Gate with lazy review"), ("strict_ndcg", BLUE, "^", "--", "Strict gate")):
        ax[1].errorbar(x, [r[k]["mean"] for r in v], err([r[k] for r in v]), ls=ls, marker=mk, color=c, ms=5, capsize=3, lw=1.8, label=lab)
    for xi, r in zip(x, v):
        ax[1].text(xi, r["lazy_ndcg"]["hi"] + .006, f"{r['lazy']['mean']:.1f}", ha="center", fontsize=8, color=GREEN)
    ax[1].text(x[0] - 4, .292, "Checks per lot:", fontsize=8, color=GREEN)
    ax[1].set(xlabel="Pool firms with UNKNOWN status (%)", ylabel="NDCG@10", ylim=(0, .31), xlim=(17, 98)); ax[1].legend(loc="lower left")
    letter(ax[0], "a", -.1); letter(ax[1], "b", -.12)
    return fig


def fig6():
    e, r = J("equity"), J("robust_young")
    fig, ax = plt.subplots(1, 2, figsize=(W2, 3.7), layout="constrained", gridspec_kw=dict(width_ratios=[1.15, 1]))
    pos, y = [], 0
    for k in e:
        if k in ("age under 3 years", "1 award", "commercial company"): y -= .6
        pos.append(y); y -= 1
    for yi, k in zip(pos, e):
        v = e[k]; c = DARK if k.startswith("all") else BLUE if "age" in k else GREEN if "award" in k else ORANGE
        ax[0].errorbar(100 * v["unknown"], yi, xerr=[[100 * (v["unknown"] - v["lo"])], [100 * (v["hi"] - v["unknown"])]], fmt="o", color=c, ms=5, capsize=3, lw=1.5)
    ax[0].axvline(100 * e["all awarded firms"]["unknown"], color=GREY, lw=1, ls=":", zorder=0)
    ax[0].set_yticks(pos, [f"{k[0].upper() + k[1:]} ({e[k]['n']:,})" for k in e]); ax[0].set(xlabel="Firms with UNKNOWN manpower (%)", xlim=(0, 100)); ax[0].tick_params(axis="y", length=0)
    ks, w = ["under 3 years", "3 to 10 years", "over 10 years"], .26
    for j, (p, c, hatch, lab) in enumerate((("no gate", ORANGE, "", "No gate"), ("strict gate", BLUE, "//", "Strict gate"), ("lazy review", GREEN, "..", "Gate with lazy review"))):
        v = [r[k]["top10"][p] for k in ks]
        ax[1].bar(np.arange(3) + (j - 1) * w, [x["mean"] for x in v], w * .92, color=c, hatch=hatch, edgecolor="white", lw=.5, label=lab)
        ax[1].errorbar(np.arange(3) + (j - 1) * w, [x["mean"] for x in v], err(v), fmt="none", ecolor=DARK, capsize=3, lw=1.2)
    ax[1].set_xticks(range(3), [f"{k.capitalize()}\n(n = {r[k]['retrieved_winners']:,})" for k in ks]); ax[1].set(xlabel="Age of winning firm at the call", ylabel="Retrieved winners placed in top 10", ylim=(0, 1)); ax[1].legend(loc="upper center")
    letter(ax[0], "a", -.45, 1.02); letter(ax[1], "b", -.14, 1.02)
    return fig


def figS1():
    r = J("rci"); fig, ax = plt.subplots(figsize=(3.5, 2.8), layout="constrained")
    b = [float(k) for k in r["test"]]; v = list(r["test"].values())
    ax.errorbar(b, [x["diff"]["mean"] for x in v], err([x["diff"] for x in v]), fmt="-o", color=GREEN, ms=5, capsize=3, lw=1.8)
    ax.axhline(0, color=GREY, lw=1, ls=":"); ax.axvline(r["beta"], color=PURPLE, lw=1.2, ls="--"); ax.text(r["beta"] + .012, -.052, f"chosen on\nvalidation: {r['beta']:g}", color=PURPLE, fontsize=8)
    ax.set(xlabel="Weight β of documentation index", ylabel="Change in NDCG@10", ylim=(-.06, .006))
    return fig


ALL = dict(Figure1=fig1, Figure2=fig2, Figure3=fig3, Figure4=fig4, Figure5=fig5, Figure6=fig6, FigureS1=figS1)


def main():
    style(); FIGS.mkdir(parents=True, exist_ok=True)
    for n, f in ALL.items():
        g = f(); g.savefig(FIGS / f"{n}.png"); plt.close(g)
        im = Image.open(FIGS / f"{n}.png"); im.convert("RGB").save(FIGS / f"{n}.tif", compression="tiff_lzw", dpi=im.info["dpi"])  # journals ask for RGB without transparency


if __name__ == "__main__":
    main()
