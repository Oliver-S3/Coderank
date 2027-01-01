#!/usr/bin/env python3
"""Resolve each Coderank model id to the real checkpoint + quantization.

Coderank ids are LiteLLM *aliases* (`qwen38-flash-4x3090`), which say nothing
about what is actually being served. Three sources, in trust order:

1. **manual** entries in `model_meta.json` — facts you typed in. A probe never
   overwrites a field you set by hand (`"manual": true`).
2. the **LiteLLM router config** (`~/litellm/router-config.yaml`) — maps the
   alias to the served model name and the endpoint it lives on.
3. a **live probe** of the serving engine:
   * ollama      `GET /api/tags`   → parameter_size, quantization_level
   * llama.cpp   `GET /props`      → general.name, general.file_type (quant)
   * other       `GET /models`     → served id, context length, engine tag

Offline hosts keep their last-known values, so the dashboard never loses an
identity just because a box is powered down.

Usage:
    tools/model_meta.py                 # probe + write model_meta.json
    tools/model_meta.py --print         # probe + print, do not write
    tools/model_meta.py set <id> --checkpoint X --params 27B --quant Q4_K_M
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import socket

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

META_PATH = ROOT / "model_meta.json"
ROUTER_PATH = Path.home() / "litellm" / "router-config.yaml"
TIMEOUT = 3.5

# ggml file_type ids -> quant label (llama.cpp gguf.h GGUF_TYPE_ORDER list)
FILE_TYPE = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q5_0", 8: "Q5_1",
    9: "Q8_0", 10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L",
    14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K",
    19: "Q2_K_XL", 20: "Q3_K_XL", 21: "Q4_K_XL", 22: "Q5_K_XL", 23: "Q6_K_XL",
    24: "Q8_K_XL", 28: "IQ2_XXS", 29: "IQ2_XS", 30: "Q2_K_XS", 31: "IQ1_S",
    32: "IQ1_M", 33: "BF16",
}

# vLLM serves a model from a directory whose basename is often a generic word
# (`/data/model`, `/srv/serve`). Appending that as a "(tail)" checkpoint hint is
# pure noise, so only surface a root tail that looks like a real model name.
_GENERIC_ROOT = {
    "model", "models", "serve", "served", "serving", "app", "data", "dir",
    "checkpoint", "checkpoints", "hf", "huggingface", "vllm", "llm", "run",
    "default", "latest", "current", "output", "out",
}


def _quant_from_item(item: dict):
    """Best-effort quantization label from an OpenAI /models entry.

    vLLM usually omits this, but some builds expose it directly or nested in
    the model config; read it opportunistically and return None otherwise.
    """
    direct = item.get("quantization") or item.get("quant")
    if direct and str(direct).lower() not in ("none", "null", ""):
        return str(direct)
    cfg = item.get("hf_config") or item.get("model_config") or {}
    if isinstance(cfg, dict):
        qcfg = cfg.get("quantization_config") or {}
        if isinstance(qcfg, dict):
            method = qcfg.get("quant_method") or qcfg.get("quantization")
            bits = qcfg.get("bits")
            if method:
                return f"{method}{bits}" if bits else str(method)
    return None


def _root_hint(source_root: str, served: str) -> str | None:
    """A meaningful short checkpoint dir name, or None if it is generic."""
    if not source_root:
        return None
    tail = source_root.rstrip("/").rsplit("/", 1)[-1]
    if not tail or tail.lower() in _GENERIC_ROOT:
        return None
    if served and tail.lower() == served.lower():
        return None
    return tail


# ------------------------------------------------------------------ sources

def router_entries(path: Path = ROUTER_PATH) -> dict[str, dict]:
    """alias -> {served, api_base} from the LiteLLM router config.

    Parsed line-wise on purpose: the file is flat, and the Coderank venv has
    no PyYAML. Only `model_list` is read.
    """
    entries: dict[str, dict] = {}
    if not path.exists():
        return entries
    alias = None
    in_list = False
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if stripped == "model_list:":
            in_list = True
            continue
        if not in_list:
            continue
        if line and not line.startswith((" ", "-", "#")):  # left margin: done
            break
        if stripped.startswith("- model_name:"):
            alias = stripped.split(":", 1)[1].strip().strip("'\"")
            entries.setdefault(alias, {})
            continue
        if alias is None:
            continue
        if stripped.startswith("model:"):
            value = stripped.split(":", 1)[1].strip().strip("'\"")
            entries[alias].setdefault("served", value.split("/", 1)[-1])
        elif stripped.startswith("api_base:"):
            value = stripped.split(":", 1)[1].strip().strip("'\"")
            entries[alias].setdefault("api_base", value)
    return entries


def _root(api_base: str) -> str:
    parsed = urlparse(api_base)
    return f"{parsed.scheme}://{parsed.netloc}"


def _probe_ollama(api_base: str, served: str) -> dict:
    root = _root(api_base)
    tags = requests.get(root + "/api/tags", timeout=TIMEOUT).json()
    wanted = served.lower()
    for model in tags.get("models", []):
        name = model.get("name", "")
        if name.lower() != wanted and name.split(":")[0].lower() != wanted:
            continue
        details = model.get("details") or {}
        return {
            "engine": "ollama",
            "checkpoint": details.get("parent_model") or name,
            "params": details.get("parameter_size"),
            "quant": details.get("quantization_level"),
            "ctx": model.get("context_length")
            or (model.get("details") or {}).get("context_length"),
            "size_gb": round(model.get("size", 0) / 1e9, 1) or None,
            "source": "ollama /api/tags",
        }
    return {}


def _probe_llama(api_base: str, served: str) -> dict:
    body = requests.get(_root(api_base) + "/props", timeout=TIMEOUT).json()
    props = body.get("properties")
    if not isinstance(props, dict):
        return {}
    quant = props.get("general.file_type")
    return {
        "engine": "llama.cpp",
        "checkpoint": props.get("general.name") or served,
        "params": props.get("general.size_label"),
        "quant": FILE_TYPE.get(quant, str(quant)) if quant is not None else None,
        "ctx": props.get("n_ctx") or props.get("n_ctx_train"),
        "source": "llama.cpp /props",
    }


def _probe_openai(api_base: str, served: str) -> dict:
    """OpenAI-compatible /models: vLLM also reports the checkpoint root dir."""
    root = _root(api_base)
    paths = [api_base.rstrip("/") + "/models"]
    if "/v1" not in api_base:
        paths.append(root + "/v1/models")
    paths.append(root + "/models")
    for url in paths:
        try:
            body = requests.get(url, timeout=TIMEOUT).json()
        except Exception:
            continue
        for item in body.get("data", []) if isinstance(body, dict) else []:
            if served and item.get("id", "").lower() != served.lower():
                continue
            checkpoint = item.get("id")
            hint = _root_hint(item.get("root"), served)
            if hint:                             # /models/qwen38fn -> qwen38fn
                checkpoint = f"{checkpoint} ({hint})" if checkpoint else hint
            return {
                "engine": item.get("owned_by") or "openai-compatible",
                "checkpoint": checkpoint,
                "quant": _quant_from_item(item),
                "ctx": item.get("context_length") or item.get("max_model_len"),
                "source": url.replace(root, ""),
            }
        if isinstance(body, dict) and body.get("data"):
            item = body["data"][0]              # only one model served anyway
            checkpoint = item.get("id")
            hint = _root_hint(item.get("root"), served)
            if hint:
                checkpoint = f"{checkpoint} ({hint})" if checkpoint else hint
            return {
                "engine": item.get("owned_by") or "openai-compatible",
                "checkpoint": checkpoint,
                "quant": _quant_from_item(item),
                "ctx": item.get("context_length") or item.get("max_model_len"),
                "source": url.replace(root, ""),
            }
    return {}


def probe(api_base: str, served: str) -> dict:
    root = _root(api_base)
    port = urlparse(root).port
    attempts = ([_probe_ollama] if port == 11434
                else [_probe_openai, _probe_llama, _probe_ollama])
    for probe_fn in attempts:
        try:
            found = probe_fn(api_base, served)
        except Exception:      # offline, wrong engine, bad json
            continue
        if found:
            found["host"] = urlparse(root).hostname or ""
            return found
    return {}


# ------------------------------------------------------------------ storage

def load_meta(path: Path = META_PATH) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {"updated": None, "models": {}}


def save_meta(meta: dict, path: Path = META_PATH) -> None:
    meta["updated"] = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def refresh(models: list[str] | None = None,
            router_path: Path = ROUTER_PATH,
            meta_path: Path = META_PATH,
            write: bool = True) -> dict:
    """Probe every router alias we can see; keep manual + last-known fields."""
    meta = load_meta(meta_path)
    known = meta.setdefault("models", {})
    aliases = router_entries(router_path)
    wanted = sorted(set(aliases) | set(models or []))

    targets = []
    for alias in wanted:
        entry = known.setdefault(alias, {})
        entry.setdefault("served", aliases.get(alias, {}).get("served"))
        entry.setdefault("api_base", aliases.get(alias, {}).get("api_base"))
        if entry.get("manual"):
            continue
        if entry.get("api_base"):
            targets.append((alias, entry))

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(
            lambda pair: probe(pair[1]["api_base"],
                               pair[1].get("served") or ""), targets))

    for (alias, entry), found in zip(targets, results):
        if not found:
            continue                      # offline: keep last-known values
        for key in ("engine", "checkpoint", "params", "quant", "ctx",
                    "size_gb", "source"):
            if found.get(key) is not None:
                entry[key] = found[key]
        entry["probed"] = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    if write:
        save_meta(meta, meta_path)
    return meta


# ------------------------------------------------------------------ machine / archive

def _reverse_dns(ip: str) -> str | None:
    """Hostname for an IP via reverse DNS, or None (cached: DNS is slow)."""
    try:
        return socket.gethostbyaddr(ip)[0]
    except Exception:
        return None


def machine_for(alias: str, meta: dict | None = None,
                resolver=None) -> str:
    """The machine an alias is served from, as a stable grouping label.

    Priority: a hand-set ``machine`` in model_meta.json (e.g. when DNS lies),
    then the reverse-DNS hostname of the LiteLLM ``api_base`` host, then the
    bare IP/hostname. The label is ``hostname (ip)`` when both exist and
    differ, so the group is recognisable either way. Models with no known
    endpoint group as ``unknown`` instead of crashing the UI.
    """
    entry = (meta or load_meta()).get("models", {}).get(alias) or {}
    if entry.get("machine"):
        return str(entry["machine"])
    host = ""
    api_base = entry.get("api_base") or ""
    if api_base:
        host = urlparse(api_base).hostname or ""
    if not host:
        return str(entry.get("host") or "unknown")
    resolve = resolver or _reverse_dns
    hostname = resolve(host) if _is_ip(host) else None
    if hostname and hostname != host:
        return f"{hostname} ({host})"
    return hostname or host


def _is_ip(host: str) -> bool:
    import ipaddress
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_archived(alias: str, meta: dict | None = None) -> bool:
    """Archived models stay in the records (History / Run detail) but drop
    out of every current ranking and the dashboard PNG by default."""
    entry = (meta or load_meta()).get("models", {}).get(alias) or {}
    return bool(entry.get("archived"))


def archived_models(meta: dict | None = None) -> list[str]:
    return sorted(alias for alias, entry in
                  ((meta or load_meta()).get("models", {}) or {}).items()
                  if entry.get("archived"))


# ------------------------------------------------------------------ display

_HARDWARE = re.compile(
    r"(4x3090|2x3090|8x3090|4x4090|2xv100|4xv100|v100|4090|3090|tp2|tp4|"
    r"1104|1214|1230|q[0-9]|latest|flash|mini)$")


def _norm(text: str) -> str:
    """lowercase, drop punctuation and trailing hardware/deployment tokens."""
    out = re.sub(r"[^a-z0-9]", "", (text or "").lower())
    while True:
        trimmed = _HARDWARE.sub("", out)
        if trimmed == out:
            return out
        out = trimmed


def identity(alias: str, meta: dict | None = None,
             brief: bool = False) -> str:
    """One-line 'what is actually running' label, empty when unknown.

    brief=True drops the checkpoint name when it only repeats the alias
    (`glm-5.3-flash-4x3090` -> `glm-5.3-flash`), keeping quant/params, so a
    chart label never prints the same words twice.
    """
    entry = (meta or load_meta()).get("models", {}).get(alias) or {}
    checkpoint = entry.get("checkpoint") or entry.get("served")
    # Drop a generic parenthetical left by an older probe (`X (model)`), so a
    # stale stored value never renders as a meaningless label.
    if checkpoint:
        paren = re.search(r"\s*\(([^)]*)\)\s*$", checkpoint)
        if paren and paren.group(1).strip().lower() in _GENERIC_ROOT:
            checkpoint = checkpoint[:paren.start()].strip()
    if brief and checkpoint:
        root = re.sub(r"\s*\(([^)]*)\)\s*$", "", checkpoint)
        tail = checkpoint[len(root):].strip(" ()")
        same = _norm(root) == _norm(alias) or bool(
            tail and _norm(tail) == _norm(alias))
        if same:                      # name only repeats the alias
            checkpoint = tail if tail and _norm(tail) != _norm(alias) else None
    parts = [checkpoint]
    if entry.get("params") and entry["params"] not in (checkpoint or ""):
        parts.append(entry["params"])
    if entry.get("quant"):
        parts.append(entry["quant"])
    label = " · ".join(p for p in parts if p)
    return re.sub(r"\s+", " ", label).strip(" ·")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--print", dest="do_print", action="store_true",
                        help="print the table instead of writing the file")
    parser.add_argument("--router", default=str(ROUTER_PATH))
    sub = parser.add_subparsers(dest="cmd")
    setp = sub.add_parser("set", help="record a manual fact for one model id")
    setp.add_argument("model")
    setp.add_argument("--checkpoint")
    setp.add_argument("--params")
    setp.add_argument("--quant")
    setp.add_argument("--note")
    setp.add_argument("--machine", help="override the reverse-DNS machine label")
    setp.add_argument("--archive", action="store_true",
                      help="retire from current rankings (records kept)")
    setp.add_argument("--unarchive", action="store_true")
    args = parser.parse_args()

    if args.cmd == "set":
        meta = load_meta()
        entry = meta["models"].setdefault(args.model, {})
        for key in ("checkpoint", "params", "quant", "note", "machine"):
            value = getattr(args, key)
            if value:
                entry[key] = value
        if any(getattr(args, k) for k in ("checkpoint", "params", "quant", "note", "machine")):
            entry["manual"] = True
        if args.archive:
            entry["archived"] = True
            entry["archived_at"] = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        if args.unarchive:
            entry.pop("archived", None)
            entry.pop("archived_at", None)
        save_meta(meta)
        print(f"{args.model}: {identity(args.model, meta)}"
              f"  machine={machine_for(args.model, meta)}"
              f"  archived={is_archived(args.model, meta)}")
        return 0

    meta = refresh(write=not args.do_print,
                   router_path=Path(args.router))
    width = max((len(m) for m in meta["models"]), default=10)
    for alias in sorted(meta["models"]):
        entry = meta["models"][alias]
        flag = "manual" if entry.get("manual") else (
            "probed" if entry.get("probed") else "offline")
        print(f"{alias:<{width}}  [{flag:>7}]  {identity(alias, meta) or '—'}"
              f"  {entry.get('host', '')}")
    if not args.do_print:
        print(f"\nwrote {META_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
