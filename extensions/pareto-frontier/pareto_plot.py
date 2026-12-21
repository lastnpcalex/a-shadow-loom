"""
Scientific graph generator for the LLM Pareto frontier analysis.

Renders publication-grade plots in a dark 'exoloom' theme and a light 'paper'
theme. Each callout is placed by scoring candidate offsets against the other
callouts, every model marker, the hull and staircase lines, the ability floor,
the legend and the other leader lines; the cheapest offset wins. The
--check-layout flag re-measures the rendered artists and lists any collision
that survived placement.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use("Agg")  # Headless backend
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
from matplotlib.text import Text

from pareto_analyzer import ParetoAnalysis, DB_PATH_DEFAULT


# Geometry in points unless a name says px. Placement and --check-layout share these.
MARKER_RADIUS_PT = 7.0     # no callout box may come this close to a model marker
HULL_CLEARANCE_PT = 6.0    # callouts keep clear of the hull's glow band
STAIR_CLEARANCE_PT = 5.0   # and of the dotted staircase
LEADER_HULL_PT = 4.0       # a leader may not pass this close to either line
EDGE_MARGIN_PT = 6.0       # callouts stay this far inside the plot area
LABEL_GAP_PX = 3.0         # minimum gap between two callout boxes
CANDIDATE_OFFSETS_PT = (-165, -130, -100, -72, -48, -30, -16, -6, 0, 6, 16, 30, 48, 72, 100, 130, 165)
CANDIDATES = [
    (dx, dy) for dx in CANDIDATE_OFFSETS_PT for dy in CANDIDATE_OFFSETS_PT if (dx, dy) != (0, 0)
]
SWEEPS = 6                 # one greedy pass, then five refinement passes
PLACEMENT_ATTEMPTS = 12    # greedy restarts with the dominated group shuffled; cleanest kept

# Cost weights. Hard collisions dominate; distance and side only break ties.
W_LABEL = 1000.0
W_MARKER = 800.0
W_HULL = 800.0
W_STAIR = 300.0
W_FLOOR = 150.0
W_FIXED = 1500.0           # legend and disqualified note
W_OUTSIDE = 3000.0
W_LEADER_BOX = 400.0
W_LEADER_LEADER = 1200.0
W_LEADER_MARKER = 400.0
W_LEADER_LINE = 800.0
W_SIDE = 60.0              # supported vertices prefer above, dents prefer below
W_DISTANCE = 1.0           # per point of leader length


def _palette(theme: str) -> dict[str, str]:
    if theme == "exoloom":
        return {
            "bg_fig": "#070814",
            "bg_axes": "#0d0f22",
            "grid": "#1f2444",
            "text": "#ffffff",
            "text_secondary": "#a5b4fc",
            "hull": "#00f0ff",
            "hull_glow": "#00f0ff",
            "point_face": "#ffffff",
            "point_edge": "#00f0ff",
            "dominated": "#94a3b8",
            "dominated_leader": "#64748b",
            "subfloor": "#ef4444",
            "floor": "#f59e0b",
            "band": "#dc2626",
            "box_bg": "#0b0d22",
            "box_edge": "#38bdf8",
            "dent": "#ec4899",
            "dent_text": "#f472b6",
            "band": "#a3e635",
            "band_text": "#bef264",
        }
    return {
        "bg_fig": "#ffffff",
        "bg_axes": "#fbfbfd",
        "grid": "#e2e8f0",
        "text": "#0f172a",
        "text_secondary": "#475569",
        "hull": "#0284c7",
        "hull_glow": "#38bdf8",
        "point_face": "#ffffff",
        "point_edge": "#0369a1",
        "dominated": "#475569",
        "dominated_leader": "#94a3b8",
        "subfloor": "#dc2626",
        "floor": "#d97706",
        "band": "#fee2e2",
        "box_bg": "#ffffff",
        "box_edge": "#0284c7",
        "dent": "#be185d",
        "dent_text": "#9d174d",
        "band": "#65a30d",
        "band_text": "#3f6212",
    }


@dataclass
class _Label:
    """A model's callout: what it says, how it is drawn, and where it was placed."""
    x: float
    y: float
    text: str
    name: str                      # plain name, used in --check-layout messages
    fontsize: float
    bold: bool
    color: str
    alpha: float
    arrow: dict
    pref_side: int = 0             # +1 keep above the marker, -1 keep below, 0 either
    boxed: bool = False
    box_pad: float = 0.0           # boxstyle pad, in font-size units
    box_bg: str = ""
    box_edge: str = ""
    box_lw: float = 1.0
    text_px: tuple = (0.0, 0.0)
    pad_px: float = 0.0
    anchor_px: tuple = (0.0, 0.0)
    choice: Optional[tuple] = None  # (dx_pt, dy_pt, ha, va)
    annotation: object = None


@dataclass
class _Context:
    """What --check-layout needs from a built figure."""
    ax: object
    labels: list
    hull_line: object
    stair_line: object
    floor_value: float
    watermark_ys: list
    wm_texts: list
    legend: object
    disq_text: object


