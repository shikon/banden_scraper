"""Local web server and API for the BandenConcurrent tire price tracker.

Serves the static dashboard from ``docs/`` and adds interactive local API
endpoints (``/api/health``, ``/api/data``, ``/api/scrape``, ``/api/config``)
for on-demand price checks and target price configuration.
"""

from __future__ import annotations

import argparse
import functools
import json
import threading
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import scraper

BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
CONFIG_PATH = BASE_DIR / "config.json"

_DATA_LOCK = threading.Lock()


def _load_merged_data(config_path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Load prices.json merged with config.json (or an empty state payload)."""
    config = scraper.load_config(config_path)
    json_path = scraper.resolve_repo_path(config["data_json_path"], BASE_DIR)

    if not json_path.exists():
        return {
            "empty": True,
            "product": {
                "name": "Cst Saleks E.X1 235/45 R18 98W",
                "sku": config["sku"],
                "url": config["url"],
                "currency": config.get("currency", "EUR"),
                "quantity": int(config.get("quantity", 2)),
            },
            "target_pair_price": config.get("target_pair_price"),
            "config": {
                "quantity": int(config.get("quantity", 2)),
                "target_pair_price": config.get("target_pair_price"),
                "url": config["url"],
                "sku": config["sku"],
            },
            "latest": None,
            "stats": scraper.compute_stats([], total_checks=0),
            "history": [],
        }

    with json_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    data["empty"] = False
    data["target_pair_price"] = config.get("target_pair_price")
    if isinstance(data.get("product"), dict):
        data["product"]["quantity"] = int(config.get("quantity", 2))
    data["config"] = {
        "quantity": int(config.get("quantity", 2)),
        "target_pair_price": config.get("target_pair_price"),
        "url": config["url"],
        "sku": config["sku"],
    }
    return data


def _update_config(
    payload: dict[str, Any], config_path: Path = CONFIG_PATH
) -> dict[str, Any]:
    """Validate and persist target_pair_price / quantity into config.json and prices.json."""
    config = scraper.load_config(config_path)

    if "target_pair_price" in payload:
        raw_target = payload["target_pair_price"]
        if raw_target is None or raw_target == "":
            config["target_pair_price"] = None
        else:
            try:
                val = round(float(raw_target), 2)
            except (TypeError, ValueError) as exc:
                raise ValueError("target_pair_price must be a number or null") from exc
            if val <= 0:
                raise ValueError("target_pair_price must be greater than 0")
            config["target_pair_price"] = val

    if "quantity" in payload and payload["quantity"] is not None:
        try:
            qty = int(payload["quantity"])
        except (TypeError, ValueError) as exc:
            raise ValueError("quantity must be a positive integer") from exc
        if qty < 1 or qty > 20:
            raise ValueError("quantity must be between 1 and 20")
        config["quantity"] = qty

    with config_path.open("w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2, ensure_ascii=False)
        fh.write("\n")

    json_path = scraper.resolve_repo_path(config["data_json_path"], BASE_DIR)
    if json_path.exists():
        with json_path.open("r", encoding="utf-8") as fh:
            dataset = json.load(fh)
        dataset["target_pair_price"] = config.get("target_pair_price")
        if isinstance(dataset.get("product"), dict):
            dataset["product"]["quantity"] = int(config.get("quantity", 2))
        with json_path.open("w", encoding="utf-8") as fh:
            json.dump(dataset, fh, indent=2, ensure_ascii=False)
            fh.write("\n")

    return _load_merged_data(config_path)


class TrackerHandler(SimpleHTTPRequestHandler):
    """Serves static files from docs/ plus JSON API endpoints."""

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length") or "0"
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length <= 0:
            return {}
        if length > 65536:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON request body") from exc
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "mode": "local"})
            return
        if path == "/api/data":
            with _DATA_LOCK:
                data = _load_merged_data()
            self._send_json(HTTPStatus.OK, data)
            return
        if path == "/":
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/scrape":
            try:
                body = self._read_json_body()
                force_append = bool(body.get("force_append", False))
                with _DATA_LOCK:
                    scraper.run_scrape(
                        config_path=CONFIG_PATH,
                        force_append=force_append,
                    )
                    data = _load_merged_data()
                self._send_json(HTTPStatus.OK, data)
            except Exception as exc:
                self._send_json(
                    HTTPStatus.BAD_GATEWAY,
                    {"ok": False, "error": f"Scrape failed: {exc}"},
                )
            return

        if path == "/api/config":
            try:
                body = self._read_json_body()
                with _DATA_LOCK:
                    data = _update_config(body)
                self._send_json(HTTPStatus.OK, data)
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": str(exc)},
                )
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": str(exc)},
                )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console output clean and readable
        print(f"[app] {self.address_string()} - {format % args}")


def create_server(host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer serving docs/."""
    handler = functools.partial(TrackerHandler, directory=str(DOCS_DIR))
    return ThreadingHTTPServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the BandenConcurrent tire price tracker local web dashboard."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    args = parser.parse_args(argv)

    server = create_server(host=args.host, port=args.port)
    actual_host, actual_port = server.server_address[:2]
    print(f"Tire price tracker running at http://{actual_host}:{actual_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
