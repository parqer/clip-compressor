# Changelog

## 0.3.0 - 2026-12-11

- Standalone `ClipCompressor.exe` (no Python or FFmpeg install needed), built by `build.ps1`
  with PyInstaller. Bundles the FFmpeg/FFprobe found on the build machine's PATH.
- The app uses the bundled FFmpeg when packaged, otherwise FFmpeg from PATH; clearer message
  if FFmpeg is missing.
- Packaged exe stores settings in `%APPDATA%\ClipCompressor\settings.json`.
- License changed to GPL-3.0-or-later (required to distribute FFmpeg's GPLv3 build).

## 0.2.0 - 2026-12-11

- Renamed from "Discord Compress" to **Clip Compressor**: window title, shortcut
  (`Clip Compressor.lnk`), script (`ClipCompressor.pyw`), project folder.
- Output files are now named `<clip>_compressed.mp4` (was `_discord.mp4`).

## 0.1.2 - 2026-12-11

- App icon (`icon.ico`): white play triangle squeezed by two inward arrows on blurple.
  Used for the window/taskbar and the shortcut. Regenerate with `tools/make_icon.py`.
- The 16 px size has its own simpler drawing (no arrow shafts) so it doesn't blur into dashes.

## 0.1.1 - 2026-12-10

- Dark mode: dark ttk theme (clam-based) and dark Windows title bar. Native file pickers and
  message boxes still follow the Windows theme.

## 0.1.0 - 2026-12-10

- First version: Tkinter GUI with drag-and-drop, per-clip size/resolution/quality preview,
  adjustable target size (default 20 MB), selectable save folder.
- Two-pass libx264 encode targeting the size limit, with automatic retry if over.
- Automatic resolution step-down (1080p -> 720p -> 480p) when bitrate is low.
- Multiple audio tracks are mixed into one stereo track.
- `compress.py` doubles as a command-line tool.
