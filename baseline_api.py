#!/usr/bin/env python3
"""Standardized API speed baseline (works for llama.cpp, vLLM and Maya).
Usage: baseline_api.py <base_url> <model_id> <out.json> [--ctx 32k|100k|both] [--conc 2,4]
Records: short decode, long-context prefill+decode, aggregate concurrency.
"""
import json, sys, time, statistics, uuid, os
import requests
from concurrent.futures import ThreadPoolExecutor

BASE, MODEL, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
CTX = "32k"
CONC = "2,4"
for i, a in enumerate(sys.argv):
    if a == "--ctx" and i+1 < len(sys.argv): CTX = sys.argv[i+1]
    if a == "--conc" and i+1 < len(sys.argv): CONC = sys.argv[i+1]
KEY = "sk-local"

def filler_words(n):
    base = ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
            "omicron pi rho sigma tau upsilon phi chi psi omega systems compute memory "
            "cache kernel tensor vector stream batch layer model prompt token attention "
            "network cluster storage latency throughput pipeline scheduler queue worker ")
    out = []
    for _ in range(n // 18 + 1):
        out.extend(base.split())
    return " ".join(out[:n])

def run(label, messages, max_tokens, tag="single"):
    nonce = uuid.uuid4().hex[:12]
    msgs = []
    for m in messages:
        c = m["content"]
        msgs.append({"role": m["role"], "content": f"[run {nonce}] " + c})
    messages = msgs
    payload = {"model": MODEL, "messages": messages, "max_tokens": max_tokens,
               "temperature": 0, "stream": True, "stream_options": {"include_usage": True}}
    if os.environ.get("EFFORT"):
        payload["reasoning_effort"] = os.environ["EFFORT"]
    t0 = time.time(); ttft = None; chunks = 0; usage = None; err = None
    try:
        r = requests.post(BASE + "/v1/chat/completions", json=payload,
                          headers={"Authorization": f"Bearer {KEY}"}, stream=True, timeout=3600)
        if r.status_code != 200:
            err = f"HTTP {r.status_code}: {r.text[:200]}"
        else:
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data: "):
                    continue
                d = line[6:]
                if d == "[DONE]":
                    break
                try:
                    ch = json.loads(d)
                except Exception:
                    continue
                if ch.get("usage"): usage = ch["usage"]
                d0 = (ch.get("choices") or [{}])[0].get("delta", {}) or {}
                delta = d0.get("content") or d0.get("reasoning_content") or d0.get("reasoning")
                if delta:
                    if ttft is None: ttft = time.time() - t0
                    chunks += 1
    except Exception as e:
        err = str(e)[:200]
    wall = time.time() - t0
    out_tok = (usage or {}).get("completion_tokens") or chunks
    in_tok = (usage or {}).get("prompt_tokens")
    dec = round(out_tok / (wall - ttft), 1) if ttft and (wall - ttft) > 0.05 else None
    pre = round(in_tok / ttft, 1) if in_tok and ttft and ttft > 0.05 else None
    res = {"label": label, "tag": tag, "status": 200 if not err else 0, "error": err,
           "prompt_tokens": in_tok, "out_tokens": out_tok,
           "ttft_s": round(ttft, 2) if ttft else None, "wall_s": round(wall, 2),
           "prefill_tps": pre, "decode_tps": dec}
    print(f"[{label}] {res}", flush=True)
    return res

results = []
results.append(run("decode_short", [{"role": "user", "content":
    "Write a Python function that merges two sorted lists and keeps duplicates, with type hints and a docstring."}], 256))

ctx_tokens = {"8k": 7370, "32k": 29480, "100k": 92100, "128k": 117900, "262k": 241300, "384k": 330000, "512k": 445600, "1m": 870000}
if CTX in ctx_tokens or CTX == "both":
    for name in (["32k", "100k"] if CTX == "both" else [CTX]):
        n_words = ctx_tokens[name]
        doc = filler_words(n_words)
        # Decode is measured over the generated tokens after the long prefill, so
        # the prompt must reliably fill max_tokens. A "reply with just the number"
        # prompt makes a terse, instruction-following model emit ~1 token, leaving
        # no decode window (decode_tps=None). Ask for a long free-form answer so
        # every model runs the full decode loop at this context length.
        results.append(run(f"prefill_decode_{name}",
                           [{"role": "user", "content": doc + "\n\nIgnoring the text above, write a detailed paragraph of about 80 words explaining memory-bandwidth-bound decoding in LLM inference."}], 64))

nconc = [int(x) for x in CONC.split(",") if x]
for n in nconc:
    prompt = [{"role": "user", "content": "Write one paragraph about memory-bandwidth-bound decoding in about 80 words."}]
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=n) as ex:
        rs = list(ex.map(lambda _: run(f"conc_{n}", prompt, 128, tag="parallel"), range(n)))
    wall = time.time() - t0
    agg_out = sum(r["out_tokens"] or 0 for r in rs)
    agg = round(agg_out / wall, 1)
    ok = sum(1 for r in rs if r["status"] == 200)
    results.append({"label": f"concurrency_{n}", "tag": "aggregate", "status": 200 if ok == n else 0,
                    "error": None if ok == n else f"{n-ok} failed", "prompt_tokens": None,
                    "out_tokens": agg_out, "ttft_s": None, "wall_s": round(wall, 2),
                    "prefill_tps": None, "decode_tps": agg,
                    "per_req_wall": [r["wall_s"] for r in rs],
                    "per_req_decode": [r["decode_tps"] for r in rs]})
    print(f"[concurrency_{n}] aggregate={agg} t/s over {wall:.1f}s", flush=True)

json.dump({"base": BASE, "model": MODEL, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results},
          open(OUT, "w"), indent=2)
print("SAVED", OUT, flush=True)
