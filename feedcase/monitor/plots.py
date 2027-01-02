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
PROVIDER_COLOR = {"frost": SERIES[0], "fmi": SERIES[1], "smhi": SERIES[2], "dmi": SERIES[3],
                  "lt": SERIES[4], "lv": SERIES[5], "ee": SERIES[6],
                  "italiameteo": SERIES[0], "dwd": SERIES[1], "mf": SERIES[3],
                  "imgw": SERIES[0],       # Poland: as Italy (far away on the map), own marker and hatch
                  "knmi": SERIES[5],       # Netherlands: as Latvia (far away on the map), own marker and hatch
                  "ukmo": SERIES[2], "ea": SERIES[2], "sepa": SERIES[2]}   # one colour per nation (UK);
                  # Europe section only: frost is never drawn there
# streams of one nation share the colour and differ by marker (figures with points) or hatch (bars)
PROVIDER_MARKER = {"ea": "s", "sepa": "^", "imgw": "D", "knmi": "v"}
PROVIDER_HATCH = {"ea": "////", "sepa": "....", "imgw": "xxxx", "knmi": "\\\\\\\\"}


def provider_style(p: str, i: int = 0) -> tuple[str, str, str]:
    """Colour, marker and hatch of a stream (i: its position, for a stream without a fixed colour)."""
    return PROVIDER_COLOR.get(p, SERIES[i % len(SERIES)]), PROVIDER_MARKER.get(p, "o"), PROVIDER_HATCH.get(p, "")


# fixed colour per cycle (the main and the Europe jobs figures never share a cycle, so the
# Europe cycles reuse the first slots; never more than the 7 validated colours)
CYCLE_COLOR = {"hourly": SERIES[0], "catchup": SERIES[1], "daily": SERIES[2], "dailylate": SERIES[3],
               "monthly": SERIES[4], "eu_hourly": SERIES[0], "eu_catchup": SERIES[1],
               "it_hourly": SERIES[2], "it_catchup": SERIES[3]}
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
    present = list(dict.fromkeys(per_job["cycle"])) if len(per_job) else []
    order = [c for c in CYCLE_COLOR if c in present] + sorted(c for c in present if c not in CYCLE_COLOR)
    for c in order:
        d = per_job[per_job["cycle"] == c]
        if d.empty:
            continue
        if c in CYCLE_COLOR:
            color, marker = CYCLE_COLOR[c], "o"
        else:                              # one country job "eu_<stream>": the stream's colour and marker
            color, marker, _ = provider_style(c[3:])
        okd = d[d["rc"] == 0]
        ax.scatter(okd["start"], okd["secs"] / 60, s=10, color=color, marker=marker, label=c, zorder=2)
    bad = per_job[per_job["rc"] != 0]
    if not bad.empty:
        ax.scatter(bad["start"], bad["secs"] / 60, s=40, marker="x", color=CRIT, lw=2,
                   label="rc ≠ 0", zorder=3)
    ax.set_yscale("log")
    ax.set_ylabel("minutes")
    ax.set_title("Job duration per cycle")
    ax.legend(loc="upper left", ncol=8)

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
        color, _, hatch = provider_style(p, i)
        ax.bar(x, g["retry"], width=width, color=color, hatch=hatch, edgecolor="white", linewidth=0,
               label=f"{p} retries")
        f = g[g["fail"] > 0]
        if not f.empty:
            ax.scatter(mdates.date2num(f.index) - 0.4 + width * (i + 0.5), f["fail"], marker="x",
                       color=CRIT, s=40, lw=2, zorder=3)
    ax.set_title("Retries per provider and day (× = failed steps)")
    ax.legend(loc="upper left", ncol=min(len(provs), 5))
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
        ax.plot(g["run"], g["lag_h"], marker=PROVIDER_MARKER.get(p, "o"), ms=3,
                color=PROVIDER_COLOR.get(p, INK2), label=p)
    ax.set_ylim(bottom=0)
    ax.set_ylabel("hours")
    ax.set_title(f"Age of the newest {element} hourly file at each monitor run (observation hour)")
    ax.legend(loc="upper left", ncol=4)
    _time_axis(ax, 14)
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ F maps
def _pc():
    import cartopy.crs as ccrs
    return ccrs.PlateCarree()


