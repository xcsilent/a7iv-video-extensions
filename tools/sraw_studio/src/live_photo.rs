use crate::ai_denoise::{AiDenoiseEngine, AiDenoiseProgress};
use parking_lot::Mutex;
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{self, SyncSender};
use std::sync::Arc;
use std::thread;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiveFormat {
    AppleLivePhoto,     // Paired .JPG (Apple MakerNote ContentIdentifier) + .MOV (QuickTime ContentIdentifier)
    AndroidMotionPhoto, // Single .JPG (XMP GCamera:MotionPhoto + appended .MP4)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiveAiDenoiseMode {
    Off,
    CoverOnly,
    AllFrames,
}

impl LiveAiDenoiseMode {
    pub fn label(self) -> &'static str {
        match self {
            LiveAiDenoiseMode::Off => "关",
            LiveAiDenoiseMode::CoverOnly => "仅封面",
            LiveAiDenoiseMode::AllFrames => "全帧",
        }
    }

    pub fn summary_tag(self) -> &'static str {
        match self {
            LiveAiDenoiseMode::Off => "",
            LiveAiDenoiseMode::CoverOnly => " · AI封面降噪",
            LiveAiDenoiseMode::AllFrames => " · AI全帧降噪",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiveResolution {
    Original,
    Res2K,
    Res1080p,
}

impl LiveResolution {
    pub fn label(self) -> &'static str {
        match self {
            LiveResolution::Original => "原画",
            LiveResolution::Res2K => "2K",
            LiveResolution::Res1080p => "1080P",
        }
    }

    pub fn ffmpeg_scale_filter(self) -> &'static str {
        match self {
            LiveResolution::Original => {
                "scale=trunc(iw/2)*2:trunc(ih/2)*2:out_color_matrix=bt709:out_range=tv"
            }
            LiveResolution::Res2K => {
                "scale='min(2560,iw)':-2:flags=lanczos:out_color_matrix=bt709:out_range=tv"
            }
            LiveResolution::Res1080p => {
                "scale='min(1920,iw)':-2:flags=lanczos:out_color_matrix=bt709:out_range=tv"
            }
        }
    }

    pub fn ffmpeg_jpeg_scale_filter(self) -> Option<&'static str> {
        match self {
            LiveResolution::Original => None,
            LiveResolution::Res2K => Some("scale='min(2560,iw)':-2:flags=lanczos"),
            LiveResolution::Res1080p => Some("scale='min(1920,iw)':-2:flags=lanczos"),
        }
    }

    pub fn effective_width(self, src_w: u32) -> u32 {
        match self {
            LiveResolution::Original => src_w & !1,
            LiveResolution::Res2K => src_w.min(2560) & !1,
            LiveResolution::Res1080p => src_w.min(1920) & !1,
        }
    }
}

#[derive(Debug, Clone)]
pub struct LiveExportOutcome {
    pub format: LiveFormat,
    pub ai_mode: LiveAiDenoiseMode,
    pub primary_jpg: PathBuf,
    pub paired_mov: Option<PathBuf>,
    pub out_dir: PathBuf,
    pub frames: usize,
    pub elapsed_sec: f64,
}

pub struct LiveFramePacket {
    pub frame_idx: usize,
    pub rgb16: Vec<u16>,
}

#[derive(Debug, Clone)]
pub struct LiveExportProgress {
    pub done_frames: usize,
    pub total_frames: usize,
    pub stage: String,
    pub ai_mode: LiveAiDenoiseMode,
    pub ai_active: bool,
    pub ai_frame_idx: usize,
}

pub struct LiveExportConfig {
    pub format: LiveFormat,
    pub resolution: LiveResolution,
    pub apply_grading: bool,
    pub start_frame: usize,
    pub end_frame: usize,
    pub key_frame: usize,
    pub fps_num: u32,
    pub fps_den: u32,
    pub fps: f64,
    pub width: u32,
    pub height: u32,
    pub wav_path: Option<PathBuf>,
    pub uuid: String,
    pub out_dir: PathBuf,
    pub stem: String,
    pub tmp_video_path: PathBuf,
    pub ai_mode: LiveAiDenoiseMode,
    pub ai_model_path: Option<PathBuf>,
    pub ai_strength: f32,
    pub input_is_linear: bool,
    pub was_playing: bool,
    pub restore_frame: usize,
}

pub struct LiveExportJob {
    pub apply_grading: bool,
    pub start_frame: usize,
    pub end_frame: usize,
    pub next_frame: usize,
    pub frame_tx: Option<SyncSender<LiveFramePacket>>,
    pub in_flight: Arc<AtomicUsize>,
    pub cancel: Arc<AtomicBool>,
    pub progress: Arc<Mutex<LiveExportProgress>>,
    pub ai_progress: Arc<Mutex<AiDenoiseProgress>>,
    pub result: Arc<Mutex<Option<Result<LiveExportOutcome, String>>>>,
    pub was_playing: bool,
    pub restore_frame: usize,
}

impl Drop for LiveExportJob {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
        self.frame_tx = None;
    }
}

