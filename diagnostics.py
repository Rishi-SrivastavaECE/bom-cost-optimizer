import math
import statistics
import time
from typing import Callable

import pandas as pd

from models import BOMItem
from optimizer import optimize_bom
from scrapers.generic_store import search_vendor


def compute_series_stats(values: list[float]) -> dict:
    clean = [float(v) for v in values if v is not None and not math.isnan(float(v))]
    if not clean:
        return {
            "count": 0,
            "min": None,
            "max": None,
            "mean": None,
            "median": None,
            "std": None,
            "spread": None,
        }
    return {
        "count": len(clean),
        "min": round(min(clean), 2),
        "max": round(max(clean), 2),
        "mean": round(statistics.fmean(clean), 2),
        "median": round(statistics.median(clean), 2),
        "std": round(statistics.stdev(clean), 2) if len(clean) > 1 else 0.0,
        "spread": round(max(clean) - min(clean), 2),
    }


def build_histogram_df(values: list[float], max_bins: int = 8) -> pd.DataFrame:
    clean = [float(v) for v in values if v is not None and not math.isnan(float(v))]
    if not clean:
        return pd.DataFrame(columns=["Price Range", "Count"])
    lo, hi = min(clean), max(clean)
    if abs(hi - lo) < 1e-9:
        return pd.DataFrame([{"Price Range": f"₹{lo:.2f}", "Count": len(clean)}])

    bins = max(2, min(max_bins, len(set(round(v, 2) for v in clean))))
    width = (hi - lo) / bins
    counts = [0] * bins
    for v in clean:
        idx = int((v - lo) / width)
        if idx >= bins:
            idx = bins - 1
        counts[idx] += 1

    rows = []
    for i, c in enumerate(counts):
        b_lo = lo + i * width
        b_hi = lo + (i + 1) * width
        rows.append({"Price Range": f"₹{b_lo:.0f}–₹{b_hi:.0f}", "Count": c})
    return pd.DataFrame(rows)


def _classify_stability(trials: int, empty_count: int, distinct_picks: int, spread: float | None) -> str:
    if empty_count == trials:
        return "Always empty"
    if empty_count > 0:
        return "Flaky (intermittent empty)"
    if distinct_picks > 1:
        return "Flips between listings"
    if spread is not None and spread > 0.01:
        return "Price fluctuated"
    return "Stable"


