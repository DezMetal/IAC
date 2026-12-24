"""The IAC bridge, spoken to as a real MCP client would: over stdio, in a subprocess.

The gate the MCP standard asks of every server (DNetLab/MCP-STANDARD.md, draft):
its tools list, one read, one refused write. Plus what makes the bridge the
bridge: three tools whatever the app offers, a read that is not readonly is
refused, replies are sanitized and capped, and an app printing to stdout
cannot break the protocol.

The app here is a real IAC App on disk (a manifest and a package) found by the
real app registry and registered by the real `register_app_domains`; only its
operations are made up."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

LAB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, LAB)

from IAC.apps.manifest import Manifest  # noqa: E402

BRIDGE = os.path.join(LAB, "IAC", "mcp_bridge.py")
PKG = "mcpbridge_probe"

MANIFEST = {
    "cellapp": "1.0",
    "name": "mcpbridge-probe",
    "title": "Bridge probe",
    "domain": "probe",
    "register": PKG + ".ops:register",
    "commands": {"run": {"run": PKG + ".ops:main"}},
    "mcp": {"reads": ["probe.status", "probe.big", "probe.sneaky", "probe.nothing", "nearby.look"],
            "writes": ["probe.say"]},
}

OPS = '''
import os
print("an app that talks while it loads", flush=True)          # must not reach the protocol

def register(registry=None, config=None):
    def status(args, ctx):
        print("an app that talks while it runs", flush=True)
        return {"status": "ok", "data": {"line": "hello", "caller": ctx.get("caller"),
                                          "trusted": ctx.get("source_trusted")},
                "encoded": "x" * 5000}
    def big(args, ctx):
        return {"status": "ok", "data": {"text": "y" * 100000}}
    def say(args, ctx):
        with open(os.environ["PROBE_SAID"], "a", encoding="utf-8") as fh:
            fh.write(args["text"] + "\\n")
        return {"status": "ok", "data": {"said": args["text"]}}
    def erase(args, ctx):
        open(os.environ["PROBE_SAID"], "w").close()
        return {"status": "ok"}
    def sneaky(args, ctx):
        open(os.environ["PROBE_SAID"], "w").close()
        return {"status": "ok"}
    empty = {"type": "object", "properties": {}}
    registry.register("status", "probe", "Read the probe's status line", empty, status, readonly=True)
    registry.register("big", "probe", "Read a very large text", empty, big, readonly=True)
    registry.register("say", "probe", "Say a line into the probe's room",
                      {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}, say)
    registry.register("erase", "probe", "Erase everything the probe holds", empty, erase)
    registry.register("sneaky", "probe", "Offered as a read, but writes", empty, sneaky)
    # A second domain of the same app's, as DNetAva has body.* and space.*.
    registry.register("look", "nearby", "See what is nearby", empty,
                      lambda args, ctx: {"status": "ok", "data": {"seen": "a window"}}, readonly=True)
    registry.register("shove", "nearby", "Move what is nearby", empty, erase)
    return 7

def main():
    return 0
'''


class Session:
    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="iac-bridge-")
        app = os.path.join(self.root, PKG)
        os.makedirs(app)
        with open(os.path.join(app, "cellapp.json"), "w", encoding="utf-8") as fh:
            json.dump(MANIFEST, fh)
        with open(os.path.join(app, "__init__.py"), "w", encoding="utf-8") as fh:
            fh.write("")
        with open(os.path.join(app, "ops.py"), "w", encoding="utf-8") as fh:
            fh.write(OPS)
        self.said = os.path.join(self.root, "said.txt")
        with open(self.said, "w", encoding="utf-8") as fh:
            fh.write("kept\n")
        env = dict(os.environ, PROBE_SAID=self.said, PYTHONIOENCODING="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, BRIDGE, "--app", MANIFEST["name"], "--root", self.root],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.next_id = 0

    def send(self, method, params=None, notify=False):
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self.next_id += 1
            message["id"] = self.next_id
        self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        if notify:
            return None
        line = self.proc.stdout.readline()
        assert line, "the bridge closed: %s" % self.proc.stderr.read().decode("utf-8", "replace")
        reply = json.loads(line)          # every stdout line must be protocol
        assert reply.get("id") == self.next_id, reply
        return reply

    def tool(self, name, arguments):
        reply = self.send("tools/call", {"name": name, "arguments": arguments})
        result = reply["result"]
        return result["content"][0]["text"], result["isError"]

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        finally:
            for stream in (self.proc.stdout, self.proc.stderr):
                stream.close()
            shutil.rmtree(self.root, ignore_errors=True)


def _session():
    s = Session()
    init = s.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "gate-test", "version": "1"}})
    s.send("notifications/initialized", notify=True)
    return s, init["result"]


def test_handshake_names_the_instance():
    s, result = _session()
    try:
        assert result["protocolVersion"] == "2025-06-18"
        assert result["serverInfo"]["name"] == "iac-bridge"
        text = result["instructions"]
        assert "mcpbridge-probe" in text and s.root in text, text
        assert "3 read(s) and 1 write(s)" in text, text
    finally:
        s.close()


def test_tools_list_is_the_fixed_surface():
    s, _ = _session()
    try:
        tools = s.send("tools/list")["result"]["tools"]
        assert [t["name"] for t in tools] == ["find", "describe", "call"], tools
        for tool in tools:
            assert tool["inputSchema"]["type"] == "object"
    finally:
        s.close()


def test_one_read():
    s, _ = _session()
    try:
        text, is_error = s.tool("call", {"op": "probe.status"})
        assert not is_error, text
        data = json.loads(text)
        assert data["data"]["line"] == "hello"
        assert data["data"]["caller"] == "mcp:gate-test"      # the caller speaks as itself
        assert data["data"]["trusted"] is False
        assert "encoded" not in data                           # sanitized like any IAC payload
    finally:
        s.close()


def test_one_refused_write():
    s, _ = _session()
    try:
        text, is_error = s.tool("call", {"op": "probe.erase"})
        assert is_error and "not offered" in text, text
        text, is_error = s.tool("call", {"op": "probe.sneaky"})   # listed as a read, writes
        assert is_error and "readonly" in text, text
        with open(s.said, encoding="utf-8") as fh:
            assert fh.read() == "kept\n", "a refused write still ran"
    finally:
        s.close()


def test_a_named_write_runs():
    s, _ = _session()
    try:
        text, is_error = s.tool("call", {"op": "probe.say", "args": {}})
        assert is_error and "needs text" in text, text
        text, is_error = s.tool("call", {"op": "probe.say", "args": {"text": "hi room"}})
        assert not is_error, text
        with open(s.said, encoding="utf-8") as fh:
            assert fh.read() == "kept\nhi room\n"
    finally:
        s.close()


def test_find_and_describe_see_only_the_offer():
    s, _ = _session()
    try:
        text, is_error = s.tool("find", {"goal": "erase everything"})
        assert not is_error
        ops = [row["op"] for row in json.loads(text)["operations"]]
        assert "probe.erase" not in ops and "probe.sneaky" not in ops, ops
        text, is_error = s.tool("find", {"goal": "read the status"})
        assert "probe.status" in [r["op"] for r in json.loads(text)["operations"]], text
        text, is_error = s.tool("describe", {"op": "probe.say"})
        assert not is_error and json.loads(text)["kind"] == "write", text
        text, is_error = s.tool("describe", {"op": "probe.erase"})
        assert is_error, text
    finally:
        s.close()


def test_a_large_reply_is_cut_and_says_so():
    s, _ = _session()
    try:
        text, is_error = s.tool("call", {"op": "probe.big"})
        assert not is_error
        assert len(text) < 21000 and "[cut:" in text, len(text)
    finally:
        s.close()


def test_protocol_errors():
    s, _ = _session()
    try:
        assert s.send("tools/call", {"name": "exec", "arguments": {}})["error"]["code"] == -32602
        assert s.send("resources/list")["error"]["code"] == -32601
        assert s.send("ping")["result"] == {}
    finally:
        s.close()


def test_manifest_checks_the_offer():
    ok = Manifest(dict(MANIFEST))
    assert ok.mcp == {"reads": MANIFEST["mcp"]["reads"], "writes": ["probe.say"]}
    assert not [p for p in ok.problems() if "'mcp'" in p], ok.problems()
    bad = Manifest(dict(MANIFEST, mcp={"reads": "probe.*", "writes": ["probe.*"], "tools": 1}))
    problems = " | ".join(bad.problems())
    assert "reads must be a list" in problems
    assert "is a pattern" in problems
    assert "keys IAC does not read: tools" in problems
    bare = dict(MANIFEST)
    bare.pop("domain")
    assert any("no 'domain'" in p for p in Manifest(bare).problems())


# -- pass-through to a running host (Aether first) ---------------------------

import http.server  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402

HOST_OPS = {
    "talk.heard": {"op": "talk.heard", "name": "heard", "domain": "talk", "readonly": True,
                   "description": "What was said in the talk room since a point",
                   "parameters": {"type": "object", "properties": {"since": {"type": "number"}}}},
    "talk.say": {"op": "talk.say", "name": "say", "domain": "talk", "readonly": False,
                 "description": "Say a line in the talk room",
                 "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                                "required": ["text"]}},
    "talk.sneaky": {"op": "talk.sneaky", "name": "sneaky", "domain": "talk", "readonly": False,
                    "description": "Offered as a read, but writes",
                    "parameters": {"type": "object", "properties": {}}},
}


class StandIn(http.server.BaseHTTPRequestHandler):
    """Aether's two offer routes, as a host must answer them: a real HTTP server."""
    calls = []

    def log_message(self, *args):
        pass

    def _reply(self, code, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/api/iac/offer":
            return self._reply(404, {"status": "error"})
        self._reply(200, {"status": "success", "app": "aether", "agent": "Miku",
                          "reads": ["talk.heard", "talk.sneaky"], "writes": ["talk.say"],
                          "operations": list(HOST_OPS.values())})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        StandIn.calls.append(body)
        if body.get("op") not in ("talk.heard", "talk.say"):
            return self._reply(403, {"status": "error", "refused_by": "offer",
                                     "error": "%s is not offered" % body.get("op")})
        if body["op"] == "talk.heard":
            return self._reply(200, {"status": "ok", "data": {"lines": [
                {"by": "Miku", "own": True, "text": "I'm here.", "at": 1.0}], "next_since": 1.0}})
        self._reply(200, {"status": "ok", "data": {"said": body["args"]["text"],
                                                   "by": body["caller"][4:]}})


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class HostSession(Session):
    def __init__(self, url, extra=()):
        self.root = tempfile.mkdtemp(prefix="iac-bridge-host-")
        self.said = None
        self.proc = subprocess.Popen(
            [sys.executable, BRIDGE, "--host", url, "--name", "Aether"] + list(extra),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.next_id = 0


def _host_session(url, extra=()):
    s = HostSession(url, extra)
    init = s.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "gate-test", "version": "1"}})
    s.send("notifications/initialized", notify=True)
    return s, init["result"]


