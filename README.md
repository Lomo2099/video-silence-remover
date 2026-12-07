# Video Silence Remover

A fast, zero-dependency Python CLI tool that removes silent pauses from lecture, tutorial, and screen-recording videos using **FFmpeg**—with **automatic per-video audio level scanning** so quiet speech isn't clipped.

## Features

- **Per-Video Audio Level Scan (`--noise-db auto`, default)**: Runs FFmpeg `volumedetect` on each video before trimming to measure `mean_volume` and `max_volume`, then sets an adaptive threshold (`mean_volume - 10 dB`, clamped to `[-50, -20] dB`).
- **Dry-Run Audio Preview (`--scan-only`)**: Inspect volume levels, chosen thresholds, and estimated time savings across a batch before encoding anything.
- **Low-Memory Chunked Trimming**: Splits long lectures into small segment chunks (`--chunk-size 25`) with `trim`/`atrim` + `setpts=PTS-STARTPTS`, then losslessly concatenates chunks via the FFmpeg `concat` demuxer—keeping A/V in tight sync even on 1+ hour recordings with hundreds of pauses.
- **Parallel Batch Processing**: Process multiple videos concurrently (`--workers`), with automatic skip/resume for already-completed outputs.
- **Zero Python Package Dependencies**: Uses only the Python standard library (`3.10+`) and `ffmpeg` / `ffprobe`.

## Quick Start

> **Prerequisite**: Python `3.10+` and `ffmpeg` / `ffprobe` on your `PATH`. See [INSTALL.md](INSTALL.md) for macOS, Windows, and Linux setup.

```bash
# 1. Clone the repository
git clone https://github.com/Lomo2099/video-silence-remover.git
cd video-silence-remover

# 2. Preview audio levels & estimated savings without encoding
python3 silence_remover.py /path/to/lectures/*.mp4 --scan-only

# 3. Trim silence from a folder of videos into ./output
python3 silence_remover.py /path/to/lectures/ -o ./output
```

## Usage Examples

### Single video with auto audio-level scan
```bash
python3 silence_remover.py lecture.mp4 -o ./output
```

### Batch process an entire directory (with 3 parallel workers)
```bash
python3 silence_remover.py ~/Downloads/lectures --workers 3 -o ./output
```

### Use a fixed threshold instead of auto scan
```bash
python3 silence_remover.py ~/Downloads/lectures/*.mp4 --noise-db -35 --min-silence 1.0 --padding 0.3
```

### Add a filename suffix and overwrite existing outputs
```bash
python3 silence_remover.py lecture.mp4 --suffix _trimmed --overwrite
```

### Adjust auto-threshold sensitivity
By default, auto mode sets the silence threshold `10.0 dB` below each video's `mean_volume`:
```bash
# More conservative (keeps quieter trailing words): 14 dB below mean
python3 silence_remover.py lecture.mp4 --threshold-offset 14

# More aggressive (cuts closer to speech): 7 dB below mean
python3 silence_remover.py lecture.mp4 --threshold-offset 7
```

## CLI Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `inputs` | *(required)* | One or more video files or directories (`.mp4`, `.mov`, `.mkv`, `.avi`, `.webm`, `.m4v`) |
| `-o`, `--output-dir` | `./output` | Directory where trimmed `.mp4` files are written |
| `--suffix` | `""` | Optional suffix added before `.mp4` (e.g. `_trimmed`) |
| `--noise-db` | `auto` | Silence threshold in dB (e.g. `-35`), or `auto` for per-video `volumedetect` scan |
| `--threshold-offset` | `10.0` | In `auto` mode, dB subtracted from each video's `mean_volume` |
| `--min-silence` | `1.0` | Minimum silence duration in seconds required to cut |
| `--padding` | `0.3` | Audio/video padding in seconds kept on each side of speech |
| `--chunk-size` | `25` | Maximum segments per FFmpeg filter pass (keeps RAM usage low) |
| `--workers` | `2` | Number of videos processed in parallel |
| `--preset` | `veryfast` | `libx264` encoding preset (`ultrafast`, `veryfast`, `fast`, `medium`, ...) |
| `--crf` | `26` | `libx264` CRF quality (lower = higher quality & larger file) |
| `--audio-bitrate` | `96k` | AAC audio bitrate |
| `--recursive` | `false` | Recursively scan input directories |
| `--scan-only` | `false` | Print audio stats and estimated time savings without writing video files |
| `--overwrite` | `false` | Re-process and overwrite existing valid outputs |

## How Per-Video Audio Scanning Works

Different microphones, room acoustics, and recording setups produce very different speech volumes (for example, `-21 dB` vs `-28 dB` average volume). A single hardcoded threshold can clip quiet speech on softer recordings or miss pauses on louder ones.

When `--noise-db auto` is active:
1. `scan_audio_levels()` runs `ffmpeg -i <video> -vn -af volumedetect -f null -` (~0.5–1.5s per video).
2. It reads `mean_volume` and `max_volume`.
3. It computes `threshold = clamp(mean_volume - threshold_offset, -50.0, -20.0)`.
4. `detect_nonsilent_ranges()` runs `silencedetect` with that per-video threshold, adds `--padding`, and merges any overlapping intervals so frames are never duplicated.

## License

[MIT](LICENSE)
