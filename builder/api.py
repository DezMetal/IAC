# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""
The IAC Builder's functions: one interface over the writers IAC already has.

Every route in `server.py` is a thin call into this module, and the tests call
it directly. The builder adds no store and no second way of doing anything:

    operations    the live registry (`IAC.registry`)
    pipelines     validate and run through `IAC.schema` and `IAC.runner`;
                  saved as the same `IAC/pipelines/*.json` the CLI runs
    any capability  one registered operation, called through the registry
                  (so `apps.*`, `cell.*` and every app's domain work the same)
    IAC Apps      the `apps.*` operations (list, check, run, stop, new,
                  export) -- never `IAC.apps` reached into directly
    agents        the `dnlaas.*` operations, when DNLAAS's app is here: its
                  own validator and writer. IAC never depends on DNLAAS;
                  without it the agents part says so.

Nothing here is lab-specific: no project names, ports or paths beyond IAC's
own folder.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
IAC_ROOT = HERE.parent
PIPELINES = IAC_ROOT / "pipelines"

#: A pipeline file name: one plain name ending in .json, no folders.
_PIPELINE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.json$")

#: The plan format's own keys for nested steps (read by IAC/runner.py). A
#: parameter with one of these names is a port on the canvas, not a field.
NESTED = ("steps", "then", "else")

_boot_lock = threading.Lock()
_booted = False


class BuilderError(ValueError):
    """A request the builder refuses, with the reason a person can act on."""


# --------------------------------------------------------------------------
# The registry
# --------------------------------------------------------------------------

def registry():
    """The live operation registry, bootstrapped once per process."""
    global _booted
    from IAC.registry import get_registry
    if not _booted:
        with _boot_lock:
            if not _booted:
                from IAC.iac import bootstrap
                bootstrap()
                _booted = True
    return get_registry()


def operations() -> dict:
    """Every registered operation with its parameters, grouped by domain."""
    reg = registry()
    ops = sorted(reg.list_operations(), key=lambda o: o["op"])
    for o in ops:
        props = ((o.get("parameters") or {}).get("properties") or {})
        o["ports"] = [k for k in NESTED if props.get(k, {}).get("type") == "array"]
        o["wires"] = "payload_key" in props
    domains = {}
    for o in ops:
        domains.setdefault(o["domain"], []).append(o["op"])
    # Bare names the runner answers itself (runner.FALLBACK_OPS), each with
    # the registered operation whose arguments it takes, when there is one.
    names = {o["op"] for o in ops}
    builtins = {name: ("core." + name if "core." + name in names else None)
                for name in sorted(_fallback_ops())}
    return {"operations": ops, "domains": domains, "count": len(ops), "builtins": builtins}


def _fallback_ops():
    from IAC.runner import FALLBACK_OPS
    return FALLBACK_OPS


def _runnable(reg, op) -> bool:
    """True when the runner will run `op`: a registered operation, or a bare
    name it answers itself. The same test the runner applies, from its list."""
    return reg.has(op) or op in _fallback_ops()


def _ops_in(steps, out):
    for step in steps or []:
        if not isinstance(step, dict) or "_phase" in step:
            continue
        op = step.get("op")
        if isinstance(op, str):
            out.append(op)
        args = step.get("args") or {}
        if isinstance(args, dict):
            for key in NESTED:
                if isinstance(args.get(key), list):
                    _ops_in(args[key], out)
    return out


def validate(plan) -> dict:
    """The plan schema's verdict, plus every operation this host cannot run
    (nested steps included). A plan that names a missing operation is shown
    as invalid here rather than failing halfway through a run."""
    from IAC.schema import validate_plan
    if not isinstance(plan, dict):
        return {"valid": False, "errors": ["A pipeline is a JSON object with a 'plan' list."],
                "unknown": []}
    ok, errors = validate_plan(plan)
    reg = registry()
    unknown = sorted({op for op in _ops_in(plan.get("plan"), []) if not _runnable(reg, op)})
    errors = list(errors) + ["'%s' is not an operation on this host" % op for op in unknown]
    return {"valid": ok and not unknown, "errors": errors, "unknown": unknown}


def run(plan) -> dict:
    """Run a pipeline exactly as `IAC/runner.py` would: same validation, same
    security policy, same history. Refused before anything runs if invalid."""
    checked = validate(plan)
    if not checked["valid"]:
        return {"status": "refused", "errors": checked["errors"], "history": []}
    from IAC.runner import execute
    started = time.time()
    try:
        result = execute(plan)
    finally:
        _close_browser()
    result = result if isinstance(result, dict) else {"result": result}
    result.setdefault("history", [])
    result["status"] = "error" if result.get("error") else "ok"
    result["seconds"] = round(time.time() - started, 2)
    return result


def _close_browser():
    """A run that used web.* leaves its browser open; close it after."""
    try:
        from IAC.web.ops import close_web_agent
        close_web_agent()
    except Exception:
        pass


def call(op, args=None) -> dict:
    """One registered operation, called through the registry: the same door
    every host uses, so a guard or a domain's own checks apply unchanged."""
    reg = registry()
    if not isinstance(op, str) or not reg.has(op):
        raise BuilderError("'%s' is not an operation on this host" % op)
    if args is not None and not isinstance(args, dict):
        raise BuilderError("args must be a JSON object")
    started = time.time()
    result = reg.execute(op, args or {}, {"source": "iac-builder"})
    return {"op": op, "result": result, "seconds": round(time.time() - started, 2)}


# --------------------------------------------------------------------------
# Pipelines: IAC/pipelines/*.json, the files the CLI runs
# --------------------------------------------------------------------------

def _pipeline_path(name) -> Path:
    if not isinstance(name, str) or not _PIPELINE_NAME.match(name) or ".." in name:
        raise BuilderError("A pipeline name is letters, digits, '.', '_' or '-', "
                           "ending in .json, with no folders.")
    return PIPELINES / name


def _first_doc(data) -> str:
    doc = data.get("_doc") if isinstance(data, dict) else None
    if isinstance(doc, list):
        doc = next((line for line in doc if isinstance(line, str) and line.strip()), "")
    return doc.strip() if isinstance(doc, str) else ""


def pipelines() -> list:
    """Every pipeline file, newest first, with what it is and how big."""
    out = []
    if not PIPELINES.is_dir():
        return out
    for path in PIPELINES.glob("*.json"):
        item = {"name": path.name, "modified": path.stat().st_mtime}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            item["problem"] = "not readable as JSON: %s" % e
        else:
            if isinstance(data, dict) and isinstance(data.get("plan"), list):
                item["steps"] = len(data["plan"])
                item["about"] = _first_doc(data)
            else:
                item["problem"] = "no 'plan' list: not a pipeline (a data file kept beside them)"
        out.append(item)
    out.sort(key=lambda i: -i["modified"])
    return out


def load_pipeline(name) -> dict:
    path = _pipeline_path(name)
    if not path.is_file():
        raise BuilderError("There is no pipeline called %s." % name)
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"name": name, "pipeline": data, "stamp": path.stat().st_mtime}


