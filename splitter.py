
"""FFmpeg split functionality with progress reporting."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import List, Tuple, Callable, Optional


class FFMpegSplitter:
    def __init__(self, ffmpeg_bin: str = "ffmpeg"):
        self.ffmpeg_bin = ffmpeg_bin

    def ensure_available(self) -> None:
        if shutil.which(self.ffmpeg_bin) is None:
            raise RuntimeError(f"ffmpeg not found in PATH: {self.ffmpeg_bin}")

    def split_with_names(
        self,
        audio_path: str,
        out_dir: Path,
        segments: List[Tuple[float, float]],
        names: List[str],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> None:
        """Split into MP3 per segment with explicit filenames."""
        if len(names) != len(segments):
            raise ValueError("names length must match segments length")
        self.ensure_available()
        out_dir.mkdir(parents=True, exist_ok=True)

        total = len(segments)
        for idx, ((ss, ee), name) in enumerate(zip(segments, names), start=1):
            out_path = out_dir / name
            cmd = [
                self.ffmpeg_bin,
                "-hide_banner",
                "-y",
                "-ss",
                f"{ss:.3f}",
                "-to",
                f"{ee:.3f}",
                "-i",
                audio_path,
                "-vn",
                "-acodec",
                "libmp3lame",
                "-q:a",
                "2",
                str(out_path),
            ]
            if progress_callback:
                progress_callback(idx, total, name)
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if r.returncode != 0:
                raise RuntimeError(f"ffmpeg failed while creating {out_path.name}")
                