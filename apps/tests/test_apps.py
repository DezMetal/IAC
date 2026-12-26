# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""
Tests for the IAC Launcher.

Everything here works on a temporary tree, so the suite neither needs nor
touches the apps actually installed on this machine. The parts worth testing
are the ones that are easy to get wrong and quiet when wrong: manifest
validation, bundle safety, and whether a dead process is reported as dead.

Run:  python3 IAC/apps/tests/test_apps.py
"""

import io
import json
import ast
import os
import shutil
import stat
import sys
import tarfile
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

from IAC.apps import (Manifest, Registry, Runner, check,  # noqa: E402
                      export_app, import_bundle, inspect_bundle, load)
from IAC.apps.console import safe, say  # noqa: E402
from IAC.apps.manifest import MANIFEST_NAME, find_in  # noqa: E402

_passed, _failed, _skipped = [], [], []


def ok(name, condition, detail=""):
    if condition:
        _passed.append(name)
        print("  ok    %s" % name)
    else:
        _failed.append((name, detail))
        print("  FAIL  %s %s" % (name, "-- " + detail if detail else ""))


def skip(name, why):
    _skipped.append((name, why))
    print("  skip  %s -- %s" % (name, why))


GOOD = {
    "cellapp": "1.0", "name": "demo-app", "title": "Demo",
    "summary": "A test app.", "version": "1.2",
    "domain": "demo", "register": "demo.ops:register",
    "commands": {"serve": {"run": "demo.service:main", "service": True,
                           "port": 9999},
                 "once": {"run": "demo.cli:main", "args": ["once"]}},
    "requires": {"cell": True, "python": ">=3.9",
                 "packages": ["definitely-not-installed-xyz"],
                 "capabilities": ["audio-in"]},
    "compute": {"mode": "local"},
}


def _tree(data=None, name="demo-app", with_config=False):
    """A throwaway app directory."""
    root = tempfile.mkdtemp(prefix="apps-test-")
    app = os.path.join(root, name)
    os.makedirs(app)
    with io.open(os.path.join(app, MANIFEST_NAME), "w",
                 encoding="utf-8") as handle:
        json.dump(data if data is not None else GOOD, handle)
    with io.open(os.path.join(app, "code.py"), "w", encoding="utf-8") as h:
        h.write("# app code\n")
    os.makedirs(os.path.join(app, "__pycache__"), exist_ok=True)
    with io.open(os.path.join(app, "__pycache__", "x.pyc"), "w") as h:
        h.write("cached")
    os.makedirs(os.path.join(app, "models"), exist_ok=True)
    with io.open(os.path.join(app, "models", "big.gguf"), "w") as h:
        h.write("weights" * 100)
    if with_config:
        with io.open(os.path.join(app, "config.json"), "w",
                     encoding="utf-8") as h:
            json.dump({"provider_host": "http://secret-host:8757/v1",
                       "api_key": "a-secret"}, h)
    return root, app


# ── manifests ─────────────────────────────────────────────────────────────

def test_manifest():
    print("\nmanifest")
    good = Manifest(GOOD, path="/x/demo-app/cellapp.json")
    ok("a good manifest is valid", good.valid, str(good.problems()))
    ok("reads its name and version",
       good.name == "demo-app" and good.version == "1.2")
    ok("lists commands", set(good.commands) == {"serve", "once"})
    ok("knows which are services", set(good.services()) == {"serve"})
    ok("reads requirements",
       good.needs_cell and good.capabilities == ["audio-in"])
    ok("reads the compute mode", good.compute_mode == "local")

    cases = (
        ({k: v for k, v in GOOD.items() if k != "cellapp"}, "cellapp"),
        ({**GOOD, "name": "Bad Name"}, "lowercase"),
        ({**GOOD, "name": ""}, "name"),
        ({**GOOD, "commands": {}}, "nothing to run"),
        ({**GOOD, "commands": {"x": {"run": "no-colon"}}}, "module:callable"),
        ({**GOOD, "register": "no-colon"}, "module:callable"),
        ({**GOOD, "compute": {"mode": "sideways"}}, "home, local"),
        ({**GOOD, "requires": {"capabilities": ["telepathy"]}}, "unknown"),
    )
    for data, expected in cases:
        manifest = Manifest(data)
        problems = " ".join(manifest.problems())
        ok("rejects %s" % expected, expected in problems,
           "problems were: %s" % problems[:110])

    unknown = Manifest({**GOOD, "wat": 1})
    ok("an unknown key is carried, not dropped",
       "wat" in unknown.unknown_keys() and unknown.valid,
       "the operator's file is the authority on what they meant")

    root, _app = _tree()
    try:
        found = find_in(root)
        ok("discovery finds a manifest", len(found) == 1, str(found))
        manifest = load(found[0])
        ok("loading gives the same app", manifest.name == "demo-app")
    finally:
        shutil.rmtree(root, ignore_errors=True)

    bad = tempfile.mkdtemp(prefix="apps-bad-")
    try:
        path = os.path.join(bad, MANIFEST_NAME)
        with io.open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        try:
            load(path)
            ok("bad JSON is refused with a line number", False)
        except ValueError as exc:
            ok("bad JSON is refused with a line number", "line" in str(exc),
               str(exc))
    finally:
        shutil.rmtree(bad, ignore_errors=True)


def test_tools_and_data():
    print("\ntools and data blocks")
    tools = {"command": "serve", "status": "/api/s",
             "list": [{"id": "labels", "title": "Labels", "page": "/labels"},
                      {"id": "b-2", "title": "B", "page": "/b", "blurb": "x"}]}
    data = {"command": "serve", "status": "/d", "sync": "/ds", "drop": "/dd", "publish": "/dp"}
    good = Manifest({**GOOD, "tools": tools, "data": data})
    ok("a valid tools+data manifest has no problems", not good.problems(),
       str(good.problems()))
    ok("tools and data are in to_dict",
       good.to_dict()["tools"]["list"][0]["id"] == "labels"
       and good.to_dict()["data"]["sync"] == "/ds")
    ok("a data block's publish path reaches a Dash (2026-12-02)", good.to_dict()["data"]["publish"] == "/dp")
    ok("absent blocks are None", Manifest(GOOD).tools is None
       and Manifest(GOOD).data_sources is None)

    def bad(expected, **blocks):
        text = " ".join(Manifest({**GOOD, **blocks}).problems())
        ok("rejects %s" % expected, expected in text, text[:110])

    bad("which this app does not have", tools={**tools, "command": "nope"})
    bad("not a service", tools={**tools, "command": "once"})
    bad("lowercase letters", tools={**tools, "list": [
        {"id": "Bad Id", "title": "T", "page": "/p"}]})
    bad("repeats the id", tools={**tools, "list": [
        {"id": "a", "title": "T", "page": "/p"},
        {"id": "a", "title": "U", "page": "/q"}]})
    bad("page 'nolead'", tools={**tools, "list": [
        {"id": "a", "title": "T", "page": "nolead"}]})
    bad("needs a 'status'", data={"command": "serve"})
    bad("must be a path", data={**data, "drop": "drop"})
    bad("must be a path", data={**data, "publish": "publish"})

    urls = good.tool_urls()
    ok("tool_urls with a port",
       urls == {"labels": "http://127.0.0.1:9999/labels",
                "b-2": "http://127.0.0.1:9999/b"}, str(urls))
    spec = {**GOOD, "commands": {"serve": {"run": "demo.s:main",
                                           "service": True}},
            "tools": tools}
    ok("tool_urls without a port",
       Manifest(spec).tool_urls() == {"labels": None, "b-2": None})


def test_registry():
    print("\nregistry")
    root, _ = _tree()
    try:
        registry = Registry([root])
        ok("finds the app", registry.names() == ["demo-app"])
        ok("get() works", registry.get("demo-app") is not None)
        ok("get() on an unknown name is None",
           registry.get("nope") is None)

        ready, findings = check(registry.get("demo-app"))
        ok("a missing package makes it not ready", not ready)
        missing = [f for f in findings if f["ok"] is False]
        ok("every gap names a fix",
           all(f["detail"] for f in missing), str(missing))
        ok("the missing package is named",
           any("definitely-not-installed-xyz" in (f["detail"] or "")
               for f in missing))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # Two apps with one name: reported, not silently shadowed.
    root2 = tempfile.mkdtemp(prefix="apps-dup-")
    try:
        for sub in ("one", "two"):
            app = os.path.join(root2, sub)
            os.makedirs(app)
            with io.open(os.path.join(app, MANIFEST_NAME), "w",
                         encoding="utf-8") as handle:
                json.dump(GOOD, handle)
        registry = Registry([root2])
        ok("a duplicate name is reported",
           any("already uses the name" in e["error"]
               for e in registry.errors()), str(registry.errors()))
        ok("and one of them still loads", len(registry) == 1)
    finally:
        shutil.rmtree(root2, ignore_errors=True)


# ── bundles ───────────────────────────────────────────────────────────────

def test_bundles():
    print("\nbundles")
    root, app = _tree(with_config=True)
    out = tempfile.mkdtemp(prefix="apps-out-")
    try:
        manifest = load(os.path.join(app, MANIFEST_NAME))
        result = export_app(manifest, os.path.join(out, "demo.cellapp"))
        ok("export writes a file", os.path.isfile(result["path"]))

        with tarfile.open(result["path"], "r:gz") as tar:
            names = [m.name for m in tar.getmembers()]
        ok("the manifest travels",
           any(n.endswith(MANIFEST_NAME) for n in names))
        ok("the code travels", any(n.endswith("code.py") for n in names))
        ok("a config does NOT travel",
           not any(n.endswith("config.json") for n in names),
           "a config names hosts and keys that are wrong or secret elsewhere")
        ok("models do NOT travel",
           not any(n.endswith(".gguf") for n in names),
           "hundreds of MB the receiver may already have")
        ok("caches do NOT travel", not any(".pyc" in n for n in names))
        ok("bundle metadata is included",
           any(n.endswith(".bundle.json") for n in names))

        info = inspect_bundle(result["path"])
        ok("inspect reads it without unpacking",
           info["manifest"]["name"] == "demo-app")

        into = tempfile.mkdtemp(prefix="apps-in-")
        try:
            landed = import_bundle(result["path"], into)
            ok("import unpacks it", os.path.isdir(landed["path"]))
            ok("the imported app is discoverable",
               Registry([into]).names() == ["demo-app"])
            ok("import says nothing is configured yet",
               "not carry" in landed["next"] or "configured" in landed["next"])
            try:
                import_bundle(result["path"], into)
                ok("a second import refuses without overwrite", False)
            except ValueError as exc:
                ok("a second import refuses without overwrite",
                   "already exists" in str(exc))
        finally:
            shutil.rmtree(into, ignore_errors=True)

        # Carrying a config is possible but must be explicit and reported.
        with_config = export_app(manifest,
                                 os.path.join(out, "demo-cfg.cellapp"),
                                 include_config=True)
        with tarfile.open(with_config["path"], "r:gz") as tar:
            names = [m.name for m in tar.getmembers()]
        ok("include_config carries it when asked",
           any(n.endswith("config.json") for n in names))
        ok("and the bundle records that it did",
           inspect_bundle(with_config["path"])["meta"]["includes_config"])
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(out, ignore_errors=True)


def test_local_data_survives_an_update():
    """2026-11-30: updating Kiosk on a store's computer replaced (or, with its
    read-only kept exports, failed on) the records made on that computer. An
    app's `local` folders travel on a first install and are never overwritten."""
    print("\nlocal data survives an update")
    src = tempfile.mkdtemp(prefix="apps-src-")
    out = tempfile.mkdtemp(prefix="apps-out-")
    into = tempfile.mkdtemp(prefix="apps-in-")
    try:
        app = os.path.join(src, "store-app")
        os.makedirs(os.path.join(app, "data"))
        with open(os.path.join(app, MANIFEST_NAME), "w", encoding="utf-8") as f:
            json.dump({"cellapp": "1.0", "name": "store-app", "version": "1",
                       "commands": {"serve": {"run": "code:main"}}, "local": ["data"]}, f)
        with open(os.path.join(app, "code.py"), "w", encoding="utf-8") as f:
            f.write("V = 1\n")
        with open(os.path.join(app, "data", "record.txt"), "w", encoding="utf-8") as f:
            f.write("from the lab\n")
        manifest = load(os.path.join(app, MANIFEST_NAME))
        ok("the manifest reads `local`", manifest.local == ["data"])
        first = export_app(manifest, os.path.join(out, "v1.cellapp"))
        import_bundle(first["path"], into)
        rec = os.path.join(into, "store-app", "data", "record.txt")
        ok("a first install carries the local data", os.path.isfile(rec))

        with open(rec, "w", encoding="utf-8") as f:           # made on the store's computer
            f.write("made here\n")
        os.chmod(rec, stat.S_IREAD)                           # kept read-only, as kept exports are
        with open(os.path.join(app, "code.py"), "w", encoding="utf-8") as f:
            f.write("V = 2\n")
        with open(os.path.join(app, "data", "new_seed.txt"), "w", encoding="utf-8") as f:
            f.write("new\n")
        second = export_app(load(os.path.join(app, MANIFEST_NAME)), os.path.join(out, "v2.cellapp"))
        landed = import_bundle(second["path"], into, overwrite=True)
        with open(rec, encoding="utf-8") as f:
            ok("an update never overwrites a record made here", f.read() == "made here\n")
        with open(os.path.join(into, "store-app", "code.py"), encoding="utf-8") as f:
            ok("the code is updated", f.read() == "V = 2\n")
        ok("a new local file is still added",
           os.path.isfile(os.path.join(into, "store-app", "data", "new_seed.txt")))
        ok("the import says how many it kept", landed["kept_local"] == 1)
        ok("an import without a config says nothing is configured",
           landed["includes_config"] is False and landed["next"].startswith("Nothing is configured yet"))
        with open(os.path.join(app, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"port": 9001}, f)
        with open(os.path.join(app, "config.local.json"), "w", encoding="utf-8") as f:
            json.dump({"port": 9002, "pin": "1234"}, f)
        third = export_app(load(os.path.join(app, MANIFEST_NAME)), os.path.join(out, "v3.cellapp"),
                           include_config=True)
        said = import_bundle(third["path"], into, overwrite=True)
        ok("an import that carried its settings says so (2026-12-02)",
           said["includes_config"] is True and said["next"].startswith("Its shared settings came with it"))
        ok("this machine's settings never travel, even with the config",
           not os.path.exists(os.path.join(into, "store-app", "config.local.json")))
        # A release that stops carrying a code file (2026-12-14: the grass edition's old
        # web/app.js stayed on every store install and kept winning over the shared screen).
        os.makedirs(os.path.join(app, "web"), exist_ok=True)
        with open(os.path.join(app, "web", "app.js"), "w", encoding="utf-8") as f:
            f.write("old screen\n")
        withscreen = export_app(load(os.path.join(app, MANIFEST_NAME)), os.path.join(out, "v3b.cellapp"))
        import_bundle(withscreen["path"], into, overwrite=True)
        installed = os.path.join(into, "store-app")
        with open(os.path.join(installed, "config.local.json"), "w", encoding="utf-8") as f:
            f.write("{}")                                   # this machine's own settings
        with open(os.path.join(installed, "config.local.json.before-live"), "w", encoding="utf-8") as f:
            f.write("{}")                                   # and a copy of them made here
        os.makedirs(os.path.join(installed, "cache"), exist_ok=True)
        with open(os.path.join(installed, "cache", "tls.pem"), "w", encoding="utf-8") as f:
            f.write("cert\n")
        os.makedirs(os.path.join(installed, "logs"), exist_ok=True)
        with open(os.path.join(installed, "logs", "kiosk.log"), "w", encoding="utf-8") as f:
            f.write("log\n")
        os.remove(os.path.join(app, "web", "app.js"))
        dropped = export_app(load(os.path.join(app, MANIFEST_NAME)), os.path.join(out, "v3c.cellapp"))
        said = import_bundle(dropped["path"], into, overwrite=True)
        ok("an update removes a code file the release no longer carries",
           not os.path.exists(os.path.join(installed, "web", "app.js")))
        ok("what it removed is set aside, not deleted, and counted",
           said["set_aside"] == 1 and os.path.isfile(os.path.join(said["set_aside_to"], "web", "app.js")))
        ok("an update keeps this machine's data, settings, cache and logs",
           os.path.isfile(rec) and os.path.isfile(os.path.join(installed, "config.local.json"))
           and os.path.isfile(os.path.join(installed, "config.local.json.before-live"))
           and os.path.isfile(os.path.join(installed, "config.json"))
           and os.path.isfile(os.path.join(installed, "cache", "tls.pem"))
           and os.path.isfile(os.path.join(installed, "logs", "kiosk.log")))
        ok("the set-aside folder is outside the app", not said["set_aside_to"].startswith(installed + os.sep))
        for folder in (".dnetlab", ".claude"):
            os.makedirs(os.path.join(app, folder), exist_ok=True)
            with open(os.path.join(app, folder, "notes.md"), "w", encoding="utf-8") as f:
                f.write("the lab's own notes\n")
        fourth = export_app(load(os.path.join(app, MANIFEST_NAME)), os.path.join(out, "v4.cellapp"))
        with tarfile.open(fourth["path"], "r:gz") as tar:
            names = tar.getnames()
        ok("the lab's .dnetlab card and editor settings never travel",
           not [n for n in names if "/.dnetlab/" in n or "/.claude/" in n])
    finally:
        for d in (src, out, into):
            for dirpath, _, files in os.walk(d):
                for n in files:
                    os.chmod(os.path.join(dirpath, n), stat.S_IWRITE | stat.S_IREAD)
            shutil.rmtree(d, ignore_errors=True)