impl LiveExportJob {
    pub fn spawn(cfg: LiveExportConfig) -> Self {
        let total_frames = cfg.end_frame.saturating_sub(cfg.start_frame) + 1;
        let (tx, rx) = mpsc::sync_channel::<LiveFramePacket>(2);
        let in_flight = Arc::new(AtomicUsize::new(0));
        let cancel = Arc::new(AtomicBool::new(false));
        let effective_ai_mode = if cfg.ai_model_path.is_some() {
            cfg.ai_mode
        } else {
            LiveAiDenoiseMode::Off
        };
        let progress = Arc::new(Mutex::new(LiveExportProgress {
            done_frames: 0,
            total_frames,
            stage: "正在初始化实况编码器...".to_string(),
            ai_mode: effective_ai_mode,
            ai_active: false,
            ai_frame_idx: 0,
        }));
        let ai_progress = Arc::new(Mutex::new(AiDenoiseProgress {
            done_tiles: 0,
            total_tiles: 1,
            elapsed_sec: 0.0,
            stage: String::new(),
        }));
        let result: Arc<Mutex<Option<Result<LiveExportOutcome, String>>>> =
            Arc::new(Mutex::new(None));

        let in_flight_t = Arc::clone(&in_flight);
        let cancel_t = Arc::clone(&cancel);
        let progress_t = Arc::clone(&progress);
        let ai_progress_t = Arc::clone(&ai_progress);
        let result_t = Arc::clone(&result);
        let apply_grading = cfg.apply_grading;
        let start_frame = cfg.start_frame;
        let end_frame = cfg.end_frame;
        let was_playing = cfg.was_playing;
        let restore_frame = cfg.restore_frame;

        let _ = thread::Builder::new()
            .name("live-export-worker".into())
            .spawn(move || {
                let started_at = Instant::now();
                let outcome = (|| -> Result<LiveExportOutcome, String> {
                    if cancel_t.load(Ordering::Relaxed) {
                        return Err("已取消 Live 实况图导出".to_string());
                    }
                    let (mut child, stderr_tail) = spawn_live_video_ffmpeg(
                        cfg.format,
                        cfg.resolution,
                        cfg.width,
                        cfg.height,
                        cfg.fps_num,
                        cfg.fps_den,
                        cfg.start_frame,
                        cfg.end_frame,
                        cfg.wav_path.as_deref(),
                        &cfg.uuid,
                        &cfg.tmp_video_path,
                    )?;
                    let mut stdin = child
                        .stdin
                        .take()
                        .ok_or_else(|| "ffmpeg stdin 不可用".to_string())?;

                    let mut ai_engine = match (effective_ai_mode, cfg.ai_model_path.as_ref()) {
                        (LiveAiDenoiseMode::AllFrames, Some(model_path)) => {
                            {
                                let mut p = progress_t.lock();
                                p.stage = "正在加载 ONNX AI 全帧降噪模型...".to_string();
                            }
                            Some(AiDenoiseEngine::from_model_path(model_path.clone()))
                        }
                        _ => None,
                    };

                    let mut key_rgb16: Option<Vec<u16>> = None;
                    let mut done = 0usize;

                    for pkt in rx {
                        in_flight_t.fetch_sub(1, Ordering::Relaxed);
                        if cancel_t.load(Ordering::Relaxed) {
                            drop(stdin);
                            let _ = child.kill();
                            let _ = child.wait();
                            let _ = fs::remove_file(&cfg.tmp_video_path);
                            return Err("已取消 Live 实况图导出".to_string());
                        }
                        let mut frame_rgb = pkt.rgb16;
                        if let Some(ai) = ai_engine.as_mut() {
                            {
                                let mut ap = ai_progress_t.lock();
                                ap.done_tiles = 0;
                                ap.total_tiles = 1;
                                ap.elapsed_sec = 0.0;
                                ap.stage = format!("帧 {}/{} AI 降噪中...", done + 1, total_frames);
                            }
                            {
                                let mut p = progress_t.lock();
                                p.done_frames = done;
                                p.ai_frame_idx = done + 1;
                                p.ai_active = true;
                                p.stage = format!("正在全帧 AI 降噪 ({}/{})...", done + 1, total_frames);
                            }
                            match ai.denoise_rgb16(
                                cfg.width,
                                cfg.height,
                                &frame_rgb,
                                cfg.ai_strength,
                                cfg.input_is_linear,
                                Some(&cancel_t),
                                Some(&ai_progress_t),
                            ) {
                                Ok(den) => frame_rgb = den,
                                Err(e) => {
                                    progress_t.lock().ai_active = false;
                                    drop(stdin);
                                    let _ = child.kill();
                                    let _ = child.wait();
                                    let _ = fs::remove_file(&cfg.tmp_video_path);
                                    if cancel_t.load(Ordering::Relaxed) {
                                        return Err("已取消 Live 实况图导出".to_string());
                                    }
                                    return Err(format!("Live 全帧 AI 降噪失败: {}", e));
                                }
                            }
                            progress_t.lock().ai_active = false;
                        }
                        if pkt.frame_idx == cfg.key_frame {
                            key_rgb16 = Some(frame_rgb.clone());
                        }
                        {
                            let mut p = progress_t.lock();
                            p.done_frames = done;
                            p.stage = if effective_ai_mode == LiveAiDenoiseMode::AllFrames {
                                format!("正在编码 AI 降噪帧 ({}/{})...", done + 1, total_frames)
                            } else {
                                format!("正在编码 Live 动态帧 ({}/{})...", done + 1, total_frames)
                            };
                        }
                        let bytes: &[u8] = bytemuck::cast_slice(&frame_rgb);
                        if let Err(e) = stdin.write_all(bytes) {
                            drop(stdin);
                            let _ = child.kill();
                            let _ = child.wait();
                            let _ = fs::remove_file(&cfg.tmp_video_path);
                            let tail = stderr_tail.lock().trim().to_string();
                            return Err(if tail.is_empty() {
                                format!("ffmpeg 写入失败: {}", e)
                            } else {
                                format!("ffmpeg 写入失败: {} | ffmpeg: {}", e, tail)
                            });
                        }
                        done += 1;
                        progress_t.lock().done_frames = done;
                    }

                    if cancel_t.load(Ordering::Relaxed) {
                        drop(stdin);
                        let _ = child.kill();
                        let _ = child.wait();
                        let _ = fs::remove_file(&cfg.tmp_video_path);
                        return Err("已取消 Live 实况图导出".to_string());
                    }

                    {
                        let mut p = progress_t.lock();
                        p.stage = "正在封尾动态视频流...".to_string();
                    }
                    drop(stdin);
                    match child.wait() {
                        Ok(st) if st.success() => {}
                        Ok(st) => {
                            let _ = fs::remove_file(&cfg.tmp_video_path);
                            let tail = stderr_tail.lock().trim().to_string();
                            return Err(format!(
                                "ffmpeg 异常退出 ({}): {}",
                                st,
                                if tail.is_empty() {
                                    "无 stderr 输出"
                                } else {
                                    tail.as_str()
                                }
                            ));
                        }
                        Err(e) => {
                            let _ = fs::remove_file(&cfg.tmp_video_path);
                            return Err(format!("等待 ffmpeg 失败: {}", e));
                        }
                    }

                    if cancel_t.load(Ordering::Relaxed) {
                        let _ = fs::remove_file(&cfg.tmp_video_path);
                        return Err("已取消 Live 实况图导出".to_string());
                    }

                    // Run optional AI denoise on cover keyframe (CoverOnly mode; AllFrames already denoised it)
                    let mut final_key = key_rgb16
                        .ok_or_else(|| "未能捕获封面帧像素数据".to_string())?;
                    if effective_ai_mode == LiveAiDenoiseMode::CoverOnly {
                        if let Some(model_path) = cfg.ai_model_path {
                            {
                                let mut ap = ai_progress_t.lock();
                                ap.done_tiles = 0;
                                ap.total_tiles = 1;
                                ap.elapsed_sec = 0.0;
                                ap.stage = "封面帧 AI 降噪中...".to_string();
                            }
                            {
                                let mut p = progress_t.lock();
                                p.stage = "正在对封面帧执行 AI 降噪...".to_string();
                                p.ai_active = true;
                            }
                            let mut ai = AiDenoiseEngine::from_model_path(model_path);
                            match ai.denoise_rgb16(
                                cfg.width,
                                cfg.height,
                                &final_key,
                                cfg.ai_strength,
                                cfg.input_is_linear,
                                Some(&cancel_t),
                                Some(&ai_progress_t),
                            ) {
                                Ok(den) => final_key = den,
                                Err(e) => {
                                    progress_t.lock().ai_active = false;
                                    let _ = fs::remove_file(&cfg.tmp_video_path);
                                    if cancel_t.load(Ordering::Relaxed) {
                                        return Err("已取消 Live 实况图导出".to_string());
                                    }
                                    return Err(format!("Live 封面 AI 降噪失败: {}", e));
                                }
                            }
                            progress_t.lock().ai_active = false;
                        }
                    }

                    {
                        let mut p = progress_t.lock();
                        p.stage = "正在封装 Live 实况图 (JPG/EXIF/XMP)...".to_string();
                    }
                    finalize_live_export_data(
                        cfg.format,
                        effective_ai_mode,
                        cfg.resolution,
                        cfg.start_frame,
                        cfg.key_frame,
                        total_frames,
                        cfg.fps,
                        cfg.width,
                        cfg.height,
                        &cfg.uuid,
                        &cfg.out_dir,
                        &cfg.stem,
                        &cfg.tmp_video_path,
                        &final_key,
                        started_at,
                    )
                })();
                *result_t.lock() = Some(outcome);
            });

        Self {
            apply_grading,
            start_frame,
            end_frame,
            next_frame: start_frame,
            frame_tx: Some(tx),
            in_flight,
            cancel,
            progress,
            ai_progress,
            result,
            was_playing,
            restore_frame,
        }
    }

