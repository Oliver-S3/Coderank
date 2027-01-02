#!/usr/bin/env python3
"""Frozen spec for the v3 decode-speed probe.

The prompt/context is a committed snapshot (assets/perf/v3_prompt.txt), not
read from the live codebase, so model speed stays comparable over time.
Bump PROBE_VERSION whenever this fixture, the token budget, or the sampling
policy changes.
"""
from __future__ import annotations

import statistics
from pathlib import Path

PROBE_VERSION = "v3"
PROMPT_PATH = Path(__file__).resolve().parent / "assets" / "perf" / "v3_prompt.txt"
MAX_TOKENS = 512
MIN_OUT_TOKENS = 256
SAMPLES = 3
MAX_ATTEMPTS = 6


def load_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def valid_sample(sample: dict) -> bool:
    """A usable v3 sample produced a real decode window and enough tokens."""
    return (
        sample.get("status") == 200
        and (sample.get("out_tokens") or 0) >= MIN_OUT_TOKENS
        and sample.get("decode_tps") is not None
    )


def aggregate_samples(samples: list[dict]) -> dict:
    """Median v3 result for the ``prefill_decode_32k`` label."""
    valid = [sample for sample in samples if valid_sample(sample)]

    def med(key, places=1):
        values = [sample[key] for sample in valid
                  if sample.get(key) is not None]
        if not values:
            return None
        return round(statistics.median(values), places)

    ok = len(valid) >= SAMPLES
    return {
        "label": "prefill_decode_32k",
        "tag": "median",
        "status": 200 if ok else 0,
        "error": (None if ok else
                  f"only {len(valid)}/{SAMPLES} valid samples "
                  f"(need out_tokens >= {MIN_OUT_TOKENS})"),
        "prompt_tokens": med("prompt_tokens", 0),
        "out_tokens": med("out_tokens", 0),
        "ttft_s": med("ttft_s", 2),
        "wall_s": med("wall_s", 2),
        "prefill_tps": med("prefill_tps", 1),
        "decode_tps": med("decode_tps", 1),
        "reasoning_tokens": med("reasoning_tokens", 0),
        "content_tokens": med("content_tokens", 0),
        "samples_valid": len(valid),
        "min_out_tokens": MIN_OUT_TOKENS,
        "samples": samples,
        "probe_version": PROBE_VERSION,
    }