def test_app_terms():
    """2026-12-07: every app D-Net Lab ships carries its own terms, and nobody
    installs it without a named person accepting that version of them."""
    print("\napp terms")
    from IAC.apps.bundle import TERMS_RECORD, TermsRequired
    src = tempfile.mkdtemp(prefix="apps-src-")
    out = tempfile.mkdtemp(prefix="apps-out-")
    into = tempfile.mkdtemp(prefix="apps-in-")
    try:
        app = os.path.join(src, "termed")
        os.makedirs(app)
        with open(os.path.join(app, MANIFEST_NAME), "w", encoding="utf-8") as f:
            json.dump({"cellapp": "1.0", "name": "termed", "version": "1",
                       "commands": {"serve": {"run": "code:main"}}, "terms": "TERMS.txt"}, f)
        with open(os.path.join(app, "code.py"), "w", encoding="utf-8") as f:
            f.write("V = 1\n")
        manifest = load(os.path.join(app, MANIFEST_NAME))
        ok("a declared terms file that is missing is a problem",
           any("'terms' names" in p for p in manifest.problems()), manifest.problems())
        with open(os.path.join(app, "TERMS.txt"), "w", encoding="utf-8") as f:
            f.write("APP TERMS\nVersion 1.0 · 7 December 2026\n\nUse it well.\n")
        manifest = load(os.path.join(app, MANIFEST_NAME))
        ok("the manifest reads the terms and their version",
           manifest.terms and manifest.terms["version"] == "1.0" and not manifest.problems(),
           (manifest.terms, manifest.problems()))
        bundle = export_app(manifest, os.path.join(out, "t1.cellapp"))["path"]
        seen = inspect_bundle(bundle)["terms"]
        ok("inspect shows the terms a bundle carries",
           seen and seen["version"] == "1.0" and "Use it well." in seen["text"], seen)
        try:
            import_bundle(bundle, into)
            refused = False
        except TermsRequired as exc:
            refused = exc.terms["version"] == "1.0"
        ok("without acceptance nothing is installed",
           refused and not os.path.exists(os.path.join(into, "termed")))
        try:
            import_bundle(bundle, into, accepted={"name": "", "role": "owner"})
            nameless = False
        except TermsRequired:
            nameless = True
        ok("acceptance needs a name and a role", nameless and not os.path.exists(os.path.join(into, "termed")))
        landed = import_bundle(bundle, into, accepted={"name": "Sam", "role": "owner"})
        with open(os.path.join(into, "termed", TERMS_RECORD), encoding="utf-8") as f:
            record = json.load(f)
        ok("acceptance installs it and is recorded with the app",
           landed["terms"]["version"] == "1.0" and record["name"] == "Sam"
           and record["role"] == "owner" and record["version"] == "1.0", record)
        again = import_bundle(bundle, into, overwrite=True)
        ok("an update with the same terms does not ask again", again["terms"]["accepted"] == "earlier")
        with open(os.path.join(app, "TERMS.txt"), "w", encoding="utf-8") as f:
            f.write("APP TERMS\nVersion 1.1 · 8 December 2026\n\nNew.\n")
        shutil.copy(os.path.join(into, "termed", TERMS_RECORD), os.path.join(app, TERMS_RECORD))
        newer = export_app(load(os.path.join(app, MANIFEST_NAME)), os.path.join(out, "t2.cellapp"))["path"]
        with tarfile.open(newer, "r:gz") as tar:
            ok("a bundle never carries this machine's acceptance",
               not [n for n in tar.getnames() if n.endswith(TERMS_RECORD)])
        try:
            import_bundle(newer, into, overwrite=True)
            asked = False
        except TermsRequired:
            asked = True
        ok("new terms are asked again before the update", asked)
    finally:
        for d in (src, out, into):
            shutil.rmtree(d, ignore_errors=True)