def _metric_label(metric: Optional[str]) -> str:
    if metric == "elo-dswe-lcb":
        return "Composite of LMSYS ELO, DeepSWE and LiveCodeBench (0-100, inputs not yet audited)"
    return "Artificial Analysis Intelligence Index (v5.0, 0-100)"


COST_TITLES = {"blended": "Blended Token Cost", "task": "Cost per Task", "openrouter": "OpenRouter List Price", "openrouter_actual": "OpenRouter Price Paid"}
COST_AXIS_LABELS = {
    "blended": "Blended Price per 1 Million Tokens (USD, Log Scale: 3:1 In/Out Ratio)",
    "task": "AA Cost per Intelligence Index Task (USD, Weighted Average, Log Scale)",
    "openrouter": "OpenRouter List Price, Blended per 1 Million Tokens (USD, Log Scale: 3:1 In/Out Ratio)",
    "openrouter_actual": "OpenRouter Actual Price Paid (Traffic-Weighted), Blended per 1 Million Tokens (USD, Log Scale: 3:1 In/Out Ratio)",
}


def _metric_title(metric: Optional[str], basis: str = "blended") -> str:
    if metric == "elo-dswe-lcb":
        return "LLM Frontier: ELO, DeepSWE and LiveCodeBench Composite vs. Blended Token Cost"
    return f"LLM Frontier: Artificial Analysis Intelligence Index vs. {COST_TITLES[basis]}"


def _fmt_cost(val: float) -> str:
    return f"${val:.3f}" if val < 0.05 else f"${val:.2f}"


def _frontier_display_name(name: str) -> str:
    """Frontier callouts use the database name as-is; effort variants differ per row."""
    return name


def _bbox_tuple(bbox) -> tuple[float, float, float, float]:
    return (float(bbox.x0), float(bbox.y0), float(bbox.x1), float(bbox.y1))


def _measure(fig, renderer, text: str, fontsize: float, bold: bool) -> tuple[float, float]:
    artist = fig.text(0, 0, text, fontsize=fontsize, fontweight="bold" if bold else "normal", parse_math=False)
    box = artist.get_window_extent(renderer=renderer)
    artist.remove()
    return float(box.width), float(box.height)


def _step_post_vertices(xy: np.ndarray) -> np.ndarray:
    """Vertices of a where='post' step path through the given data points, as matplotlib draws it."""
    if len(xy) < 2:
        return xy
    out = [xy[0]]
    for prev, nxt in zip(xy[:-1], xy[1:]):
        out.append([nxt[0], prev[1]])
        out.append(nxt)
    return np.array(out)


def _polyline_samples(points_px: np.ndarray, step_px: float = 4.0) -> np.ndarray:
    """Points sampled along straight display-space segments, as drawn."""
    pieces = []
    for a, b in zip(points_px[:-1], points_px[1:]):
        n = max(2, int(np.hypot(*(b - a)) / step_px) + 1)
        t = np.linspace(0.0, 1.0, n)[:, None]
        pieces.append(a + t * (b - a))
    return np.vstack(pieces) if pieces else np.zeros((0, 2))


def _text_box(anchor, dx: float, dy: float, ha: str, va: str, w: float, h: float):
    ax_px, ay_px = anchor
    if ha == "left":
        x0 = ax_px + dx
    elif ha == "right":
        x0 = ax_px + dx - w
    else:
        x0 = ax_px + dx - w / 2
    if va == "bottom":
        y0 = ay_px + dy
    elif va == "top":
        y0 = ay_px + dy - h
    else:
        y0 = ay_px + dy - h / 2
    return x0, y0, x0 + w, y0 + h


def _leader(box, anchor) -> tuple[float, float, float, float]:
    """Segment from the box edge facing the anchor (where the arrow starts) to the anchor."""
    x0, y0, x1, y1 = box
    ax_px, ay_px = anchor
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = ax_px - cx, ay_px - cy
    t = 1.0
    if dx > 0:
        t = min(t, (x1 - cx) / dx)
    elif dx < 0:
        t = min(t, (x0 - cx) / dx)
    if dy > 0:
        t = min(t, (y1 - cy) / dy)
    elif dy < 0:
        t = min(t, (y0 - cy) / dy)
    t = max(t, 0.0)
    return cx + t * dx, cy + t * dy, ax_px, ay_px


def _point_segment_distance(points: np.ndarray, seg) -> np.ndarray:
    x1, y1, x2, y2 = seg
    vx, vy = x2 - x1, y2 - y1
    length2 = vx * vx + vy * vy
    if length2 == 0.0:
        return np.hypot(points[:, 0] - x1, points[:, 1] - y1)
    t = np.clip(((points[:, 0] - x1) * vx + (points[:, 1] - y1) * vy) / length2, 0.0, 1.0)
    return np.hypot(points[:, 0] - (x1 + t * vx), points[:, 1] - (y1 + t * vy))


def _orient(ax_, ay_, bx, by, cx, cy):
    return (bx - ax_) * (cy - ay_) - (by - ay_) * (cx - ax_)


