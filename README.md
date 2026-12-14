# BandenConcurrent Tire Price Tracker

Tracks the daily price, pair total (2 tires), stock count, and delivery estimate for:

- **Product:** CST Saleks E.X1 235/45 R18 98W (`SKU: 94fd92454b72658896f58ee975e97a1b`)
- **Store:** [BandenConcurrent.nl](https://www.bandenconcurrent.nl/bandenmerken/cst/saleks-ex1/235-45-18-98W/94fd92454b72658896f58ee975e97a1b/)

Uses **Python 3.11+ standard library only** (zero external dependencies) and includes a self-contained dashboard in `docs/index.html`.

---

## Quick Start (Local)

Run a scrape once from your terminal:

```bash
python scraper.py
```

Start the local interactive web dashboard:

```bash
python app.py
```

Then open **http://127.0.0.1:8000** in your browser. In local mode you can:
- Click **Check Price Now** to scrape live on demand
- Set or clear a **Target pair €** price alert directly from the UI
- View the interactive SVG price history chart and download `prices.csv`

---

## Automatic Daily Scraping (GitHub Actions + GitHub Pages)

Uploading this repository to GitHub is the easiest way to scrape every day **even when your computer is turned off**, and gives you a free live dashboard URL via GitHub Pages.

### 1. Push to GitHub

```bash
git add .
git commit -m "Initial tire price tracker"
git branch -M main
git remote add origin https://github.com/<YOUR_USERNAME>/banden_scraper.git
git push -u origin main
```

### 2. Enable Daily Workflow & GitHub Pages

1. On GitHub, open **Actions** and verify **Daily Tire Price Check** (`.github/workflows/scrape.yml`) is enabled. You can click **Run workflow** to test it right away.
2. Under **Settings → Actions → General → Workflow permissions**, ensure **Read and write permissions** is selected (the workflow also declares `permissions: contents: write`).
3. Under **Settings → Pages**:
   - **Source:** Deploy from a branch
   - **Branch:** `main` and folder **`/docs`**
4. Your live price chart will be available at `https://<YOUR_USERNAME>.github.io/banden_scraper/`.

---

## GitHub Actions vs. Local Scheduling

| Option | Runs when PC is off? | Live web chart URL? | Setup |
| :--- | :--- | :--- | :--- |
| **GitHub Actions + Pages** (Recommended) | Yes (daily at 07:00 UTC / 08:00 CET) | Yes (`github.io`) | Push repo & enable Pages `/docs` |
| **Local schedule** (Windows Task Scheduler / cron) | No (only when PC is on) | Local (`python app.py`) | Schedule `python scraper.py` daily |

---

## Optional: Target Price & Webhook Alerts

- Edit `target_pair_price` in `config.json` (or via the local dashboard) to track a desired pair price (e.g. `165.00`).
- Optionally add a `WEBHOOK_URL` secret in **Settings → Secrets and variables → Actions** (supports Discord, Slack, ntfy.sh, or generic JSON webhooks). The scraper sends an alert if the price changes, hits your target price, or stock drops below `quantity` (2 tires).

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```