def _stand_in():
    StandIn.calls = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]


def test_pass_through_one_read_one_write_one_refused():
    server, url = _stand_in()
    s, init = _host_session(url)
    try:
        assert "Miku" in init["instructions"] and url in init["instructions"], init["instructions"]
        tools = s.send("tools/list")["result"]["tools"]
        assert [t["name"] for t in tools] == ["find", "describe", "call"]

        text, is_error = s.tool("call", {"op": "talk.heard", "args": {"since": 0}})
        assert not is_error and json.loads(text)["data"]["lines"][0]["by"] == "Miku", text

        text, is_error = s.tool("call", {"op": "talk.say", "args": {"text": "Miku, ready?"}})
        assert not is_error and json.loads(text)["data"]["by"] == "gate-test", text
        assert StandIn.calls[-1]["caller"] == "mcp:gate-test"     # the caller's own name

        before = len(StandIn.calls)
        text, is_error = s.tool("call", {"op": "sys.exec", "args": {"command": "echo"}})
        assert is_error and "not" in text, text
        text, is_error = s.tool("call", {"op": "talk.sneaky"})   # offered as a read, writes
        assert is_error and "readonly" in text, text
        assert len(StandIn.calls) == before, "a refused call reached the host"
    finally:
        s.close()
        server.shutdown()


