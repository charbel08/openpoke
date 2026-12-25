"""Dependency-free, static SVG report. Missing observations break the line."""

from collections import defaultdict
from html import escape
from math import log

STYLES = {
    "full": ("Full roster", "#38465d"), "bm25": ("BM25 · instructions", "#007968"),
    "names": ("BM25 · names", "#315cce"), "recency": ("Recency", "#af4b0b"),
    "random": ("Random", "#8d5a91"), "embedding": ("Embedding", "#a91352"),
    "short": ("Nested shortlist", "#106b51"), "hidden": ("Owner hidden", "#944928"),
    "padded-prose": ("Padded · prose", "#9568b7"), "mix": ("Recency + BM25", "#d85460"),
    "bm25-context": ("BM25 + history", "#1477a5"),
    "oracle-only": ("Owner alone", "#539025"), "oracle-random": ("Oracle · random", "#166477"),
    "oracle-hard": ("Oracle · hard", "#ac3445"), "padded": ("Padded · neutral", "#6c5413"),
}


def svg(points: list[dict], config: dict) -> str:
    offline = config["mode"] == "offline"
    panels = defaultdict(lambda: defaultdict(list))
    for p in points:
        panels[p["kind"], p["condition"]][p["method"]].append(p)
    sizes = sorted(config["sizes"])
    step = max(378, 115 + 26 * max(map(len, panels.values())))
    width, height = 1100, 138 + step * len(panels)
    title = "Owner inclusion by roster size" if offline else "Routing accuracy by roster size"
    subtitle = (f"Offline retrieval   /   top {config['top_k']}   /   expected over ties" if offline
                else f"Model decisions   /   {config['model']}   /   top {config['top_k']}")
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family="Arial, sans-serif" fill="#19273c" role="img">',
           f'<title>{title}</title>', '<rect width="100%" height="100%" fill="#fff"/>']

    def label(x, y, content, size=14, color="#19273c", weight=400, anchor="start"):
        out.append(f'<text x="{x:.2f}" y="{y}" font-size="{size}" fill="{color}" '
                   f'font-weight="{weight}" text-anchor="{anchor}">{escape(str(content))}</text>')

    def line(x1, y1, x2, y2, color="#dfe5ed", weight=1):
        out.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
                   f'stroke="{color}" stroke-width="{weight}"/>')

    def x(n):
        return 78 + 542 * log(n / sizes[0]) / log(sizes[-1] / sizes[0]) if len(sizes) > 1 else 349

    label(34, 40, title, 26, weight=700)
    label(34, 68, f"{subtitle}   /   {config['split']} split", 15, "#465870")
    order = sorted(panels, key=lambda key: (key[0] == "new", config["conditions"].index(key[1])))
    for index, (kind, condition) in enumerate(order):
        methods = panels[kind, condition]
        top = 154 + step * index
        line(34, top-66, 1066, top-66)
        incomplete = any(not series[-1]["panel_complete"] for series in methods.values())
        name = "Returning tasks" if kind == "return" else "New tasks"
        label(34, top-34, f"{name}   /   {condition}" + ("   /   incomplete" if incomplete else ""), 18, weight=700)
        label(688, top-11, "Method", 13, "#465870", 700)
        label(960, top-11, f"At {sizes[-1]:,}", 13, "#465870", 700, "end")
        label(1064, top-11, "C90", 13, "#465870", 700, "end")
        for percent in range(0, 101, 25):
            y = top + (100 - percent) * 2.4
            line(78, y, 620, y)
            label(64, y+5, f"{percent}%", 13, "#465870", anchor="end")
        for n in sizes:
            label(x(n), top+265, f"{n:,}", 13, "#465870", anchor="middle")
        label(349, top+290, "Workers in roster · log scale", 13, "#465870", anchor="middle")
        for i, method in enumerate(m for m in STYLES if m in methods):
            series = methods[method]
            caption, color = STYLES[method]
            prev = None
            for p in series:
                if p["score"] is None:
                    prev = None
                    continue
                point = (x(p["size"]), top + 240 * (1 - p["score"]))
                if prev:
                    line(*prev, *point, color, 2.5)
                out.append(f'<circle cx="{point[0]:.2f}" cy="{point[1]:.2f}" r="3.5" fill="{color}"/>')
                prev = point
            row = top + 15 + 26 * i
            line(688, row-5, 711, row-5, color, 3)
            label(720, row, caption)
            last = series[-1]
            score = last["score"]
            label(960, row, f"{score:.1%}" if score is not None else "—", anchor="end", weight=700)
            cap = last["capacity"]
            prefix = "≥" if last["capacity_censored"] else ""
            label(1064, row, f"{prefix}{cap:,}" if cap else "—", anchor="end")
    label(34, height-20, "C90 is the last tested size before the first drop below 90% of the initial score. "
          "A dash indicates insufficient data or a zero initial score.", 13, "#465870")
    return "\n".join([*out, "</svg>"]) + "\n"
