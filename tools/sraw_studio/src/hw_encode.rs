use std::collections::HashSet;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::OnceLock;

/// Resolves the `ffmpeg` binary safely without searching CWD on Windows:
/// 1. `SRAW_FFMPEG_PATH` environment variable (if set and points to a file)
/// 2. `<exe_dir>/ffmpeg/ffmpeg(.exe)` or `<exe_dir>/ffmpeg/bin/ffmpeg(.exe)`
/// 3. Sibling binary next to `sraw_studio.exe`
/// 4. Explicit directories in `PATH` (skipping empty / `.` entries on Windows)
/// 5. Fallback to bare `"ffmpeg"`
pub fn resolve_ffmpeg_path() -> PathBuf {
    if let Ok(env_p) = std::env::var("SRAW_FFMPEG_PATH") {
        let p = PathBuf::from(env_p);
        if p.is_file() {
            return p;
        }
    }

    #[cfg(target_os = "windows")]
    let bin_name = "ffmpeg.exe";
    #[cfg(not(target_os = "windows"))]
    let bin_name = "ffmpeg";

    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let candidates = [
                dir.join("ffmpeg").join(bin_name),
                dir.join("ffmpeg").join("bin").join(bin_name),
                dir.join(bin_name),
            ];
            for cand in candidates {
                if cand.is_file() {
                    return cand;
                }
            }
        }
    }

    if let Some(path_os) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path_os) {
            if dir.as_os_str().is_empty() || dir == std::path::Path::new(".") {
                continue;
            }
            let cand = dir.join(bin_name);
            if cand.is_file() {
                return cand;
            }
        }
    }

    PathBuf::from(bin_name)
}

/// Creates a `Command` targeting the resolved `ffmpeg` binary with `CREATE_NO_WINDOW` on Windows.
pub fn ffmpeg_command() -> Command {
    static FFMPEG_BIN: OnceLock<PathBuf> = OnceLock::new();
    let bin = FFMPEG_BIN.get_or_init(resolve_ffmpeg_path);
    let mut cmd = Command::new(bin);
    configure_no_window(&mut cmd);
    cmd
}

/// Target output color space for FFmpeg video export (drives both range scaling and VUI/NCLC tags).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExportColorSpace {
    /// Rec.709 primaries + BT.709 OETF, studio TV range (64..940 in 10-bit).
    Rec709,
    /// Rec.709/sRGB primaries + IEC 61966-2-1 sRGB OETF, studio TV range.
    Srgb,
    /// Sony S-Log3 (S-Gamut3.Cine or S-Gamut3): full 10-bit range (0..1023) so 0% black = code 95
    /// and 18% gray = code 420 are preserved verbatim without TV-range black lift (+50 codes).
    SLog3,
    /// Scene-linear Rec.709 primaries: full range + linear transfer.
    Linear,
}

/// Returns the FFmpeg `-vf` scale filter and VUI/NCLC color metadata args for `cs`.
pub fn color_vf_and_vui_args(cs: ExportColorSpace) -> (&'static str, [&'static str; 8]) {
    match cs {
        ExportColorSpace::Rec709 => (
            "scale=in_range=full:out_range=tv:out_color_matrix=bt709",
            [
                "-color_range", "tv",
                "-colorspace", "bt709",
                "-color_primaries", "bt709",
                "-color_trc", "bt709",
            ],
        ),
        ExportColorSpace::Srgb => (
            "scale=in_range=full:out_range=tv:out_color_matrix=bt709",
            [
                "-color_range", "tv",
                "-colorspace", "bt709",
                "-color_primaries", "bt709",
                "-color_trc", "iec61966-2-1",
            ],
        ),
        ExportColorSpace::SLog3 => (
            "scale=in_range=full:out_range=full:out_color_matrix=bt709",
            [
                "-color_range", "pc",
                "-colorspace", "bt709",
                "-color_primaries", "unspecified",
                "-color_trc", "unspecified",
            ],
        ),
        ExportColorSpace::Linear => (
            "scale=in_range=full:out_range=full:out_color_matrix=bt709",
            [
                "-color_range", "pc",
                "-colorspace", "bt709",
                "-color_primaries", "bt709",
                "-color_trc", "linear",
            ],
        ),
    }
}