def _map_fig(geo, title, extent=None):
    fig = plt.figure(figsize=(8, 9.2))
    ax = geo.map_axes(fig, 1, 1, 1, **({"extent": extent} if extent else {}))
    ax.set_title(title)
    return fig, ax


def map_coverage(v3: pd.DataFrame, v2: pd.DataFrame | None, title: str, geo, staging: Path,
                 out: Path, name: str) -> Path:
    """Stations in both systems, only CASE v3, only CASE v2 (one file / time)."""
    style()
    fig, ax = _map_fig(geo, title)
    ids3 = set(v3["sourceId"])
    ids2 = set(v2["sourceId"]) if v2 is not None else set()
    allst = pd.concat([v3, v2] if v2 is not None else [v3]).drop_duplicates("sourceId")
    cats = [("in both", ids3 & ids2, SERIES[0], "o", 14, 2),
            ("only CASE v3", ids3 - ids2, SERIES[1], "o", 14, 3),
            ("only CASE v2", ids2 - ids3, CRIT, "X", 34, 4)]
    for lab, ids, col, mk, size, z in cats:
        d = allst[allst["sourceId"].isin(ids)]
        if len(d):
            ax.scatter(d["lon"], d["lat"], s=size, color=col, marker=mk, edgecolor="white",
                       linewidth=0.4, label=f"{lab} ({len(d)})", zorder=z, transform=_pc())
    ax.legend(loc="lower right", frameon=True, framealpha=0.9)
    return save(fig, staging, out, name)


def map_values(df: pd.DataFrame, title: str, unit: str, geo, staging: Path, out: Path, name: str,
               cmap="RdBu_r", vmin=None, vmax=None, center=None, size: float = 18, extent=None) -> Path:
    style()
    fig, ax = _map_fig(geo, title, extent)
    d = df[df["value"].notna()]
    na = df[df["value"].isna()]
    if d.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    v = d["value"].astype(float)
    if center is not None:
        r = max(abs(v.quantile(0.02) - center), abs(v.quantile(0.98) - center), 1)
        vmin, vmax = center - r, center + r
    order = np.argsort(v.to_numpy())
    sc = ax.scatter(d["lon"].to_numpy()[order], d["lat"].to_numpy()[order], c=v.to_numpy()[order],
                    s=size, cmap=cmap, vmin=vmin, vmax=vmax, edgecolor="#555555" if size > 6 else "none",
                    linewidth=0.25, zorder=3, transform=_pc(), rasterized=True)
    if len(na):
        ax.scatter(na["lon"], na["lat"], s=12, facecolor="none", edgecolor=INK2, linewidth=0.7,
                   label=f"NA ({len(na)})", zorder=3, transform=_pc())
        ax.legend(loc="lower right", frameon=True, framealpha=0.9)
    cb = fig.colorbar(sc, ax=ax, shrink=0.55, pad=0.03)
    cb.set_label(unit, color=INK2); cb.outline.set_visible(False)
    return save(fig, staging, out, name)


def map_availability(av: pd.DataFrame, title: str, geo, staging: Path, out: Path, name: str) -> Path:
    style()
    fig, ax = _map_fig(geo, title)
    if av.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    av = av.sort_values("frac", ascending=False)  # low availability drawn on top
    low = av[av["frac"] < 0.5]
    sc = ax.scatter(av["lon"], av["lat"], c=av["frac"] * 100, s=16, cmap=FRAC_CMAP, vmin=0,
                    vmax=100, edgecolor="white", linewidth=0.3, zorder=3, transform=_pc())
    if len(low):
        ax.scatter(low["lon"], low["lat"], s=40, facecolor="none", edgecolor=CRIT, linewidth=1.0,
                   label=f"< 50 % ({len(low)})", zorder=4, transform=_pc())
        ax.legend(loc="lower right", frameon=True, framealpha=0.9)
    cb = fig.colorbar(sc, ax=ax, shrink=0.55, pad=0.03)
    cb.set_label("% of hours with a value", color=INK2); cb.outline.set_visible(False)
    return save(fig, staging, out, name)