    pub fn total_frames(&self) -> usize {
        self.end_frame.saturating_sub(self.start_frame) + 1
    }

    pub fn done_frames(&self) -> usize {
        self.progress.lock().done_frames
    }

    pub fn stage_text(&self) -> String {
        let p = self.progress.lock().clone();
        if p.ai_active {
            let ap = self.ai_progress.lock().clone();
            if ap.total_tiles > 0 {
                return match p.ai_mode {
                    LiveAiDenoiseMode::AllFrames => format!(
                        "全帧 AI 降噪 帧 {}/{} · 分块 {}/{}...",
                        p.ai_frame_idx.max(1),
                        p.total_frames.max(1),
                        ap.done_tiles,
                        ap.total_tiles
                    ),
                    LiveAiDenoiseMode::CoverOnly => format!(
                        "封面帧 AI 降噪 ({}/{})...",
                        ap.done_tiles, ap.total_tiles
                    ),
                    LiveAiDenoiseMode::Off => p.stage,
                };
            }
        }
        p.stage
    }

    pub fn fraction(&self) -> f32 {
        let p = self.progress.lock().clone();
        let ap_frac = self.ai_progress.lock().fraction();
        compute_live_progress_fraction(&p, ap_frac)
    }
}

pub(crate) fn compute_live_progress_fraction(p: &LiveExportProgress, ai_tile_frac: f32) -> f32 {
    let t = p.total_frames.max(1) as f32;
    let tile = ai_tile_frac.clamp(0.0, 1.0);
    match p.ai_mode {
        LiveAiDenoiseMode::AllFrames => {
            let sub = if p.ai_active { tile } else { 0.0 };
            (((p.done_frames as f32 + sub) / t) * 0.96).clamp(0.0, 0.99)
        }
        LiveAiDenoiseMode::CoverOnly => {
            if p.ai_active {
                // Frame encoding = 0..85%, AI cover = 85..98%
                (0.85 + tile * 0.13).clamp(0.0, 0.99)
            } else {
                ((p.done_frames as f32 / t) * 0.85).clamp(0.0, 0.99)
            }
        }
        LiveAiDenoiseMode::Off => ((p.done_frames as f32 / t) * 0.95).clamp(0.0, 0.99),
    }
}