def test_bundle_safety():
    """A bundle is untrusted input: a tar entry may try to escape."""
    print("\nbundle safety")
    out = tempfile.mkdtemp(prefix="apps-evil-")
    into = tempfile.mkdtemp(prefix="apps-dest-")
    try:
        path = os.path.join(out, "evil.cellapp")
        with tarfile.open(path, "w:gz") as tar:
            blob = json.dumps(GOOD).encode("utf-8")
            info = tarfile.TarInfo("demo-app/" + MANIFEST_NAME)
            info.size = len(blob)
            tar.addfile(info, io.BytesIO(blob))
            # The attack: a path that climbs out of the destination.
            escape = b"owned"
            info = tarfile.TarInfo("../escaped.txt")
            info.size = len(escape)
            tar.addfile(info, io.BytesIO(escape))

        result = import_bundle(path, into)
        ok("the escaping member was refused",
           result["refused_members"] >= 1, str(result))
        parent = os.path.dirname(os.path.abspath(into))
        ok("nothing was written outside the destination",
           not os.path.exists(os.path.join(parent, "escaped.txt")),
           "python extracts ../ paths happily unless stopped")

        # A tar with no manifest is not a Cell App.
        plain = os.path.join(out, "plain.cellapp")
        with tarfile.open(plain, "w:gz") as tar:
            info = tarfile.TarInfo("x/readme.txt")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"hi"))
        try:
            inspect_bundle(plain)
            ok("a tar with no manifest is refused", False)
        except ValueError as exc:
            ok("a tar with no manifest is refused",
               "not a Cell App" in str(exc) or MANIFEST_NAME in str(exc))
    finally:
        shutil.rmtree(out, ignore_errors=True)
        shutil.rmtree(into, ignore_errors=True)


