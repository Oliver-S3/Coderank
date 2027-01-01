#!/usr/bin/env python3
"""Tiny status/score API for the Coderank loader card and UI (port 8503).

Progress is journal-based (benchlocal --incremental) with a time-estimate
fallback only while a run hasn't produced its first scenario yet.
"""
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import coderank_data as cd

ROOT = Path(__file__).resolve().parent
RECORDS = ROOT / "records"
STATE = ROOT / "state.json"
PORT = int(os.environ.get("CODERANK_STATUS_PORT", "8503"))
ESTIMATES = {
    "quick": 900, "medium": 1800, "full": 3300, "reasoning": 3600,
    "coding-agent": 11700, "coding-quick": 1700, "perf": 150,
    "pack:toolcall-15": 120, "pack:instructfollow-15": 240,
    "pack:structoutput-15": 300, "pack:dataextract-15": 300,
    "pack:reasonmath-15": 600, "pack:humaneval-plus-30": 600,
    "pack:lcb-v6-30": 900, "pack:aider-polyglot-30": 1500,
    "pack:bugfind-15": 900, "pack:cli-40": 600, "pack:hermesagent-20": 1200,
    "pack:recon-app-11": 5500,
}


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:          # os.kill(0, 0) pings the process group, not a pid
        return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def load_records():
    return cd.load_records(RECORDS)


def summarize(record):
    packs = []
    for name, rate in cd.bench_scores(record.get("bench")).items():
        packs.append({"pack": name, "rate": rate})
    rates = [p["rate"] for p in packs if p["rate"] is not None]
    perf = cd.perf_metrics(record.get("perf"))
    return {
        "model": record.get("model"),
        "ts": record.get("ts"),
        "suite": cd.suite_of(record),
        "thinking": cd.thinking_of(record),
        "reasoning_effort": record.get("reasoning_effort"),
        "packs": packs,
        "partial_packs": cd.partial_packs(record),
        "budget_limited_packs": cd.budget_limited_packs(record),
        "avg": (sum(rates) / len(rates)) if rates else None,
        "decode_tps": perf.get("decode@prefill_decode_32k"),
        "prefill_tps": perf.get("prefill@prefill_decode_32k"),
        "ttft_s": perf.get("ttft@prefill_decode_32k"),
    }