/// Generate a deterministic-format RFC 4122 v4-like uppercase UUID string without external crates.
pub fn generate_uuid() -> String {
    static SEQ: AtomicU64 = AtomicU64::new(1);
    let seq = SEQ.fetch_add(1, Ordering::Relaxed) as u128;
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let pid = std::process::id() as u128;
    let mut s1 = (nanos ^ (pid << 40) ^ (seq << 11) ^ 0x9E37_79B9_7F4A_7C15) as u64;
    let mut s2 = (nanos.rotate_left(29) ^ (pid << 17) ^ seq.wrapping_mul(0x94D0_49BB_1331_11EB) ^ 0xBF58_476D_1CE4_E5B9) as u64;
    // SplitMix64 mixing
    let mix = |x: &mut u64| -> u64 {
        *x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = *x;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    };
    let a = mix(&mut s1);
    let b = mix(&mut s2);
    let p1 = (a >> 32) as u32;
    let p2 = ((a >> 16) & 0xFFFF) as u16;
    let p3 = (((a & 0xFFFF) as u16) & 0x0FFF) | 0x4000;
    let p4 = (((b >> 48) as u16) & 0x3FFF) | 0x8000;
    let p5 = b & 0x0000_FFFF_FFFF_FFFF;
    format!("{:08X}-{:04X}-{:04X}-{:04X}-{:012X}", p1, p2, p3, p4, p5)
}

