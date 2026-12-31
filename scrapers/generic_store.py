import os
import re
import httpx
from bs4 import BeautifulSoup
from urllib.parse import quote_plus, urljoin, urlparse
from concurrent.futures import ThreadPoolExecutor
from models import ProductOption, PriceTier
from scrapers.base import (
    check_strict_stock,
    detect_pack_qty,
    extract_json_ld_offer,
    extract_json_ld_product,
    parse_price,
    score_candidate,
)

try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_INSTALLED = True
except ImportError:
    sync_playwright = None
    PLAYWRIGHT_INSTALLED = False

ENABLE_PLAYWRIGHT_ENV = os.getenv("ENABLE_PLAYWRIGHT", "true").lower() in ("1", "true", "yes")
PLAYWRIGHT_AVAILABLE = PLAYWRIGHT_INSTALLED and ENABLE_PLAYWRIGHT_ENV

NO_RESULTS_PATTERNS = [
    re.compile(r"\bno results found\b"),
    re.compile(r"\bno products found\b"),
    re.compile(r"\bno results for\b"),
    re.compile(r"\bnothing found\b"),
    re.compile(r"(?<!\d)0\s+results\b"),
]

STOP_WORDS = {"the", "and", "for", "with", "from", "pin", "ohm", "pack", "pcs", "module"}


def _query_tokens(query: str) -> list[str]:
    tokens = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) >= 2 and t not in STOP_WORDS]
    return tokens or [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) >= 2]


def _match_score(query: str, title: str, url: str = "") -> float:
    q = query.strip().lower()
    haystack = f"{title} {url}".lower()
    if q and q in title.lower():
        return 1.0
    tokens = _query_tokens(query)
    if not tokens:
        return 0.5
    hits = sum(
        1 for tok in tokens
        if re.search(rf"(?<![a-z0-9.]){re.escape(tok)}(?![a-z0-9.])", haystack)
    )
    return round(hits / len(tokens), 2)