def _started_epoch(started: str | None) -> float | None:
    try:
        return time.mktime(time.strptime(started or "", "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None


def _journal_for_state(state: dict) -> Path | None:
    path = state.get("journal")
    if path and os.path.isfile(path):
        return Path(path)
    started = _started_epoch(state.get("started"))
    min_mtime = (started - 10) if started is not None else None
    return cd.find_journal(RECORDS, model=state.get("model"), min_mtime=min_mtime)


def current_from_state(state: dict) -> dict | None:
    started_epoch = _started_epoch(state.get("started"))
    elapsed = (round(time.time() - started_epoch)
               if started_epoch is not None else None)
    # A speed-only probe (suite "perf") has no journal: it is a single
    # baseline_api.py process. Show a time-estimate card while it runs.
    if state.get("suite") == "perf":
        expected = ESTIMATES.get("perf", 180)
        frac = (min(max(elapsed / expected, 0.02), 0.97)
                if elapsed is not None else None)
        return {
            "model": state.get("model"),
            "suite": "perf",
            "mode": "perf",
            "started": state.get("started"),
            "elapsed_s": elapsed,
            "expected_s": expected,
            "timed": frac is not None,
            "progress": round(frac, 4) if frac is not None else None,
            "packs_total": None,
            "packs_done": None,
            "current_pack": None,
            "scenario_index": None,
            "scenario_total": None,
            "scenarios_done": 0,
            "partial_passed": None,
            "partial_total": None,
            "pack_ids": [],
        }
    journal = _journal_for_state(state)
    if journal is None:
        return None
    summary = cd.journal_summary(journal)
    suite = state.get("suite") or ""
    if suite in ("", "?", "resumed", "custom"):
        inferred = cd.suite_from_pack_ids(summary["pack_ids"]) if summary else ""
        if inferred and inferred != "custom":
            suite = inferred
    if not suite:
        suite = "?"
    expected = ESTIMATES.get(suite, 1800)
    elapsed = None
    started_epoch = _started_epoch(state.get("started"))
    if started_epoch is not None:
        elapsed = round(time.time() - started_epoch)

    progress = cd.run_progress(summary, state.get("log")) if summary else None
    pack_total = state.get("pack_total")
    pack_index = state.get("pack_index")

    # Bundles run one pack at a time; state.json carries the current pack index,
    # and the journal/log only describe that pack.
    if progress is not None and pack_total and pack_index:
        scenario_i = progress.get("scenario_index") or 0
        scenario_n = progress.get("scenario_total") or 0
        fraction = min(scenario_i / scenario_n, 1.0) if scenario_n else 0.0
        value = min(max((int(pack_index) - 1 + fraction) / int(pack_total), 0.02), 0.97)
        progress = {
            **progress,
            "progress": round(value, 4),
            "packs_total": int(pack_total),
            "packs_done": int(pack_index) - 1,
            "current_pack": state.get("pack") or progress.get("current_pack"),
        }

    if progress is None:
        if pack_total and pack_index:
            value = min(max((int(pack_index) - 1) / int(pack_total), 0.02), 0.97)
            progress = {
                "progress": round(value, 4),
                "packs_total": int(pack_total),
                "packs_done": int(pack_index) - 1,
                "current_pack": state.get("pack"),
                "scenario_index": None,
                "scenario_total": None,
                "scenarios_done": 0,
                "partial_passed": None,
                "partial_total": None,
                "pack_ids": [],
            }
        else:
            frac = min(max((elapsed or 0) / expected, 0.02), 0.97) if elapsed else None
            progress = {
                "progress": round(frac, 4) if frac is not None else None,
                "packs_total": cd.SUITE_PACK_COUNTS.get(suite),
                "packs_done": 0,
                "current_pack": None,
                "scenario_index": None,
                "scenario_total": None,
                "scenarios_done": 0,
                "partial_passed": None,
                "partial_total": None,
                "pack_ids": cd.PACK_SETS.get(suite, []),
            }

    return {
        "model": state.get("model") or (summary or {}).get("model"),
        "suite": suite,
        "mode": suite,
        "started": state.get("started"),
        "elapsed_s": elapsed,
        "expected_s": expected,
        "timed": progress.get("progress") is not None
        and (progress.get("scenarios_done") or 0) == 0,
        **progress,
    }


def _journal_recent(state: dict, max_age: float = 120.0) -> bool:
    """Fallback liveness: a journal/log still being written means running.

    Guards against a bogus pid (stale state, pid-namespace differences) while
    still reporting a crashed run as stopped once its files go quiet.
    """
    journal = _journal_for_state(state)
    if journal is None:
        return False
    now = time.time()
    try:
        if now - journal.stat().st_mtime > max_age:
            return False
        log_path = state.get("log")
        if log_path and os.path.isfile(log_path):
            if now - os.stat(log_path).st_mtime > max_age:
                return False
    except OSError:
        return False
    return True


# The records-derived summary only changes when a run writes a merged record,
# but /status is polled continuously. Re-parsing every record per request cost
# ~1s (the merged records embed their full bench JSON), so cache that block and
# recompute only when the record files actually change. The live parts of the
# response (running/current/interrupted) still read fresh state each poll.
_records_cache: dict = {"sig": None, "data": None}


def _records_signature() -> tuple:
    files = [p for p in RECORDS.glob("*.json") if cd._is_record_file(p.name)]
    return (len(files), max((p.stat().st_mtime_ns for p in files), default=0))


def records_summary() -> dict:
    sig = _records_signature()
    if _records_cache["sig"] == sig and _records_cache["data"] is not None:
        return _records_cache["data"]
    records = load_records()
    scored = [r for r in records if cd.is_scored(r)]
    perf_only = [r for r in records if cd.is_perf_only(r)]
    bench_records = [r for r in records if not cd.is_perf_only(r)]
    data = {
        "last": summarize(scored[-1]) if scored else None,
        "last_perf": summarize(perf_only[-1]) if perf_only else None,
        "runs": len(scored),
        "perf_runs": len(perf_only),
        "failed_runs": len(bench_records) - len(scored),
        "partial_runs": sum(1 for r in scored if cd.partial_packs(r)),
        "budget_limited_runs": sum(1 for r in scored if cd.budget_limited_packs(r)),
    }
    _records_cache["sig"] = sig
    _records_cache["data"] = data
    return data


def status() -> dict:
    state = load_state()
    pid_ok = bool(state.get("pid")) and pid_alive(state["pid"])
    running = pid_ok or _journal_recent(state)
    current = current_from_state(state) if running else None
    summary = records_summary()
    journals = cd.journals(RECORDS)
    if running and state.get("journal"):
        active = Path(state["journal"]).name
        journals = [path for path in journals if path.name != active]
    return {
        "app": "coderank",
        "running": running,
        "current": current,
        **summary,
        "interrupted": len(journals),
    }


def record_path(name: str) -> Path | None:
    """Resolve a record filename inside records/, rejecting traversal."""
    if not name.endswith(".json") or "/" in name or "\\" in name:
        return None
    path = (RECORDS / name).resolve()
    if path.parent != RECORDS.resolve() or not path.is_file():
        return None
    return path


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, path: Path):
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/status"):
            self._send(status())
        elif self.path.startswith("/health"):
            self._send({"status": "ok"})
        elif self.path.startswith("/record/"):
            name = self.path[len("/record/"):].split("?", 1)[0]
            path = record_path(name)
            if path is None:
                self._send({"error": "not found"}, 404)
            else:
                self._send_file(path)
        else:
            self._send({"error": "not found"}, 404)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
