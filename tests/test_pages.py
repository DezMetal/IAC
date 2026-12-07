"""Interface components and the pages made of them (G&A standard section 10, step 3).

2026-12-07: the IAC Builder could not give an app a face it had not hand-
written, so a chat app could not take a line of input. Components are now
registered by providers (an IAC App's `components`), a page app is made of
them, and a script checks the page. Each test below fails on the fault it
names: an invented class, a field with no label, a form whose answer goes
nowhere, a page calling an operation it does not name, a file served that the
catalog never declared.
"""
import json
import os
import re
import socket
import sys
import threading
import urllib.error
import urllib.request

import pytest

LAB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if LAB not in sys.path:
    sys.path.insert(0, LAB)

from IAC.apps import components, page as page_mod  # noqa: E402
from IAC.apps.registry import Registry  # noqa: E402

DSS = os.path.join(LAB, "DSS")


def _provider(tmp_path, name="kit", css=".kit-box{}", comps=None, extra_files=()):
    root = tmp_path / name
    root.mkdir()
    (root / "kit.css").write_text(css, encoding="utf-8")
    (root / "view.js").write_text("window.KitView={mount:function(){}};", encoding="utf-8")
    for f in extra_files:
        (root / f).write_text("secret", encoding="utf-8")
    (root / "components.json").write_text(json.dumps({
        "catalog": "1.0", "provider": name, "summary": "a test kit",
        "assets": {"css": ["kit.css"]},
        "components": comps or {
            "box": {"kind": "layout", "summary": "a box",
                    "html": "<div class=\"kit-box\">{{{children}}}</div>", "props": {}},
            "bad": {"kind": "content", "summary": "uses a class nobody wrote",
                    "html": "<p class=\"kit-invented\">{{text}}</p>",
                    "props": {"text": {"type": "string", "required": True}}},
            "view": {"kind": "view", "summary": "a mounted view",
                     "mount": {"script": "view.js", "global": "KitView"},
                     "props": {"op": {"type": "op", "required": True},
                               "id": {"type": "id", "default": "v"}}}}}), encoding="utf-8")
    (root / "cellapp.json").write_text(json.dumps({
        "cellapp": "1.0", "name": name, "components": "components.json",
        "commands": {"noop": {"run": "os:getcwd"}}}), encoding="utf-8")
    return root


def _found(tmp_path=None, **kw):
    roots = [DSS] + ([str(tmp_path)] if tmp_path is not None else [])
    if tmp_path is not None:
        _provider(tmp_path, **kw)
    found, errors = components.providers(Registry(roots=roots))
    assert not errors, errors
    return found


GOOD = {"page": "1.0", "title": "Ask", "body": [{"use": "dss/grid", "children": [
    {"use": "dss/card", "children": [
        {"use": "dss/heading", "props": {"text": "Ask"}},
        {"use": "dss/form", "props": {"op": "core.push", "result": "answer"}, "children": [
            {"use": "dss/textarea", "props": {"id": "msg", "name": "data", "label": "Message"}},
            {"use": "dss/button", "props": {"label": "Send"}}]}]},
    {"use": "dss/card", "children": [
        {"use": "dss/heading", "props": {"text": "Answer"}},
        {"use": "dss/output", "props": {"id": "answer"}}]}]}]}


def test_every_class_in_the_dss_catalog_exists_in_dss_css():
    found = _found()
    css = open(os.path.join(DSS, "dss.css"), encoding="utf-8").read()
    missing = set()
    for name, spec in found["dss"]["components"].items():
        templates = [spec.get("html") or ""]
        for p in (spec.get("props") or {}).values():
            templates += [str(v) for v in p.get("values") or []] + [str(p.get("default") or "")]
        for text in templates:
            for c in re.findall(r"\bdss-[a-z0-9-]*[a-z0-9]", text):
                if not re.search(r"\." + re.escape(c) + r"(?![\w-])", css):
                    missing.add((name, c))
    assert not missing, "classes the catalog uses that dss.css does not have: %s" % sorted(missing)


def test_a_sound_page_passes_and_names_its_operations():
    v = page_mod.check(GOOD, _found())
    assert v["passed"], v["problems"]
    assert v["ops"] == ["core.push"]


def test_an_invented_class_fails(tmp_path):
    found = _found(tmp_path)
    page = {"page": "1.0", "title": "x", "body": [
        {"use": "kit/box", "children": [{"use": "kit/bad", "props": {"text": "hello"}}]}]}
    v = page_mod.check(page, found)
    assert not v["passed"]
    assert any("kit-invented" in p["message"] for p in v["problems"]), v["problems"]


