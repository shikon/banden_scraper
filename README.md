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

## Daily Automation Options

> **Important:** `bandenconcurrent.nl` uses Cloudflare, which blocks requests from GitHub-hosted cloud datacenter (`ubuntu-latest`) IPs with **`HTTP 403 Forbidden`**. Scraping from your home PC works normally (`200 OK`).
>
> Because of this, the cloud `schedule` trigger in `.github/workflows/scrape.yml` is paused by default so you don't receive failed-run emails every morning. Use either option below for daily updates:

### Option 1: Local Daily Sync → GitHub Pages (Recommended)

Run [`sync.ps1`](sync.ps1) on your Windows PC. It scrapes the latest price and automatically commits & pushes `docs/data/prices.json` and `docs/data/prices.csv` to GitHub so your GitHub Pages dashboard stays up to date:

```powershell
.\sync.ps1
```

Schedule it daily at **09:00** using Windows Task Scheduler (or ask Antigravity `/automation`):

```powershell
schtasks /Create /SC DAILY /TN "BandenPriceTracker" /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"C:\Users\draakje\Documents\GitHub\banden_scraper\sync.ps1\"" /ST 09:00 /F
```

### Option 2: Self-Hosted GitHub Actions Runner

If you have an always-on home PC / Raspberry Pi configured as a [GitHub self-hosted runner](https://docs.github.com/actions/hosting-your-own-runners):
1. In `.github/workflows/scrape.yml`, change `runs-on: ubuntu-latest` to `runs-on: self-hosted`.
2. Uncomment the `schedule:` block (`- cron: '0 7 * * *'`).
3. Ensure **Settings → Pages** is set to **Deploy from a branch** → `main` / `/docs` (`https://<YOUR_USERNAME>.github.io/banden_scraper/`).

---

## Scheduling Comparison

| Option | Blocked by Cloudflare? | Live GitHub Pages URL? | Setup |
| :--- | :--- | :--- | :--- |
| **Local `sync.ps1` + Task Scheduler** | No (home IP) | Yes (`github.io`) | Run `schtasks` once on Windows |
| **Self-hosted GitHub Runner** | No (home IP) | Yes (`github.io`) | Register self-hosted runner + enable `schedule` |
| **GitHub-hosted (`ubuntu-latest`)** | Yes (`HTTP 403`) | — | Blocked by BandenConcurrent's Cloudflare rules |

---

## Optional: Target Price & Webhook Alerts

- Edit `target_pair_price` in `config.json` (or via the local dashboard) to track a desired pair price (e.g. `165.00`).
- Optionally add a `WEBHOOK_URL` secret in **Settings → Secrets and variables → Actions** (supports Discord, Slack, ntfy.sh, or generic JSON webhooks). The scraper sends an alert if the price changes, hits your target price, or stock drops below `quantity` (2 tires).

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```
