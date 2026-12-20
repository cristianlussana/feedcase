"""Monitor figures (matplotlib, PNG). Every function gets tables, draws one figure
and writes it atomically (staging file, then rename into the output folder)."""

from __future__ import annotations

import os
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

# palette (validated categorical slots and status colours of the dataviz reference)
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"]
GOOD, WARN, SERIOUS, CRIT = "#0aac23", "#fbb315", "#f18a59", "#dc3c3d"
INK, INK2, GRID, NEUTRAL = "#191919", "#666666", "#e6e6e6", "#efefef"
MISSING = "#3a3a3a"
PROVIDER_COLOR = {"frost": SERIES[0], "fmi": SERIES[1], "smhi": SERIES[2], "dmi": SERIES[3]}
V3, V2 = SERIES[0], SERIES[1]
# ratio to the 30-day median: red (0) -> neutral (1) -> blue (>1)
RATIO_CMAP = LinearSegmentedColormap.from_list(
    "ratio", [(0.0, CRIT), (0.35, SERIOUS), (0.6, WARN), (0.78, NEUTRAL), (0.88, NEUTRAL), (1.0, "#519ced")])
RATIO_CMAP = RATIO_CMAP.with_extremes(bad=MISSING)
FRAC_CMAP = LinearSegmentedColormap.from_list("frac", ["#cce3fd", "#519ced", "#1757ac", "#0e3d7e"])
DPI = 110


def style() -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 11,
        "axes.titleweight": "bold", "axes.titlelocation": "left",
        "axes.edgecolor": "#cccccc", "axes.labelcolor": INK2, "axes.grid": True,
        "grid.color": GRID, "grid.linewidth": 0.7, "xtick.color": INK2, "ytick.color": INK2,
        "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
        "lines.linewidth": 1.6, "figure.facecolor": "white", "axes.facecolor": "white",
        "text.color": INK,
    })


def save(fig, staging: Path, out: Path, name: str) -> Path:
    staging.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    tmp = staging / (name + ".part.png")
    fig.savefig(tmp, dpi=DPI, bbox_inches="tight")
    plt.close(fig)
    final = out / name
    os.replace(tmp, final)
    return final


def _time_axis(ax, days: float) -> None:
    step = 1 if days <= 10 else 2 if days <= 20 else 7
    ax.xaxis.set_major_locator(mdates.DayLocator(interval=step))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))


def _empty(ax, text="no data") -> None:
    ax.text(0.5, 0.5, text, ha="center", va="center", color=INK2, transform=ax.transAxes)
    ax.set_xticks([]); ax.set_yticks([])


