"""A pipeline's output is written even when its folder does not exist yet.

2026-12-06: run as an IAC App of kind pipeline (from the app's own folder),
sandbox.json's `config.output` of "pipelines/sandbox_results.json" crashed the
runner with FileNotFoundError after every step had run, losing the result.
This runs IAC's own command line in a fresh empty folder, as the launcher does."""
import json
import os
import subprocess
import sys
import tempfile

LAB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PLAN = {"iac_version": "2.0", "config": {"output": "results/deep/out.json"},
        "data_payload": {"who": "x"},
        "plan": [{"op": "core.push", "args": {"payload_key": "k", "data": {"v": "{{who}}"}}}]}


def test_output_folder_is_made_and_the_result_kept():
    folder = tempfile.mkdtemp(prefix="iac-output-")
    with open(os.path.join(folder, "pipeline.json"), "w", encoding="utf-8") as f:
        json.dump(PLAN, f)
    env = dict(os.environ, PYTHONPATH=LAB, PYTHONIOENCODING="utf-8")
    done = subprocess.run(
        [sys.executable, "-c",
         "import sys; from IAC.iac import main as m; sys.exit(m() or 0)",
         "pipeline.json"],
        cwd=folder, env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, (done.stdout + done.stderr)[-800:]
    # Captured through a pipe, as the launcher's log is: IAC's main ends in
    # os._exit, which once dropped every buffered line (2026-12-06).
    assert "Plan completed" in done.stdout, "the run's output was lost: %r" % done.stdout[-300:]
    out = os.path.join(folder, "results", "deep", "out.json")
    assert os.path.isfile(out), "the output was not written"
    with open(out, encoding="utf-8") as f:
        assert json.load(f)["final_payload"]["k"] == {"v": "x"}


if __name__ == "__main__":
    test_output_folder_is_made_and_the_result_kept()
    print("ok   test_output_folder_is_made_and_the_result_kept\nall passed")
