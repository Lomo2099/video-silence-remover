# Installation Guide

`video-silence-remover` requires only **Python 3.10+** and **FFmpeg** (`ffmpeg` + `ffprobe`). No third-party `pip` packages are needed.

---

## 1. Install FFmpeg

### macOS (Homebrew)
```bash
brew install ffmpeg
```

### Windows (winget or Chocolatey)
Using **winget**:
```powershell
winget install Gyan.FFmpeg
```
Or using **Chocolatey**:
```powershell
choco install ffmpeg
```
> Restart your terminal after installing so `ffmpeg` and `ffprobe` are added to `PATH`.

### Linux (Ubuntu / Debian)
```bash
sudo apt update && sudo apt install -y ffmpeg
```

### Linux (Fedora / RHEL)
```bash
sudo dnf install -y ffmpeg
```

---

## 2. Install Python 3.10+

- **macOS**: `brew install python` (or download from [python.org](https://www.python.org/downloads/))
- **Windows**: `winget install Python.Python.3.12` (check **"Add Python to PATH"** if using the installer)
- **Linux**: `sudo apt install -y python3`

---

## 3. Clone & Verify

```bash
git clone https://github.com/Lomo2099/video-silence-remover.git
cd video-silence-remover
```

Verify both `python3` and `ffmpeg` are available:
```bash
python3 --version
ffmpeg -version
ffprobe -version
python3 silence_remover.py --help
```

*(On Windows PowerShell/CMD, use `python` instead of `python3` if `python3` is not aliased.)*

---

## Troubleshooting

- **`'ffmpeg' was not found on PATH`**: Make sure you opened a new terminal window after installing FFmpeg, or check where it's installed (`which ffmpeg` on macOS/Linux, `where ffmpeg` on Windows).
- **High CPU / thermal load during large batches**: Reduce `--workers` to `1`:
  ```bash
  python3 silence_remover.py /path/to/videos --workers 1
  ```
- **Output file size is larger than original**: Screen recordings with lots of static slides compress well at slightly higher CRF (e.g. `--crf 28`) while keeping crisp text:
  ```bash
  python3 silence_remover.py lecture.mp4 --crf 28
  ```
- **Quiet speech gets cut off**: Increase `--threshold-offset` (default `10.0`) or set a lower manual threshold:
  ```bash
  python3 silence_remover.py lecture.mp4 --threshold-offset 14
  # or
  python3 silence_remover.py lecture.mp4 --noise-db -40
  ```