/// Appends both range-accurate `-vf scale=...` and standard VUI / NCLC color metadata flags.
pub fn append_color_vf_and_vui_args(cmd: &mut Command, cs: ExportColorSpace) {
    let (vf, vui) = color_vf_and_vui_args(cs);
    cmd.args(["-vf", vf]);
    cmd.args(vui);
}

/// Selected H.265 10-bit encoder (hardware-accelerated when verified available, else CPU `libx265`).
#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HevcEncoder {
    Nvenc,
    Amf,
    Qsv,
    VideoToolbox,
    Libx265,
}

impl HevcEncoder {
    pub fn codec_name(self) -> &'static str {
        match self {
            Self::Nvenc => "hevc_nvenc",
            Self::Amf => "hevc_amf",
            Self::Qsv => "hevc_qsv",
            Self::VideoToolbox => "hevc_videotoolbox",
            Self::Libx265 => "libx265",
        }
    }

    pub fn display_label(self) -> &'static str {
        match self {
            Self::Nvenc => "hevc_nvenc (NVIDIA 硬件加速)",
            Self::Amf => "hevc_amf (AMD 硬件加速)",
            Self::Qsv => "hevc_qsv (Intel 硬件加速)",
            Self::VideoToolbox => "hevc_videotoolbox (Apple 硬件加速)",
            Self::Libx265 => "libx265 (CPU 软编)",
        }
    }

    #[allow(dead_code)]
    pub fn is_hardware(self) -> bool {
        !matches!(self, Self::Libx265)
    }

    pub fn append_ffmpeg_args(self, cmd: &mut Command) {
        match self {
            Self::Nvenc => {
                cmd.args([
                    "-c:v", "hevc_nvenc",
                    "-profile:v", "main10",
                    "-pix_fmt", "p010le",
                    "-rc", "vbr",
                    "-b:v", "0",
                    "-cq", "19",
                    "-preset", "p5",
                    "-tag:v", "hvc1",
                ]);
            }
            Self::Amf => {
                cmd.args([
                    "-c:v", "hevc_amf",
                    "-profile:v", "main10",
                    "-pix_fmt", "p010le",
                    "-rc", "cqp",
                    "-quality", "quality",
                    "-qp_i", "18",
                    "-qp_p", "20",
                    "-tag:v", "hvc1",
                ]);
            }
            Self::Qsv => {
                cmd.args([
                    "-c:v", "hevc_qsv",
                    "-profile:v", "main10",
                    "-pix_fmt", "p010le",
                    "-global_quality", "19",
                    "-tag:v", "hvc1",
                ]);
            }
            Self::VideoToolbox => {
                cmd.args([
                    "-c:v", "hevc_videotoolbox",
                    "-profile:v", "main10",
                    "-pix_fmt", "p010le",
                    "-q:v", "65",
                    "-tag:v", "hvc1",
                ]);
            }
            Self::Libx265 => {
                cmd.args([
                    "-c:v", "libx265",
                    "-crf", "18",
                    "-preset", "medium",
                    "-pix_fmt", "yuv420p10le",
                    "-tag:v", "hvc1",
                ]);
            }
        }
    }
}

/// Selected H.264 8-bit encoder for Live Photo / Motion Photo export.
#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum H264Encoder {
    Nvenc,
    Amf,
    Qsv,
    VideoToolbox,
    Libx264,
}

