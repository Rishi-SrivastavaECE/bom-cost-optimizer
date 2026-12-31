# Electronic Component BOM Optimizer

Built by **Rishi Srivastava** · [Silicon Pen](https://www.siliconpen.com)

A Streamlit app that takes an electronics Bill of Materials (BOM), fetches live pricing and stock availability across Indian component distributors, lets you verify matches and pack sizes, and computes the exact cheapest multi-site cart (including shipping, GST, and pack quantities) using MILP optimization.

> **Important:** Live-scraped prices, stock, and matches can contain fuzzy/wrong results (wrong value, SMD vs through-hole, assortment kits). **Always cross-check every item, quantity, pack size, stock status, and price on each store before ordering.**

---

## Editions

| Edition | Best For | Details |
|---|---|---|
| **Hosted Web Demo** | Quick preview | Live on Streamlit Community Cloud. Limited by cloud hosting (JS/bot-protected stores like Robu.in may return 0 results), though Shopify-based stores may work well online. |
| **GitHub Repo (Free)** | Technical users (Full control) | Clone/download this repo and double-click `Run_BOM_Optimizer.bat` (Windows) or run the commands below. Full Playwright support and editable configs. |
| **Free App (`.exe`)** | Non-technical users | Download the latest standalone Windows build from [GitHub Releases](https://github.com/Rishi-SrivastavaECE/bom-cost-optimizer/releases), extract, and double-click `BOMCostOptimizer.exe`. |
| **Paid Pro Version** | Power builders & labs | *Coming soon* — guided UI, local SQLite database & BOM history, parts inventory tracking, universal BOM importers, and expanded cart automation. Follow updates at [siliconpen.com](https://www.siliconpen.com). |

Want your country or trusted store added? Submit it via the **[Store Survey](https://github.com/Rishi-SrivastavaECE/bom-cost-optimizer/issues/new?title=Store+Suggestion)**.

---

## Run Locally (Full Control)

### Easy way on Windows
Double-click **`Run_BOM_Optimizer.bat`** — it creates `.venv`, installs `requirements.txt`, optionally installs Playwright + Chromium for full Robu.in support, and starts the app.

### Manual way (Windows / macOS / Linux)
```bash
pip install -r requirements.txt
# Optional for JS-rendered / protected stores (e.g., Robu.in):
pip install playwright && playwright install chromium

streamlit run app.py
```

## Included Stores
- **Checked ON by default (Trusted):** Robu.in, Robocraze, Quartz Components
- **Opt-in (Experimental):** MakerBazar, Tomson Electronics, ElectronicsComp, Evelta, Hubtronics, Thingbits, Probots, Sharvi Electronics
- **Custom Store (Experimental):** Add your own Shopify, WooCommerce, or generic store URL directly from the sidebar to test it.
