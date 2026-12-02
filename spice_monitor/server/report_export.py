# SPDX-License-Identifier: AGPL-3.0-or-later

"""Render a report snapshot as one self-contained HTML file.

The live report page draws its panels with ECharts in the browser. An export
has to survive without the server and without JavaScript, so the panels are
redrawn here as plain SVG and tables from the same frozen snapshot. Images
that were uploaded to the blob store are inlined as data URIs; anything else
is listed by type and size.

Printing this file to PDF is the PDF export. The layout is set for A4 with
one panel per block and no page-break inside a chart.
"""
from __future__ import annotations

import base64
import html
import json
import re

from ..store import blobs

PALETTE = ("#2563eb", "#dc2626", "#16a34a", "#9333ea", "#ea580c", "#0891b2",
           "#ca8a04", "#be185d")
COLOR = re.compile(r"^#[0-9a-fA-F]{3,8}$")
TITLES = {
    "stat": "Summary", "line": "Metrics", "overlay": "Runs overlay",
    "scatter": "Scatter", "bar": "Latest per run", "histogram": "Distribution",
    "parallel": "Summary fields", "heatmap": "Grid", "table": "Table",
    "run_table": "Runs", "log_tail": "Log", "markdown": "Notes",
    "gantt": "Sessions", "lineage": "Queue", "alert_lane": "Alerts",
    "cloud3d": "3D scatter", "model3d": "3D model", "media": "Media",
}
MAX_IMAGE = 2 * 1024 * 1024
MAX_INLINE = 8 * 1024 * 1024


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _fmt(value) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return _esc(value)


def _color(value, index: int) -> str:
    return value if isinstance(value, str) and COLOR.match(value) \
        else PALETTE[index % len(PALETTE)]


def _range(values):
    lo, hi = min(values), max(values)
    if lo == hi:
        return lo - 1.0, hi + 1.0
    pad = (hi - lo) * 0.05
    return lo - pad, hi + pad


def _svg_open(title: str) -> str:
    return ('<svg viewBox="0 0 640 220" role="img" '
            f'aria-label="{_esc(title)}" '
            'xmlns="http://www.w3.org/2000/svg">'
            '<rect width="640" height="220" fill="#ffffff"/>')


def _axis(xlo, xhi, ylo, yhi) -> str:
    return (
        '<line x1="24" y1="196" x2="624" y2="196" stroke="#d4d4d8"/>'
        '<line x1="24" y1="12" x2="24" y2="196" stroke="#d4d4d8"/>'
        f'<text x="24" y="212" font-size="10" fill="#71717a">{_fmt(xlo)}</text>'
        f'<text x="624" y="212" font-size="10" fill="#71717a" '
        f'text-anchor="end">{_fmt(xhi)}</text>'
        f'<text x="2" y="16" font-size="10" fill="#71717a">{_fmt(yhi)}</text>'
        f'<text x="2" y="196" font-size="10" fill="#71717a">{_fmt(ylo)}</text>'
    )


def _scaled(points, xlo, xhi, ylo, yhi):
    out = []
    for x, y in points:
        px = 24 + (x - xlo) / (xhi - xlo) * 600
        py = 196 - (y - ylo) / (yhi - ylo) * 184
        out.append((px, py))
    return out


def _line_svg(lines, key: str) -> str:
    """One polyline per run for one metric key."""
    usable = [(name, color, series.get(key) or [])
              for name, color, series in lines]
    values = [(x, y) for _, _, points in usable for x, y in points
              if y is not None]
    if not values:
        return f'<p class="empty">No values for “{_esc(key)}”.</p>'
    xlo, xhi = _range([x for x, _ in values])
    ylo, yhi = _range([y for _, y in values])
    body = [_svg_open(f"{key} across runs"), _axis(xlo, xhi, ylo, yhi)]
    for name, color, points in usable:
        clean = [(x, y) for x, y in points if y is not None]
        if not clean:
            continue
        scaled = _scaled(clean, xlo, xhi, ylo, yhi)
        coords = " ".join(f"{x:.1f},{y:.1f}" for x, y in scaled)
        body.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.8" '
                    f'points="{coords}"/>')
    body.append("</svg>")
    legend = "".join(
        f'<span class="key"><i style="background:{color}"></i>{_esc(name)}</span>'
        for name, color, points in usable if any(y is not None for _, y in points))
    return "".join(body) + f'<p class="legend">{legend}</p>'