#[allow(clippy::too_many_arguments)]
pub fn spawn_live_video_ffmpeg(
    format: LiveFormat,
    resolution: LiveResolution,
    width: u32,
    height: u32,
    fps_num: u32,
    fps_den: u32,
    start_frame: usize,
    end_frame: usize,
    wav_path: Option<&Path>,
    uuid: &str,
    out_video_path: &Path,
) -> Result<(Child, Arc<Mutex<String>>), String> {
    let fnum = fps_num.max(1);
    let fden = fps_den.max(1);
    let fps = fnum as f64 / fden as f64;
    let fps_str = format!("{}/{}", fnum, fden);
    let size_str = format!("{}x{}", width, height);
    let mut cmd = crate::hw_encode::ffmpeg_command();
    cmd.arg("-y")
        .arg("-f")
        .arg("rawvideo")
        .arg("-pix_fmt")
        .arg("rgb48le")
        .arg("-s")
        .arg(&size_str)
        .arg("-r")
        .arg(&fps_str)
        .arg("-i")
        .arg("-");

    let has_audio = if let Some(wp) = wav_path {
        if wp.exists() {
            let ss = start_frame as f64 / fps;
            let dur = (end_frame.saturating_sub(start_frame) + 1) as f64 / fps;
            cmd.arg("-ss")
                .arg(format!("{:.6}", ss))
                .arg("-t")
                .arg(format!("{:.6}", dur))
                .arg("-i")
                .arg(wp);
            true
        } else {
            false
        }
    } else {
        false
    };

    cmd.arg("-vf").arg(resolution.ffmpeg_scale_filter());

    // H.264 8-bit 4:2:0 for maximum iOS/macOS/Android compatibility.
    // Hardware H.264 encoders cap at 4096 px width/height -> fall back to libx264 above 4096.
    let eff_w = resolution.effective_width(width);
    let eff_h = if width > 0 {
        ((height as u64 * eff_w as u64) / width as u64) as u32
    } else {
        height
    };
    let h264_enc = if eff_w > 4096 || eff_h > 4096 {
        crate::hw_encode::H264Encoder::Libx264
    } else {
        crate::hw_encode::detect_h264_encoder()
    };
    h264_enc.append_ffmpeg_args(&mut cmd);

    // Explicit BT.709 VUI/NCLC tags so QuickTime/iOS/Resolve render exact Rec.709 color & gamma
    cmd.arg("-colorspace")
        .arg("bt709")
        .arg("-color_primaries")
        .arg("bt709")
        .arg("-color_trc")
        .arg("bt709")
        .arg("-color_range")
        .arg("tv");

    if has_audio {
        cmd.arg("-c:a")
            .arg("aac")
            .arg("-b:a")
            .arg("192k")
            .arg("-shortest");
    }

    match format {
        LiveFormat::AppleLivePhoto => {
            cmd.arg("-metadata")
                .arg(format!("com.apple.quicktime.content.identifier={}", uuid))
                .arg("-metadata")
                .arg("com.apple.quicktime.make=Sony")
                .arg("-metadata")
                .arg("com.apple.quicktime.model=ILCE-7M4")
                .arg("-movflags")
                .arg("+use_metadata_tags+faststart");
        }
        LiveFormat::AndroidMotionPhoto => {
            cmd.arg("-movflags").arg("+faststart");
        }
    }

    cmd.arg(out_video_path)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    crate::hw_encode::configure_no_window(&mut cmd);

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("无法启动本机 ffmpeg（请确认已安装并加入 PATH）: {}", e))?;
    let stderr_tail = spawn_stderr_drain(child.stderr.take());
    Ok((child, stderr_tail))
}

pub fn spawn_stderr_drain(stderr: Option<std::process::ChildStderr>) -> Arc<Mutex<String>> {
    let tail = Arc::new(Mutex::new(String::new()));
    if let Some(mut se) = stderr {
        let tail_c = Arc::clone(&tail);
        let _ = thread::Builder::new()
            .name("ffmpeg-stderr".into())
            .spawn(move || {
                let mut buf = [0u8; 1024];
                loop {
                    match se.read(&mut buf) {
                        Ok(0) | Err(_) => break,
                        Ok(n) => {
                            let s = String::from_utf8_lossy(&buf[..n]);
                            let mut dst = tail_c.lock();
                            dst.push_str(&s);
                            if dst.len() > 8192 {
                                let mut start = dst.len() - 4096;
                                while start < dst.len() && !dst.is_char_boundary(start) {
                                    start += 1;
                                }
                                dst.drain(..start);
                            }
                        }
                    }
                }
            });
    }
    tail
}

/// Encode a single 16-bit RGB keyframe buffer to high-quality JPEG via ffmpeg.
pub fn encode_keyframe_jpeg(
    rgb16: &[u16],
    width: u32,
    height: u32,
    resolution: LiveResolution,
    dst_jpg: &Path,
) -> Result<(), String> {
    let size_str = format!("{}x{}", width, height);
    let mut cmd = crate::hw_encode::ffmpeg_command();
    cmd.arg("-y")
        .arg("-f")
        .arg("rawvideo")
        .arg("-pix_fmt")
        .arg("rgb48le")
        .arg("-s")
        .arg(&size_str)
        .arg("-i")
        .arg("-");
    if let Some(vf) = resolution.ffmpeg_jpeg_scale_filter() {
        cmd.arg("-vf").arg(vf);
    }
    cmd.arg("-frames:v")
        .arg("1")
        .arg("-q:v")
        .arg("2")
        .arg(dst_jpg)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    crate::hw_encode::configure_no_window(&mut cmd);

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("无法启动 ffmpeg 生成封面 JPG: {}", e))?;
    let stderr_tail = spawn_stderr_drain(child.stderr.take());
    let write_res = if let Some(mut stdin) = child.stdin.take() {
        let bytes = bytemuck::cast_slice::<u16, u8>(rgb16);
        stdin
            .write_all(bytes)
            .map_err(|e| format!("写入封面像素失败: {}", e))
    } else {
        Err("ffmpeg 封面 stdin 不可用".to_string())
    };
    if let Err(e) = write_res {
        let _ = child.kill();
        let _ = child.wait();
        let _ = fs::remove_file(dst_jpg);
        let detail = stderr_tail.lock().lines().last().unwrap_or("").to_string();
        return Err(if detail.is_empty() { e } else { format!("{} ({})", e, detail) });
    }
    let status = child
        .wait()
        .map_err(|e| format!("等待封面编码失败: {}", e))?;
    if !status.success() {
        let _ = fs::remove_file(dst_jpg);
        let detail = stderr_tail.lock().lines().last().unwrap_or("").to_string();
        return Err(if detail.is_empty() {
            format!("ffmpeg 封面 JPG 编码失败 ({})", status)
        } else {
            format!("ffmpeg 封面 JPG 编码失败 ({}): {}", status, detail)
        });
    }
    Ok(())
}

