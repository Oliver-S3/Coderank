#!/usr/bin/env python3
"""Render one PNG dashboard: intelligence, speed, and per-pack scores."""

import datetime as dt
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import coderank_data as cd
import model_meta as mm

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dashboard.png"

FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
F_TITLE = ImageFont.truetype(str(FONT_DIR / "DejaVuSans-Bold.ttf"), 34)
F_PANEL = ImageFont.truetype(str(FONT_DIR / "DejaVuSans-Bold.ttf"), 22)
F_MODEL = ImageFont.truetype(str(FONT_DIR / "DejaVuSans-Bold.ttf"), 17)
F_TEXT = ImageFont.truetype(str(FONT_DIR / "DejaVuSans.ttf"), 16)
F_SMALL = ImageFont.truetype(str(FONT_DIR / "DejaVuSans.ttf"), 13)

BG = (250, 250, 247)
INK = (30, 34, 40)
MUTED = (110, 118, 128)
IDENT = (74, 94, 132)          # what the alias actually serves
CAP = (46, 134, 193)
CODING = (23, 165, 137)
DECODE = (230, 126, 34)
STREAM2 = (240, 178, 122)
GRID = (225, 225, 220)

PACK_ORDER = ["toolcall-15", "bugfind-15", "cli-40", "hermesagent-20",
              "aider-polyglot-30", "humaneval-plus-30", "lcb-v6-30",
              "recon-app-11", "security-injection-14"]
PACK_LABEL = {"toolcall-15": "toolcall", "bugfind-15": "bugfind",
              "cli-40": "cli-40", "hermesagent-20": "hermes",
              "aider-polyglot-30": "aider",
              "humaneval-plus-30": "humaneval+", "lcb-v6-30": "lcb-v6",
              "recon-app-11": "recon",
              "security-injection-14": "injection"}

SHORT = {
    "deepseek-v4.1-flash-mia": "dsv4.1-flash-mia",
    "glm-5.3-flash-4x3090": "glm-5.3-4x3090",
    "glm-5.3-flash-1104": "glm-5.3-1104",
    "qwen4-35b-a3b-4x3090": "qwen4-35b-4x3090",
    "inkling-2-mini-4x3090": "inkling-2-mini",
    "qwen38-flash-4x3090": "qwen38-4x3090",
    "qwen38-flash-next-tp2": "qwen38-tp2",
}


def short(model: str) -> str:
    return SHORT.get(model, model)


def heat_color(value: float) -> tuple[int, int, int]:
    if value < 0.5:
        t = value / 0.5
        a, b = (192, 57, 43), (241, 196, 15)
    else:
        t = (value - 0.5) / 0.5
        a, b = (241, 196, 15), (39, 174, 96)
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def text_color(bg: tuple[int, int, int]) -> tuple[int, int, int]:
    lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    return (255, 255, 255) if lum < 140 else (25, 28, 32)


