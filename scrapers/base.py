import json
import re
from typing import Any

from bs4 import BeautifulSoup

OUT_OF_STOCK_PHRASES = [
    "out of stock",
    "sold out",
    "not in stock",
    "currently unavailable",
    "notify me",
    "coming soon",
    "discontinued",
    "read more",
]

def parse_price(text: str) -> float:
    if not text:
        return 0.0
    # Grab the first valid number (handles "₹23.00 ₹30.00" or "Rs. 23.00")
    match = re.search(r"[\d,]+(?:\.\d+)?", str(text))
    if not match:
        return 0.0
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return 0.0


def detect_pack_qty(title: str) -> int:
    """Best-effort pack quantity parser from product titles (e.g. 'Pack of 10' -> 10)."""
    if not title or is_kit_or_assortment(title):
        return 1
    low = title.lower()

    patterns = [
        r"\b(?:pack|set|bag|box|bundle)\s+of\s+(\d+)\b",
        r"\b(\d+)\s*[-\s]?pack\b",
        r"\b(\d+)\s*(?:pcs|pc|pieces|piece)\b",
    ]
    for pat in patterns:
        m = re.search(pat, low)
        if m:
            qty = int(m.group(1))
            if 1 < qty <= 5000:
                return qty
    return 1


def is_kit_or_assortment(title: str) -> bool:
    if not title:
        return False
    low = title.lower()
    return any(w in low for w in ("kit", "assortment", "assorted", "combo", "value "))


_CAP_MULTIPLIERS = {"pf": 1e-12, "nf": 1e-9, "uf": 1e-6, "µf": 1e-6, "mf": 1e-3}
_RES_MULTIPLIERS = {"r": 1.0, "ohm": 1.0, "ohms": 1.0, "ω": 1.0, "k": 1e3, "kohm": 1e3, "m": 1e6, "meg": 1e6, "mohm": 1e6}


def extract_component_value(text: str) -> tuple[float, str] | None:
    """Parses resistor/capacitor values into canonical (base_value, 'R'|'C')."""
    if not text:
        return None
    low = text.lower().replace("μ", "u").replace("µ", "u").replace("ω", "ohm")

    # Capacitance first (e.g. 220uF, 100 nF, 0.01uF, 10pF)
    m_cap = re.search(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*(pf|nf|uf)\b", low)
    if m_cap:
        val = float(m_cap.group(1)) * _CAP_MULTIPLIERS[m_cap.group(2)]
        return (val, "C")

    # Resistance with explicit unit or suffix before 'ohm'/'resistor' (e.g. 10k, 1.2k ohm, 100 ohm, 330k)
    m_res = re.search(
        r"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*(k|m|meg|kohm|mohm|ohms|ohm|r)\b(?:\s*(?:ohms?|resistor))?",
        low,
    )
    if m_res:
        unit = m_res.group(2)
        if unit in _RES_MULTIPLIERS:
            val = float(m_res.group(1)) * _RES_MULTIPLIERS[unit]
            return (val, "R")

    return None


def values_match(a: tuple[float, str] | None, b: tuple[float, str] | None) -> bool:
    if a is None or b is None:
        return True
    if a[1] != b[1]:
        return False
    return abs(a[0] - b[0]) <= max(abs(a[0]), abs(b[0])) * 0.02


_SMD_PATTERNS = (
    r"\bsmd\b", r"\bsmt\b", r"\bsurface\s*mount\b",
    r"\b(?:0201|0402|0603|0805|1206|1210|2512)\b",
    r"\b(?:soic|sop|ssop|tssop|msop|qfn|qfp|tqfp|sot-?\d+|sod-?\d+)\b",
)
_THT_PATTERNS = (
    r"\b(?:through[\s-]*hole|tht)\b",
    r"\b(?:p?dip|cdip)[-\s]*\d*\b",
    r"\b(?:axial|radial)\b",
    r"\b(?:to-?92|to-?220|to-?126|to-?247)\b",
)


def detect_package_hint(text: str) -> str | None:
    """Returns 'smd', 'tht', or None from a product title or KiCad footprint."""
    if not text:
        return None
    # Normalize KiCad separators (_, :, /) so word boundaries match tokens like Resistor_THT:R_Axial
    low = re.sub(r"[_:/]+", " ", text.lower())
    is_smd = any(re.search(p, low) for p in _SMD_PATTERNS)
    is_tht = any(re.search(p, low) for p in _THT_PATTERNS)
    if is_smd and not is_tht:
        return "smd"
    if is_tht and not is_smd:
        return "tht"
    return None


def check_candidate_warnings(query: str, title: str, footprint: str = "") -> list[str]:
    """Returns short human-readable mismatch warning tags for Step 2 dropdowns."""
    warnings: list[str] = []
    q_low = (query or "").lower()
    if "kit" not in q_low and "assort" not in q_low and is_kit_or_assortment(title):
        warnings.append("kit")

    qv = extract_component_value(query)
    tv = extract_component_value(title)
    if qv is not None and tv is not None and not values_match(qv, tv):
        warnings.append("val?")

    desired_pkg = detect_package_hint(footprint) or detect_package_hint(query)
    cand_pkg = detect_package_hint(title)
    if desired_pkg and cand_pkg and desired_pkg != cand_pkg:
        warnings.append(cand_pkg)
    return warnings


def score_candidate(query: str, title: str, url: str = "", footprint: str = "") -> float:
    """Scores a candidate for relevance, exact R/C value match, non-kit, and package fit."""
    q = (query or "").strip().lower()
    t_low = (title or "").lower()
    haystack = f"{title} {url}".lower()

    stop = {"the", "and", "for", "with", "from", "pin", "ohm", "pack", "pcs", "module"}
    tokens = [tok for tok in re.findall(r"[a-z0-9.]+", q) if len(tok) >= 2 and tok not in stop]
    if not tokens:
        tokens = [tok for tok in re.findall(r"[a-z0-9.]+", q) if len(tok) >= 2]

    if q and re.search(rf"(?<![a-z0-9.]){re.escape(q)}(?![a-z0-9.])", t_low):
        score = 1.0
    elif tokens:
        hits = sum(
            1 for tok in tokens
            if re.search(rf"(?<![a-z0-9.]){re.escape(tok)}(?![a-z0-9.])", haystack)
        )
        score = hits / len(tokens)
    else:
        score = 0.5

    # Strong penalty for assortment kits unless requested
    if "kit" not in q and "assort" not in q and is_kit_or_assortment(title):
        score -= 0.8

    # Strong penalty for wrong R/C value or wrong category (e.g. 100nF vs 100uF, 100 ohm vs 100K)
    qv = extract_component_value(query)
    tv = extract_component_value(title)
    if qv is not None and tv is not None:
        if values_match(qv, tv):
            score += 0.5
        else:
            score -= 1.0

    # Package preference when KiCad footprint or query specifies SMD vs through-hole
    desired_pkg = detect_package_hint(footprint) or detect_package_hint(query)
    cand_pkg = detect_package_hint(title)
    if desired_pkg and cand_pkg:
        score += 0.2 if desired_pkg == cand_pkg else -0.35

    return round(score, 3)


def pick_best_candidate(cands: list, query: str = "", footprint: str = ""):
    """Picks the best in-stock option (exact value, non-kit, matching package, then cheapest per unit)."""
    in_stock = [c for c in cands if c.in_stock and c.unit_price > 0]
    if not in_stock:
        return None

    def rank_key(opt):
        warnings = check_candidate_warnings(query, opt.title, footprint)
        val_mismatch = "val?" in warnings
        is_kit = "kit" in warnings
        pkg_mismatch = any(w in ("smd", "tht") for w in warnings)
        sc = score_candidate(query, opt.title, opt.url, footprint)
        eff_unit = opt.unit_price / max(1, int(opt.pack_qty))
        # Prioritize non-mismatch exact matches, then score bucket, then lowest effective unit cost
        return (is_kit, val_mismatch, pkg_mismatch, -round(sc, 1), eff_unit)

    return min(in_stock, key=rank_key)

def extract_json_ld_product(soup: BeautifulSoup) -> dict[str, Any]:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "{}")
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("@type") == "Product":
                    return item
                graph = item.get("@graph", [])
                nodes = graph if isinstance(graph, list) else [graph]
                for node in nodes:
                    if isinstance(node, dict) and node.get("@type") == "Product":
                        return node
        except Exception:
            continue
    return {}