# ------------------------------------------------------------------ B heatmaps
def heatmap(df: pd.DataFrame, rows: list[str], tcol: str, rowcol: str, title: str,
            staging: Path, out: Path, name: str, hourly: bool) -> Path:
    """Rows = elements, columns = hours/days; colour = n_v3 / 30-day median.
    Dark cell = no file."""
    style()
    times = sorted(df[tcol].unique())
    fig, ax = plt.subplots(figsize=(13, 0.38 * max(len(rows), 3) + 1.6))
    if not times or df.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    piv = df.pivot_table(index=rowcol, columns=tcol, values="ratio", aggfunc="first", dropna=False)
    piv = piv.reindex(index=rows, columns=times)
    m = np.ma.masked_invalid(piv.to_numpy(dtype=float))
    x = mdates.date2num(pd.to_datetime(times))
    step = (x[1] - x[0]) if len(x) > 1 else 1.0
    edges = np.append(x - step / 2, x[-1] + step / 2)
    im = ax.pcolormesh(edges, np.arange(len(rows) + 1), m, cmap=RATIO_CMAP, vmin=0, vmax=1.3,
                       shading="flat", edgecolors="white", linewidth=0.3 if len(x) < 100 else 0)
    ax.set_yticks(np.arange(len(rows)) + 0.5, rows)
    ax.invert_yaxis()
    ax.grid(False)
    ax.xaxis_date()
    _time_axis(ax, (x[-1] - x[0]))
    ax.set_xlim(edges[0], edges[-1])
    ax.set_title(title)
    # latest count of each row (newest file that exists) at the right
    last = (df[df["n_v3"].notna()].sort_values(tcol).groupby(rowcol)["n_v3"].last().reindex(rows))
    for i, v in enumerate(last):
        ax.text(1.005, 1 - (i + 0.5) / len(rows), "–" if pd.isna(v) else f"{int(v)}",
                transform=ax.transAxes, va="center", fontsize=9, color=INK)
    ax.text(1.005, 1.02, "newest", transform=ax.transAxes, fontsize=8, color=INK2)
    cb = fig.colorbar(im, ax=ax, pad=0.06, fraction=0.025, extend="max")
    cb.set_label("stations / 30-day median" + (" (same hour)" if hourly else ""), color=INK2)
    cb.outline.set_visible(False)
    ax.text(0, -0.18 if len(rows) > 6 else -0.3, "dark cell = no file", transform=ax.transAxes,
            fontsize=8, color=INK2)
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ C v3 vs v2
def v3_v2_lines(df: pd.DataFrame, series: list[tuple[str, str, str]], tcol: str, title: str,
                staging: Path, out: Path, name: str, extra: dict | None = None) -> Path:
    """Small multiples: stations in CASE v3 and CASE v2 per file over time.
    series: (provider, element, window) triples; window '' for hourly."""
    style()
    n = len(series)
    ncol = 3
    nrow = int(np.ceil(n / ncol))
    fig, axes = plt.subplots(nrow, ncol, figsize=(13, 2.6 * nrow), sharex=True, squeeze=False)
    for ax, (prov, el, w) in zip(axes.flat, series):
        sel = (df["provider"] == prov) & (df["element"] == el)
        if "window" in df:
            sel &= df["window"] == w
        d = df[sel].sort_values(tcol)
        label = f"{prov} {el}{' ' + w if w else ''}"
        if d.empty or d["n_v3"].isna().all() and d["n_v2"].isna().all():
            ax.set_title(label); _empty(ax); continue
        ax.plot(d[tcol], d["n_v3"].astype(float), color=V3, label="CASE v3")
        if d["n_v2"].notna().any():
            ax.plot(d[tcol], d["n_v2"].astype(float), color=V2, label="CASE v2")
        ax.set_title(label)
        ax.set_ylim(bottom=0)
    for ax in list(axes.flat)[n:]:
        ax.set_visible(False)
    for ax in axes[-1]:
        _time_axis(ax, 30)
        for lab in ax.get_xticklabels():
            lab.set_rotation(0)
    h, lab = axes.flat[0].get_legend_handles_labels()
    fig.legend(h, lab, loc="upper right", ncol=2)
    fig.suptitle(title, x=0.01, ha="left", fontweight="bold")
    fig.supylabel("stations per file", color=INK2)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    return save(fig, staging, out, name)