impl H264Encoder {
    pub fn codec_name(self) -> &'static str {
        match self {
            Self::Nvenc => "h264_nvenc",
            Self::Amf => "h264_amf",
            Self::Qsv => "h264_qsv",
            Self::VideoToolbox => "h264_videotoolbox",
            Self::Libx264 => "libx264",
        }
    }

    #[allow(dead_code)]
    pub fn display_label(self) -> &'static str {
        match self {
            Self::Nvenc => "h264_nvenc (NVIDIA 硬件加速)",
            Self::Amf => "h264_amf (AMD 硬件加速)",
            Self::Qsv => "h264_qsv (Intel 硬件加速)",
            Self::VideoToolbox => "h264_videotoolbox (Apple 硬件加速)",
            Self::Libx264 => "libx264 (CPU 软编)",
        }
    }

    pub fn append_ffmpeg_args(self, cmd: &mut Command) {
        match self {
            Self::Nvenc => {
                cmd.args([
                    "-c:v", "h264_nvenc",
                    "-rc", "vbr",
                    "-b:v", "0",
                    "-cq", "18",
                    "-preset", "p4",
                    "-pix_fmt", "yuv420p",
                ]);
            }
            Self::Amf => {
                cmd.args([
                    "-c:v", "h264_amf",
                    "-rc", "cqp",
                    "-quality", "balanced",
                    "-qp_i", "18",
                    "-qp_p", "20",
                    "-pix_fmt", "yuv420p",
                ]);
            }
            Self::Qsv => {
                cmd.args([
                    "-c:v", "h264_qsv",
                    "-global_quality", "18",
                    "-pix_fmt", "nv12",
                ]);
            }
            Self::VideoToolbox => {
                cmd.args([
                    "-c:v", "h264_videotoolbox",
                    "-q:v", "68",
                    "-pix_fmt", "yuv420p",
                ]);
            }
            Self::Libx264 => {
                cmd.args([
                    "-c:v", "libx264",
                    "-crf", "18",
                    "-preset", "fast",
                    "-pix_fmt", "yuv420p",
                ]);
            }
        }
    }
}

pub fn configure_no_window(cmd: &mut Command) {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = cmd;
    }
}

fn hw_encode_disabled_by_env() -> bool {
    std::env::var("SRAW_DISABLE_HW_ENCODE")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false)
}

/// Parses `ffmpeg -hide_banner -encoders` stdout into a set of encoder names.
pub fn parse_ffmpeg_encoders_list(stdout: &str) -> HashSet<String> {
    let mut set = HashSet::new();
    for line in stdout.lines() {
        let trimmed = line.trim_start();
        // Format: " V..... libx265              libx265 H.265 / HEVC"
        if trimmed.len() > 8 && trimmed.starts_with('V') {
            let mut parts = trimmed.split_whitespace();
            let Some(flags) = parts.next() else {
                continue;
            };
            if flags.len() != 6 {
                continue;
            }
            if let Some(name) = parts.next() {
                if name != "=" {
                    set.insert(name.to_string());
                }
            }
        }
    }
    set
}

fn list_compiled_encoders() -> HashSet<String> {
    let mut cmd = ffmpeg_command();
    cmd.args(["-hide_banner", "-encoders"])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    match cmd.output() {
        Ok(out) if out.status.success() => {
            let text = String::from_utf8_lossy(&out.stdout);
            parse_ffmpeg_encoders_list(&text)
        }
        _ => HashSet::new(),
    }
}

/// Runs a 1-frame null encode test with the exact production encoder arguments to verify
/// the GPU hardware encoder genuinely supports our flags (e.g. main10/p010le/vbr/cqp) on this driver.
fn probe_encoder_live<F: FnOnce(&mut Command)>(append_args: F) -> bool {
    let mut cmd = ffmpeg_command();
    cmd.args([
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:d=0.04",
        "-frames:v",
        "1",
    ]);
    append_args(&mut cmd);
    cmd.args(["-f", "null", "-"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    cmd.status().map(|s| s.success()).unwrap_or(false)
}

fn platform_hevc_candidates() -> &'static [HevcEncoder] {
    #[cfg(target_os = "macos")]
    {
        &[HevcEncoder::VideoToolbox]
    }
    #[cfg(target_os = "windows")]
    {
        &[HevcEncoder::Nvenc, HevcEncoder::Amf, HevcEncoder::Qsv]
    }
    #[cfg(all(not(target_os = "macos"), not(target_os = "windows")))]
    {
        &[HevcEncoder::Nvenc]
    }
}

fn platform_h264_candidates() -> &'static [H264Encoder] {
    #[cfg(target_os = "macos")]
    {
        &[H264Encoder::VideoToolbox]
    }
    #[cfg(target_os = "windows")]
    {
        &[H264Encoder::Nvenc, H264Encoder::Amf, H264Encoder::Qsv]
    }
    #[cfg(all(not(target_os = "macos"), not(target_os = "windows")))]
    {
        &[H264Encoder::Nvenc]
    }
}