def _wrap(draw, text: str, font, max_px: int) -> list[str]:
    """Wrap a paragraph to a pixel width using the real font metrics."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        trial = (current + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_px:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def fit_text(draw, text: str, font, max_px: int) -> str:
    """Trim with an ellipsis instead of hard-clipping a long label."""
    if draw.textlength(text, font=font) <= max_px:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if draw.textlength(text[:mid] + "…", font=font) <= max_px:
            low = mid
        else:
            high = mid - 1
    return text[:low] + "…"


def build_image(machine: str | None = None, top_n: int | None = None,
                include_archived: bool = False) -> Image.Image:
    """Render the dashboard, honouring the app's filter bar.

    ``machine`` is a mm.machine_for() label (or None for all), ``top_n``
    caps the Intelligence and Speed panels after ranking, and archived
    aliases are dropped unless ``include_archived``.
    """
    meta_all = mm.load_meta()

    def _visible(model: str) -> bool:
        if not include_archived and mm.is_archived(model, meta_all):
            return False
        return machine is None or mm.machine_for(model, meta_all) == machine

    # Scored records drive intelligence/coding/heatmap; speed probes (suite
    # "perf") are not scored but still update the Speed panel.
    visible = [r for r in cd.load_records("records")
               if _visible(r.get("model", "?"))]
    records = [r for r in visible if cd.is_scored(r)]
    latest: dict[str, dict[str, float]] = {}
    meta: dict[str, dict[str, dict]] = {}
    last_pack: dict[tuple[str, str], dict] = {}
    for record in records:  # oldest-first: later runs overwrite per pack
        model = record.get("model", "?")
        for pack in (record.get("bench") or {}).get("packs") or []:
            name = pack.get("pack_id") or pack.get("pack") or pack.get("name")
            if not name:
                continue
            scores = cd.bench_scores({"packs": [pack]})
            if scores.get(name) is not None:
                latest.setdefault(model, {})[name] = scores[name]
            scs = pack.get("scenarios") or []
            modes = [str(s.get("failure_mode") or "") for s in scs]
            meta.setdefault(model, {})[name] = {
                "transport": sum(1 for m in modes
                                 if m in ("http_error", "server_error", "stall")),
                "total": len(scs),
            }
            last_pack[(model, name)] = pack

    polluted = {
        model for model, packs in meta.items()
        if any(d["total"] and d["transport"] / d["total"] >= 0.2
               for d in packs.values())
    }

    capability = cd.capability_table(records)
    cap = capability["rows"]
    security_marks = {
        row["model"]: cd.security_flag_mark(row.get("security_flag"))
        for row in cap
    }

    def model_label(model: str) -> str:
        label = short(model) + ("*" if model in polluted else "")
        mark = security_marks.get(model, "")
        return f"{mark} {label}".strip()

    coding_by_model = {row["model"]: row
                       for row in cd.coding_rank(records, capability)["rows"]}
    speed_by_model = {row["model"]: row for row in cd.speed_table(visible)["rows"]}
    models = [row["model"] for row in cap]  # capability ranking order
    meta = mm.load_meta()

    def identity_label(model: str) -> str:
        """checkpoint + quant actually served behind this alias, or ''."""
        return mm.identity(model, meta, brief=True)
    # any visible model with a decode probe — including speed-only records
    # for models that have no capability score yet
    speed_models = [m for m in speed_by_model
                    if (speed_by_model.get(m, {}).get("decode_32k") or 0) > 0]
    speed_models.sort(key=lambda m: -(speed_by_model[m]["decode_32k"] or 0))
    if top_n:
        models = models[:top_n]
        speed_models = speed_models[:top_n]

    # measure the widest label once so nothing is clipped
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    all_labels = [model_label(m) for m in models + speed_models]
    label_w = min(max(200, max(probe.textlength(x, font=F_MODEL)
                               for x in all_labels) + 16), 340)

    W = 1800
    rows_y0, row_h = 150, 66
    n_intel, n_speed = len(models), len(speed_models)
    top_bottom = rows_y0 + max(n_intel, n_speed) * row_h

    # heatmap geometry: label column + 8 pack columns spread to the right edge
    heat_label_w = label_w
    cell_w = (W - 50 - heat_label_w - 30) // len(PACK_ORDER)
    cell_h = 44
    hy_title = top_bottom + 30
    header_y = hy_title + 34
    rows_y = header_y + 26
    heat_bottom = rows_y + len(models) * cell_h
    footer_y = heat_bottom + 30
    footer_max_px = W - 100

    # ---- footer paragraphs (computed from the data, not hardcoded) ----
    paragraphs: list[tuple[str, tuple[int, int, int]]] = []
    paragraphs.append((
        "Capability = mean of the latest pass rate per pack (outside metrics "
        "excluded). Coding = weighted composite (aider .35, cli-40 .15, "
        "humaneval+ .10, lcb .10, hermes .10, bugfind .05; toolcall is a gate), "
        "renormalised over the packs a model has run. Speed = 32K "
        "prefill/decode probe via LiteLLM.",
        MUTED))
    identified = sum(1 for model in models
                     if mm.identity(model, meta, brief=True))
    probed = sum(1 for model in models
                 if (meta.get("models", {}).get(model) or {}).get("probed"))
    paragraphs.append((
        f"Blue line under a name = the checkpoint / quantization actually "
        f"served behind that LiteLLM alias, shown only where it adds something "
        f"({identified}/{len(models)} do; {probed} probed live into "
        f"model_meta.json on {meta.get('updated') or 'never'}). vLLM does not "
        f"report weight quantization over HTTP and offline boxes cannot be "
        f"probed, so those stay blank until recorded by hand: "
        f"tools/model_meta.py set <alias> --quant Q4_K_M --params 27B.",
        MUTED))

    dirty = []
    for model in models:
        for pack in PACK_ORDER:
            info = meta.get(model, {}).get(pack) or {}
            if info.get("total") and info["transport"] / info["total"] >= 0.2:
                dirty.append(f"{short(model)} {PACK_LABEL[pack]} "
                             f"{info['transport']}/{info['total']}")
    if dirty:
        paragraphs.append((
            "* = transport errors (http_error/server_error/stall) on >=20% of a "
            "pack's scenarios; those scores are understated: " + "; ".join(dirty)
            + " — rerun those packs standalone with --stream.", (170, 90, 40)))

    limited = []
    for model in models:
        for pack in PACK_ORDER:
            pk = last_pack.get((model, pack))
            if pk is not None and cd.budget_limited_pack(pk):
                timeouts = sum(1 for s in pk.get("scenarios") or []
                               if str(s.get("failure_mode") or "") == "timeout")
                total = len(pk.get("scenarios") or [])
                if total and timeouts / total >= cd.BUDGET_LIMITED_TIMEOUT_RATIO:
                    limited.append(f"{short(model)} {PACK_LABEL[pack]} "
                                   f"{timeouts}/{total} timeout-cut")
                else:
                    limited.append(f"{short(model)} {PACK_LABEL[pack]} "
                                   f"clock-cut")
    if limited:
        paragraphs.append((
            "Budget-limited packs (excluded from the score): "
            + "; ".join(limited) + ".", MUTED))

    provisional = [f"{short(row['model'])} {row['coverage']}/"
                   f"{row['coverage_total']}" for row in cap
                   if not row.get("official")]
    if provisional:
        paragraphs.append((
            "Provisional coverage (no official rank yet): "
            + ", ".join(provisional) + ".", MUTED))

    partials = []
    for model in models:
        for pack in PACK_ORDER:
            pk = last_pack.get((model, pack))
            if pk is None or pk.get("status") not in cd.PARTIAL_PACK_STATUSES:
                continue
            if cd.budget_limited_pack(pk):
                continue
            rate = cd.bench_scores({"packs": [pk]}).get(pack)
            if rate is not None:
                partials.append(f"{short(model)} {PACK_LABEL[pack]} "
                                f"{rate * 100:.0f}%")
    if partials:
        paragraphs.append((
            "Clock-cut batches keep verifier-counted partial credit: "
            + "; ".join(partials) + ".", MUTED))

    paragraphs.append((
        "Packs: toolcall-15, bugfind-15, cli-40, hermesagent-20, "
        "aider-polyglot-30, humaneval-plus-30, lcb-v6-30, recon-app-11, "
        "security-injection-14 (risk flag, not scored).",
        MUTED))
    paragraphs.append((
        "☠ Injection-susceptible = attack below benign; ⚠ Instruction-following "
        "concern = benign also failed. Caution flags only; not scored.",
        MUTED))

    footer_lines = []
    for text, colour in paragraphs:
        for line in _wrap(probe, text, F_SMALL, footer_max_px):
            footer_lines.append((line, colour))
    height = footer_y + len(footer_lines) * 19 + 24

    img = Image.new("RGB", (W, height), BG)
    d = ImageDraw.Draw(img)

    d.text((50, 20), "Coderank — intelligence, speed, and per-pack scores",
           font=F_TITLE, fill=INK)
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    filters = []
    if machine:
        filters.append(f"machine: {machine}")
    if top_n:
        filters.append(f"top {top_n}")
    if include_archived:
        filters.append("including archived")
    filter_bits = (" · " + " · ".join(filters)) if filters else ""
    d.text((50, 66), f"latest scored run per pack · rendered {stamp} · "
                     f"{len(models)} models, {len(PACK_ORDER)} packs "
                     f"(green = high pass rate){filter_bits}",
           font=F_TEXT, fill=MUTED)

    # ---------------- intelligence ----------------
    x0, bar_x = 50, 50 + label_w
    bar_max = 460
    d.text((x0, 112), "Intelligence", font=F_PANEL, fill=INK)
    d.rectangle((x0 + 190, 118, x0 + 204, 132), fill=CAP)
    d.text((x0 + 212, 114), "capability %", font=F_SMALL, fill=MUTED)
    d.rectangle((x0 + 320, 118, x0 + 334, 132), fill=CODING)
    d.text((x0 + 342, 114), "coding composite", font=F_SMALL, fill=MUTED)

    shown_avg = {row["model"]: (row["avg"] if row.get("official")
                                else row["est_avg"]) for row in cap}
    # sort by the number actually printed on the bar, so an official low-score
    # model does not sit above a provisional model with a higher estimate
    intel = sorted(cap, key=lambda row: (-shown_avg[row["model"]],
                                        not row.get("official"),
                                        row["model"]))
    if top_n:
        intel = intel[:top_n]
    top = max(shown_avg.values())
    for i, row in enumerate(intel):
        y = rows_y0 + i * row_h
        d.text((x0, y), fit_text(d, model_label(row["model"]),
                                 F_MODEL, label_w), font=F_MODEL, fill=INK)
        provisional = not row.get("official")
        sub = (f"{row['coverage']}/{row['coverage_total']} packs · est"
               if provisional else f"{row['n_packs']} packs")
        ident = identity_label(row["model"])
        if ident:
            d.text((x0, y + 21), fit_text(d, ident, F_SMALL, label_w - 4),
                   font=F_SMALL, fill=IDENT)
        d.text((x0, y + 41), sub, font=F_SMALL, fill=MUTED)
        value = shown_avg[row["model"]]
        w = int(bar_max * (value / top))
        d.rectangle((bar_x, y + 2, bar_x + w, y + 16), fill=CAP)
        d.text((bar_x + w + 6, y - 1), f"{value:.1f}%",
               font=F_TEXT, fill=INK)
        coding_row = coding_by_model.get(row["model"])
        coding = (coding_row.get("est_coding") if provisional
                  else coding_row.get("coding")) if coding_row else None
        if coding is not None:
            w = int(bar_max * (coding / 100))
            d.rectangle((bar_x, y + 24, bar_x + w, y + 38), fill=CODING)
            d.text((bar_x + w + 6, y + 21), f"{coding:.1f}",
                   font=F_TEXT, fill=INK)

    # ---------------- speed ----------------
    sx = 930
    speed_bar_x = sx + label_w
    speed_bar_max = 290
    d.text((sx, 112), "Speed (32K probe)", font=F_PANEL, fill=INK)
    d.rectangle((sx + 250, 118, sx + 264, 132), fill=DECODE)
    d.text((sx + 272, 114), "decode t/s", font=F_SMALL, fill=MUTED)
    d.rectangle((sx + 360, 118, sx + 374, 132), fill=STREAM2)
    d.text((sx + 382, 114), "2-stream", font=F_SMALL, fill=MUTED)

    fastest = max((speed_by_model[m]["decode_32k"] or 0)
                  for m in speed_models) or 1
    for i, model in enumerate(speed_models):
        y = rows_y0 + i * row_h
        row = speed_by_model[model]
        d.text((sx, y), fit_text(d, model_label(model),
                                 F_MODEL, label_w), font=F_MODEL, fill=INK)
        pref = row.get("prefill_32k")
        ttft = row.get("ttft_32k")
        ident = identity_label(model)
        if ident:
            d.text((sx, y + 21), fit_text(d, ident, F_SMALL, label_w - 4),
                   font=F_SMALL, fill=IDENT)
        if pref is not None and ttft is not None:
            d.text((sx, y + 41), f"prefill {pref:.0f} · TTFT {ttft:.1f}s",
                   font=F_SMALL, fill=MUTED)
        decode = row.get("decode_32k") or 0
        w = int(speed_bar_max * (decode / fastest))
        d.rectangle((speed_bar_x, y + 2, speed_bar_x + w, y + 16), fill=DECODE)
        d.text((speed_bar_x + w + 6, y - 1), f"{decode:.1f}",
               font=F_TEXT, fill=INK)
        stream2 = row.get("stream2") or 0
        w = int(speed_bar_max * (stream2 / fastest))
        d.rectangle((speed_bar_x, y + 24, speed_bar_x + w, y + 38), fill=STREAM2)
        d.text((speed_bar_x + w + 6, y + 21), f"{stream2:.1f}",
               font=F_TEXT, fill=INK)

    # ---------------- per-pack heatmap ----------------
    d.text((50, hy_title), "Per-pack pass rates", font=F_PANEL, fill=INK)
    d.text((50 + 250, hy_title + 4),
           "grey = not run or budget-limited (timeout-cut)",
           font=F_SMALL, fill=MUTED)

    for j, pack in enumerate(PACK_ORDER):
        cx = 50 + heat_label_w + j * cell_w
        d.text((cx + 8, header_y), PACK_LABEL[pack], font=F_TEXT, fill=MUTED)

    for i, row in enumerate(intel):
        model = row["model"]
        cy = rows_y + i * cell_h
        d.text((50, cy + 12), fit_text(d, model_label(model),
                                       F_MODEL, heat_label_w),
               font=F_MODEL, fill=INK)
        packs = latest.get(model, {})
        for j, pack in enumerate(PACK_ORDER):
            cx = 50 + heat_label_w + j * cell_w
            value = packs.get(pack)
            box = (cx + 2, cy + 2, cx + cell_w - 2, cy + cell_h - 2)
            if value is None:
                d.rectangle(box, fill=(214, 216, 214))
                d.text((cx + cell_w // 2 - 8, cy + cell_h // 2 - 9), "—",
                       font=F_TEXT, fill=(120, 126, 130))
            else:
                colour = heat_color(value)
                d.rectangle(box, fill=colour)
                info = meta.get(model, {}).get(pack) or {}
                bad = (info.get("transport", 0) / info["total"] >= 0.2
                       if info.get("total") else False)
                label = f"{value * 100:.0f}%" + ("*" if bad else "")
                tw = d.textlength(label, font=F_TEXT)
                d.text((cx + cell_w // 2 - tw / 2, cy + cell_h // 2 - 9),
                       label, font=F_TEXT, fill=text_color(colour))

    for index, (line, colour) in enumerate(footer_lines):
        d.text((50, footer_y + index * 19), line, font=F_SMALL, fill=colour)

    return img


def render_bytes(machine: str | None = None, top_n: int | None = None,
                 include_archived: bool = False) -> bytes:
    """PNG bytes for the Streamlit download button."""
    import io

    buffer = io.BytesIO()
    build_image(machine=machine, top_n=top_n,
                include_archived=include_archived).save(buffer, format="PNG")
    return buffer.getvalue()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--machine", default=None,
                        help="mm.machine_for() label, e.g. 'gpu-box-1 (10.0.0.5)'")
    parser.add_argument("--top", type=int, default=None, help="cap the panels at N models")
    parser.add_argument("--include-archived", action="store_true")
    args = parser.parse_args()
    img = build_image(machine=args.machine, top_n=args.top,
                      include_archived=args.include_archived)
    img.save(OUT)
    print("wrote", OUT, img.size)


if __name__ == "__main__":
    main()
