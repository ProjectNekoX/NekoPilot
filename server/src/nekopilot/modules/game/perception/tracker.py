"""Lightweight multi-frame Centroid + IoU object tracker for Game Automation (G2)."""

from __future__ import annotations

import math
from dataclasses import dataclass

from nekopilot.modules.game.perception.models import Detection


def _box_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = max(1, aw * ah + bw * bh - inter)
    return inter / float(union)


@dataclass
class _TrackState:
    track_id: str
    label: str
    bbox: tuple[int, int, int, int]
    center: tuple[int, int]
    missed_frames: int = 0


class CentroidTracker:
    """Assigns stable track_id across frames using label affinity, IoU overlap, and centroid proximity."""

    def __init__(self, *, max_distance_px: float = 120.0, max_missed_frames: int = 3) -> None:
        self.max_distance_px = max(10.0, float(max_distance_px))
        self.max_missed_frames = max(0, int(max_missed_frames))
        self._next_id = 1
        self._tracks: dict[str, _TrackState] = {}

    def reset(self) -> None:
        self._tracks.clear()
        self._next_id = 1

    def update(self, detections: list[Detection]) -> list[Detection]:
        if not detections:
            self._age_unmatched(set())
            return []

        matched_tracks: set[str] = set()
        out: list[Detection] = []

        for det in detections:
            best_tid: str | None = None
            best_cost = float("inf")
            for tid, tr in self._tracks.items():
                if tid in matched_tracks:
                    continue
                if tr.label.lower() != det.label.lower():
                    continue
                dist = math.hypot(tr.center[0] - det.center[0], tr.center[1] - det.center[1])
                iou = _box_iou(tr.bbox, det.bbox)
                if iou >= 0.15 or dist <= self.max_distance_px:
                    cost = dist - iou * 80.0
                    if cost < best_cost:
                        best_cost = cost
                        best_tid = tid

            if best_tid is None:
                best_tid = f"trk-{self._next_id}"
                self._next_id += 1

            self._tracks[best_tid] = _TrackState(
                track_id=best_tid,
                label=det.label,
                bbox=det.bbox,
                center=det.center,
                missed_frames=0,
            )
            matched_tracks.add(best_tid)
            out.append(det.model_copy(update={"track_id": best_tid}))

        self._age_unmatched(matched_tracks)
        return out

    def _age_unmatched(self, matched_tracks: set[str]) -> None:
        expired: list[str] = []
        for tid, tr in self._tracks.items():
            if tid not in matched_tracks:
                tr.missed_frames += 1
                if tr.missed_frames > self.max_missed_frames:
                    expired.append(tid)
        for tid in expired:
            self._tracks.pop(tid, None)
