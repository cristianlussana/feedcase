from __future__ import annotations

import datetime as dt
import math
import os
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np

from .collect import DAY_VARS, HOUR_VARS

PROVIDER_TITLES = {
    "frost_Norway": "Frost v1 — Norway (frost_Norway)",
    "fmi_Finland": "FMI — Finland (fmi_Finland)",
    "smhi_Sweden": "SMHI — Sweden (smhi_Sweden)",
    "dmi_Denmark": "DMI — Denmark (dmi_Denmark)",
}


def _apply_style() -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "font.size": 12,
        "axes.titlesize": 13,
        "axes.labelsize": 11.5,
        "xtick.labelsize": 10.5,
        "ytick.labelsize": 10.5,
        "axes.facecolor": "#f8fafc",
        "figure.facecolor": "#ffffff",
        "axes.edgecolor": "#cbd5e1",
        "axes.linewidth": 1.0,
        "axes.spines.top": True,
        "axes.spines.right": True,
        "grid.color": "#e2e8f0",
        "grid.linewidth": 0.8,
        "xtick.color": "#334155",
        "ytick.color": "#334155",
        "xtick.direction": "out",
        "ytick.direction": "out",
        "xtick.major.size": 5,
        "ytick.major.size": 5,
        "xtick.minor.size": 2.5,
        "xtick.major.width": 1.0,
        "ytick.major.width": 1.0,
    })


def _atomic_savefig(fig: plt.Figure, staging_dir: Path, out_dir: Path, name: str) -> Path:
    staging_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = staging_dir / f"{name}.part.png"
    final_path = out_dir / name
    fig.savefig(tmp_path, dpi=140, facecolor="white")
    plt.close(fig)
    os.replace(tmp_path, final_path)
    return final_path


def _grid_shape(n: int, ncols: int = 2) -> tuple[int, int]:
    ncols = min(ncols, max(1, n))
    nrows = math.ceil(n / ncols)
    return nrows, ncols


def _style_y_axis(ax: plt.Axes, values_list: list[np.ndarray]) -> None:
    ax.yaxis.set_major_locator(mticker.MaxNLocator(nbins=5, integer=True))
    ax.grid(True, which="major", linestyle="-", alpha=0.9)
    ax.grid(True, which="minor", linestyle=":", alpha=0.55)
    ax.set_axisbelow(True)

    non_empty = [v[~np.isnan(v)] for v in values_list if v.size > 0 and np.any(~np.isnan(v))]
    if non_empty:
        valid = np.concatenate(non_empty)
        vmin, vmax = float(np.min(valid)), float(np.max(valid))
        span = max(vmax - vmin, max(6.0, 0.08 * max(vmax, 1.0)))
        lo = max(0.0, math.floor(vmin - 0.20 * span))
        hi = math.ceil(vmax + 0.24 * span)
        if hi <= lo:
            hi = lo + 6.0
        ax.set_ylim(lo, hi)


def _format_bottom_row(axes_flat: np.ndarray, n_active: int, ncols: int, xlabel: str) -> None:
    for idx in range(n_active):
        is_bottom = (idx + ncols) >= n_active
        ax = axes_flat[idx]
        ax.tick_params(axis="x", which="both", labelbottom=is_bottom)
        if is_bottom:
            ax.set_xlabel(xlabel, fontsize=11, color="#475569", labelpad=6)


def plot_health_overview(
    records: list[dict[str, Any]],
    alerts: list[str],
    staging_dir: Path,
    out_dir: Path,
    now_utc: dt.datetime,
) -> Path:
    _apply_style()
    cycles = ["hourly", "catchup", "daily", "dailylate", "monthly"]
    fig, ax = plt.subplots(figsize=(13.0, 4.6))
    fig.subplots_adjust(left=0.13, right=0.96, top=0.73, bottom=0.17)
    y_pos = np.arange(len(cycles))

    max_total = 1
    stats = []
    for cyc in cycles:
        sub = [r for r in records if r["cycle"] == cyc]
        ok = sum(1 for r in sub if r["rc"] == 0 and r["retries"] == 0)
        retried = sum(1 for r in sub if r["rc"] == 0 and r["retries"] > 0)
        bad = sum(1 for r in sub if r["rc"] != 0)
        total = ok + retried + bad
        max_total = max(max_total, total)
        stats.append((ok, retried, bad, total))

    for i, (ok, retried, bad, total) in enumerate(stats):
        ax.barh(i, ok, height=0.56, color="#16a34a", label="OK (rc=0)" if i == 0 else "")
        ax.barh(i, retried, left=ok, height=0.56, color="#eab308", label="OK with retry" if i == 0 else "")
        ax.barh(i, bad, left=ok + retried, height=0.56, color="#dc2626", label="Failed (rc!=0)" if i == 0 else "")
        ax.text(
            total + max_total * 0.018,
            i,
            f"{total} runs   (retry: {retried},  fail: {bad})",
            va="center",
            fontsize=11,
            color="#1e293b",
        )

    ax.set_xlim(0, max_total * 1.36)
    ax.xaxis.set_major_locator(mticker.MaxNLocator(nbins=8, integer=True))
    ax.set_yticks(y_pos)
    ax.set_yticklabels(cycles, fontweight="bold", fontsize=12, color="#0f172a")
    ax.invert_yaxis()
    ax.set_xlabel("Completed jobs in last 48 hours", fontsize=11.5, color="#334155")
    ax.grid(True, axis="x", which="major", linestyle="-", alpha=0.9)
    ax.set_axisbelow(True)

    alert_note = f"ALERTS: {len(alerts)}" if alerts else "Alerts: 0"
    fig.suptitle(
        f"CASE v3 (feedcase) Operational Health  —  {now_utc:%Y-%m-%d %H:%M UTC}   [{alert_note}]",
        fontsize=15,
        fontweight="bold",
        color="#0f172a",
        y=0.94,
    )
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, 1.22),
        frameon=True,
        facecolor="#ffffff",
        edgecolor="#cbd5e1",
        ncol=3,
        fontsize=11,
    )
    return _atomic_savefig(fig, staging_dir, out_dir, "monitor_overview_health.png")