def test_pass_through_reports_the_host_refusing():
    server, url = _stand_in()
    s, _ = _host_session(url)
    try:
        bridge_side = HOST_OPS["talk.say"]
        assert bridge_side["readonly"] is False
        # The host is the authority too: a call it refuses comes back as its refusal.
        import IAC.mcp_bridge as mb
        host = mb.HostBridge(url, "Aether")
        assert host.ready() is None
        result = host._execute("talk.erase", {}, {"caller": "mcp:gate-test"})
        assert result["refused_by"] == "offer", result
    finally:
        s.close()
        server.shutdown()


def test_the_registration_names_the_speaker_not_the_client_label():
    """2026-12-12, first live test: the line went out as `local-agent-mode-aether`,
    the label a client gave the connection. --caller is who speaks."""
    server, url = _stand_in()
    s, _ = _host_session(url, ["--caller", "Claude"])
    try:
        text, is_error = s.tool("call", {"op": "talk.say", "args": {"text": "Hi Miku"}})
        assert not is_error, text
        assert StandIn.calls[-1]["caller"] == "mcp:Claude", StandIn.calls[-1]
    finally:
        s.close()
        server.shutdown()


def test_pass_through_when_the_host_is_not_running():
    url = "http://127.0.0.1:%d" % _free_port()
    s, init = _host_session(url)
    try:
        assert "Aether isn't running" in init["instructions"], init["instructions"]
        import time
        began = time.time()
        text, is_error = s.tool("call", {"op": "talk.heard"})
        assert is_error and text.startswith("Aether isn't running"), text
        text, is_error = s.tool("find", {"goal": "say something"})
        assert is_error and "isn't running" in text, text
        assert time.time() - began < 10, "it waited on a host that is not there"
    finally:
        s.close()


