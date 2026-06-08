
"""Audio playback layer."""

from __future__ import annotations

import os
import time


class AudioPlayer:
    def play(self) -> None:
        raise NotImplementedError

    def pause(self) -> None:
        raise NotImplementedError

    def toggle_pause(self) -> bool:
        raise NotImplementedError

    def is_playing(self) -> bool:
        raise NotImplementedError

    def get_pos_seconds(self) -> float:
        raise NotImplementedError

    def set_pos_seconds(self, t: float) -> None:
        raise NotImplementedError

    def get_duration_seconds(self) -> float:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError


class VLCPlayer(AudioPlayer):
    """VLC-backed player.

    Note: vlc.MediaPlayer.pause() is a TOGGLE; we use set_pause(1/0) when possible.
    """

    def __init__(self, audio_path: str, start_seconds: float = 0.0, volume: int = 100):
        try:
            import vlc  # type: ignore
        except Exception as e:
            raise RuntimeError(
                "python-vlc is required. Install with: pip install python-vlc\n"
                "and install VLC (e.g., sudo apt-get install vlc)."
            ) from e

        self._vlc = vlc
        self.instance = vlc.Instance("--no-video", "--quiet")
        self.player = self.instance.media_player_new()
        media = self.instance.media_new(os.path.abspath(audio_path))
        self.player.set_media(media)
        self.player.audio_set_volume(int(volume))

        # Ensure duration becomes available
        self.player.play()
        time.sleep(0.15)
        if start_seconds > 0:
            self.set_pos_seconds(start_seconds)
        self.pause()

    def play(self) -> None:
        self.player.play()
        if hasattr(self.player, "set_pause"):
            try:
                self.player.set_pause(0)
            except Exception:
                pass

    def pause(self) -> None:
        if hasattr(self.player, "set_pause"):
            try:
                self.player.set_pause(1)
                return
            except Exception:
                pass
        if self.is_playing():
            self.player.pause()

    def toggle_pause(self) -> bool:
        if self.is_playing():
            self.pause()
            time.sleep(0.02)
            return False
        self.play()
        time.sleep(0.02)
        return True

    def is_playing(self) -> bool:
        return bool(self.player.is_playing())

    def get_pos_seconds(self) -> float:
        ms = self.player.get_time()
        if ms is None or ms < 0:
            return 0.0
        return ms / 1000.0

    def set_pos_seconds(self, t: float) -> None:
        t = max(0.0, float(t))
        self.player.set_time(int(t * 1000.0))

    def get_duration_seconds(self) -> float:
        ms = self.player.get_length()
        if ms is None or ms <= 0:
            for _ in range(20):
                time.sleep(0.05)
                ms = self.player.get_length()
                if ms and ms > 0:
                    break
        if not ms or ms <= 0:
            return 0.0
        return ms / 1000.0

    def stop(self) -> None:
        self.player.stop()

