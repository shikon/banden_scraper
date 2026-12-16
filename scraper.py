"""Tire price scraper and tracker for BandenConcurrent.

Fetches the target product page using Python's standard library only, extracts
unit/pair price, stock, and delivery metadata from JSON-LD and embedded
SvelteKit state (with HTML fallback), and persists deduplicated daily history
to JSON and CSV for both the local dashboard and GitHub Pages.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

CSV_COLUMNS = [
    "checked_at",
    "date",
    "unit_price",
    "pair_price",
    "shipping_total",
    "total_pair_price",
    "currency",
    "availability",
    "stock",
    "in_stock_for_pair",
    "delivery_min_days",
    "delivery_max_days",
    "source",
]


def _last_sunday_of_month_utc(year: int, month: int) -> datetime:
    """Return 01:00 UTC on the last Sunday of the given month."""
    if month == 12:
        next_month = datetime(year + 1, 1, 1, 1, 0, tzinfo=timezone.utc)
    else:
        next_month = datetime(year, month + 1, 1, 1, 0, tzinfo=timezone.utc)
    last_day = next_month - timedelta(days=1)
    days_since_sunday = (last_day.weekday() + 1) % 7
    return last_day - timedelta(days=days_since_sunday)


def amsterdam_now() -> datetime:
    """Return current time in Europe/Amsterdam with stdlib EU DST fallback."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Amsterdam"))
    except Exception:
        now_utc = datetime.now(timezone.utc)
        dst_start = _last_sunday_of_month_utc(now_utc.year, 3)
        dst_end = _last_sunday_of_month_utc(now_utc.year, 10)
        is_cest = dst_start <= now_utc < dst_end
        offset = timedelta(hours=2 if is_cest else 1)
        tz_name = "CEST" if is_cest else "CET"
        return now_utc.astimezone(timezone(offset, name=tz_name))


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load tracker configuration from JSON."""
    cfg_path = Path(path)
    with cfg_path.open("r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg.setdefault("quantity", 2)
    cfg.setdefault("currency", "EUR")
    cfg.setdefault("target_pair_price", None)
    cfg.setdefault("data_json_path", "docs/data/prices.json")
    cfg.setdefault("data_csv_path", "docs/data/prices.csv")
    return cfg


def resolve_repo_path(rel_or_abs: str | Path, base_dir: Path = BASE_DIR) -> Path:
    """Resolve a configured path relative to the project root."""
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (base_dir / p)


class BlockedRequestError(RuntimeError):
    """Raised when the target site blocks the request with HTTP 403 Forbidden."""


def fetch_html(url: str, retries: int = 3, timeout: int = 20) -> str:
    """Fetch HTML from the target URL with retries and gzip support."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip",
        "Cache-Control": "no-cache",
    }
    last_exc: Exception | None = None

    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()
                if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                charset = resp.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code == 403:
                server = (exc.headers.get("Server") if exc.headers else None) or "unknown"
                raise BlockedRequestError(
                    f"HTTP 403 Forbidden from {url} (Server: {server}). "
                    "The site's protection blocked requests from this IP/environment "
                    "(common on cloud datacenter runners such as GitHub Actions). "
                    "Run `python scraper.py` (or `sync.ps1`) locally, or use a self-hosted runner."
                ) from exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * attempt)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * attempt)
                continue
            raise

    assert last_exc is not None
    raise last_exc


