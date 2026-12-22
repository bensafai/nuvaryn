"""Drawing primitives for scripts/gen_diagrams.py: boxes, edges and text as plain SVG.

No dependencies. Every colour comes from a theme, so one drawing renders in light and dark.
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from typing import Literal

type Point = tuple[float, float]
type Theme = Literal["light", "dark"]
type Anchor = Literal["start", "middle", "end"]

FONT = "Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace"

# One meaning per colour in every diagram. trigger: comes from outside. agent: the AI and its cost.
# human: a person decides. executor: an approved action or a success. ledger: stored or neutral.
# danger: a refusal or a failure.
THEMES: dict[Theme, dict[str, str]] = {
    "light": {
        "bg": "#ffffff",
        "panel": "#f6f8fb",
        "border": "#cbd5e1",
        "text": "#0f172a",
        "muted": "#475569",
        "line": "#64748b",
        "trigger": "#0369a1",
        "agent": "#6d28d9",
        "human": "#9a4508",
        "executor": "#047857",
        "ledger": "#475569",
        "danger": "#be123c",
    },
    "dark": {
        "bg": "#0b1220",
        "panel": "#111a2e",
        "border": "#33435f",
        "text": "#f1f5f9",
        "muted": "#a9b7cb",
        "line": "#8093b0",
        "trigger": "#38bdf8",
        "agent": "#a78bfa",
        "human": "#fbbf24",
        "executor": "#34d399",
        "ledger": "#94a3b8",
        "danger": "#fb7185",
    },
}

HOP_S = 1.1  # seconds one animated hop takes

ICONS = {
    "bolt": "M13 3 5 14h6l-1 7 9-11h-6z",
    "spark": "M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2z",
    "plan": "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
    "person": "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c0-4 4-6 8-6s8 2 8 6",
    "gear": "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM12 19a7 7 0 1 0 0-14 7 7 0 0 0 0 14z"
    "M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2",
    "book": "M5 5a2 2 0 0 1 2-2h12v18H7a2 2 0 0 1-2-2zM5 19a2 2 0 0 1 2-2h12M9 7h6",
    "crash": "M12 3 2 20h20zM12 9v5M12 17v.5",
    "repeat": "M4 11a7 7 0 0 1 12-4l3 3M19 5v5h-5M20 13a7 7 0 0 1-12 4l-3-3M5 19v-5h5",
    "coin": "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM15 9c-1-1.5-5.500-1.500-5.500.7 0 2.300 5.500"
    " 1.300 5.500 3.800 0 2.300-4.500 2.300-6 .5M12 6.500v11",
    "mask": "M3 6c6-2 12-2 18 0 0 8-3 13-9 14C6 19 3 14 3 6zM7 10c1-1 2-1 3 0M14 10c1-1 2-1 3 0"
    "M9 15c2 1.500 4 1.500 6 0",
    "echo": "M4 9v6h4l5 4V5L8 9zM16 9c1.500 2 1.500 4 0 6M19 6c3 4 3 8 0 12",
    "check": "M4 12.500 9.500 18 20 6.500",
    "cross": "M6 6l12 12M18 6 6 18",
}


def _mix(a: str, b: str, share: float) -> str:
    """`share` of colour A over colour B."""
    pairs = ((int(a[i : i + 2], 16), int(b[i : i + 2], 16)) for i in (1, 3, 5))
    return "#" + "".join(f"{round(x * share + y * (1 - share)):02x}" for x, y in pairs)


def text_width(text: str, size: float, mono: bool = False) -> float:
    """Close estimate, enough to size label backgrounds."""
    if mono:
        return len(text) * size * 0.61
    narrow = sum(c in "iljtfr.,:;'|!() " for c in text)
    wide = sum(c in "mwMW@" for c in text)
    return size * (0.565 * len(text) - 0.25 * narrow + 0.28 * wide)


def _rounded(points: Sequence[Point], radius: float = 12) -> str:
    """A polyline path with rounded corners."""
    out = [f"M{points[0][0]:g} {points[0][1]:g}"]
    for before, corner, after in zip(points, points[1:], points[2:], strict=False):
        ends: list[Point] = []
        for other in (before, after):
            dx, dy = other[0] - corner[0], other[1] - corner[1]
            length = max((dx * dx + dy * dy) ** 0.5, 0.001)
            r = min(radius, length / 2)
            ends.append((corner[0] + dx / length * r, corner[1] + dy / length * r))
        (ax, ay), (bx, by) = ends
        out.append(f"L{ax:g} {ay:g}Q{corner[0]:g} {corner[1]:g} {bx:g} {by:g}")
    out.append(f"L{points[-1][0]:g} {points[-1][1]:g}")
    return "".join(out)


class Canvas:
    """One diagram in one theme. Shapes are layered: groups, edges, boxes, labels."""

    def __init__(self, theme: Theme, title: str, claim: str, height: int, width: int = 1200):
        self.colors = THEMES[theme]
        self.title, self.claim = title, claim
        self.width, self.height = width, height
        self._back: list[str] = []
        self._edges: list[str] = []
        self._front: list[str] = []
        self._labels: list[str] = []
        self._pulses: list[str] = []
        self.text(48, 58, title, size=28, weight=700)
        self.text(48, 88, claim, size=17, tone="muted")

    def _paint(self, tone: str) -> str:
        return self.colors[tone]

    def tint(self, tone: str, share: float = 0.1) -> str:
        return _mix(self.colors[tone], self.colors["bg"], share)

    def text(
        self,
        x: float,
        y: float,
        value: str,
        *,
        size: float = 16,
        weight: int = 400,
        tone: str = "text",
        anchor: Anchor = "start",
        mono: bool = False,
    ) -> None:
        family = f' font-family="{MONO}"' if mono else ""
        self._labels.append(
            f'<text x="{x:g}" y="{y:g}" font-size="{size:g}" font-weight="{weight}" '
            f'fill="{self._paint(tone)}" text-anchor="{anchor}"{family}>{escape(value)}</text>'
        )

    def icon(self, name: str, x: float, y: float, tone: str, size: float = 28) -> None:
        self._labels.append(
            f'<path d="{ICONS[name]}" transform="translate({x:g} {y:g}) scale({size / 24:g})" '
            f'fill="none" stroke="{self._paint(tone)}" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round"/>'
        )

    def group(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        label: str,
        tone: str = "ledger",
        *,
        anchor: Anchor = "start",
    ) -> None:
        """A labelled region behind the boxes."""
        self._back.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="18" '
            f'fill="{self.tint(tone, 0.05)}" stroke="{self._paint(tone)}" stroke-opacity=".55" '
            'stroke-width="1.5" stroke-dasharray="6 6"/>'
        )
        tx = x + 20 if anchor == "start" else x + w - 20
        self.text(tx, y + 30, label, size=16, weight=600, tone=tone, anchor=anchor)

    def box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        lines: Sequence[str] = (),
        *,
        tone: str = "ledger",
        icon: str | None = None,
        kind: str | None = None,
        align: Literal["start", "middle"] = "middle",
        mono: bool = False,
        dashed: bool = False,
        size: float = 18,
        line_size: float = 16,
    ) -> None:
        """A node: optional icon, title, element type, then lines, centred vertically."""
        dash = ' stroke-dasharray="6 5"' if dashed else ""
        self._front.append(
            f'<rect class="n" x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="14" '
            f'fill="{self.tint(tone)}" stroke="{self._paint(tone)}" stroke-width="1.75"{dash}/>'
        )
        self._content(x, y, w, h, title, lines, tone, icon, kind, align, mono, size, line_size)

    def store(
        self, x: float, y: float, w: float, h: float, title: str, lines: Sequence[str] = ()
    ) -> None:
        """A database, drawn as a cylinder."""
        fill, stroke, ry = self.tint("ledger", 0.14), self._paint("ledger"), 11
        side = f"a{w / 2:g} {ry} 0 0 0 {w:g} 0"
        self._front.append(
            f'<path class="n" d="M{x:g} {y + ry:g}v{h - 2 * ry:g}{side}v{2 * ry - h:g}'
            f'a{w / 2:g} {ry} 0 0 0 {-w:g} 0z" fill="{fill}" stroke="{stroke}" '
            f'stroke-width="1.75"/><path d="M{x:g} {y + ry:g}{side}" fill="none" '
            f'stroke="{stroke}" stroke-width="1.75"/>'
        )
        self._content(
            x, y + ry, w, h - ry, title, lines, "ledger", None, None, "middle", False, 19, 16
        )

    def _content(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        lines: Sequence[str],
        tone: str,
        icon: str | None,
        kind: str | None,
        align: Literal["start", "middle"],
        mono: bool,
        size: float,
        line_size: float,
    ) -> None:
        step = line_size * 1.38
        block = (42 if icon else 0) + (20 if kind else 0) + size
        block += len(lines) * step + 4 if lines else 0
        top = y + (h - block) / 2
        tx = x + w / 2 if align == "middle" else x + 20
        if icon:
            self.icon(icon, tx - (16 if align == "middle" else 0), top - 2, tone, 32)
            top += 42
        base = top + size * 0.82
        self.text(tx, base, title, size=size, weight=650, tone=tone, anchor=align, mono=mono)
        if kind:
            base += 20
            self.text(tx, base, f"[{kind}]", size=15, tone="muted", anchor=align)
        for i, line in enumerate(lines):
            self.text(tx, base + 4 + (i + 1) * step, line, size=line_size, anchor=align)

    def label(
        self,
        x: float,
        y: float,
        value: str,
        *,
        tone: str = "muted",
        anchor: Anchor = "middle",
        size: float = 15,
        mono: bool = False,
        on: str | None = None,
    ) -> None:
        """Text on a background that hides the line under it. `on` is the tone of its group."""
        ground = self.tint(on, 0.05) if on else self._paint("bg")
        w = text_width(value, size, mono) + 12
        left = {"start": x - 6, "middle": x - w / 2, "end": x - w + 6}[anchor]
        self._labels.append(
            f'<rect x="{left:g}" y="{y - size * 0.95:g}" width="{w:g}" height="{size * 1.32:g}" '
            f'rx="5" fill="{ground}"/>'
        )
        self.text(x, y, value, size=size, tone=tone, anchor=anchor, mono=mono)

    def edge(
        self,
        *points: Point,
        tone: str = "line",
        dashed: bool = False,
        pulse: bool = False,
        head: str = "arrow",
        tail: str = "",
    ) -> None:
        """A connector through POINTS. The `pulse` edges light up one after another, in the order
        they are drawn, so one dot walks through the story."""
        path = _rounded(points)
        color = self._paint(tone)
        dash = ' stroke-dasharray="5 6"' if dashed else ""
        end = f' marker-end="url(#{head}-{tone})"' if head else ""
        start = f' marker-start="url(#{tail}-{tone})"' if tail else ""
        self._edges.append(
            f'<path class="e" d="{path}" fill="none" stroke="{color}" stroke-width="2"{dash}{start}'
            f"{end}/>"
        )
        if pulse:
            self._pulses.append(
                f'<path class="p" style="animation-delay:{len(self._pulses) * HOP_S:.1f}s" '
                f'd="{path}" pathLength="100" fill="none" stroke="{color}" '
                'stroke-width="8" stroke-linecap="round" stroke-dasharray="0 100"/>'
            )

    def start(self, x: float, y: float) -> None:
        """The initial state of a state machine."""
        self._front.append(f'<circle cx="{x:g}" cy="{y:g}" r="7" fill="{self._paint("text")}"/>')

    def frame(self, x: float, y: float, w: float, h: float, label: str, tone: str) -> None:
        """A repeated part of a sequence, behind the edges."""
        self._back.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="10" fill="none" '
            f'stroke="{self._paint(tone)}" stroke-width="1.5" stroke-dasharray="6 5"/>'
        )
        self.label(x + 14, y + 22, label, anchor="start", tone=tone, on=tone)

    def bar(
        self, x: float, y: float, w: float, h: float, tone: str, share: float = 1, rx: float = 6
    ) -> None:
        self._front.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{rx:g}" '
            f'fill="{self.tint(tone, share)}" stroke="{self._paint(tone)}" stroke-width="1.5"/>'
        )

    def band(self, x: float, y: float, w: float, h: float, tone: str) -> None:
        """A tinted strip behind the edges."""
        self._back.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="12" '
            f'fill="{self.tint(tone, 0.05)}"/>'
        )

    def line(self, a: Point, b: Point, *, tone: str = "border", dashed: bool = False) -> None:
        dash = ' stroke-dasharray="4 6"' if dashed else ""
        self._back.append(
            f'<path d="M{a[0]:g} {a[1]:g}L{b[0]:g} {b[1]:g}" stroke="{self._paint(tone)}" '
            f'stroke-width="1.5"{dash}/>'
        )

    def _markers(self) -> str:
        out: list[str] = []
        body = "".join(self._edges)
        shapes = {
            "arrow": '<path d="M1 1 9 5 1 9z" fill="{c}"/>',
            "one": '<path d="M2 0V10" stroke="{c}" stroke-width="1.6"/>',
            "opt": '<circle cx="3" cy="5" r="2.4" fill="{b}" stroke="{c}" stroke-width="1.3"/>'
            '<path d="M8 1V9" stroke="{c}" stroke-width="1.6"/>',
            "many": '<path d="M0 5 10 0M0 5 10 10M0 5H10" stroke="{c}" stroke-width="1.3"/>',
        }
        ref = {"arrow": 8, "one": 10, "opt": 11, "many": 10}
        for tone in self.colors:
            for name, shape in shapes.items():
                if f"#{name}-{tone})" in body:
                    out.append(
                        f'<marker id="{name}-{tone}" viewBox="0 0 10 10" refX="{ref[name]}" '
                        'refY="5" markerUnits="userSpaceOnUse" markerWidth="12" '
                        'markerHeight="12" orient="auto-start-reverse">'
                        f"{shape.format(c=self._paint(tone), b=self._paint('bg'))}</marker>"
                    )
        return "".join(out)

    def render(self) -> str:
        # The dot is invisible at rest, so still renderers and reduced motion show no stray mark.
        style = ""
        if self._pulses:
            cycle = len(self._pulses) * HOP_S + 1
            on = 100 * HOP_S / cycle  # share of the cycle in which one edge is lit
            style = (
                "<style>.p{opacity:0}@media (prefers-reduced-motion:no-preference){"
                f".p{{animation:f {cycle:.1f}s linear infinite both}}}}"
                "@keyframes f{0%{stroke-dashoffset:0;opacity:0}"
                f"{on * 0.1:.2f}%,{on * 0.9:.2f}%{{opacity:.95}}"
                f"{on:.2f}%,100%{{stroke-dashoffset:-100;opacity:0}}}}</style>"
            )
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" '
            f'height="{self.height}" viewBox="0 0 {self.width} {self.height}" role="img" '
            f'aria-labelledby="t d" font-family="{FONT}">',
            f'<title id="t">{escape(self.title)}</title>',
            f'<desc id="d">{escape(self.claim)}</desc>',
            f"<defs>{self._markers()}</defs>{style}",
            f'<rect width="{self.width}" height="{self.height}" rx="20" '
            f'fill="{self._paint("bg")}"/>',
            *self._back,
            *self._edges,
            *self._pulses,
            *self._front,
            *self._labels,
            "</svg>",
        ]
        return "\n".join(parts) + "\n"
