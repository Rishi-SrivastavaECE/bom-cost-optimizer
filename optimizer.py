from itertools import combinations
import pulp
from scipy.optimize import LinearConstraint, Bounds, milp
from scipy.sparse import csc_matrix
from models import BOMItem, PriceTier


def _required_value(variable: pulp.LpVariable) -> float:
    value = variable.value()
    if value is None:
        raise RuntimeError(f"PuLP returned no value for variable {variable.name}")
    return value


def _build_vendor_tiers(opt, use_bulk_tiers: bool, item_qty: int) -> list[tuple[int, int, float]]:
    """Returns valid (min_q, max_q, unit_price) tuples for an option."""
    moq = max(1, int(opt.moq))
    if use_bulk_tiers and opt.price_tiers:
        # Deduplicate tiers with the same min_qty by keeping the lowest price
        dedup: dict[int, float] = {}
        for t in opt.price_tiers:
            mq = max(1, int(t.min_qty))
            if mq not in dedup or t.unit_price < dedup[mq]:
                dedup[mq] = float(t.unit_price)
        tiers = [PriceTier(min_qty=mq, unit_price=p) for mq, p in sorted(dedup.items())]
        if tiers[0].min_qty > moq:
            tiers.insert(0, PriceTier(min_qty=moq, unit_price=float(opt.unit_price)))
        else:
            # Never let a tier-table regular price override a cheaper sale unit_price
            tiers[0].unit_price = min(tiers[0].unit_price, float(opt.unit_price))
    else:
        tiers = [PriceTier(min_qty=moq, unit_price=float(opt.unit_price))]

    upper_cap = max(100000, item_qty)
    result = []
    for idx, t in enumerate(tiers):
        max_q = tiers[idx + 1].min_qty - 1 if idx + 1 < len(tiers) else upper_cap
        min_q = max(int(t.min_qty), moq)
        if max_q >= min_q:
            result.append((min_q, max_q, float(t.unit_price)))
    return result


def _build_carts(
    bom_items: list[BOMItem],
    active_vendors: dict,
    use_vendor_val: dict[str, float],
    pay_ship_val: dict[str, float],
    subtotal_val: dict[str, float],
    qty_vals: dict[tuple[int, str, int], float],
    tier_prices: dict[tuple[int, str, int], float],
    pack_sizes: dict[tuple[int, str, int], int],
    unassigned_items: list[BOMItem],
    solver_name: str,
):
    carts = {}
    grand_total = 0.0
    for v, cfg in active_vendors.items():
        if use_vendor_val[v] > 0.5:
            ship = float(cfg["shipping"]) if pay_ship_val[v] > 0.5 else 0.0
            gst_mult = 1.0 if cfg["prices_include_gst"] else (1.0 + float(cfg["gst_rate"]))
            lines = []
            permalink_items: list[tuple[str, int]] = []
            missing_permalink_count = 0
            parts_raw = 0.0
            for item in bom_items:
                for key, val in qty_vals.items():
                    rid, vend, _ = key
                    packs_bought = int(round(val))
                    if rid == item.row_id and vend == v and packs_bought > 0:
                        unit_p = tier_prices[key]
                        pack_q = pack_sizes[key]
                        opt = item.selected_options[v]
                        line_raw = packs_bought * unit_p
                        parts_raw += line_raw
                        if getattr(opt, "variant_id", None):
                            permalink_items.append((str(opt.variant_id), packs_bought))
                        else:
                            missing_permalink_count += 1
                        lines.append({
                            "BOM Part": item.name,
                            "Needed": item.quantity,
                            "Buy Packs": packs_bought,
                            "Pack Size": pack_q,
                            "Total Qty Received": packs_bought * pack_q,
                            "Matched Product": opt.title,
                            "Listing Price (₹)": round(unit_p, 2),
                            "Line Cost (₹)": round(line_raw * gst_mult, 2),
                            "URL": opt.url,
                        })
            sub = round(parts_raw * gst_mult, 2)
            gst_amt = round(sub - parts_raw, 2)
            store_total = round(sub + ship, 2)
            grand_total += store_total
            carts[v] = {
                "display_name": cfg["display_name"],
                "trusted": cfg["trusted"],
                "subtotal": sub,
                "gst": gst_amt,
                "prices_include_gst": cfg["prices_include_gst"],
                "shipping": ship,
                "total": store_total,
                "items": lines,
                "cart_permalink_items": permalink_items,
                "missing_permalink_count": missing_permalink_count,
            }

    return {
        "status": "Optimal",
        "solver": solver_name,
        "grand_total": round(grand_total, 2),
        "carts": carts,
        "unassigned": unassigned_items,
    }


