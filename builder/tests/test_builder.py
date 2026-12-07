"""The IAC Builder: one interface over IAC's own writers.

Every test drives the real thing: the real registry and runner, the real
apps.* operations, DNLAAS's own spec validator and writer, and the real HTTP
server on a free loopback port. Pipelines are written to a temporary folder,
never IAC/pipelines.

    python3 IAC/builder/tests/test_builder.py      (or pytest)
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

LAB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, LAB)

from IAC.builder import api  # noqa: E402


def _temp_pipelines():
    folder = Path(tempfile.mkdtemp(prefix="iac-builder-"))
    api.PIPELINES = folder
    return folder


PLAN = {"iac_version": "2.0", "source": "test",
        "data_payload": {"who": "builder"},
        "plan": [{"op": "core.push", "args": {"payload_key": "greeting", "data": {"hello": "{{who}}"}}},
                 {"op": "core.log", "args": {"message": "pushed"}}]}


# -- the registry ----------------------------------------------------------

def test_operations_come_from_the_live_registry_with_nested_ports():
    d = api.operations()
    ops = {o["op"]: o for o in d["operations"]}
    assert d["count"] == len(ops) > 50
    assert {"apps.list", "apps.new", "apps.run", "core.push"} <= set(ops)
    assert ops["flow.if"]["ports"] == ["then", "else"]
    assert ops["flow.foreach"]["ports"] == ["steps"]
    assert ops["core.log"]["ports"] == []


def test_validate_names_an_operation_this_host_lacks_even_when_nested():
    plan = {"plan": [{"op": "flow.if", "args": {"condition": "x exists",
                                                "then": [{"op": "nope.missing", "args": {}}]}}]}
    v = api.validate(plan)
    assert not v["valid"] and v["unknown"] == ["nope.missing"], v
    assert api.validate(PLAN)["valid"]
    assert not api.validate([1, 2])["valid"]


def test_validate_judges_names_as_the_runner_runs_them():
    # 2026-12-06: `log` and `dump_payload` are answered by the runner itself;
    # calling them unknown would refuse working pipelines.
    v = api.validate({"plan": [{"op": "log", "args": {"message": "x"}},
                               {"op": "dump_payload", "args": {}}]})
    assert v["valid"], v
    assert api.operations()["builtins"]["log"] == "core.log"


def test_every_real_pipeline_in_iac_validates():
    real = Path(LAB) / "IAC" / "pipelines"
    saved, api.PIPELINES = api.PIPELINES, real
    try:
        names = [p["name"] for p in api.pipelines() if "problem" not in p]
    finally:
        api.PIPELINES = saved
    assert names, "IAC/pipelines holds pipelines"
    for name in names:
        data = json.loads((real / name).read_text(encoding="utf-8"))
        v = api.validate(data)
        assert v["valid"], (name, v["errors"][:3])


def test_run_goes_through_the_real_runner_and_interpolates():
    out = api.run(json.loads(json.dumps(PLAN)))
    assert out["status"] == "ok", out
    assert [h["op"] for h in out["history"]] == ["core.push", "core.log"]
    assert out["final_payload"]["greeting"] == {"hello": "builder"}, out["final_payload"]


def test_an_invalid_plan_is_refused_before_anything_runs():
    out = api.run({"plan": [{"op": "nope.missing", "args": {}}]})
    assert out["status"] == "refused" and out["history"] == [], out


def test_call_reaches_any_registered_operation_and_refuses_others():
    d = api.call("apps.list", {})
    assert d["result"]["status"] == "ok"
    names = [a["name"] for a in d["result"]["data"]["apps"]]
    assert "iac" in names, "the builder declares itself as an IAC App"
    try:
        api.call("nope.missing", {})
    except api.BuilderError:
        pass
    else:
        raise AssertionError("an unknown operation must be refused")


# -- pipelines -------------------------------------------------------------

def test_save_never_replaces_silently_and_never_loses_a_change_made_elsewhere():
    folder = _temp_pipelines()
    first = api.save_pipeline("demo.json", PLAN)
    try:
        api.save_pipeline("demo.json", PLAN)
        raise AssertionError("a new save must not replace an existing file")
    except api.BuilderError:
        pass
    # someone else changes it after we loaded it
    loaded = api.load_pipeline("demo.json")
    os.utime(folder / "demo.json", (loaded["stamp"] + 5, loaded["stamp"] + 5))
    try:
        api.save_pipeline("demo.json", PLAN, overwrite=True, base_stamp=first["stamp"])
        raise AssertionError("a stale stamp must be refused")
    except api.BuilderError as e:
        assert "changed on disk" in str(e)
    fresh = api.load_pipeline("demo.json")
    api.save_pipeline("demo.json", PLAN, overwrite=True, base_stamp=fresh["stamp"])


def test_pipeline_names_cannot_leave_the_folder():
    _temp_pipelines()
    for bad in ("../escape.json", "..\\escape.json", "a/b.json", "noext", ".hidden.json", ""):
        try:
            api.save_pipeline(bad, PLAN)
        except api.BuilderError:
            continue
        raise AssertionError("%r must be refused" % bad)


def test_the_list_says_which_files_are_not_pipelines():
    folder = _temp_pipelines()
    api.save_pipeline("real.json", PLAN)
    (folder / "_facts.json").write_text('{"a": 1}', encoding="utf-8")
    items = {i["name"]: i for i in api.pipelines()}
    assert items["real.json"]["steps"] == 2
    assert "not a pipeline" in items["_facts.json"]["problem"]


# -- agents (DNLAAS) -------------------------------------------------------

def test_agent_specs_are_judged_by_dnlaas_itself():
    if not api.agents_available()["available"]:
        print("  skip: DNLAAS is not importable here")
        return
    bad = api.agent_check({"spec": "dnet.agent/1", "hands": {"grant": ["nope.missing"]}})
    assert not bad["ok"] and bad["problems"], bad
    fields = {p["field"] for p in bad["problems"]}
    assert "name" in fields or any(f.startswith("name") for f in fields), fields


def test_an_agent_that_fails_the_check_is_never_written():
    if not api.agents_available()["available"]:
        return
    host = Path(tempfile.mkdtemp(prefix="iac-builder-host-"))
    try:
        api.agent_save(str(host), {"spec": "dnet.agent/1", "name": "bad agent!"})
        raise AssertionError("an invalid spec must be refused")
    except api.BuilderError:
        pass
    assert not any(host.rglob("agent.json"))


# -- the HTTP surface ------------------------------------------------------

def _server():
    from http.server import ThreadingHTTPServer
    from IAC.builder.server import Handler
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def _req(url, body=None, header=True):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
    req.add_header("Content-Type", "application/json")
    if header and body is not None:
        req.add_header("X-IAC-Builder", "1")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_the_page_is_the_dss_shell_and_writes_need_the_header():
    _temp_pipelines()
    srv, base = _server()
    try:
        status, html = _req(base + "/")
        assert status == 200 and "/ui/dss.css" in html and "builder.js" in html, html[:300]
        status, css = _req(base + "/ui/dss.css")
        assert status == 200 and "--dss-" in css
        status, _ = _req(base + "/api/validate", {"pipeline": PLAN}, header=False)
        assert status == 403, "a POST without the header must be refused"
        status, body = _req(base + "/api/validate", {"pipeline": PLAN})
        assert status == 200 and json.loads(body)["valid"]
        status, body = _req(base + "/api/pipeline/save", {"name": "../x.json", "pipeline": PLAN})
        assert status == 400 and "no folders" in json.loads(body)["error"]
        status, _ = _req(base + "/static/../server.py")
        assert status == 404
    finally:
        srv.shutdown()


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok   " + name)
            except Exception as e:  # report every one, then fail
                failures += 1
                print("FAIL " + name + ": %s: %s" % (type(e).__name__, e))
    print("\n" + ("all passed" if not failures else "%d failed" % failures))
    sys.exit(1 if failures else 0)