# ── running ───────────────────────────────────────────────────────────────

def test_runner():
    print("\nrunner")
    state = tempfile.mkdtemp(prefix="apps-state-")
    root, app = _tree(data={
        "cellapp": "1.0", "name": "tiny", "title": "Tiny",
        "summary": "sleeps", "version": "1",
        "commands": {
            "up": {"run": "time:sleep", "args": [], "service": True},
            # json.loads() with no argument raises: a real crash, exit 1.
            # (It was sys:exit, which exits 0 -- a clean finish, not a death.)
            "dies": {"run": "json:loads"},
            "done": {"run": "gc:disable"},
        },
        "requires": {"cell": False},
    }, name="tiny")
    try:
        runner = Runner(state_file=os.path.join(state, "running.json"),
                        log_dir=os.path.join(state, "logs"))
        manifest = load(os.path.join(app, MANIFEST_NAME))

        ok("nothing is running to begin with", runner.status() == [])

        from IAC.apps.runner import RunError
        try:
            runner.start(manifest, "nope")
            ok("an unknown command is refused", False)
        except RunError as exc:
            ok("an unknown command is refused", "has no command" in str(exc))
            ok("and lists the real ones", "up" in str(exc))

        # A command that exits at once must not be reported as started.
        try:
            runner.start(manifest, "dies")
            ok("a command that exits immediately is not 'started'", False,
               "it reported success for a dead process")
        except RunError as exc:
            ok("a command that exits immediately is not 'started'",
               "exited immediately" in str(exc), str(exc)[:90])
        ok("and it is not left in the state file",
           not any(e["key"] == "tiny:dies" for e in runner.status()))

        # 2026-12-06: a run-to-completion command that succeeds is finished,
        # not failed -- or every short pipeline app would be refused.
        try:
            record = runner.start(manifest, "done")
            ok("a command that finishes cleanly is reported finished",
               record.get("finished") is True and record.get("exit_code") == 0,
               str(record)[:120])
        except RunError as exc:
            ok("a command that finishes cleanly is reported finished", False,
               str(exc)[:120])
        ok("and a finished command is not left running",
           not any(e["key"] == "tiny:done" for e in runner.status()))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(state, ignore_errors=True)


