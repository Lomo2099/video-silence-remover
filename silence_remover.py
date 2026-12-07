#!/usr/bin/env python3
"""Fast batch silence remover for lecture and presentation videos using FFmpeg."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


def check_ffmpeg() -> None:
    """Ensure ffmpeg and ffprobe are available on PATH."""
    for binary in ("ffmpeg", "ffprobe"):
        if shutil.which(binary) is None:
            raise RuntimeError(
                f"'{binary}' was not found on PATH. See INSTALL.md for setup instructions."
            )


def collect_input_files(inputs: list[str], recursive: bool = False) -> list[Path]:
    """Expand file and directory arguments into a deduplicated list of video paths."""
    found: list[Path] = []
    seen: set[Path] = set()

    for raw in inputs:
        path = Path(raw).expanduser()
        if path.is_file():
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(resolved)
        elif path.is_dir():
            iterator = path.rglob("*") if recursive else path.iterdir()
            for item in sorted(iterator):
                if item.is_file() and item.suffix.lower() in VIDEO_EXTENSIONS:
                    resolved = item.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append(resolved)
        else:
            raise FileNotFoundError(f"Input path not found: {raw}")

    return found


def probe_video(path: Path) -> dict:
    """Return duration, fps, audio sample rate, and channel count for a video."""
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    info = json.loads(out)
    dur = float(info["format"]["duration"])
    v_stream = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a_stream = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    if not v_stream or not a_stream:
        raise ValueError(f"Missing video or audio stream in {path}")
    return {
        "duration": dur,
        "fps": v_stream.get("r_frame_rate", "25/1"),
        "sample_rate": str(a_stream.get("sample_rate", "44100")),
        "channels": int(a_stream.get("channels", 2)),
    }


def scan_audio_levels(path: Path, offset_db: float = 10.0) -> dict:
    """Analyze mean/max audio volume via FFmpeg volumedetect and suggest a threshold."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(path),
            "-vn",
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    mean_match = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", proc.stderr)
    max_match = re.search(r"max_volume:\s*([-\d.]+)\s*dB", proc.stderr)
    if not mean_match:
        raise RuntimeError(f"Could not determine audio volume for {path.name}")

    mean_db = float(mean_match.group(1))
    max_db = float(max_match.group(1)) if max_match else 0.0
    # Clamp suggested threshold to a safe range so very quiet or loud tracks still work cleanly.
    suggested_db = round(max(-50.0, min(-20.0, mean_db - offset_db)), 1)
    return {
        "mean_db": mean_db,
        "max_db": max_db,
        "suggested_db": suggested_db,
    }


