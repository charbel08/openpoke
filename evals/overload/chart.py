"""Dependency-free SVG of the size sweep. Keep the primary estimate visually separate."""

from html import escape
from math import log10

from .panels import A


def curves(rows, source):
    points = {(r["kind"], r["arm"]): r["accuracy"] for r in rows if r["arm"] in A}
    sizes = [s for s in A if ("return", s) in points]
    if len(sizes) < 2:
        return None
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1050" height="410" viewBox="0 0 1050 410">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<g font-family="system-ui, sans-serif" fill="#18273b">',
        f'<text x="30" y="40" font-size="24" font-weight="bold">{escape(source)}</text>',
        '<text x="30" y="68" font-size="15">Correct first handoffs by visible roster size · 1,000 registered workers</text>',
    ]
    series = [
        ("return", "Returning tasks", "#106653"),
        ("new", "New tasks", "#325cb5"),
        ("follow-up", "Immediate follow-ups", "#a3541a"),
    ]
    for i, (kind, label, color) in enumerate(series):
        x = 65 + 345 * i
        lines.append(f'<text x="{x}" y="112" font-size="17" font-weight="bold">{label}</text>')
        for pct in (0, 25, 50, 75, 100):
            y = 342 - 2 * pct
            lines.append(f'<path d="M{x} {y}h265" stroke="#dce3ed"/>')
            lines.append(f'<text x="{x - 7}" y="{y + 4}" font-size="12" text-anchor="end">{pct}%</text>')
        coords = []
        for s in sizes:
            if (kind, s) not in points:
                continue
            a = x + 132.5 * (log10(int(s)) - 1)
            b = 342 - 200 * points[kind, s]
            coords.append(f"{a:.1f},{b:.1f}")
            lines.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="4" fill="{color}"/>')
            lines.append(f'<text x="{a:.1f}" y="365" font-size="12" text-anchor="middle">{int(s):,}</text>')
        lines.append(f'<polyline points="{" ".join(coords)}" stroke="{color}" stroke-width="3" fill="none"/>')
    lines.append(
        '<text x="30" y="395" font-size="13">Logarithmic horizontal scale · See effects.csv for paired changes by task type.</text>'
    )
    return "\n".join([*lines, "</g></svg>"]) + "\n"
