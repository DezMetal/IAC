# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
"""
A page made of registered components: render it, and check it by script.

2026-12-07 (G&A standard section 10, step 3). An IAC App of kind `page`
carries a `page.json`; this renders it into the shared shell's body
(apps/ui.py) from the components the providers on this host register
(apps/components.py), and checks it against the rules a script can hold.

    {"page": "1.0", "title": "Ask", "summary": "...", "layout": "page",
     "body": [{"use": "dss/card", "children": [
                {"use": "dss/form", "props": {"op": "dnlaas.chat", "result": "answer"},
                 "children": [{"use": "dss/textarea", "props": {"name": "message", "label": "Message"}},
                              {"use": "dss/button", "props": {"label": "Send"}}]},
                {"use": "dss/output", "props": {"id": "answer"}}]}]}

A page can call the operations it names (every `op`-typed prop) and no
others: `ops` in the render is that list, and the page server refuses
anything outside it. That is least privilege by construction, not by a
setting someone has to remember.
"""

from __future__ import annotations

import html as _html
import json
import re

from .components import _SLOT, component

__all__ = ["PAGE_VERSION", "render", "check"]

PAGE_VERSION = "1.0"
_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,60}$")
_OP = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")

#: Phrases a page never carries (DNetLab/WEB_STANDARDS.md 9a and 10), and
#: placeholder text that means the page is not finished.
FORBIDDEN = [
    (r"within (one|1|24|48) (business )?(day|hour)s?", "a response-time promise (WEB_STANDARDS 9a)"),
    (r"\b(lorem ipsum|placeholder text|todo:|tbd\b)", "placeholder text: the page is not finished (WEB_STANDARDS 10)"),
    (r"keep it running", "a promise whose subject is undefined (WEB_STANDARDS 10)"),
]


def _value(pname, pspec, given, where, problems):
    if given is None or (pspec.get("required") and isinstance(given, str) and not given.strip()):
        if pspec.get("required") and "default" not in pspec:
            problems.append({"rule": "props", "where": where,
                             "message": "needs '%s' (%s)" % (pname, pspec.get("description") or pspec["type"])})
            return ""
        given = pspec.get("default", "")
    kind = pspec["type"]
    if kind == "number" and not isinstance(given, (int, float)):
        problems.append({"rule": "props", "where": where, "message": "'%s' must be a number" % pname})
    elif kind == "boolean":
        given = "true" if given is True else ("false" if given is False else given)
    elif kind == "enum" and given not in pspec["values"]:
        problems.append({"rule": "props", "where": where,
                         "message": "'%s' is %r; one of %s" % (pname, given, ", ".join(map(str, pspec["values"])))})
    elif kind == "op" and given and not _OP.match(str(given)):
        problems.append({"rule": "props", "where": where,
                         "message": "'%s' is %r: an operation is domain.operation" % (pname, given)})
    elif kind == "id" and given and not _ID.match(str(given)):
        problems.append({"rule": "props", "where": where,
                         "message": "'%s' is %r: an id is a letter then letters, digits, '-' or '_'" % (pname, given)})
    return given


def render(page, found):
    """{html, assets: [(provider, file, kind)], mounts, ops, ids, problems}.

    `found` is components.providers()[0]. Problems are collected, never
    raised: the builder shows every one at once, by where it is on the page.
    """
    out = {"html": "", "assets": [], "mounts": 0, "ops": [], "ids": [], "targets": [],
           "problems": [], "used": []}
    if not isinstance(page, dict) or str(page.get("page") or "").split(".")[0] != "1":
        out["problems"].append({"rule": "page", "where": "page",
                                "message": "a page is {\"page\": \"1.0\", \"title\": ..., \"body\": [...]}"})
        return out
    if not str(page.get("title") or "").strip():
        out["problems"].append({"rule": "page", "where": "title", "message": "a page has a title"})
    body = page.get("body")
    if not isinstance(body, list) or not body:
        out["problems"].append({"rule": "page", "where": "body", "message": "the body lists at least one component"})
        return out
    out["html"] = "".join(_node(n, found, "body[%d]" % i, out) for i, n in enumerate(body))
    seen = set()
    for kind in ("css", "js"):
        for prov in sorted({u.split("/")[0] for u in out["used"]}):
            for rel in (found[prov].get("assets") or {}).get(kind, []):
                if (prov, rel) not in seen:
                    seen.add((prov, rel))
                    out["assets"].append((prov, rel, kind))
    out["ops"] = sorted(set(out["ops"]))
    return out


