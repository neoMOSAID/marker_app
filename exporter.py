
"""Export helper formats (segments.json, ffmeta chapters)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Tuple


class SegmentExporter:
    def export_segments_json(self, out_path: Path, segments: List[Tuple[float, float]], names: Optional[List[str]] = None) -> None:
        data = []
        for i, (ss, ee) in enumerate(segments, start=1):
            row = {"start": ss, "end": ee, "duration": ee - ss}
            if names:
                row["name"] = names[i - 1]
            data.append(row)
        out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def export_ffmeta_chapters(self, out_path: Path, segments: List[Tuple[float, float]], titles: Optional[List[str]] = None) -> None:
        lines = [";FFMETADATA1"]
        for i, (ss, ee) in enumerate(segments, start=1):
            lines.append("[CHAPTER]")
            lines.append("TIMEBASE=1/1000")
            lines.append(f"START={int(ss*1000)}")
            lines.append(f"END={int(ee*1000)}")
            title = titles[i - 1] if titles else f"segment-{i:03d}"
            lines.append(f"title={title}")
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