def _parse_number(val: Any) -> float | None:
    """Parse an int/float or localized numeric string into a rounded float."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return round(float(val), 2)
    if isinstance(val, str):
        cleaned = val.strip().replace("\xa0", "").replace("€", "").strip()
        if "," in cleaned and "." in cleaned:
            cleaned = cleaned.replace(".", "").replace(",", ".")
        elif "," in cleaned:
            cleaned = cleaned.replace(",", ".")
        try:
            return round(float(cleaned), 2)
        except ValueError:
            return None
    return None


def _normalize_availability(raw: str | None) -> str | None:
    if not raw:
        return None
    return raw.rsplit("/", 1)[-1].strip() or None


def _extract_jsonld_data(html_text: str, sku: str) -> dict[str, Any]:
    """Extract product and offer info from JSON-LD script blocks."""
    result: dict[str, Any] = {}
    scripts = re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )

    candidate_products: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for raw_block in scripts:
        raw_block = raw_block.strip()
        if not raw_block:
            continue
        try:
            parsed = json.loads(raw_block)
        except json.JSONDecodeError:
            continue

        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("@type")
            if item_type == "ProductGroup":
                for variant in item.get("hasVariant") or []:
                    if isinstance(variant, dict):
                        candidate_products.append((variant, item))
            elif item_type == "Product":
                candidate_products.append((item, None))

    matched_product: dict[str, Any] | None = None
    matched_group: dict[str, Any] | None = None

    for product, group in candidate_products:
        prod_sku = str(product.get("sku") or "")
        prod_url = str(product.get("url") or "")
        if prod_sku == sku or (sku and sku in prod_url):
            if product.get("offers"):
                matched_product, matched_group = product, group
                break
            if matched_product is None:
                matched_product, matched_group = product, group

    if matched_product is None:
        for product, group in candidate_products:
            if product.get("offers"):
                matched_product, matched_group = product, group
                break

    if not matched_product:
        return result

    brand_obj = matched_product.get("brand") or (matched_group or {}).get("brand")
    if isinstance(brand_obj, dict):
        result["brand"] = brand_obj.get("name")
    elif isinstance(brand_obj, str):
        result["brand"] = brand_obj

    result["name"] = matched_product.get("name") or (matched_group or {}).get("name")
    result["size"] = matched_product.get("size")
    image = matched_product.get("image") or (matched_group or {}).get("image")
    if isinstance(image, list):
        image = image[0] if image else None
    result["image"] = image

    offers = matched_product.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None
    if isinstance(offers, dict):
        result["unit_price"] = _parse_number(offers.get("price"))
        result["currency"] = offers.get("priceCurrency")
        result["availability"] = _normalize_availability(offers.get("availability"))

        shipping = offers.get("shippingDetails")
        if isinstance(shipping, list):
            shipping = shipping[0] if shipping else None
        if isinstance(shipping, dict):
            rate = shipping.get("shippingRate")
            if isinstance(rate, dict):
                result["shipping_rate"] = _parse_number(rate.get("value"))
            delivery = shipping.get("deliveryTime")
            if isinstance(delivery, dict):
                transit = delivery.get("transitTime")
                if isinstance(transit, dict):
                    min_v = transit.get("minValue")
                    max_v = transit.get("maxValue")
                    if min_v is not None:
                        result["delivery_min_days"] = int(min_v)
                    if max_v is not None:
                        result["delivery_max_days"] = int(max_v)

    return result


def _extract_sveltekit_data(html_text: str, sku: str) -> dict[str, Any]:
    """Extract stock, delivery_time, shipping_single, and price from SvelteKit state."""
    if not sku:
        return {}

    pattern = re.compile(
        rf'["\']?bcModelCode["\']?\s*:\s*["\']{re.escape(sku)}["\']'
    )
    best: dict[str, Any] = {}
    best_score = -1

    for match in pattern.finditer(html_text):
        start = max(0, match.start() - 250)
        end = min(len(html_text), match.end() + 700)
        window = html_text[start:end]
        # Trim window at the closing brace of this variant object if present after match
        after = html_text[match.end() : end]
        close_idx = after.find("}")
        if close_idx != -1:
            window = html_text[start : match.end() + close_idx + 1]

        candidate: dict[str, Any] = {}
        price_m = re.search(r'\bprice\s*:\s*([0-9]+(?:\.[0-9]+)?)', window)
        stock_m = re.search(r'\bstock\s*:\s*([0-9]+)', window)
        deliv_m = re.search(r'\bdelivery_time\s*:\s*([0-9]+)', window)
        ship_m = re.search(r'\bshipping_single\s*:\s*([0-9]*\.?[0-9]+)', window)

        if price_m:
            candidate["unit_price"] = round(float(price_m.group(1)), 2)
        if stock_m:
            candidate["stock"] = int(stock_m.group(1))
        if deliv_m:
            candidate["delivery_days"] = int(deliv_m.group(1))
        if ship_m:
            candidate["shipping_single"] = round(float(ship_m.group(1)), 2)

        score = len(candidate)
        if "stock" in candidate:
            score += 2
        if score > best_score:
            best = candidate
            best_score = score

    return best


def _extract_html_fallback(html_text: str) -> dict[str, Any]:
    """Fallback regex extraction from visible HTML content."""
    result: dict[str, Any] = {}
    # Look specifically near "Prijs per band" first
    price_match = re.search(
        r'Prijs per band.*?(?:€|&euro;)\s*([0-9]+[.,][0-9]{2})',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not price_match:
        price_match = re.search(
            r'(?:€|&euro;)\s*([0-9]+[.,][0-9]{2})',
            html_text,
            flags=re.IGNORECASE,
        )
    if price_match:
        result["unit_price"] = _parse_number(price_match.group(1))

    title_match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.IGNORECASE | re.DOTALL)
    if title_match:
        raw_title = html.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip()
        raw_title = re.sub(r"\s*>>.*$", "", raw_title).strip()
        if raw_title:
            result["name"] = raw_title

    return result


def parse_tire_page(
    html_text: str,
    sku: str,
    url: str,
    quantity: int = 2,
    checked_at: datetime | None = None,
) -> dict[str, Any]:
    """Parse price, stock, shipping, and product metadata from a tire page."""
    now = checked_at or amsterdam_now()
    jsonld = _extract_jsonld_data(html_text, sku)
    svelte = _extract_sveltekit_data(html_text, sku)
    fallback = _extract_html_fallback(html_text)

    unit_price = jsonld.get("unit_price")
    sources: list[str] = []
    if unit_price is not None:
        sources.append("json-ld")
    elif svelte.get("unit_price") is not None:
        unit_price = svelte["unit_price"]
        sources.append("sveltekit")
    elif fallback.get("unit_price") is not None:
        unit_price = fallback["unit_price"]
        sources.append("html-fallback")

    if unit_price is None:
        raise ValueError(
            f"Could not extract tire price for SKU '{sku}' from {url}"
        )

    if svelte:
        if "sveltekit" not in sources:
            sources.append("sveltekit")

    stock = svelte.get("stock")
    availability = jsonld.get("availability")
    if availability is None and stock is not None:
        availability = "InStock" if stock > 0 else "OutOfStock"
    elif availability is None:
        availability = "Unknown"

    shipping_rate = jsonld.get("shipping_rate")
    shipping_single = svelte.get("shipping_single")
    if shipping_rate is not None:
        shipping_total = round(float(shipping_rate), 2)
    elif quantity >= 2:
        shipping_total = 0.0
    else:
        shipping_total = round(float(shipping_single or 0.0), 2)

    pair_price = round(unit_price * quantity, 2)
    total_pair_price = round(pair_price + shipping_total, 2)

    if stock is not None:
        in_stock_for_pair = stock >= quantity
    else:
        in_stock_for_pair = availability == "InStock"

    delivery_min_days = jsonld.get("delivery_min_days")
    delivery_max_days = jsonld.get("delivery_max_days")
    if delivery_min_days is None and svelte.get("delivery_days") is not None:
        delivery_min_days = svelte["delivery_days"]
    if delivery_max_days is None:
        delivery_max_days = delivery_min_days

    product_name = (
        jsonld.get("name")
        or fallback.get("name")
        or f"Tire {sku}"
    )

    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "date": now.date().isoformat(),
        "unit_price": unit_price,
        "pair_price": pair_price,
        "shipping_total": shipping_total,
        "total_pair_price": total_pair_price,
        "currency": jsonld.get("currency") or "EUR",
        "availability": availability,
        "stock": stock,
        "in_stock_for_pair": in_stock_for_pair,
        "delivery_min_days": delivery_min_days,
        "delivery_max_days": delivery_max_days,
        "source": "+".join(sources) if sources else "unknown",
        "product": {
            "name": product_name,
            "brand": jsonld.get("brand"),
            "size": jsonld.get("size"),
            "sku": sku,
            "url": url,
            "image": jsonld.get("image"),
            "currency": jsonld.get("currency") or "EUR",
            "quantity": quantity,
        },
    }


def compute_stats(history: list[dict[str, Any]], total_checks: int) -> dict[str, Any]:
    """Compute min, max, average, and change statistics across price history."""
    if not history:
        return {
            "min_pair_price": None,
            "min_pair_date": None,
            "max_pair_price": None,
            "max_pair_date": None,
            "avg_pair_price": None,
            "previous_pair_price": None,
            "change_pair_price": 0.0,
            "change_pct": 0.0,
            "total_checks": total_checks,
            "history_points": 0,
        }

    min_entry = min(history, key=lambda item: item["pair_price"])
    max_entry = max(history, key=lambda item: item["pair_price"])
    avg_pair = round(
        sum(float(item["pair_price"]) for item in history) / len(history), 2
    )

    latest_price = float(history[-1]["pair_price"])
    previous_price: float | None = None
    for entry in reversed(history[:-1]):
        if float(entry["pair_price"]) != latest_price:
            previous_price = float(entry["pair_price"])
            break
    if previous_price is None and len(history) >= 2:
        previous_price = float(history[-2]["pair_price"])

    if previous_price is not None and previous_price > 0:
        change = round(latest_price - previous_price, 2)
        change_pct = round((change / previous_price) * 100.0, 2)
    else:
        change = 0.0
        change_pct = 0.0

    return {
        "min_pair_price": round(float(min_entry["pair_price"]), 2),
        "min_pair_date": min_entry["date"],
        "max_pair_price": round(float(max_entry["pair_price"]), 2),
        "max_pair_date": max_entry["date"],
        "avg_pair_price": avg_pair,
        "previous_pair_price": previous_price,
        "change_pair_price": change,
        "change_pct": change_pct,
        "total_checks": total_checks,
        "history_points": len(history),
    }


def _snapshot_to_history_entry(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Strip top-level product wrapper so history entries remain compact."""
    return {k: v for k, v in snapshot.items() if k != "product"}