def _segments_cross(seg, others: np.ndarray) -> np.ndarray:
    """Proper crossings between one segment and an (k, 4) array of segments."""
    px1, py1, px2, py2 = seg
    if others.size == 0:
        return np.zeros(0, dtype=bool)
    qx1, qy1, qx2, qy2 = others[:, 0], others[:, 1], others[:, 2], others[:, 3]
    d1 = _orient(qx1, qy1, qx2, qy2, px1, py1)
    d2 = _orient(qx1, qy1, qx2, qy2, px2, py2)
    d3 = _orient(px1, py1, px2, py2, qx1, qy1)
    d4 = _orient(px1, py1, px2, py2, qx2, qy2)
    return (d1 * d2 < 0) & (d3 * d4 < 0)


def _segment_hits_box(seg, box, gap: float = 2.0) -> bool:
    sx, sy, ex, ey = seg
    x0, y0, x1, y1 = box
    t = np.linspace(0.0, 1.0, 64)
    px_ = sx + t * (ex - sx)
    py_ = sy + t * (ey - sy)
    return bool(np.any((px_ >= x0 - gap) & (px_ <= x1 + gap) & (py_ >= y0 - gap) & (py_ <= y1 + gap)))


def _leader_hits_line(points: np.ndarray, leader, anchor, skip_px: float, clearance_px: float) -> bool:
    """True if a leader passes a line's samples, ignoring the line right at its own marker."""
    if points.size == 0:
        return False
    close = _point_segment_distance(points, leader) < clearance_px
    away = np.hypot(points[:, 0] - anchor[0], points[:, 1] - anchor[1]) > skip_px
    return bool(np.any(close & away))


def _count_points_in_box(points: np.ndarray, box, buffer: float) -> int:
    if points.size == 0:
        return 0
    x0, y0, x1, y1 = box
    inside = (
        (points[:, 0] >= x0 - buffer) & (points[:, 0] <= x1 + buffer)
        & (points[:, 1] >= y0 - buffer) & (points[:, 1] <= y1 + buffer)
    )
    return int(np.count_nonzero(inside))


def _boxes_overlap(a, b, gap: float) -> bool:
    return bool(a[0] < b[2] + gap and a[2] > b[0] - gap and a[1] < b[3] + gap and a[3] > b[1] - gap)


def _point_box_distance(p, box) -> float:
    x0, y0, x1, y1 = box
    dx = max(x0 - p[0], p[0] - x1, 0.0)
    dy = max(y0 - p[1], p[1] - y1, 0.0)
    return float(np.hypot(dx, dy))