/// Build an APP1 EXIF segment carrying Sony Make/Model + Apple MakerNote ContentIdentifier (Tag 0x0011).
/// Apple Photos pairs JPG + MOV into a native Live Photo when both share the exact same ContentIdentifier UUID.
pub fn build_apple_live_exif_app1(uuid: &str) -> Vec<u8> {
    // 1. Build Apple MakerNote blob: "Apple iOS\0\0\x01MM" + IFD with 1 entry (Tag 0x0011 = ContentIdentifier)
    // In Apple MakerNote, offsets are relative to the start of the MakerNote header ("Apple iOS...").
    let mut mn = Vec::new();
    mn.extend_from_slice(b"Apple iOS\0"); // 10 bytes
    mn.extend_from_slice(&[0x00, 0x01]); // version = 1
    mn.extend_from_slice(b"MM"); // big-endian (14 bytes total header)
    mn.extend_from_slice(&1u16.to_be_bytes()); // 1 IFD entry
    // Entry: Tag 0x0011 (ContentIdentifier), Type 2 (ASCII), Count = uuid.len() + 1
    let mut uuid_z = uuid.as_bytes().to_vec();
    uuid_z.push(0);
    let val_off = (14 + 2 + 12 + 4) as u32; // offset from start of MakerNote
    mn.extend_from_slice(&0x0011u16.to_be_bytes());
    mn.extend_from_slice(&2u16.to_be_bytes());
    mn.extend_from_slice(&(uuid_z.len() as u32).to_be_bytes());
    mn.extend_from_slice(&val_off.to_be_bytes());
    mn.extend_from_slice(&0u32.to_be_bytes()); // next IFD = 0
    mn.extend_from_slice(&uuid_z);
    if mn.len() % 2 == 1 {
        mn.push(0);
    }

    // 2. Build Big-Endian TIFF ("MM\0*\0\0\0\x08")
    // IFD0: 3 entries: Make (0x010F), Model (0x0110), ExifIFDPointer (0x8769)
    // Layout inside TIFF:
    //   0..8: TIFF header
    //   8..50: IFD0 (2 + 3*12 + 4 = 42 bytes)
    //   50..56: "Sony\0\0" (6 bytes, count=5)
    //   56..66: "ILCE-7M4\0\0" (10 bytes, count=9)
    //   66..84: ExifIFD (2 + 1*12 + 4 = 18 bytes) -> Tag 0x927C (MakerNote), Type 7 (UNDEFINED), Count = mn.len(), Off = 84
    //   84..: MakerNote bytes
    let make_bytes = b"Sony\0";
    let model_bytes = b"ILCE-7M4\0";
    let make_off: u32 = 50;
    let model_off: u32 = 56;
    let exif_ifd_off: u32 = 66;
    let mn_off: u32 = 84;

    let mut tiff = Vec::with_capacity(84 + mn.len());
    tiff.extend_from_slice(b"MM");
    tiff.extend_from_slice(&42u16.to_be_bytes());
    tiff.extend_from_slice(&8u32.to_be_bytes());

    // IFD0
    tiff.extend_from_slice(&3u16.to_be_bytes());
    // Tag 0x010F Make
    tiff.extend_from_slice(&0x010Fu16.to_be_bytes());
    tiff.extend_from_slice(&2u16.to_be_bytes());
    tiff.extend_from_slice(&(make_bytes.len() as u32).to_be_bytes());
    tiff.extend_from_slice(&make_off.to_be_bytes());
    // Tag 0x0110 Model
    tiff.extend_from_slice(&0x0110u16.to_be_bytes());
    tiff.extend_from_slice(&2u16.to_be_bytes());
    tiff.extend_from_slice(&(model_bytes.len() as u32).to_be_bytes());
    tiff.extend_from_slice(&model_off.to_be_bytes());
    // Tag 0x8769 ExifIFDPointer
    tiff.extend_from_slice(&0x8769u16.to_be_bytes());
    tiff.extend_from_slice(&4u16.to_be_bytes());
    tiff.extend_from_slice(&1u32.to_be_bytes());
    tiff.extend_from_slice(&exif_ifd_off.to_be_bytes());
    // next IFD0 = 0
    tiff.extend_from_slice(&0u32.to_be_bytes());

    // Data at 50..66
    tiff.extend_from_slice(make_bytes);
    tiff.push(0); // pad to 56
    tiff.extend_from_slice(model_bytes);
    tiff.push(0); // pad to 66

    // ExifIFD at 66..84
    tiff.extend_from_slice(&1u16.to_be_bytes());
    // Tag 0x927C MakerNote
    tiff.extend_from_slice(&0x927Cu16.to_be_bytes());
    tiff.extend_from_slice(&7u16.to_be_bytes()); // UNDEFINED
    tiff.extend_from_slice(&(mn.len() as u32).to_be_bytes());
    tiff.extend_from_slice(&mn_off.to_be_bytes());
    tiff.extend_from_slice(&0u32.to_be_bytes());

    // MakerNote at 84..
    tiff.extend_from_slice(&mn);

    // Wrap in JPEG APP1 ("Exif\0\0" + tiff)
    let payload_len = 2 + 6 + tiff.len();
    let mut app1 = Vec::with_capacity(2 + payload_len);
    app1.extend_from_slice(&[0xFF, 0xE1]);
    app1.extend_from_slice(&(payload_len as u16).to_be_bytes());
    app1.extend_from_slice(b"Exif\0\0");
    app1.extend_from_slice(&tiff);
    app1
}

