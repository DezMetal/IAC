# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""
The IAC Builder's HTTP surface. Every route is a thin call into api.py.

    GET  /                       the builder, in the shared DSS shell
    GET  /api/operations         the live registry
    GET  /api/pipelines          every pipeline file
    GET  /api/pipeline?name=     one pipeline, with its stamp
    POST /api/pipeline/save      {name, pipeline, overwrite, base_stamp}
    POST /api/validate           {pipeline}
    POST /api/run                {pipeline}
    POST /api/call               {op, args}   any registered operation,
                                              apps.* included
    GET  /api/agents/status      whether DNLAAS is here
    GET  /api/agents?host=       the specs in a host folder
    GET  /api/agent?host=&key=   one spec
    POST /api/agent/check        {spec, host}
    POST /api/agent/save         {spec, host, overwrite}

Loopback only. Every POST needs the header `X-IAC-Builder: 1`, which a form
or a page on another site cannot send, so nothing elsewhere can run an
operation through a visitor's browser. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import api

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
STATIC_FILES = {"builder.css": "text/css; charset=utf-8",
                "builder.js": "application/javascript; charset=utf-8"}
LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
MAX_BODY = 8 * 1024 * 1024
DEFAULT_PORT = 5100

try:
    from IAC.apps import ui
except Exception:  # said on the page, never a blank screen
    ui = None


def page() -> str:
    if ui is None:
        return ("<!doctype html><title>IAC Builder</title><p>IAC.apps.ui could not be "
                "imported, so there is no DSS shell. Run the builder from a tree that "
                "has IAC/apps.</p>")
    body = (STATIC / "body.html").read_text(encoding="utf-8")
    return ui.shell("IAC Builder", body=body, layout="app", eyebrow="IAC",
                    subtitle="Build, run and export pipelines and IAC Apps, and check agents.",
                    styles=["/static/builder.css"], scripts=["/static/builder.js"],
                    no_js="The builder needs JavaScript. Pipelines are plain JSON files in "
                          "IAC/pipelines and run from the command line with IAC/runner.py.")


class Handler(BaseHTTPRequestHandler):
    server_version = "IACBuilder/1.0"

    def log_message(self, *args):
        pass

    def _send(self, status, ctype, body):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionError, OSError):
            pass

    def _json(self, status, obj):
        self._send(status, "application/json; charset=utf-8",
                   json.dumps(obj, default=str, ensure_ascii=False))

    def _loopback(self) -> bool:
        return self.client_address[0] in LOOPBACK

    def do_GET(self):
        if not self._loopback():
            return self._json(403, {"error": "The builder answers this machine only."})
        parts = urlsplit(self.path)
        path, q = parts.path, {k: v[-1] for k, v in parse_qs(parts.query).items()}
        if ui is not None:
            handled = ui.serve_ui_request(path)
            if handled:
                return self._send(*handled)
        if path in ("/", "/index.html"):
            return self._send(200, "text/html; charset=utf-8", page())
        if path.startswith("/static/"):
            name = path[len("/static/"):]
            if name in STATIC_FILES:
                return self._send(200, STATIC_FILES[name], (STATIC / name).read_bytes())
            return self._json(404, {"error": "no such file"})
        routes = {
            "/api/operations": lambda: api.operations(),
            "/api/pipelines": lambda: {"pipelines": api.pipelines()},
            "/api/pipeline": lambda: api.load_pipeline(q.get("name")),
            "/api/agents/status": lambda: api.agents_available(),
            "/api/agents": lambda: {"agents": api.agent_list(q.get("host"))},
            "/api/agent": lambda: api.agent_load(q.get("host"), q.get("key")),
        }
        return self._answer(routes.get(path))

    def _refuse(self, status, message):
        """Answer a POST without using it. The body is read first (up to the
        size limit) and the connection closed after: answering with the body
        unread made Windows abort the client mid-send (WinError 10053), so a
        refusal sometimes arrived as a dropped connection instead of its
        status -- the builder's own gate failed intermittently on it."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)
        self.close_connection = True
        return self._json(status, {"error": message})

    def do_POST(self):
        if not self._loopback():
            return self._refuse(403, "The builder answers this machine only.")
        if self.headers.get("X-IAC-Builder") != "1":
            return self._refuse(403, "Missing the X-IAC-Builder header.")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._refuse(413, "Too large.")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"error": "The body is not JSON."})
        if not isinstance(body, dict):
            return self._json(400, {"error": "The body must be a JSON object."})
        routes = {
            "/api/pipeline/save": lambda: api.save_pipeline(
                body.get("name"), body.get("pipeline"),
                overwrite=bool(body.get("overwrite")), base_stamp=body.get("base_stamp")),
            "/api/validate": lambda: api.validate(body.get("pipeline")),
            "/api/run": lambda: api.run(body.get("pipeline")),
            "/api/call": lambda: api.call(body.get("op"), body.get("args")),
            "/api/agent/check": lambda: api.agent_check(body.get("spec"), body.get("host")),
            "/api/agent/save": lambda: api.agent_save(
                body.get("host"), body.get("spec"), overwrite=bool(body.get("overwrite"))),
        }
        return self._answer(routes.get(urlsplit(self.path).path))

    def _answer(self, fn):
        if fn is None:
            return self._json(404, {"error": "No such route."})
        try:
            return self._json(200, fn())
        except api.BuilderError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:  # said, with its type, never a silent 500
            return self._json(500, {"error": "%s: %s" % (type(e).__name__, e)})


def _configured_port() -> int:
    for name in ("config.local.json", "config.json"):
        try:
            port = json.loads((HERE / name).read_text(encoding="utf-8")).get("port")
            if port:
                return int(port)
        except (OSError, ValueError, TypeError):
            continue
    return DEFAULT_PORT


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m IAC.builder",
                                     description="The IAC Builder, on loopback.")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    port = args.port or _configured_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    print("IAC Builder on http://127.0.0.1:%d/" % port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