def _write_csv(csv_path: Path, history: list[dict[str, Any]]) -> None:
    """Write price history rows to CSV."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in history:
            writer.writerow({col: row.get(col) for col in CSV_COLUMNS})


def update_data_files(
    snapshot: dict[str, Any],
    config: dict[str, Any],
    force_append: bool = False,
    base_dir: Path = BASE_DIR,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Merge snapshot into prices.json and prices.csv with daily deduplication."""
    json_path = resolve_repo_path(config["data_json_path"], base_dir)
    csv_path = resolve_repo_path(config["data_csv_path"], base_dir)

    existing: dict[str, Any] = {}
    if json_path.exists():
        with json_path.open("r", encoding="utf-8") as fh:
            existing = json.load(fh)

    previous_latest = existing.get("latest")
    history: list[dict[str, Any]] = list(existing.get("history") or [])
    prev_stats = existing.get("stats") or {}
    total_checks = int(prev_stats.get("total_checks") or len(history)) + 1

    entry = _snapshot_to_history_entry(snapshot)

    should_append = False
    if force_append or not history:
        should_append = True
    else:
        last = history[-1]
        if last.get("date") != entry.get("date"):
            should_append = True
        else:
            changed = any(
                last.get(field) != entry.get(field)
                for field in ("unit_price", "pair_price", "stock", "availability")
            )
            if changed:
                should_append = True

    if should_append:
        history.append(entry)

    product = snapshot.get("product") or existing.get("product") or {}
    product["quantity"] = int(config.get("quantity", 2))

    dataset: dict[str, Any] = {
        "product": product,
        "target_pair_price": config.get("target_pair_price"),
        "latest": entry,
        "stats": compute_stats(history, total_checks=total_checks),
        "history": history,
    }

    json_path.parent.mkdir(parents=True, exist_ok=True)
    with json_path.open("w", encoding="utf-8") as fh:
        json.dump(dataset, fh, indent=2, ensure_ascii=False)
        fh.write("\n")

    _write_csv(csv_path, history)
    return dataset, previous_latest