def detect_nonsilent_ranges(
    path: Path,
    duration: float,
    noise_db: float,
    min_silence: float,
    padding: float,
) -> tuple[list[tuple[float, float]], int]:
    """Detect non-silent intervals in seconds using FFmpeg silencedetect."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(path),
            "-vn",
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_silence}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", proc.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", proc.stderr)]
    if len(ends) < len(starts):
        ends.append(duration)

    raw_keep: list[tuple[float, float]] = []
    cur = 0.0
    for s_start, s_end in zip(starts, ends):
        if s_start > cur:
            raw_keep.append((max(0.0, cur - padding), min(duration, s_start + padding)))
        cur = max(cur, s_end)
    if cur < duration:
        raw_keep.append((max(0.0, cur - padding), duration))

    # Merge overlapping intervals so padding never duplicates frames.
    merged: list[tuple[float, float]] = []
    for start, end in raw_keep:
        if end - start <= 0.05:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged, len(starts)


def build_filter_complex(segments: list[tuple[float, float]]) -> str:
    """Build an inline trim/atrim + concat filter_complex graph for a chunk."""
    parts = []
    labels = []
    for i, (start, end) in enumerate(segments):
        parts.append(f"[0:v]trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    parts.append(f"{''.join(labels)}concat=n={len(segments)}:v=1:a=1[outv][outa]")
    return ";".join(parts)


def render_chunk(
    src: Path,
    segments: list[tuple[float, float]],
    out_path: Path,
    meta: dict,
    use_seek: bool,
    preset: str,
    crf: int,
    audio_bitrate: str,
) -> None:
    """Render a list of (start, end) segments into an MP4 chunk."""
    filter_graph = build_filter_complex(segments)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]

    seek_start = 0.0
    if use_seek and segments[0][0] > 5.0:
        seek_start = max(0.0, segments[0][0] - 5.0)
        cmd.extend(["-ss", f"{seek_start:.3f}", "-copyts"])

    cmd.extend(["-i", str(src)])
    if use_seek:
        span = segments[-1][1] - seek_start + 2.0
        cmd.extend(["-t", f"{span:.3f}"])

    cmd.extend(
        [
            "-filter_complex",
            filter_graph,
            "-map",
            "[outv]",
            "-map",
            "[outa]",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-r",
            meta["fps"],
            "-video_track_timescale",
            "90000",
            "-c:a",
            "aac",
            "-b:a",
            audio_bitrate,
            "-ar",
            meta["sample_rate"],
            "-ac",
            str(meta["channels"]),
            "-movflags",
            "+faststart",
            str(out_path),
        ]
    )
    subprocess.run(cmd, check=True)


def build_output_path(src: Path, out_dir: Path, suffix: str) -> Path:
    """Build output MP4 path inside out_dir."""
    stem = src.stem + suffix
    return out_dir / f"{stem}.mp4"


def process_video(
    src: Path,
    out_dir: Path,
    suffix: str,
    noise_db: float | None,
    threshold_offset: float,
    min_silence: float,
    padding: float,
    chunk_size: int,
    preset: str,
    crf: int,
    audio_bitrate: str,
    overwrite: bool,
    scan_only: bool,
) -> dict:
    """Scan audio levels and optionally trim silence from a single video."""
    t0 = time.time()
    in_size_mb = src.stat().st_size / (1024 * 1024)
    meta = probe_video(src)
    in_dur = meta["duration"]

    out_path = build_output_path(src, out_dir, suffix)
    if not scan_only and not overwrite and out_path.exists() and out_path.stat().st_size > 0:
        try:
            out_meta = probe_video(out_path)
            return {
                "file": src.name,
                "status": "skipped",
                "in_dur": in_dur,
                "out_dur": out_meta["duration"],
                "in_mb": in_size_mb,
                "out_mb": out_path.stat().st_size / (1024 * 1024),
                "threshold_db": noise_db,
                "mean_db": None,
                "max_db": None,
                "silent_count": None,
                "elapsed": time.time() - t0,
            }
        except Exception:
            pass

    audio_stats = None
    effective_db = noise_db
    if effective_db is None:
        audio_stats = scan_audio_levels(src, offset_db=threshold_offset)
        effective_db = audio_stats["suggested_db"]

    segments, silent_count = detect_nonsilent_ranges(
        src, in_dur, effective_db, min_silence, padding
    )
    expected_out_dur = sum(end - start for start, end in segments)

    if scan_only:
        if audio_stats is None:
            audio_stats = scan_audio_levels(src, offset_db=threshold_offset)
        return {
            "file": src.name,
            "status": "scanned",
            "in_dur": in_dur,
            "out_dur": expected_out_dur,
            "in_mb": in_size_mb,
            "out_mb": in_size_mb,
            "threshold_db": effective_db,
            "mean_db": audio_stats["mean_db"],
            "max_db": audio_stats["max_db"],
            "silent_count": silent_count,
            "elapsed": time.time() - t0,
        }

    if not segments:
        return {
            "file": src.name,
            "status": "no_audio_above_threshold",
            "in_dur": in_dur,
            "out_dur": 0.0,
            "in_mb": in_size_mb,
            "out_mb": 0.0,
            "threshold_db": effective_db,
            "mean_db": audio_stats["mean_db"] if audio_stats else None,
            "max_db": audio_stats["max_db"] if audio_stats else None,
            "silent_count": silent_count,
            "elapsed": time.time() - t0,
        }

    tmp_out = out_dir / f".{out_path.name}.tmp.mp4"
    with tempfile.TemporaryDirectory(prefix="silence_chunks_") as tmp_dir:
        tmp_dir_path = Path(tmp_dir)
        chunks = [segments[i : i + chunk_size] for i in range(0, len(segments), chunk_size)]
        if len(chunks) == 1:
            render_chunk(
                src,
                chunks[0],
                tmp_out,
                meta,
                use_seek=False,
                preset=preset,
                crf=crf,
                audio_bitrate=audio_bitrate,
            )
        else:
            chunk_files: list[Path] = []
            for idx, chunk in enumerate(chunks):
                c_path = tmp_dir_path / f"chunk_{idx:04d}.mp4"
                render_chunk(
                    src,
                    chunk,
                    c_path,
                    meta,
                    use_seek=True,
                    preset=preset,
                    crf=crf,
                    audio_bitrate=audio_bitrate,
                )
                chunk_files.append(c_path)

            list_path = tmp_dir_path / "concat.txt"
            with open(list_path, "w", encoding="utf-8") as f:
                for c_path in chunk_files:
                    escaped = str(c_path).replace("'", "'\\''")
                    f.write(f"file '{escaped}'\n")

            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_path),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(tmp_out),
                ],
                check=True,
            )

    os.replace(tmp_out, out_path)
    out_meta = probe_video(out_path)
    return {
        "file": src.name,
        "status": "ok",
        "in_dur": in_dur,
        "out_dur": out_meta["duration"],
        "in_mb": in_size_mb,
        "out_mb": out_path.stat().st_size / (1024 * 1024),
        "threshold_db": effective_db,
        "mean_db": audio_stats["mean_db"] if audio_stats else None,
        "max_db": audio_stats["max_db"] if audio_stats else None,
        "silent_count": silent_count,
        "elapsed": time.time() - t0,
    }


def parse_noise_db(value: str) -> float | None:
    """Parse --noise-db as 'auto' (None) or a float in dB."""
    if value.strip().lower() == "auto":
        return None
    return float(value)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Remove silent pauses from lecture and presentation videos."
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        help="Input video file(s) or directory(ies)",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        default="./output",
        help="Directory to write trimmed videos (default: ./output)",
    )
    parser.add_argument(
        "--suffix",
        default="",
        help="Optional filename suffix before .mp4 (e.g. _trimmed)",
    )
    parser.add_argument(
        "--noise-db",
        default="auto",
        help="Silence threshold in dB (e.g. -35) or 'auto' for per-video audio scan (default: auto)",
    )
    parser.add_argument(
        "--threshold-offset",
        type=float,
        default=10.0,
        help="In auto mode, dB below each video's mean volume (default: 10.0)",
    )
    parser.add_argument(
        "--min-silence",
        type=float,
        default=1.0,
        help="Minimum silence duration in seconds to remove (default: 1.0)",
    )
    parser.add_argument(
        "--padding",
        type=float,
        default=0.3,
        help="Padding kept around spoken segments in seconds (default: 0.3)",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=25,
        help="Max segments per FFmpeg pass to keep memory low (default: 25)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Number of videos to process in parallel (default: 2)",
    )
    parser.add_argument(
        "--preset",
        default="veryfast",
        help="x264 encoding preset (default: veryfast)",
    )
    parser.add_argument(
        "--crf",
        type=int,
        default=26,
        help="x264 CRF quality (lower = higher quality/size, default: 26)",
    )
    parser.add_argument(
        "--audio-bitrate",
        default="96k",
        help="AAC audio bitrate (default: 96k)",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Scan directories recursively for videos",
    )
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="Only scan audio levels and estimate removable silence without encoding",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing files in the output directory",
    )
    args = parser.parse_args()

    check_ffmpeg()
    noise_db = parse_noise_db(args.noise_db)
    files = collect_input_files(args.inputs, recursive=args.recursive)
    if not files:
        print("No matching video files found.", file=sys.stderr)
        return 1

    out_dir = Path(args.output_dir).expanduser().resolve()
    if not args.scan_only:
        out_dir.mkdir(parents=True, exist_ok=True)

    mode_desc = (
        f"auto (mean - {args.threshold_offset}dB)" if noise_db is None else f"{noise_db}dB"
    )
    action = "Scanning" if args.scan_only else f"Processing -> {out_dir}"
    print(
        f"{action} | {len(files)} file(s) | threshold={mode_desc} | "
        f"min_silence={args.min_silence}s | padding={args.padding}s | workers={args.workers}",
        flush=True,
    )

    t_start = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        future_map = {
            pool.submit(
                process_video,
                f,
                out_dir,
                args.suffix,
                noise_db,
                args.threshold_offset,
                args.min_silence,
                args.padding,
                args.chunk_size,
                args.preset,
                args.crf,
                args.audio_bitrate,
                args.overwrite,
                args.scan_only,
            ): f
            for f in files
        }
        for future in as_completed(future_map):
            src = future_map[future]
            try:
                res = future.result()
                results.append(res)
                saved = res["in_dur"] - res["out_dur"]
                pct = (saved / res["in_dur"] * 100) if res["in_dur"] else 0.0
                vol_info = (
                    f"mean={res['mean_db']}dB max={res['max_db']}dB "
                    if res["mean_db"] is not None
                    else ""
                )
                thresh_info = (
                    f"thresh={res['threshold_db']}dB " if res["threshold_db"] is not None else ""
                )
                size_info = (
                    ""
                    if args.scan_only
                    else f", {res['in_mb']:.1f}MB -> {res['out_mb']:.1f}MB"
                )
                print(
                    f"[{res['status']}] {res['file']}: {res['in_dur']/60:.1f}m -> {res['out_dur']/60:.1f}m "
                    f"(-{saved/60:.1f}m / {pct:.1f}%){size_info} | {vol_info}{thresh_info}"
                    f"({res['elapsed']:.1f}s)",
                    flush=True,
                )
            except Exception as exc:
                print(f"[ERROR] {src.name}: {exc}", file=sys.stderr, flush=True)
                results.append({"file": src.name, "status": "error"})

    succeeded = [r for r in results if r.get("status") in ("ok", "skipped", "scanned")]
    errors = [r for r in results if r.get("status") == "error"]
    total_in = sum(r["in_dur"] for r in succeeded)
    total_out = sum(r["out_dur"] for r in succeeded)
    summary_size = ""
    if not args.scan_only:
        in_mb = sum(r["in_mb"] for r in succeeded)
        out_mb = sum(r["out_mb"] for r in succeeded)
        summary_size = f" | Size: {in_mb:.1f}MB -> {out_mb:.1f}MB"

    print(
        f"\nDONE in {time.time() - t_start:.1f}s | {len(succeeded)}/{len(files)} succeeded | "
        f"Duration: {total_in/60:.1f}m -> {total_out/60:.1f}m (-{(total_in - total_out)/60:.1f}m)"
        f"{summary_size}",
        flush=True,
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