/// Inject an APP1 segment after JPEG SOI (and after any leading APP0 JFIF marker so JFIF ordering stays valid).
pub fn inject_jpeg_app1(jpg_bytes: &[u8], app1_segment: &[u8]) -> Result<Vec<u8>, String> {
    if jpg_bytes.len() < 4 || jpg_bytes[0] != 0xFF || jpg_bytes[1] != 0xD8 {
        return Err("无效的 JPEG 文件头".to_string());
    }
    let mut insert_pos = 2usize;
    // Preserve leading APP0 (0xFF 0xE0) JFIF marker right after SOI per JFIF spec
    if jpg_bytes.len() >= 6 && jpg_bytes[2] == 0xFF && jpg_bytes[3] == 0xE0 {
        let seg_len = u16::from_be_bytes([jpg_bytes[4], jpg_bytes[5]]) as usize;
        if seg_len >= 2 && 2 + 2 + seg_len <= jpg_bytes.len() {
            insert_pos = 2 + 2 + seg_len;
        }
    }
    let mut out = Vec::with_capacity(jpg_bytes.len() + app1_segment.len());
    out.extend_from_slice(&jpg_bytes[..insert_pos]);
    out.extend_from_slice(app1_segment);
    out.extend_from_slice(&jpg_bytes[insert_pos..]);
    Ok(out)
}

/// Build an Android / Google Camera Motion Photo XMP APP1 segment and append MP4 payload.
pub fn assemble_android_motion_photo(
    jpg_bytes: &[u8],
    mp4_bytes: &[u8],
    key_offset_us: u64,
) -> Result<Vec<u8>, String> {
    let xmp = format!(
        r#"<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:GCamera="http://ns.google.com/photos/1.0/camera/"
    xmlns:Container="http://ns.google.com/photos/1.0/container/"
    xmlns:Item="http://ns.google.com/photos/1.0/container/item/"
    GCamera:MotionPhoto="1"
    GCamera:MotionPhotoVersion="1"
    GCamera:MotionPhotoPresentationTimestampUs="{ts}">
   <Container:Directory>
    <rdf:Seq>
     <rdf:li rdf:parseType="Resource">
      <Container:Item Item:Mime="image/jpeg" Item:Semantic="Primary" Item:Length="0" Item:Padding="0"/>
     </rdf:li>
     <rdf:li rdf:parseType="Resource">
      <Container:Item Item:Mime="video/mp4" Item:Semantic="MotionPhoto" Item:Length="{len}" Item:Padding="0"/>
     </rdf:li>
    </rdf:Seq>
   </Container:Directory>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"#,
        ts = key_offset_us,
        len = mp4_bytes.len()
    );

    let ns = b"http://ns.adobe.com/xap/1.0/\0";
    let payload_len = 2 + ns.len() + xmp.len();
    let mut app1 = Vec::with_capacity(2 + payload_len);
    app1.extend_from_slice(&[0xFF, 0xE1]);
    app1.extend_from_slice(&(payload_len as u16).to_be_bytes());
    app1.extend_from_slice(ns);
    app1.extend_from_slice(xmp.as_bytes());

    let mut merged = inject_jpeg_app1(jpg_bytes, &app1)?;
    merged.extend_from_slice(mp4_bytes);
    Ok(merged)
}

