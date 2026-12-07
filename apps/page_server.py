# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
"""
Serve an IAC App of kind `page`: its page.json, rendered from the registered
components, inside the shared shell, on loopback.

    python3 -m IAC.apps.page_server page.json [--port 5200]

The app's one command runs this from the app's folder. What it answers:

    GET  /                  the page (apps/ui.shell around apps/page.render)
    GET  /ui/dss.css|js     the shell's DSS (apps/ui.serve_ui_request)
    GET  /page.js           the page runtime
    GET  /c/<provider>/<f>  a file a provider's catalog declares (asset or view)
    POST /api/call          {op, args}: ONE OF THE PAGE'S OWN OPERATIONS, run
                            through the IAC registry. Anything else is refused.

The page is read and checked on every GET, so an edit shows on reload. A page
that fails its check is still served, with the problems on it, because a page
that silently does not appear is the worse fault.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
_LAB = os.path.dirname(os.path.dirname(_HERE))
if _LAB not in sys.path:
    sys.path.insert(0, _LAB)

from IAC.apps import components, page as page_mod, ui  # noqa: E402

LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
MAX_BODY = 256 * 1024
_boot = threading.Lock()
_booted = False


def registry():
    global _booted
    from IAC.registry import get_registry
    if not _booted:
        with _boot:
            if not _booted:
                import contextlib
                import io
                from IAC.iac import bootstrap
                with contextlib.redirect_stdout(io.StringIO()):
                    bootstrap()
                _booted = True
    return get_registry()


class PageApp:
    def __init__(self, path, name=None):
        self.path = os.path.abspath(path)
        self.name = name or os.path.basename(os.path.dirname(self.path))

    def load(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        found, errors = components.providers()
        return data, found, errors

    def html(self):
        try:
            data, found, errors = self.load()
        except (OSError, ValueError) as exc:
            return ui.shell(self.name, '<section class="dss-card dss-card--flat" role="alert"><p>'
                            'The page could not be read: %s</p></section>' % html.escape(str(exc)))
        rendered = page_mod.render(data, found)
        verdict = page_mod.check(data, found, registry())
        notes = ""
        if not verdict["passed"] or errors:
            items = "".join("<li>%s: %s</li>" % (html.escape(p["where"]), html.escape(p["message"]))
                            for p in verdict["problems"])
            items += "".join("<li>%s: %s</li>" % (html.escape(e["app"]), html.escape(e["problem"]))
                             for e in errors)
            notes = ('<section class="dss-card dss-card--flat" role="alert"><h2>This page does not '
                     'pass its check</h2><ul>%s</ul></section>' % items)
        styles, scripts = [], []
        shell_dss = ui._lab_dss()
        for prov, rel, kind in rendered["assets"]:
            path = components.asset_path(found, prov, rel)
            if path and shell_dss and os.path.isfile(os.path.join(shell_dss, os.path.basename(path))) \
                    and os.path.samefile(path, os.path.join(shell_dss, os.path.basename(path))):
                continue  # the shell already carries DSS
            (styles if kind == "css" else scripts).append("c/%s/%s" % (prov, rel))
        for use in sorted(set(rendered["used"])):
            cat, spec = components.component(found, use)
            if spec and spec.get("mount"):
                src = "c/%s/%s" % (cat["provider"], spec["mount"]["script"])
                if src not in scripts:
                    scripts.append(src)
        scripts.append("page.js")
        return ui.shell(str(data.get("title") or self.name), notes + rendered["html"],
                        subtitle=str(data.get("summary") or ""), scripts=scripts, styles=styles,
                        layout=data.get("layout") if data.get("layout") in ("page", "app") else "page",
                        no_js="This page sends what you type to IAC operations, which needs JavaScript.")

    def ops(self):
        data, found, _ = self.load()
        return set(page_mod.render(data, found)["ops"])


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, status, ctype, body):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status, obj):
            self._send(status, "application/json; charset=utf-8", json.dumps(obj, default=str))

        def _loopback(self):
            return self.client_address[0] in LOOPBACK

        def do_GET(self):
            if not self._loopback():
                return self._json(403, {"error": "This page answers this machine only."})
            route = self.path.split("?", 1)[0]
            if route in ("/", "/index.html"):
                return self._send(200, "text/html; charset=utf-8", app.html())
            handled = ui.serve_ui_request(route)
            if handled:
                return self._send(*handled)
            if route == "/page.js":
                with open(os.path.join(_HERE, "page.js"), "rb") as fh:
                    return self._send(200, "application/javascript; charset=utf-8", fh.read())
            if route.startswith("/c/"):
                prov, _, rel = route[3:].partition("/")
                found, _ = components.providers()
                path = components.asset_path(found, prov, rel)
                if path:
                    ctype = ("text/css; charset=utf-8" if path.endswith(".css")
                             else "application/javascript; charset=utf-8")
                    with open(path, "rb") as fh:
                        return self._send(200, ctype, fh.read())
            return self._json(404, {"error": "Not here."})

        def _refuse(self, status, message):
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
                return self._refuse(403, "This page answers this machine only.")
            if self.headers.get("X-IAC-Page") != "1":
                return self._refuse(403, "Missing the X-IAC-Page header.")
            if self.path.split("?", 1)[0] != "/api/call":
                return self._refuse(404, "Not here.")
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._refuse(413, "Too large.")
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(400, {"error": "The body is not JSON."})
            op, args = body.get("op"), body.get("args") or {}
            if not isinstance(args, dict):
                return self._json(400, {"error": "args must be an object"})
            allowed = app.ops()
            if op not in allowed:
                return self._json(403, {"error": "%s is not one of this page's operations (%s)"
                                                 % (op, ", ".join(sorted(allowed)) or "none")})
            # The page acts as itself, never as the operator: a domain that
            # lets its operator write directly (dash.*) proposes a page's
            # change instead.
            result = registry().execute(op, args, {"source": "iac-page:%s" % app.name,
                                                   "caller": "page:%s" % app.name})
            return self._json(200, {"op": op, "result": result})

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve an IAC App page (page.json).")
    parser.add_argument("page", nargs="?", default="page.json")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT") or 5200))
    args = parser.parse_args(argv)
    app = PageApp(args.page)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(app))
    print("[page] %s on http://127.0.0.1:%d/" % (app.name, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
