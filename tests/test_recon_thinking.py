#!/usr/bin/env python3
"""Unit tests for the tiny recon thinking preflight probe."""
import json
import unittest
from unittest import mock

from tools import recon_thinking as rt


def observation(ok=True, status=200, reasoning=False, error=""):
    return {"ok": ok, "status": status, "reasoning": reasoning, "error": error}


class TestReconThinkingProbe(unittest.TestCase):
    def test_clean_off_response_selects_off_without_other_probes(self):
        with mock.patch.object(rt, "_post", return_value=observation()) as post:
            result = rt.probe("http://endpoint/v1", "m", "key", 1)
        self.assertEqual(result["selected"], "off")
        self.assertEqual([call.args[3] for call in post.call_args_list], ["off"])

    def test_effort_off_is_used_when_enable_thinking_is_rejected(self):
        responses = {
            "off": observation(ok=False, status=400, error="unsupported"),
            "off-effort": observation(),
        }
        with mock.patch.object(
                rt, "_post", side_effect=lambda _e, _m, _k, mode, _t: responses[mode]) as post:
            result = rt.probe("http://endpoint/v1", "m", "key", 1)
        self.assertEqual(result["selected"], "off-effort")
        self.assertEqual([call.args[3] for call in post.call_args_list],
                         ["off", "off-effort"])

    def test_reasoning_in_off_arm_selects_low(self):
        responses = {
            "off": observation(reasoning=True),
            "off-effort": observation(reasoning=True),
            "low": observation(reasoning=True),
        }
        with mock.patch.object(
                rt, "_post", side_effect=lambda _e, _m, _k, mode, _t: responses[mode]):
            result = rt.probe("http://endpoint/v1", "m", "key", 1)
        self.assertEqual(result["selected"], "low")

    def test_network_failure_fails_fast(self):
        with mock.patch.object(
                rt, "_post", return_value=observation(ok=False, status=None, error="down")):
            result = rt.probe("http://endpoint/v1", "m", "key", 1)
        self.assertEqual(result["selected"], "error")
        self.assertEqual(result["error"], "endpoint could not be reached")

    def test_low_probe_uses_effort_control_without_conflicting_enable_flag(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": "OK"}}]
                }).encode()

        with mock.patch.object(rt.urllib.request, "urlopen", return_value=Response()) as post:
            result = rt._post("http://endpoint/v1", "m", "key", "low", 1)
        self.assertTrue(result["ok"])
        request = post.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertEqual(payload["chat_template_kwargs"], {"reasoning_effort": "low"})
        self.assertNotIn("enable_thinking", payload["chat_template_kwargs"])


if __name__ == "__main__":
    unittest.main()
