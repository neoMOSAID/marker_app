
"""Curses UI controller with improvements."""

from __future__ import annotations

import curses
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple, Callable

from exporter import SegmentExporter
from markers import MarkerStore, UndoRedo, VerseSession
from player import AudioPlayer, VLCPlayer
from splitter import FFMpegSplitter
from utils import format_time, safe_addstr


@dataclass
class LoopState:
    a: Optional[float] = None
    b: Optional[float] = None
    enabled: bool = False


class CursesUI:
    def __init__(
        self,
        player: AudioPlayer,
        session: VerseSession,
        store: MarkerStore,
        splitter: FFMpegSplitter,
        exporter: SegmentExporter,
        out_dir: Path,
        prefix: str,
        *,
        correction_window_s: float = 1.0,
        is_new_session: bool = False,
    ):
        self.player = player
        self.session = session
        self.store = store
        self.splitter = splitter
        self.exporter = exporter
        self.out_dir = out_dir
        self.prefix = prefix
        self.correction_window_s = float(correction_window_s)
        self.is_new_session = is_new_session

        self._last_status = ""
        self.selected_idx: int = 0

        self.modify_enabled: bool = True
        self.guided_mode: bool = True

        self.undo = UndoRedo()
        self.loop = LoopState()

        self.view_mode: str = "normal"  # "normal" or "segment_list"
        self.segment_list_scroll: int = 0

        # Autosave timer
        self._last_autosave = time.time()
        self._autosave_interval = 30.0

        # Key repeat throttling
        self._last_key_time = 0.0
        self._key_repeat_delay = 0.1  # seconds

    # ---- persistence ----

    def _save(self, save_position: bool = True) -> None:
        if save_position:
            self.session.state.last_position = self.player.get_pos_seconds()
        self.store.save(self.session.state)
        self._last_autosave = time.time()

    # ---- naming ----

    def _expected_segments(self) -> int:
        fs = self.session.state.first_segment
        return self.session.state.verses_expected + (1 if fs in ("000", "basmalah") else 0)

    def _build_output_names(self, seg_count: int) -> List[str]:
        fs = self.session.state.first_segment
        names: List[str] = []
        if fs == "000":
            names.append(f"{self.prefix}000.mp3")
            start = 1
        elif fs == "basmalah":
            names.append(f"{self.prefix}_basm.mp3")
            start = 1
        else:
            start = 1
        while len(names) < seg_count:
            names.append(f"{self.prefix}{start:03d}.mp3")
            start += 1
        return names[:seg_count]

    # ---- core indices ----

    def _active_boundary_index(self) -> int:
        t = self.player.get_pos_seconds()
        b = self.session.boundaries
        active = 0
        for i in range(len(b) - 1, -1, -1):
            if b[i] <= t + 1e-6:
                active = i
                break
        return active

    # ---- navigation ----

    def _seek(self, delta: float) -> None:
        t = self.player.get_pos_seconds() + float(delta)
        self.player.set_pos_seconds(t)

    def _select_marker(self, delta: int) -> None:
        self.player.pause()
        b = self.session.boundaries
        if not b:
            self.selected_idx = 0
            return
        self.selected_idx = max(0, min(len(b) - 1, self.selected_idx + int(delta)))
        self.player.set_pos_seconds(b[self.selected_idx])

    # ---- verse jump ----

    def _jump_to_verse(self, stdscr) -> str:
        """Prompt for verse number and seek to its start."""
        dur = self.player.get_duration_seconds()
        segs = self.session.segments(dur)
        if not segs:
            return "No segments defined"

        max_verse = len(segs)
        self.player.pause()
        stdscr.nodelay(False)
        curses.echo()
        try:
            stdscr.clear()
            safe_addstr(stdscr, 0, 0, f"Jump to verse (1-{max_verse})")
            safe_addstr(stdscr, 2, 0, "Enter verse number: ")
            curses.curs_set(1)
            val = stdscr.getstr().decode("utf-8").strip()
            curses.curs_set(0)
            if not val:
                return "Cancelled"
            vnum = int(val)
            if vnum < 1 or vnum > max_verse:
                return f"Verse must be between 1 and {max_verse}"
            ss, _ = segs[vnum - 1]
            self.player.set_pos_seconds(ss)
            self.player.pause()
            return f"Jumped to verse {vnum} at {format_time(ss)}"
        except ValueError:
            return "Invalid number"
        finally:
            stdscr.nodelay(True)
            curses.noecho()
            self.player.pause()

    # ---- undo/redo ----

    def _push_undo(self) -> None:
        self.undo.push(self.session.boundaries)

    def _do_undo(self) -> str:
        prev = self.undo.undo(self.session.boundaries)
        if prev is None:
            return "Nothing to undo"
        self.session.state.boundaries = prev
        self.session._normalize()
        self.selected_idx = min(self.selected_idx, len(self.session.boundaries) - 1)
        self._save(save_position=False)
        msg = "Undo"
        if self.undo.is_full():
            msg += " (undo stack full)"
        return msg

    def _do_redo(self) -> str:
        nxt = self.undo.redo(self.session.boundaries)
        if nxt is None:
            return "Nothing to redo"
        self.session.state.boundaries = nxt
        self.session._normalize()
        self.selected_idx = min(self.selected_idx, len(self.session.boundaries) - 1)
        self._save(save_position=False)
        return "Redo"

    # ---- destructive ops ----

    def _delete_by_index(self, idx: int) -> Optional[float]:
        if idx <= 0 or idx >= len(self.session.boundaries):
            return None
        self._push_undo()
        removed = self.session.remove_boundary_at(idx)
        if self.selected_idx >= idx:
            self.selected_idx = max(0, self.selected_idx - 1)
        self.selected_idx = min(self.selected_idx, len(self.session.boundaries) - 1)
        b = self.session.boundaries
        if b:
            self.player.pause()
            self.player.set_pos_seconds(b[self.selected_idx])
        return removed

    # ---- marker edits ----

    def _nudge_selected(self, delta: float) -> str:
        if self.selected_idx <= 0:
            return "Select a marker > 0 to nudge"
        self._push_undo()
        old = self.session.boundaries[self.selected_idx]
        ok = self.session.edit_boundary_at(self.selected_idx, old + float(delta))
        if not ok:
            return "Nudge failed"
        self._save(save_position=False)
        self.player.pause()
        self.player.set_pos_seconds(self.session.boundaries[self.selected_idx])
        return f"Nudged [{self.selected_idx:03d}] by {delta:+.3f}s"

    # ---- preview playback ----

    def _preview_segment(self, idx: int) -> None:
        """Play a single segment (idx 0-based) from start to end."""
        segs = self.session.segments(self.player.get_duration_seconds())
        if idx < 0 or idx >= len(segs):
            return
        ss, ee = segs[idx]
        self.player.pause()
        if isinstance(self.player, VLCPlayer):
            media = self.player.instance.media_new(
                self.session.state.audio_path,
                f":start-time={ss:.3f}",
                f":stop-time={ee:.3f}",
            )
            old_media = self.player.player.get_media()
            self.player.player.set_media(media)
            self.player.play()
            time.sleep(ee - ss + 0.1)
            self.player.player.set_media(old_media)
        else:
            self.player.set_pos_seconds(ss)
            self.player.play()
            time.sleep(ee - ss)
            self.player.pause()

    # ---- prompts ----

    def _confirm_yes_no(self, stdscr, title: str, lines: List[str]) -> bool:
        self.player.pause()
        stdscr.nodelay(False)
        try:
            stdscr.clear()
            safe_addstr(stdscr, 0, 0, title)
            row = 1
            for ln in lines:
                safe_addstr(stdscr, row, 0, ln)
                row += 1
            safe_addstr(stdscr, row + 1, 0, "Confirm? (y/N): ")
            while True:
                k = stdscr.getch()
                if k in (ord('y'), ord('Y')):
                    return True
                if k in (ord('n'), ord('N'), 27, 10, 13):
                    return False
                time.sleep(0.02)
        finally:
            stdscr.nodelay(True)
            self.player.pause()

    def _prompt_first_segment(self, stdscr) -> None:
        self.player.pause()
        stdscr.nodelay(False)
        try:
            stdscr.clear()
            safe_addstr(stdscr, 0, 0, "First segment labeling")
            safe_addstr(stdscr, 1, 0, "The segment from 00:00.000 to your first marker can be treated as:")
            safe_addstr(stdscr, 3, 0, "0 = Verse 000 (separate intro file)")
            safe_addstr(stdscr, 4, 0, "b = Basmalah (separate basmalah file)")
            safe_addstr(stdscr, 5, 0, "1 = Verse 001 (no extra file)  [default]")
            safe_addstr(stdscr, 7, 0, "Choice: ")

            while True:
                k = stdscr.getch()
                if k in (ord('0'),):
                    self.session.state.first_segment = "000"
                    break
                if k in (ord('b'), ord('B')):
                    self.session.state.first_segment = "basmalah"
                    break
                if k in (ord('1'), 10, 13, 27):
                    self.session.state.first_segment = "001"
                    break
                time.sleep(0.02)

            self._save()
        finally:
            stdscr.nodelay(True)
            self.player.pause()

    def _confirm_correction(self, stdscr, idx: int, new_t: float) -> str:
        old_t = self.session.boundaries[idx]
        ok_replace = self._confirm_yes_no(
            stdscr,
            "Boundary close to existing marker",
            [
                f"Closest boundary: [{idx:03d}] {format_time(old_t)}",
                f"New time:         {format_time(new_t)}",
                "",
                "y = REPLACE existing (correction)",
                "n/Enter/Esc = insert/cancel will be asked next",
            ],
        )
        if ok_replace:
            return "replace"

        self.player.pause()
        stdscr.nodelay(False)
        try:
            stdscr.clear()
            safe_addstr(stdscr, 0, 0, "Insert a new boundary anyway?")
            safe_addstr(stdscr, 2, 0, "y = insert | n/Esc/Enter = cancel")
            while True:
                k = stdscr.getch()
                if k in (ord('y'), ord('Y')):
                    return "insert"
                if k in (ord('n'), ord('N'), 27, 10, 13):
                    return "cancel"
                time.sleep(0.02)
        finally:
            stdscr.nodelay(True)
            self.player.pause()

    def _edit_prompt(self, stdscr) -> None:
        self.player.pause()
        curses.echo()
        stdscr.nodelay(False)
        try:
            stdscr.clear()
            safe_addstr(stdscr, 0, 0, "Edit boundary")
            safe_addstr(stdscr, 1, 0, f"Boundaries: {len(self.session.boundaries)} (index 0 fixed at 0.0)")
            safe_addstr(stdscr, 2, 0, "Enter index to edit/delete (blank cancels): ")
            idx_str = stdscr.getstr().decode("utf-8").strip()
            if not idx_str:
                return
            idx = int(idx_str)
            if idx <= 0 or idx >= len(self.session.boundaries):
                return
            old_t = self.session.boundaries[idx]

            safe_addstr(stdscr, 4, 0, f"Selected index {idx}: {format_time(old_t)}")
            safe_addstr(stdscr, 5, 0, "New time in seconds, or 'd' to delete: ")
            val = stdscr.getstr().decode("utf-8").strip().lower()
            if val == 'd':
                if self._confirm_yes_no(stdscr, "Delete boundary", [f"Index [{idx:03d}] at {format_time(old_t)}"]):
                    self._delete_by_index(idx)
                    self._save()
                return
            if not val:
                return
            new_t = float(val)
            self._push_undo()
            self.session.edit_boundary_at(idx, new_t)
            self._save()
            self.selected_idx = idx
            self.player.set_pos_seconds(self.session.boundaries[idx])
        finally:
            stdscr.nodelay(True)
            curses.noecho()
            self.player.pause()

    # ---- loop ----

    def _maybe_loop_tick(self) -> None:
        if not self.loop.enabled:
            return
        if self.loop.a is None or self.loop.b is None:
            return
        if self.loop.b <= self.loop.a:
            return
        if not self.player.is_playing():
            return
        t = self.player.get_pos_seconds()
        if t >= self.loop.b:
            self.player.set_pos_seconds(self.loop.a)

    # ---- validation/export ----

    def _validate_segments(self, dur: float) -> List[str]:
        segs = self.session.segments(dur)
        warns: List[str] = []
        exp = self._expected_segments()
        if len(segs) != exp:
            warns.append(f"segments({len(segs)}) != expected({exp})")
        tiny = [i for i, (ss, ee) in enumerate(segs, start=1) if (ee - ss) < 0.4]
        if tiny:
            warns.append(f"Very short segments (<0.4s): {tiny[:10]}{'...' if len(tiny) > 10 else ''}")
        return warns

    def _show_validation_summary(self, stdscr) -> bool:
        """Display a scrollable table of all segments and return True if user confirms split."""
        dur = self.player.get_duration_seconds()
        segs = self.session.segments(dur)
        names = self._build_output_names(len(segs))
        warns = self._validate_segments(dur)

        lines = []
        lines.append(f"Pre-split validation summary")
        lines.append(f"Output directory: {self.out_dir}")
        lines.append(f"Total segments: {len(segs)} / Expected: {self._expected_segments()}")
        lines.append("")
        if warns:
            lines.append("⚠️  WARNINGS:")
            lines.extend(f"  - {w}" for w in warns)
            lines.append("")
        lines.append("Segment list:")
        lines.append(f"{'#':>4} {'Start':>10} {'End':>10} {'Duration':>10} {'Filename':<25}")
        lines.append("-" * 65)
        for i, ((ss, ee), name) in enumerate(zip(segs, names), start=1):
            dur_seg = ee - ss
            lines.append(f"{i:4d} {format_time(ss):>10} {format_time(ee):>10} {dur_seg:>9.3f}s {Path(name).name:<25}")

        # Paginated display
        self.player.pause()
        stdscr.nodelay(False)
        scroll = 0
        max_lines = curses.LINES - 4
        try:
            while True:
                stdscr.clear()
                safe_addstr(stdscr, 0, 0, "VALIDATION SUMMARY (↑/↓ scroll, y to split, n/q to cancel)")
                for i, line in enumerate(lines[scroll:scroll+max_lines-2]):
                    safe_addstr(stdscr, i+2, 0, line[:curses.COLS-1])
                safe_addstr(stdscr, max_lines-1, 0, "Proceed with split? (y/n): ")
                stdscr.refresh()
                k = stdscr.getch()
                if k == curses.KEY_UP:
                    scroll = max(0, scroll - 1)
                elif k == curses.KEY_DOWN:
                    scroll = min(len(lines) - max_lines + 2, scroll + 1)
                elif k in (ord('y'), ord('Y')):
                    return True
                elif k in (ord('n'), ord('N'), ord('q'), 27):
                    return False
                time.sleep(0.02)
        finally:
            stdscr.nodelay(True)
            self.player.pause()

    def _export_now(self) -> str:
        dur = self.player.get_duration_seconds()
        segs = self.session.segments(dur)
        names = self._build_output_names(len(segs))
        base = Path(self.session.state.audio_path)
        out_json = base.with_suffix(base.suffix + ".segments.json")
        out_meta = base.with_suffix(base.suffix + ".chapters.ffmeta")
        self.exporter.export_segments_json(out_json, segs, names=names)
        titles = [Path(n).stem for n in names]
        self.exporter.export_ffmeta_chapters(out_meta, segs, titles=titles)
        return f"Exported: {out_json.name}, {out_meta.name}"

    # ---- help screen ----

    def _show_help(self, stdscr) -> None:
        help_text = [
            "KEYBOARD SHORTCUTS",
            "==================",
            "",
            "Navigation:",
            "  ←/→        Seek ±1s",
            "  ,/.        Seek ±0.25s",
            "  [/]        Seek ±10s",
            "  ↑/↓        Select previous/next marker",
            "  :          Jump to verse number",
            "",
            "Playback:",
            "  Space      Play/Pause",
            "  p          Preview selected segment",
            "",
            "Marking:",
            "  Enter      Add marker at current position",
            "  j/k        Nudge selected marker -0.05/+0.05s",
            "  J/K        Nudge selected marker -0.2/+0.2s",
            "  d/D        Delete active/selected marker (with confirmation)",
            "  e          Edit marker (prompt for index/time)",
            "",
            "Undo/Redo:",
            "  u          Undo",
            "  r          Redo",
            "",
            "Loop:",
            "  a          Set loop start (A)",
            "  b          Set loop end (B)",
            "  l          Toggle loop on/off",
            "  c          Clear loop points",
            "",
            "Modes:",
            "  m          Toggle modify mode (enable/disable edits)",
            "  g          Toggle guided mode (no correction prompt)",
            "",
            "Views:",
            "  v          Toggle segment list view",
            "",
            "Export/Split:",
            "  E          Export segments.json + ffmeta",
            "  x          Split audio (with validation summary)",
            "",
            "Other:",
            "  ? / h      Show this help",
            "  q          Quit (saves position)",
            "",
            "Press any key to return",
        ]

        self.player.pause()
        stdscr.nodelay(False)
        scroll = 0
        max_lines = curses.LINES - 2
        try:
            while True:
                stdscr.clear()
                for i, line in enumerate(help_text[scroll:scroll+max_lines]):
                    safe_addstr(stdscr, i, 0, line[:curses.COLS-1])
                safe_addstr(stdscr, max_lines, 0, "-- MORE (↑/↓) -- Press any other key to exit")
                stdscr.refresh()
                k = stdscr.getch()
                if k == curses.KEY_UP:
                    scroll = max(0, scroll - 1)
                elif k == curses.KEY_DOWN:
                    scroll = min(len(help_text) - max_lines, scroll + 1)
                else:
                    break
                time.sleep(0.02)
        finally:
            stdscr.nodelay(True)
            self.player.pause()

    # ---- segment list view rendering ----

    def _render_segment_list(self, stdscr, msg: str) -> None:
        dur = self.player.get_duration_seconds()
        segs = self.session.segments(dur)
        names = self._build_output_names(len(segs))

        stdscr.erase()
        safe_addstr(stdscr, 0, 0, f"SEGMENT LIST VIEW (press v to return) - {msg}")
        safe_addstr(stdscr, 1, 0, f"Total: {len(segs)} / Expected: {self._expected_segments()}   First: {self.session.state.first_segment}")
        safe_addstr(stdscr, 2, 0, f"{'#':>4} {'Start':>10} {'End':>10} {'Duration':>10} {'Filename':<25}")
        safe_addstr(stdscr, 3, 0, "-" * 65)

        max_display = curses.LINES - 6
        start_idx = self.segment_list_scroll
        end_idx = min(len(segs), start_idx + max_display)

        for i, idx in enumerate(range(start_idx, end_idx)):
            seg_num = idx + 1
            ss, ee = segs[idx]
            name = names[idx]
            dur_seg = ee - ss
            line = f"{seg_num:4d} {format_time(ss):>10} {format_time(ee):>10} {dur_seg:>9.3f}s {Path(name).name:<25}"
            safe_addstr(stdscr, 4 + i, 0, line[:curses.COLS-1])

        safe_addstr(stdscr, curses.LINES-2, 0, "↑/↓ scroll | p preview selected | q quit | v back")
        safe_addstr(stdscr, curses.LINES-1, 0, f"Scroll: {start_idx+1}-{end_idx} of {len(segs)}")

    def _handle_segment_list_input(self, key: int) -> bool:
        """Return True to stay in segment list view, False to exit."""
        segs = self.session.segments(self.player.get_duration_seconds())
        if key == curses.KEY_UP:
            self.segment_list_scroll = max(0, self.segment_list_scroll - 1)
        elif key == curses.KEY_DOWN:
            max_scroll = max(0, len(segs) - (curses.LINES - 6))
            self.segment_list_scroll = min(max_scroll, self.segment_list_scroll + 1)
        elif key in (ord('p'), ord('P')):
            if segs:
                self._preview_segment(self.segment_list_scroll)
                self._last_status = f"Previewed segment {self.segment_list_scroll+1}"
        elif key in (ord('v'), ord('V'), 27):  # ESC or v to exit
            return False
        elif key in (ord('q'), ord('Q')):
            return False
        return True

    # ---- footer ----

    def _draw_footer(self, stdscr, text: str) -> None:
        import textwrap
        width = 80
        wrapped = textwrap.wrap(text, width=width - 1)
        y = curses.LINES - 2
        for line in reversed(wrapped[-3:]):
            safe_addstr(stdscr, y, 0, line)
            y -= 1
        safe_addstr(stdscr, y, 0, "")
        y -= 1
        safe_addstr(stdscr, y, 0, "="*45)

    # ---- main loop ----

    def run(self) -> None:
        import curses

        def _main(stdscr):
            curses.curs_set(0)
            stdscr.nodelay(True)
            stdscr.keypad(True)
            stdscr.timeout(50)  # 50ms getch timeout for smoother key repeat

            if self.is_new_session:
                self._prompt_first_segment(stdscr)

            self.player.play()
            self._render(stdscr, "Playing… (press Space to pause)")

            while True:
                self._maybe_loop_tick()

                # Autosave check (no position save here, just boundaries)
                now = time.time()
                if now - self._last_autosave > self._autosave_interval:
                    self._save(save_position=False)
                    self._last_autosave = now

                key = stdscr.getch()
                if key == -1:
                    if self.view_mode == "segment_list":
                        self._render_segment_list(stdscr, self._last_status)
                    else:
                        self._render(stdscr, self._last_status)
                    time.sleep(0.03)
                    continue

                # Throttle rapid key repeats
                if now - self._last_key_time < self._key_repeat_delay:
                    # Skip this key event
                    continue
                self._last_key_time = now

                # Global quit (works in both views)
                if key in (ord('q'), ord('Q')):
                    self._save(save_position=True)  # Save playback position on quit
                    self.player.stop()
                    return

                # Help screen (available everywhere)
                if key in (ord('?'), ord('h'), ord('H')):
                    self._show_help(stdscr)
                    self._last_status = "Help shown"
                    continue

                # Segment list view handling
                if self.view_mode == "segment_list":
                    if key in (ord('v'), ord('V'), 27):
                        self.view_mode = "normal"
                        self._last_status = "Normal view"
                        continue
                    if self._handle_segment_list_input(key):
                        continue
                    else:
                        self.view_mode = "normal"
                        continue

                # Toggle view mode
                if key in (ord('v'), ord('V')):
                    self.view_mode = "segment_list"
                    self.segment_list_scroll = 0
                    self._last_status = "Segment list view"
                    continue

                # Space: toggle pause
                if key == ord(' '):
                    now_playing = self.player.toggle_pause()
                    self._last_status = "Playing" if now_playing else "Paused"
                    continue

                # Preview segment (in normal view)
                if key == ord('p'):
                    segs = self.session.segments(self.player.get_duration_seconds())
                    active = self._active_boundary_index()
                    if active < len(segs):
                        self._preview_segment(active)
                        self._last_status = f"Previewed segment {active+1}"
                    continue

                # Jump to verse
                if key == ord(':'):
                    self._last_status = self._jump_to_verse(stdscr)
                    continue

                # Seek / navigation
                if key == curses.KEY_LEFT:
                    self._seek(-1.0)
                elif key == curses.KEY_RIGHT:
                    self._seek(+1.0)
                elif key == ord(','):
                    self._seek(-0.25)
                elif key == ord('.'):
                    self._seek(+0.25)
                elif key == ord('['):
                    self._seek(-10.0)
                elif key == ord(']'):
                    self._seek(+10.0)
                elif key == curses.KEY_UP:
                    self._select_marker(-1)
                elif key == curses.KEY_DOWN:
                    self._select_marker(+1)

                # Mode toggles
                elif key in (ord('m'), ord('M')):
                    self.modify_enabled = not self.modify_enabled
                    self._last_status = f"Modify mode: {'ON' if self.modify_enabled else 'OFF'}"
                elif key in (ord('g'), ord('G')):
                    self.guided_mode = not self.guided_mode
                    self._last_status = f"Guided mode: {'ON' if self.guided_mode else 'OFF'}"

                # Undo/Redo
                elif key in (ord('u'), ord('U')):
                    self._last_status = self._do_undo()
                elif key in (ord('r'), ord('R')):
                    self._last_status = self._do_redo()

                # Loop controls
                elif key in (ord('a'),):
                    self.loop.a = self.player.get_pos_seconds()
                    self.player.pause()
                    self._last_status = f"Loop A set: {format_time(self.loop.a)}"
                elif key in (ord('b'),):
                    self.loop.b = self.player.get_pos_seconds()
                    self.player.pause()
                    self._last_status = f"Loop B set: {format_time(self.loop.b)}"
                elif key in (ord('l'), ord('L')):
                    self.loop.enabled = not self.loop.enabled
                    self._last_status = f"Loop: {'ON' if self.loop.enabled else 'OFF'}"
                elif key in (ord('c'), ord('C')):
                    self.loop = LoopState()
                    self._last_status = "Loop cleared"

                # Nudge selected marker
                elif key == ord('j'):
                    self._last_status = self._nudge_selected(-0.05) if self.modify_enabled else "Modify mode OFF"
                elif key == ord('k'):
                    self._last_status = self._nudge_selected(+0.05) if self.modify_enabled else "Modify mode OFF"
                elif key == ord('J'):
                    self._last_status = self._nudge_selected(-0.2) if self.modify_enabled else "Modify mode OFF"
                elif key == ord('K'):
                    self._last_status = self._nudge_selected(+0.2) if self.modify_enabled else "Modify mode OFF"

                # Add boundary: Enter
                elif key in (10, 13, curses.KEY_ENTER):
                    if not self.modify_enabled:
                        self._last_status = "Modify mode OFF"
                        continue
                    self.player.pause()
                    t = self.player.get_pos_seconds()

                    if self.guided_mode:
                        self._push_undo()
                        idx = self.session.add_boundary(t)
                        self.selected_idx = idx
                        self._save(save_position=False)
                        self._last_status = f"Guided mark added at {format_time(t)} (index {idx})"
                        continue

                    nearest_i, dist = self.session.nearest_boundary(t, exclude_zero=True)
                    if nearest_i is not None and dist <= self.correction_window_s:
                        action = self._confirm_correction(stdscr, nearest_i, t)
                        if action == "replace":
                            self._push_undo()
                            old_t = self.session.boundaries[nearest_i]
                            self.session.edit_boundary_at(nearest_i, t)
                            self.selected_idx = nearest_i
                            self._save(save_position=False)
                            self._last_status = f"Replaced [{nearest_i:03d}] {format_time(old_t)} -> {format_time(t)}"
                        elif action == "insert":
                            self._push_undo()
                            idx = self.session.add_boundary(t)
                            self.selected_idx = idx
                            self._save(save_position=False)
                            self._last_status = f"Boundary inserted at {format_time(t)} (index {idx})"
                        else:
                            self._last_status = "Cancelled"
                    else:
                        self._push_undo()
                        idx = self.session.add_boundary(t)
                        self.selected_idx = idx
                        self._save(save_position=False)
                        self._last_status = f"Boundary added at {format_time(t)} (index {idx})"

                # Delete boundary (confirmed)
                elif key in (ord('d'), ord('D')):
                    if not self.modify_enabled:
                        self._last_status = "Modify mode OFF"
                        continue
                    active_idx = self._active_boundary_index()
                    target = active_idx if key == ord('d') else self.selected_idx
                    if target <= 0:
                        self._last_status = "Cannot delete boundary 0"
                        continue
                    if not self._confirm_yes_no(
                        stdscr,
                        "Delete boundary",
                        [
                            f"Target index: [{target:03d}]",
                            f"Time: {format_time(self.session.boundaries[target])}",
                            "",
                            "d deletes ACTIVE (*) marker",
                            "D deletes SELECTED (>) marker",
                        ],
                    ):
                        self._last_status = "Delete cancelled"
                        continue
                    removed = self._delete_by_index(target)
                    if removed is not None:
                        self._save(save_position=False)
                        self._last_status = f"Deleted boundary [{target:03d}] at {format_time(removed)}"
                    else:
                        self._last_status = "Delete failed"

                # Edit prompt
                elif key in (ord('e'), ord('E')) and key != ord('E'):
                    if self.modify_enabled:
                        self._edit_prompt(stdscr)
                        self._last_status = "Edit done"
                    else:
                        self._last_status = "Modify mode OFF"

                # Export
                elif key == ord('E'):
                    self._save(save_position=False)
                    self._last_status = self._export_now()

                # Split prompt with validation summary
                elif key in (ord('x'), ord('X')):
                    self.player.pause()
                    if not self._show_validation_summary(stdscr):
                        self._last_status = "Split cancelled"
                        continue
                    self._save(save_position=False)
                    dur = self.player.get_duration_seconds()
                    segs = self.session.segments(dur)
                    names = self._build_output_names(len(segs))

                    def progress_cb(current, total, name):
                        self._last_status = f"Splitting: {current}/{total} - {name}"
                        self._render(stdscr, self._last_status)

                    self.splitter.split_with_names(
                        self.session.state.audio_path,
                        self.out_dir,
                        segs,
                        names,
                        progress_callback=progress_cb
                    )
                    self._last_status = f"Split done: {len(segs)} files in {self.out_dir}"

                else:
                    self._last_status = f"Unknown key: {key}"

                # Render normal view
                if self.view_mode == "normal":
                    self._render(stdscr, self._last_status)

        curses.wrapper(_main)

    # ---- normal render ----

    def _render(self, stdscr, msg: str) -> None:
        self._last_status = msg
        t = self.player.get_pos_seconds()
        dur = self.player.get_duration_seconds()
        verse_est = self.session.current_verse_index(t)
        b = self.session.boundaries

        active_idx = self._active_boundary_index()
        if self.selected_idx < 0 or self.selected_idx >= len(b):
            self.selected_idx = active_idx

        segs = self.session.segments(dur)

        stdscr.erase()
        safe_addstr(stdscr, 0, 0, f"Time: {format_time(t)} / {format_time(dur)}")
        safe_addstr(stdscr, 1, 0, f"Playing: {self.player.is_playing()}   Verse (estimate): {verse_est}")
        safe_addstr(stdscr, 2, 0, f"Modify: {'ON' if self.modify_enabled else 'OFF'}   Guided: {'ON' if self.guided_mode else 'OFF'}")
        safe_addstr(stdscr, 3, 0, f"Boundaries: {len(b)}   Segments: {len(segs)}   Expected: {self._expected_segments()}   First: {self.session.state.first_segment}")

        loop_txt = "OFF"
        if self.loop.enabled and self.loop.a is not None and self.loop.b is not None:
            loop_txt = f"ON  A={format_time(self.loop.a)}  B={format_time(self.loop.b)}"
        safe_addstr(stdscr, 4, 0, f"Loop: {loop_txt}")

        safe_addstr(stdscr, 6, 0, f"Last action: {msg}")

        safe_addstr(stdscr, 8, 0, "Markers near playback:   (* active, > selected)")
        window = 6
        start_i = max(0, active_idx - window)
        end_i = min(len(b) - 1, active_idx + window)
        row = 9
        max_body_row = curses.LINES - 4

        for idx in range(start_i, end_i + 1):
            if row > max_body_row:
                break
            flags = ""
            if idx == active_idx:
                flags += "*"
            if idx == self.selected_idx:
                flags += ">"
            flags = (flags + "  ")[:2]
            safe_addstr(stdscr, row, 0, f" {flags}[{idx:03d}] {format_time(b[idx])}")
            row += 1

        if row + 1 <= max_body_row:
            safe_addstr(stdscr, row + 1, 0, "Segments around playback (estimate):")
            row += 2
            cur_v = max(1, min(len(segs), verse_est))
            for vv in range(max(1, cur_v - 2), min(len(segs), cur_v + 2) + 1):
                if row > max_body_row:
                    break
                ss, ee = segs[vv - 1]
                safe_addstr(stdscr, row, 0, f"  v{vv:03d}: {format_time(ss)} -> {format_time(ee)}   ({ee-ss:.3f}s)")
                row += 1

        footer = (
            "Space play/pause | Enter mark | ↑/↓ select | j/k nudge | u/r undo/redo | "
            "d/D delete | m modify | g guided | a/b/l loop | p preview | : jump | v segments | ? help | E export | x split | q quit"
        )
        self._draw_footer(stdscr, footer)

        stdscr.refresh()
        