/// Finalize a Live Photo export after ffmpeg finishes encoding the video stream.
#[allow(clippy::too_many_arguments)]
pub fn finalize_live_export_data(
    format: LiveFormat,
    ai_mode: LiveAiDenoiseMode,
    resolution: LiveResolution,
    start_frame: usize,
    key_frame: usize,
    total_frames: usize,
    fps: f64,
    width: u32,
    height: u32,
    uuid: &str,
    out_dir: &Path,
    stem: &str,
    tmp_video_path: &Path,
    key_rgb: &[u16],
    started_at: Instant,
) -> Result<LiveExportOutcome, String> {
    // Verify encoded video file exists and is non-empty before assembling
    let vid_len = fs::metadata(tmp_video_path).map(|m| m.len()).unwrap_or(0);
    if vid_len == 0 {
        let _ = fs::remove_file(tmp_video_path);
        return Err("ffmpeg 未生成有效动态视频流（文件为空）".to_string());
    }

    let tmp_jpg = out_dir.join(format!(".{}_key_tmp.jpg", stem));
    let enc_res = encode_keyframe_jpeg(key_rgb, width, height, resolution, &tmp_jpg);
    if let Err(e) = enc_res {
        let _ = fs::remove_file(&tmp_jpg);
        return Err(e);
    }
    let raw_jpg = fs::read(&tmp_jpg).map_err(|e| {
        let _ = fs::remove_file(&tmp_jpg);
        format!("读取临时封面 JPG 失败: {}", e)
    })?;
    let _ = fs::remove_file(&tmp_jpg);

    match format {
        LiveFormat::AppleLivePhoto => {
            let final_jpg = out_dir.join(format!("{}_LIVE.JPG", stem));
            let final_mov = out_dir.join(format!("{}_LIVE.MOV", stem));

            let app1 = build_apple_live_exif_app1(uuid);
            let tagged_jpg = inject_jpeg_app1(&raw_jpg, &app1)?;
            let mut f = File::create(&final_jpg)
                .map_err(|e| format!("写入 Live 封面 JPG 失败: {}", e))?;
            f.write_all(&tagged_jpg)
                .map_err(|e| format!("保存 Live 封面 JPG 失败: {}", e))?;

            if tmp_video_path != final_mov {
                let _ = fs::remove_file(&final_mov);
                fs::rename(tmp_video_path, &final_mov)
                    .map_err(|e| format!("保存 Live 动态 MOV 失败: {}", e))?;
            }

            Ok(LiveExportOutcome {
                format,
                ai_mode,
                primary_jpg: final_jpg,
                paired_mov: Some(final_mov),
                out_dir: out_dir.to_path_buf(),
                frames: total_frames,
                elapsed_sec: started_at.elapsed().as_secs_f64(),
            })
        }
        LiveFormat::AndroidMotionPhoto => {
            let final_jpg = out_dir.join(format!("{}_MV.JPG", stem));
            let mp4_bytes =
                fs::read(tmp_video_path).map_err(|e| format!("读取动态 MP4 失败: {}", e))?;
            let _ = fs::remove_file(tmp_video_path);

            let key_rel = key_frame.saturating_sub(start_frame) as f64;
            let key_offset_us = ((key_rel / fps.max(1.0)) * 1_000_000.0).round() as u64;
            let merged = assemble_android_motion_photo(&raw_jpg, &mp4_bytes, key_offset_us)?;
            let mut f = File::create(&final_jpg)
                .map_err(|e| format!("写入安卓动态照片失败: {}", e))?;
            f.write_all(&merged)
                .map_err(|e| format!("保存安卓动态照片失败: {}", e))?;

            Ok(LiveExportOutcome {
                format,
                ai_mode,
                primary_jpg: final_jpg,
                paired_mov: None,
                out_dir: out_dir.to_path_buf(),
                frames: total_frames,
                elapsed_sec: started_at.elapsed().as_secs_f64(),
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_apple_live_exif_and_android_motion_photo_assembly() {
        let uuid = generate_uuid();
        assert_eq!(uuid.len(), 36);
        let dummy_jpg = vec![0xFF, 0xD8, 0xFF, 0xDB, 0x00, 0x04, 0x00, 0x00, 0xFF, 0xD9];

        // 1. Apple Live Photo EXIF MakerNote injection
        let app1 = build_apple_live_exif_app1(&uuid);
        assert_eq!(&app1[0..2], &[0xFF, 0xE1]);
        assert_eq!(&app1[4..10], b"Exif\0\0");
        assert!(app1.windows(uuid.len()).any(|w| w == uuid.as_bytes()));

        let out_apple = inject_jpeg_app1(&dummy_jpg, &app1).unwrap();
        assert_eq!(&out_apple[0..2], &[0xFF, 0xD8]);
        assert_eq!(&out_apple[2..4], &[0xFF, 0xE1]);
        assert!(out_apple.windows(uuid.len()).any(|w| w == uuid.as_bytes()));

        // 2. Android Motion Photo XMP + MP4 trailer
        let dummy_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom";
        let out_android = assemble_android_motion_photo(&dummy_jpg, dummy_mp4, 1_500_000).unwrap();
        assert_eq!(&out_android[0..2], &[0xFF, 0xD8]);
        assert!(out_android.ends_with(dummy_mp4));
        let marker = b"GCamera:MotionPhoto=\"1\"";
        assert!(out_android.windows(marker.len()).any(|w| w == marker));
    }

    #[test]
    fn test_live_progress_fraction_all_frames_and_cover_only() {
        let p_all = LiveExportProgress {
            done_frames: 5,
            total_frames: 10,
            stage: String::new(),
            ai_mode: LiveAiDenoiseMode::AllFrames,
            ai_active: true,
            ai_frame_idx: 6,
        };
        let f_half = compute_live_progress_fraction(&p_all, 0.5);
        // (5 + 0.5) / 10 * 0.96 = 0.528
        assert!((f_half - 0.528).abs() < 1e-4, "got {}", f_half);

        let p_cover = LiveExportProgress {
            done_frames: 10,
            total_frames: 10,
            stage: String::new(),
            ai_mode: LiveAiDenoiseMode::CoverOnly,
            ai_active: true,
            ai_frame_idx: 0,
        };
        let f_cov = compute_live_progress_fraction(&p_cover, 0.5);
        // 0.85 + 0.5 * 0.13 = 0.915
        assert!((f_cov - 0.915).abs() < 1e-4, "got {}", f_cov);
    }
}