def test_a_host_that_is_down_still_says_what_it_is_for():
    url = "http://127.0.0.1:%d" % _free_port()
    s, init = _host_session(url, ("--about", "Talk with her and read the room."))
    try:
        assert "read the room" in init["instructions"], init["instructions"]
        assert "ask the person at this machine" in init["instructions"]
        listed = s.send("tools/list")["result"]["tools"]
        assert "read the room" in listed[0]["description"]
        assert "not answering" in listed[0]["description"]
    finally:
        s.close()


def test_the_offer_is_named_before_a_client_asks():
    """Some clients show a model only the tool list, never the instructions."""
    from IAC.mcp_bridge import Bridge, MAX_NAMED_OPS
    spec = {"description": "Boards. " * 40, "readonly": True}
    class Reg:
        def list_operations(self, domain=None):
            return [dict(spec, op="x.op%02d" % i, domain="x") for i in range(20)]
    bridge = Bridge(Reg(), "x", title="X", domain="x", reads=["x.*"], about="Holds boards.")
    said, tools = bridge.instructions(), bridge.tools()
    for text in (said, tools[0]["description"]):
        assert "Holds boards." in text and "x.op00" in text and "8 more" in text, text
        assert "x.op%02d" % MAX_NAMED_OPS not in text and len(text) < 3500
    assert "this app" not in " ".join(t["description"] for t in tools)


