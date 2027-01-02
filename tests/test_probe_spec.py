#!/usr/bin/env python3
"""Unit tests for the frozen v3 speed-probe spec."""
import hashlib
import unittest

import probe_spec


def make_sample(decode=100.0, out_tokens=512, prompt_tokens=30000,
                ttft=6.0, wall=10.0, prefill=5000.0,
                reasoning_tokens=512, content_tokens=0, status=200):
    return {
        "label": "prefill_decode_32k",
        "status": status,
        "prompt_tokens": prompt_tokens,
        "out_tokens": out_tokens,
        "ttft_s": ttft,
        "wall_s": wall,
        "prefill_tps": prefill,
        "decode_tps": decode,
        "reasoning_tokens": reasoning_tokens,
        "content_tokens": content_tokens,
    }


class TestProbeSpec(unittest.TestCase):
    def test_spec_constants(self):
        self.assertEqual(probe_spec.PROBE_VERSION, "v3")
        self.assertEqual(probe_spec.MAX_TOKENS, 512)
        self.assertEqual(probe_spec.MIN_OUT_TOKENS, 256)
        self.assertEqual(probe_spec.SAMPLES, 3)
        self.assertTrue(probe_spec.PROMPT_PATH.is_file())

    def test_fixture_is_frozen(self):
        prompt = probe_spec.load_prompt()
        self.assertEqual(len(prompt), 122992)
        self.assertEqual(
            hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "490e257692339d8c76203c74e1d6194d9e6584194814279dd97e86fa0f66fd12",
        )
        self.assertTrue(prompt.startswith("### FILE: app.py\n"))
        self.assertIn("tools/record_compare.py", prompt)

    def test_aggregate_uses_valid_sample_medians(self):
        samples = [
            make_sample(decode=100.0, prompt_tokens=30000, ttft=6.0,
                        wall=9.0, prefill=5000.0),
            make_sample(decode=120.0, prompt_tokens=30002, ttft=7.0,
                        wall=11.0, prefill=4286.0, reasoning_tokens=500,
                        content_tokens=12),
            make_sample(decode=110.0, prompt_tokens=30001, ttft=6.5,
                        wall=10.0, prefill=4615.0),
        ]
        result = probe_spec.aggregate_samples(samples)
        self.assertEqual(result["status"], 200)
        self.assertIsNone(result["error"])
        self.assertEqual(result["samples_valid"], 3)
        self.assertEqual(result["decode_tps"], 110.0)
        self.assertEqual(result["prompt_tokens"], 30001)
        self.assertEqual(result["ttft_s"], 6.5)
        self.assertEqual(result["prefill_tps"], 4615.0)
        self.assertEqual(result["reasoning_tokens"], 512)
        self.assertEqual(result["content_tokens"], 0)
        self.assertEqual(result["probe_version"], "v3")
        self.assertEqual(len(result["samples"]), 3)

    def test_short_or_failed_samples_are_not_valid(self):
        self.assertTrue(probe_spec.valid_sample(make_sample()))
        self.assertFalse(probe_spec.valid_sample(make_sample(out_tokens=255)))
        self.assertFalse(probe_spec.valid_sample(make_sample(status=0)))
        self.assertFalse(probe_spec.valid_sample(make_sample(decode=None)))

    def test_too_few_valid_samples_marks_error(self):
        result = probe_spec.aggregate_samples([
            make_sample(decode=100.0),
            make_sample(decode=120.0, out_tokens=64),
        ])
        self.assertEqual(result["status"], 0)
        self.assertEqual(result["samples_valid"], 1)
        self.assertEqual(result["decode_tps"], 100.0)
        self.assertIn("only 1/3 valid samples", result["error"])

    def test_retries_are_not_counted_as_valid(self):
        samples = [
            make_sample(decode=100.0, out_tokens=64),
            make_sample(decode=110.0),
            make_sample(decode=120.0),
            make_sample(decode=130.0),
        ]
        result = probe_spec.aggregate_samples(samples)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["samples_valid"], 3)
        self.assertEqual(result["decode_tps"], 120.0)


if __name__ == "__main__":
    unittest.main()
