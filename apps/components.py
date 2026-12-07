# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
"""
Interface components: who provides them, and what each one is.

2026-12-07 (Grounding & Alignment standard, section 10, step 3): the IAC App
builder could make an app with no face but its own hand-written page, so a
chat app could not even take a line of input. Components are now registered
the way everything else in IAC is: an IAC App that declares `components` in
its manifest is a PROVIDER, and its catalog lists what it offers. DSS is the
lab's default provider; DNLAAS provides its mountable views (ChatView); any
library can be one. Nothing here knows any provider by name.

A catalog (`components.json`, catalog "1.0"):

    {"catalog": "1.0", "provider": "dss", "summary": "...",
     "assets": {"css": ["dss.css"], "js": ["dss.js"]},
     "components": {
       "button": {
         "summary": "...", "kind": "action",
         "html": "<button class=\\"dss-button\\" type=\\"submit\\">{{label}}</button>",
         "props": {"label": {"type": "string", "required": true}}},
       "chat": {
         "summary": "...", "kind": "view",
         "mount": {"script": "ui/chat_view.js", "global": "ChatView"},
         "props": {"op": {"type": "op", "required": true}}}}}

`{{prop}}` is the prop, HTML-escaped. `{{{children}}}` is the rendered
children, and only `children` may be unescaped. A prop of type `op` names an
IAC operation the page may call (page.py collects them: a page can call the
operations it names and no others). `kind` is layout, content, input, action,
output or view; an `input` names its field with the `name` prop.
"""

from __future__ import annotations

import json
import os
import re

__all__ = ["CATALOG_VERSION", "KINDS", "load_catalog", "providers", "catalog",
           "component", "asset_path"]

CATALOG_VERSION = "1.0"
KINDS = ("layout", "content", "input", "action", "output", "view")
PROP_TYPES = ("string", "text", "number", "boolean", "op", "id", "enum")
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_SLOT = re.compile(r"\{\{\{?\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}?\}\}")


def _problems(data, root):
    out = []
    if not isinstance(data, dict):
        return ["a catalog is a JSON object"]
    if str(data.get("catalog") or "").split(".")[0] != CATALOG_VERSION.split(".")[0]:
        out.append("'catalog' must be %r" % CATALOG_VERSION)
    if not _NAME.match(str(data.get("provider") or "")):
        out.append("'provider' must be a short lowercase name")
    for kind, files in (data.get("assets") or {}).items():
        if kind not in ("css", "js") or not isinstance(files, list):
            out.append("assets.%s: only css and js lists are served" % kind)
            continue
        for rel in files:
            if not _safe_file(root, rel):
                out.append("assets.%s: %r is not a file inside the provider" % (kind, rel))
    comps = data.get("components")
    if not isinstance(comps, dict) or not comps:
        out.append("'components' must name at least one component")
        return out
    for name, spec in comps.items():
        where = "components.%s" % name
        if not _NAME.match(str(name)):
            out.append("%s: a name is lowercase letters, digits and '-'" % where)
            continue
        if not isinstance(spec, dict):
            out.append("%s must be an object" % where)
            continue
        if spec.get("kind") not in KINDS:
            out.append("%s.kind must be one of %s" % (where, ", ".join(KINDS)))
        if not str(spec.get("summary") or "").strip():
            out.append("%s.summary: say what it is for, in a sentence" % where)
        props = spec.get("props") or {}
        if not isinstance(props, dict):
            out.append("%s.props must be an object" % where)
            props = {}
        for pname, pspec in props.items():
            if not isinstance(pspec, dict) or pspec.get("type") not in PROP_TYPES:
                out.append("%s.props.%s.type must be one of %s" % (where, pname, ", ".join(PROP_TYPES)))
            elif pspec["type"] == "enum" and not isinstance(pspec.get("values"), list):
                out.append("%s.props.%s: an enum lists its values" % (where, pname))
        html, mount = spec.get("html"), spec.get("mount")
        if bool(html) == bool(mount):
            out.append("%s: give exactly one of 'html' (a template) or 'mount' (a view)" % where)
        if html:
            for slot in _SLOT.findall(html):
                if slot != "children" and slot not in props:
                    out.append("%s.html uses {{%s}}, which is not a prop" % (where, slot))
            if "{{{" in html.replace("{{{children}}}", ""):
                out.append("%s.html: only {{{children}}} may be unescaped" % where)
        if mount:
            if not isinstance(mount, dict) or not mount.get("global") \
                    or not _safe_file(root, mount.get("script")):
                out.append("%s.mount needs 'script' (a file inside the provider) and "
                           "'global' (the object whose mount(el, opts) it calls)" % where)
        if spec.get("kind") == "input" and "name" not in props:
            out.append("%s: an input component has a 'name' prop (its field)" % where)
    return out