def send_webhook_if_needed(
    data: dict[str, Any],
    previous_latest: dict[str, Any] | None,
    webhook_url: str | None = None,
) -> bool:
    """Send optional webhook notification on price change, target hit, or low stock."""
    url = (webhook_url or os.environ.get("WEBHOOK_URL") or "").strip()
    if not url:
        return False

    latest = data["latest"]
    product = data["product"]
    target = data.get("target_pair_price")
    qty = int(product.get("quantity", 2))

    reasons: list[str] = []
    if previous_latest is not None:
        prev_pair = previous_latest.get("pair_price")
        if prev_pair is not None and prev_pair != latest["pair_price"]:
            diff = round(latest["pair_price"] - float(prev_pair), 2)
            arrow = "dropped" if diff < 0 else "increased"
            reasons.append(
                f"Price {arrow} from EUR {prev_pair:.2f} to EUR {latest['pair_price']:.2f}"
            )
    if target is not None and latest["pair_price"] <= float(target):
        reasons.append(
            f"Target price reached! EUR {latest['pair_price']:.2f} <= EUR {float(target):.2f}"
        )
    if latest.get("stock") is not None and int(latest["stock"]) < qty:
        reasons.append(
            f"Stock low: {latest['stock']} left (need {qty} for pair)"
        )

    if not reasons:
        return False

    message = (
        f"[Banden Tracker] {product.get('name', 'Tire')}\n"
        f"{' | '.join(reasons)}\n"
        f"Pair ({qty}x): EUR {latest['pair_price']:.2f} "
        f"(EUR {latest['unit_price']:.2f}/tire) | Stock: {latest.get('stock', '?')}\n"
        f"{product.get('url', '')}"
    )

    try:
        lower = url.lower()
        if "discord.com/api/webhooks" in lower or "discordapp.com/api/webhooks" in lower:
            body = json.dumps({"content": message}).encode("utf-8")
            content_type = "application/json"
        elif "hooks.slack.com" in lower:
            body = json.dumps({"text": message}).encode("utf-8")
            content_type = "application/json"
        elif "ntfy.sh" in lower:
            body = message.encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        else:
            body = json.dumps(
                {
                    "text": message,
                    "reasons": reasons,
                    "product": product,
                    "latest": latest,
                }
            ).encode("utf-8")
            content_type = "application/json"

        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": content_type,
                "User-Agent": "banden-scraper/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10):
            return True
    except Exception as exc:
        print(f"Warning: webhook notification failed: {exc}", file=sys.stderr)
        return False