def map_fylke_density(counts: pd.DataFrame, geo, title: str, staging: Path, out: Path,
                      name: str) -> Path:
    """Fylker coloured by stations per 1000 km2 (counts: fylke, n)."""
    style()
    from cartopy.feature import ShapelyFeature
    fig = plt.figure(figsize=(8, 9.2))
    ax = geo.map_axes(fig, 1, 1, 1, extent=(4.0, 31.5, 57.7, 71.3))
    ax.set_title(title)
    if not geo.fylker:
        _empty(ax, "no fylke file")
        return save(fig, staging, out, name)
    n = counts.set_index("fylke")["n"]
    dens = {f.name: 1000 * n.get(f.name, 0) / f.area_km2 for f in geo.fylker}
    vmax = max(max(dens.values()), 1e-6)
    cmap = FRAC_CMAP
    for f in geo.fylker:
        col = cmap(dens[f.name] / vmax)
        ax.add_feature(ShapelyFeature([f.geom], _pc()), facecolor=col, edgecolor="white",
                       linewidth=0.6, zorder=2)
        pt = f.geom.representative_point()
        ax.text(pt.x, pt.y, f"{dens[f.name]:.1f}", transform=_pc(), ha="center", va="center",
                fontsize=8, color="white" if dens[f.name] / vmax > 0.45 else INK, zorder=3)
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=plt.Normalize(0, vmax))
    cb = fig.colorbar(sm, ax=ax, shrink=0.55, pad=0.03)
    cb.set_label("stations per 1000 km²", color=INK2); cb.outline.set_visible(False)
    return save(fig, staging, out, name)


