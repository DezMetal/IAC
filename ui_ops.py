# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
"""
`ui.*` -- interface components and the pages made of them, as operations.

2026-12-07 (G&A standard section 10, step 3). The components are whatever the
installed IAC Apps provide (apps/components.py); a page is a page.json of
them (apps/page.py). These operations are how the IAC Builder, an agent or a
pipeline asks the same questions: what components are there, what does this
page render to, and does it pass. All read-only.
"""

from __future__ import annotations

import json
import os

__all__ = ["build_domain", "register_ui_operations"]


def _page_arg(args):
    args = args or {}
    page = args.get("page")
    if isinstance(page, str):
        page = json.loads(page)
    if page is None and args.get("app"):
        from IAC.apps.registry import Registry
        manifest = Registry().get(args["app"])
        if manifest is None:
            raise ValueError("there is no IAC App called %r" % args["app"])
        path = os.path.join(manifest.root, "page.json")
        if not os.path.isfile(path):
            raise ValueError("%s has no page.json" % args["app"])
        with open(path, encoding="utf-8") as fh:
            page = json.load(fh)
    if not isinstance(page, dict):
        raise ValueError("give 'page' (a page.json object) or 'app' (a page app's name)")
    return page


def build_domain(registry=None):
    from IAC.extensions import Domain
    from IAC.apps import components, page as page_mod

    ui = Domain("ui", description="Interface components from every provider, and the pages "
                                  "made of them: list, render, check",
                author="D-Net Lab", homepage="https://lab.dnet.live", requires=["filesystem"])

    @ui.op("components", "Every interface component on this host, by provider: what each is "
                         "for, its kind and its props. A page names one as provider/name",
           {"provider": {"type": "string", "description": "Only this provider's"}}, readonly=True)
    def _components(args, context=None):
        rows, errors = components.catalog()
        want = (args or {}).get("provider")
        if want:
            rows = [r for r in rows if r["provider"] == want]
        return {"status": "ok", "data": {"components": rows, "provider_problems": errors},
                "message": "%d components from %d provider(s)%s"
                           % (len(rows), len({r["provider"] for r in rows}),
                              "; %d catalog problem(s)" % len(errors) if errors else "")}

    @ui.op("render", "A page (page.json) rendered from the registered components: its body "
                     "HTML, the operations it may call, and any problem",
           {"page": {"type": "object"}, "app": {"type": "string", "description": "Or a page app's name"}},
           readonly=True)
    def _render(args, context=None):
        try:
            page = _page_arg(args)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        found, _ = components.providers()
        r = page_mod.render(page, found)
        return {"status": "ok" if not r["problems"] else "error",
                "data": {"html": r["html"], "ops": r["ops"], "mounts": r["mounts"],
                         "problems": r["problems"]},
                **({"error": "%d problem(s)" % len(r["problems"])} if r["problems"] else {}),
                "message": "rendered %d characters" % len(r["html"])}

    @ui.op("check", "Does a page pass: DSS classes that exist, labelled fields, buttons that "
                    "say what they do, headings in order, no dead-end form, no lone card, no "
                    "forbidden phrase (WEB_STANDARDS), and operations this host has",
           {"page": {"type": "object"}, "app": {"type": "string", "description": "Or a page app's name"}},
           readonly=True)
    def _check(args, context=None):
        try:
            page = _page_arg(args)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        found, _ = components.providers()
        v = page_mod.check(page, found, registry)
        return {"status": "ok" if v["passed"] else "error", "data": v,
                **({} if v["passed"] else {"error": "; ".join("%s: %s" % (p["where"], p["message"])
                                                              for p in v["problems"][:5])}),
                "message": "the page passes" if v["passed"] else "%d problem(s)" % len(v["problems"])}

    return ui


def register_ui_operations(registry=None, replace=False):
    if registry is None:
        from IAC.registry import get_registry
        registry = get_registry()
    return build_domain(registry).register(registry=registry, replace=replace)
