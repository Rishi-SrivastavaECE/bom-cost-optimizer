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
    if not title:
        return 1
    low = title.lower()
    # Skip multi-value assortment kits so e.g. '200PC kit' is not treated as 200 identical parts
    if any(word in low for word in ("kit", "assortment", "assorted", "combo", "value ")):
        return 1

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