def map_country_density(table: pd.DataFrame, shapes: dict, geo, title: str, extent, staging: Path,
                        out: Path, name: str) -> Path:
    """Countries coloured by stations per 1000 km2 (table: country, stations, area_km2, density,
    group = "europe" | "nordic"); the Nordic countries (for comparison) get a dashed outline."""
    style()
    from cartopy.feature import ShapelyFeature
    fig, ax = _map_fig(geo, title, extent)
    if table.empty or not shapes:
        _empty(ax, "no stations" if shapes else "no Natural Earth countries")
        return save(fig, staging, out, name)
    vmax = max(float(table["density"].max()), 1e-6)
    for r in table.itertuples(index=False):
        g = shapes.get(r.country)
        if g is None:
            continue
        nordic = r.group == "nordic"
        ax.add_feature(ShapelyFeature([g], _pc()), facecolor=FRAC_CMAP(r.density / vmax),
                       edgecolor=INK2 if nordic else "white", linewidth=0.9 if nordic else 0.6,
                       linestyle="--" if nordic else "-", alpha=0.75 if nordic else 1.0, zorder=2)
        pt = g.representative_point()
        ax.text(pt.x, pt.y, f"{r.density:.1f}", transform=_pc(), ha="center", va="center", fontsize=8,
                color="white" if r.density / vmax > 0.45 else INK, zorder=3)
    sm = plt.cm.ScalarMappable(cmap=FRAC_CMAP, norm=plt.Normalize(0, vmax))
    cb = fig.colorbar(sm, ax=ax, shrink=0.55, pad=0.03)
    cb.set_label("stations per 1000 km² (dashed: Nordic streams)", color=INK2)
    cb.outline.set_visible(False)
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ G elevation, fylker
def elevation_figure(panels: list[tuple[str, pd.DataFrame, pd.DataFrame | None]], land: pd.Series | None,
                     labels: list[str], title: str, staging: Path, out: Path, name: str) -> Path:
    """panels: (label, CASE v3 stations, CASE v2 stations) with column band.
    Left: stations per elevation band, CASE v3 vs CASE v2. Right: share of CASE v3 stations
    per band next to the share of land area (DEM)."""
    style()
    n = len(panels)
    fig, axes = plt.subplots(1, n + 1, figsize=(4.0 * (n + 1), 4.2))
    y = np.arange(len(labels))
    for ax, (lab, d3, d2) in zip(axes, panels):
        c3 = d3["band"].value_counts().reindex(labels, fill_value=0)
        h = 0.38
        ax.barh(y - h / 2, c3.values, height=h, color=V3, label=f"CASE v3 ({int(c3.sum())})")
        if d2 is not None and len(d2):
            c2 = d2["band"].value_counts().reindex(labels, fill_value=0)
            ax.barh(y + h / 2, c2.values, height=h, color=V2, label=f"CASE v2 ({int(c2.sum())})")
        for yy, v in zip(y, c3.values):
            ax.text(v, yy - h / 2, f" {v}", va="center", fontsize=8, color=INK)
        ax.set_yticks(y, labels)
        ax.invert_yaxis()
        ax.set_title(lab)
        ax.legend(loc="lower right", fontsize=8)
        ax.grid(axis="y", visible=False)
    ax = axes[-1]
    if land is not None and len(land):
        ax.barh(y, land.reindex(labels, fill_value=0).values * 100, height=0.75, color="#d9d9d9",
                label="land area (DEM)")
    marks = ["o", "s", "D", "^"]
    for i, (lab, d3, _) in enumerate(panels):
        sh = d3["band"].value_counts(normalize=True).reindex(labels, fill_value=0) * 100
        ax.plot(sh.values, y, marker=marks[i % 4], color=SERIES[[0, 2, 6, 4][i % 4]], lw=1.4,
                label=lab)
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xlabel("%")
    ax.set_title("share per band: stations vs land")
    ax.legend(loc="lower right", fontsize=8)
    ax.grid(axis="y", visible=False)
    axes[0].set_ylabel("elevation (m a.s.l.)")
    fig.suptitle(title, x=0.01, ha="left", fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    return save(fig, staging, out, name)


def fylke_figure(panels: list[tuple[str, pd.DataFrame, pd.DataFrame | None]], fylker: list[str],
                 title: str, staging: Path, out: Path, name: str) -> Path:
    """Stations per fylke (column fylke), CASE v3 vs CASE v2, one panel per element."""
    style()
    n = len(panels)
    fig, axes = plt.subplots(1, n, figsize=(4.4 * n, 0.36 * len(fylker) + 1.8), sharey=True)
    axes = np.atleast_1d(axes)
    y = np.arange(len(fylker))
    h = 0.38
    for ax, (lab, d3, d2) in zip(axes, panels):
        c3 = d3["fylke"].value_counts().reindex(fylker, fill_value=0)
        ax.barh(y - h / 2, c3.values, height=h, color=V3, label=f"CASE v3 ({int(c3.sum())})")
        if d2 is not None and len(d2):
            c2 = d2["fylke"].value_counts().reindex(fylker, fill_value=0)
            ax.barh(y + h / 2, c2.values, height=h, color=V2, label=f"CASE v2 ({int(c2.sum())})")
        for yy, v in zip(y, c3.values):
            ax.text(v, yy - h / 2, f" {v}", va="center", fontsize=8, color=INK)
        ax.set_title(lab)
        ax.legend(loc="lower right", fontsize=8)
        ax.grid(axis="y", visible=False)
    axes[0].set_yticks(y, fylker)
    axes[0].invert_yaxis()
    fig.suptitle(title, x=0.01, ha="left", fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    return save(fig, staging, out, name)


# ------------------------------------------------------------------ PWS (separate section)
PRID_COLOR = {"3": "#9aa5b1", "5": SERIES[1], "6": SERIES[2], "8": SERIES[4], "9": SERIES[0],
              "10": SERIES[3]}


def _int_ticks(ax) -> None:
    from matplotlib.ticker import FuncFormatter, NullFormatter
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
    ax.yaxis.set_minor_formatter(NullFormatter())


def pws_daily_figure(daily: pd.DataFrame, names: dict, staging: Path, out: Path, name: str) -> Path:
    """Stations per PWS daily file: all elements (left), per provider for TAM and RR (log)."""
    style()
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.2))
    if daily.empty:
        for ax in axes:
            _empty(ax)
        return save(fig, staging, out, name)
    ax = axes[0]
    for i, el in enumerate(["TAM_00to00", "TAMRR_06to06", "TAX_18to18", "RR_06to06"]):
        d = daily[(daily["element"] == el) & (daily["prid"] == "all")].sort_values("date")
        if len(d):
            ax.plot(d["date"], d["n"], marker="o", ms=3, color=SERIES[i], label=el)
    ax.set_ylim(bottom=0); ax.set_title("stations per daily file"); ax.legend(loc="lower left", fontsize=8)
    _time_axis(ax, 60)
    for ax, el in zip(axes[1:], ["TAM_00to00", "RR_06to06"]):
        d = daily[(daily["element"] == el) & (daily["prid"] != "all")]
        for p, g in sorted(d.groupby("prid"), key=lambda x: int(x[0])):
            g = g.sort_values("date")
            ax.plot(g["date"], g["n"], marker="o", ms=3, color=PRID_COLOR.get(p, INK2),
                    label=f"{names.get(p, p)} ({p})")
        ax.set_yscale("log"); ax.set_title(f"{el} per provider (log)")
        _int_ticks(ax)
        ax.legend(loc="lower left", fontsize=8)
        _time_axis(ax, 60)
    fig.suptitle("PWS daily files", x=0.01, ha="left", fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    return save(fig, staging, out, name)


def pws_history_figure(monthly: pd.DataFrame, names: dict, staging: Path, out: Path, name: str) -> Path:
    """Stations per monthly PWS file since the start, per provider (log)."""
    style()
    fig, axes = plt.subplots(1, 2, figsize=(15, 4.2), sharey=True)
    for ax, el in zip(axes, ["TAM_00to00", "RR_06to06"]):
        d = monthly[(monthly["element"] == el)].copy() if len(monthly) else monthly
        if d is None or d.empty:
            ax.set_title(el); _empty(ax); continue
        d["t"] = pd.to_datetime(d["month"].astype(str), format="%Y%m")
        for p, g in sorted(d.groupby("prid"), key=lambda x: (x[0] != "all", int(x[0]) if x[0] != "all" else 0)):
            g = g.sort_values("t")
            ax.plot(g["t"], g["n"], marker="o", ms=2.5, lw=1.4,
                    color=INK if p == "all" else PRID_COLOR.get(p, INK2),
                    label="all" if p == "all" else f"{names.get(p, p)} ({p})")
        ax.set_yscale("log"); ax.set_title(f"{el}: stations per monthly file")
        _int_ticks(ax)
        ax.legend(loc="upper left", fontsize=8)
        ax.xaxis.set_major_locator(mdates.YearLocator(2)); ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    fig.suptitle("PWS history (monthly files)", x=0.01, ha="left", fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    return save(fig, staging, out, name)


def pws_map_prid(df: pd.DataFrame, names: dict, geo, title: str, staging: Path, out: Path, name: str) -> Path:
    """PWS stations by provider; Netatmo small and grey underneath, the others on top."""
    style()
    fig, ax = _map_fig(geo, title)
    if df.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    for p in sorted(df["prid"].unique(), key=lambda x: (x != "3", int(x))):
        d = df[df["prid"] == p]
        big = p != "3"
        ax.scatter(d["lon"], d["lat"], s=14 if big else 1.5, color=PRID_COLOR.get(p, INK2),
                   edgecolor="white" if big else "none", linewidth=0.3, zorder=4 if big else 2,
                   label=f"{names.get(p, p)} ({len(d)})", transform=_pc(), rasterized=True)
    leg = ax.legend(loc="lower right", frameon=True, framealpha=0.9, markerscale=2)
    return save(fig, staging, out, name)


def map_streams(df: pd.DataFrame, title: str, geo, extent, staging: Path, out: Path, name: str) -> Path:
    """Stations of several streams (column provider), one colour per stream (streams of one nation: one
    colour, different markers)."""
    style()
    fig, ax = _map_fig(geo, title, extent)
    if df.empty:
        _empty(ax)
        return save(fig, staging, out, name)
    for i, (p, d) in enumerate(sorted(df.groupby("provider"))):
        color, marker, _ = provider_style(p, i)
        ax.scatter(d["lon"], d["lat"], s=14, color=color, marker=marker,
                   edgecolor="white", linewidth=0.3, zorder=3, label=f"{p} ({len(d)})", transform=_pc())
    ax.legend(loc="lower right", frameon=True, framealpha=0.9)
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
