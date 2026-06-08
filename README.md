# Verse Marker (interactive)

An interactive terminal app to **manually mark verse boundaries** in a Qur'an MP3, persist markers, and then **split into one MP3 per verse**.

## Install

### Linux (Ubuntu/Debian)

```bash
sudo apt-get install -y vlc ffmpeg
pip install -r requirements.txt
```

### Windows

- Install VLC (desktop app)
- Install ffmpeg (add to PATH)
- Then:

```powershell
pip install -r requirements.txt
```

## Run (marking)

```bash
python verse_marker.py --audio 022.mp3 --verses 78 --prefix 022
```

Markers are saved to:

- `022.mp3.markers.json` (by default)

You can stop and resume anytime; just run the same command again.

## Run (split only)

If you already have markers and just want to split:

```bash
python verse_marker.py --audio 022.mp3 --verses 78 --prefix 022 --split
```

Output directory default:

- `./022_split_mp3/`

Output names:

- `022001.mp3` ... `022078.mp3`

## Key bindings

- **Space**: pause/resume
- **Enter**: add boundary at current time
- **Backspace**: remove last boundary
- **Left/Right arrows**: seek -/+ 1s
- **, / .**: seek -/+ 0.25s (fine)
- **[ / ]**: seek -/+ 10s (coarse)
- **p**: jump to previous boundary
- **n**: jump to next boundary
- **e**: edit/delete boundary by index
- **w**: save markers
- **x**: split now (uses saved markers)
- **q**: quit

## Notes on boundary strategy

- Boundary index **0** is always `0.0`.
- For **78 verses**, you typically add **77 boundaries** (between verses). The script will auto-append audio end when splitting.

If you want word-perfect accuracy, always **pause near the verse ending**, then use fine seeks (`,`, `.`) and mark with Enter.
