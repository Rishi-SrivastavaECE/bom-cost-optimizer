# Electronic Component BOM Optimizer

Built by **Rishi Srivastava** · [Silicon Pen](https://www.siliconpen.com)

A Streamlit web app that takes an electronics Bill of Materials (BOM), fetches live pricing and stock availability across Indian component distributors (**Robu.in**, **Robocraze**, **Quartz Components**), lets you verify matches and pack sizes, and computes the exact cheapest multi-site cart (including shipping, GST, and pack quantities) using MILP optimization.

> **Disclaimer:** Prices, stock, and scraped product matches are fetched live and can contain fuzzy matches (e.g., wrong value, SMD vs through-hole, or assortment kits). Always verify the exact product, value, package, and stock on each store page before placing an order.

## Features
- **KiCad-friendly BOM import** (`.csv` / `.xlsx`) with editable table, DNP filtering, and smart query generation.
- **One-click "Try Sample BOM"** + downloadable sample CSV.
- **Auto pack-size detection** (e.g., `Pack of 10` -> `10`, while skipping assortment kits) — editable per part.
- **30-minute search caching** to avoid repeated requests and rate limits, with a manual cache-clear button.
- **Cloud-safe optional Playwright** fallback (runs cleanly on Streamlit Community Cloud without Chromium; full JS rendering works locally when Playwright is installed).
- **Exact MILP Optimizer** (`scipy.optimize.milp` / HiGHS fallback when PuLP has no default solver) + **Verify Optimization** view comparing every store combination and per-part price matrix.
- **CSV cart export** for your optimized shopping lists.
- **Statistical Stability Troubleshooter** to benchmark repeated scrapes for a single query or full BOM.

## Run Locally

```bash
pip install -r requirements.txt
# Optional for JS-rendered / protected stores (e.g., Robu.in):
pip install playwright && playwright install chromium

streamlit run app.py
```

## Deploy to Streamlit Community Cloud
1. Push this folder to a public GitHub repository.
2. Go to https://share.streamlit.io -> **New app** -> select your repo, branch, and `app.py`.
3. Click **Deploy**.

> **Note on cloud hosting:** Shopify stores (**Robocraze**, **Quartz Components**) work over standard HTTP on Streamlit Community Cloud. Stores that require JS rendering or block cloud datacenter IPs (like **Robu.in**) may return empty results online — run locally with Playwright enabled for full coverage, or add manual prices in Step 2.
