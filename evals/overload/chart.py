"""Draws the share of right handoffs at each list length as an SVG, without any library."""

from html import escape
from math import log10
from textwrap import wrap

GREEN, BLUE, BROWN = "#106653", "#325cb5", "#a3541a"


def curves(title: str, subtitle: str, series: list[tuple[str, str, dict[int, float]]], note: str) -> str:
    """One panel for each series: its label, its color, and its share of right handoffs by number of workers."""
    wide = 20 + 260 * len(series)
    # A comparison with a single alternative has only two panels to fit the caption under.
    lines = wrap(f"{note} Worker count is on a logarithmic scale.", width=(wide - 56) // 7)
    height = 394 + 20 * (len(lines) - 1)
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{wide}" height="{height}" viewBox="0 0 {wide} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<g font-family="system-ui, sans-serif" fill="#18273b">',
        f'<text x="28" y="36" font-size="22" font-weight="bold">{escape(title)}</text>',
        f'<text x="28" y="62">{escape(subtitle)}</text>',
    ]
    for i, (label, color, shares) in enumerate(series):
        x = 58 + 260 * i
        svg.append(f'<text x="{x}" y="99" font-size="17" font-weight="bold">{escape(label)}</text>')
        for pct in (0, 25, 50, 75, 100):
            y = 320 - 2 * pct
            svg.append(f'<path d="M{x} {y}h188" stroke="#dce3ed"/>')
            svg.append(f'<text x="{x - 7}" y="{y + 4}" font-size="12" text-anchor="end">{pct}%</text>')
        coords = []
        for size, share in shares.items():
            a, b = x + 94 * (log10(size) - 1), 320 - 200 * share
            coords.append(f"{a:.1f},{b:.1f}")
            svg.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="4" fill="{color}"/>')
            svg.append(f'<text x="{a:.1f}" y="343" font-size="12" text-anchor="middle">{size:,}</text>')
        svg.append(f'<polyline points="{" ".join(coords)}" stroke="{color}" stroke-width="3" fill="none"/>')
    for i, line in enumerate(lines):
        svg.append(f'<text x="28" y="{378 + 20 * i}" font-size="14">{escape(line)}</text>')
    return "\n".join([*svg, "</g></svg>"]) + "\n"