def _normalize_host(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


_SELECTED_CHANNEL: str | None = None
_CHANNEL_RESOLVED = False


def _launch_browser(p):
    """Launches Playwright using bundled Chromium, falling back to system Edge or Chrome."""
    global _SELECTED_CHANNEL, _CHANNEL_RESOLVED
    candidates = [_SELECTED_CHANNEL] if _CHANNEL_RESOLVED else [None, "msedge", "chrome"]
    last_err = None
    for ch in candidates:
        try:
            browser = (
                p.chromium.launch(headless=True)
                if ch is None
                else p.chromium.launch(headless=True, channel=ch)
            )
            _SELECTED_CHANNEL = ch
            _CHANNEL_RESOLVED = True
            return browser
        except Exception as e:
            last_err = e
    raise RuntimeError(
        "No compatible browser found for Playwright. "
        "Install Microsoft Edge, Google Chrome, or run 'playwright install chromium'. "
        f"Last error: {last_err}"
    )


def _playwright_navigate(page, url: str, wait_for_products: bool = False) -> tuple[int, str, str]:
    resp = page.goto(url, wait_until="domcontentloaded", timeout=25000)
    status = resp.status if resp else 0
    # Do not wait on error or bot-verification pages
    if status >= 400 or "just a moment" in (page.title() or "").lower():
        return status, page.url, page.content()
    if wait_for_products:
        # Wait until a product link appears outside header/nav/footer
        try:
            page.wait_for_function(
                """() => {
                    const links = document.querySelectorAll("a[href*='/product/'], a[href*='/products/']");
                    for (const a of links) {
                        if (!a.closest("header, nav, footer, .site-header, .site-footer")) return true;
                    }
                    return false;
                }""",
                timeout=10000,
            )
        except Exception:
            try:
                page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:
                pass
    else:
        try:
            page.wait_for_selector(
                "h1, button[name='add'], button.single_add_to_cart_button",
                timeout=8000,
            )
        except Exception:
            pass
    page.wait_for_timeout(350)
    return status, page.url, page.content()


class BrowserSession:
    """Reusable single-thread Playwright browser session (avoids launching Chromium/Edge per part)."""

    def __init__(self):
        self._ex: ThreadPoolExecutor | None = None
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None

    def _ensure_page_on_worker(self):
        if self._page is None:
            self._pw = sync_playwright().start()
            self._browser = _launch_browser(self._pw)
            self._context = self._browser.new_context(user_agent=HEADERS["User-Agent"])
            self._page = self._context.new_page()
        return self._page

    def fetch(self, url: str, wait_for_products: bool = False) -> tuple[int, str, str]:
        if not PLAYWRIGHT_AVAILABLE or sync_playwright is None:
            raise RuntimeError("Playwright is unavailable on this host.")
        if self._ex is None:
            self._ex = ThreadPoolExecutor(max_workers=1)

        def _work():
            page = self._ensure_page_on_worker()
            return _playwright_navigate(page, url, wait_for_products=wait_for_products)

        return self._ex.submit(_work).result()

    def close(self):
        if self._ex is None:
            return

        def _teardown():
            for obj in (self._context, self._browser):
                try:
                    if obj is not None:
                        obj.close()
                except Exception:
                    pass
            try:
                if self._pw is not None:
                    self._pw.stop()
            except Exception:
                pass
            self._page = None
            self._context = None
            self._browser = None
            self._pw = None

        try:
            self._ex.submit(_teardown).result(timeout=10)
        except Exception:
            pass
        self._ex.shutdown(wait=False)
        self._ex = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def _playwright_fetch(
    url: str,
    wait_for_products: bool = False,
    session: BrowserSession | None = None,
) -> tuple[int, str, str]:
    """Runs Playwright via a shared BrowserSession when given, else a one-shot worker thread."""
    if not PLAYWRIGHT_AVAILABLE or sync_playwright is None:
        raise RuntimeError("Playwright is unavailable on this host.")
    if session is not None:
        return session.fetch(url, wait_for_products=wait_for_products)

    def _run():
        with sync_playwright() as p:
            browser = _launch_browser(p)
            context = browser.new_context(user_agent=HEADERS["User-Agent"])
            page = context.new_page()
            try:
                return _playwright_navigate(page, url, wait_for_products=wait_for_products)
            finally:
                browser.close()

    with ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(_run).result()


def _fetch_html(
    url: str,
    logs: list[str],
    wait_for_products: bool = False,
    allow_playwright: bool = True,
    session: BrowserSession | None = None,
) -> tuple[str, str, bool]:
    """Tries fast httpx first; falls back to Playwright only when available and enabled."""
    try:
        with httpx.Client(headers=HEADERS, timeout=12.0, follow_redirects=True) as client:
            resp = client.get(url)
            if resp.status_code == 200 and "Just a moment..." not in resp.text:
                return str(resp.url), resp.text, False
            logs.append(f"httpx got {resp.status_code} on {url}")
    except Exception as e:
        logs.append(f"httpx error ({e}) on {url}")

    if not allow_playwright or not PLAYWRIGHT_AVAILABLE:
        reason = "disabled" if not allow_playwright else "not installed on this host"
        logs.append(f"Playwright fallback skipped ({reason}) for {url}")
        return url, "", False

    try:
        status, final_url, html = _playwright_fetch(
            url, wait_for_products=wait_for_products, session=session
        )
        if status >= 400 or "Just a moment..." in html:
            logs.append(f"Blocked / security check (HTTP {status}) on {final_url}")
            return final_url, "", True
        logs.append(f"Playwright got {status} on {final_url}")
        return final_url, html if status == 200 else "", True
    except Exception as e:
        logs.append(f"Playwright error on {url}: {e}")
        return url, "", True


def build_shopify_cart_url(base_url: str, permalink_items: list[tuple[str, int]]) -> str | None:
    """Builds an official Shopify Cart Permalink URL that pre-fills items and quantities."""
    valid = [(str(vid).strip(), int(qty)) for vid, qty in permalink_items if vid and int(qty) > 0]
    if not valid:
        return None
    base = base_url.rstrip("/")
    items_part = ",".join(f"{vid}:{qty}" for vid, qty in valid)
    return f"{base}/cart/{items_part}"


def fetch_product_by_url(
    vendor_key: str,
    url: str,
    query: str = "",
    allow_playwright: bool = True,
    session: BrowserSession | None = None,
    logs: list[str] | None = None,
) -> ProductOption | None:
    """Fetches a single product's live price, stock, pack size, and variant_id from its URL."""
    if logs is None:
        logs = []
    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        return None

    # Fast Shopify .js lookup when URL contains /products/
    if "/products/" in clean_url:
        prod_url = clean_url.split("?")[0].split("#")[0].rstrip("/")
        try:
            with httpx.Client(headers=HEADERS, timeout=12.0, follow_redirects=True) as client:
                r = client.get(f"{prod_url}.js")
                if r.status_code == 200:
                    p_js = r.json()
                    variants = p_js.get("variants") or []
                    avail_variants = [v for v in variants if v.get("available") is True]
                    title = str(p_js.get("title") or "Unknown Product")
                    chosen_v = avail_variants[0] if avail_variants else (variants[0] if variants else None)
                    raw_p = chosen_v.get("price") if chosen_v else p_js.get("price")
                    price = (raw_p / 100.0) if isinstance(raw_p, (int, float)) else parse_price(str(raw_p or 0))
                    in_stock = bool(avail_variants) or (not variants and p_js.get("available") is True)
                    vid = str(chosen_v.get("id")) if (chosen_v and chosen_v.get("id")) else None
                    return ProductOption(
                        vendor=vendor_key,
                        title=title,
                        url=prod_url,
                        in_stock=in_stock,
                        stock_note="In Stock" if in_stock else "Sold Out",
                        unit_price=price,
                        pack_qty=detect_pack_qty(title),
                        match_score=score_candidate(query or title, title, prod_url),
                        variant_id=vid,
                    )
        except Exception as e:
            logs.append(f"[{vendor_key}] .js URL lookup failed: {e}")

    final_url, html, _ = _fetch_html(clean_url, logs, allow_playwright=allow_playwright, session=session)
    if not html:
        return None
    return _parse_product_page(vendor_key, final_url, BeautifulSoup(html, "html.parser"), query or clean_url)


def search_vendor(
    vendor_key: str,
    vendor_cfg: dict,
    query: str,
    max_results: int = 4,
    logs: list[str] | None = None,
    allow_playwright: bool = True,
    session: BrowserSession | None = None,
    footprint: str = "",
) -> list[ProductOption]:
    if logs is None:
        logs = []

    platform = vendor_cfg.get("platform_hint", "generic")
    if platform == "shopify":
        results = _search_shopify_suggest(
            vendor_key,
            vendor_cfg,
            query,
            max_results,
            logs,
            allow_playwright=allow_playwright,
            session=session,
            footprint=footprint,
        )
        if results:
            return results

    return _search_html_and_inspect(
        vendor_key,
        vendor_cfg,
        query,
        max_results,
        logs,
        allow_playwright=allow_playwright,
        session=session,
        footprint=footprint,
    )


def _search_shopify_suggest(
    vendor_key: str,
    cfg: dict,
    query: str,
    max_results: int,
    logs: list[str],
    allow_playwright: bool = True,
    session: BrowserSession | None = None,
    footprint: str = "",
) -> list[ProductOption]:
    base = cfg["base_url"].rstrip("/")
    suggest_url = f"{base}/search/suggest.json?q={quote_plus(query)}&resources[type]=product&resources[limit]={max_results}"
    options: list[ProductOption] = []

    try:
        with httpx.Client(headers=HEADERS, timeout=12.0, follow_redirects=True) as client:
            resp = client.get(suggest_url)
            if resp.status_code != 200:
                logs.append(f"[{vendor_key}] suggest.json HTTP {resp.status_code}")
                return []

            products = resp.json().get("resources", {}).get("results", {}).get("products", [])
            logs.append(f"[{vendor_key}] suggest.json returned {len(products)} items for '{query}'")

            for p in products[:max_results]:
                raw_path = p.get("url", "").split("?")[0].rstrip("/")
                prod_url = urljoin(base, raw_path)
                in_stock = False
                stock_note = "Unverified"
                price = parse_price(str(p.get("price", "0")))

                # Use Shopify's .js Ajax Product API (unlike .json, it includes variant `available` booleans & IDs; prices are in paise/cents)
                variant_id = None
                p_js_resp = client.get(f"{prod_url}.js")
                parsed_from_js = False
                if p_js_resp.status_code == 200:
                    try:
                        p_js = p_js_resp.json()
                        variants = p_js.get("variants") or []
                        avail_variants = [v for v in variants if v.get("available") is True]
                        if avail_variants:
                            in_stock = True
                            stock_note = "In Stock"
                            chosen_v = avail_variants[0]
                            raw_p = chosen_v.get("price")
                            price = (raw_p / 100.0) if isinstance(raw_p, (int, float)) else parse_price(str(raw_p or price))
                            variant_id = str(chosen_v.get("id")) if chosen_v.get("id") else None
                            parsed_from_js = True
                        elif p_js.get("available") is True:
                            in_stock = True
                            stock_note = "In Stock"
                            raw_p = p_js.get("price")
                            price = (raw_p / 100.0) if isinstance(raw_p, (int, float)) else parse_price(str(raw_p or price))
                            if variants and variants[0].get("id"):
                                variant_id = str(variants[0]["id"])
                            parsed_from_js = True
                        elif variants or "available" in p_js:
                            in_stock = False
                            stock_note = "Sold Out"
                            if variants and variants[0].get("id"):
                                variant_id = str(variants[0]["id"])
                            parsed_from_js = True
                    except Exception as e:
                        logs.append(f"[{vendor_key}] .js parse failed for {prod_url}: {e}")

                if not parsed_from_js:
                    # Fallback to HTML check if .js endpoint is restricted or malformed
                    _, html, _ = _fetch_html(prod_url, logs, allow_playwright=allow_playwright, session=session)
                    if html:
                        opt = _parse_product_page(vendor_key, prod_url, BeautifulSoup(html, "html.parser"), query, footprint=footprint)
                        if opt:
                            options.append(opt)
                            continue

                title = p.get("title", "Unknown")
                options.append(
                    ProductOption(
                        vendor=vendor_key,
                        title=title,
                        url=prod_url,
                        in_stock=in_stock,
                        stock_note=stock_note,
                        unit_price=price,
                        pack_qty=detect_pack_qty(title),
                        match_score=score_candidate(query, title, prod_url, footprint),
                        variant_id=variant_id,
                    )
                )
    except Exception as e:
        logs.append(f"[{vendor_key}] Shopify suggest failed: {e}")
        return []
    # Keep exact/token-matched listings ahead of fuzzy wrong-value suggestions
    options.sort(key=lambda o: -o.match_score)
    return options


def _extract_product_links(soup: BeautifulSoup, base_url: str) -> list[str]:
    """Theme-agnostic product link finder: matches /product/ or /products/ outside nav/footer."""
    # Remove header, nav, footer, cart drawers, and related/recommended blocks
    clean_soup = BeautifulSoup(str(soup), "html.parser")
    for tag in clean_soup.select(
        "header, nav, footer, .site-header, .site-footer, "
        ".cart-drawer, #cart-drawer, .recommended-products, .related-products, .upsells"
    ):
        tag.decompose()

    base_host = _normalize_host(base_url)
    links = []
    for a in clean_soup.find_all("a", href=True):
        raw_href = a.get("href")
        if not isinstance(raw_href, str):
            continue
        href = raw_href.split("?")[0].split("#")[0]
        full = urljoin(base_url, href)
        if _normalize_host(full) != base_host:
            continue

        is_product = (
            "/product/" in full
            or "/products/" in full
        )
        # Exclude category/collection pages
        if is_product and "/collections/" not in full and "/product-category/" not in full:
            if full not in links:
                links.append(full)
    return links


def _is_no_results_page(soup: BeautifulSoup) -> bool:
    main = soup.select_one("main, #MainContent, .search-results, .woocommerce-info") or soup
    text = main.get_text(" ", strip=True).lower()
    return any(pat.search(text) for pat in NO_RESULTS_PATTERNS)


def _search_html_and_inspect(
    vendor_key: str,
    cfg: dict,
    query: str,
    max_results: int,
    logs: list[str],
    allow_playwright: bool = True,
    session: BrowserSession | None = None,
    footprint: str = "",
) -> list[ProductOption]:
    search_url = cfg["search_url"].format(query=quote_plus(query))
    final_url, html, used_playwright = _fetch_html(
        search_url, logs, wait_for_products=True, allow_playwright=allow_playwright, session=session
    )

    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    links = _extract_product_links(soup, cfg["base_url"])

    # If httpx got 200 but JS rendered empty results, retry once with Playwright
    if (
        allow_playwright
        and PLAYWRIGHT_AVAILABLE
        and not used_playwright
        and not links
        and not extract_json_ld_product(soup)
        and not _is_no_results_page(soup)
    ):
        logs.append(f"[{vendor_key}] 0 links in raw HTML -> retrying with Playwright for JS search")
        try:
            status, final_url, pw_html = _playwright_fetch(
                search_url, wait_for_products=True, session=session
            )
            if status >= 400 or "Just a moment..." in pw_html:
                logs.append(f"[{vendor_key}] Blocked / security check (HTTP {status}) on {final_url}")
                return []
            logs.append(f"[{vendor_key}] Playwright retry HTTP {status} on {final_url}")
            if status == 200 and pw_html:
                html = pw_html
                soup = BeautifulSoup(html, "html.parser")
                links = _extract_product_links(soup, cfg["base_url"])
        except Exception as e:
            logs.append(f"[{vendor_key}] Playwright retry failed: {e}")

    # Direct redirect to a single product page
    is_single_product = (
        "/product/" in final_url
        or "/products/" in final_url
        or (not links and bool(extract_json_ld_product(soup)))
    )
    if is_single_product:
        opt = _parse_product_page(vendor_key, final_url, soup, query, footprint=footprint)
        return [opt] if opt else []

    if _is_no_results_page(soup):
        logs.append(f"[{vendor_key}] Search page reported no results for '{query}'")
        return []

    logs.append(f"[{vendor_key}] Found {len(links)} product links for '{query}'")

    # Prefer links that actually match query tokens when inspecting HTML search results
    tokens = _query_tokens(query)
    options: list[ProductOption] = []
    for link in links[:max_results]:
        _, p_html, _ = _fetch_html(link, logs, allow_playwright=allow_playwright, session=session)
        if p_html:
            opt = _parse_product_page(vendor_key, link, BeautifulSoup(p_html, "html.parser"), query, footprint=footprint)
            if not opt:
                continue
            if tokens and _match_score(query, opt.title, opt.url) <= 0.0:
                logs.append(f"[{vendor_key}] Skipping unrelated result: {opt.title[:60]}")
                continue
            options.append(opt)
    options.sort(key=lambda o: -o.match_score)
    return options


def _parse_product_page(
    vendor_key: str,
    url: str,
    soup: BeautifulSoup,
    query: str,
    footprint: str = "",
) -> ProductOption | None:
    json_ld = extract_json_ld_product(soup)
    title_el = soup.select_one("h1.product_title, h1.product__title, h1")
    title = json_ld.get("name") or (title_el.get_text(strip=True) if title_el else "Unknown Product")

    offers = extract_json_ld_offer(json_ld)
    price = parse_price(str(offers.get("price", "")))
    if price <= 0:
        price_el = soup.select_one("p.price ins .amount, p.price .amount, .price .money, .price-item--regular, .product-price")
        price = parse_price(price_el.get_text(strip=True) if price_el else "")

    in_stock, stock_note = check_strict_stock(soup, json_ld)

    tiers: list[PriceTier] = []
    for row in soup.select(".wdr_table tr, .qty-discount-table tr, table.tier-pricing tr"):
        cols = [c.get_text(strip=True) for c in row.select("td")]
        if len(cols) >= 2:
            qty_nums = [int(s) for s in cols[0].replace("+", " ").split() if s.isdigit()]
            tier_price = parse_price(cols[1])
            if qty_nums and tier_price > 0:
                tiers.append(PriceTier(min_qty=qty_nums[0], unit_price=tier_price))

    return ProductOption(
        vendor=vendor_key,
        title=title,
        url=url,
        in_stock=in_stock,
        stock_note=stock_note,
        unit_price=price,
        pack_qty=detect_pack_qty(title),
        price_tiers=sorted(tiers, key=lambda t: t.min_qty),
        match_score=score_candidate(query, title, url, footprint),
    )