def _solve_with_scipy(
    bom_items: list[BOMItem],
    active_vendors: dict,
    item_options: dict[int, list[tuple[str, int, int, int, float, int]]],
    assigned_ids: list[int],
    unassigned_items: list[BOMItem],
):
    """Exact MILP fallback using scipy.optimize.milp (HiGHS) when PuLP has no solver."""
    vendors = list(active_vendors.keys())
    var_idx = 0
    use_v_idx = {}
    ship_v_idx = {}
    sub_v_idx = {}
    c_list: list[float] = []
    lb_list: list[float] = []
    ub_list: list[float] = []
    integ_list: list[int] = []

    for v in vendors:
        use_v_idx[v] = var_idx
        c_list.append(0.0); lb_list.append(0.0); ub_list.append(1.0); integ_list.append(1)
        var_idx += 1

        ship_v_idx[v] = var_idx
        c_list.append(float(active_vendors[v]["shipping"])); lb_list.append(0.0); ub_list.append(1.0); integ_list.append(1)
        var_idx += 1

        sub_v_idx[v] = var_idx
        c_list.append(1.0); lb_list.append(0.0); ub_list.append(float("inf")); integ_list.append(0)
        var_idx += 1

    q_idx: dict[tuple[int, str, int], int] = {}
    z_idx: dict[tuple[int, str, int], int] = {}
    tier_prices: dict[tuple[int, str, int], float] = {}
    pack_sizes: dict[tuple[int, str, int], int] = {}

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    c_lb: list[float] = []
    c_ub: list[float] = []
    r_id = 0

    def add_row(entries: list[tuple[int, float]], low: float, high: float):
        nonlocal r_id
        for col, val in entries:
            rows.append(r_id)
            cols.append(col)
            vals.append(val)
        c_lb.append(low)
        c_ub.append(high)
        r_id += 1

    item_qty_map = {it.row_id: it.quantity for it in bom_items}
    vendor_sub_terms: dict[str, list[tuple[int, float]]] = {v: [] for v in vendors}

    for rid in assigned_ids:
        fulfill_terms: list[tuple[int, float]] = []
        per_vendor_z: dict[str, list[int]] = {}
        for v, t_i, min_q, max_q, unit_p, pack_q in item_options[rid]:
            key = (rid, v, t_i)
            qi = var_idx
            c_list.append(0.0); lb_list.append(0.0); ub_list.append(float(max_q)); integ_list.append(1)
            var_idx += 1
            zi = var_idx
            c_list.append(0.0); lb_list.append(0.0); ub_list.append(1.0); integ_list.append(1)
            var_idx += 1

            q_idx[key] = qi
            z_idx[key] = zi
            tier_prices[key] = unit_p
            pack_sizes[key] = pack_q

            # q >= min_q * z  and  q <= max_q * z  and  z <= use_vendor[v]
            add_row([(qi, 1.0), (zi, -float(min_q))], 0.0, float("inf"))
            add_row([(qi, 1.0), (zi, -float(max_q))], float("-inf"), 0.0)
            add_row([(zi, 1.0), (use_v_idx[v], -1.0)], float("-inf"), 0.0)

            fulfill_terms.append((qi, float(pack_q)))
            per_vendor_z.setdefault(v, []).append(zi)

            cfg = active_vendors[v]
            gst_mult = 1.0 if cfg["prices_include_gst"] else (1.0 + float(cfg["gst_rate"]))
            vendor_sub_terms[v].append((qi, unit_p * gst_mult))

        for v, z_list in per_vendor_z.items():
            add_row([(zi, 1.0) for zi in z_list], float("-inf"), 1.0)

        add_row(fulfill_terms, float(item_qty_map[rid]), float("inf"))

    for v in vendors:
        cfg = active_vendors[v]
        # sub_v - sum(price * gst * q) == 0
        add_row([(sub_v_idx[v], 1.0)] + [(qi, -coef) for qi, coef in vendor_sub_terms[v]], 0.0, 0.0)

        free_min = float(cfg.get("free_shipping_min", 0.0))
        if free_min > 0:
            # sub_v >= free_min * (use_v - ship_v)
            add_row([(sub_v_idx[v], 1.0), (use_v_idx[v], -free_min), (ship_v_idx[v], free_min)], 0.0, float("inf"))
            add_row([(ship_v_idx[v], 1.0), (use_v_idx[v], -1.0)], float("-inf"), 0.0)
        else:
            add_row([(ship_v_idx[v], 1.0), (use_v_idx[v], -1.0)], 0.0, 0.0)

    A = csc_matrix((vals, (rows, cols)), shape=(r_id, var_idx))
    res = milp(
        c=c_list,
        integrality=integ_list,
        bounds=Bounds(lb_list, ub_list),
        constraints=LinearConstraint(A, c_lb, c_ub),
    )
    if not res.success or res.x is None:
        return {"status": f"Solver failed: {res.message}", "unassigned": unassigned_items}

    x = res.x
    return _build_carts(
        bom_items=bom_items,
        active_vendors=active_vendors,
        use_vendor_val={v: float(x[use_v_idx[v]]) for v in vendors},
        pay_ship_val={v: float(x[ship_v_idx[v]]) for v in vendors},
        subtotal_val={v: float(x[sub_v_idx[v]]) for v in vendors},
        qty_vals={key: float(x[qi]) for key, qi in q_idx.items()},
        tier_prices=tier_prices,
        pack_sizes=pack_sizes,
        unassigned_items=unassigned_items,
        solver_name="SciPy HiGHS",
    )


