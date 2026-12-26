#!/usr/bin/env python3
"""Integration tests for recon's pre-probe and low-effort fallback."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


PROJECT = Path(__file__).resolve().parent.parent


FAKE_BENCH = r'''#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]

def value(flag, default=None):
    if flag in args:
        return args[args.index(flag) + 1]
    for arg in args:
        if arg.startswith(flag + "="):
            return arg.split("=", 1)[1]
    return default

pack = value("--pack", "instructfollow-15")
save = value("--save-json")
log = os.environ.get("FAKE_ARGS_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"pack": pack, "args": args}) + "\n")
enabled = "--enable-thinking" in args
effort = value("--reasoning-effort")
thinking_max = value("--thinking-max-tokens")
contaminated = (
    pack == "recon-app-11" and os.environ.get("FAKE_CONTAMINATED") == "1"
)
result = {
    "mode": "custom",
    "thinking_enabled": enabled,
    "thinking_mode": "force-on" if enabled else "pack-defaults",
    "reasoning_effort": effort,
    "thinking_max_tokens": int(thinking_max) if thinking_max else 16384,
    "packs": [{
        "pack_id": pack,
        "passed": 0 if contaminated else 5,
        "total": 15,
        "status": "ok",
        "stop": None,
    }],
}
if contaminated:
    result["thinking_validity"] = {
        "recon-app-11": {
            "expected": "off", "responses": 11,
            "with_reasoning": 11, "status": "contaminated",
        }
    }
    result["warnings"] = ["recon-app-11: CONTAMINATED no-thinking arm"]
if save:
    with open(save, "w", encoding="utf-8") as handle:
        json.dump(result, handle)
'''


FAKE_PROBE = r'''#!/usr/bin/env python3
import argparse
import json
import os
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--endpoint")
parser.add_argument("--model")
parser.add_argument("--api-key")
parser.add_argument("--out", required=True)
parser.add_argument("--thinking-max-tokens", type=int, default=32000)
args, _ = parser.parse_known_args()
mode = os.environ.get("FAKE_PROBE_MODE", "off")
result = {"selected": mode, "thinking_max_tokens": args.thinking_max_tokens}
if mode == "error":
    result["error"] = "probe unavailable"
with open(args.out, "w", encoding="utf-8") as handle:
    json.dump(result, handle)
print(mode)
sys.exit(2 if mode == "error" else 0)
'''


class TestReconFallbackIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for name in ("coderank.sh", "coderank_data.py"):
            shutil.copy(PROJECT / name, self.root / name)
        self.bench = self.root / "fake_bench.py"
        self.bench.write_text(FAKE_BENCH)
        self.bench.chmod(0o755)
        self.probe = self.root / "fake_probe.py"
        self.probe.write_text(FAKE_PROBE)
        self.env = dict(os.environ)
        self.env.update({
            "CODERANK_BENCH": str(self.bench),
            "CODERANK_PYTHON": "/bin/false",
            "CODERANK_ENDPOINT": "http://127.0.0.1:9/v1",
            "CODERANK_RECON_THINKING_PROBE": str(self.probe),
        })

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *args, extra_env=None):
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", str(self.root / "coderank.sh"), *args],
            cwd=self.root, env=env, capture_output=True, text=True,
            timeout=60,
        )

    def _calls(self, path):
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def _record(self):
        records = list((self.root / "records").glob("*-fake-model.json"))
        self.assertEqual(len(records), 1)
        return json.loads(records[0].read_text())

    def test_single_recon_low_fallback_forwards_budget_and_metadata(self):
        log = self.root / "args.jsonl"
        result = self._run(
            "fake-model", "--pack", "recon-app-11",
            extra_env={"FAKE_PROBE_MODE": "low", "FAKE_ARGS_LOG": str(log)},
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        call = next(call for call in self._calls(log) if call["pack"] == "recon-app-11")
        args = call["args"]
        self.assertIn("--enable-thinking", args)
        self.assertEqual(args[args.index("--reasoning-effort") + 1], "low")
        self.assertEqual(args[args.index("--thinking-max-tokens") + 1], "32000")
        record = self._record()
        self.assertEqual(record["thinking"], "on")
        self.assertEqual(record["reasoning_effort"], "low")
        self.assertEqual(record["thinking_probe"]["selected"], "low")

    def test_bundle_excludes_recon_as_outside_metric(self):
        # recon was demoted to an outside metric: a default coding-agent bundle
        # no longer runs it, but the other packs still do.
        log = self.root / "args.jsonl"
        result = self._run(
            "fake-model", "--suite", "coding-agent",
            extra_env={"FAKE_PROBE_MODE": "low", "FAKE_ARGS_LOG": str(log)},
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        packs = {call["pack"] for call in self._calls(log)}
        self.assertNotIn("recon-app-11", packs)
        self.assertIn("aider-polyglot-30", packs)
        self.assertIn("security-injection-14", packs)

    def test_explicit_no_thinking_bypasses_probe(self):
        result = self._run(
            "fake-model", "--pack", "recon-app-11", "--no-thinking",
            extra_env={"CODERANK_RECON_THINKING_PROBE": str(self.root / "missing.py")},
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self._record()["thinking"], "off")

    def test_contaminated_recon_validity_preserved_for_scoring(self):
        # recon run standalone (it is an outside metric now): a contaminated
        # no-thinking arm is recorded with validity and excluded from scoring.
        log = self.root / "args.jsonl"
        result = self._run(
            "fake-model", "--pack", "recon-app-11",
            extra_env={
                "FAKE_PROBE_MODE": "off", "FAKE_ARGS_LOG": str(log),
                "FAKE_CONTAMINATED": "1",
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        record = self._record()
        self.assertIn("recon-app-11", record["bench"]["thinking_validity"])
        self.assertNotIn(
            "recon-app-11",
            __import__("coderank_data").bench_scores(record["bench"]),
        )


if __name__ == "__main__":
    unittest.main()