def test_a_field_with_no_label_fails_and_an_empty_required_prop_is_missing():
    page = json.loads(json.dumps(GOOD))
    area = page["body"][0]["children"][0]["children"][1]["children"][0]
    area["props"]["label"] = "  "
    v = page_mod.check(page, _found())
    assert not v["passed"]
    assert any("label" in p["message"] for p in v["problems"]), v["problems"]


def test_a_form_whose_answer_goes_nowhere_fails():
    page = json.loads(json.dumps(GOOD))
    page["body"][0]["children"][0]["children"][1]["props"]["result"] = "elsewhere"
    v = page_mod.check(page, _found())
    assert any(p["rule"] == "WEB_STANDARDS 9" for p in v["problems"]), v["problems"]


def test_forbidden_words_and_unknown_components_fail():
    page = {"page": "1.0", "title": "x", "body": [
        {"use": "dss/text", "props": {"text": "We answer within 24 hours."}},
        {"use": "dss/nothing"}]}
    rules = {p["rule"] for p in page_mod.check(page, _found())["problems"]}
    assert {"words", "component"} <= rules


def test_a_lone_card_is_a_warning_not_a_failure():
    page = {"page": "1.0", "title": "x", "body": [
        {"use": "dss/card", "children": [{"use": "dss/text", "props": {"text": "One statement."}}]}]}
    v = page_mod.check(page, _found())
    assert v["passed"] and any(w["rule"] == "WEB_STANDARDS 8" for w in v["warnings"])


def test_props_are_escaped_so_a_page_cannot_inject_markup():
    page = {"page": "1.0", "title": "x", "body": [
        {"use": "dss/text", "props": {"text": "<script>alert(1)</script>"}}]}
    html = page_mod.render(page, _found())["html"]
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_a_view_mounts_and_only_declared_files_are_served(tmp_path):
    found = _found(tmp_path, extra_files=("private.txt",))
    r = page_mod.render({"page": "1.0", "title": "x", "body": [
        {"use": "kit/view", "props": {"op": "core.push"}}]}, found)
    assert 'data-mount="KitView"' in r["html"] and r["ops"] == ["core.push"]
    assert components.asset_path(found, "kit", "view.js")
    assert components.asset_path(found, "kit", "kit.css")
    assert components.asset_path(found, "kit", "private.txt") is None
    assert components.asset_path(found, "kit", "../kit/kit.css") is None


def test_a_broken_catalog_is_reported_not_skipped(tmp_path):
    _provider(tmp_path, comps={"x": {"kind": "content", "summary": "s",
                                     "html": "<p>{{nope}}</p>", "props": {}}})
    found, errors = components.providers(Registry(roots=[str(tmp_path)]))
    assert "kit" not in found
    assert any("{{nope}}" in e["problem"] for e in errors), errors


def test_scaffold_refuses_a_failing_page_and_makes_a_passing_one(tmp_path):
    from IAC.apps.scaffold import scaffold
    bad = json.loads(json.dumps(GOOD))
    bad["body"][0]["children"][0]["children"][1]["props"]["result"] = "elsewhere"
    with pytest.raises(ValueError):
        scaffold("asker", str(tmp_path), kind="page", page=bad)
    assert not (tmp_path / "asker").exists()
    made = scaffold("asker", str(tmp_path), kind="page", page=GOOD, port=5299)
    manifest = json.loads((tmp_path / "asker" / "cellapp.json").read_text(encoding="utf-8"))
    assert manifest["commands"]["serve"]["run"] == "IAC.apps.page_server:main"
    assert json.loads((tmp_path / "asker" / "page.json").read_text(encoding="utf-8")) == GOOD
    assert made["kind"] == "page"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_the_page_server_runs_only_the_pages_own_operations(tmp_path):
    from http.server import ThreadingHTTPServer
    from IAC.apps import page_server
    path = tmp_path / "page.json"
    path.write_text(json.dumps(GOOD), encoding="utf-8")
    port = _free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), page_server.make_handler(page_server.PageApp(str(path))))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port

    def post(op, header=True):
        req = urllib.request.Request(base + "/api/call", data=json.dumps({"op": op, "args": {
            "payload_key": "k", "data": {"x": 1}}}).encode(), method="POST",
            headers={"Content-Type": "application/json", **({"X-IAC-Page": "1"} if header else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        with urllib.request.urlopen(base + "/", timeout=60) as r:
            html = r.read().decode()
        assert 'data-op="core.push"' in html and "page.js" in html and "does not pass" not in html
        status, body = post("core.push")
        assert status == 200 and body["result"]["status"] == "ok", body
        status, body = post("filesystem.write")
        assert status == 403 and "not one of this page's operations" in body["error"]
        status, _ = post("core.push", header=False)
        assert status == 403
    finally:
        srv.shutdown()