def test_service_survives_tree_kill():
    print("\nservice outlives its starter")
    if os.name != "nt":
        skip("a service survives its starter's tree kill", "Windows tree kill only")
        return
    import subprocess
    import time
    from IAC.apps.runner import _alive
    state = tempfile.mkdtemp(prefix="apps-state-")
    root, app = _tree(data={
        "cellapp": "1.0", "name": "svc", "title": "Svc", "summary": "sleeps",
        "version": "1", "requires": {"cell": False},
        "commands": {"up": {"run": "svcmod:main", "service": True}},
    }, name="svc")
    with io.open(os.path.join(root, "svcmod.py"), "w") as h:
        h.write("import time\ndef main():\n    time.sleep(120)\n")
    state_file = os.path.join(state, "running.json")
    log_dir = os.path.join(state, "logs")
    lab = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    starter_code = (
        "import sys, time; sys.path.insert(0, %r)\n"
        "from IAC.apps import Runner, load\n"
        "r = Runner(state_file=%r, log_dir=%r)\n"
        "rec = r.start(load(%r), 'up')\n"
        "print(rec['pid'], flush=True)\ntime.sleep(120)\n"
        % (lab, state_file, log_dir, os.path.join(app, MANIFEST_NAME)))
    starter = None
    pid = None
    try:
        starter = subprocess.Popen([sys.executable, "-c", starter_code],
                                   stdout=subprocess.PIPE, text=True)
        pid = int(starter.stdout.readline().strip())
        ok("the service is up before the kill", _alive(pid))
        subprocess.run(["taskkill", "/PID", str(starter.pid), "/T", "/F"],
                       capture_output=True, timeout=30)
        time.sleep(1.0)
        ok("a service survives its starter's tree kill", _alive(pid),
           "pid %s died with its starter" % pid)
        runner = Runner(state_file=state_file, log_dir=log_dir)
        stopped = runner.stop("svc")
        time.sleep(0.5)
        ok("Runner.stop still stops it by pid",
           bool(stopped) and not _alive(pid), str(stopped))
    except Exception as exc:
        ok("a service survives its starter's tree kill", False, repr(exc))
    finally:
        for p in (starter.pid if starter else None, pid):
            if p:
                subprocess.run(["taskkill", "/PID", str(p), "/T", "/F"],
                               capture_output=True, timeout=30)
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(state, ignore_errors=True)


