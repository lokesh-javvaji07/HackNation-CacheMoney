from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from supportmind import SupportMindService
from supportmind.logging_utils import configure_logging, log_event

LEARNING_EVENT_PATH = re.compile(r"^/learning/events/([^/]+)$")
LEARNING_REVIEW_PATH = re.compile(r"^/learning/events/([^/]+)/review$")
LEARNING_PUBLISH_PATH = re.compile(r"^/learning/events/([^/]+)/publish$")
APP_DIR = Path(__file__).resolve().parent
UI_DIR = APP_DIR / "ui"
STATIC_DIR = UI_DIR / "static"


def _load_env_file(path: Path) -> None:
    if not path.exists() or not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _bootstrap_env() -> None:
    app_dir = Path(__file__).resolve().parent
    repo_root = app_dir.parent
    _load_env_file(repo_root / ".env")
    _load_env_file(app_dir / ".env")


def build_handler(service: SupportMindService):
    logger = logging.getLogger("supportmind.api")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            if path == "/health":
                self._send_json(200, service.health())
                return

            if path == "/qa/prompt":
                self._send_json(200, service.qa_prompt_info())
                return

            if path == "/":
                self._send_file(UI_DIR / "index.html")
                return

            if path.startswith("/static/"):
                rel = path.removeprefix("/static/").strip("/")
                if not rel:
                    self._send_json(404, {"error": "Not found"})
                    return
                safe_path = (STATIC_DIR / rel).resolve()
                static_root = STATIC_DIR.resolve()
                if static_root not in safe_path.parents and safe_path != static_root:
                    self._send_json(404, {"error": "Not found"})
                    return
                self._send_file(safe_path)
                return

            if path == "/learning/events":
                status = self._query_text(query, "status")
                limit = self._query_int(query, "limit", default=50, minimum=1, maximum=500)
                self._send_json(200, service.list_learning_events(status=status, limit=limit))
                return

            if path == "/learning/lineage":
                limit = self._query_int(query, "limit", default=100, minimum=1, maximum=1000)
                self._send_json(200, service.list_learning_lineage(limit=limit))
                return

            if path == "/learning/audit":
                event_id = self._query_text(query, "event_id")
                limit = self._query_int(query, "limit", default=200, minimum=1, maximum=1000)
                self._send_json(200, service.list_learning_audit(event_id=event_id, limit=limit))
                return

            match = LEARNING_EVENT_PATH.match(path)
            if match:
                event_id = unquote(match.group(1))
                try:
                    event = service.get_learning_event(event_id)
                except ValueError as exc:
                    log_event(logger, "get_learning_event_not_found", level=logging.WARNING, event_id=event_id)
                    self._send_json(404, {"error": str(exc)})
                    return
                self._send_json(200, event)
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                payload = self._read_json_body()
            except json.JSONDecodeError:
                self._send_json(400, {"error": "Invalid JSON body"})
                return
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return

            if path == "/analyze":
                try:
                    result = service.analyze(payload)
                except ValueError as exc:
                    log_event(logger, "analyze_bad_request", level=logging.WARNING, error=str(exc))
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    log_event(logger, "analyze_unhandled_error", level=logging.ERROR, error=str(exc))
                    self._send_json(500, {"error": f"Unhandled server error: {exc}"})
                    return
                self._send_json(200, result)
                return

            review_match = LEARNING_REVIEW_PATH.match(path)
            if review_match:
                event_id = unquote(review_match.group(1))
                try:
                    result = service.review_learning_event(event_id=event_id, payload=payload)
                except ValueError as exc:
                    code = 404 if "not found" in str(exc).lower() else 400
                    log_event(
                        logger,
                        "review_learning_event_failed",
                        level=logging.WARNING,
                        event_id=event_id,
                        status_code=code,
                        error=str(exc),
                    )
                    self._send_json(code, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    log_event(logger, "review_learning_event_unhandled_error", level=logging.ERROR, event_id=event_id, error=str(exc))
                    self._send_json(500, {"error": f"Unhandled server error: {exc}"})
                    return
                self._send_json(200, result)
                return

            publish_match = LEARNING_PUBLISH_PATH.match(path)
            if publish_match:
                event_id = unquote(publish_match.group(1))
                try:
                    result = service.publish_learning_event(event_id=event_id, payload=payload)
                except ValueError as exc:
                    code = 404 if "not found" in str(exc).lower() else 400
                    log_event(
                        logger,
                        "publish_learning_event_failed",
                        level=logging.WARNING,
                        event_id=event_id,
                        status_code=code,
                        error=str(exc),
                    )
                    self._send_json(code, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    log_event(logger, "publish_learning_event_unhandled_error", level=logging.ERROR, event_id=event_id, error=str(exc))
                    self._send_json(500, {"error": f"Unhandled server error: {exc}"})
                    return
                self._send_json(200, result)
                return

            self._send_json(404, {"error": "Not found"})

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            return

        def _send_json(self, code: int, payload: object) -> None:
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, path: Path) -> None:
            if not path.exists() or not path.is_file():
                self._send_json(404, {"error": "Not found"})
                return
            content_type, _ = mimetypes.guess_type(str(path))
            mime = content_type or "application/octet-stream"
            payload = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _read_json_body(self) -> dict[str, object]:
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length).decode("utf-8") if content_length else "{}"
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be an object")
            return payload

        @staticmethod
        def _query_text(query: dict[str, list[str]], key: str) -> str | None:
            values = query.get(key, [])
            if not values:
                return None
            text = values[0].strip()
            return text or None

        @staticmethod
        def _query_int(
            query: dict[str, list[str]],
            key: str,
            default: int,
            minimum: int,
            maximum: int,
        ) -> int:
            values = query.get(key, [])
            if not values:
                return default
            try:
                parsed = int(values[0])
            except ValueError:
                return default
            return max(minimum, min(maximum, parsed))

    return Handler


def main() -> None:
    _bootstrap_env()
    configure_logging()
    logger = logging.getLogger("supportmind.api")
    parser = argparse.ArgumentParser(description="SupportMind AI local API server")
    parser.add_argument("--dataset", required=True, help="Path to workbook (.xlsx)")
    parser.add_argument(
        "--state-db",
        default="",
        help="Optional path to SQLite state DB for learning events/lineage/audit",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8080, help="Bind port")
    args = parser.parse_args()

    service = SupportMindService(
        dataset_path=args.dataset,
        state_db_path=args.state_db or None,
    )
    handler = build_handler(service)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    log_event(
        logger,
        "api_server_started",
        host=args.host,
        port=args.port,
        dataset_path=args.dataset,
        state_db_path=args.state_db or "",
    )

    print(f"SupportMind API listening on http://{args.host}:{args.port}")
    print(
        "Endpoints: GET /health, GET /learning/events, GET /learning/events/{id}, "
        "GET /learning/lineage, GET /learning/audit, GET /qa/prompt, GET /, POST /analyze, "
        "POST /learning/events/{id}/review, POST /learning/events/{id}/publish"
    )

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