def plot_provider_hourly(
    rows: list[dict[str, Any]],
    provider: str,
    staging_dir: Path,
    out_dir: Path,
) -> Path:
    _apply_style()
    sub = [r for r in rows if r["provider"] == provider]
    active_vars = [
        v for v in HOUR_VARS
        if any(r["var"] == v and (r["n_v3"] >= 0 or r["n_v2"] >= 0) for r in sub)
    ] or HOUR_VARS[:1]

    nrows, ncols = _grid_shape(len(active_vars), ncols=2)
    fig_h = max(5.8, 3.0 * nrows + 1.7)
    fig, axes = plt.subplots(nrows, ncols, figsize=(15.5, fig_h), sharex=True, squeeze=False)
    fig.subplots_adjust(
        left=0.065,
        right=0.98,
        top=1.0 - (1.25 / fig_h),
        bottom=0.70 / fig_h,
        hspace=0.34,
        wspace=0.14,
    )
    axes_flat = axes.ravel()

    legend_map: dict[str, Any] = {}
    all_times: list[dt.datetime] = []

    for ax, var in zip(axes_flat, active_vars):
        vrows = [r for r in sub if r["var"] == var]
        times = [dt.datetime.strptime(r["time"], "%Y-%m-%dT%H:%MZ") for r in vrows]
        if times:
            all_times = times
        v3 = np.array([r["n_v3"] if r["n_v3"] >= 0 else np.nan for r in vrows], dtype=float)
        v2 = np.array([r["n_v2"] if r["n_v2"] >= 0 else np.nan for r in vrows], dtype=float)

        (l3,) = ax.plot(times, v3, color="#0284c7", linewidth=2.2, label="CASE v3")
        legend_map.setdefault("CASE v3", l3)

        idx3 = np.where(~np.isnan(v3))[0]
        if idx3.size > 0:
            ax.plot(times[idx3[-1]], v3[idx3[-1]], marker="o", markersize=5.5, color="#0284c7")

        badge = [f"v3: {int(v3[idx3[-1]])}" if idx3.size > 0 else "v3: -"]
        if np.any(~np.isnan(v2)):
            (l2,) = ax.plot(times, v2, color="#64748b", linestyle="--", linewidth=1.6, label="CASE v2")
            legend_map.setdefault("CASE v2", l2)
            idx2 = np.where(~np.isnan(v2))[0]
            if idx2.size > 0:
                badge.append(f"v2: {int(v2[idx2[-1]])}")

        _style_y_axis(ax, [v3, v2])
        ax.set_title(var, loc="left", fontsize=13, fontweight="bold", color="#0f172a", pad=7)
        ax.set_title("  |  ".join(badge), loc="right", fontsize=11, fontweight="bold", color="#0369a1", pad=7)
        ax.set_ylabel("Sources", fontsize=11, color="#475569")

    if all_times:
        axes_flat[0].set_xlim(all_times[0], all_times[-1] + dt.timedelta(hours=3))
    axes_flat[0].xaxis.set_major_locator(mdates.DayLocator(interval=1))
    axes_flat[0].xaxis.set_minor_locator(mdates.HourLocator(byhour=[6, 12, 18]))
    axes_flat[0].xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))

    _format_bottom_row(axes_flat, len(active_vars), ncols, "Date (00:00 UTC major ticks, 6 h minor ticks)")
    for ax in axes_flat[len(active_vars):]:
        ax.set_visible(False)

    title_name = PROVIDER_TITLES.get(provider, provider)
    fig.suptitle(
        f"{title_name}  —  Hourly Source Counts (hour01)",
        fontsize=16,
        fontweight="bold",
        color="#0f172a",
        y=1.0 - (0.28 / fig_h),
    )
    if legend_map:
        fig.legend(
            list(legend_map.values()),
            list(legend_map.keys()),
            loc="upper center",
            bbox_to_anchor=(0.5, 1.0 - (0.68 / fig_h)),
            ncol=len(legend_map),
            frameon=True,
            facecolor="#ffffff",
            edgecolor="#cbd5e1",
            fontsize=11.5,
        )
    return _atomic_savefig(fig, staging_dir, out_dir, f"monitor_{provider}_hour01.png")