def test_console():
    print("\nconsole")

    class Cp1252:
        encoding = "cp1252"

        def write(self, text):
            text.encode("cp1252")   # faithful: a real cp1252 console raises

        def flush(self):
            pass

    try:
        say("plain", stream=Cp1252())
        say("box ─ emoji \U0001f600 cjk 京", stream=Cp1252())
        ok("printing cannot fail on an unencodable character", True,
           "app titles and log tails are not text the launcher wrote")
    except Exception as exc:
        ok("printing cannot fail on an unencodable character", False, str(exc))
    ok("safe() returns something encodable",
       isinstance(safe("café ─ \U0001f600", stream=Cp1252()), str))


def test_ui_and_scaffold():
    """The GUI shell and the scaffold."""
    print("")
    print("ui and scaffold")
    from IAC.apps import scaffold
    from IAC.apps.ui import describe, serve_ui_request, shell

    info = describe()
    ok("DSS is found", info["dss_available"],
       "IAC/apps/ui is a DSS sync target; run python sync.py in DSS/")
    ok("and it says which copy", bool(info["dss_source"]))

    html = shell("Test", body="<p>hi</p>", subtitle="A subtitle.",
                 links=(("Status", "status"),))
    invented = [c for c in ("dss-btn", "dss-callout", "dss-muted",
                            "dss-check") if c in html]
    ok("the shell uses no invented DSS classes", not invented, str(invented))
    ok("it renders something without JS", "<noscript>" in html,
       "never let content be trapped invisible")
    ok("the tagline is not used as decoration",
       "From Mind To Matter" not in html,
       "WEB_STANDARDS section 3: the redundancy budget")
    ok("DSS is linked, not inlined", "/ui/dss.css" in html)
    ok("glass has something behind it (DSS rule 00000)",
       'class="dss-bg-grid' in html)

    app = shell("Tool", body="<div>canvas</div>", layout="app",
                styles=("/static/tool.css",))
    ok("an app layout owns the viewport", "cellapp-app" in app
       and "cellapp-main" in app and "cellapp-foot" not in app)
    ok("an app layout still renders without JS", "<noscript>" in app)
    ok("an app's layout stylesheet goes in the head",
       app.index("/static/tool.css") < app.index("</head>"))
    ok("an app layout uses no invented DSS classes",
       not [c for c in ("dss-btn", "dss-callout", "dss-muted", "dss-check")
            if c in app])

    # `bare` is `app` without the top bar: the app is INSIDE another app's
    # page -- the Dash showing a Weave board -- where a second header and a
    # second theme toggle are one chrome too many. It must still be the
    # shared shell, or an embedded app drifts from the house baseline in a
    # place nobody looks at on its own.
    bare = shell("Embedded", body="<div>board</div>", layout="bare")
    # Assert on the ELEMENT, not the class name: `.cellapp-appbar` is still
    # defined in the shell's own <style> whether or not a bar is rendered,
    # so a name test passes for the wrong reason and then fails for it too.
    ok("a bare layout drops the top bar", "<header" not in bare,
       "the host page already has one")
    ok("an app layout still has one", "<header" in app)
    ok("and no second theme toggle", "data-dss-theme-toggle" not in bare)
    ok("a bare layout still owns its viewport",
       "cellapp-app" in bare and "cellapp-main" in bare)
    ok("a bare layout is still the shared shell",
       "<noscript>" in bare and 'class="dss-bg-grid' in bare
       and "/ui/dss.css" in bare)
    ok("a bare layout uses no invented DSS classes",
       not [c for c in ("dss-btn", "dss-callout", "dss-muted", "dss-check")
            if c in bare])

    try:
        shell("Bad", layout="sidebar")
        ok("an unknown layout is refused", False)
    except ValueError as e:
        ok("an unknown layout is refused", True)
        ok("and the refusal names every layout there is",
           all(w in str(e) for w in ("page", "app", "bare")), str(e))

    served = serve_ui_request("/ui/dss.css")
    ok("the shell serves DSS", served is not None and served[0] == 200)
    ok("and it is CSS", bool(served) and "css" in served[1])
    ok("an unknown ui route is not claimed",
       serve_ui_request("/ui/nope.css") is None)

    destination = tempfile.mkdtemp(prefix="apps-new-")
    try:
        result = scaffold("my-test-app", destination, kind="ui",
                          summary="Does a test thing.", port=8899)
        root = result["path"]
        ok("the directory is the MODULE name, not the app name",
           os.path.basename(root) == "my_test_app",
           "python cannot import a hyphen")
        for filename in ("cellapp.json", "app.py", "iac_domain.py",
                         "service.py", "web.py", "config.json", "README.md"):
            ok("it writes %s" % filename,
               os.path.isfile(os.path.join(root, filename)))

        manifest = load(os.path.join(root, MANIFEST_NAME))
        ok("the generated manifest is valid", manifest.valid,
           str(manifest.problems()))
        ok("it declares a ui", manifest.ui is not None)
        ok("and the ui names a real command",
           bool(manifest.ui) and manifest.ui["command"] in manifest.commands)
        ok("the generated app is discoverable",
           Registry([destination]).names() == ["my-test-app"])

        for filename in ("app.py", "iac_domain.py", "service.py", "web.py"):
            path = os.path.join(root, filename)
            try:
                ast.parse(io.open(path, encoding="utf-8").read())
                ok("generated %s parses" % filename, True)
            except SyntaxError as exc:
                ok("generated %s parses" % filename, False, str(exc))

        try:
            scaffold("my-test-app", destination)
            ok("it refuses to overwrite", False)
        except ValueError as exc:
            ok("it refuses to overwrite", "already exists" in str(exc))

        _pipeline_app(destination)

        for bad in ("Bad Name", "9lives", ""):
            try:
                scaffold(bad, destination)
                ok("rejects the name %r" % bad, False)
            except ValueError:
                ok("rejects the name %r" % bad, True)
    finally:
        shutil.rmtree(destination, ignore_errors=True)