def _scatter_svg(lines, x_key: str, y_key: str) -> str:
    body = [_svg_open(f"{x_key} against {y_key}")]
    points = []
    for name, color, series in lines:
        xmap = {step: value for step, value in series.get(x_key) or []
                if value is not None}
        ymap = {step: value for step, value in series.get(y_key) or []
                if value is not None}
        dots = [(xmap[step], ymap[step]) for step in xmap.keys() & ymap.keys()]
        if dots:
            points.append((name, color, dots))
    flat = [point for _, _, dots in points for point in dots]
    if not flat:
        return '<p class="empty">No steps carry both metrics.</p>'
    xlo, xhi = _range([x for x, _ in flat])
    ylo, yhi = _range([y for _, y in flat])
    body.append(_axis(xlo, xhi, ylo, yhi))
    for name, color, dots in points:
        for px, py in _scaled(dots, xlo, xhi, ylo, yhi):
            body.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="2.6" '
                        f'fill="{color}" opacity="0.8"/>')
    body.append("</svg>")
    legend = "".join(
        f'<span class="key"><i style="background:{color}"></i>{_esc(name)}</span>'
        for name, color, _ in points)
    return "".join(body) + f'<p class="legend">{legend}</p>'


def _bar_svg(lines, key: str) -> str:
    bars = []
    for name, color, series in lines:
        values = [value for _, value in series.get(key) or []
                  if value is not None]
        if values:
            bars.append((name, color, values[-1]))
    if not bars:
        return f'<p class="empty">No values for “{_esc(key)}”.</p>'
    ylo, yhi = _range([value for _, _, value in bars])
    body = [_svg_open(key), _axis(0, max(1, len(bars)), ylo, yhi)]
    width = 600 / max(1, len(bars))
    for index, (name, color, value) in enumerate(bars):
        height = (value - ylo) / (yhi - ylo) * 184
        x = 24 + index * width + width * 0.15
        body.append(
            f'<rect x="{x:.1f}" y="{196 - height:.1f}" '
            f'width="{width * 0.7:.1f}" height="{height:.1f}" fill="{color}"/>')
        body.append(f'<text x="{x + width * 0.35:.1f}" y="212" font-size="9" '
                    f'fill="#71717a" text-anchor="middle">{_esc(name[:10])}</text>')
    body.append("</svg>")
    return "".join(body)


def _histogram_svg(lines, key: str, bins: int) -> str:
    values = [value for _, _, series in lines
              for _, value in series.get(key) or [] if value is not None]
    if not values:
        return f'<p class="empty">No values for “{_esc(key)}”.</p>'
    bins = max(2, min(int(bins or 20), 100))
    lo, hi = min(values), max(values)
    if lo == hi:
        hi = lo + 1.0
    counts = [0] * bins
    for value in values:
        index = min(bins - 1, int((value - lo) / (hi - lo) * bins))
        counts[index] += 1
    peak = max(counts)
    body = [_svg_open(f"distribution of {key}"), _axis(lo, hi, 0, peak)]
    width = 600 / bins
    for index, count in enumerate(counts):
        height = count / peak * 184 if peak else 0
        body.append(
            f'<rect x="{24 + index * width:.1f}" y="{196 - height:.1f}" '
            f'width="{max(1.0, width - 1):.1f}" height="{height:.1f}" '
            'fill="#2563eb" opacity="0.75"/>')
    body.append("</svg>")
    return "".join(body)


def _table(headers, rows, limit: int = 200) -> str:
    if not headers and not rows:
        return '<p class="empty">No rows.</p>'
    head = "".join(f"<th>{_esc(item)}</th>" for item in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in row) + "</tr>"
        for row in rows[:limit])
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def _run_table(runs) -> str:
    headers = ["Run", "Name", "State", "Updated"]
    rows = [[run.get("key"), run.get("name"), run.get("state"), ""]
            for run in runs]
    return _table(headers, rows)


