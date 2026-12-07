"""`expect`: a pipeline of steps and expects is a test.

2026-12-07: IAC had no assertion step, so nothing built in the IAC Builder
could test a module (DNLAAS first) -- a pipeline could only run, never judge.
These hold the two properties that make it a test and not decoration: a failed
check fails the RUN (not only its step), and every check is in the result."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from IAC import runner  # noqa: E402


def _run(steps):
    return runner.execute({"plan": steps, "config": {}, "data_payload": {}})


PUSH = {"op": "push", "args": {"payload_key": "r", "data": {"ok": True, "items": ["a", "b"], "n": 3}}}


def test_passing_checks_pass_the_run_and_are_recorded():
    out = _run([PUSH,
                {"op": "expect", "args": {"key": "r.ok", "equals": True, "label": "ok"}},
                {"op": "expect", "args": {"key": "r.items", "contains": "b"}},
                {"op": "expect", "args": {"key": "r.items.1", "equals": "b"}},
                {"op": "expect", "args": {"key": "r.gone", "exists": False}},
                {"op": "expect", "args": {"key": "r.n", "truthy": True}}])
    assert "error" not in out, out.get("error")
    checks = out["final_payload"]["_checks"]
    assert [c["passed"] for c in checks] == [True] * 5
    assert out["meta"]["checks"] == {"passed": 5, "failed": 0}


def test_a_failed_check_fails_the_run_even_without_abort():
    out = _run([PUSH,
                {"op": "expect", "args": {"key": "r.ok", "equals": False, "label": "wrong on purpose"}},
                {"op": "expect", "args": {"key": "r.n", "equals": 3}}])
    assert "1 of 2 checks failed" in out.get("error", ""), out.get("error")
    assert "wrong on purpose" in out["error"]
    failed = [c for c in out["final_payload"]["_checks"] if not c["passed"]]
    assert failed[0]["saw"] == "true"


def test_abort_stops_at_the_failed_check():
    out = _run([PUSH,
                {"op": "expect", "args": {"key": "r.missing"}, "on_error": "abort"},
                {"op": "expect", "args": {"key": "r.n", "equals": 3}}])
    assert out["meta"].get("aborted_at_step") == 2
    assert len(out["final_payload"]["_checks"]) == 1


def test_it_reads_the_step_before():
    out = _run([PUSH,
                {"op": "pull", "args": {"payload_key": "r"}},
                {"op": "expect", "args": {"key": "_last_result.data.n", "equals": 3}}])
    assert "error" not in out, out.get("error")


def test_consecutive_expects_all_read_the_step_before():
    out = _run([PUSH,
                {"op": "pull", "args": {"payload_key": "r"}},
                {"op": "expect", "args": {"key": "_last_result.data.n", "equals": 3}},
                {"op": "expect", "args": {"key": "_last_result.data.ok", "equals": True}},
                {"op": "expect", "args": {"key": "_last_result.data.items.0", "equals": "a"}}])
    assert "error" not in out, out.get("error")
    assert len(out["final_payload"]["_checks"]) == 3


def test_no_key_is_an_error_not_a_pass():
    out = _run([{"op": "expect", "args": {"equals": 1}}])
    assert out["history"][0]["data"]["status"] == "error"
    assert "1 of 1 checks failed" in out.get("error", "")
