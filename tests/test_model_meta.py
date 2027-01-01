"""Offline tests for the alias -> checkpoint/quant resolver (no network)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import model_meta as mm  # noqa: E402

ROUTER = """litellm_settings:
  drop_params: true
model_list:
- model_name: qwen38-flash-4x3090
  litellm_params:
    model: openai/qwen3.8-flash-next
    api_base: http://10.0.0.5:8090/v1
    timeout: 90
  model_info:
    max_input_tokens: 262144
- model_name: hybrid-coder-4090
  litellm_params:
    model: openai/qwen3.8:latest
    api_base: http://10.0.0.9:11434/v1
"""


class RouterParse(unittest.TestCase):
    def test_alias_served_and_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "router.yaml"
            path.write_text(ROUTER)
            entries = mm.router_entries(path)
        self.assertEqual(entries["qwen38-flash-4x3090"]["served"],
                         "qwen3.8-flash-next")
        self.assertEqual(entries["qwen38-flash-4x3090"]["api_base"],
                         "http://10.0.0.5:8090/v1")
        self.assertEqual(entries["hybrid-coder-4090"]["served"],
                         "qwen3.8:latest")

    def test_missing_file_is_empty(self):
        self.assertEqual(mm.router_entries(Path("/nonexistent/router.yaml")),
                         {})


class IdentityLabel(unittest.TestCase):
    meta = {"models": {
        "glm-5.3-flash-4x3090": {"served": "glm-5.3-flash",
                                 "checkpoint": "glm-5.3-flash"},
        "qwen38-flash-4x3090": {"served": "qwen3.8-flash-next",
                                "checkpoint": "qwen3.8-flash-next (qwen38fn)"},
        "hybrid-coder-4090": {"checkpoint": "qwen3.8:27b-q4_K_M",
                              "params": "27.3B", "quant": "Q4_K_M"},
        "gemma4-12b": {"checkpoint": "gemma4:12b", "params": "11.9B",
                       "quant": "Q4_K_M"},
        "qwen4-35b-a3b-4090": {"served": "qwen4-35b-a3b-balanced"},
        "unknown-model": {},
    }}

    def test_unknown_model_has_no_label(self):
        self.assertEqual(mm.identity("unknown-model", self.meta), "")

    def test_full_label_includes_checkpoint_quant_and_params(self):
        self.assertEqual(
            mm.identity("hybrid-coder-4090", self.meta),
            "qwen3.8:27b-q4_K_M · 27.3B · Q4_K_M")

    def test_brief_drops_a_name_that_only_repeats_the_alias(self):
        # the alias already says glm-5.3-flash; nothing new to show
        self.assertEqual(
            mm.identity("glm-5.3-flash-4x3090", self.meta, brief=True), "")

    def test_brief_keeps_hardware_free_checkpoint(self):
        self.assertEqual(
            mm.identity("qwen38-flash-4x3090", self.meta, brief=True),
            "qwen3.8-flash-next (qwen38fn)")
        self.assertEqual(
            mm.identity("qwen4-35b-a3b-4090", self.meta, brief=True),
            "qwen4-35b-a3b-balanced")

    def test_brief_keeps_quant_when_name_is_redundant(self):
        self.assertEqual(mm.identity("gemma4-12b", self.meta, brief=True),
                         "11.9B · Q4_K_M")


class ManualOverrides(unittest.TestCase):
    def test_set_style_entry_survives_a_probe_of_the_same_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model_meta.json"
            path.write_text(json.dumps({"models": {
                "lane-a": {"manual": True, "checkpoint": "Real-Model-70B",
                           "quant": "Q6_K"},
            }}))
            meta = mm.load_meta(path)
            self.assertEqual(mm.identity("lane-a", meta),
                             "Real-Model-70B · Q6_K")
            # refresh() must not even try to probe a manual entry
            router = Path(tmp) / "router.yaml"
            router.write_text("model_list:\n- model_name: lane-a\n"
                              "  litellm_params:\n"
                              "    model: openai/whatever\n"
                              "    api_base: http://127.0.0.1:1/v1\n")
            refreshed = mm.refresh(router_path=router, meta_path=path)
            entry = refreshed["models"]["lane-a"]
            self.assertEqual(entry["quant"], "Q6_K")
            self.assertNotIn("probed", entry)


class MachineFor(unittest.TestCase):
    meta = {"models": {
        "qwen38-flash-4x3090": {"api_base": "http://10.0.0.5:8090/v1"},
        "qwen4-35b-a3b-v100": {"api_base": "http://10.0.0.9:8096/v1"},
        "by-name": {"api_base": "http://gpu-box.local:8888/v1"},
        "manual": {"api_base": "http://10.0.0.5:8090/v1",
                   "machine": "gpu-box-1 (hand-set)"},
        "no-endpoint": {},
    }}

    def test_reverse_dns_groups_by_hostname(self):
        resolver = {"10.0.0.5": "gpu-box-1", "10.0.0.9": "gpu-box-2"}.get
        self.assertEqual(mm.machine_for("qwen38-flash-4x3090", self.meta, resolver),
                         "gpu-box-1 (10.0.0.5)")
        self.assertEqual(mm.machine_for("qwen4-35b-a3b-v100", self.meta, resolver),
                         "gpu-box-2 (10.0.0.9)")

    def test_unresolvable_ip_falls_back_to_ip(self):
        self.assertEqual(mm.machine_for("qwen38-flash-4x3090", self.meta,
                                        lambda ip: None),
                         "10.0.0.5")

    def test_hostname_api_base_used_as_is(self):
        self.assertEqual(mm.machine_for("by-name", self.meta, lambda ip: "x"),
                         "gpu-box.local")

    def test_manual_machine_wins(self):
        self.assertEqual(mm.machine_for("manual", self.meta, lambda ip: "x"),
                         "gpu-box-1 (hand-set)")

    def test_no_endpoint_is_unknown(self):
        self.assertEqual(mm.machine_for("no-endpoint", self.meta), "unknown")
        self.assertEqual(mm.machine_for("ghost", self.meta), "unknown")


class Archived(unittest.TestCase):
    meta = {"models": {
        "old": {"archived": True, "archived_at": "2026-01-01T00:00:00"},
        "live": {},
        "ghost": {"archived": False},
    }}

    def test_is_archived(self):
        self.assertTrue(mm.is_archived("old", self.meta))
        self.assertFalse(mm.is_archived("live", self.meta))
        self.assertFalse(mm.is_archived("ghost", self.meta))
        self.assertFalse(mm.is_archived("missing", self.meta))

    def test_archived_models(self):
        self.assertEqual(mm.archived_models(self.meta), ["old"])


if __name__ == "__main__":
    unittest.main()