def _media_html(entries, root) -> str:
    figures = []
    budget = MAX_INLINE
    for entry in entries:
        mime = str(entry.get("mime") or "application/octet-stream")
        caption = f"step {_fmt(entry.get('step'))} · {_esc(mime)}"
        if mime.startswith("image/") and entry.get("sha256") and budget > 0:
            data = blobs.read(root, entry["sha256"]) if root else None
            if data and len(data) <= MAX_IMAGE and len(data) <= budget:
                budget -= len(data)
                encoded = base64.b64encode(data).decode("ascii")
                figures.append(
                    f'<figure><img alt="{_esc(entry.get("key"))}" '
                    f'src="data:{_esc(mime)};base64,{encoded}"/>'
                    f"<figcaption>{caption}</figcaption></figure>")
                continue
        figures.append(f'<p class="asset">{_esc(mime)} · '
                       f'{int(entry.get("size") or 0)} bytes</p>')
    return f'<div class="figures">{"".join(figures)}</div>' if figures \
        else '<p class="empty">No media in the snapshot.</p>'


def _summary_table(run, keys) -> str:
    summary = run.get("summary") or {}
    names = keys or list(summary)[:12]
    rows = [[name, summary.get(name)] for name in names if name in summary]
    return _table(["Field", "Value"], rows, limit=50) if rows \
        else '<p class="empty">No summary fields.</p>'


def _panel_body(panel, data, root) -> str:
    kind = panel.get("panel")
    config = panel.get("config") or {}
    runs = data.get("runs") or []
    lines = [(run.get("key") or run.get("name") or run.get("id"),
              _color(run.get("color"), index), run.get("series") or {})
             for index, run in enumerate(runs)]
    if kind in ("line", "overlay"):
        keys = [key for key in (config.get("keys") or []) if key]
        if not keys and data.get("metric_keys"):
            keys = list(data["metric_keys"])[:1]
        if not keys and runs:
            keys = list(runs[0].get("series") or {})[:1]
        if not keys:
            return '<p class="empty">No metric keys in the snapshot.</p>'
        return "".join(f"<h3>{_esc(key)}</h3>{_line_svg(lines, key)}"
                       for key in keys)
    if kind == "scatter":
        return _scatter_svg(lines, str(config.get("x") or ""),
                            str(config.get("y") or ""))
    if kind == "bar":
        return _bar_svg(lines, str(config.get("key") or ""))
    if kind == "histogram":
        return _histogram_svg(lines, str(config.get("key") or ""),
                              config.get("bins") or 20)
    if kind == "cloud3d":
        return _scatter_svg(lines, str(config.get("x") or ""),
                            str(config.get("y") or ""))
    if kind == "stat":
        return _summary_table(runs[0], config.get("stats") or []) if runs \
            else '<p class="empty">No runs in the snapshot.</p>'
    if kind == "parallel":
        keys = [key for key in (config.get("keys") or []) if key]
        headers = ["Run"] + (keys or ["summary"])
        rows = []
        for run in runs:
            summary = run.get("summary") or {}
            rows.append([run.get("key")] + [
                summary.get(key, "") for key in keys] if keys
                else [run.get("key"), json.dumps(summary)[:120]])
        return _table(headers, rows)
    if kind in ("table", "heatmap"):
        table_kind = str(config.get("kind") or "")
        tables = (runs[0].get("tables") or {}) if runs else {}
        found = tables.get(table_kind)
        if not found:
            return f'<p class="empty">No “{_esc(table_kind)}” table.</p>'
        return _table(found.get("header") or [], found.get("rows") or [])
    if kind in ("run_table", "gantt", "lineage"):
        return _run_table(runs)
    if kind == "log_tail":
        return ('<p class="empty">Logs are read live and are not part of the '
                'snapshot.</p>')
    if kind == "alert_lane":
        return ('<p class="empty">Alerts are read live and are not part of '
                'the snapshot.</p>')
    if kind == "markdown":
        text = str(config.get("text") or "")
        return f'<pre class="notes">{_esc(text)}</pre>'
    if kind in ("media", "model3d", "structure3d"):
        key = str(config.get("key") or ("figure" if kind == "media"
                                        else "structure"))
        entries = [entry for run in runs
                   for entry in (run.get("media") or {}).get(key) or []]
        return _media_html(entries, root)
    return f'<p class="empty">Panel type “{_esc(kind)}” has no static view.</p>'