def _node(node, found, where, out):
    if not isinstance(node, dict) or not node.get("use"):
        out["problems"].append({"rule": "page", "where": where, "message": "a node is {\"use\": \"provider/name\", ...}"})
        return ""
    cat, spec = component(found, node["use"])
    if spec is None:
        have = ", ".join(sorted("%s/%s" % (p, c) for p in found for c in found[p]["components"]))
        out["problems"].append({"rule": "component", "where": where,
                                "message": "%r is not a component on this host (there are: %s)" % (node["use"], have)})
        return ""
    out["used"].append(node["use"])
    where = "%s %s" % (where, node["use"])
    props = node.get("props") or {}
    pspecs = spec.get("props") or {}
    for extra in sorted(set(props) - set(pspecs)):
        out["problems"].append({"rule": "props", "where": where,
                                "message": "'%s' is not a prop of %s (it has: %s)"
                                           % (extra, node["use"], ", ".join(sorted(pspecs)) or "none")})
    values = {p: _value(p, s, props.get(p), where, out["problems"]) for p, s in pspecs.items()}
    for pname, pspec in pspecs.items():
        v = values.get(pname)
        if pspec["type"] == "op" and v:
            out["ops"].append(str(v))
        if pspec["type"] == "id" and v:
            # `id` names this element; any other id-typed prop (result,
            # target) points at another one, which must exist.
            (out["ids"] if pname == "id" else out["targets"]).append((str(v), where))
        if pspec["type"] in ("string", "text") and isinstance(v, str):
            for pattern, why in FORBIDDEN:
                if re.search(pattern, v, re.I):
                    out["problems"].append({"rule": "words", "where": where, "message": "%s: %r" % (why, v[:80])})
    children = node.get("children") or []
    if children and "{{{children}}}" not in (spec.get("html") or ""):
        out["problems"].append({"rule": "component", "where": where,
                                "message": "%s holds no children" % node["use"]})
    if spec.get("mount"):
        out["mounts"] += 1
        safe = {k: v for k, v in values.items()}
        mid = values.get("id") or "mount-%d" % out["mounts"]
        return ('<div class="iac-mount" id="%s" data-provider="%s" data-mount="%s" data-props="%s"></div>'
                % (_html.escape(str(mid)), _html.escape(cat["provider"]),
                   _html.escape(spec["mount"]["global"]),
                   _html.escape(json.dumps(safe, default=str))))
    inner = "".join(_node(c, found, "%s.children[%d]" % (where, i), out) for i, c in enumerate(children))

    def fill(match):
        name = match.group(1)
        if name == "children":
            return inner
        return _html.escape(str(values.get(name, "")), quote=True)
    return _SLOT.sub(fill, spec["html"])


_TAG = re.compile(r"<([a-zA-Z][a-zA-Z0-9]*)([^>]*)>")
_ATTR = re.compile(r'([a-zA-Z_:-]+)\s*=\s*"([^"]*)"')


