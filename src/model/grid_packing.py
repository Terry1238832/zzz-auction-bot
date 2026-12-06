"""
12x10 Grid Packing & Dashed-Border Silhouette Deduction Solver
==============================================================
Encodes two critical hidden mechanics of ZZZ 3.4 Auction Tycoon:
  1. Auction boards are 12x10 (or room-configured R x C) packed strictly
     from top-to-bottom, left-to-right with zero gaps between items.
  2. Dashed-border objects indicate the top-most, left-most tile(s) of
     an item's silhouette, letting us mathematically eliminate impossible
     (W, H) shapes from the 9 valid catalog shapes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .catalog import VALID_SHAPES


@dataclass
class DashedSlot:
    """A partially revealed dashed-border anchor on the 12x10 grid."""
    row: int              # 0-indexed top-most row
    col: int              # 0-indexed left-most col
    min_w: int = 1
    min_h: int = 1
    max_w: Optional[int] = None
    max_h: Optional[int] = None


@dataclass
class PlacedRect:
    """A fully known item rectangle on the grid."""
    row: int
    col: int
    w: int
    h: int


class GridPackingSolver:
    """Deduces feasible shapes and total occupied tile bounds from grid geometry."""

    def __init__(self, rows: int = 12, cols: int = 10):
        self.rows = rows
        self.cols = cols
        self.total_capacity = rows * cols

    def deduce_dashed_shapes(
        self,
        slot: DashedSlot,
        known_rects: Sequence[PlacedRect] = (),
        other_anchors: Sequence[Tuple[int, int]] = (),
    ) -> List[str]:
        """
        Given a dashed top-left anchor at (row, col), compute the EXACT subset of
        valid catalog shapes 'WxH' that can fit without colliding with walls,
        known rectangles, or other item anchors.
        """
        # Mark occupied cells from known rectangles and other anchors
        blocked: Set[Tuple[int, int]] = set()
        for r in known_rects:
            for rr in range(r.row, r.row + r.h):
                for cc in range(r.col, r.col + r.w):
                    blocked.add((rr, cc))
        for ar, ac in other_anchors:
            if (ar, ac) != (slot.row, slot.col):
                blocked.add((ar, ac))

        feasible: List[str] = []
        for w, h in VALID_SHAPES:
            if w < slot.min_w or h < slot.min_h:
                continue
            if slot.max_w is not None and w > slot.max_w:
                continue
            if slot.max_h is not None and h > slot.max_h:
                continue
            if slot.col + w > self.cols or slot.row + h > self.rows:
                continue
            collision = False
            for rr in range(slot.row, slot.row + h):
                for cc in range(slot.col, slot.col + w):
                    if (rr, cc) in blocked:
                        collision = True
                        break
                if collision:
                    break
            if not collision:
                feasible.append(f"{w}x{h}")
        return feasible

    def estimate_occupied_tiles(
        self,
        known_rects: Sequence[PlacedRect],
        dashed_slots: Sequence[DashedSlot] = (),
        bottom_most_row_exclusive: Optional[int] = None,
        right_most_col_exclusive: Optional[int] = None,
        explicit_total_tiles: Optional[int] = None,
        room_default_range: Tuple[int, int] = (94, 116),
        board_fully_segmented: bool = False,
    ) -> Tuple[int, int, float]:
        """
        Estimate (T_min, T_max, T_hat) total occupied tiles on the 12x10 board.

        Because items pack tightly from top-to-bottom, left-to-right with zero gaps:
        - If all items are revealed as known_rects (and no hidden remainder), T is exact!
        - If the board is only PARTIALLY revealed, `bottom_most_row_exclusive` is strictly
          a LOWER BOUND on occupied tiles (unrevealed items may still sit below it!), NEVER
          an upper bound! Only cap `t_max = rmax * cmax` when `board_fully_segmented=True`
          or when the rows above `rmax` are mostly revealed (>=75%).
        """
        if explicit_total_tiles is not None and explicit_total_tiles > 0:
            t = min(self.total_capacity, int(explicit_total_tiles))
            return t, t, float(t)

        known_area = sum(r.w * r.h for r in known_rects)

        # Compute min/max area contributed by dashed slots
        dashed_min = 0
        dashed_max = 0
        anchors = [(d.row, d.col) for d in dashed_slots]
        for d in dashed_slots:
            shapes = self.deduce_dashed_shapes(d, known_rects, anchors)
            if shapes:
                areas = [int(s.split("x")[0]) * int(s.split("x")[1]) for s in shapes]
                dashed_min += min(areas)
                dashed_max += max(areas)
            else:
                dashed_min += 1
                dashed_max += 4

        # Check bottom-most / rightmost occupied geometry
        if bottom_most_row_exclusive is not None:
            rmax = min(self.rows, max(1, bottom_most_row_exclusive))
            cmax = min(self.cols, right_most_col_exclusive or self.cols)
            geom_min = (rmax - 1) * cmax + 1
            if board_fully_segmented or (known_area >= int(0.75 * rmax * cmax)):
                t_min = max(known_area + dashed_min, geom_min)
                t_max = min(self.total_capacity, rmax * cmax)
            else:
                # Partially revealed board: never cap t_max below room_default_range[1]!
                t_min = max(known_area + dashed_min, geom_min, room_default_range[0])
                t_max = min(self.total_capacity, max(t_min, room_default_range[1]))
            t_hat = 0.5 * (t_min + t_max)
            return int(t_min), int(t_max), float(t_hat)

        if known_rects and not dashed_slots and known_area >= int(0.70 * self.total_capacity):
            # Nearly full board already mapped directly!
            t_min = known_area
            # Could have up to a few trailing unmapped tiles at bottom
            max_r = max(r.row + r.h for r in known_rects)
            t_max = min(self.total_capacity, max(known_area, max_r * self.cols))
            t_hat = float(known_area) if t_max - t_min <= 4 else 0.7 * t_min + 0.3 * t_max
            return int(t_min), int(t_max), float(t_hat)

        # Fallback: combine known area with room empirical prior
        t_min = max(known_area + dashed_min, room_default_range[0])
        t_max = min(self.total_capacity, max(t_min, room_default_range[1]))
        t_hat = 0.5 * (t_min + t_max)
        return int(t_min), int(t_max), float(t_hat)