def render(report: dict, project: dict, doc: dict, blobs_root: str = "") -> str:
    """Build the standalone HTML for one report document."""
    data = doc.get("data") or {}
    title = str(report.get("title") or report.get("name") or "Report")
    notes = str(doc.get("notes") or "")
    panels = doc.get("panels") or []
    blocks = []
    for panel in panels:
        kind = panel.get("panel")
        name = (panel.get("config") or {}).get("title") or TITLES.get(
            kind, str(kind))
        blocks.append(
            '<section class="panel">'
            f"<h2>{_esc(name)}</h2>"
            f"{_panel_body(panel, data, blobs_root)}</section>")
    if not blocks:
        blocks.append('<section class="panel"><p class="empty">'
                      "This report has no panels.</p></section>")
    stamp = report.get("updated_at")
    footer = f"snapshot v{_fmt(report.get('version'))}"
    if stamp:
        footer += f" · {_fmt(stamp)}"
    notes_html = f'<pre class="notes">{_esc(notes)}</pre>' if notes else ""
    project_name = _esc(project.get("name") or "report")
    meta = (f'{_esc(project.get("name") or "")} · '
            f'{_esc(project.get("slug") or "")} · exported {_fmt(stamp)}')
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>{_esc(title)} · {project_name}</title>
<style>
:root{{color-scheme:light}}
body{{margin:0;padding:32px;font:14px/1.5 -apple-system,BlinkMacSystemFont,
"Segoe UI",Roboto,sans-serif;color:#18181b;background:#fff}}
header{{border-bottom:1px solid #e4e4e7;padding-bottom:12px;margin-bottom:20px}}
h1{{font-size:24px;margin:0 0 4px}}
h2{{font-size:15px;margin:0 0 8px}}
h3{{font-size:12px;margin:12px 0 4px;color:#52525b;font-weight:600}}
p.meta{{margin:0;font-size:12px;color:#71717a}}
.notes{{white-space:pre-wrap;font:inherit;margin:0 0 20px;color:#3f3f46}}
.panel{{border:1px solid #e4e4e7;border-radius:8px;padding:14px 16px;
margin:0 0 14px;break-inside:avoid;page-break-inside:avoid}}
.panel svg{{display:block;width:100%;height:auto;max-height:260px}}
.empty{{color:#a1a1aa;font-size:12px;margin:6px 0}}
.legend{{margin:4px 0 0;font-size:11px;color:#52525b}}
.key{{margin-right:12px;white-space:nowrap}}
.key i{{display:inline-block;width:9px;height:9px;border-radius:2px;
margin-right:4px;vertical-align:middle}}
table{{border-collapse:collapse;width:100%;font-size:12px}}
th,td{{border-bottom:1px solid #e4e4e7;padding:4px 6px;text-align:left;
font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
th{{color:#71717a;font-weight:600}}
.figures{{display:flex;flex-wrap:wrap;gap:10px}}
figure{{margin:0;max-width:320px}}
figure img{{max-width:100%;border:1px solid #e4e4e7;border-radius:6px}}
figcaption{{font-size:10px;color:#71717a;font-family:ui-monospace,monospace}}
.asset{{font-size:11px;color:#71717a}}
footer{{margin-top:24px;font-size:11px;color:#a1a1aa}}
@media print{{body{{padding:0}}.panel{{border:0;padding:0 0 12px}}}}
</style></head><body>
<header><h1>{_esc(title)}</h1>
<p class="meta">{meta}</p></header>
{notes_html}
{"".join(blocks)}
<footer>{_esc(footer)}</footer>
</body></html>
"""