def _pipeline_app(destination):
    """Kind pipeline: the pipeline file is the app, and IAC's runner runs it
    through the same launcher every other app uses."""
    import time
    from IAC.apps.runner import _alive
    from IAC.apps.scaffold import PIPELINE_FILE, scaffold
    plan = {"iac_version": "2.0", "data_payload": {"who": "an app"},
            "config": {"output": "out/result.json"},
            "plan": [{"op": "core.push",
                      "args": {"payload_key": "out", "data": {"hi": "{{who}}"}}},
                     {"op": "core.log", "args": {"message": "pipeline app ran"}}]}
    result = scaffold("pipe-app", destination, kind="pipeline",
                      summary="Says hi.", pipeline=plan)
    root = result["path"]
    ok("a pipeline app is its manifest, its pipeline and a README",
       sorted(result["files"]) == sorted(["cellapp.json", PIPELINE_FILE, "README.md"]),
       str(result["files"]))
    ok("its pipeline is the one given, unchanged",
       json.load(io.open(os.path.join(root, PIPELINE_FILE), encoding="utf-8")) == plan)
    manifest = load(os.path.join(root, MANIFEST_NAME))
    ok("its manifest is valid", manifest.valid, str(manifest.problems()))
    ok("its one command hands the file to IAC's own command line",
       manifest.commands.get("run", {}).get("run") == "IAC.iac:main")

    for bad, why in (({"plan": "nope"}, "not a plan list"),
                     ({"plan": [{"args": {}}]}, "a step with no op")):
        try:
            scaffold("bad-pipe", destination, kind="pipeline", pipeline=bad)
            ok("an invalid pipeline makes no app (%s)" % why, False)
        except ValueError:
            ok("an invalid pipeline makes no app (%s)" % why,
               not os.path.exists(os.path.join(destination, "bad_pipe")))
    try:
        scaffold("not-pipe", destination, kind="tool", pipeline=plan)
        ok("a pipeline with another kind is refused", False)
    except ValueError:
        ok("a pipeline with another kind is refused", True)

    state = tempfile.mkdtemp(prefix="apps-state-")
    try:
        runner = Runner(state_file=os.path.join(state, "running.json"),
                        log_dir=os.path.join(state, "logs"))
        record = runner.start(manifest, "run")
        deadline = time.time() + 90
        while not record.get("finished") and _alive(record["pid"]) and time.time() < deadline:
            time.sleep(0.3)
        # Judged by the result, not the log: a run with no registry still
        # prints every step name, each one "Unregistered" (2026-12-06).
        log = io.open(record["log"], encoding="utf-8", errors="replace").read()
        out = os.path.join(root, "out", "result.json")
        final = (json.load(io.open(out, encoding="utf-8")).get("final_payload")
                 if os.path.isfile(out) else None) or {}
        ok("it really runs through the launcher and does the work",
           final.get("out") == {"hi": "an app"}, (str(final)[:200], log[-300:]))
    finally:
        runner.stop("pipe-app")
        shutil.rmtree(state, ignore_errors=True)


# ── app domains ───────────────────────────────────────────────────────────