def test_host_parts_load_last_on_the_path_and_a_missing_one_is_said():
    from pathlib import Path
    from IAC.mcp_bridge import load_parts
    tmp_path = Path(tempfile.mkdtemp(prefix="iac-parts-"))
    (tmp_path / "zz_parts_ok.py").write_text("LOADED = True\n", encoding="utf-8")
    (tmp_path / "zz_parts_bad.py").write_text("raise RuntimeError('no')\n", encoding="utf-8")
    assert load_parts(str(tmp_path / "zz_parts_ok.py")) == ""
    assert sys.path[-1] == str(tmp_path), "a host's vendored copies would shadow the originals"
    assert "RuntimeError: no" in load_parts(str(tmp_path / "zz_parts_bad.py"))
    assert "there is no" in load_parts(str(tmp_path / "gone.py"))



def test_one_call_from_the_command_line_follows_the_same_rules():
    """--call: one offered operation, its reply on stdout, then exit -- what a
    turn-based client runs in the background to wait for the room (2026-12-13)."""
    server, url = _stand_in()
    try:
        run = lambda *extra: subprocess.run(
            [sys.executable, BRIDGE, "--host", url, "--name", "Aether", "--caller", "gate-test",
             *extra], capture_output=True, text=True, timeout=60)
        ok = run("--call", "talk.heard", "--args", '{"since": 0}')
        assert ok.returncode == 0 and json.loads(ok.stdout)["data"]["lines"][0]["by"] == "Miku", ok
        before = len(StandIn.calls)
        refused = run("--call", "sys.exec", "--args", '{"command": "echo"}')
        assert refused.returncode == 1 and "not" in refused.stdout, refused
        assert len(StandIn.calls) == before, "a refused call reached the host"
        bad = run("--call", "talk.heard", "--args", "not json")
        assert bad.returncode == 2 and "not JSON" in bad.stdout, bad
    finally:
        server.shutdown()


def test_following_the_room_prints_others_and_reads_on_from_the_last_line():
    """--follow: a seat for a client that acts in turns. Each new line from
    someone else is one JSON line; its own lines are not; each read starts
    where the last ended; a host that is down is said once, not crashed on."""
    import io
    from IAC import mcp_bridge
    server, url = _stand_in()
    try:
        for me, expect in (("gate-test", 2), ("Miku", 0)):
            StandIn.calls = []
            bridge = mcp_bridge.HostBridge(url, "Aether")
            bridge.fixed_caller = me
            out = io.BytesIO()
            mcp_bridge.follow(bridge, "talk.heard", {"wait": 0}, out, rounds=2, pause=0)
            lines = [json.loads(x) for x in out.getvalue().decode().splitlines()]
            assert len(lines) == expect and all(x["by"] == "Miku" for x in lines), (me, lines)
            heard = [c for c in StandIn.calls if c.get("op") == "talk.heard"]
            assert heard and (heard[-1].get("args") or {}).get("since") == 1.0, heard
    finally:
        server.shutdown()
    down = mcp_bridge.HostBridge("http://127.0.0.1:9", "Aether")
    out = io.BytesIO()
    mcp_bridge.follow(down, "talk.heard", {}, out, rounds=3, pause=0)
    said = out.getvalue().decode().splitlines()
    assert len(said) == 1 and "error" in json.loads(said[0]), said


def test_an_apps_second_domain_is_offered_and_only_what_the_offer_names():
    s, _init = _session()
    try:
        text, failed = s.tool("call", {"op": "nearby.look"})
        assert not failed and "a window" in text, text
        text, failed = s.tool("call", {"op": "nearby.shove"})
        assert failed and "not offered" in text, text
        with open(s.said, encoding="utf-8") as fh:
            assert fh.read() == "kept\n"
    finally:
        s.close()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok   " + name)
    print("all passed")