def plot_provider_daily(
    rows: list[dict[str, Any]],
    provider: str,
    staging_dir: Path,
    out_dir: Path,
) -> Path:
    _apply_style()
    sub = [r for r in rows if r["provider"] == provider]
    active_vars = [
        v for v in DAY_VARS
        if any(r["var"] == v and (r["n_v3"] >= 0 or r["n_v2"] >= 0) for r in sub)
    ] or DAY_VARS[:1]

    nrows, ncols = _grid_shape(len(active_vars), ncols=2)
    fig_h = max(5.8, 3.05 * nrows + 1.7)
    fig, axes = plt.subplots(nrows, ncols, figsize=(15.5, fig_h), sharex=True, squeeze=False)
    fig.subplots_adjust(
        left=0.065,
        right=0.98,
        top=1.0 - (1.25 / fig_h),
        bottom=0.70 / fig_h,
        hspace=0.34,
        wspace=0.14,
    )
    axes_flat = axes.ravel()

    agg_styles = {
        "official": ("#0284c7", "v3 official"),
        "00to00": ("#16a34a", "v3 00to00"),
        "06to06": ("#ea580c", "v3 06to06"),
        "18to18": ("#7c3aed", "v3 18to18"),
    }

    legend_map: dict[str, Any] = {}
    all_dates: list[dt.datetime] = []

    for ax, var in zip(axes_flat, active_vars):
        series_list: list[np.ndarray] = []
        badge: list[str] = []

        for agg, (color, label) in agg_styles.items():
            arows = [r for r in sub if r["var"] == var and r["agg"] == agg]
            if not arows:
                continue
            dates = [dt.datetime.strptime(r["date"], "%Y-%m-%d") for r in arows]
            if dates:
                all_dates = dates
            v3 = np.array([r["n_v3"] if r["n_v3"] >= 0 else np.nan for r in arows], dtype=float)
            if np.any(~np.isnan(v3)):
                (line,) = ax.plot(
                    dates, v3, color=color, linewidth=2.0,
                    marker="o", markersize=3.8, label=label,
                )
                legend_map.setdefault(label, line)
                series_list.append(v3)
                if agg == "official":
                    idx3 = np.where(~np.isnan(v3))[0]
                    if idx3.size > 0:
                        badge.append(f"v3: {int(v3[idx3[-1]])}")

            if agg == "official":
                v2 = np.array([r["n_v2"] if r["n_v2"] >= 0 else np.nan for r in arows], dtype=float)
                if np.any(~np.isnan(v2)):
                    (line2,) = ax.plot(
                        dates, v2, color="#64748b", linestyle="--", linewidth=1.6, label="v2 official"
                    )
                    legend_map.setdefault("v2 official", line2)
                    series_list.append(v2)
                    idx2 = np.where(~np.isnan(v2))[0]
                    if idx2.size > 0:
                        badge.append(f"v2: {int(v2[idx2[-1]])}")

        _style_y_axis(ax, series_list)
        ax.set_title(var, loc="left", fontsize=13, fontweight="bold", color="#0f172a", pad=7)
        if badge:
            ax.set_title("  |  ".join(badge), loc="right", fontsize=11, fontweight="bold", color="#0369a1", pad=7)
        ax.set_ylabel("Sources", fontsize=11, color="#475569")

    if all_dates:
        axes_flat[0].set_xlim(all_dates[0] - dt.timedelta(hours=12), all_dates[-1] + dt.timedelta(hours=18))
    axes_flat[0].xaxis.set_major_locator(mdates.DayLocator(interval=5))
    axes_flat[0].xaxis.set_minor_locator(mdates.DayLocator(interval=1))
    axes_flat[0].xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))

    _format_bottom_row(axes_flat, len(active_vars), ncols, "Date (UTC)")
    for ax in axes_flat[len(active_vars):]:
        ax.set_visible(False)

    title_name = PROVIDER_TITLES.get(provider, provider)
    fig.suptitle(
        f"{title_name}  —  Daily Source Counts (day)",
        fontsize=16,
        fontweight="bold",
        color="#0f172a",
        y=1.0 - (0.28 / fig_h),
    )
    if legend_map:
        fig.legend(
            list(legend_map.values()),
            list(legend_map.keys()),
            loc="upper center",
            bbox_to_anchor=(0.5, 1.0 - (0.68 / fig_h)),
            ncol=min(5, len(legend_map)),
            frameon=True,
            facecolor="#ffffff",
            edgecolor="#cbd5e1",
            fontsize=11.5,
        )
    return _atomic_savefig(fig, staging_dir, out_dir, f"monitor_{provider}_day.png")