def optimize_bom(
    bom_items: list[BOMItem],
    vendors_cfg: dict,
    include_experimental: bool = False,
    use_bulk_tiers: bool = False,
):
    active_vendors = {
        k: v for k, v in vendors_cfg.items()
        if v["trusted"] or include_experimental
    }
    if not active_vendors:
        return {"status": "No active stores selected", "unassigned": bom_items}

    item_options: dict[int, list[tuple[str, int, int, int, float, int]]] = {}
    assigned_ids: list[int] = []
    unassigned_items: list[BOMItem] = []

    for item in bom_items:
        opts_for_item: list[tuple[str, int, int, int, float, int]] = []
        for v in active_vendors:
            opt = item.selected_options.get(v)
            if not opt or not opt.in_stock or opt.unit_price <= 0:
                continue
            pack_q = max(1, int(opt.pack_qty))
            for idx, (min_q, max_q, unit_p) in enumerate(_build_vendor_tiers(opt, use_bulk_tiers, item.quantity)):
                opts_for_item.append((v, idx, min_q, max_q, unit_p, pack_q))

        if opts_for_item:
            item_options[item.row_id] = opts_for_item
            assigned_ids.append(item.row_id)
        else:
            unassigned_items.append(item)

    if not assigned_ids:
        return {"status": "No available items matched", "unassigned": unassigned_items}

    solver = pulp.LpSolverDefault
    if solver is None:
        return _solve_with_scipy(bom_items, active_vendors, item_options, assigned_ids, unassigned_items)

    prob = pulp.LpProblem("Multi_Site_BOM_Optimizer", pulp.LpMinimize)

    use_vendor = {v: prob.add_variable(f"use_{v}", cat="Binary") for v in active_vendors}
    pay_ship = {v: prob.add_variable(f"ship_{v}", cat="Binary") for v in active_vendors}
    vendor_subtotal = {v: prob.add_variable(f"sub_{v}", lowBound=0) for v in active_vendors}

    qty_vars = {}
    tier_prices = {}
    pack_sizes = {}
    item_qty_map = {it.row_id: it.quantity for it in bom_items}

    for rid in assigned_ids:
        per_vendor_z: dict[str, list] = {}
        fulfill_terms = []
        for v, idx, min_q, max_q, unit_p, pack_q in item_options[rid]:
            key = (rid, v, idx)
            q_var = prob.add_variable(f"q_{rid}_{v}_{idx}", lowBound=0, upBound=max_q, cat="Integer")
            z_var = prob.add_variable(f"z_{rid}_{v}_{idx}", cat="Binary")

            prob += q_var >= min_q * z_var
            prob += q_var <= max_q * z_var
            prob += z_var <= use_vendor[v]

            qty_vars[key] = q_var
            tier_prices[key] = unit_p
            pack_sizes[key] = pack_q
            per_vendor_z.setdefault(v, []).append(z_var)
            fulfill_terms.append(q_var * pack_q)

        for z_list in per_vendor_z.values():
            prob += pulp.lpSum(z_list) <= 1

        prob += pulp.lpSum(fulfill_terms) >= item_qty_map[rid], f"Fulfill_{rid}"

    total_terms = []
    for v, cfg in active_vendors.items():
        gst_mult = 1.0 if cfg["prices_include_gst"] else (1.0 + float(cfg["gst_rate"]))
        parts_cost = pulp.lpSum(
            q_var * tier_prices[key] * gst_mult
            for key, q_var in qty_vars.items() if key[1] == v
        )
        prob += vendor_subtotal[v] == parts_cost

        free_min = float(cfg.get("free_shipping_min", 0.0))
        if free_min > 0:
            prob += vendor_subtotal[v] >= free_min * (use_vendor[v] - pay_ship[v])
            prob += pay_ship[v] <= use_vendor[v]
        else:
            prob += pay_ship[v] - use_vendor[v] == 0

        total_terms.append(vendor_subtotal[v] + pay_ship[v] * float(cfg["shipping"]))

    prob += pulp.lpSum(total_terms)
    solve_stats = prob.solve(solver)
    if solve_stats.status != pulp.LpSolveStatus.Optimal or not solve_stats.has_solution:
        return {"status": solve_stats.status.name, "unassigned": unassigned_items}

    return _build_carts(
        bom_items=bom_items,
        active_vendors=active_vendors,
        use_vendor_val={v: _required_value(use_vendor[v]) for v in active_vendors},
        pay_ship_val={v: _required_value(pay_ship[v]) for v in active_vendors},
        subtotal_val={v: _required_value(vendor_subtotal[v]) for v in active_vendors},
        qty_vals={key: _required_value(q_var) for key, q_var in qty_vars.items()},
        tier_prices=tier_prices,
        pack_sizes=pack_sizes,
        unassigned_items=unassigned_items,
        solver_name=f"PuLP ({getattr(solver, 'name', 'default')})",
    )