def _safe_file(root, rel):
    if not isinstance(rel, str) or not rel or rel.startswith(("/", "\\")):
        return None
    parts = rel.replace("\\", "/").split("/")
    if ".." in parts:
        return None
    path = os.path.join(root, *parts)
    return path if os.path.isfile(path) else None


def load_catalog(path):
    """(catalog, problems). The catalog is None when it cannot be used."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        return None, ["%s: %s" % (path, exc)]
    problems = _problems(data, os.path.dirname(os.path.abspath(path)))
    if problems:
        return None, problems
    data = dict(data)
    data["root"] = os.path.dirname(os.path.abspath(path))
    return data, []


def providers(apps=None):
    """{provider name: catalog} for every IAC App that declares components,
    and [{app, path, problem}] for every catalog that could not be used. Read
    from the app registry each call: a provider added or fixed is seen at
    once, as apps are."""
    if apps is None:
        from .registry import Registry
        apps = Registry()
    found, errors = {}, []
    for manifest in apps:
        path = manifest.components_path
        if not path:
            continue
        cat, problems = load_catalog(path)
        if cat is None:
            errors.extend({"app": manifest.name, "path": path, "problem": p} for p in problems)
            continue
        name = cat["provider"]
        if name in found:
            errors.append({"app": manifest.name, "path": path,
                           "problem": "provider %r is already given by app %r"
                                      % (name, found[name]["app"])})
            continue
        cat["app"] = manifest.name
        found[name] = cat
    return found, errors


def catalog(apps=None):
    """Every component on this host as a flat list of {use, provider, name,
    kind, summary, props, children, view}. `use` is how a page names it:
    "provider/name"."""
    found, errors = providers(apps)
    rows = []
    for pname in sorted(found):
        for cname, spec in sorted(found[pname]["components"].items()):
            rows.append({"use": "%s/%s" % (pname, cname), "provider": pname, "name": cname,
                         "kind": spec["kind"], "summary": spec["summary"],
                         "props": spec.get("props") or {},
                         "children": "{{{children}}}" in (spec.get("html") or ""),
                         "view": bool(spec.get("mount"))})
    return rows, errors


def component(found, use):
    """(provider catalog, component spec) for "provider/name", or (None, None)."""
    pname, _, cname = str(use or "").partition("/")
    cat = found.get(pname)
    if not cat:
        return None, None
    spec = cat["components"].get(cname)
    return (cat, spec) if spec else (None, None)


def asset_path(found, provider, rel):
    """The file a page may load from a provider: one its catalog declares as
    an asset or a mount script, and nothing else."""
    cat = found.get(provider)
    if not cat:
        return None
    allowed = set()
    for files in (cat.get("assets") or {}).values():
        allowed.update(files)
    for spec in cat["components"].values():
        if isinstance(spec.get("mount"), dict):
            allowed.add(spec["mount"].get("script"))
    rel = str(rel or "").replace("\\", "/")
    return _safe_file(cat["root"], rel) if rel in allowed else None
