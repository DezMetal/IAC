"""runner.FALLBACK_OPS is exactly the bare names _fallback_execute answers.

2026-12-06: the IAC Builder's validate called `log` and `dump_payload`
"not an operation on this host" and would have refused three working
pipelines, because the runner answers those names itself and the list lived
only as a chain of ifs. The list is now a constant; this keeps it true."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from IAC import runner  # noqa: E402


def _answers(op):
    out = runner._fallback_execute(op, {"payload_key": "k", "data": {}, "keys": [], "message": "m",
                                        "ms": 0, "key": "k", "value": 1}, {"k": "[]"}, {})
    return "Unregistered operation" not in str(out.get("error", ""))


def test_every_listed_name_is_answered():
    missing = sorted(op for op in runner.FALLBACK_OPS if not _answers(op))
    assert not missing, "listed but not answered: %s" % missing


def test_a_name_not_listed_is_not_answered():
    assert not _answers("surely_not_an_op")


def test_the_list_names_every_branch_in_the_code():
    import inspect
    import re
    source = inspect.getsource(runner._fallback_execute)
    branches = set(re.findall(r'op == "([a-z_]+)"', source))
    assert branches == set(runner.FALLBACK_OPS), (branches ^ set(runner.FALLBACK_OPS))


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok   " + name)
    print("all passed")
