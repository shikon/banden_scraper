"""Unit tests for the BandenConcurrent tire price scraper."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import scraper

SKU = "94fd92454b72658896f58ee975e97a1b"
URL = (
    "https://www.bandenconcurrent.nl/bandenmerken/cst/saleks-ex1/"
    "235-45-18-98W/94fd92454b72658896f58ee975e97a1b/"
)


def _sample_full_html(price: float = 88.99, stock: int = 2, delivery: int = 2) -> str:
    json_ld = {
        "@context": "https://schema.org",
        "@type": "ProductGroup",
        "name": "Cst Saleks E.X1",
        "hasVariant": [
            {
                "@type": "Product",
                "name": "Cst Saleks E.X1 235/45 R18 98W",
                "sku": SKU,
                "url": URL,
                "image": "https://example.com/tire.webp",
                "size": "235/45 R18 98W",
                "brand": {"@type": "Brand", "name": "Cst"},
                "offers": {
                    "@type": "Offer",
                    "price": price,
                    "priceCurrency": "EUR",
                    "availability": "https://schema.org/InStock"
                    if stock > 0
                    else "https://schema.org/OutOfStock",
                    "shippingDetails": {
                        "@type": "OfferShippingDetails",
                        "shippingRate": {"@type": "MonetaryAmount", "value": 0},
                        "deliveryTime": {
                            "@type": "ShippingDeliveryTime",
                            "transitTime": {
                                "@type": "QuantitativeValue",
                                "minValue": 2,
                                "maxValue": 3,
                            },
                        },
                    },
                },
            }
        ],
    }
    return f"""
    <html>
      <head>
        <title>Cst Saleks E.X1 235/45 R18 98W &gt;&gt; GRATIS Bezorgd</title>
        <script type="application/ld+json">{json.dumps(json_ld)}</script>
      </head>
      <body>
        <span>Prijs per band:</span> <span>€ {price:.2f}</span>
        <script>
          const variant = {{hoogte:45,breedte:235,inch:18,loadIndex:98,speedIndex:"W",bcModelCode:"{SKU}",price:88.98999786376953,delivery_time:{delivery},stock:{stock},shipping_single:0}};
        </script>
      </body>
    </html>
    """


class TestScraperParsing(unittest.TestCase):
    def test_parse_full_jsonld_and_sveltekit(self) -> None:
        html_text = _sample_full_html(price=88.99, stock=2, delivery=2)
        dt = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)
        snap = scraper.parse_tire_page(html_text, SKU, URL, quantity=2, checked_at=dt)

        self.assertEqual(snap["unit_price"], 88.99)
        self.assertEqual(snap["pair_price"], 177.98)
        self.assertEqual(snap["shipping_total"], 0.0)
        self.assertEqual(snap["total_pair_price"], 177.98)
        self.assertEqual(snap["currency"], "EUR")
        self.assertEqual(snap["availability"], "InStock")
        self.assertEqual(snap["stock"], 2)
        self.assertTrue(snap["in_stock_for_pair"])
        self.assertEqual(snap["delivery_min_days"], 2)
        self.assertEqual(snap["delivery_max_days"], 3)
        self.assertEqual(snap["date"], "2026-12-15")
        self.assertEqual(snap["product"]["name"], "Cst Saleks E.X1 235/45 R18 98W")
        self.assertEqual(snap["product"]["brand"], "Cst")

    def test_parse_html_fallback_only(self) -> None:
        html_text = """
        <html>
          <head><title>Cst Saleks E.X1 235/45 R18 98W >> GRATIS Bezorgd</title></head>
          <body>
            <div><span>Prijs per band:</span> <span>€ 91,50</span></div>
          </body>
        </html>
        """
        snap = scraper.parse_tire_page(html_text, SKU, URL, quantity=2)
        self.assertEqual(snap["unit_price"], 91.50)
        self.assertEqual(snap["pair_price"], 183.00)
        self.assertEqual(snap["source"], "html-fallback")
        self.assertIsNone(snap["stock"])
        self.assertEqual(snap["product"]["name"], "Cst Saleks E.X1 235/45 R18 98W")

    def test_parse_insufficient_stock_for_pair(self) -> None:
        html_text = _sample_full_html(price=88.99, stock=1, delivery=2)
        snap = scraper.parse_tire_page(html_text, SKU, URL, quantity=2)
        self.assertEqual(snap["stock"], 1)
        self.assertFalse(snap["in_stock_for_pair"])

    def test_parse_missing_price_raises(self) -> None:
        html_text = "<html><head><title>Error</title></head><body>Blocked</body></html>"
        with self.assertRaises(ValueError):
            scraper.parse_tire_page(html_text, SKU, URL, quantity=2)


class TestHistoryAndStats(unittest.TestCase):
    def test_deduplication_changes_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            config = {
                "url": URL,
                "sku": SKU,
                "quantity": 2,
                "target_pair_price": 170.0,
                "currency": "EUR",
                "data_json_path": "docs/data/prices.json",
                "data_csv_path": "docs/data/prices.csv",
            }

            # Day 1, check 1: 88.99 (pair 177.98)
            snap1 = scraper.parse_tire_page(
                _sample_full_html(price=88.99, stock=2),
                SKU,
                URL,
                quantity=2,
                checked_at=datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc),
            )
            data1, _ = scraper.update_data_files(snap1, config, base_dir=tmp)
            self.assertEqual(data1["stats"]["total_checks"], 1)
            self.assertEqual(len(data1["history"]), 1)

            # Day 1, check 2 (identical): deduplicated from history, total_checks increments
            snap2 = scraper.parse_tire_page(
                _sample_full_html(price=88.99, stock=2),
                SKU,
                URL,
                quantity=2,
                checked_at=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
            )
            data2, _ = scraper.update_data_files(snap2, config, base_dir=tmp)
            self.assertEqual(data2["stats"]["total_checks"], 2)
            self.assertEqual(len(data2["history"]), 1)
            self.assertEqual(data2["latest"]["checked_at"], snap2["checked_at"])

            # Day 1, check 3 (price changed same day): appended
            snap3 = scraper.parse_tire_page(
                _sample_full_html(price=84.50, stock=4),
                SKU,
                URL,
                quantity=2,
                checked_at=datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc),
            )
            data3, _ = scraper.update_data_files(snap3, config, base_dir=tmp)
            self.assertEqual(data3["stats"]["total_checks"], 3)
            self.assertEqual(len(data3["history"]), 2)

            # Day 2, check 4 (new day, same price): appended
            snap4 = scraper.parse_tire_page(
                _sample_full_html(price=84.50, stock=4),
                SKU,
                URL,
                quantity=2,
                checked_at=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
            )
            data4, _ = scraper.update_data_files(snap4, config, base_dir=tmp)
            self.assertEqual(data4["stats"]["total_checks"], 4)
            self.assertEqual(len(data4["history"]), 3)

            stats = data4["stats"]
            self.assertEqual(stats["min_pair_price"], 169.0)
            self.assertEqual(stats["max_pair_price"], 177.98)
            self.assertEqual(stats["avg_pair_price"], 171.99)
            self.assertEqual(stats["previous_pair_price"], 177.98)
            self.assertEqual(stats["change_pair_price"], -8.98)
            self.assertAlmostEqual(stats["change_pct"], -5.05, places=2)

            csv_path = tmp / "docs" / "data" / "prices.csv"
            self.assertTrue(csv_path.exists())
            with csv_path.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["pair_price"], "177.98")
            self.assertEqual(rows[-1]["pair_price"], "169.0")


class TestFetchErrors(unittest.TestCase):
    def test_fetch_html_403_raises_blocked_error(self) -> None:
        headers = Message()
        headers["Server"] = "cloudflare"
        err = urllib.error.HTTPError(URL, 403, "Forbidden", headers, None)
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(scraper.BlockedRequestError) as ctx:
                scraper.fetch_html(URL, retries=1)
        msg = str(ctx.exception)
        self.assertIn("403", msg)
        self.assertIn("cloudflare", msg)


if __name__ == "__main__":
    unittest.main()
