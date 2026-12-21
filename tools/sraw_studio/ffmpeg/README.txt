Place ffmpeg.exe (or ffmpeg on macOS/Linux) in this directory (or ffmpeg/bin/).
SRAW Studio checks in order:
  1. SRAW_FFMPEG_PATH environment variable
  2. <exe_dir>/ffmpeg/ffmpeg(.exe)
  3. <exe_dir>/ffmpeg/bin/ffmpeg(.exe)
  4. <exe_dir>/ffmpeg(.exe)
  5. System PATH
