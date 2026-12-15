# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
"""The Workspace with no host declared: IAC alone guesses nothing.

    python3 -m pytest -q tests/test_workspace.py
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from IAC.workspace import service as ws  # noqa: E402


@pytest.fixture(autouse=True)
def nobody(monkeypatch):
    monkeypatch.setattr(ws, "HOME", None)
    monkeypatch.setattr(ws, "_HOST", dict.fromkeys(ws._HOST))
    ws.reset_workspace_service()
    yield
    ws.reset_workspace_service()


def test_no_home_and_no_roots_gives_no_folder_to_write_in():
    assert ws.WorkspaceResolver.from_config({}).roots == []


def test_a_declared_home_is_the_default_root_and_its_env_stays_closed(tmp_path):
    ws.declare_host(home=tmp_path)
    (tmp_path / ".env").write_text("X=1", encoding="utf-8")
    r = ws.WorkspaceResolver.from_config({})
    assert [x.path for x in r.roots] == [tmp_path.resolve()]
    for mode in ("read", "write"):
        assert r.resolve(str(tmp_path / ".env"), mode)[1]


def test_an_author_nobody_vouches_for_is_not_a_person():
    assert ws.is_person("operator") and not ws.is_person("loom")
    ws.declare_host(person=lambda name: name == "sam")
    assert ws.is_person("sam") and not ws.is_person("loom")


def test_the_page_and_its_routes_are_served_from_here(tmp_path):
    flask = pytest.importorskip("flask")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    root = tmp_path / "r"
    root.mkdir()
    app = flask.Flask("t")
    app.register_blueprint(ws.blueprint(
        config={"workspace": {"roots": [{"name": "work", "path": str(root), "access": "write"}]}},
        config_path=str(tmp_path / "config.json")))
    c = app.test_client()
    for name in ("workspace_view.js", "workspace_view.css"):
        assert c.get("/workspace-view/" + name).status_code == 200
    assert c.get("/api/workspace/capabilities").get_json()["status"] == "success"
