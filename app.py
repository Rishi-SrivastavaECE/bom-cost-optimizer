import json
import os
import re
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
import httpx
import pandas as pd
import streamlit as st
from config import (
    APP_VERSION,
    GITHUB_RELEASES_API,
    LINKS,
    MAILERLITE_ACCOUNT_ID,
    MAILERLITE_FORM_ID,
    UPDATE_MANIFEST_URL,
    VENDORS,
)
from models import BOMItem, PriceTier, ProductOption
from scrapers.base import check_candidate_warnings, pick_best_candidate
from scrapers.generic_store import (
    BrowserSession,
    PLAYWRIGHT_AVAILABLE,
    build_shopify_cart_url,
    fetch_product_by_url,
    search_vendor,
)
from diagnostics import (
    build_histogram_df,
    compute_series_stats,
    diagnose_vendor_trials,
    run_bom_trials,
    run_single_query_trials,
)
from optimizer import compare_combinations, optimize_bom

APP_MODE = os.getenv(
    "APP_MODE",
    "desktop" if getattr(sys, "frozen", False) else ("demo" if not PLAYWRIGHT_AVAILABLE else "local"),
).lower()
IS_DESKTOP = APP_MODE == "desktop"

def _parse_ver_tuple(tag: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", tag or "")
    return tuple(int(x) for x in nums[:3]) if nums else (0,)


@st.cache_data(ttl=21600, show_spinner=False)
def _check_latest_release(manifest_url: str, fallback_api_url: str) -> tuple[str | None, str | None]:
    # Prefer public version.json manifest; fall back to GitHub Releases API
    if manifest_url:
        try:
            r = httpx.get(manifest_url, timeout=3.0, follow_redirects=True)
            if r.status_code == 200:
                data = r.json()
                ver = data.get("version") or data.get("tag_name")
                url = data.get("download_url") or data.get("html_url")
                if ver:
                    return str(ver), url
        except Exception:
            pass
    try:
        r = httpx.get(fallback_api_url, timeout=3.0, headers={"Accept": "application/vnd.github+json"})
        if r.status_code == 200:
            data = r.json()
            return data.get("tag_name"), data.get("html_url")
    except Exception:
        pass
    return None, None


MAILERLITE_EMBED_HTML = f"""<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<style>
  body {{ margin: 0; padding: 8px; background: transparent; font-family: Inter, system-ui, sans-serif; }}
</style>
<!-- MailerLite Universal -->
<script>
    (function(w,d,e,u,f,l,n){{w[f]=w[f]||function(){{(w[f].q=w[f].q||[])
    .push(arguments);}},l=d.createElement(e),l.async=1,l.src=u,
    n=d.getElementsByTagName(e)[0],n.parentNode.insertBefore(l,n);}})
    (window,document,'script','https://assets.mailerlite.com/js/universal.js','ml');
    ml('account', '{MAILERLITE_ACCOUNT_ID}');
</script>
<!-- End MailerLite Universal -->
</head>
<body>
  <div class="ml-embedded" data-form="{MAILERLITE_FORM_ID}"></div>
</body>
</html>"""


PREFS_PATH = Path(os.getenv("BOM_PREFS_PATH") or (Path.home() / ".siliconpen_bom_prefs.json"))
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
LOGO_PATH = ASSETS_DIR / "logo.png"


def _load_prefs() -> dict:
    try:
        if PREFS_PATH.exists():
            return json.loads(PREFS_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"open_count": 0, "subscribed": False}


def _save_prefs(prefs: dict) -> None:
    try:
        PREFS_PATH.write_text(json.dumps(prefs), encoding="utf-8")
    except Exception:
        pass


@st.dialog("Stay updated with Silicon Pen", width="medium")
def show_subscribe_dialog():
    st.markdown(
        "Enjoying this free BOM tool? Join **The SiliconPen Dispatch** for practical electronics guides, "
        "KiCad tips, and updates when new stores & cart automation drop."
    )
    st.iframe(
        MAILERLITE_EMBED_HTML,
        height=340,
        width="stretch",
        alt="Subscribe to Silicon Pen newsletter form",
    )
    st.caption(
        f"Form not loading (e.g., ad blocker)? Visit [siliconpen.com]({LINKS['website']})."
    )
    # Keep dismiss subtle and below the subscribe form; also let existing subscribers stop reminders forever
    c_later, c_done = st.columns([1, 1])
    if c_later.button("Maybe later", key="ml_dismiss_btn", type="tertiary"):
        st.session_state["ml_prompt_seen"] = True
        st.rerun()
    if c_done.button("I already subscribed", key="ml_subscribed_btn", type="tertiary"):
        prefs = _load_prefs()
        prefs["subscribed"] = True
        _save_prefs(prefs)
        st.session_state["ml_prompt_seen"] = True
        st.rerun()


def _serialize_session(bom_df: pd.DataFrame, bom_items: list[BOMItem], candidates_map: dict, custom_vendors: dict) -> bytes:
    payload = {
        "edition": "free",
        "version": APP_VERSION,
        "bom_df": bom_df.to_dict(orient="records"),
        "custom_vendors": custom_vendors,
        "bom_items": [
            {
                "row_id": it.row_id,
                "name": it.name,
                "mpn": it.mpn,
                "quantity": it.quantity,
                "footprint": it.footprint,
                "selected_options": {vk: asdict(opt) for vk, opt in it.selected_options.items()},
            }
            for it in bom_items
        ],
        "candidates_map": {
            str(rid): {vk: [asdict(opt) for opt in opts] for vk, opts in vmap.items()}
            for rid, vmap in candidates_map.items()
        },
    }
    return json.dumps(payload, indent=2).encode("utf-8")


def _dict_to_option(d: dict) -> ProductOption:
    tiers = [PriceTier(**t) for t in d.get("price_tiers", [])]
    return ProductOption(
        vendor=d["vendor"],
        title=d["title"],
        url=d["url"],
        in_stock=d["in_stock"],
        stock_note=d["stock_note"],
        unit_price=d["unit_price"],
        pack_qty=d.get("pack_qty", 1),
        price_tiers=tiers,
        moq=d.get("moq", 1),
        match_score=d.get("match_score", 0.0),
        variant_id=d.get("variant_id"),
    )


def _restore_session(raw_bytes: bytes) -> dict:
    data = json.loads(raw_bytes.decode("utf-8"))
    bom_df = pd.DataFrame(data.get("bom_df", []))
    custom_vendors = data.get("custom_vendors", {})
    bom_items = [
        BOMItem(
            row_id=it["row_id"],
            name=it["name"],
            mpn=it.get("mpn", ""),
            quantity=int(it["quantity"]),
            footprint=it.get("footprint", ""),
            selected_options={vk: _dict_to_option(od) for vk, od in it.get("selected_options", {}).items()},
        )
        for it in data.get("bom_items", [])
    ]
    candidates_map = {
        int(rid): {vk: [_dict_to_option(od) for od in opts] for vk, opts in vmap.items()}
        for rid, vmap in data.get("candidates_map", {}).items()
    }
    return {
        "bom_df": bom_df,
        "custom_vendors": custom_vendors,
        "bom_items": bom_items,
        "candidates_map": candidates_map,
    }


st.set_page_config(
    page_title=(
        f"Silicon Pen BOM Studio · Free"
        if IS_DESKTOP
        else "Silicon Pen BOM Studio (Demo)"
    ),
    page_icon=str(LOGO_PATH) if LOGO_PATH.exists() else None,
    layout="wide",
)

# Check for newer GitHub Release in desktop mode (cached 6h, fast 3s timeout)
if IS_DESKTOP:
    latest_tag, latest_url = _check_latest_release(UPDATE_MANIFEST_URL, GITHUB_RELEASES_API)
    if latest_tag and _parse_ver_tuple(latest_tag) > _parse_ver_tuple(APP_VERSION):
        st.info(
            f"A newer version (**{latest_tag}**) is available! You are running `v{APP_VERSION}`. "
            f"[Download the update]({latest_url or LINKS['windows_exe']}).",
            title="Update available",
        )

# Smart non-nagging subscribe reminder: opens 1, 4, 7, ... unless already subscribed
if st.session_state.pop("open_subscribe_modal", False):
    show_subscribe_dialog()
elif not st.session_state.get("ml_prompt_seen", False):
    st.session_state["ml_prompt_seen"] = True
    prefs = _load_prefs()
    prefs["open_count"] = int(prefs.get("open_count", 0)) + 1
    _save_prefs(prefs)
    if not prefs.get("subscribed", False) and ((prefs["open_count"] - 1) % 3 == 0):
        show_subscribe_dialog()

h_logo, h_title = st.columns([0.5, 5.5], vertical_alignment="center")
if LOGO_PATH.exists():
    h_logo.image(str(LOGO_PATH), width=52, alt="Silicon Pen BOM Studio logo")
h_title.title(
    "Silicon Pen BOM Studio"
    if IS_DESKTOP
    else "Silicon Pen BOM Studio (DEMO)"
)
st.markdown(
    f"Built by **Rishi Srivastava** · [Silicon Pen]({LINKS['website']}) — "
    "Upload a KiCad or custom BOM CSV/Excel file to compare live prices across electronics stores "
    "and compute the cheapest multi-site cart including shipping, GST, and pack sizes."
)

if IS_DESKTOP:
    st.warning(
        "Running in **local desktop mode** (uses your installed browser for JS-rendered stores like **Robu.in**). "
        "Live-scraped results may include fuzzy/wrong matches (wrong value, SMD vs through-hole, or assortment kits) "
        "and store prices/stock change frequently. "
        "**You MUST cross-check every part, value, package, pack size, stock status, and price before ordering.**",
        title="Desktop mode — manual cross-check required",
    )
    dc1, dc2, dc3 = st.columns(3)
    dc1.link_button("Check for Updates", LINKS["windows_exe"], type="secondary", icon=":material/update:", width="stretch")
    dc2.link_button("Store Survey", LINKS["store_survey"], type="secondary", icon=":material/rate_review:", width="stretch")
    dc3.link_button("Visit Silicon Pen", LINKS["website"], type="secondary", icon=":material/open_in_new:", width="stretch")
elif not PLAYWRIGHT_AVAILABLE:
    st.warning(
        "This hosted web app is a **DEMO**. The hosting platform limits headless-browser scraping and "
        "triggers bot protection on some stores (such as **Robu.in**), so certain stores may return **0 results** "
        "and you **might not get the absolute cheapest price**. "
        "However, **if your selected stores aren't limited** (for example, Shopify-based stores like Robocraze, "
        "Quartz Components, MakerBazar, or Tomson Electronics), **it may still work well for you online**. "
        "For full store coverage and control, use the local options below. "
        "**You MUST cross-check every part, value, package, pack size, stock status, and price before ordering.**",
        title="DEMO — hosted limits apply (manual cross-check required)",
    )
else:
    st.warning(
        "This is a **DEMO / preview** of the live optimizer. Live-scraped results may include fuzzy/wrong matches "
        "(wrong value, SMD vs through-hole, or assortment kits) and prices/stock change frequently. "
        "**You MUST cross-check every part, value, package, pack size, stock status, and price before ordering.**",
        title="Manual cross-check required before ordering",
    )

if not IS_DESKTOP:
    # --- ACTION CARDS (Free App / GitHub / Paid Pro / Store Survey) ---
    with st.container(border=True):
        st.subheader("Get the App, Go Pro, or Suggest a Store")
        lc1, lc2, lc3, lc4 = st.columns(4)
        with lc1:
            with st.container(border=True):
                st.markdown("**GitHub (Free)**")
                st.caption("Open-source repo, Playwright support, and `.bat` launcher.")
                st.link_button(
                    "Open GitHub Repo",
                    LINKS["github_repo"],
                    type="primary",
                    icon=":material/code:",
                    width="stretch",
                )
        with lc2:
            with st.container(border=True):
                st.markdown("**Free App (.exe)**")
                st.caption("Standalone Windows app with no Python or Git needed.")
                st.link_button(
                    "Download Free App",
                    LINKS["windows_exe"],
                    type="primary",
                    icon=":material/download:",
                    width="stretch",
                )
        with lc3:
            with st.container(border=True):
                st.markdown("**Paid Pro (Soon)**")
                st.caption("Guided UI, local lab inventory, BOM history & cart automation.")
                st.link_button(
                    "Get Notified",
                    LINKS["website"],
                    type="secondary",
                    icon=":material/star:",
                    width="stretch",
                )
        with lc4:
            with st.container(border=True):
                st.markdown("**Store Survey**")
                st.caption("Share your country and trusted local component websites.")
                st.link_button(
                    "Open Store Survey",
                    LINKS["store_survey"],
                    type="primary",
                    icon=":material/rate_review:",
                    width="stretch",
                )

        with st.expander("How to submit the Store Survey (1 minute, no coding needed)"):
            st.markdown(
                "1. Click **Open Store Survey** above *(GitHub will ask you to sign in or create a free account — takes ~30 seconds)*.\n"
                "2. You'll see a ready-made text box with simple prompts — just type next to each line:\n"
                "   - **Country/Region:** *(e.g., India, USA, UK, Germany)*\n"
                "   - **Trusted Store Name:** *(e.g., MakerBazar)*\n"
                "   - **Store URL:** *(e.g., `https://makerbazar.in`)*\n"
                "   - **Approx. Shipping Cost:** *(e.g., ₹60 flat, free above ₹999)*\n"
                "   - **Prices include tax?:** *(Yes / No)*\n"
                "3. Scroll down and click the green **Submit new issue** button. Done!"
            )
            st.caption("No account or want a simpler form? You can also reach out via [siliconpen.com](https://www.siliconpen.com).")

SAMPLE_BOM_ROWS = [
    {"Designator": "U1", "Quantity": 1, "Value": "NE555P", "MPN": "NE555P", "Description": "Timer IC PDIP-8", "Footprint": "Package_DIP:DIP-8_W7.62mm"},
    {"Designator": "U2", "Quantity": 1, "Value": "LM358", "MPN": "LM358", "Description": "Dual Op-Amp", "Footprint": "Package_DIP:DIP-8_W7.62mm"},
    {"Designator": "R1, R2", "Quantity": 2, "Value": "10k", "MPN": "", "Description": "Resistor 10k", "Footprint": "Resistor_THT:R_Axial_DIN0207"},
    {"Designator": "R3", "Quantity": 1, "Value": "1k", "MPN": "", "Description": "Resistor 1k", "Footprint": "Resistor_THT:R_Axial_DIN0207"},
    {"Designator": "C1", "Quantity": 1, "Value": "220u", "MPN": "", "Description": "Capacitor 220uF", "Footprint": "Capacitor_THT:CP_Radial_D8.0mm"},
    {"Designator": "C2, C3", "Quantity": 2, "Value": "100n", "MPN": "", "Description": "Capacitor 100nF", "Footprint": "Capacitor_THT:C_Disc_D5.0mm"},
    {"Designator": "D1", "Quantity": 1, "Value": "LED", "MPN": "", "Description": "5mm LED", "Footprint": "LED_THT:LED_D5.0mm"},
    {"Designator": "J1", "Quantity": 1, "Value": "Conn_01x02", "MPN": "", "Description": "Screw Terminal", "Footprint": "TerminalBlock:TerminalBlock_bornier-2_P5.08mm"},
]


@st.cache_data(ttl=1800, show_spinner=False)
def _cached_search_dicts(
    vendor_key: str,
    base_url: str,
    search_url: str,
    platform_hint: str,
    query: str,
    max_results: int,
    allow_playwright: bool,
    footprint: str,
) -> list[dict]:
    cfg = {
        "base_url": base_url,
        "search_url": search_url,
        "platform_hint": platform_hint,
    }
    opts = search_vendor(
        vendor_key,
        cfg,
        query,
        max_results=max_results,
        allow_playwright=allow_playwright,
        footprint=footprint,
    )
    return [asdict(o) for o in opts]


def cached_search_vendor(
    vendor_key: str,
    vendor_cfg: dict,
    query: str,
    max_results: int = 5,
    allow_playwright: bool = True,
    session: BrowserSession | None = None,
    footprint: str = "",
) -> list[ProductOption]:
    if session is not None and vendor_cfg.get("platform_hint") != "shopify":
        # Reuse the shared Playwright browser directly for JS-heavy stores (avoids relaunching per part)
        return search_vendor(
            vendor_key,
            vendor_cfg,
            query,
            max_results=max_results,
            allow_playwright=allow_playwright,
            session=session,
            footprint=footprint,
        )
    raw_list = _cached_search_dicts(
        vendor_key=vendor_key,
        base_url=vendor_cfg["base_url"],
        search_url=vendor_cfg["search_url"],
        platform_hint=vendor_cfg.get("platform_hint", "generic"),
        query=query,
        max_results=max_results,
        allow_playwright=allow_playwright,
        footprint=footprint,
    )
    return [_dict_to_option(d) for d in raw_list]

def build_kicad_search_query(row: pd.Series) -> str:
    """Turns raw KiCad columns (Value, Description, Footprint, MPN) into a store-friendly query."""
    mpn = str(row.get("MPN", "") or "").strip()
    if mpn and mpn.lower() != "nan":
        return mpn

    val = str(row.get("Value", "") or "").strip()
    desc = str(row.get("Description", "") or "").lower()
    fp = str(row.get("Footprint", "") or "").lower()

    if "resistor" in desc or fp.startswith("r_"):
        return f"{val} ohm resistor" if val.isdigit() else f"{val} resistor"
    if "capacitor" in desc or fp.startswith("c_") or fp.startswith("cp_"):
        suffix = "electrolytic capacitor" if "radial" in fp or "cp_" in fp else "capacitor"
        clean_val = f"{val}F" if val.endswith(("u", "n", "p")) else val
        return f"{clean_val} {suffix}"
    if "terminalblock" in fp:
        m = re.search(r"1x(\d+)", val)
        pins = int(m.group(1)) if m else 2
        return f"{pins} pin screw terminal 5.08mm"
    if "pinheader" in fp:
        m = re.search(r"1x(\d+)", val)
        pins = int(m.group(1)) if m else 3
        return f"{pins} pin male header 2.54mm"
    if "led" in desc or "led" in fp:
        return "5mm LED"
    if "potentiometer" in desc or val.upper().startswith("B10K"):
        return "10k potentiometer"
    return val if val else desc

def _parse_int_qty(val) -> int:
    num = pd.to_numeric(val, errors="coerce")
    if pd.isna(num) or num < 1:
        return 1
    return int(round(float(num)))


def _first_present(row: pd.Series, keys: list[str]) -> str:
    for key in keys:
        if key in row.index and pd.notna(row.get(key)):
            s = str(row.get(key)).strip()
            if s and s.lower() != "nan":
                return s
    return ""


# --- SIDEBAR SETTINGS ---
st.sidebar.header("Settings & Stores")
use_bulk_tiers = st.sidebar.checkbox("Enable Bulk Price Breaks (Experimental)", value=False)

if PLAYWRIGHT_AVAILABLE:
    allow_playwright = st.sidebar.checkbox(
        "Use headless browser fallback (Playwright)",
        value=True,
        help="Needed for JS-rendered stores like Robu.in. Uncheck for faster HTTP-only checks.",
    )
else:
    allow_playwright = False
    st.sidebar.caption(
        "Headless browser (Playwright) is unavailable on this host. "
        "Shopify stores work over HTTP; JS/protected stores may return 0 results online."
    )

if st.sidebar.button("Clear Price Cache (30 min TTL)", key="clear_cache_btn"):
    _cached_search_dicts.clear()
    st.sidebar.success("Price cache cleared.")

# Initialize session store for user-added custom stores
if "custom_vendors" not in st.session_state:
    st.session_state["custom_vendors"] = {}

st.sidebar.subheader("Choose Stores (Opt-in / Opt-out)")
st.sidebar.caption("Trusted stores are ON by default. Check any additional store to test it.")
all_vendors = {**VENDORS, **st.session_state["custom_vendors"]}
runtime_vendors = {}

for k, cfg in all_vendors.items():
    is_trusted = cfg.get("trusted", False)
    tag = "Trusted" if is_trusted else "Experimental"
    enabled = st.sidebar.checkbox(
        f"{cfg['display_name']} ({tag})",
        value=is_trusted,
        key=f"enable_{k}",
        help=cfg.get("note", "User-added custom store (untested)."),
    )
    if enabled:
        with st.sidebar.expander(f"Charges: {cfg['display_name']}"):
            ship = st.number_input("Delivery Charge (₹)", value=float(cfg["shipping"]), key=f"ship_{k}")
            free_min = st.number_input("Free Shipping Above (₹, 0=never)", value=float(cfg["free_shipping_min"]), key=f"free_{k}")
            incl_gst = st.checkbox("Prices already include GST", value=cfg["prices_include_gst"], key=f"gst_{k}")
            if k in st.session_state["custom_vendors"]:
                if st.button("Remove custom store", key=f"rm_{k}"):
                    st.session_state["custom_vendors"].pop(k, None)
                    st.rerun()
            runtime_vendors[k] = {**cfg, "shipping": ship, "free_shipping_min": free_min, "prices_include_gst": incl_gst}

# --- EXPERIMENTAL: ADD CUSTOM STORE ---
with st.sidebar.expander("Add Custom Store (Experimental)"):
    st.caption("Untested — works best on Shopify or WooCommerce stores. No guarantee it works right away.")
    cs_name = st.text_input("Store name", placeholder="My Local Store", key="cs_name")
    cs_base = st.text_input("Store homepage URL", placeholder="https://example.com", key="cs_base")
    cs_platform = st.selectbox("Platform hint", ["shopify", "woocommerce", "generic"], key="cs_platform")
    cs_search = st.text_input(
        "Search URL template (optional)",
        placeholder="https://example.com/search?q={query}",
        help="Must contain {query}. Leave blank to auto-build for Shopify or WooCommerce.",
        key="cs_search",
    )
    cs_ship = st.number_input("Delivery Charge (₹)", min_value=0.0, value=60.0, key="cs_ship")
    cs_gst = st.checkbox("Prices include GST", value=True, key="cs_gst")
    if st.button("Add Store", key="cs_add_btn"):
        base_clean = cs_base.strip().rstrip("/")
        name_clean = cs_name.strip()
        if not name_clean or not base_clean.startswith(("http://", "https://")):
            st.error("Enter a store name and a full http(s) homepage URL.")
        else:
            search_tmpl = cs_search.strip()
            if not search_tmpl:
                if cs_platform == "shopify":
                    search_tmpl = f"{base_clean}/search?q={{query}}&type=product"
                elif cs_platform == "woocommerce":
                    search_tmpl = f"{base_clean}/?s={{query}}&post_type=product"
                else:
                    search_tmpl = f"{base_clean}/search?q={{query}}"
            if "{query}" not in search_tmpl:
                st.error("Search URL template must contain `{query}`.")
            else:
                slug = re.sub(r"[^a-z0-9]+", "_", name_clean.lower()).strip("_") or "store"
                v_key = f"custom_{slug}"
                st.session_state["custom_vendors"][v_key] = {
                    "display_name": name_clean,
                    "base_url": base_clean,
                    "search_url": search_tmpl,
                    "trusted": False,
                    "shipping": float(cs_ship),
                    "free_shipping_min": 0.0,
                    "gst_rate": 0.18,
                    "prices_include_gst": bool(cs_gst),
                    "platform_hint": cs_platform,
                    "note": "Custom user-added store (untested).",
                }
                st.session_state[f"enable_{v_key}"] = True
                st.success(f"Added {name_clean}!")
                st.rerun()

if not runtime_vendors:
    st.sidebar.warning("Select at least one store above.")

st.sidebar.divider()
if st.sidebar.button("Subscribe to Silicon Pen", key="sb_subscribe_btn", type="primary", icon=":material/mail:", width="stretch"):
    st.session_state["open_subscribe_modal"] = True
    st.rerun()
st.sidebar.markdown(
    f"**About (`v{APP_VERSION}`)**\n\n"
    "Created by **Rishi Srivastava**\n\n"
    f"[siliconpen.com]({LINKS['website']}) — Electronics & embedded systems guides from first principles."
)

# --- DIAGNOSTIC PANEL (outside the vendor loop) ---
with st.expander("Test Single Search & Scraper Diagnostics"):
    test_q = st.text_input("Test query", value="NE555P", key="diag_query")
    if st.button("Run Diagnostic Test", key="diag_run"):
        if not test_q.strip():
            st.warning("Enter a search query first.")
        else:
            diag_logs = []
            for v_key, v_cfg in runtime_vendors.items():
                res = search_vendor(
                    v_key, v_cfg, test_q.strip(), max_results=3, logs=diag_logs, allow_playwright=allow_playwright
                )
                st.write(f"**{v_cfg['display_name']}** -> Found `{len(res)}` results")
                for r in res:
                    pk_note = f", pk {r.pack_qty}" if r.pack_qty > 1 else ""
                    st.write(f"- {'🟢' if r.in_stock else '🔴'} ₹{r.unit_price:.2f} | {r.title} ({r.stock_note}{pk_note}) — {r.url}")
            st.code("\n".join(diag_logs) or "No debug logs.")
# --- STEP 1: DRAG & DROP + SAMPLE + EDITABLE BOM ---
st.header("1. Upload & Fix BOM")
up_col, sample_col, dl_sample_col = st.columns([3, 1, 1], vertical_alignment="bottom")
uploaded = up_col.file_uploader("Drag and drop your BOM file (CSV or Excel)", type=["csv", "xlsx"])
sample_csv_bytes = pd.DataFrame(SAMPLE_BOM_ROWS).to_csv(index=False).encode("utf-8")
if sample_col.button("Try Sample BOM", key="load_sample_bom", width="stretch"):
    sample_clean = []
    for r in SAMPLE_BOM_ROWS:
        s = pd.Series(r)
        sample_clean.append({
            "Include": True,
            "Designator": r["Designator"],
            "Quantity": r["Quantity"],
            "Search_Query": build_kicad_search_query(s),
            "MPN": r["MPN"],
            "Value": r["Value"],
            "Footprint": r["Footprint"],
        })
    st.session_state["bom_df"] = pd.DataFrame(sample_clean)
    st.session_state["loaded_file_id"] = "__sample_bom__"
    st.session_state.pop("bom_items", None)
    st.session_state.pop("opt_result", None)
    st.session_state.pop("opt_comparison", None)

dl_sample_col.download_button(
    "Sample CSV",
    data=sample_csv_bytes,
    file_name="sample_bom.csv",
    mime="text/csv",
    key="dl_sample_bom",
    width="stretch",
)

if uploaded:
    file_id = f"{uploaded.name}_{uploaded.size}"
    if st.session_state.get("loaded_file_id") != file_id:
        raw_df = pd.read_csv(uploaded, encoding="utf-8-sig") if uploaded.name.endswith(".csv") else pd.read_excel(uploaded)

        # Build clean editable table with ALL rows
        clean_rows = []
        for _, r in raw_df.iterrows():
            dnp_val = str(r.get("DNP", "") or "").strip().lower()
            is_dnp = dnp_val in ("1", "true", "yes", "dnp")
            clean_rows.append({
                "Include": not is_dnp,
                "Designator": _first_present(r, ["Designator", "Reference", "Ref"]),
                "Quantity": _parse_int_qty(r.get("Quantity", r.get("Qty", 1))),
                "Search_Query": build_kicad_search_query(r) if "Value" in raw_df.columns else str(r.iloc[0]),
                "MPN": _first_present(r, ["MPN"]),
                "Value": _first_present(r, ["Value"]),
                "Footprint": _first_present(r, ["Footprint"]),
            })
        st.session_state["bom_df"] = pd.DataFrame(clean_rows)
        st.session_state["loaded_file_id"] = file_id

uploaded_session = st.file_uploader(
    "Or reload a saved verified BOM session (.json)",
    type=["json"],
    key="session_uploader",
)
if uploaded_session:
    sid = f"sess_{uploaded_session.name}_{uploaded_session.size}"
    if st.session_state.get("loaded_session_id") != sid:
        try:
            restored = _restore_session(uploaded_session.getvalue())
            st.session_state["bom_df"] = restored["bom_df"]
            st.session_state["custom_vendors"].update(restored["custom_vendors"])
            for vk in restored["custom_vendors"]:
                st.session_state[f"enable_{vk}"] = True
            st.session_state["bom_items"] = restored["bom_items"]
            st.session_state["candidates_map"] = restored["candidates_map"]
            st.session_state["fetch_version"] = st.session_state.get("fetch_version", 0) + 1
            st.session_state["loaded_session_id"] = sid
            st.session_state.pop("opt_result", None)
            st.session_state.pop("opt_comparison", None)
            st.success(f"Restored {len(restored['bom_items'])} verified item(s) from session file.")
        except Exception as e:
            st.error(f"Could not read session file: {e}")

if "bom_df" in st.session_state:
    st.caption("Edit search queries, fix quantities, uncheck DNP items, or add/delete rows below before searching:")
    edited_df = st.data_editor(
        st.session_state["bom_df"],
        num_rows="dynamic",
        width="stretch",
        height=450,  # Shows all rows in a scrollable editor instead of just 5!
        column_config={
            "Include": st.column_config.CheckboxColumn("Buy?", default=True),
            "Quantity": st.column_config.NumberColumn("Qty", min_value=1, step=1),
            "Search_Query": st.column_config.TextColumn("Search Query (Editable)", width="large"),
        },
    )
    st.session_state["bom_df"] = edited_df

    active_df = edited_df[
        (edited_df["Include"] == True) & (edited_df["Search_Query"].fillna("").astype(str).str.strip() != "")
    ].reset_index(drop=True)
    st.info(f"Ready to search **{len(active_df)}** active BOM line items across **{len(runtime_vendors)}** sites (results cached for 30 min).")

    if st.button("Fetch Prices from All Selected Sites", type="primary", disabled=(len(active_df) == 0 or not runtime_vendors)):
        bom_items = []
        candidates_map = {}
        progress = st.progress(0, text="Starting live price fetch...")

        shopify_vendors = {k: v for k, v in runtime_vendors.items() if v.get("platform_hint") == "shopify"}
        other_vendors = {k: v for k, v in runtime_vendors.items() if v.get("platform_hint") != "shopify"}

        def _fetch_one_shopify(v_key, v_cfg, query, footprint):
            return v_key, cached_search_vendor(
                v_key,
                v_cfg,
                query,
                max_results=5,
                allow_playwright=allow_playwright,
                footprint=footprint,
            )

        with BrowserSession() as browser_session:
            total_rows = max(1, len(active_df))
            for idx, row in active_df.iterrows():
                query = str(row["Search_Query"]).strip()
                mpn = "" if pd.isna(row.get("MPN")) else str(row["MPN"]).strip()
                qty = _parse_int_qty(row.get("Quantity", 1))
                designator = "" if pd.isna(row.get("Designator")) else str(row["Designator"]).strip()
                footprint = "" if pd.isna(row.get("Footprint")) else str(row["Footprint"]).strip()
                display_name = f"{query} ({designator})" if designator else query

                progress.progress(idx / total_rows, text=f"Searching '{query}' ({idx + 1}/{total_rows})...")
                item = BOMItem(row_id=idx, name=display_name, mpn=mpn, quantity=qty, footprint=footprint)
                candidates_map[idx] = {}

                # Fetch fast Shopify stores concurrently
                if shopify_vendors:
                    with ThreadPoolExecutor(max_workers=min(4, len(shopify_vendors))) as ex:
                        futs = [
                            ex.submit(_fetch_one_shopify, vk, vc, query, footprint)
                            for vk, vc in shopify_vendors.items()
                        ]
                        for fut in as_completed(futs):
                            vk, results = fut.result()
                            candidates_map[idx][vk] = results
                            best = pick_best_candidate(results, query=query, footprint=footprint)
                            if best:
                                item.selected_options[vk] = best

                # Fetch JS / HTML stores sequentially reusing one shared BrowserSession
                for vk, vc in other_vendors.items():
                    results = cached_search_vendor(
                        vk,
                        vc,
                        query,
                        max_results=5,
                        allow_playwright=allow_playwright,
                        session=browser_session if (allow_playwright and PLAYWRIGHT_AVAILABLE) else None,
                        footprint=footprint,
                    )
                    candidates_map[idx][vk] = results
                    best = pick_best_candidate(results, query=query, footprint=footprint)
                    if best:
                        item.selected_options[vk] = best

                bom_items.append(item)
                progress.progress((idx + 1) / total_rows)

        progress.empty()
        st.session_state["bom_items"] = bom_items
        st.session_state["candidates_map"] = candidates_map
        st.session_state["fetch_version"] = st.session_state.get("fetch_version", 0) + 1
        st.session_state.pop("opt_result", None)
        st.session_state.pop("opt_comparison", None)

# --- STATISTICAL STABILITY TROUBLESHOOTER ---
with st.expander("Statistical Stability Troubleshooter (Test Variance & Trends)"):
    st.caption(
        "Repeats scraping N times to check whether totals jump because of flaky scrapes, "
        "changing result order, or intermittent stock checks — and optionally loads the lowest complete run."
    )
    has_active_bom = False
    _troubleshoot_active_df = pd.DataFrame()
    if "bom_df" in st.session_state and not st.session_state["bom_df"].empty:
        _bdf = st.session_state["bom_df"]
        _troubleshoot_active_df = _bdf[
            (_bdf["Include"] == True) & (_bdf["Search_Query"].fillna("").astype(str).str.strip() != "")
        ].reset_index(drop=True)
        has_active_bom = len(_troubleshoot_active_df) > 0

    mode = st.segmented_control(
        "What to benchmark",
        options=["Single query", "Active BOM"],
        default="Single query",
        key="stat_mode",
    )
    if mode == "Single query":
        sc1, sc2 = st.columns([3, 1], vertical_alignment="bottom")
        stat_q = sc1.text_input("Query to repeat", value="NE555P", key="stat_query")
        stat_n = sc2.number_input("Trials", min_value=2, max_value=25, value=10, step=1, key="stat_n_single")
        if st.button("Run Statistical Trials", key="stat_run_single", disabled=(not runtime_vendors)):
            if not stat_q.strip():
                st.warning("Enter a search query first.")
            else:
                pbar = st.progress(0, text="Starting trials...")
                df_trials = run_single_query_trials(
                    stat_q.strip(),
                    runtime_vendors,
                    num_trials=int(stat_n),
                    max_results=5,
                    progress_cb=lambda frac, msg: pbar.progress(frac, text=msg),
                    allow_playwright=allow_playwright,
                )
                pbar.empty()
                st.session_state["stat_single_df"] = df_trials
                st.session_state["stat_single_query"] = stat_q.strip()

        if "stat_single_df" in st.session_state:
            sdf = st.session_state["stat_single_df"]
            st.subheader(f"Results for `{st.session_state.get('stat_single_query', '')}`")
            diag_df = diagnose_vendor_trials(sdf)
            st.dataframe(diag_df, width="stretch", hide_index=True)

            valid_df = sdf.dropna(subset=["Picked Price (₹)"])
            if not valid_df.empty:
                st.caption("Auto-picked price trend across trials (first in-stock result per store):")
                pivot_df = valid_df.pivot_table(index="Trial", columns="Vendor", values="Picked Price (₹)", aggfunc="first")
                st.line_chart(pivot_df)

                sel_vendor = st.selectbox(
                    "Inspect price distribution for store",
                    options=list(valid_df["Vendor"].unique()),
                    key="stat_hist_vendor",
                )
                v_prices = valid_df[valid_df["Vendor"] == sel_vendor]["Picked Price (₹)"].tolist()
                v_stats = compute_series_stats(v_prices)
                mc = st.columns(5)
                mc[0].metric("Min", f"₹{v_stats['min']:.2f}")
                mc[1].metric("Mean", f"₹{v_stats['mean']:.2f}")
                mc[2].metric("Median", f"₹{v_stats['median']:.2f}")
                mc[3].metric("Max", f"₹{v_stats['max']:.2f}")
                mc[4].metric("Std Dev", f"₹{v_stats['std']:.2f}")
                hist_df = build_histogram_df(v_prices)
                if not hist_df.empty:
                    st.bar_chart(hist_df.set_index("Price Range")["Count"])

            st.caption("Raw trial log:")
            st.dataframe(sdf, width="stretch", hide_index=True)
            st.download_button(
                "Download Trial Log (CSV)",
                data=sdf.to_csv(index=False).encode("utf-8"),
                file_name="single_query_trials.csv",
                mime="text/csv",
                key="stat_dl_single",
            )
    else:
        if not has_active_bom:
            st.info("Upload a BOM in Step 1 first to run repeated full-BOM trials.")
        else:
            bc1, bc2 = st.columns([3, 1], vertical_alignment="bottom")
            bc1.info(
                f"Will run **{len(_troubleshoot_active_df)}** active BOM item(s) across "
                f"**{len(runtime_vendors)}** store(s) per trial (this can take a while)."
            )
            stat_n_bom = bc2.number_input("Trials", min_value=2, max_value=15, value=5, step=1, key="stat_n_bom")
            if st.button("Run Full-BOM Statistical Trials", key="stat_run_bom", disabled=(not runtime_vendors)):
                pbar = st.progress(0, text="Starting full-BOM trials...")
                bom_res = run_bom_trials(
                    _troubleshoot_active_df,
                    runtime_vendors,
                    num_trials=int(stat_n_bom),
                    include_experimental=True,
                    use_bulk_tiers=use_bulk_tiers,
                    max_results=5,
                    parse_qty_fn=_parse_int_qty,
                    progress_cb=lambda frac, msg: pbar.progress(frac, text=msg),
                    allow_playwright=allow_playwright,
                )
                pbar.empty()
                st.session_state["stat_bom_result"] = bom_res

            if "stat_bom_result" in st.session_state:
                bres = st.session_state["stat_bom_result"]
                sum_df = bres["summary_df"]
                var_df = bres["variance_df"]
                best_snap = bres["best_snapshot"]
                totals = sum_df["Total (₹)"].dropna().tolist()
                tstats = compute_series_stats(totals)

                if tstats["count"] > 0:
                    mc = st.columns(5)
                    mc[0].metric("Min Total", f"₹{tstats['min']:.2f}")
                    mc[1].metric("Mean Total", f"₹{tstats['mean']:.2f}")
                    mc[2].metric("Median Total", f"₹{tstats['median']:.2f}")
                    mc[3].metric("Max Total", f"₹{tstats['max']:.2f}")
                    mc[4].metric("Std Dev", f"₹{tstats['std']:.2f}")

                    st.caption("Optimal BOM total across trials:")
                    st.line_chart(sum_df.dropna(subset=["Total (₹)"]).set_index("Trial")["Total (₹)"])

                    hist_df = build_histogram_df(totals)
                    if not hist_df.empty:
                        st.caption("Distribution of optimal BOM totals:")
                        st.bar_chart(hist_df.set_index("Price Range")["Count"])

                if best_snap:
                    st.success(
                        f"Best observed run: **Trial #{best_snap['trial']}** — "
                        f"**₹{best_snap['total']:.2f}** ({best_snap['matched']} matched, {best_snap['missing']} missing)"
                    )
                    if st.button("Load Best Observed Run into Step 2", key="stat_load_best"):
                        st.session_state["bom_items"] = best_snap["bom_items"]
                        st.session_state["candidates_map"] = best_snap["candidates_map"]
                        st.session_state["fetch_version"] = st.session_state.get("fetch_version", 0) + 1
                        st.session_state.pop("opt_result", None)
                        st.session_state.pop("opt_comparison", None)
                        st.rerun()

                st.subheader("Per-Part Variance (Biggest Culprits First)")
                st.dataframe(var_df, width="stretch", hide_index=True)

                st.caption("Per-trial summary:")
                st.dataframe(sum_df, width="stretch", hide_index=True)
                d1, d2 = st.columns(2)
                d1.download_button(
                    "Download Trial Summary (CSV)",
                    data=sum_df.to_csv(index=False).encode("utf-8"),
                    file_name="bom_trials_summary.csv",
                    mime="text/csv",
                    key="stat_dl_bom_sum",
                )
                d2.download_button(
                    "Download Per-Item Log (CSV)",
                    data=bres["item_df"].to_csv(index=False).encode("utf-8"),
                    file_name="bom_trials_items.csv",
                    mime="text/csv",
                    key="stat_dl_bom_items",
                )

# --- STEP 2: VERIFY MATCHES, SET PACK SIZES, OR ADD MANUAL FALLBACK ---
if "bom_items" in st.session_state:
    st.header("2. Verify Matches & Set Pack Sizes")
    bom_items: list[BOMItem] = st.session_state["bom_items"]
    candidates_map = st.session_state["candidates_map"]

    fv = st.session_state.get("fetch_version", 0)
    if "bom_df" in st.session_state:
        st.download_button(
            "Save Verified Session (.json)",
            data=_serialize_session(
                st.session_state["bom_df"],
                bom_items,
                candidates_map,
                st.session_state.get("custom_vendors", {}),
            ),
            file_name="bom_optimizer_session.json",
            mime="application/json",
            key="dl_session_json",
            help="Save all your verified picks, pack sizes, and manual entries to resume later.",
        )

    for item in bom_items:
        in_stock_vendors = [v for v, opt in item.selected_options.items() if opt.in_stock]
        badge = f"✅ {len(in_stock_vendors)} site(s)" if in_stock_vendors else "⚠️ No Stock Found"

        # Strip trailing '(Designator)' for cleaner mismatch checks
        item_query = re.sub(r"\s*\([^)]*\)\s*$", "", item.name).strip() or item.name
        with st.expander(f"{badge} | {item.name} — Need Qty: {item.quantity}", expanded=(len(in_stock_vendors) == 0)):
            for v_key, v_cfg in runtime_vendors.items():
                cands = candidates_map.get(item.row_id, {}).get(v_key, [])

                def _fmt_cand(c: ProductOption) -> str:
                    tags = [c.stock_note]
                    if c.pack_qty > 1:
                        tags.append(f"pk {c.pack_qty}")
                    for w in check_candidate_warnings(item_query, c.title, item.footprint):
                        tags.append(f"⚠ {w}")
                    return f"{'🟢' if c.in_stock else '🔴'} ₹{c.unit_price:.2f} | {c.title[:56]} ({', '.join(tags)})"

                labels = ["-- Skip / Not Available --"] + [_fmt_cand(c) for c in cands] + ["✏️ Enter Manual Price / URL"]

                default_idx = 0
                if v_key in item.selected_options:
                    sel = item.selected_options[v_key]
                    if sel in cands:
                        default_idx = cands.index(sel) + 1
                    elif sel.stock_note == "Manual Entry":
                        default_idx = len(labels) - 1

                c_sel, c_pack = st.columns([4, 1], vertical_alignment="bottom")
                choice = c_sel.selectbox(
                    f"{v_cfg['display_name']}",
                    options=range(len(labels)),
                    format_func=lambda i, _labels=labels: _labels[i],
                    index=default_idx,
                    key=f"sel_{fv}_{item.row_id}_{v_key}",
                )

                if choice == 0:
                    item.selected_options.pop(v_key, None)
                elif choice == len(labels) - 1:
                    prev_manual = item.selected_options.get(v_key)
                    init_p = float(prev_manual.unit_price) if (prev_manual and prev_manual.stock_note == "Manual Entry") else 0.0
                    init_pk = int(prev_manual.pack_qty) if (prev_manual and prev_manual.stock_note == "Manual Entry") else 1
                    init_u = prev_manual.url if (prev_manual and prev_manual.stock_note == "Manual Entry") else ""

                    u_col, u_btn = st.columns([4, 1], vertical_alignment="bottom")
                    m_url = u_col.text_input("Product URL (paste & fetch, or enter manually below)", value=init_u, key=f"mu_{fv}_{item.row_id}_{v_key}")
                    if u_btn.button("Fetch URL", key=f"mfetch_{fv}_{item.row_id}_{v_key}", width="stretch"):
                        fetched = fetch_product_by_url(v_key, m_url, query=item_query, allow_playwright=allow_playwright)
                        if fetched and fetched.unit_price > 0:
                            fetched.stock_note = "Manual Entry"
                            candidates_map.setdefault(item.row_id, {}).setdefault(v_key, []).insert(0, fetched)
                            item.selected_options[v_key] = fetched
                            st.session_state["fetch_version"] = st.session_state.get("fetch_version", 0) + 1
                            st.success(f"Fetched: ₹{fetched.unit_price:.2f} (pk {fetched.pack_qty})")
                            st.rerun()
                        else:
                            st.warning("Could not pull price from that URL — enter it manually below.")

                    col_p, col_pk = st.columns(2)
                    m_price = col_p.number_input("Listing Price (₹)", min_value=0.0, value=init_p, key=f"mp_{fv}_{item.row_id}_{v_key}")
                    m_pack = col_pk.number_input("Pack Qty", min_value=1, value=init_pk, key=f"mpk_{fv}_{item.row_id}_{v_key}")
                    if m_price > 0:
                        item.selected_options[v_key] = ProductOption(
                            vendor=v_key, title=f"{item.name} (Manual)", url=m_url,
                            in_stock=True, stock_note="Manual Entry", unit_price=m_price, pack_qty=int(m_pack)
                        )
                    else:
                        item.selected_options.pop(v_key, None)
                else:
                    chosen_opt = cands[choice - 1]
                    if chosen_opt.in_stock:
                        pack_qty = c_pack.number_input(
                            "Pack Qty", min_value=1, value=chosen_opt.pack_qty,
                            key=f"pk_{fv}_{item.row_id}_{v_key}",
                            help="Set to 10/20/50 if this listing is a pack of multiple resistors/capacitors"
                        )
                        chosen_opt.pack_qty = int(pack_qty)
                        item.selected_options[v_key] = chosen_opt
                    else:
                        st.warning(f"Out of stock ({chosen_opt.stock_note}) — excluded.")
                        item.selected_options.pop(v_key, None)

    # --- STEP 3: MULTI-SITE COMBINATION RESULT ---
    st.header("3. Cheapest Multi-Site Combination")
    if st.button("Calculate Cheapest Combination Across All Sites", type="primary"):
        st.session_state["opt_result"] = optimize_bom(
            bom_items, runtime_vendors, include_experimental=True, use_bulk_tiers=use_bulk_tiers
        )
        st.session_state["opt_comparison"] = compare_combinations(
            bom_items, runtime_vendors, include_experimental=True, use_bulk_tiers=use_bulk_tiers
        )

    if "opt_result" in st.session_state:
        result = st.session_state["opt_result"]
        comparison = st.session_state.get("opt_comparison", {})

        if result.get("unassigned"):
            st.warning(
                f"{len(result['unassigned'])} item(s) had no in-stock match on any site and were left out: "
                + ", ".join(u.name for u in result["unassigned"])
            )

        if result["status"] != "Optimal":
            st.error(f"Optimization status: {result['status']}")
        else:
            st.success(
                f"Cheapest Combined Total across {len(result['carts'])} store(s) "
                f"(incl. Shipping & GST): **₹{result['grand_total']:.2f}**"
            )

            best_single = comparison.get("best_single")
            m1, m2, m3 = st.columns(3)
            m1.metric("Optimal Split Total", f"₹{result['grand_total']:.2f}")
            if best_single:
                savings = best_single["savings"]
                m2.metric(
                    f"Best Single Store ({best_single['display_name']})",
                    f"₹{best_single['total']:.2f}",
                    delta=f"Split saves ₹{savings:.2f}" if savings > 0.01 else "Same as best single store",
                )
            else:
                m2.metric("Best Single Store", "Incomplete", delta="No single site stocks every item", delta_color="off")
            m3.metric("Stores Used", f"{len(result['carts'])} / {len(runtime_vendors)}")

            if result.get("solver"):
                st.caption(f"Solved to exact optimum using {result['solver']}.")

            export_rows = []
            for v_key, cart in result["carts"].items():
                tag = "Trusted" if cart["trusted"] else "EXPERIMENTAL ⚠️"
                gst_note = "" if cart.get("prices_include_gst", True) else f", incl. ₹{cart.get('gst', 0.0):.2f} GST"
                h_col, b_col = st.columns([3, 1], vertical_alignment="bottom")
                h_col.subheader(
                    f"🛒 {cart['display_name']} [{tag}] — Store Total: ₹{cart['total']:.2f} "
                    f"(Parts: ₹{cart['subtotal']:.2f}{gst_note} + Shipping: ₹{cart['shipping']:.2f})"
                )
                v_cfg = runtime_vendors.get(v_key, {})
                cart_url = (
                    build_shopify_cart_url(v_cfg.get("base_url", ""), cart.get("cart_permalink_items", []))
                    if v_cfg.get("platform_hint") == "shopify"
                    else None
                )
                if cart_url:
                    b_col.link_button(
                        f"Open Pre-Filled Cart",
                        cart_url,
                        type="primary",
                        icon=":material/shopping_cart:",
                        width="stretch",
                        help="Opens this store in your browser with the matched items & pack quantities already in the cart. Stops before checkout.",
                    )
                    missing_cnt = cart.get("missing_permalink_count", 0)
                    if missing_cnt > 0:
                        st.caption(f"{missing_cnt} item(s) lacked a Shopify variant ID (e.g., manual entry) — add those from the links below.")
                elif v_cfg.get("platform_hint") != "shopify":
                    b_col.caption("Add via links below (auto cart-fill planned for v2.1)")

                st.dataframe(
                    pd.DataFrame(cart["items"]),
                    width="stretch",
                    column_config={"URL": st.column_config.LinkColumn("Product Link")},
                )
                for line in cart["items"]:
                    export_rows.append({
                        "Store": cart["display_name"],
                        "Store Shipping (₹)": cart["shipping"],
                        "Store Total (₹)": cart["total"],
                        **line,
                    })

            if export_rows:
                st.download_button(
                    "Download Optimized Shopping List (CSV)",
                    data=pd.DataFrame(export_rows).to_csv(index=False).encode("utf-8"),
                    file_name="optimized_bom_carts.csv",
                    mime="text/csv",
                    key="dl_optimized_carts",
                )

            # --- VERIFICATION EXPANDER ---
            with st.expander("Verify Optimization: Compare All Store Combinations & Per-Part Prices"):
                comp_rows = comparison.get("rows", [])
                if comp_rows:
                    scope_label = "every possible" if comparison.get("exhaustive", True) else "single-store, pairwise, and full-set"
                    st.caption(
                        f"Comparing {scope_label} store combination(s) for the {comparison.get('assignable_count', 0)} matched item(s). "
                        "Incomplete combinations are sorted below complete ones."
                    )
                    st.dataframe(
                        pd.DataFrame(comp_rows),
                        width="stretch",
                        hide_index=True,
                        column_config={
                            "Parts + GST (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                            "Shipping (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                            "Total (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                            "Extra vs Best (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                        },
                    )

                st.subheader("Per-Part Price Cross-Check")
                st.caption("Compare each part's scraped listing cost and pack quantity across stores, with direct product links to spot-check.")
                # Map each BOM item row_id to the winning store(s) from the optimal carts
                winners_by_item: dict[str, list[str]] = {}
                for v_key, cart in result["carts"].items():
                    for line in cart["items"]:
                        winners_by_item.setdefault(line["BOM Part"], []).append(
                            f"{cart['display_name']} ({line['Buy Packs']}x pack)"
                        )

                matrix_rows = []
                link_col_cfg = {}
                for item in bom_items:
                    row_data = {
                        "BOM Part": item.name,
                        "Needed": item.quantity,
                        "Picked": ", ".join(winners_by_item.get(item.name, [])) or "—",
                    }
                    for v_key, v_cfg in runtime_vendors.items():
                        vname = v_cfg["display_name"]
                        opt = item.selected_options.get(v_key)
                        if opt and opt.in_stock and opt.unit_price > 0:
                            pack_q = max(1, int(opt.pack_qty))
                            packs_needed = (item.quantity + pack_q - 1) // pack_q
                            gst_mult = 1.0 if v_cfg["prices_include_gst"] else (1.0 + float(v_cfg["gst_rate"]))
                            row_data[f"{vname} (₹)"] = f"₹{opt.unit_price * gst_mult:.2f} × {packs_needed} (pk {pack_q})"
                            row_data[f"{vname} Link"] = opt.url
                        else:
                            row_data[f"{vname} (₹)"] = "—"
                            row_data[f"{vname} Link"] = None
                        link_col_cfg[f"{vname} Link"] = st.column_config.LinkColumn(f"{vname} Link", display_text="Open")
                    matrix_rows.append(row_data)

                st.dataframe(
                    pd.DataFrame(matrix_rows),
                    width="stretch",
                    hide_index=True,
                    column_config=link_col_cfg,
                )

st.divider()
st.caption(
    "Electronic Component BOM Optimizer · Created by Rishi Srivastava · "
    "[Silicon Pen](https://www.siliconpen.com) · Free community tool (no affiliate links). "
    "Prices and stock are scraped live and may contain fuzzy matches — always verify before ordering."
)