from __future__ import annotations

import json
import mimetypes
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .service import SeedEditorService, SeedEditorValidationError


STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_server(
    repo_root: str | Path, host: str = "127.0.0.1", port: int = 8765
) -> ThreadingHTTPServer:
    service = SeedEditorService(repo_root=repo_root)
    handler_class = build_handler(service)
    return ThreadingHTTPServer((host, port), handler_class)


def build_handler(service: SeedEditorService) -> type[BaseHTTPRequestHandler]:
    class SeedEditorHandler(BaseHTTPRequestHandler):
        server_version = "ChartBenchSeedEditor/0.1"

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                self._serve_static("seed_editor.html")
                return
            if path.startswith("/static/"):
                self._serve_static(path.removeprefix("/static/"))
                return
            if path.startswith("/api/seed/"):
                seed_id = unquote(path.removeprefix("/api/seed/"))
                payload = service.load_seed_documents(seed_id)
                self._send_json(HTTPStatus.OK, payload)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found."})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            payload = self._read_json_body()
            if payload is None:
                return

            if parsed.path == "/api/validate":
                result = service.validate_payload(payload)
                self._send_json(HTTPStatus.OK, asdict(result))
                return

            if parsed.path == "/api/save":
                try:
                    result = service.save_payload(payload)
                except SeedEditorValidationError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, asdict(exc.result))
                    return
                self._send_json(HTTPStatus.OK, asdict(result))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found."})

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            return

        def _read_json_body(self) -> dict | None:
            content_length = int(self.headers.get("Content-Length", "0"))
            try:
                body = self.rfile.read(content_length).decode("utf-8") if content_length else "{}"
                payload = json.loads(body)
            except json.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"detail": "Invalid JSON request body."})
                return None

            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"detail": "Expected a JSON object body."})
                return None
            return payload

        def _serve_static(self, file_name: str) -> None:
            static_path = (STATIC_DIR / file_name).resolve()
            valid_path = static_path.is_file() and (
                static_path == STATIC_DIR / file_name or STATIC_DIR in static_path.parents
            )
            if not valid_path:
                self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Static file not found."})
                return

            content_type, _ = mimetypes.guess_type(static_path.name)
            data = static_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: HTTPStatus, payload: dict) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return SeedEditorHandler


def main() -> None:
    import argparse
    import webbrowser

    parser = argparse.ArgumentParser(description="Run the ChartBench seed editor.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--repo-root", default=Path.cwd())
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args()

    server = create_server(repo_root=Path(args.repo_root), host=args.host, port=args.port)
    host, port = server.server_address
    url = f"http://{host}:{port}"
    print(f"Seed editor running at {url}")
    if args.open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
