# Clip Compressor

Shrinks video clips to fit under a size limit (default 20 MB), e.g. for sharing on Discord.

## Use

- Double-click **`ClipCompressor.pyw`**. For a taskbar/desktop icon, make a shortcut to
  `pythonw.exe "<path>\ClipCompressor.pyw"` and set its icon to `icon.ico`.
- Drop clips into the window, or click **Add clips...**. Dropping files onto the shortcut
  itself also opens the window with them loaded.
- Each row previews the output resolution, estimated size, and a rough quality rating
  before anything is encoded. Change **Target size** to re-plan.
- **Save to:** pick a folder, or **Same as clip** to save next to the original.
  Output is named `<clip>_compressed.mp4` and never overwrites an existing file.
- **Compress**, then double-click a finished row to show the file in Explorer.

Command line works too: `py compress.py clip.mp4 --size 20 --out D:\Somewhere`

## How it compresses

- Two-pass libx264 (preset `medium`), bitrate computed from clip length to land ~4% under the
  target. If a result still comes out over, it re-encodes at a lower bitrate (up to 2 retries).
- If the bitrate gets too low for the resolution, it steps down to 1080p, then 720p, then 480p.
  Framerate is kept.
- Multiple audio tracks (e.g. game + mic) are mixed into one stereo AAC track.
- Clips already under the target are skipped. Clips too long to fit at a watchable bitrate
  are marked *Too long for this size*.

## Running from source

- Python 3 with `tkinterdnd2` (`py -m pip install tkinterdnd2`). Tested on Python 3.13.
- `ffmpeg` / `ffprobe` on PATH

Settings (target size, save folder) are stored in `settings.json` next to the script.

## Building the exe

`powershell -ExecutionPolicy Bypass -File build.ps1` produces `dist\ClipCompressor.exe`, a single
file with Python and FFmpeg inside, so it runs without anything installed. It bundles whatever
`ffmpeg`/`ffprobe` are on your PATH and needs `py -m pip install pyinstaller tkinterdnd2`.
The exe saves its settings to `%APPDATA%\ClipCompressor\settings.json`.

The icon is drawn by `tools/make_icon.py` (needs Pillow) and written to `icon.ico`.

## License

Clip Compressor is free software: you can redistribute it and/or modify it under the terms of
the GNU General Public License as published by the Free Software Foundation, either version 3
of the License, or (at your option) any later version. See [LICENSE](LICENSE).

It uses [FFmpeg](https://ffmpeg.org), which is licensed under the GPL v3.
