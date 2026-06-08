
"""Marker persistence and marker-session logic."""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional, Tuple


@dataclass
class MarkerState:
    audio_path: str
    verses_expected: int
    boundaries: List[float]  # seconds, sorted, includes 0.0
    # How to label the FIRST segment (0.0 -> first boundary)
    # Options: "001" (default), "000", "basmalah"
    first_segment: str = "001"
    created_at: float = 0.0
    updated_at: float = 0.0
    last_position: float = 0.0   # playback position on last quit

    @staticmethod
    def new(audio_path: str, verses_expected: int) -> "MarkerState":
        now = time.time()
        return MarkerState(
            audio_path=os.path.abspath(audio_path),
            verses_expected=verses_expected,
            boundaries=[0.0],
            first_segment="001",
            created_at=now,
            updated_at=now,
            last_position=0.0,
        )


class MarkerStore:
    """JSON persistence for boundary markers with backup rotation."""

    MAX_BACKUPS = 5

    def __init__(self, marker_file: Path):
        self.marker_file = marker_file

    def load_or_create(self, audio_path: str, verses_expected: int) -> tuple[MarkerState, bool]:
        if self.marker_file.exists():
            state = self.load()
            state.audio_path = os.path.abspath(audio_path)
            if verses_expected:
                state.verses_expected = verses_expected
            return state, False
        state = MarkerState.new(audio_path, verses_expected)
        self.save(state)
        return state, True

    def load(self) -> MarkerState:
        data = json.loads(self.marker_file.read_text(encoding="utf-8"))
        return MarkerState(
            audio_path=data["audio_path"],
            verses_expected=int(data.get("verses_expected", 78)),
            boundaries=list(map(float, data.get("boundaries", [0.0]))),
            first_segment=str(data.get("first_segment", "001")),
            created_at=float(data.get("created_at", time.time())),
            updated_at=float(data.get("updated_at", time.time())),
            last_position=float(data.get("last_position", 0.0)),
        )

    def save(self, state: MarkerState) -> None:
        state.updated_at = time.time()
        tmp = self.marker_file.with_suffix(self.marker_file.suffix + ".tmp")
        tmp.write_text(json.dumps(asdict(state), ensure_ascii=False, indent=2), encoding="utf-8")

        # Backup rotation before replacing
        if self.marker_file.exists():
            self._rotate_backups()

        tmp.replace(self.marker_file)

    def _rotate_backups(self) -> None:
        """Keep up to MAX_BACKUPS of the marker file."""
        base = str(self.marker_file)
        for i in range(self.MAX_BACKUPS - 1, 0, -1):
            old = f"{base}.bak.{i}"
            new = f"{base}.bak.{i+1}"
            if os.path.exists(old):
                shutil.move(old, new)
        first_backup = f"{base}.bak.1"
        if os.path.exists(base):
            shutil.copy2(base, first_backup)


class UndoRedo:
    """Simple snapshot-based undo/redo for boundaries with max stack size."""

    MAX_STACK = 50

    def __init__(self):
        self.undo_stack: List[List[float]] = []
        self.redo_stack: List[List[float]] = []

    def push(self, boundaries: List[float]) -> None:
        self.undo_stack.append(list(boundaries))
        if len(self.undo_stack) > self.MAX_STACK:
            self.undo_stack.pop(0)  # remove oldest
        self.redo_stack.clear()

    def undo(self, current: List[float]) -> Optional[List[float]]:
        if not self.undo_stack:
            return None
        self.redo_stack.append(list(current))
        return self.undo_stack.pop()

    def redo(self, current: List[float]) -> Optional[List[float]]:
        if not self.redo_stack:
            return None
        self.undo_stack.append(list(current))
        return self.redo_stack.pop()

    def is_full(self) -> bool:
        return len(self.undo_stack) >= self.MAX_STACK


class VerseSession:
    def __init__(self, state: MarkerState):
        self.state = state
        self._normalize()

        if self.state.first_segment not in ("000", "basmalah", "001"):
            self.state.first_segment = "001"

    @property
    def boundaries(self) -> List[float]:
        return self.state.boundaries

    def _normalize(self) -> None:
        b = sorted(set(float(x) for x in self.state.boundaries))
        if not b or b[0] != 0.0:
            b = [0.0] + b
        self.state.boundaries = b

    def nearest_boundary(self, t: float, *, exclude_zero: bool = True) -> Tuple[Optional[int], float]:
        t = float(t)
        best_i: Optional[int] = None
        best_d = float("inf")
        for i, b in enumerate(self.state.boundaries):
            if exclude_zero and i == 0:
                continue
            d = abs(b - t)
            if d < best_d:
                best_d = d
                best_i = i
        return best_i, best_d

    def add_boundary(self, t: float) -> int:
        t = max(0.0, float(t))
        self.state.boundaries.append(t)
        self._normalize()
        i, _ = self.nearest_boundary(t, exclude_zero=False)
        return int(i or 0)

    def remove_boundary_at(self, idx: int) -> Optional[float]:
        if idx <= 0 or idx >= len(self.state.boundaries):
            return None
        return self.state.boundaries.pop(idx)

    def edit_boundary_at(self, idx: int, new_t: float, *, clamp_to_neighbors: bool = True, eps: float = 0.05) -> bool:
        if idx <= 0 or idx >= len(self.state.boundaries):
            return False
        t = max(0.0, float(new_t))
        if clamp_to_neighbors:
            prev_t = self.state.boundaries[idx - 1]
            next_t = self.state.boundaries[idx + 1] if idx + 1 < len(self.state.boundaries) else None
            t = max(t, prev_t + eps)
            if next_t is not None:
                t = min(t, next_t - eps)
        self.state.boundaries[idx] = t
        self._normalize()
        return True

    def current_verse_index(self, t: float) -> int:
        b = self.state.boundaries
        lo, hi = 0, len(b) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if b[mid] <= t:
                lo = mid + 1
            else:
                hi = mid - 1
        return max(1, hi + 1)

    def segments(self, audio_duration: float) -> List[Tuple[float, float]]:
        b = list(self.state.boundaries)
        if audio_duration > 0 and (not b or b[-1] < audio_duration - 0.01):
            b.append(audio_duration)
        b = sorted(b)
        segs: List[Tuple[float, float]] = []
        for i in range(len(b) - 1):
            ss, ee = b[i], b[i + 1]
            if ee > ss:
                segs.append((ss, ee))
        return segs
        