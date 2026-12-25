"""filesystem.grep searches a folder, and reads through staging like read.

2026-11-20: a crew worker's every grep on a project folder failed with "File
not found", so it read 125 KB files blind and gave up; and grep read the disk
copy while read returned the staged one, so a search missed pending work."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from IAC.filesystem_ops import register_filesystem_operations  # noqa: E402


def _grep():
    got = {}

    class Registry:
        def register(self, *args, **kwargs):
            got[kwargs.get("name")] = kwargs.get("handler")
    register_filesystem_operations(Registry())
    return got["grep"]


def test_grep_searches_every_file_under_a_folder():
    base = tempfile.mkdtemp()
    os.makedirs(os.path.join(base, "pkg"))
    os.makedirs(os.path.join(base, "node_modules"))
    with open(os.path.join(base, "pkg", "a.py"), "w", encoding="utf-8") as f:
        f.write("x = 1\ndef poll_live():\n    pass\n")
    with open(os.path.join(base, "node_modules", "b.js"), "w", encoding="utf-8") as f:
        f.write("poll_live")
    r = _grep()({"path": base, "pattern": "poll_live"}, {})
    assert r["status"] == "success"
    assert r["data"] == [os.path.join("pkg", "a.py") + ":L2: def poll_live():"]


def test_grep_reads_the_staged_version():
    base = tempfile.mkdtemp()
    path = os.path.join(base, "a.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("old\n")

    class Stage:
        def read_effective(self, p):
            return "old\nstaged line\n" if os.path.abspath(p) == os.path.abspath(path) else None
    r = _grep()({"path": path, "pattern": "staged"}, {"stage": Stage()})
    assert r["data"] == ["L2: staged line"]


def test_grep_says_where_it_looked_when_nothing_is_there():
    r = _grep()({"path": os.path.join(tempfile.mkdtemp(), "missing"), "pattern": "x"}, {})
    assert r["status"] == "error" and "Not found" in r["error"]


def test_add_up_totals_every_line_and_says_what_it_could_not_read():
    base = tempfile.mkdtemp()
    path = os.path.join(base, "long.txt")
    lines = ["Entry %d: spent %d.25 on item %d" % (n, n % 17, n) for n in range(4000)]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines + ["spent $1,200.50", "spent -3", "spent 1,50", "spent 2026-12-25", "spent nothing"]))
    r = _grep()({"path": path, "pattern": "spent ", "add_up": True, "max_matches": 10}, {})["data"]
    assert r["total"] == "%.2f" % (sum(n % 17 + 0.25 for n in range(4000)) + 1200.50 - 3)
    assert r["lines_added"] == 4002 and r["lines_not_added"] == 3, r["not_added"]