def check(page, found, registry=None):
    """{passed, problems, warnings}: the page against what a script can hold.

    problems fail the page; warnings are shown and do not. Each names its
    rule: the lab handbook (a class must exist), WEB_STANDARDS sections, and
    basic accessibility (every field has a label, every button says what it
    does)."""
    r = render(page, found)
    problems, warnings = list(r["problems"]), []
    doc = r["html"]
    css = ""
    for prov, rel, kind in r["assets"]:
        if kind == "css":
            try:
                with open(found[prov]["root"] + "/" + rel, encoding="utf-8") as fh:
                    css += fh.read()
            except OSError:
                problems.append({"rule": "assets", "where": prov, "message": "cannot read %s" % rel})

    ids, labelled = [], set()
    tags = list(_TAG.finditer(doc))
    for m in tags:
        attrs = dict(_ATTR.findall(m.group(2)))
        if "id" in attrs:
            ids.append(attrs["id"])
        if m.group(1).lower() == "label" and attrs.get("for"):
            labelled.add(attrs["for"])
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append({"rule": "ids", "where": dup, "message": "the id %r is used twice" % dup})

    for m in tags:
        tag, attrs = m.group(1).lower(), dict(_ATTR.findall(m.group(2)))
        if "style" in attrs:
            problems.append({"rule": "DSS", "where": tag,
                             "message": "an inline style: styling comes from the provider's stylesheet"})
        for cls in attrs.get("class", "").split():
            if cls == "iac-mount":
                continue
            if css and not re.search(r"\." + re.escape(cls) + r"(?![A-Za-z0-9_-])", css):
                problems.append({"rule": "DSS", "where": tag,
                                 "message": "class %r is in no provider stylesheet on this page "
                                            "(never invent a class name)" % cls})
        if tag in ("input", "textarea", "select") and attrs.get("type") not in ("hidden", "submit"):
            if attrs.get("id") not in labelled and not attrs.get("aria-label"):
                problems.append({"rule": "a11y", "where": attrs.get("name") or tag,
                                 "message": "a field with no label"})
        if tag == "h1":
            problems.append({"rule": "headings", "where": "h1",
                             "message": "the shell gives the page its one h1; the body starts at h2"})

    for m in re.finditer(r"<button([^>]*)>(.*?)</button>", doc, re.S):
        if not re.sub(r"<[^>]+>", "", m.group(2)).strip() and "aria-label" not in m.group(1):
            problems.append({"rule": "a11y", "where": "button", "message": "a button that says nothing"})

    levels = [int(h) for h in re.findall(r"<h([2-6])\b", doc)]
    for a, b in zip([1] + levels, levels):
        if b > a + 1:
            problems.append({"rule": "headings", "where": "h%d" % b,
                             "message": "h%d follows h%d: a heading level is skipped" % (b, a)})

    known = set(ids) | {mid for mid, _ in r["ids"]}
    for target, where in r["targets"]:
        if target not in known:
            problems.append({"rule": "WEB_STANDARDS 9", "where": where,
                             "message": "its answer goes to %r, which is not on the page: the input "
                                        "would dead-end" % target})
    if re.search(r"<form\b", doc) and not r["targets"] and not r["mounts"]:
        problems.append({"rule": "WEB_STANDARDS 9", "where": "form",
                         "message": "a form whose answer is shown nowhere dead-ends"})

    def lone_cards(kids, where):
        kids = [k for k in kids if isinstance(k, dict)]
        cards = [k for k in kids if str(k.get("use", "")).endswith("/card")]
        if len(cards) == 1 and len(kids) == 1:
            warnings.append({"rule": "WEB_STANDARDS 8", "where": where,
                             "message": "a lone card: a card is one of several peers; one "
                                        "statement reads better as prose"})
        for i, k in enumerate(kids):
            lone_cards(k.get("children") or [], "%s[%d].children" % (where, i))
    lone_cards(page.get("body") or [] if isinstance(page, dict) else [], "body")

    if registry is not None:
        for op in r["ops"]:
            if not registry.has(op):
                problems.append({"rule": "ops", "where": op,
                                 "message": "%s is not an operation on this host" % op})

    return {"passed": not problems, "problems": problems, "warnings": warnings,
            "ops": r["ops"], "components": sorted(set(r["used"])), "mounts": r["mounts"]}
