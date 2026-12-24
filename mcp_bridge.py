#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""
The IAC bridge: an IAC App's operations, served to an MCP client.

WHY THIS EXISTS
---------------
Into the lab, MCP was already solved: a host turns an MCP server's tools into
ordinary operations (Aether's `mcp_client.py`), found by `iac.search` on need.
Out of the lab, nothing did it, so every MCP server the lab offered was
written by hand, each its own way. That is a second mechanism every time.
This is the one way out (`DNetLab/MCP-STANDARD.md`, draft).

THE SURFACE IS FIXED, NEVER ONE TOOL PER OPERATION
--------------------------------------------------
An MCP client loads every listed tool's schema into the model's context, every
turn. IAC solved that bulk on the way in; the bridge keeps it solved on the way
out. It lists three tools, whatever the app offers:

    find      what fits a goal, among the operations this app offers
    describe  one operation's schema, and whether it reads or writes
    call      run one operation; the reply is sanitized like any IAC payload

WHAT IS REACHABLE IS THE APP'S OWN DECLARATION
----------------------------------------------
An app says what it offers in its manifest:

    "mcp": {"reads": ["weave.boards", "weave.board*"], "writes": []}

A read is served only when the operation itself declares `readonly` (its
owner's word that running it changes nothing); a manifest cannot turn a write
into a read by listing it there. A write is served only when it is named
outright under `writes`. Everything else is refused, by name, with the reason.
The bridge holds no list of its own: the manifest and the operations are the
whole of it.

OFFLINE, ON THIS MACHINE, AND THE INSTANCE IS NAMED
---------------------------------------------------
This is the stdio half: the app's domain is registered in this process, as
`apps.domains` does, so none of the app has to be running and no account is
needed. The handshake names the app and the folder it was loaded from, so a
client never has to guess which install it reached. The hosted half (D-Net
LIVE) is the same surface over HTTP and is not built.

    python3 -m IAC.mcp_bridge --app weave
    python3 IAC/mcp_bridge.py --app weave --root C:/path/to/apps

AN APP THAT LEANS ON A HOST
---------------------------
Some apps name parts a host supplies (DNLAAS: the doctrine, the memory). Alone
in this process they have none. `--with path/to/module.py` imports the module
that supplies them first. The registration says so; the app and the bridge
name no host. One that will not load is said in the handshake.

A CLIENT MEETS THE OFFER BEFORE IT ASKS
---------------------------------------
Some clients never show a model the handshake's instructions, and every client
shows it the tool list. So both name what is offered, and what the app is for
(2026-12-15: a first-time client read "1 read(s) and 1 write(s)" and learned
nothing from it).

stdout carries the protocol and nothing else: anything an app prints while it
loads or runs goes to stderr.
"""

import argparse
import copy
import fnmatch
import json
import time
import os
import sys

if __package__ in (None, ""):
    # Run as a file: make the IAC package importable from the lab root.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "IAC"

from IAC.registry import OperationRegistry  # noqa: E402
from IAC import sanitizer  # noqa: E402

__all__ = ["Bridge", "HostBridge", "TOOLS", "main"]

SERVER_NAME = "iac-bridge"
SERVER_VERSION = "0.1.0"
#: Newest first; a client asking for one of these gets it back.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
#: A reply longer than this is cut, and says so. Large enough for a board or
#: a list; small enough that one call cannot flood a model's context.
MAX_REPLY_CHARS = 20000
#: Operations named in the handshake and in `find`'s description; the rest are
#: counted. A client's context stays small whatever an app offers.
MAX_NAMED_OPS = 12
#: The payload cap handed to the sanitizer, in bytes.
MAX_PAYLOAD_BYTES = 256 * 1024

TOOLS = [
    {
        "name": "find",
        "description": ("Find operations this app offers that fit a goal, in plain words. "
                        "Guidance, not a plan: it matches wording. Then describe one, then call it."),
        "inputSchema": {"type": "object",
                        "properties": {"goal": {"type": "string", "description": "What you are trying to do"},
                                       "limit": {"type": "integer", "description": "Most results", "default": 6}},
                        "required": ["goal"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "describe",
        "description": "One operation's arguments, what it does, and whether it reads or writes.",
        "inputSchema": {"type": "object",
                        "properties": {"op": {"type": "string", "description": "The operation, e.g. weave.boards"}},
                        "required": ["op"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "call",
        "description": ("Run one operation this app offers, with its arguments. Reads always; "
                        "writes only those the app names. The reply is trimmed to stay small."),
        "inputSchema": {"type": "object",
                        "properties": {"op": {"type": "string", "description": "The operation to run"},
                                       "args": {"type": "object", "description": "Its arguments, as describe lists them"}},
                        "required": ["op"]},
        "annotations": {"readOnlyHint": False, "openWorldHint": False},
    },
]


class _Offered:
    """A registry view holding only what the app offers, for `discover.suggest`."""

    def __init__(self, ops):
        self._ops = ops

    def list_operations(self, domain=None):
        return [op for op in self._ops if not domain or op.get("domain") == domain]


class Bridge:
    """One app's offer, answered over MCP. `handle` takes and gives JSON-RPC dicts."""

    def __init__(self, registry, app, title="", root="", domain="", reads=None, writes=None,
                 load_error="", about=""):
        self.registry = registry
        self.app = app
        self.title = title or app
        self.root = root
        self.domain = domain
        self.load_error = load_error
        #: What the app is for, in its owner's words.
        self.about = " ".join(str(about or "").split())
        #: What `--with` could not load, in words; empty when nothing is missing.
        self.without = ""
        self.caller = "an MCP client"
        #: The name a client's person sees; empty, the bridge names itself.
        self.shown_as = ""
        #: Set by the registration (--caller): who speaks through this bridge.
        #: When set, the client's self-reported name is not used.
        self.fixed_caller = ""
        self.reads, self.writes, self.refused = self._resolve(reads or [], writes or [])

    # -- what is offered ---------------------------------------------------

    def _own_ops(self):
        ops = {}
        for spec in self.registry.list_operations():
            if self.domain and spec.get("domain") != self.domain:
                continue
            ops[spec["op"]] = spec
        return ops

    def _resolve(self, reads, writes):
        """(reads, writes, refused) as {op: spec} / {op: why}.

        A read must be declared readonly by the operation itself; a write must
        be named exactly. A name that matches nothing is reported, never
        silently dropped."""
        own = self._own_ops()
        got_reads, got_writes, refused = {}, {}, {}
        for pattern in reads:
            matched = [name for name in own if fnmatch.fnmatchcase(name, pattern)]
            if not matched:
                refused[pattern] = "the app offers it as a read, but it has no such operation"
            for name in matched:
                if own[name].get("readonly"):
                    got_reads[name] = own[name]
                elif name not in writes:
                    refused[name] = ("the app offers it as a read, but the operation does not "
                                     "declare itself readonly, so it may write")
        for name in writes:
            if name in own:
                got_writes[name] = own[name]
            else:
                refused[name] = "the app offers it as a write, but it has no such operation"
        return got_reads, got_writes, refused

    def kind(self, op):
        if op in self.reads:
            return "read"
        if op in self.writes:
            return "write"
        return None

    def facts(self, op):
        """What else a client should know of `op` before calling it, as a dict
        `find` and `describe` include. A host that charges says the price here."""
        return {}

    def _spec(self, op):
        return self.reads.get(op) or self.writes.get(op)

    def _not_offered(self, op):
        if op in self.refused:
            return "%s is not offered: %s." % (op, self.refused[op])
        if op in self._own_ops():
            return ("%s is not offered: %s does not name it in its MCP offer, so it cannot be "
                    "reached from here." % (op, self.app))
        return "%s is not an operation %s offers. Use find to see what it does offer." % (op, self.app)

    def _offer_lines(self):
        """The offer as a first-time client needs it: each name, its kind, its gist."""
        rows = [(op, "read", spec) for op, spec in sorted(self.reads.items())]
        rows += [(op, "write", spec) for op, spec in sorted(self.writes.items())]
        out = []
        for op, kind, spec in rows[:MAX_NAMED_OPS]:
            gist = " ".join(str(spec.get("description") or "").split())
            if len(gist) > 140:
                gist = gist[:140].rsplit(" ", 1)[0] + "..."
            out.append("- %s (%s)%s" % (op, kind, ": " + gist if gist else ""))
        if len(rows) > MAX_NAMED_OPS:
            out.append("- and %d more; find lists them by goal" % (len(rows) - MAX_NAMED_OPS))
        return "\n".join(out)

    def tools(self):
        """The three tools, saying whose they are and what they reach."""
        tools = copy.deepcopy(TOOLS)
        names = sorted(self.reads) + sorted(self.writes)
        for tool in tools:
            tool["description"] = tool["description"].replace("this app", self.title)
        if self.about:
            tools[0]["description"] += " %s: %s" % (self.title, self.about)
        if names:
            more = len(names) - MAX_NAMED_OPS
            tools[0]["description"] += " Offered: %s%s." % (
                ", ".join(names[:MAX_NAMED_OPS]), " and %d more" % more if more > 0 else "")
        return tools

    def instructions(self):
        where = self.root or "an unknown folder"
        if self.load_error:
            return ("IAC bridge for %s (%s). It could not load: %s. Nothing is offered."
                    % (self.app, where, self.load_error))
        return ("IAC bridge for the IAC App %s (%s), loaded from %s on this machine, offline.%s%s "
                "It offers %d read(s) and %d write(s). Use find with a goal, describe an operation, "
                "then call it.\n%s" % (self.title, self.app, where,
                                       " " + self.about if self.about else "",
                                       " " + self.without if self.without else "",
                                       len(self.reads), len(self.writes), self._offer_lines())).rstrip()

    # -- the three tools -----------------------------------------------------

    def find(self, args):
        goal = str((args or {}).get("goal") or "").strip()
        if not goal:
            return _text("find needs a goal: say what you are trying to do."), True
        try:
            limit = max(1, min(int((args or {}).get("limit") or 6), 20))
        except (TypeError, ValueError):
            limit = 6
        try:
            from IAC.discover import suggest
        except ImportError:  # pragma: no cover
            from discover import suggest
        offered = [dict(spec) for spec in list(self.reads.values()) + list(self.writes.values())]
        found = suggest(goal, _Offered(offered), limit=limit)
        rows = [{"op": item["op"], "kind": self.kind(item["op"]), "description": item["description"],
                 "args": item["args"], **self.facts(item["op"])} for item in found.get("operations") or []]
        if not rows:
            # Few operations, plain words: list them all rather than nothing.
            rows = [{"op": spec["op"], "kind": self.kind(spec["op"]),
                     "description": spec.get("description", ""),
                     "args": list((spec.get("parameters") or {}).get("properties") or {}),
                     **self.facts(spec["op"])}
                    for spec in offered][:limit]
            note = "Nothing matched those words; these are what %s offers." % self.app
        else:
            note = "Matched on wording, in no order. You decide what the task needs."
        return _json({"app": self.app, "goal": goal, "operations": rows, "note": note}), False

    def describe(self, args):
        op = str((args or {}).get("op") or "").strip()
        spec = self._spec(op)
        if not spec:
            return _text(self._not_offered(op)), True
        return _json({"op": op, "kind": self.kind(op), "description": spec.get("description", ""),
                      "parameters": spec.get("parameters") or {"type": "object", "properties": {}},
                      "app": self.app, "from": self.root, **self.facts(op)}), False

    #: Operations whose reply is a program's input and not only a model's
    #: reading (a plan to run), so it is never trimmed: a plan cut in the
    #: middle writes half a file. Such an operation bounds its own reply.
    whole = ()

    def call(self, args):
        op = str((args or {}).get("op") or "").strip()
        call_args = (args or {}).get("args") or {}
        if not isinstance(call_args, dict):
            return _text("call's args must be an object."), True
        spec = self._spec(op)
        if not spec:
            return _text(self._not_offered(op)), True
        required = (spec.get("parameters") or {}).get("required") or []
        missing = [name for name in required if name not in call_args]
        if missing:
            return _text("%s needs %s. Describe it to see its arguments."
                         % (op, ", ".join(missing))), True
        context = {"source": "mcp", "source_trusted": False, "via": SERVER_NAME,
                   "caller": self.caller, "mcp_kind": self.kind(op),
                   # Whose word the name is. A client may call itself anything,
                   # so only a registration's name may stand for an entity.
                   "caller_registered": bool(self.fixed_caller)}
        try:
            result = self._execute(op, copy.deepcopy(call_args), context)
        except Exception as exc:  # the registry already guards; this is the last net
            result = {"status": "error", "error": "%s: %s" % (type(exc).__name__, exc)}
        failed = isinstance(result, dict) and (result.get("status") == "error" or
                                               (result.get("error") and result.get("status") != "ok"))
        if op in self.whole and not failed:
            return _text(json.dumps(result, ensure_ascii=False, default=str)), False
        return _json(sanitize(result)), bool(failed)

    def _execute(self, op, args, context):
        return self.registry.execute(op, args, context)

    def ready(self):
        """None when the bridge can answer now; otherwise why not, in words."""
        return None

    # -- JSON-RPC ------------------------------------------------------------

    def handle(self, message):
        """One request or notification in; its response out (None for a notification)."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, -32600, "not a JSON-RPC 2.0 message")
        method = message.get("method")
        mid = message.get("id")
        params = message.get("params") or {}
        if mid is None:
            return None  # notifications (initialized, cancelled) need no answer
        if method == "initialize":
            asked = str(params.get("protocolVersion") or "")
            info = params.get("clientInfo") or {}
            # WHO SPEAKS IS THE REGISTRATION'S WORD, NOT THE CLIENT'S LABEL.
            # The first live test (2026-12-12) came through as
            # `local-agent-mode-aether`: the name a client gave the
            # connection, not the entity speaking. A registration that says
            # --caller names the speaker; clientInfo is only the fallback.
            if self.fixed_caller:
                self.caller = "mcp:%s" % self.fixed_caller
            elif info.get("name"):
                self.caller = "mcp:%s" % str(info.get("name"))[:60]
            return _result(mid, {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "title": self.shown_as or "IAC bridge: %s" % self.title,
                               "version": SERVER_VERSION},
                "instructions": self.instructions(),
            })
        if method == "ping":
            return _result(mid, {})
        if method == "tools/list":
            return _result(mid, {"tools": self.tools()})
        if method == "tools/call":
            name = params.get("name")
            handler = {"find": self.find, "describe": self.describe, "call": self.call}.get(name)
            if handler is None:
                return _error(mid, -32602, "unknown tool %r: this bridge has find, describe and call" % name)
            why_not = self.ready()
            if why_not:
                return _result(mid, {"content": [_text(why_not)], "isError": True})
            content, is_error = handler(params.get("arguments") or {})
            return _result(mid, {"content": [content], "isError": is_error})
        return _error(mid, -32601, "method %r is not served here" % method)

    # -- building one --------------------------------------------------------

    @classmethod
    def for_app(cls, name, roots=None):
        """Load one IAC App's domain in this process and read its MCP offer."""
        from IAC import apps_ops

        config = {"roots": roots} if roots else None
        apps = apps_ops.get_registry(config, refresh=True)
        manifest = apps.get(name)
        registry = _OwnRegistry()
        if manifest is None:
            return cls(registry, name, load_error="no IAC App named %r on this machine" % name)
        offer = manifest.mcp
        if offer is None:
            return cls(registry, manifest.name, manifest.title, manifest.root, manifest.domain,
                       load_error="its manifest makes no 'mcp' offer")
        landed, failed = apps_ops.register_app_domains(registry, config, app=manifest.name)
        error = failed.get(manifest.name, "") if failed else ""
        if not error and manifest.name not in (landed or {}):
            error = "it declares no domain to register"
        # No domain filter: this registry is the bridge's own and holds only what
        # this app registered, and an app may own more than one domain (DNetAva:
        # body.* and space.*). Filtered to the manifest's one, space.look was
        # offered and refused (2026-12-24). The offer still has to name each.
        return cls(registry, manifest.name, manifest.title, manifest.root, "",
                   offer["reads"], offer["writes"], load_error=error,
                   about=manifest.data.get("summary") or "")


class HostBridge(Bridge):
    """Pass-through to a RUNNING host's offer (Aether first), over its loopback IAC routes.

    The operator, 2026-12-12: "the skill/connector will allow client programs
    *you, Claude*, to directly interface with Aether (when shes running;)."

    The host decides what it offers (`GET /api/iac/offer`) and runs only that
    (`POST /api/iac/offer/call`); the bridge applies the same rules on its side
    (reads must declare readonly, writes must be named), so either one alone
    refuses what is not offered. The offer is read again on every tool call:
    the host can start, stop or change its offer while the client stays
    connected. When nothing answers, the reply says so at once; nothing waits
    on a host that is not there."""

    #: Seconds to reach the host at all. Loopback answers in milliseconds or
    #: refuses at once; this only bounds a host that is wedged.
    CONNECT_TIMEOUT = 3.0
    #: Seconds a call may take. A line said to Aether's agent is a turn of
    #: hers, which waits out a turn she is in (up to 60s) and may use her
    #: tools; a read may wait 20s for the next line.
    CALL_TIMEOUT = 300.0

    def __init__(self, url, label="the host", about=""):
        self.url = str(url or "").rstrip("/")
        self.label = label or "the host"
        self.reads, self.writes, self.refused, self.agent = {}, {}, {}, ""
        super().__init__(None, label.lower() if label else "host", title=label,
                         root=self.url, about=about)
        self._why_not = None
        #: The offer as the host last gave it, so a host that goes away
        #: mid-session can still be described. Never called from.
        self._last = ""

    def _get(self, path, timeout):
        import urllib.request
        with urllib.request.urlopen(self.url + path, timeout=timeout) as reply:
            return json.loads(reply.read().decode("utf-8"))

    def _post(self, path, body, timeout):
        import urllib.error
        import urllib.request
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                return json.loads(reply.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:   # a refusal is an answer: read it
            try:
                return json.loads(exc.read().decode("utf-8"))
            except Exception:
                return {"status": "error", "error": "%s answered %s" % (self.label, exc.code)}

    def _not_running(self, exc=None):
        said = ("%s isn't running: nothing answered at %s%s. You cannot start it from here: ask the "
                "person at this machine to start %s, then ask again. No reconnect is needed."
                % (self.label, self.url, " (%s)" % exc if exc else "", self.label))
        if self._last:
            said += " When it last answered it offered:\n" + self._last
        return said

    def _refresh(self):
        """Read the host's offer now. Sets reads/writes/refused, or why not."""
        try:
            offer = self._get("/api/iac/offer", self.CONNECT_TIMEOUT)
        except Exception as exc:
            reason = getattr(exc, "reason", None) or exc
            if getattr(exc, "code", None) == 404:
                self._why_not = ("%s is running at %s but offers nothing to MCP clients "
                                 "(it has no /api/iac/offer)." % (self.label, self.url))
            else:
                self._why_not = self._not_running(type(reason).__name__)
            self.reads, self.writes, self.refused = {}, {}, {}
            return False
        specs = {o.get("op"): o for o in offer.get("operations") or [] if isinstance(o, dict)}
        reads, writes, refused = {}, {}, {}
        for name in offer.get("reads") or []:
            if specs.get(name, {}).get("readonly"):
                reads[name] = specs[name]
            else:
                refused[name] = "offered as a read, but it does not declare itself readonly"
        for name in offer.get("writes") or []:
            if name in specs:
                writes[name] = specs[name]
        self.reads, self.writes, self.refused = reads, writes, refused
        self.agent = str(offer.get("agent") or "")
        self._why_not = None
        self._last = self._offer_lines()
        return True

    def tools(self):
        self._refresh()
        tools = super().tools()
        if self._why_not:
            tools[0]["description"] += " (%s was not answering when this list was made.)" % self.label
        return tools

    def _own_ops(self):
        return dict(self.reads, **self.writes)

    def ready(self):
        self._refresh()
        return self._why_not

    def _execute(self, op, args, context):
        try:
            return self._post("/api/iac/offer/call",
                              {"op": op, "args": args, "caller": context.get("caller")},
                              self.CALL_TIMEOUT)
        except Exception as exc:
            reason = getattr(exc, "reason", None) or exc
            return {"status": "error", "error": self._not_running(type(reason).__name__)}

    def instructions(self):
        if not self._refresh():
            return ("IAC bridge to %s at %s on this machine (pass-through to a running host).%s %s "
                    "Use find, describe and call once it is up."
                    % (self.label, self.url, " " + self.about if self.about else "", self._why_not))
        agent = (" Its agent here is %s." % self.agent) if getattr(self, "agent", "") else ""
        return ("IAC bridge to %s, running at %s on this machine (pass-through).%s%s It offers %d read(s) "
                "and %d write(s). Use find with a goal, describe an operation, then call it. What you "
                "say goes out under your own name; whether anyone answers is theirs to decide.\n%s"
                % (self.label, self.url, " " + self.about if self.about else "", agent,
                   len(self.reads), len(self.writes), self._offer_lines())).rstrip()


class _OwnRegistry(OperationRegistry):
    """The bridge's own registry: only the app's domain, never the process-wide one."""

    def __new__(cls):
        obj = object.__new__(cls)
        obj._ops = {}
        obj._aliases = {}
        return obj


def load_parts(path):
    """Import the module that supplies an app's host parts (`--with`).

    Returns "" or, in words, why it is missing. Its folder goes LAST on the
    path: a host that carries vendored copies must not shadow the originals
    this process loads."""
    import importlib
    full = os.path.abspath(path)
    name = os.path.splitext(os.path.basename(full))[0]
    if not os.path.isfile(full):
        return "Its host parts are missing: there is no %s." % path
    folder = os.path.dirname(full)
    if folder not in sys.path:
        sys.path.append(folder)
    try:
        importlib.import_module(name)
    except Exception as exc:
        return "Its host parts did not load (%s): %s: %s." % (path, type(exc).__name__, exc)
    return ""


def sanitize(result):
    """A result made safe to hand a model: heavy keys dropped, size capped."""
    try:
        payload = {"result": copy.deepcopy(result)}
    except Exception:
        payload = {"result": str(result)}
    sanitizer.sanitize_payload(payload, max_bytes=MAX_PAYLOAD_BYTES)
    if isinstance(payload["result"], dict):
        sanitizer.sanitize_step_result(payload["result"])
    return payload["result"]


def _text(text):
    return {"type": "text", "text": str(text)}


def _json(value):
    try:
        text = json.dumps(value, ensure_ascii=False, indent=1, default=str)
    except Exception:
        text = str(value)
    if len(text) > MAX_REPLY_CHARS:
        text = (text[:MAX_REPLY_CHARS] +
                "\n[cut: %d of %d characters shown]" % (MAX_REPLY_CHARS, len(text)))
    return _text(text)


def _result(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def serve(bridge, stdin, stdout):
    """Newline-delimited JSON-RPC until stdin closes."""
    for raw in stdin:
        line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = _error(None, -32700, "not JSON")
        else:
            try:
                reply = bridge.handle(message)
            except Exception as exc:  # one bad request never ends the session
                reply = _error(message.get("id") if isinstance(message, dict) else None,
                               -32603, "%s: %s" % (type(exc).__name__, exc))
        if reply is not None:
            stdout.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()


def follow(bridge, op, op_args, out, rounds=None, pause=5.0):
    """A seat in the room for a client that acts in turns.

    A Claude Code session hears nothing between its turns. It runs this in
    the background with a line watcher on its stdout, and each line someone
    else says wakes it (2026-12-13, operator: "I can't tell if you are just
    not getting the response or if you're only capable of interacting a
    single volley"). The same offered read as the tool, again and again,
    from where the last one ended: `since` is the previous `next_since`.
    The caller's own lines are not printed; it knows what it said. A host
    that goes away is said once per outage and waited for, never a crash.
    """
    args = dict(op_args or {})
    args.setdefault("wait", 55)
    me = str(getattr(bridge, "fixed_caller", "") or "").strip().lower()
    down = ""
    n = 0
    while rounds is None or n < rounds:
        n += 1
        why_not = bridge.load_error or bridge.ready()
        content, failed = ({"text": ""}, True) if why_not else bridge.call({"op": op, "args": args})
        try:
            reply = json.loads(content.get("text") or "{}")
        except ValueError:
            reply = {}
        data = reply.get("data") if isinstance(reply, dict) else None
        if why_not or failed or not isinstance(data, dict):
            said = why_not or str(content.get("text") or "no reply")[:300]
            if said != down:
                out.write((json.dumps({"status": "error", "error": said}) + "\n").encode("utf-8"))
                out.flush()
                down = said
            time.sleep(pause)
            continue
        down = ""
        for line in data.get("lines") or []:
            if isinstance(line, dict) and str(line.get("by", "")).strip().lower() == me and me:
                continue
            out.write((json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))
            out.flush()
        if data.get("next_since") is not None:
            args["since"] = data["next_since"]
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve one IAC App's MCP offer over stdio.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--app", help="the IAC App's name, e.g. weave (loaded in this process)")
    target.add_argument("--host", help="a running host's address, e.g. http://127.0.0.1:5050 "
                                       "(pass-through to what it offers)")
    parser.add_argument("--name", default="", help="what to call the host, e.g. Aether")
    parser.add_argument("--about", default="", help="with --host: what the host is for, in one line, "
                                                    "so a client knows even while it is down")
    parser.add_argument("--with", dest="parts", default="", help="with --app: a module file that supplies "
                                                                 "the parts the app asks a host for")
    parser.add_argument("--caller", default="", help="who speaks through this bridge, e.g. Claude; "
                                                     "without it, the client's own label is used")
    parser.add_argument("--root", action="append", help="where to look for apps (repeatable); "
                                                        "the lab's default roots when left out")
    parser.add_argument("--show", action="store_true", help="print what would be offered and exit")
    parser.add_argument("--call", default="", help="run one offered operation, print its reply as "
                                                   "JSON on stdout and exit (the same rules as the "
                                                   "MCP tool `call`); e.g. a client waiting in the "
                                                   "background for the next line in a room")
    parser.add_argument("--args", default="{}", help="the --call operation's arguments, as JSON")
    parser.add_argument("--follow", default="", help="keep reading one offered operation that answers "
                                                     "with `lines` and `next_since` (e.g. talk.heard), "
                                                     "printing each new line from anyone but the caller "
                                                     "as one JSON line on stdout, until stopped")
    args = parser.parse_args(argv)

    # The protocol owns stdout. Whatever an app prints goes to stderr.
    protocol_out = sys.stdout.buffer
    sys.stdout = sys.stderr
    if args.host:
        bridge = HostBridge(args.host, args.name or "the host", args.about)
    else:
        without = load_parts(args.parts) if args.parts else ""
        bridge = Bridge.for_app(args.app, args.root)
        bridge.without = without
    caller = " ".join(str(args.caller or "").split())[:60]
    if caller:
        bridge.fixed_caller = caller
        bridge.caller = "mcp:%s" % caller
    if args.show:
        sys.stderr.write(bridge.instructions() + "\n")
        for op in sorted(bridge.reads):
            sys.stderr.write("  read   %s\n" % op)
        for op in sorted(bridge.writes):
            sys.stderr.write("  write  %s\n" % op)
        for op, why in sorted(bridge.refused.items()):
            sys.stderr.write("  refused %s: %s\n" % (op, why))
        return 1 if (bridge.load_error or bridge.ready()) else 0
    if args.call:
        # ONE CALL, NO PROTOCOL. A client that can only act in turns (a
        # Claude Code session) waits for the room in the background and is
        # woken when the wait ends, instead of calling `call` again and again
        # in front of the operator (2026-12-13: "you keep calling aether call
        # and waiting over and over.. even though nothing is happening").
        # The same path as the tool: offered reads and named writes only.
        try:
            op_args = json.loads(args.args or "{}")
        except ValueError as exc:
            protocol_out.write((json.dumps({"status": "error", "error": "--args is not JSON: %s" % exc})
                                + "\n").encode("utf-8"))
            return 2
        why_not = bridge.load_error or bridge.ready()
        if why_not:
            protocol_out.write((json.dumps({"status": "error", "error": why_not}) + "\n").encode("utf-8"))
            return 1
        content, failed = bridge.call({"op": args.call, "args": op_args})
        protocol_out.write((str(content.get("text", "")) + "\n").encode("utf-8"))
        protocol_out.flush()
        return 1 if failed else 0
    if args.follow:
        try:
            op_args = json.loads(args.args or "{}")
        except ValueError as exc:
            protocol_out.write((json.dumps({"status": "error", "error": "--args is not JSON: %s" % exc})
                                + "\n").encode("utf-8"))
            return 2
        return follow(bridge, args.follow, op_args, protocol_out)
    serve(bridge, sys.stdin.buffer, protocol_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
