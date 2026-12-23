"""Render passive-tree changes (nodes to allocate and to refund) as a PNG image.

The image is cropped to the build's allocated main tree. Allocated nodes are drawn in gold, nodes to
allocate are circled in green and nodes to refund in red; the nodes the caller asked for are labelled
with their names, while path nodes added or refunded along with them are only circled.
"""
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ADD_COLOUR = (40, 200, 70)
REMOVE_COLOUR = (230, 50, 50)
BACKGROUND = (14, 14, 20)
FONT_FILES = ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf")


def _font(size: int):
    for name in FONT_FILES:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def node_positions(tree: dict) -> dict[str, tuple[float, float]]:
    """Absolute x/y of every main-tree node that belongs to a group."""
    nodes, groups, consts = tree["nodes"], tree["groups"], tree["constants"]

    def group(i):
        # PoB's tree.json stores groups as a 1-based list (or as a dict keyed by id in older files).
        return groups[i - 1] if isinstance(groups, list) else groups[str(i)]

    out = {}
    for k, n in nodes.items():
        if n.get("group") is None or n.get("orbit") is None:
            continue
        try:
            g = group(n["group"])
            angle = consts["orbitAnglesByOrbit"][n["orbit"]][n["orbitIndex"]]
            radius = consts["orbitRadii"][n["orbit"]]
        except (IndexError, KeyError, TypeError):
            continue
        if g:
            out[k] = (g["x"] + math.sin(angle) * radius, g["y"] - math.cos(angle) * radius)
    return out


def render(tree_path: Path, allocated: set[int], add: list[int], remove: list[int], out_path: Path,
           title: str = "", labelled: set[int] | None = None, width: int = 2000,
           fit_nodes: set[int] | None = None) -> Path:
    """Draw the tree after the change and mark what is added and refunded.

    Args:
        tree_path: PoB tree.json for the build's tree version.
        allocated: Nodes allocated before the change.
        add: Nodes to allocate (path included).
        remove: Nodes to refund.
        out_path: PNG file to write.
        title: Text drawn at the top left.
        labelled: Nodes whose names are written next to their mark (default: all marked nodes).
        width: Image size in pixels (square).
        fit_nodes: Nodes the view is fitted to (default: allocated after the change plus marked nodes);
            pass the same set to several calls to get frames with identical framing.
    """
    tree = json.loads(Path(tree_path).read_text(encoding="utf-8"))
    nodes = tree["nodes"]
    pos = node_positions(tree)
    main = {k for k in pos if not nodes[k].get("ascendancyName")}
    after = {str(n) for n in (set(allocated) - set(remove)) | set(add)}
    marks = {**{str(n): REMOVE_COLOUR for n in remove}, **{str(n): ADD_COLOUR for n in add}}
    names = {str(n) for n in (labelled if labelled is not None else set(add) | set(remove))}

    fit = {str(n) for n in fit_nodes} if fit_nodes is not None else after | set(marks)
    shown = [pos[k] for k in fit if k in main]
    if not shown:
        raise ValueError("None of the build's nodes have a position in this tree file")
    xs, ys = [p[0] for p in shown], [p[1] for p in shown]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    half = max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + 600
    scale = width / (2 * half)

    def to_px(p):
        return (p[0] - cx) * scale + width / 2, (p[1] - cy) * scale + width / 2

    def inside(p):
        return abs(p[0] - cx) < half * 1.05 and abs(p[1] - cy) < half * 1.05

    im = Image.new("RGB", (width, width), BACKGROUND)
    d = ImageDraw.Draw(im)
    for k in main:
        if not inside(pos[k]):
            continue
        for c in nodes[k].get("connections", []):
            j = str(c["id"])
            if j in main:
                both = k in after and j in after
                d.line([to_px(pos[k]), to_px(pos[j])], fill=(200, 170, 110) if both else (45, 45, 55),
                       width=max(1, int(30 * scale)) if both else 1)
    for k in main:
        if not inside(pos[k]):
            continue
        n = nodes[k]
        r = (14 if n.get("isKeystone") else 9 if n.get("isNotable") else 5) * max(0.6, scale * 8)
        x, y = to_px(pos[k])
        d.ellipse([x - r, y - r, x + r, y + r], fill=(210, 190, 140) if k in after else (60, 60, 70))

    label_font = _font(max(14, width // 55))
    ring = 22 if width < 1800 else 16
    for k, colour in marks.items():
        if k not in main:
            continue
        x, y = to_px(pos[k])
        d.ellipse([x - ring, y - ring, x + ring, y + ring], outline=colour, width=5)
        if k in names:
            d.text((x + ring + 6, y - label_font.size // 2), nodes[k].get("name", k), fill=colour,
                   font=label_font, stroke_width=3, stroke_fill=(0, 0, 0))

    if title:
        d.text((12, 10), title, fill=(255, 255, 255), font=_font(max(18, width // 40)), stroke_width=3,
               stroke_fill=(0, 0, 0))
    legend = _font(max(14, width // 60))
    y = width - 2 * (legend.size + 8) - 10
    for text, colour in (("Allocate", ADD_COLOUR), ("Refund", REMOVE_COLOUR)):
        d.rectangle([12, y, 12 + legend.size, y + legend.size], fill=colour)
        d.text((20 + legend.size, y - 2), text, fill=(255, 255, 255), font=legend)
        y += legend.size + 8

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path)
    return out_path