def extract_json_ld_offer(json_ld: dict[str, Any]) -> dict[str, Any]:
    offers = json_ld.get("offers")
    if isinstance(offers, dict):
        return offers
    if isinstance(offers, list):
        for offer in offers:
            if isinstance(offer, dict):
                return offer
    return {}


def check_strict_stock(
    soup: BeautifulSoup, json_ld: dict[str, Any]
) -> tuple[bool, str]:
    offers = extract_json_ld_offer(json_ld)
    availability = str(offers.get("availability", "")).lower()
    if any(x in availability for x in ("outofstock", "soldout", "discontinued")):
        return False, "Schema.org: OutOfStock"

    # Scope stock badge and button checks to the buy-box when present
    summary = soup.select_one(
        ".summary, .product-info, .product-single__meta, .product__info-wrapper, form.cart"
    )
    scope = summary if summary is not None else soup

    # Check explicit stock badge
    stock_el = scope.select_one(".stock, .product-availability, .inventory, [data-stock]")
    if stock_el:
        txt = stock_el.get_text(" ", strip=True).lower()
        if any(phrase in txt for phrase in OUT_OF_STOCK_PHRASES):
            return False, f"Badge: {txt[:30]}"

    # Check Add-to-Cart button
    cart_btn = scope.select_one(
        "button[name='add'], button.single_add_to_cart_button, button.add-to-cart, "
        ".add_to_cart_button, input[name='add']"
    )
    if cart_btn:
        btn_text = cart_btn.get_text(" ", strip=True).lower()
        if not btn_text:
            button_value = cart_btn.get("value")
            if isinstance(button_value, str):
                btn_text = button_value.lower()
        is_disabled = cart_btn.has_attr("disabled") or "disabled" in (cart_btn.get("class") or [])
        if is_disabled or any(p in btn_text for p in OUT_OF_STOCK_PHRASES):
            return False, f"Button disabled/sold out: {btn_text[:25]}"

    # Scan ONLY the buy-box / summary container (never <main>, which has related products)
    summary = soup.select_one(".summary, .product-info, .product-single__meta, .product__info-wrapper, form.cart")
    if summary:
        summary_text = summary.get_text(" ", strip=True).lower()
        for phrase in ["out of stock", "sold out", "currently unavailable", "notify me when available"]:
            if phrase in summary_text:
                return False, f"Detected '{phrase}'"

    if "instock" in availability or cart_btn is not None:
        return True, "In Stock"

    return False, "Stock unverified"