def diagnose_vendor_trials(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    out = []
    for vendor, g in df.groupby("Vendor", sort=False):
        trials = len(g)
        valid_prices = g["Picked Price (₹)"].dropna().tolist()
        empty_count = int((g["In Stock"] == 0).sum())
        non_empty_titles = [t for t in g["Picked Title"].tolist() if t]
        distinct_picks = len(set(non_empty_titles))
        stats = compute_series_stats(valid_prices)
        cheaper_missed = int((g["Missed Cheaper In Top 5"] == True).sum()) if "Missed Cheaper In Top 5" in g else 0
        out.append({
            "Vendor": vendor,
            "Trials": trials,
            "Empty / No Stock": empty_count,
            "Distinct 1st Picks": distinct_picks,
            "Min (₹)": stats["min"],
            "Mean (₹)": stats["mean"],
            "Max (₹)": stats["max"],
            "Std Dev (₹)": stats["std"],
            "Cheaper Missed": cheaper_missed,
            "Avg Time (s)": round(float(g["Elapsed (s)"].mean()), 2),
            "Diagnosis": _classify_stability(trials, empty_count, distinct_picks, stats["spread"]),
        })
    return pd.DataFrame(out)


def diagnose_bom_item_variance(item_df: pd.DataFrame) -> pd.DataFrame:
    if item_df.empty:
        return pd.DataFrame()
    out = []
    for (part, vendor), g in item_df.groupby(["BOM Part", "Vendor"], sort=False):
        trials = len(g)
        valid_prices = g["Picked Price (₹)"].dropna().tolist()
        empty_count = int((g["In Stock"] == 0).sum())
        non_empty_titles = [t for t in g["Picked Title"].tolist() if t]
        distinct_picks = len(set(non_empty_titles))
        stats = compute_series_stats(valid_prices)
        cheaper_missed = int((g["Missed Cheaper In Top 5"] == True).sum())
        out.append({
            "BOM Part": part,
            "Vendor": vendor,
            "Trials": trials,
            "Empty": empty_count,
            "Distinct Picks": distinct_picks,
            "Min (₹)": stats["min"],
            "Mean (₹)": stats["mean"],
            "Max (₹)": stats["max"],
            "Spread (₹)": stats["spread"] if stats["spread"] is not None else 0.0,
            "Std Dev (₹)": stats["std"],
            "Cheaper Missed": cheaper_missed,
            "Diagnosis": _classify_stability(trials, empty_count, distinct_picks, stats["spread"]),
        })
    res = pd.DataFrame(out)
    return res.sort_values(
        by=["Spread (₹)", "Empty", "Distinct Picks", "Cheaper Missed"],
        ascending=[False, False, False, False],
    ).reset_index(drop=True)


def run_single_query_trials(
    query: str,
    runtime_vendors: dict,
    num_trials: int = 10,
    max_results: int = 5,
    progress_cb: Callable[[float, str], None] | None = None,
    allow_playwright: bool = True,
) -> pd.DataFrame:
    rows = []
    total_steps = max(1, num_trials * len(runtime_vendors))
    step = 0

    for trial in range(1, num_trials + 1):
        for v_key, v_cfg in runtime_vendors.items():
            if progress_cb:
                progress_cb(step / total_steps, f"Trial {trial}/{num_trials} — {v_cfg['display_name']}...")
            t0 = time.perf_counter()
            logs: list[str] = []
            try:
                results = search_vendor(
                    v_key, v_cfg, query, max_results=max_results, logs=logs, allow_playwright=allow_playwright
                )
            except Exception as e:
                results = []
                logs.append(f"Exception: {e}")
            elapsed = round(time.perf_counter() - t0, 2)

            in_stock = [r for r in results if r.in_stock and r.unit_price > 0]
            first = in_stock[0] if in_stock else None
            min_price = min((r.unit_price for r in in_stock), default=None)
            missed_cheaper = bool(first and min_price is not None and first.unit_price > min_price + 0.01)

            rows.append({
                "Trial": trial,
                "Vendor": v_cfg["display_name"],
                "Vendor Key": v_key,
                "Total Found": len(results),
                "In Stock": len(in_stock),
                "Picked Price (₹)": round(first.unit_price, 2) if first else None,
                "Min In-Stock (₹)": round(min_price, 2) if min_price is not None else None,
                "Missed Cheaper In Top 5": missed_cheaper,
                "Picked Title": first.title if first else "",
                "Picked URL": first.url if first else "",
                "Elapsed (s)": elapsed,
                "Logs": " | ".join(logs),
            })
            step += 1

    if progress_cb:
        progress_cb(1.0, "Completed all trials.")
    return pd.DataFrame(rows)


def run_bom_trials(
    active_df: pd.DataFrame,
    runtime_vendors: dict,
    num_trials: int = 5,
    include_experimental: bool = False,
    use_bulk_tiers: bool = False,
    max_results: int = 5,
    parse_qty_fn: Callable = lambda x: int(x),
    progress_cb: Callable[[float, str], None] | None = None,
    allow_playwright: bool = True,
) -> dict:
    summary_rows = []
    item_rows = []
    best_snapshot = None
    total_steps = max(1, num_trials * len(active_df))
    step = 0

    for trial in range(1, num_trials + 1):
        t_trial_start = time.perf_counter()
        bom_items: list[BOMItem] = []
        candidates_map: dict[int, dict] = {}

        for idx, row in active_df.iterrows():
            query = str(row["Search_Query"]).strip()
            mpn = "" if pd.isna(row.get("MPN")) else str(row["MPN"]).strip()
            qty = parse_qty_fn(row.get("Quantity", 1))
            designator = "" if pd.isna(row.get("Designator")) else str(row["Designator"]).strip()
            display_name = f"{query} ({designator})" if designator else query

            if progress_cb:
                progress_cb(step / total_steps, f"Trial {trial}/{num_trials} — searching '{query}'...")

            item = BOMItem(row_id=idx, name=display_name, mpn=mpn, quantity=qty)
            candidates_map[idx] = {}

            for v_key, v_cfg in runtime_vendors.items():
                logs: list[str] = []
                t0 = time.perf_counter()
                try:
                    results = search_vendor(
                        v_key, v_cfg, query, max_results=max_results, logs=logs, allow_playwright=allow_playwright
                    )
                except Exception as e:
                    results = []
                    logs.append(f"Exception: {e}")
                elapsed = round(time.perf_counter() - t0, 2)

                candidates_map[idx][v_key] = results
                in_stock = [r for r in results if r.in_stock and r.unit_price > 0]
                first = in_stock[0] if in_stock else None
                min_price = min((r.unit_price for r in in_stock), default=None)
                missed_cheaper = bool(first and min_price is not None and first.unit_price > min_price + 0.01)

                if first:
                    item.selected_options[v_key] = first

                item_rows.append({
                    "Trial": trial,
                    "BOM Part": display_name,
                    "Vendor": v_cfg["display_name"],
                    "Total Found": len(results),
                    "In Stock": len(in_stock),
                    "Picked Price (₹)": round(first.unit_price, 2) if first else None,
                    "Min In-Stock (₹)": round(min_price, 2) if min_price is not None else None,
                    "Missed Cheaper In Top 5": missed_cheaper,
                    "Picked Title": first.title if first else "",
                    "Elapsed (s)": elapsed,
                    "Logs": " | ".join(logs),
                })

            bom_items.append(item)
            step += 1

        res = optimize_bom(bom_items, runtime_vendors, include_experimental, use_bulk_tiers)
        trial_elapsed = round(time.perf_counter() - t_trial_start, 2)
        unassigned = res.get("unassigned", [])
        matched = len(bom_items) - len(unassigned)
        grand_total = round(res["grand_total"], 2) if res.get("status") == "Optimal" else None
        stores_used = len(res.get("carts", {})) if res.get("status") == "Optimal" else 0

        summary_rows.append({
            "Trial": trial,
            "Total (₹)": grand_total,
            "Matched": matched,
            "Missing": len(unassigned),
            "Stores Used": stores_used,
            "Elapsed (s)": trial_elapsed,
            "Missing Items": ", ".join(u.name for u in unassigned),
        })

        if grand_total is not None:
            candidate_key = (-matched, grand_total)
            if best_snapshot is None or candidate_key < best_snapshot["rank_key"]:
                best_snapshot = {
                    "rank_key": candidate_key,
                    "trial": trial,
                    "total": grand_total,
                    "matched": matched,
                    "missing": len(unassigned),
                    "bom_items": bom_items,
                    "candidates_map": candidates_map,
                }

    if progress_cb:
        progress_cb(1.0, "Completed all BOM trials.")

    summary_df = pd.DataFrame(summary_rows)
    item_df = pd.DataFrame(item_rows)
    return {
        "summary_df": summary_df,
        "item_df": item_df,
        "variance_df": diagnose_bom_item_variance(item_df),
        "best_snapshot": best_snapshot,
    }