def compare_history(cmp: pd.DataFrame, series: list[tuple[str, str, str]], staging: Path,
                    out: Path, name: str) -> Path:
    """Nightly CASE v2 comparison: unknown missing, val_diff and only_v3 per day."""
    style()
    metrics = [("unknown", "missing in CASE v3, reason unknown"),
               ("val_diff", "value differences"), ("only_v3", "stations only in CASE v3")]
    fig, axes = plt.subplots(1, 3, figsize=(13, 3.6), sharex=True)
    if cmp.empty:
        for ax in axes:
            _empty(ax)
        return save(fig, staging, out, name)
    for ax, (col, ttl) in zip(axes, metrics):
        for i, (prov, kind, el) in enumerate(series):
            d = cmp[(cmp["prov"] == prov) & (cmp["kind"] == kind) & (cmp["el"] == el)].sort_values("date")
            if not d.empty:
                ax.plot(d["date"], d[col], marker="o", ms=4, color=SERIES[i % len(SERIES)],
                        label=f"{prov} {kind} {el}")
        ax.set_title(ttl)
        ax.set_ylim(bottom=0)
        _time_axis(ax, 60)
    h, lab = axes[0].get_legend_handles_labels()
    fig.legend(h, lab, loc="lower center", ncol=min(len(lab), 7), bbox_to_anchor=(0.5, -0.08))
    fig.suptitle("Nightly CASE v2 comparison (per compared day)", x=0.01, ha="left", fontweight="bold")
    fig.tight_layout(rect=(0, 0.03, 1, 0.95))
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ D jobs
def jobs_figure(jobs: pd.DataFrame, expected: int, staging: Path, out: Path, name: str) -> Path:
    style()
    fig, axes = plt.subplots(3, 1, figsize=(13, 9), sharex=True,
                             gridspec_kw={"height_ratios": [2, 1, 1]})
    if jobs.empty:
        for ax in axes:
            _empty(ax)
        return save(fig, staging, out, name)
    per_job = jobs.drop_duplicates(["start", "cycle"])
    ax = axes[0]
    cycles = ["hourly", "catchup", "daily", "dailylate", "monthly"]
    for i, c in enumerate(cycles):
        d = per_job[per_job["cycle"] == c]
        if d.empty:
            continue
        okd = d[d["rc"] == 0]
        ax.scatter(okd["start"], okd["secs"] / 60, s=10, color=SERIES[i], label=c, zorder=2)
    bad = per_job[per_job["rc"] != 0]
    if not bad.empty:
        ax.scatter(bad["start"], bad["secs"] / 60, s=40, marker="x", color=CRIT, lw=2,
                   label="rc ≠ 0", zorder=3)
    ax.set_yscale("log")
    ax.set_ylabel("minutes")
    ax.set_title("Job duration per cycle")
    ax.legend(loc="upper left", ncol=6)

    ax = axes[1]
    day = per_job["start"].dt.floor("D")
    cnt = per_job.groupby(day).size()
    ax.bar(cnt.index, cnt.values, width=0.7, color=SERIES[0])
    ax.axhline(expected, color=INK2, lw=1, ls="--")
    ax.text(cnt.index[0], expected, f" expected {expected}", va="bottom", color=INK2, fontsize=8)
    ax.set_title("Jobs per day (summary lines)")

    ax = axes[2]
    jd = jobs[jobs["provider"] != ""].copy()
    jd["day"] = jd["start"].dt.floor("D")
    provs = list(dict.fromkeys(jd["provider"]))
    width = 0.8 / max(len(provs), 1)
    for i, p in enumerate(provs):
        g = jd[jd["provider"] == p].groupby("day").agg(retry=("retry", "sum"),
                                                     fail=("ok", lambda s: int((~s).sum())))
        x = mdates.date2num(g.index) - 0.4 + width * (i + 0.5)
        ax.bar(x, g["retry"], width=width, color=PROVIDER_COLOR.get(p, SERIES[i]), label=f"{p} retries")
        f = g[g["fail"] > 0]
        if not f.empty:
            ax.scatter(mdates.date2num(f.index) - 0.4 + width * (i + 0.5), f["fail"], marker="x",
                       color=CRIT, s=40, lw=2, zorder=3)
    ax.set_title("Retries per provider and day (× = failed steps)")
    ax.legend(loc="upper left", ncol=len(provs))
    _time_axis(ax, 14)
    fig.tight_layout()
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ E freshness
def freshness_figure(fresh: pd.DataFrame, element: str, staging: Path, out: Path, name: str) -> Path:
    style()
    fig, ax = plt.subplots(figsize=(13, 3.4))
    d = fresh[fresh["element"] == element]
    if d.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    for p, g in d.groupby("provider"):
        g = g.sort_values("run")
        ax.plot(g["run"], g["lag_h"], marker="o", ms=3, color=PROVIDER_COLOR.get(p, INK2), label=p)
    ax.set_ylim(bottom=0)
    ax.set_ylabel("hours")
    ax.set_title(f"Age of the newest {element} hourly file at each monitor run (observation hour)")
    ax.legend(loc="upper left", ncol=4)
    _time_axis(ax, 14)
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ F maps
def _map_axes(ax, lon, lat) -> None:
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    if lat.size:
        ax.set_aspect(1 / np.cos(np.deg2rad(np.nanmean(lat))))
    ax.set_xlim(3, 33); ax.set_ylim(54, 72)
    ax.set_xlabel("lon"); ax.set_ylabel("lat")