def _place_labels(
    labels: list[_Label],
    obstacles: dict,
    dpi: int,
    order: Optional[list[int]] = None,
) -> tuple[list[tuple], float]:
    """Pick one offset per callout, greedily in `order` and then refined. Returns (choices, residual cost)."""
    s = dpi / 72.0
    n = len(labels)
    order = list(range(n)) if order is None else order
    radius = MARKER_RADIUS_PT * s
    margin = EDGE_MARGIN_PT * s
    markers = obstacles["markers"]
    hull = obstacles["hull"]
    stair = obstacles["stair"]
    hlines = [obstacles["floor_y"]] + list(obstacles.get("watermark_ys", []))
    fixed = obstacles["fixed"]
    axes_box = obstacles["axes"]
    boxes = np.zeros((n, 4))
    leaders = np.zeros((n, 4))
    placed = np.zeros(n, dtype=bool)

    def geometry(i: int, cand: tuple):
        lab = labels[i]
        dx, dy = cand
        ha = "left" if dx > 0 else ("right" if dx < 0 else "center")
        va = "bottom" if dy > 0 else ("top" if dy < 0 else "center")
        w, h = lab.text_px
        x0, y0, x1, y1 = _text_box(lab.anchor_px, dx * s, dy * s, ha, va, w, h)
        p = lab.pad_px
        box = (x0 - p, y0 - p, x1 + p, y1 + p)
        return ha, va, box, _leader(box, lab.anchor_px)

    def cost(i: int, cand: tuple, box, leader, others: np.ndarray) -> float:
        lab = labels[i]
        x0, y0, x1, y1 = box
        total = 0.0
        if others.any():
            ob = boxes[others]
            hit = (
                (ob[:, 0] < x1 + LABEL_GAP_PX) & (ob[:, 2] > x0 - LABEL_GAP_PX)
                & (ob[:, 1] < y1 + LABEL_GAP_PX) & (ob[:, 3] > y0 - LABEL_GAP_PX)
            )
            total += W_LABEL * np.count_nonzero(hit)
        # Every marker counts, including the callout's own.
        dxm = np.maximum(np.maximum(x0 - markers[:, 0], markers[:, 0] - x1), 0.0)
        dym = np.maximum(np.maximum(y0 - markers[:, 1], markers[:, 1] - y1), 0.0)
        total += W_MARKER * np.count_nonzero(dxm * dxm + dym * dym < radius * radius)
        total += W_HULL * (_count_points_in_box(hull, box, HULL_CLEARANCE_PT * s) > 0)
        total += W_STAIR * (_count_points_in_box(stair, box, STAIR_CLEARANCE_PT * s) > 0)
        if any(y0 - LABEL_GAP_PX <= wy <= y1 + LABEL_GAP_PX for wy in hlines):
            total += W_FLOOR
        total += W_FIXED * sum(_boxes_overlap(box, fb, LABEL_GAP_PX) for fb in fixed)
        ax0, ay0, ax1, ay1 = axes_box
        if x0 < ax0 + margin or x1 > ax1 - margin or y0 < ay0 + margin or y1 > ay1 - margin:
            total += W_OUTSIDE
        sx, sy, ex, ey = leader
        total += W_DISTANCE * np.hypot(ex - sx, ey - sy) / s
        if lab.pref_side and cand[1] * lab.pref_side < 0:
            total += W_SIDE
        t = np.linspace(0.0, 1.0, 48)
        px_ = sx + t * (ex - sx)
        py_ = sy + t * (ey - sy)
        if others.any():
            ob = boxes[others]
            inside = (
                (px_[:, None] >= ob[None, :, 0] - 2.0) & (px_[:, None] <= ob[None, :, 2] + 2.0)
                & (py_[:, None] >= ob[None, :, 1] - 2.0) & (py_[:, None] <= ob[None, :, 3] + 2.0)
            )
            total += W_LEADER_BOX * np.count_nonzero(inside.any(axis=0))
            total += W_LEADER_LEADER * np.count_nonzero(_segments_cross(leader, leaders[others]))
            # The reverse case: other callouts' leaders must not run through this box.
            ol = leaders[others]
            ox = ol[:, 0:1] + t[None, :] * (ol[:, 2:3] - ol[:, 0:1])
            oy = ol[:, 1:2] + t[None, :] * (ol[:, 3:4] - ol[:, 1:2])
            through = ((ox >= x0 - 2.0) & (ox <= x1 + 2.0) & (oy >= y0 - 2.0) & (oy <= y1 + 2.0)).any(axis=1)
            total += W_LEADER_BOX * np.count_nonzero(through)
        near = np.hypot(markers[:, 0] - lab.anchor_px[0], markers[:, 1] - lab.anchor_px[1]) < 2.0 * radius
        others_markers = markers[(np.arange(n) != i) & ~near]
        total += W_LEADER_MARKER * np.count_nonzero(_point_segment_distance(others_markers, leader) < 0.8 * radius)
        total += W_LEADER_LINE * _leader_hits_line(hull, leader, lab.anchor_px, 2 * radius, LEADER_HULL_PT * s)
        total += W_LEADER_LINE * _leader_hits_line(stair, leader, lab.anchor_px, 2 * radius, LEADER_HULL_PT * s)
        return total

    choices: list = [None] * n
    for _ in range(SWEEPS):
        for i in order:
            others = placed.copy()
            others[i] = False
            best = None
            for cand in CANDIDATES:
                ha, va, box, leader = geometry(i, cand)
                c = cost(i, cand, box, leader, others)
                if best is None or c < best[0]:
                    best = (c, cand, ha, va, box, leader)
            _, cand, ha, va, box, leader = best
            choices[i] = (cand[0], cand[1], ha, va)
            boxes[i] = box
            leaders[i] = leader
            placed[i] = True
    # Joint repair: where two leaders still cross, search both callouts together.
    for _ in range(3):
        pair = None
        for i in range(n):
            for j in range(i + 1, n):
                if _segments_cross(leaders[i], leaders[j:j + 1])[0]:
                    pair = (i, j)
                    break
            if pair:
                break
        if pair is None:
            break
        i, j = pair
        best = None
        for ci in CANDIDATES:
            ha_i, va_i, box_i, leader_i = geometry(i, ci)
            boxes[i] = box_i
            leaders[i] = leader_i
            for cj in CANDIDATES:
                ha_j, va_j, box_j, leader_j = geometry(j, cj)
                boxes[j] = box_j
                leaders[j] = leader_j
                c = (cost(i, ci, box_i, leader_i, np.arange(n) != i)
                     + cost(j, cj, box_j, leader_j, np.arange(n) != j))
                if best is None or c < best[0]:
                    best = (c, (ci[0], ci[1], ha_i, va_i), box_i, leader_i,
                            (cj[0], cj[1], ha_j, va_j), box_j, leader_j)
        _, choices[i], boxes[i], leaders[i], choices[j], boxes[j], leaders[j] = best
    # Residual cost of the final layout: every callout scored against all the others.
    residual = 0.0
    for i in range(n):
        residual += cost(i, (choices[i][0], choices[i][1]), boxes[i], leaders[i], np.arange(n) != i)
    return choices, residual


def _annotate(ax, lab: _Label):
    dx, dy, ha, va = lab.choice
    extra = {}
    if lab.boxed:
        extra["bbox"] = dict(
            boxstyle=f"round,pad={lab.box_pad}",
            facecolor=lab.box_bg,
            edgecolor=lab.box_edge,
            linewidth=lab.box_lw,
            alpha=0.98,
        )
    return ax.annotate(
        lab.text,
        xy=(lab.x, lab.y),
        xytext=(dx, dy),
        textcoords="offset points",
        ha=ha,
        va=va,
        fontsize=lab.fontsize,
        fontweight="bold" if lab.bold else "normal",
        color=lab.color,
        alpha=lab.alpha,
        arrowprops=dict(lab.arrow),
        zorder=7,
        parse_math=False,
        **extra,
    )