def compare_combinations(
    bom_items: list[BOMItem],
    vendors_cfg: dict,
    include_experimental: bool = False,
    use_bulk_tiers: bool = False,
    max_enum_vendors: int = 6,
) -> dict:
    """Evaluates single-store baselines and store combinations so users can verify the optimal split."""
    active_vendors = {
        k: v for k, v in vendors_cfg.items()
        if v["trusted"] or include_experimental
    }
    vendor_keys = list(active_vendors.keys())
    if not vendor_keys:
        return {"rows": [], "best_single": None, "exhaustive": True, "assignable_count": 0}

    # Count items that have at least one valid in-stock option across all active stores
    assignable_items = [
        it for it in bom_items
        if any(
            (opt := it.selected_options.get(v)) and opt.in_stock and opt.unit_price > 0
            for v in vendor_keys
        )
    ]
    assignable_count = len(assignable_items)
    if assignable_count == 0:
        return {"rows": [], "best_single": None, "exhaustive": True, "assignable_count": 0}

    # Exhaustive for <= max_enum_vendors (e.g., 3 stores -> 7 combos, 6 stores -> 63 combos)
    exhaustive = len(vendor_keys) <= max_enum_vendors
    if exhaustive:
        subsets = [
            combo
            for r in range(1, len(vendor_keys) + 1)
            for combo in combinations(vendor_keys, r)
        ]
    else:
        subsets = (
            [(k,) for k in vendor_keys]
            + list(combinations(vendor_keys, 2))
            + [tuple(vendor_keys)]
        )

    optimal_res = optimize_bom(bom_items, active_vendors, include_experimental, use_bulk_tiers)
    optimal_total = optimal_res.get("grand_total") if optimal_res.get("status") == "Optimal" else None

    rows = []
    seen_used_sets: set[tuple[str, ...]] = set()
    best_single = None
    for combo in subsets:
        subset_cfg = {k: active_vendors[k] for k in combo}
        res = optimize_bom(assignable_items, subset_cfg, include_experimental, use_bulk_tiers)
        if res.get("status") != "Optimal":
            continue

        used_keys = tuple(sorted(res["carts"].keys()))
        # Skip subsets that drop one of their allowed stores (already represented by the smaller subset)
        if len(combo) > 1 and (used_keys in seen_used_sets or set(used_keys) != set(combo)):
            continue
        seen_used_sets.add(used_keys)

        unassigned = res.get("unassigned", [])
        missing_count = len(unassigned)
        covered_count = assignable_count - missing_count
        parts_total = round(sum(c["subtotal"] for c in res["carts"].values()), 2)
        ship_total = round(sum(c["shipping"] for c in res["carts"].values()), 2)
        grand_total = round(res["grand_total"], 2)
        is_complete = missing_count == 0
        diff_vs_opt = round(grand_total - optimal_total, 2) if (is_complete and optimal_total is not None) else None
        is_winner = bool(is_complete and optimal_total is not None and abs(grand_total - optimal_total) < 0.01)

        label = " + ".join(res["carts"][k]["display_name"] for k in used_keys)
        row = {
            "Result": "Best" if is_winner else ("Incomplete" if not is_complete else ""),
            "Store Combination": label,
            "Sites": len(used_keys),
            "Covered": f"{covered_count}/{assignable_count}",
            "Missing": missing_count,
            "Parts + GST (₹)": parts_total,
            "Shipping (₹)": ship_total,
            "Total (₹)": grand_total,
            "Extra vs Best (₹)": diff_vs_opt,
            "Missing Items": ", ".join(u.name for u in unassigned),
        }
        rows.append(row)

        if len(combo) == 1 and is_complete:
            if best_single is None or grand_total < best_single["total"]:
                best_single = {
                    "vendor_key": combo[0],
                    "display_name": active_vendors[combo[0]]["display_name"],
                    "total": grand_total,
                    "savings": round(grand_total - optimal_total, 2) if optimal_total is not None else 0.0,
                }

    rows.sort(key=lambda r: (r["Missing"], r["Total (₹)"], r["Sites"]))
    return {
        "rows": rows,
        "best_single": best_single,
        "exhaustive": exhaustive,
        "assignable_count": assignable_count,
    }