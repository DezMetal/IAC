# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""
The Cell App manifest -- `cellapp.json`, read and checked.

A Cell App is a directory with a manifest. That is the entire contract, and it
is deliberately the smallest one that works: the manifests *are* the registry,
so there is no index file to drift out of sync with what is on disk.

WHAT VALIDATION IS FOR HERE

Not schema purity. A manifest is written by hand, so the failure modes are
typos and omissions, and the job is to say which -- by name, with what the
field should have looked like. `Manifest.problems()` returns sentences a person
can act on, because the alternative is a launcher that reports an app as
"invalid" and leaves them diffing JSON.

A manifest that is merely *unusual* is not rejected. Unknown keys are kept and
reported, never dropped: the operator's file is the authority on what they
meant, and a launcher's job is to say which parts it acted on.
"""

import json
import os
import re

__all__ = ["Manifest", "MANIFEST_NAME", "SPEC_VERSION", "load", "find_in"]

MANIFEST_NAME = "cellapp.json"
SPEC_VERSION = "1.0"

_NAME_OK = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
_TOOL_ID_OK = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")

#: Keys IAC understands. Anything else is carried and reported.
_KNOWN = {
    "cellapp", "name", "title", "summary", "version", "domain", "register",
    "commands", "requires", "config", "compute", "homepage", "author",
    "icon", "tags", "ui", "tools", "data", "local", "terms", "components",
    "mcp",
}

#: The version line of a terms file: "Version 1.0 · 7 December 2026".
_TERMS_VERSION = re.compile(r"^\s*Version\s+([0-9][\w.]*)", re.M)


def terms_version(text):
    """The version a terms text declares, or None."""
    match = _TERMS_VERSION.search(text or "")
    return match.group(1) if match else None


#: Hardware or environment an app can ask for, and who can answer.
KNOWN_CAPABILITIES = {
    "audio-in": "a microphone",
    "audio-out": "a speaker or headphone output",
    "display": "a screen",
    "gpio": "GPIO pins",
    "network": "outbound network access",
    "camera": "a camera",
}


class Manifest:
    """One Cell App's declaration."""

    def __init__(self, data, path=None):
        self.data = dict(data or {})
        self.path = path
        self.root = os.path.dirname(os.path.abspath(path)) if path else None

    # ── fields ────────────────────────────────────────────────────────────

    @property
    def name(self):
        return str(self.data.get("name") or "").strip()

    @property
    def title(self):
        return self.data.get("title") or self.name or "untitled"

    @property
    def summary(self):
        return self.data.get("summary") or ""

    @property
    def version(self):
        return str(self.data.get("version") or "0")

    @property
    def domain(self):
        return self.data.get("domain")

    @property
    def register(self):
        """`module:callable` that registers this app's IAC domain, or None."""
        return self.data.get("register")

    @property
    def commands(self):
        value = self.data.get("commands")
        return value if isinstance(value, dict) else {}

    @property
    def requires(self):
        value = self.data.get("requires")
        return value if isinstance(value, dict) else {}

    @property
    def needs_cell(self):
        return bool(self.requires.get("cell"))

    @property
    def packages(self):
        return [str(p) for p in (self.requires.get("packages") or [])]

    @property
    def capabilities(self):
        return [str(c) for c in (self.requires.get("capabilities") or [])]

    @property
    def compute_mode(self):
        compute = self.data.get("compute")
        if isinstance(compute, dict):
            return compute.get("mode")
        return None

    @property
    def ui(self):
        """The app's optional web GUI, as declared.

        `{"route": "/", "command": "serve", "title": "..."}` -- the command
        that serves it and the path it answers on. The launcher does not
        render it; it only knows where to point a browser, because an app
        that serves its own GUI stays shippable without a launcher.
        """
        block = self.data.get("ui")
        if not isinstance(block, dict):
            return None
        return {"route": block.get("route") or "/",
                "command": block.get("command") or "serve",
                "title": block.get("title") or self.title,
                "port": block.get("port")}

    def ui_url(self, port=None):
        """Where this app's GUI lives, if it declares one."""
        block = self.ui
        if not block:
            return None
        port = port or block.get("port")
        if not port:
            spec = self.commands.get(block["command"]) or {}
            port = spec.get("port")
        if not port:
            return None
        route = block["route"]
        if not route.startswith("/"):
            route = "/" + route
        return "http://127.0.0.1:%s%s" % (port, route)

    @property
    def tools(self):
        """The tools this app offers a Dash, as declared, or None.

        `{"command": "serve", "status": "/path", "list": [{"id", "title",
        "page", "blurb"}]}`. A Dash reads this to draw tiles, so it needs no
        edit per app.
        """
        block = self.data.get("tools")
        if not isinstance(block, dict):
            return None
        items = block.get("list")
        return {"command": block.get("command"),
                "status": block.get("status"),
                "list": ([dict(i) for i in items if isinstance(i, dict)]
                         if isinstance(items, list) else [])}

    @property
    def mcp(self):
        """What this app offers an MCP client through IAC's bridge, or None.

        `{"reads": [names or globs], "writes": [names]}`, operations of the
        app's own domain (`mcp_bridge.py`, `DNetLab/MCP-STANDARD.md`). A read
        is served only if the operation itself declares `readonly`; a write
        only if it is named here outright. Nothing else is reachable.
        """
        block = self.data.get("mcp")
        if not isinstance(block, dict):
            return None
        def names(key):
            value = block.get(key)
            return [str(n).strip() for n in value if str(n).strip()] if isinstance(value, list) else []
        return {"reads": names("reads"), "writes": names("writes")}

    @property
    def components_path(self):
        """The app's component catalog (`components`, a JSON file relative to
        the app), or None. An app that declares one is a component PROVIDER:
        its components can be put on any IAC App's page (apps/components.py)."""
        value = self.data.get("components")
        if not isinstance(value, str) or not value.strip() or not self.root:
            return None
        rel = value.strip().replace("\\", "/")
        if rel.startswith("/") or ".." in rel.split("/"):
            return None
        return os.path.join(self.root, *rel.split("/"))

    @property
    def terms(self):
        """The app's own terms: `terms`, a text file relative to the app that a
        person accepts before the app is installed (bundle.import_bundle).
        {"file", "path", "version"} or None. The version is the file's
        "Version X" line, so new terms with a new version are asked again."""
        value = self.data.get("terms")
        if not isinstance(value, str) or not value.strip():
            return None
        rel = value.strip().replace("\\", "/")
        if rel.startswith("/") or ".." in rel.split("/"):
            return None
        path = os.path.join(self.root, *rel.split("/")) if self.root else None
        version = None
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                version = terms_version(handle.read())
        return {"file": rel, "path": path, "version": version}

    @property
    def local(self):
        """Folders (relative to the app) that hold this machine's own data: the
        `local` list. A bundle carries them for a first install; an update never
        overwrites a file already there (it only adds new ones)."""
        value = self.data.get("local")
        if not isinstance(value, list):
            return []
        return [str(p).strip("/\\") for p in value if str(p).strip("/\\") and ".." not in str(p)]

    @property
    def data_sources(self):
        """The `data` block: where a Dash reads this app's data status, or None."""
        block = self.data.get("data")
        if not isinstance(block, dict):
            return None
        return {"command": block.get("command"), "status": block.get("status"),
                "sync": block.get("sync"), "drop": block.get("drop"),
                "publish": block.get("publish")}

    def tool_urls(self):
        """{tool id: absolute page URL, or None when the command has no port}."""
        block = self.tools
        if not block:
            return {}
        spec = self.commands.get(block["command"])
        port = spec.get("port") if isinstance(spec, dict) else None
        out = {}
        for item in block["list"]:
            page = str(item.get("page") or "")
            out[str(item.get("id"))] = ("http://127.0.0.1:%s%s" % (port, page)
                                        if port and page.startswith("/")
                                        else None)
        return out

    @property
    def config_path(self):
        name = self.data.get("config")
        if not name or not self.root:
            return None
        return os.path.join(self.root, name)

    def command_help(self):
        """Each command, what it does and what it needs.

        Declared in the manifest rather than inferred, because only the app
        knows. Surfaced by `apps.info` so a person or an agent can see what a
        command requires *before* running it -- the Transposer's `serve`
        looked like a prerequisite for everything when it is required by
        nothing, and nothing said so.
        """
        out = {}
        for name, spec in self.commands.items():
            if not isinstance(spec, dict):
                continue
            out[name] = {
                "title": spec.get("title") or "",
                "summary": spec.get("summary") or "",
                "needs": [str(n) for n in (spec.get("needs") or [])],
                "service": bool(spec.get("service")),
                "port": spec.get("port"),
            }
        return out

    def services(self):
        """Commands that are long-running surfaces rather than one-shot runs."""
        return {name: spec for name, spec in self.commands.items()
                if isinstance(spec, dict) and spec.get("service")}

    # ── checking ──────────────────────────────────────────────────────────

    def problems(self):
        """Everything wrong with this manifest, as actionable sentences."""
        issues = []

        spec = str(self.data.get("cellapp") or "")
        if not spec:
            issues.append("missing 'cellapp': set it to \"%s\" -- it is how "
                          "IAC knows this is a Cell App manifest"
                          % SPEC_VERSION)
        elif spec.split(".")[0] != SPEC_VERSION.split(".")[0]:
            issues.append("'cellapp' is %r, but IAC understands %s.x"
                          % (spec, SPEC_VERSION.split(".")[0]))

        if not self.name:
            issues.append("missing 'name': a short lowercase id, e.g. "
                          "\"transposer\"")
        elif not _NAME_OK.match(self.name):
            issues.append("'name' %r must be lowercase letters, digits, "
                          "hyphen or underscore, starting with a letter"
                          % self.name)

        if not self.commands:
            issues.append("no 'commands': an app with nothing to run cannot "
                          "be launched. Add at least one, e.g. "
                          "{\"serve\": {\"run\": \"Pkg.service:main\"}}")

        for label, spec_dict in self.commands.items():
            if not isinstance(spec_dict, dict):
                issues.append("command %r must be an object with a 'run'"
                              % label)
                continue
            target = spec_dict.get("run")
            if not target:
                issues.append("command %r has no 'run': use "
                              "\"module:callable\"" % label)
            elif ":" not in str(target):
                issues.append("command %r 'run' is %r; it must be "
                              "\"module:callable\"" % (label, target))

        if self.register and ":" not in str(self.register):
            issues.append("'register' is %r; it must be \"module:callable\""
                          % self.register)

        unknown_caps = [c for c in self.capabilities
                        if c not in KNOWN_CAPABILITIES]
        if unknown_caps:
            issues.append("unknown capabilities %s; known: %s"
                          % (", ".join(unknown_caps),
                             ", ".join(sorted(KNOWN_CAPABILITIES))))

        if "components" in self.data:
            path = self.components_path
            if not path:
                issues.append("'components' must be a path inside the app to its "
                              "component catalog, e.g. \"components.json\"")
            elif not os.path.isfile(path):
                issues.append("'components' names %s, which does not exist" % path)

        if "terms" in self.data:
            terms = self.terms
            if not terms:
                issues.append("'terms' must be a path inside the app to its terms "
                              "file, e.g. \"TERMS.txt\"")
            elif terms["path"] and not os.path.isfile(terms["path"]):
                issues.append("'terms' names %s, which does not exist" % terms["path"])
            elif terms["path"] and not terms["version"]:
                issues.append("'terms' file %s has no \"Version X\" line, so a "
                              "change to it could not be asked again" % terms["file"])

        block = self.data.get("ui")
        if block is not None and not isinstance(block, dict):
            issues.append("'ui' must be an object, e.g. "
                          "{\"route\": \"/\", \"command\": \"serve\"}")
        elif self.ui and self.ui["command"] not in self.commands:
            issues.append("'ui' names the command %r, which this app does not "
                          "have. It has: %s"
                          % (self.ui["command"],
                             ", ".join(sorted(self.commands)) or "none"))

        issues.extend(self._tools_problems())
        issues.extend(self._data_problems())
        issues.extend(self._mcp_problems())

        mode = self.compute_mode
        if mode and mode not in ("home", "local", "prefer-local"):
            issues.append("compute mode %r must be home, local or "
                          "prefer-local" % mode)

        if self.config_path and not os.path.isfile(self.config_path):
            # Not fatal: setup may be expected to write it.
            issues.append("'config' names %s, which does not exist yet "
                          "(run the app's setup, or remove the key)"
                          % os.path.basename(self.config_path))
        return issues

    def _service_problem(self, key, command):
        if command not in self.commands:
            return ("'%s' names the command %r, which this app does not have. "
                    "It has: %s" % (key, command,
                                    ", ".join(sorted(self.commands)) or "none"))
        if command not in self.services():
            return ("'%s' names the command %r, which is not a service; mark "
                    "it \"service\": true" % (key, command))
        return None

    def _tools_problems(self):
        raw = self.data.get("tools")
        if raw is None:
            return []
        if not isinstance(raw, dict):
            return ["'tools' must be an object, e.g. {\"command\": \"serve\", "
                    "\"list\": [{\"id\": \"x\", \"title\": \"X\", "
                    "\"page\": \"/x\"}]}"]
        out = []
        problem = self._service_problem("tools", raw.get("command"))
        if problem:
            out.append(problem)
        status = raw.get("status")
        if status is not None and not (isinstance(status, str)
                                       and status.startswith("/")):
            out.append("'tools' status %r must be a path starting with \"/\""
                       % (status,))
        items = raw.get("list")
        if not isinstance(items, list):
            out.append("'tools' list must be a list of objects")
            return out
        seen = set()
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                out.append("'tools' list entry %d must be an object" % i)
                continue
            tid = item.get("id")
            if not isinstance(tid, str) or not _TOOL_ID_OK.match(tid):
                out.append("'tools' list entry %d has id %r; it must be "
                           "lowercase letters, digits, hyphen or underscore, "
                           "starting with a letter" % (i, tid))
            elif tid in seen:
                out.append("'tools' list repeats the id %r" % tid)
            else:
                seen.add(tid)
            if not isinstance(item.get("title"), str) or not item["title"]:
                out.append("'tools' list entry %d needs a 'title'" % i)
            page = item.get("page")
            if not isinstance(page, str) or not page.startswith("/"):
                out.append("'tools' list entry %d page %r must be a path "
                           "starting with \"/\"" % (i, page))
        return out

    def _mcp_problems(self):
        raw = self.data.get("mcp")
        if raw is None:
            return []
        if not isinstance(raw, dict):
            return ["'mcp' must be an object, e.g. {\"reads\": [\"weave.boards\"], "
                    "\"writes\": []}"]
        out = []
        if not self.domain or not self.register:
            out.append("'mcp' offers operations, but the app declares no 'domain' and "
                       "'register', so it has none to offer")
        for key in ("reads", "writes"):
            value = raw.get(key, [])
            if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
                out.append("'mcp' %s must be a list of operation names" % key)
        for name in raw.get("writes") or []:
            if isinstance(name, str) and any(c in name for c in "*?["):
                out.append("'mcp' write %r is a pattern; a write is named outright, "
                           "never matched" % name)
        extra = sorted(k for k in raw if k not in ("reads", "writes"))
        if extra:
            out.append("'mcp' has keys IAC does not read: %s (it reads reads, writes)"
                       % ", ".join(extra))
        return out

    def _data_problems(self):
        raw = self.data.get("data")
        if raw is None:
            return []
        if not isinstance(raw, dict):
            return ["'data' must be an object, e.g. {\"command\": \"serve\", "
                    "\"status\": \"/api/data\"}"]
        out = []
        problem = self._service_problem("data", raw.get("command"))
        if problem:
            out.append(problem)
        if not raw.get("status"):
            out.append("'data' needs a 'status' path")
        for key in ("status", "sync", "drop", "publish"):
            value = raw.get(key)
            if value is not None and not (isinstance(value, str)
                                          and value.startswith("/")):
                out.append("'data' %s %r must be a path starting with \"/\""
                           % (key, value))
        return out

    @property
    def valid(self):
        """Whether this manifest can be launched at all.

        A missing config is reported but not disqualifying -- an app whose
        setup has not run yet is a normal state, not a broken manifest.
        """
        fatal = [p for p in self.problems() if "does not exist yet" not in p]
        return not fatal

    def unknown_keys(self):
        return sorted(k for k in self.data
                      if k not in _KNOWN and not k.startswith("_"))

    # ── reporting ─────────────────────────────────────────────────────────

    def to_dict(self):
        return {
            "name": self.name, "title": self.title, "summary": self.summary,
            "version": self.version, "domain": self.domain,
            "commands": sorted(self.commands),
            "command_help": self.command_help(),
            "services": sorted(self.services()),
            "requires": {"cell": self.needs_cell,
                         "packages": self.packages,
                         "capabilities": self.capabilities,
                         "python": self.requires.get("python")},
            "compute": self.compute_mode,
            "ui": self.ui, "ui_url": self.ui_url(),
            "tools": self.tools, "tool_urls": self.tool_urls(),
            "data": self.data_sources, "local": self.local, "terms": self.terms,
            "mcp": self.mcp,
            "root": self.root, "path": self.path,
            "valid": self.valid, "problems": self.problems(),
            "unknown_keys": self.unknown_keys(),
        }

    def __repr__(self):
        return "Manifest(%s v%s, %d command(s))" % (
            self.name or "?", self.version, len(self.commands))


def load(path):
    """A `Manifest` from a file. Raises `ValueError` with a usable sentence."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise ValueError("no manifest at %s" % path)
    except json.JSONDecodeError as exc:
        raise ValueError("%s is not valid JSON: line %d, %s"
                         % (os.path.basename(path), exc.lineno, exc.msg))
    if not isinstance(data, dict):
        raise ValueError("%s must contain a JSON object"
                         % os.path.basename(path))
    return Manifest(data, path)


def find_in(root, max_depth=2):
    """Manifest paths under `root`. Shallow: apps live near the top.

    Depth-limited because a Cell App's manifest sits in its own directory, and
    walking a whole tree to find one would pick up vendored copies inside
    dependencies.
    """
    found = []
    if not root or not os.path.isdir(root):
        return found
    root = os.path.abspath(root)
    base = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".")
                       and d not in ("__pycache__", "node_modules", "venv",
                                     ".venv", "site-packages", "dist",
                                     "build", "models", "tests")]
        if dirpath.count(os.sep) - base >= max_depth:
            dirnames[:] = []
        if MANIFEST_NAME in filenames:
            found.append(os.path.join(dirpath, MANIFEST_NAME))
            # An app does not contain another app.
            dirnames[:] = []
    return found