def build_figure(
    analysis: ParetoAnalysis,
    theme: str = "exoloom",
    dpi: int = 300,
    title: Optional[str] = None,
):
    """Draw the frontier and place every callout. Returns (figure, context)."""
    frontier, dominated, sub_floor = analysis.solve()
    floor_val = analysis.floor_ability
    floor_id = analysis.floor_model_id
    pal = _palette(theme)
    s = dpi / 72.0

    # Expanded figure dimensions for a spacious layout
    fig, ax = plt.subplots(figsize=(15.5, 10.5), dpi=dpi)
    fig.patch.set_facecolor(pal["bg_fig"])
    ax.set_facecolor(pal["bg_axes"])
    fig.subplots_adjust(left=0.10, right=0.96, top=0.93, bottom=0.10)

    all_costs = [m.blended_cost for m in analysis.models]
    all_scores = [m.ability_score for m in analysis.models]
    min_cost = max(0.005, min(all_costs) * 0.50)
    max_cost = max(all_costs) * 1.65
    min_score = min(all_scores) - 4
    max_score = max(all_scores) + 8

    # Scales and limits come first, so every transform used for placement is final.
    ax.set_xscale("log")
    ax.set_xlim(min_cost, max_cost)
    ax.set_ylim(min_score, max_score)
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: f"${v:g}"))
    ax.tick_params(colors=pal["text_secondary"], labelsize=9.5)
    for side in ("bottom", "top", "left", "right"):
        ax.spines[side].set_color(pal["grid"])
    ax.grid(True, which="major", color=pal["grid"], linestyle="-", linewidth=0.7, alpha=0.65)
    ax.grid(True, which="minor", color=pal["grid"], linestyle=":", linewidth=0.4, alpha=0.4)

    # 1. Disqualified band and the ability floor
    ax.axhspan(min_score - 10, floor_val, color=pal["band"], alpha=0.10 if theme == "exoloom" else 0.40, zorder=1)
    ax.axhline(
        floor_val,
        color=pal["floor"],
        linestyle="--",
        linewidth=1.75,
        alpha=0.9,
        zorder=3,
        label=f"Ability Floor ({floor_id} = {floor_val:.1f} pts)",
    )

    # 2. Models below the floor
    for k, m in enumerate(sub_floor):
        ax.scatter(
            m.blended_cost,
            m.ability_score,
            color=pal["subfloor"],
            s=75,
            marker="x",
            linewidth=2.2,
            alpha=0.85,
            zorder=4,
            label="Below Floor (Disqualified)" if k == 0 else "",
        )

    # 3. Dominated feasible models
    for k, m in enumerate(dominated):
        ax.scatter(
            m.blended_cost,
            m.ability_score,
            color=pal["dominated"],
            s=70,
            marker="o",
            facecolors="none",
            edgecolors=pal["dominated"],
            linewidth=1.5,
            alpha=0.65,
            zorder=4,
            label="Dominated (Sub-optimal)" if k == 0 else "",
        )

    # 4. Frontier: discrete staircase, convex hull, and both vertex kinds
    supported = [m for m in frontier if m.status == "FRONTIER_SUPPORTED"]
    unsupported = [m for m in frontier if m.status == "FRONTIER_UNSUPPORTED"]
    stair_line = None
    if frontier:
        stair_line = ax.step(
            [m.blended_cost for m in frontier],
            [m.ability_score for m in frontier],
            where="post",
            color=pal["hull"],
            linestyle=":",
            linewidth=1.75,
            alpha=0.50,
            zorder=4,
            label="Discrete Model Staircase (No Routing)",
        )[0]
    hull_line = None
    if supported:
        hull_xs = [m.blended_cost for m in supported]
        hull_ys = [m.ability_score for m in supported]
        if theme == "exoloom":
            ax.plot(hull_xs, hull_ys, color=pal["hull_glow"], linewidth=7.0, alpha=0.20, zorder=4)
        hull_line = ax.plot(
            hull_xs,
            hull_ys,
            color=pal["hull"],
            linewidth=2.8,
            alpha=0.95,
            zorder=5,
            label="Upper Convex Hull (Supported / Router Envelope)",
        )[0]
    for m in supported:
        ax.scatter(
            m.blended_cost,
            m.ability_score,
            s=140,
            color=pal["point_edge"],
            edgecolors=pal["point_face"],
            linewidth=2.2,
            zorder=6,
        )
    for k, m in enumerate(unsupported):
        ax.scatter(
            m.blended_cost,
            m.ability_score,
            s=120,
            marker="D",
            color=pal["dent"],
            edgecolors=pal["point_face"],
            linewidth=1.8,
            zorder=6,
            label="Unsupported Pareto (Beaten by Router Blend)" if k == 0 else "",
        )

    legend = ax.legend(
        loc="upper left",
        frameon=True,
        facecolor=pal["box_bg"],
        edgecolor=pal["box_edge"],
        fontsize=9,
        labelcolor=pal["text"],
    )
    legend.get_frame().set_alpha(0.95)

    disq_text = ax.text(
        min_cost * 1.15,
        floor_val - 2.8,
        f"◄ DISQUALIFIED REGION: Below {floor_id} baseline",
        color=pal["floor"],
        fontsize=8.5,
        fontweight="bold",
        alpha=0.85,
        parse_math=False,
    )

    # Watermarks: reference levels that are drawn, not plotted as model points.
    watermark_ys: list = []
    wm_texts: list = []
    for wm in (r for r in analysis.config["models"] if r.get("watermark")):
        y = float(wm["scores"]["artificial_analysis_quality"])
        ax.axhline(y, color=pal["text_secondary"], linestyle=":", linewidth=1.2, alpha=0.7, zorder=2)
        wm_texts.append(ax.text(0.005, y, wm.get("watermark_label", wm["name"]), transform=ax.get_yaxis_transform(),
                                ha="left", va="bottom", fontsize=8.0, color=pal["text_secondary"], alpha=0.9,
                                parse_math=False, zorder=3))
        watermark_ys.append(float(ax.transData.transform((min_cost, y))[1]))
    # Performance bands: shaded around one model's AA score. Half-width is AA's whole-point rounding.
    for band in analysis.config.get("performance_bands", []):
        bm = next(r for r in analysis.config["models"] if r["id"] == band["model_id"])
        y = float(bm["scores"]["artificial_analysis_quality"])
        half = float(band.get("half_width", 0.5))
        ax.axhspan(y - half, y + half, color=pal["band"], alpha=0.14 if theme == "exoloom" else 0.22, zorder=2)
        wm_texts.append(ax.text(
            0.985, y + half,
            f"{str(band.get('role', '')).upper()} band" + (f" (k-means center {float(band['centroid']):.2f}; cluster {float(band['cluster_min']):g}-{float(band['cluster_max']):g}, n={int(band['cluster_size'])})" if band.get('method') == 'kmeans' else "") + f" — {bm['name']}: AA {y:g} (±{half:g})" + (" — unpriced" if bm['id'] in analysis.unpriced else ""),
            transform=ax.get_yaxis_transform(), ha="right", va="bottom", fontsize=8.0,
            color=pal["band_text"], alpha=0.95, parse_math=False, zorder=3))
    ax.set_title(
        title or _metric_title(analysis.metric, analysis.cost_basis),
        fontsize=14,
        fontweight="bold",
        color=pal["text"],
        pad=18,
        loc="left",
    )
    ax.set_xlabel(
        COST_AXIS_LABELS[analysis.cost_basis],
        fontsize=10.5,
        color=pal["text_secondary"],
        labelpad=10,
    )
    ax.set_ylabel(
        _metric_label(analysis.metric),
        fontsize=10.5,
        color=pal["text_secondary"],
        labelpad=18,
    )

    # Fixed obstacles need their final on-canvas extent, so lay out once before placing callouts.
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fixed = [
        _bbox_tuple(legend.get_window_extent(renderer)),
        _bbox_tuple(disq_text.get_window_extent(renderer)),
        *[_bbox_tuple(t.get_window_extent(renderer)) for t in wm_texts],
    ]

    labels: list[_Label] = []
    unit = analysis.cost_unit
    # Supported vertices that share one point (an exact tie) get one callout listing all of them.
    supported_groups: dict = {}
    for m in sorted(supported, key=lambda v: v.blended_cost):
        supported_groups.setdefault((round(m.blended_cost, 6), round(m.ability_score, 6)), []).append(m)
    for group in supported_groups.values():
        m = max(group, key=lambda g: g.marginal_roi is not None)
        name = "\n".join(_frontier_display_name(g.name) for g in group)
        roi_tag = f" [+{m.marginal_roi:.1f} pts/$]" if m.marginal_roi else " [Anchor]"
        labels.append(_Label(
            x=m.blended_cost,
            y=m.ability_score,
            text=f"{name}\n{_fmt_cost(m.blended_cost)}{unit}{roi_tag}",
            name=name,
            fontsize=8.8,
            bold=True,
            color=pal["text"],
            alpha=1.0,
            arrow=dict(arrowstyle="-|>", color=pal["text"], lw=1.0, alpha=0.85,
                       mutation_scale=11, shrinkA=2, shrinkB=8),
            pref_side=1,
            boxed=True,
            box_pad=0.36,
            box_bg=pal["box_bg"],
            box_edge=pal["box_edge"],
            box_lw=1.2,
        ))
    for m in sorted(unsupported, key=lambda v: v.blended_cost):
        blend_tag = (
            f"[Router: {m.router_blend_ability:.1f} vs {m.ability_score:.1f}]"
            if m.router_blend_ability else "[Beaten by Router]"
        )
        labels.append(_Label(
            x=m.blended_cost,
            y=m.ability_score,
            text=f"{m.name} ({_fmt_cost(m.blended_cost)}{unit})\n{blend_tag}",
            name=m.name,
            fontsize=8.0,
            bold=True,
            color=pal["dent_text"],
            alpha=1.0,
            arrow=dict(arrowstyle="-|>", color=pal["dent"], lw=1.0, alpha=0.9,
                       mutation_scale=10, shrinkA=2, shrinkB=7),
            pref_side=-1,
            boxed=True,
            box_pad=0.28,
            box_bg=pal["box_bg"],
            box_edge=pal["dent"],
            box_lw=1.0,
        ))
    # Dominated models that share one point get a single callout listing all of them.
    dominated_groups: dict = {}
    for m in sorted(dominated, key=lambda v: -v.ability_score):
        dominated_groups.setdefault((round(m.blended_cost, 6), round(m.ability_score, 6)), []).append(m)
    for group in dominated_groups.values():
        m = group[0]
        for g in group:
            labels.append(_Label(
                x=m.blended_cost,
                y=m.ability_score,
                text=f"{g.name} ({_fmt_cost(m.blended_cost)}{unit})",
                name=g.name,
                fontsize=7.3,
                bold=False,
                color=pal["dominated"],
                alpha=0.9,
                arrow=dict(arrowstyle="-", color=pal["dominated_leader"], lw=0.7, alpha=0.8,
                           shrinkA=2, shrinkB=5),
            ))
    for m in sub_floor:
        labels.append(_Label(
            x=m.blended_cost,
            y=m.ability_score,
            text=f"{m.name}\n(-{floor_val - m.ability_score:.1f} pts)",
            name=m.name,
            fontsize=8.5,
            bold=False,
            color=pal["subfloor"],
            alpha=0.9,
            arrow=dict(arrowstyle="-", color=pal["subfloor"], lw=0.8, alpha=0.6,
                       shrinkA=2, shrinkB=4),
        ))

    for lab in labels:
        lab.text_px = _measure(fig, renderer, lab.text, lab.fontsize, lab.bold)
        lab.pad_px = lab.box_pad * lab.fontsize * s if lab.boxed else 0.0
        lab.anchor_px = tuple(ax.transData.transform((lab.x, lab.y)))

    obstacles = {
        "markers": np.array([lab.anchor_px for lab in labels]),
        "hull": _polyline_samples(ax.transData.transform(hull_line.get_xydata()))
        if hull_line is not None else np.zeros((0, 2)),
        "stair": _polyline_samples(ax.transData.transform(_step_post_vertices(stair_line.get_xydata())))
        if stair_line is not None else np.zeros((0, 2)),
        "floor_y": float(ax.transData.transform((min_cost, floor_val))[1]),
        "watermark_ys": watermark_ys,
        "fixed": fixed,
        "axes": _bbox_tuple(ax.get_window_extent(renderer)),
    }
    # Greedy placement depends on the order it commits labels in, so retry with the
    # dominated group shuffled and keep the layout with the lowest residual cost.
    rng = np.random.default_rng(7)
    start = len(supported_groups) + len(unsupported)
    end = start + sum(len(g) for g in dominated_groups.values())
    choices, residual = None, None
    for attempt in range(PLACEMENT_ATTEMPTS):
        order = list(range(len(labels)))
        if attempt:
            order[start:end] = [int(k) for k in rng.permutation(np.arange(start, end))]
        trial, trial_cost = _place_labels(labels, obstacles, dpi, order)
        if residual is None or trial_cost < residual:
            choices, residual = trial, trial_cost
    for lab, choice in zip(labels, choices):
        lab.choice = choice
        lab.annotation = _annotate(ax, lab)

    ctx = _Context(
        ax=ax,
        labels=labels,
        hull_line=hull_line,
        stair_line=stair_line,
        floor_value=floor_val,
        watermark_ys=watermark_ys,
        wm_texts=wm_texts,
        legend=legend,
        disq_text=disq_text,
    )
    return fig, ctx