def write_github_summary(data: dict[str, Any]) -> None:
    """Append a concise Markdown summary when running inside GitHub Actions."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return

    latest = data["latest"]
    stats = data["stats"]
    product = data["product"]
    qty = int(product.get("quantity", 2))
    stock_str = (
        str(latest["stock"])
        if latest.get("stock") is not None
        else str(latest.get("availability", "Unknown"))
    )
    change = stats.get("change_pair_price") or 0.0
    change_str = f"{change:+.2f} EUR ({stats.get('change_pct', 0.0):+.2f}%)"

    lines = [
        f"## {product.get('name', 'Tire Price Check')}",
        "",
        f"| Metric | Value |",
        f"| :--- | :--- |",
        f"| **Pair Price ({qty} tires)** | **EUR {latest['pair_price']:.2f}** |",
        f"| Unit Price (1 tire) | EUR {latest['unit_price']:.2f} |",
        f"| Change vs previous | {change_str} |",
        f"| All-Time Low (pair) | EUR {stats['min_pair_price']:.2f} ({stats['min_pair_date']}) |",
        f"| Stock | {stock_str} ({latest['availability']}) |",
        f"| Checked At | {latest['checked_at']} |",
        f"| Product Link | {product.get('url', '')} |",
        "",
    ]
    try:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
    except OSError as exc:
        print(f"Warning: failed to write GITHUB_STEP_SUMMARY: {exc}", file=sys.stderr)


def run_scrape(
    config_path: Path | str = DEFAULT_CONFIG_PATH,
    force_append: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fetch, parse, persist, and notify for the configured tire."""
    cfg_path = Path(config_path)
    config = load_config(cfg_path)
    base_dir = cfg_path.resolve().parent

    html_text = fetch_html(config["url"])
    snapshot = parse_tire_page(
        html_text=html_text,
        sku=config["sku"],
        url=config["url"],
        quantity=int(config.get("quantity", 2)),
    )

    if dry_run:
        entry = _snapshot_to_history_entry(snapshot)
        return {
            "product": snapshot["product"],
            "target_pair_price": config.get("target_pair_price"),
            "latest": entry,
            "stats": compute_stats([entry], total_checks=1),
            "history": [entry],
            "dry_run": True,
        }

    dataset, previous_latest = update_data_files(
        snapshot=snapshot,
        config=config,
        force_append=force_append,
        base_dir=base_dir,
    )
    send_webhook_if_needed(dataset, previous_latest)
    write_github_summary(dataset)
    return dataset


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scrape BandenConcurrent tire price and update tracking history."
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Path to config.json",
    )
    parser.add_argument(
        "--force-append",
        action="store_true",
        help="Append snapshot to history even if same-day price/stock did not change.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and parse without modifying JSON/CSV data files.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print resulting dataset as JSON to stdout.",
    )
    args = parser.parse_args(argv)

    try:
        dataset = run_scrape(
            config_path=args.config,
            force_append=args.force_append,
            dry_run=args.dry_run,
        )
    except BlockedRequestError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            try:
                with open(summary_path, "a", encoding="utf-8") as fh:
                    fh.write(
                        "## Tire Price Check Blocked (HTTP 403)\n\n"
                        f"{exc}\n"
                    )
            except OSError:
                pass
        return 1

    if args.json:
        print(json.dumps(dataset, indent=2, ensure_ascii=False))
    else:
        latest = dataset["latest"]
        product = dataset["product"]
        stats = dataset["stats"]
        qty = product.get("quantity", 2)
        print(
            f"{product.get('name')} | "
            f"Pair ({qty}x): EUR {latest['pair_price']:.2f} "
            f"(EUR {latest['unit_price']:.2f}/tire) | "
            f"Stock: {latest.get('stock', latest.get('availability'))} | "
            f"Checks: {stats['total_checks']} | History points: {stats['history_points']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
