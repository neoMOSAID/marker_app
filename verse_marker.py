
"""CLI entrypoint for the marker app."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from exporter import SegmentExporter
from markers import MarkerStore, VerseSession
from player import VLCPlayer
from splitter import FFMpegSplitter
from ui import CursesUI
from config import load_config, set_config_value, get_config_value


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Interactive verse boundary marker + splitter")
    p.add_argument("--audio", required=True, help="Path to MP3 file")
    p.add_argument("--verses", type=int, default=None, help="Expected number of verses")
    p.add_argument("--markers", default=None, help="Marker JSON path (default: <audio>.markers.json)")
    p.add_argument("--outdir", default=None, help="Output directory for split mp3")
    p.add_argument("--prefix", default=None, help="Output filename prefix (e.g., 022)")
    p.add_argument("--start", type=float, default=None, help="Start playback from this time (seconds)")
    p.add_argument("--volume", type=int, default=100, help="VLC volume 0-100")
    p.add_argument("--split", action="store_true", help="Split immediately using existing markers, then exit")
    p.add_argument("--export", action="store_true", help="Export segments.json + ffmeta using existing markers, then exit")
    p.add_argument("--first-segment", choices=["000", "basmalah", "001"], default=None,
                   help="Set first segment behaviour (skip prompt)")
    p.add_argument("--save-config", action="store_true", help="Save current settings as default")
    p.add_argument("--no-resume", action="store_true", help="Ignore saved playback position")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cfg = load_config()

    # Apply config defaults for missing arguments
    verses = args.verses if args.verses is not None else int(cfg.get("verses", 78))
    prefix = args.prefix if args.prefix is not None else cfg.get("prefix", "022")
    out_dir_arg = args.outdir if args.outdir is not None else cfg.get("outdir")

    audio_path = os.path.abspath(os.path.expanduser(args.audio))
    if not os.path.exists(audio_path):
        print(f"Audio file not found: {audio_path}", file=sys.stderr)
        return 2

    marker_path = Path(args.markers) if args.markers else Path(audio_path + ".markers.json")
    out_dir = Path(out_dir_arg) if out_dir_arg else Path.cwd() / f"{prefix}_split_mp3"

    store = MarkerStore(marker_path)
    state, is_new = store.load_or_create(audio_path, verses)

    # Handle --first-segment and config saving
    if args.first_segment and is_new:
        state.first_segment = args.first_segment
        store.save(state)

    if args.save_config:
        cfg["prefix"] = prefix
        cfg["verses"] = str(verses)
        cfg["outdir"] = str(out_dir)
        set_config_value("prefix", prefix)
        set_config_value("verses", str(verses))
        set_config_value("outdir", str(out_dir))
        print(f"Config saved to ~/.marker_config.json")

    session = VerseSession(state)

    # Determine start position: CLI arg overrides saved position
    start_pos = args.start
    if start_pos is None and not args.no_resume and state.last_position > 0:
        start_pos = state.last_position
        print(f"Resuming from saved position: {start_pos:.3f}s")

    player = VLCPlayer(audio_path, start_seconds=float(start_pos or 0.0), volume=int(args.volume))
    splitter = FFMpegSplitter()
    exporter = SegmentExporter()

    if args.export:
        dur = player.get_duration_seconds()
        segs = session.segments(dur)
        names = CursesUI(player, session, store, splitter, exporter, out_dir, prefix)._build_output_names(len(segs))
        base = Path(audio_path)
        exporter.export_segments_json(base.with_suffix(base.suffix + ".segments.json"), segs, names=names)
        exporter.export_ffmeta_chapters(base.with_suffix(base.suffix + ".chapters.ffmeta"), segs, titles=[Path(n).stem for n in names])
        print("Exported segments.json and ffmeta")
        return 0

    if args.split:
        dur = player.get_duration_seconds()
        segs = session.segments(dur)
        names = CursesUI(player, session, store, splitter, exporter, out_dir, prefix)._build_output_names(len(segs))
        store.save(session.state)
        splitter.split_with_names(audio_path, out_dir, segs, names)
        print(f"Done: {len(segs)} files in {out_dir}")
        return 0

    ui = CursesUI(
        player,
        session,
        store,
        splitter,
        exporter,
        out_dir=out_dir,
        prefix=prefix,
        correction_window_s=1.0,
        is_new_session=is_new,
    )

    try:
        ui.run()
    except KeyboardInterrupt:
        # Save position on Ctrl+C as well
        state.last_position = player.get_pos_seconds()
        store.save(state)
        print(f"\nSession saved at {format_time(state.last_position)}. Bye!")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
    