def find_layout_issues(fig, ctx: _Context) -> list[str]:
    """Re-measure the rendered callouts and list every collision that is left."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    ax = ctx.ax
    s = fig.dpi / 72.0
    radius = MARKER_RADIUS_PT * s
    margin = EDGE_MARGIN_PT * s

    names, boxes, anchors = [], [], []
    for lab in ctx.labels:
        patch = lab.annotation.get_bbox_patch()
        if patch is not None:
            bb = patch.get_window_extent(renderer)
        else:
            bb = Text.get_window_extent(lab.annotation, renderer)  # text only, not the arrow
        names.append(lab.name)
        boxes.append(_bbox_tuple(bb))
        anchors.append(tuple(ax.transData.transform((lab.x, lab.y))))
    B = np.array(boxes)
    A = np.array(anchors)
    n = len(names)

    hull = (_polyline_samples(ax.transData.transform(ctx.hull_line.get_xydata()))
            if ctx.hull_line is not None else np.zeros((0, 2)))
    stair = (_polyline_samples(ax.transData.transform(_step_post_vertices(ctx.stair_line.get_xydata())))
             if ctx.stair_line is not None else np.zeros((0, 2)))
    floor_y = float(ax.transData.transform((ax.get_xlim()[0], ctx.floor_value))[1])
    fixed = [
        ("legend", _bbox_tuple(ctx.legend.get_window_extent(renderer))),
        ("disqualified note", _bbox_tuple(ctx.disq_text.get_window_extent(renderer))),
        *[("watermark", _bbox_tuple(t.get_window_extent(renderer))) for t in ctx.wm_texts],
    ]
    axes_box = _bbox_tuple(ax.get_window_extent(renderer))

    issues: list[str] = []
    for i in range(n):
        for j in range(i + 1, n):
            if _boxes_overlap(B[i], B[j], LABEL_GAP_PX):
                issues.append(f"label overlap: {names[i]} <-> {names[j]}")
    for i in range(n):
        for j in range(n):
            if _point_box_distance(A[j], B[i]) < radius:
                owner = "its own marker" if i == j else f"the marker of {names[j]}"
                issues.append(f"label {names[i]} covers {owner}")
    for i in range(n):
        b = B[i]
        if _count_points_in_box(hull, b, HULL_CLEARANCE_PT * s):
            issues.append(f"label touches the hull: {names[i]}")
        if _count_points_in_box(stair, b, STAIR_CLEARANCE_PT * s):
            issues.append(f"label touches the staircase: {names[i]}")
        if any(b[1] - LABEL_GAP_PX <= wy <= b[3] + LABEL_GAP_PX for wy in [floor_y] + list(ctx.watermark_ys)):
            issues.append(f"label crosses the ability floor: {names[i]}")
        for fname, fb in fixed:
            if _boxes_overlap(b, fb, LABEL_GAP_PX):
                issues.append(f"label overlaps the {fname}: {names[i]}")
        if (b[0] < axes_box[0] + margin or b[2] > axes_box[2] - margin
                or b[1] < axes_box[1] + margin or b[3] > axes_box[3] - margin):
            issues.append(f"label leaves the plot area: {names[i]}")

    leaders = np.array([_leader(B[i], A[i]) for i in range(n)])
    for i in range(n):
        for j in range(n):
            if j == i:
                continue
            if _segment_hits_box(leaders[i], B[j]):
                issues.append(f"leader of {names[i]} crosses label {names[j]}")
            same_point = np.hypot(*(A[j] - A[i])) < 2.0 * radius  # overlapping markers read as one point
            if not same_point and _point_segment_distance(A[j:j + 1], leaders[i])[0] < 0.8 * radius:
                issues.append(f"leader of {names[i]} passes the marker of {names[j]}")
        if _leader_hits_line(hull, leaders[i], A[i], 2 * radius, LEADER_HULL_PT * s):
            issues.append(f"leader of {names[i]} crosses the hull")
        if _leader_hits_line(stair, leaders[i], A[i], 2 * radius, LEADER_HULL_PT * s):
            issues.append(f"leader of {names[i]} crosses the staircase")
    for i in range(n):
        for j in range(i + 1, n):
            if _segments_cross(leaders[i], leaders[j:j + 1])[0]:
                issues.append(f"leaders cross: {names[i]} and {names[j]}")
    return issues


def _save(fig, output_path: Path, dpi: int) -> Path:
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=dpi, facecolor=fig.get_facecolor(), edgecolor="none")
    plt.close(fig)
    return output_path


def plot_pareto_frontier(
    analysis: ParetoAnalysis,
    output_path: Path,
    theme: str = "exoloom",
    dpi: int = 300,
    title: Optional[str] = None
) -> Path:
    fig, _ = build_figure(analysis, theme=theme, dpi=dpi, title=title)
    return _save(fig, output_path, dpi)


def main() -> int:
    parser = argparse.ArgumentParser(description="Render Publication-Grade Pareto Frontier Plot")
    parser.add_argument("--db", type=str, default=str(DB_PATH_DEFAULT), help="Path to models JSON database")
    parser.add_argument("--output", type=str, default="pareto_frontier.png", help="Target PNG file path")
    parser.add_argument("--theme", type=str, default="exoloom", choices=["exoloom", "paper"], help="Plot styling theme")
    parser.add_argument("--dpi", type=int, default=300, help="Resolution DPI")
    parser.add_argument(
        "--check-layout",
        action="store_true",
        help="Re-measure the rendered callouts and exit 1 if any label collision is left",
    )
    parser.add_argument(
        "--metric",
        type=str,
        default="aa",
        choices=["aa", "elo-dswe-lcb"],
        help="Ability axis: AA Intelligence Index, or ELO/DeepSWE/LiveCodeBench composite",
    )
    parser.add_argument(
        "--basis",
        type=str,
        default=None,
        choices=["blended", "task", "openrouter", "openrouter_actual"],
        help="Cost axis: AA cost per task, blended 3:1 $/M, or OpenRouter list price (default: database cost_basis)",
    )
    args = parser.parse_args()

    analysis = ParetoAnalysis(Path(args.db), metric=args.metric, cost_basis=args.basis)
    fig, ctx = build_figure(analysis, theme=args.theme, dpi=args.dpi)
    issues = find_layout_issues(fig, ctx) if args.check_layout else []
    out = _save(fig, Path(args.output), args.dpi)
    print(f"Generated Pareto Frontier plot: {out}")
    if args.check_layout:
        if issues:
            print(f"Layout check failed: {len(issues)} collision(s)")
            for line in issues:
                print(f"  - {line}")
            return 1
        print("Layout check passed: no label collisions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