def map_coverage(v3: pd.DataFrame, v2: pd.DataFrame | None, title: str, staging: Path,
                 out: Path, name: str) -> Path:
    """Stations in both systems, only CASE v3, only CASE v2 (one file / time)."""
    style()
    fig, ax = plt.subplots(figsize=(7.5, 8.5))
    ids3 = set(v3["sourceId"])
    ids2 = set(v2["sourceId"]) if v2 is not None else set()
    allst = pd.concat([v3, v2] if v2 is not None else [v3]).drop_duplicates("sourceId")
    cats = [("in both", ids3 & ids2, SERIES[0]), ("only CASE v3", ids3 - ids2, SERIES[1]),
            ("only CASE v2", ids2 - ids3, CRIT)]
    for lab, ids, col in cats:
        d = allst[allst["sourceId"].isin(ids)]
        if len(d):
            ax.scatter(d["lon"], d["lat"], s=12 if lab != "only CASE v2" else 22, color=col,
                       edgecolor="white", linewidth=0.4, label=f"{lab} ({len(d)})",
                       marker="o" if lab != "only CASE v2" else "X", zorder=3 if "v2" in lab else 2)
    _map_axes(ax, allst["lon"], allst["lat"])
    ax.set_title(title)
    ax.legend(loc="lower right")
    return save(fig, staging, out, name)


def map_values(df: pd.DataFrame, title: str, unit: str, staging: Path, out: Path, name: str,
               cmap="RdBu_r", vmin=None, vmax=None, center=None) -> Path:
    style()
    fig, ax = plt.subplots(figsize=(7.5, 8.5))
    d = df[df["value"].notna()]
    na = df[df["value"].isna()]
    if d.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    v = d["value"].astype(float)
    if center is not None:
        r = max(abs(v.quantile(0.02) - center), abs(v.quantile(0.98) - center), 1)
        vmin, vmax = center - r, center + r
    sc = ax.scatter(d["lon"], d["lat"], c=v, s=16, cmap=cmap, vmin=vmin, vmax=vmax,
                    edgecolor=INK2, linewidth=0.2)
    if len(na):
        ax.scatter(na["lon"], na["lat"], s=10, facecolor="none", edgecolor=INK2, linewidth=0.6,
                   label=f"NA ({len(na)})")
        ax.legend(loc="lower right")
    cb = fig.colorbar(sc, ax=ax, shrink=0.6, pad=0.02)
    cb.set_label(unit, color=INK2); cb.outline.set_visible(False)
    _map_axes(ax, d["lon"], d["lat"])
    ax.set_title(title)
    return save(fig, staging, out, name)


def map_availability(av: pd.DataFrame, title: str, staging: Path, out: Path, name: str) -> Path:
    style()
    fig, ax = plt.subplots(figsize=(7.5, 8.5))
    if av.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    av = av.sort_values("frac", ascending=False)  # low availability drawn on top
    low = av[av["frac"] < 0.5]
    sc = ax.scatter(av["lon"], av["lat"], c=av["frac"] * 100, s=14, cmap=FRAC_CMAP, vmin=0,
                    vmax=100, edgecolor="white", linewidth=0.3)
    if len(low):
        ax.scatter(low["lon"], low["lat"], s=30, facecolor="none", edgecolor=CRIT, linewidth=1.0,
                   label=f"< 50 % ({len(low)})")
        ax.legend(loc="lower right")
    cb = fig.colorbar(sc, ax=ax, shrink=0.6, pad=0.02)
    cb.set_label("% of hours with a value", color=INK2); cb.outline.set_visible(False)
    _map_axes(ax, av["lon"], av["lat"])
    ax.set_title(title)
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ A status tiles
def status_figure(status: list[dict], staging: Path, out: Path, name: str) -> Path:
    style()
    n = max(len(status), 1)
    fig, axes = plt.subplots(1, n, figsize=(3.2 * n, 2.2), squeeze=False)
    colors = {"ok": GOOD, "warning": WARN, "critical": CRIT}
    icons = {"ok": "✓", "warning": "!", "critical": "✗"}
    for ax, s in zip(axes.flat, status):
        ax.axis("off")
        ax.add_patch(plt.Rectangle((0, 0), 1, 1, transform=ax.transAxes, color=colors[s["level"]],
                                   alpha=0.18, lw=0))
        ax.add_patch(plt.Rectangle((0, 0), 0.03, 1, transform=ax.transAxes, color=colors[s["level"]], lw=0))
        ax.text(0.08, 0.82, f"{icons[s['level']]} {s['provider']}", fontsize=13, fontweight="bold",
                transform=ax.transAxes)
        ax.text(0.08, 0.62, s["level"], fontsize=10, color=INK2, transform=ax.transAxes)
        ax.text(0.08, 0.1, "\n".join((s["reasons"][:2] + s["lines"])[:5]), fontsize=8.5, transform=ax.transAxes,
                va="bottom")
    return save(fig, staging, out, name)