/// Detects the best verified H.265 10-bit encoder for the requested output dimensions.
/// Falls back to `libx265` when frame dimensions exceed 4096 px (AMF/QSV hardware limits).
pub fn detect_hevc_encoder_for_size(width: u32, height: u32) -> HevcEncoder {
    let enc = detect_hevc_encoder();
    if width > 4096 || height > 4096 {
        match enc {
            HevcEncoder::Amf | HevcEncoder::Qsv => HevcEncoder::Libx265,
            _ if width > 8192 || height > 8192 => HevcEncoder::Libx265,
            other => other,
        }
    } else {
        enc
    }
}

/// Detects the best verified H.265 10-bit encoder (cached once per session).
pub fn detect_hevc_encoder() -> HevcEncoder {
    static CACHED: OnceLock<HevcEncoder> = OnceLock::new();
    *CACHED.get_or_init(|| {
        if hw_encode_disabled_by_env() {
            return HevcEncoder::Libx265;
        }
        let available = list_compiled_encoders();
        for &cand in platform_hevc_candidates() {
            if available.contains(cand.codec_name())
                && probe_encoder_live(|cmd| cand.append_ffmpeg_args(cmd))
            {
                return cand;
            }
        }
        HevcEncoder::Libx265
    })
}

/// Detects the best verified H.264 8-bit encoder for Live Photo export (cached once per session).
pub fn detect_h264_encoder() -> H264Encoder {
    static CACHED: OnceLock<H264Encoder> = OnceLock::new();
    *CACHED.get_or_init(|| {
        if hw_encode_disabled_by_env() {
            return H264Encoder::Libx264;
        }
        let available = list_compiled_encoders();
        for &cand in platform_h264_candidates() {
            if available.contains(cand.codec_name())
                && probe_encoder_live(|cmd| cand.append_ffmpeg_args(cmd))
            {
                return cand;
            }
        }
        H264Encoder::Libx264
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_ffmpeg_encoders_list() {
        let sample = r#"Encoders:
 V..... = Video
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10
 V....D h264_nvenc           NVIDIA NVENC H.264 encoder
 V....D libx265              libx265 H.265 / HEVC
 V....D hevc_nvenc           NVIDIA NVENC hevc encoder
 A....D aac                  AAC (Advanced Audio Coding)
"#;
        let set = parse_ffmpeg_encoders_list(sample);
        assert!(set.contains("libx264"));
        assert!(set.contains("h264_nvenc"));
        assert!(set.contains("libx265"));
        assert!(set.contains("hevc_nvenc"));
        assert!(!set.contains("="));
        assert!(!set.contains("aac"));
    }

    #[test]
    fn test_hevc_and_h264_fallback_labels() {
        assert!(!HevcEncoder::Libx265.is_hardware());
        assert!(HevcEncoder::Nvenc.is_hardware());
        assert_eq!(HevcEncoder::Libx265.codec_name(), "libx265");
        assert_eq!(H264Encoder::Libx264.codec_name(), "libx264");
    }

    #[test]
    fn test_export_color_vf_and_vui_args() {
        let (vf709, vui709) = color_vf_and_vui_args(ExportColorSpace::Rec709);
        assert!(vf709.contains("out_range=tv"));
        assert!(vui709.contains(&"bt709"));

        let (vf_srgb, vui_srgb) = color_vf_and_vui_args(ExportColorSpace::Srgb);
        assert!(vf_srgb.contains("out_range=tv"));
        assert!(vui_srgb.contains(&"iec61966-2-1"));

        // S-Log3 MUST preserve full 0..1023 range so Sony code 95/420/1023 is never lifted
        let (vf_s3, vui_s3) = color_vf_and_vui_args(ExportColorSpace::SLog3);
        assert!(vf_s3.contains("out_range=full"));
        assert!(vui_s3.contains(&"pc"));
        assert!(vui_s3.contains(&"unspecified"));

        let (vf_lin, vui_lin) = color_vf_and_vui_args(ExportColorSpace::Linear);
        assert!(vf_lin.contains("out_range=full"));
        assert!(vui_lin.contains(&"linear"));
    }
}