def test_app_domains():
    """An installed app's OWN domain, and what happens when one will not load.

    `bootstrap()` and the `apps.domains` operation both come through
    `register_app_domains`, so this is the path a host takes when it learns
    what `weave.*` or `dash.*` can do. It is in-process: none of the apps has
    to be running.

    The failure case is the one worth asserting. An app whose domain raises
    must be reported BY NAME and must not take its neighbours with it --
    capability the agent cannot see is capability it does not have
    (D-NET-LAB.md section 2), and a silently missing domain is exactly that.
    """
    print("")
    print("app domains")
    from IAC import apps_ops

    root = tempfile.mkdtemp(prefix="apps-dom-")
    try:
        # The app directory IS the package, which is the shape _importable
        # resolves (the Transposer's shape) and the shape a loose module file
        # in the app root deliberately is not.
        for package, app_name, body in (
                ("good_ops", "good-app",
                 "def register(registry=None, config=None):\n"
                 "    return 3\n"),
                ("broken_ops", "broken-app",
                 "raise RuntimeError('no such sensor')\n")):
            app = os.path.join(root, package)
            os.makedirs(app)
            manifest = dict(GOOD)
            manifest["name"] = app_name
            manifest["domain"] = package.split("_")[0]
            manifest["register"] = "%s:register" % package
            manifest.pop("requires", None)
            with io.open(os.path.join(app, MANIFEST_NAME), "w",
                         encoding="utf-8") as handle:
                json.dump(manifest, handle)
            with io.open(os.path.join(app, "__init__.py"), "w",
                         encoding="utf-8") as handle:
                handle.write(body)

        apps_ops.get_registry({"roots": [root]}, refresh=True)
        landed, failed = apps_ops.register_app_domains()

        ok("an app's own domain is registered", "good-app" in landed,
           str(landed))
        ok("and it reports its domain name",
           landed.get("good-app", {}).get("domain") == "good")
        ok("and how many operations it brought",
           landed.get("good-app", {}).get("operations") == 3)
        ok("a domain that will not load is reported BY NAME",
           "broken-app" in failed, str(failed))
        ok("and the reason is carried, not swallowed",
           "no such sensor" in failed.get("broken-app", ""),
           str(failed))
        ok("one broken app does not cost us a working one",
           "good-app" in landed and "broken-app" not in landed)
    finally:
        apps_ops._registry = None
        shutil.rmtree(root, ignore_errors=True)


def test_configured_port():
    """2026-12-02: a store moved Kiosk to 8775 in its config.local.json; the run
    record and its message still said the manifest's 8765."""
    print("\nthe port a service really uses")
    from IAC.apps.runner import configured_port
    d = tempfile.mkdtemp(prefix="apps-port-")
    try:
        with open(os.path.join(d, MANIFEST_NAME), "w", encoding="utf-8") as f:
            json.dump({"cellapp": "1.0", "name": "porty", "config": "config.json",
                       "commands": {"serve": {"run": "x:main", "service": True, "port": 8765}}}, f)
        m = load(os.path.join(d, MANIFEST_NAME))
        spec = {"port": 8765}
        ok("the manifest's port when nothing says otherwise", configured_port(m, spec) == 8765)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"port": 8770}, f)
        ok("the app's config over the manifest", configured_port(m, spec) == 8770)
        with open(os.path.join(d, "config.local.json"), "w", encoding="utf-8") as f:
            json.dump({"port": 8775}, f)
        ok("this machine's config.local.json over both", configured_port(m, spec) == 8775)
        # 2026-12-26: the store's staff tools were looked for at the screens' address.
        with open(os.path.join(d, MANIFEST_NAME), "w", encoding="utf-8") as f:
            json.dump({"cellapp": "1.0", "name": "porty", "config": "config.json", "commands": {
                "serve": {"run": "x:main", "service": True, "port": 8765},
                "tools": {"run": "x:main", "service": True, "port": 8767}}}, f)
        m = load(os.path.join(d, MANIFEST_NAME))
        ok("a second service keeps its own port when the first is moved",
           configured_port(m, m.commands["tools"]) == 8767 and configured_port(m, m.commands["serve"]) == 8775)
        with open(os.path.join(d, "config.local.json"), "w", encoding="utf-8") as f:
            json.dump({"port": 8775, "tools_port": 8777}, f)
        ok("and moves by its own key", configured_port(m, m.commands["tools"]) == 8777)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_lab_root():
    """A vendored IAC (Aether/IAC) must find the LAB, not its host."""
    from IAC.apps.registry import find_lab_root
    root = tempfile.mkdtemp(prefix="labroot-test-")
    try:
        lab = os.path.join(root, "lab")
        for d in ("IAC/apps", "DSS", "Host/IAC/apps"):
            os.makedirs(os.path.join(lab, *d.split("/")))
        saved = os.environ.pop("DNETLAB_ROOT", None)
        try:
            ok("lab root from the origin checkout",
               find_lab_root(os.path.join(lab, "IAC", "apps")) == os.path.abspath(lab))
            ok("lab root from a vendored copy is the lab, not the host",
               find_lab_root(os.path.join(lab, "Host", "IAC", "apps")) == os.path.abspath(lab))
            ok("no lab above a bare folder", find_lab_root(root) is None)
        finally:
            if saved is not None:
                os.environ["DNETLAB_ROOT"] = saved
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    print("IAC Launcher tests")
    test_manifest()
    test_tools_and_data()
    test_registry()
    test_bundles()
    test_local_data_survives_an_update()
    test_app_terms()
    test_bundle_safety()
    test_runner()
    test_service_survives_tree_kill()
    test_ui_and_scaffold()
    test_app_domains()
    test_console()
    test_configured_port()
    test_lab_root()

    print("\n%d passed, %d failed, %d skipped"
          % (len(_passed), len(_failed), len(_skipped)))
    for name, detail in _failed:
        print("  FAILED %s %s" % (name, detail))
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