def save_pipeline(name, data, *, overwrite=False, base_stamp=None) -> dict:
    """Write a pipeline. A new name never replaces a file; saving over one
    needs `overwrite` and the stamp it was loaded at, so a change made
    elsewhere since is never silently lost."""
    path = _pipeline_path(name)
    if not isinstance(data, dict) or not isinstance(data.get("plan"), list):
        raise BuilderError("A pipeline is a JSON object with a 'plan' list.")
    if path.exists():
        if not overwrite:
            raise BuilderError("%s already exists. Open it to change it, or pick another name." % name)
        current = path.stat().st_mtime
        if base_stamp is not None and abs(float(base_stamp) - current) > 1e-6:
            raise BuilderError("%s changed on disk since you opened it. Open it again before "
                               "saving, so that change is not lost." % name)
    PIPELINES.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return {"name": name, "stamp": path.stat().st_mtime, "path": str(path)}


# --------------------------------------------------------------------------
# Agents: DNLAAS's spec, judged and written by DNLAAS, through its operations
# --------------------------------------------------------------------------
# 2026-12-07: this file imported DNLAAS's agent_spec itself -- a second route
# beside the registry, and in a host that had loaded Aether it reached
# Aether's vendored copy. It now asks the `dnlaas.*` operations, the one door
# a pipeline, an agent or a test bench uses too.

_SPEC_OPS = ("dnlaas.spec_check", "dnlaas.spec_list", "dnlaas.spec_load", "dnlaas.spec_save")


def agents_available() -> dict:
    reg = registry()
    missing = [op for op in _SPEC_OPS if not reg.has(op)]
    if missing:
        return {"available": False,
                "why": "This host has no dnlaas.* operations (%s), so agent specs cannot be "
                       "checked. IAC runs without DNLAAS; put DNLAAS beside IAC, where its "
                       "cellapp.json registers them." % ", ".join(missing)}
    return {"available": True, "spec_version": "dnet.agent/1", "via": "dnlaas.*"}


def _dnlaas(op, args) -> dict:
    if not agents_available()["available"]:
        raise BuilderError(agents_available()["why"])
    out = registry().execute(op, args, {"source": "iac-builder"})
    if not isinstance(out, dict) or out.get("status") == "error":
        raise BuilderError((out or {}).get("error") or "%s failed" % op)
    return out.get("data") or {}


def agent_check(raw, host=None) -> dict:
    """DNLAAS's own verdict on a spec, every problem by field, against this
    host's live operations. `host` (optional) also checks seed paths."""
    args = {"spec": raw}
    if host:
        args["host"] = host
    data = _dnlaas("dnlaas.spec_check", args)
    return {"ok": data.get("ok"), "problems": data.get("problems") or [],
            "resolved": data.get("resolved")}


def agent_list(host) -> list:
    return _dnlaas("dnlaas.spec_list", {"host": host}).get("agents") or []


def agent_load(host, key) -> dict:
    return _dnlaas("dnlaas.spec_load", {"host": host, "key": key})


def agent_save(host, raw, *, overwrite=False) -> dict:
    """Saved only through DNLAAS's writer, which refuses a spec that does not
    pass and never lets a spec grant itself the right to run commands."""
    return {"path": _dnlaas("dnlaas.spec_save", {"host": host, "spec": raw,
                                                  "overwrite": bool(overwrite)}).get("path")}
