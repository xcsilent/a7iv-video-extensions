use crate::adobe_profile::{AdobeProfile, AdobeProfileKind};
use crate::ai_denoise::{spawn_ai_preview_job, AiDenoiseEngine, AiDenoiseProgress, AiPreviewJob};
use crate::audio::AudioEngine;
use crate::gpu::{AspectMask, ColorMode, DenoiseMode, GpuPipeline, GradingParams, OverlayMode, ScopeMode};
use crate::lut::CubeLut3D;
use crate::live_photo::{
    generate_uuid, spawn_stderr_drain, LiveAiDenoiseMode, LiveExportConfig, LiveExportJob,
    LiveExportOutcome, LiveFormat, LiveFramePacket, LiveResolution,
};
use crate::sidecar::ClipSidecar;
use crate::sraw::{
    estimate_auto_exposure, find_wav_by_clip_uid, parse_sraw, probe_wav_bext,
    sanitize_companion_filename, FrameEntry, FrameShootingMeta, SrawMetadata, SrawPrefetchReader,
};
use crate::tray::{TrayController, TrayEvent};
use crate::trim::{format_bytes_human, start_trim_job, TrimJob, TrimOutcome, TrimSaveMode};
use crate::vfs_mount::{open_in_file_manager, scan_clip_library, ClipLibraryItem, VfsMountController};
use eframe::egui;
use eframe::egui_wgpu;
use parking_lot::Mutex;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{self, SyncSender};
use std::sync::Arc;
use std::thread;
use std::time::Instant;

use crate::theme::*;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ZoomMode {
    Fit,
    Free,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ExportRange {
    CurrentFrame,
    InOutRange,
    FullClip,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ExportFormat {
    Png16Sequence,
    ProRes422Hq,
    H265TenBit,
}

impl ExportFormat {
    pub(crate) fn label(&self) -> &'static str {
        match self {
            ExportFormat::Png16Sequence => "16-bit PNG 序列 (无损原生)",
            ExportFormat::ProRes422Hq => "ProRes 422 HQ (.mov, 需本机 ffmpeg)",
            ExportFormat::H265TenBit => "H.265 10-bit (.mp4, 需本机 ffmpeg)",
        }
    }
}

pub(crate) struct ExportFramePacket {
    pub(crate) frame_idx: usize,
    pub(crate) width: u32,
    pub(crate) height: u32,
    pub(crate) rgb16: Vec<u16>,
    pub(crate) pre_denoised: bool,
}

#[derive(Debug, Clone)]
pub(crate) struct ExportProgress {
    pub(crate) done_frames: usize,
    pub(crate) total_frames: usize,
    pub(crate) stage: String,
    pub(crate) ai_active: bool,
}

pub(crate) struct ExportOutcome {
    pub(crate) count: usize,
    pub(crate) elapsed_sec: f32,
    pub(crate) out_path: PathBuf,
    pub(crate) used_ai: bool,
    pub(crate) is_snapshot: bool,
}

pub(crate) struct ExportJob {
    pub(crate) start_frame: usize,
    pub(crate) end_frame: usize,
    pub(crate) next_frame: usize,
    pub(crate) is_snapshot: bool,
    pub(crate) frame_tx: Option<SyncSender<ExportFramePacket>>,
    pub(crate) in_flight: Arc<AtomicUsize>,
    pub(crate) cancel: Arc<AtomicBool>,
    pub(crate) progress: Arc<Mutex<ExportProgress>>,
    pub(crate) ai_progress: Arc<Mutex<AiDenoiseProgress>>,
    pub(crate) result: Arc<Mutex<Option<Result<ExportOutcome, String>>>>,
    pub(crate) started_at: Instant,
    pub(crate) was_playing: bool,
    pub(crate) restore_frame: usize,
}

impl Drop for ExportJob {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
        self.frame_tx = None;
    }
}

impl ExportJob {
    pub(crate) fn total_frames(&self) -> usize {
        self.end_frame.saturating_sub(self.start_frame) + 1
    }

    pub(crate) fn done_frames(&self) -> usize {
        self.progress.lock().done_frames
    }

    pub(crate) fn fraction(&self) -> f32 {
        let p = self.progress.lock().clone();
        let total = p.total_frames.max(1) as f32;
        let sub = if p.ai_active {
            self.ai_progress.lock().fraction() * 0.9
        } else {
            0.0
        };
        ((p.done_frames as f32 + sub) / total).clamp(0.0, 1.0)
    }

    pub(crate) fn stage_text(&self) -> String {
        let p = self.progress.lock().clone();
        if p.ai_active {
            let ap = self.ai_progress.lock().clone();
            if ap.total_tiles > 0 {
                return format!(
                    "AI 降噪中 ({}/{} 块 · 帧 {}/{})",
                    ap.done_tiles,
                    ap.total_tiles,
                    (p.done_frames + 1).min(p.total_frames),
                    p.total_frames
                );
            }
        }
        p.stage
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ColorPipelineMode {
    Builtin,
    CubeLut,
    AdobeProfile,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum CubeInputSpace {
    SLog3,
    LinearRaw,
    Rec709,
    SLog3SGamut3,
}

impl CubeInputSpace {
    pub(crate) fn label(self) -> &'static str {
        match self {
            CubeInputSpace::SLog3 => "S-Log3.Cine",
            CubeInputSpace::SLog3SGamut3 => "S-Log3 (Gam3)",
            CubeInputSpace::LinearRaw => "Linear RAW",
            CubeInputSpace::Rec709 => "Rec.709",
        }
    }

    pub(crate) fn detect_from_filename(name: &str) -> Option<Self> {
        let lc = name.to_ascii_lowercase();
        let has_slog3 = lc.contains("slog3") || lc.contains("s-log3") || lc.contains("s_log3");
        if has_slog3 {
            if lc.contains("cine") {
                return Some(CubeInputSpace::SLog3);
            }
            if lc.contains("gam3")
                || lc.contains("sgamut3")
                || lc.contains("s-gamut3")
                || lc.contains("s_gamut3")
                || lc.contains("sg3")
            {
                return Some(CubeInputSpace::SLog3SGamut3);
            }
            return Some(CubeInputSpace::SLog3);
        }
        if lc.contains("linear") || lc.contains("lin_to") {
            return Some(CubeInputSpace::LinearRaw);
        }
        if (lc.contains("rec709") || lc.contains("rec.709") || lc.contains("709_to"))
            && !lc.contains("slog")
        {
            return Some(CubeInputSpace::Rec709);
        }
        None
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum LiveDragTarget {
    None,
    KeyPin,
    LeftHandle,
    RightHandle,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum TrimDragTarget {
    None,
    LeftHandle,
    RightHandle,
    Playhead,
}

pub struct SrawPlayerApp {
    pub(crate) render_state: egui_wgpu::RenderState,
    pub(crate) gpu: GpuPipeline,

    pub(crate) meta: Option<SrawMetadata>,
    pub(crate) frame_entries: Vec<FrameEntry>,
    pub(crate) reader: Option<SrawPrefetchReader>,
    pub(crate) audio: Option<AudioEngine>,
    pub(crate) sibling_clips: Vec<PathBuf>,
    pub(crate) sibling_idx: Option<usize>,
    pub(crate) lut_path: Option<PathBuf>,
    pub(crate) pipeline_mode: ColorPipelineMode,
    pub(crate) builtin_color_mode: ColorMode,
    pub(crate) cube_lut: Option<CubeLut3D>,
    pub(crate) cube_input_space: CubeInputSpace,
    pub(crate) cube_lut_strength: f32,
    pub(crate) adobe_profile: Option<AdobeProfile>,
    pub(crate) adobe_baked_lut: Option<CubeLut3D>,
    pub(crate) adobe_strength: f32,
    pub(crate) adobe_loaded_basic_to_sliders: bool,
    pub(crate) pending_adobe_prompt: Option<AdobeProfile>,

    pub(crate) params: GradingParams,
    pub(crate) last_rendered_params: GradingParams,
    pub(crate) last_rendered_frame: Option<usize>,

    pub(crate) playing: bool,
    pub(crate) loop_playback: bool,
    pub(crate) speed: f64,
    pub(crate) current_frame: usize,
    pub(crate) total_frames: usize,
    pub(crate) in_point: Option<usize>,
    pub(crate) out_point: Option<usize>,
    pub(crate) wall_anchor_time: Instant,
    pub(crate) wall_anchor_secs: f64,

    pub(crate) muted: bool,
    pub(crate) volume: f32,

    pub(crate) zoom_mode: ZoomMode,
    pub(crate) zoom_scale: f32,
    pub(crate) pan_offset: egui::Vec2,
    pub(crate) wb_picker_active: bool,
    pub(crate) ab_split_dragging: bool,

    pub(crate) show_library: bool,
    pub(crate) clip_library: Vec<ClipLibraryItem>,
    pub(crate) vfs_mount: VfsMountController,
    pub(crate) tray: TrayController,
    pub(crate) minimize_to_tray_on_close: bool,

    pub(crate) show_inspector: bool,
    pub(crate) show_scopes: bool,
    pub(crate) scope_mode: ScopeMode,
    pub(crate) last_rendered_scope_mode: ScopeMode,

    pub(crate) show_export_window: bool,
    pub(crate) export_range: ExportRange,
    pub(crate) export_format: ExportFormat,
    pub(crate) export_use_ai: bool,
    pub(crate) export_job: Option<ExportJob>,

    pub(crate) ai_engine: AiDenoiseEngine,
    pub(crate) ai_preview_job: Option<AiPreviewJob>,
    pub(crate) ai_preview_frame: Option<usize>,
    pub(crate) ai_preview_orig_rgb16: Option<Vec<u16>>,
    pub(crate) ai_preview_input_rgb16: Option<Vec<u16>>,
    pub(crate) ai_preview_rgb16: Option<Vec<u16>>,
    pub(crate) ai_preview_used_gpu_nr: bool,
    pub(crate) ai_preview_tex_id: Option<egui::TextureId>,
    pub(crate) ai_preview_last_split: Option<f32>,
    pub(crate) live_ai_mode: LiveAiDenoiseMode,

    pub(crate) show_frame_meta_hud: bool,
    pub(crate) current_frame_meta: Option<FrameShootingMeta>,
    pub(crate) current_frame_meta_idx: Option<usize>,

    pub(crate) trim_mode: bool,
    pub(crate) trim_save_mode: TrimSaveMode,
    pub(crate) trim_allow_inplace_shift: bool,
    pub(crate) trim_confirm_overwrite: bool,
    pub(crate) trim_confirm_trash: bool,
    pub(crate) trim_drag: TrimDragTarget,
    pub(crate) trim_job: Option<TrimJob>,
    pub(crate) last_trim_outcome: Option<TrimOutcome>,
    pub(crate) start_in_trim: bool,

    pub(crate) live_mode: bool,
    pub(crate) live_key_frame: usize,
    pub(crate) live_pre_sec: f64,
    pub(crate) live_post_sec: f64,
    pub(crate) live_format: LiveFormat,
    pub(crate) live_resolution: LiveResolution,
    pub(crate) live_include_audio: bool,
    pub(crate) live_apply_grading: bool,
    pub(crate) live_previewing: bool,
    pub(crate) live_drag: LiveDragTarget,
    pub(crate) live_job: Option<LiveExportJob>,
    pub(crate) last_live_outcome: Option<LiveExportOutcome>,
    pub(crate) start_in_live: bool,

    pub(crate) fps_est: f32,
    pub(crate) last_frame_tick: Instant,
    pub(crate) last_io_ms: f32,
    pub(crate) dropped_frames: u64,

    pub(crate) status_msg: String,
    pub(crate) status_is_err: bool,
    pub(crate) initial_file: Option<PathBuf>,
    pub(crate) initial_adobe: Option<PathBuf>,
    pub(crate) clip_gen: u64,
}

impl SrawPlayerApp {
    pub fn new(
        cc: &eframe::CreationContext<'_>,
        initial_file: Option<PathBuf>,
        initial_adobe: Option<PathBuf>,
        start_in_trim: bool,
        start_in_live: bool,
    ) -> Result<Self, String> {
        let render_state = cc
            .wgpu_render_state
            .clone()
            .ok_or_else(|| "需要启用 wgpu 图形后端才能运行 SRAW Studio".to_string())?;

        install_system_fonts(&cc.egui_ctx);
        apply_studio_theme(&cc.egui_ctx);

        let gpu = GpuPipeline::new(&render_state);
        let adapter = gpu.adapter_name.clone();
        let backend = gpu.backend_name.clone();
        let is_sw = gpu.is_software_adapter;
        let mut init_params = GradingParams::default();
        if is_sw {
            // Software renderer fallback (WARP / llvmpipe): use faster half-res demosaic by default
            init_params.full_res_demosaic = false;
        }
        let init_status = if is_sw {
            format!(
                "检测到软件渲染器 ({} / {})，无硬件显卡加速，已自动切换为快速预览模式",
                adapter, backend
            )
        } else {
            format!(
                "就绪 ({} · {}) · 拖入 .SRAW 文件或素材文件夹即可播放与挂载 DNG",
                adapter, backend
            )
        };

        Ok(Self {
            render_state,
            gpu,
            meta: None,
            frame_entries: Vec::new(),
            reader: None,
            audio: None,
            sibling_clips: Vec::new(),
            sibling_idx: None,
            lut_path: None,
            pipeline_mode: ColorPipelineMode::Builtin,
            builtin_color_mode: ColorMode::Rec709Filmic,
            cube_lut: None,
            cube_input_space: CubeInputSpace::SLog3,
            cube_lut_strength: 1.0,
            adobe_profile: None,
            adobe_baked_lut: None,
            adobe_strength: 1.0,
            adobe_loaded_basic_to_sliders: false,
            pending_adobe_prompt: None,
            params: init_params.clone(),
            last_rendered_params: init_params,
            last_rendered_frame: None,
            playing: false,
            loop_playback: true,
            speed: 1.0,
            current_frame: 0,
            total_frames: 0,
            in_point: None,
            out_point: None,
            wall_anchor_time: Instant::now(),
            wall_anchor_secs: 0.0,
            muted: false,
            volume: 1.0,
            zoom_mode: ZoomMode::Fit,
            zoom_scale: 1.0,
            pan_offset: egui::Vec2::ZERO,
            wb_picker_active: false,
            ab_split_dragging: false,
            show_library: true,
            clip_library: Vec::new(),
            vfs_mount: VfsMountController::new(),
            tray: TrayController::new(cc.egui_ctx.clone()),
            minimize_to_tray_on_close: true,
            show_inspector: true,
            show_scopes: true,
            scope_mode: ScopeMode::Waveform,
            last_rendered_scope_mode: ScopeMode::Waveform,
            show_export_window: false,
            export_range: ExportRange::InOutRange,
            export_format: ExportFormat::Png16Sequence,
            export_use_ai: false,
            export_job: None,

            ai_engine: AiDenoiseEngine::default(),
            ai_preview_job: None,
            ai_preview_frame: None,
            ai_preview_orig_rgb16: None,
            ai_preview_input_rgb16: None,
            ai_preview_rgb16: None,
            ai_preview_used_gpu_nr: false,
            ai_preview_tex_id: None,
            ai_preview_last_split: None,
            live_ai_mode: LiveAiDenoiseMode::Off,
            show_frame_meta_hud: true,
            current_frame_meta: None,
            current_frame_meta_idx: None,
            trim_mode: false,
            trim_save_mode: TrimSaveMode::SaveAsNew,
            trim_allow_inplace_shift: false,
            trim_confirm_overwrite: false,
            trim_confirm_trash: false,
            trim_drag: TrimDragTarget::None,
            trim_job: None,
            last_trim_outcome: None,
            start_in_trim,
            live_mode: false,
            live_key_frame: 0,
            live_pre_sec: 1.5,
            live_post_sec: 1.5,
            live_format: LiveFormat::AppleLivePhoto,
            live_resolution: LiveResolution::Original,
            live_include_audio: true,
            live_apply_grading: true,
            live_previewing: false,
            live_drag: LiveDragTarget::None,
            live_job: None,
            last_live_outcome: None,
            start_in_live,
            fps_est: 0.0,
            last_frame_tick: Instant::now(),
            last_io_ms: 0.0,
            dropped_frames: 0,
            status_msg: init_status,
            status_is_err: is_sw,
            initial_file,
            initial_adobe,
            clip_gen: 0,
        })
    }

    pub(crate) fn has_active_job(&self) -> bool {
        self.export_job.is_some()
            || self.live_job.is_some()
            || self.trim_job.is_some()
            || self.ai_preview_job.is_some()
    }

    fn is_destructive_trim_running(&self) -> bool {
        self.trim_job
            .as_ref()
            .map_or(false, |j| j.mode == TrimSaveMode::OverwriteInPlace)
    }

    pub(crate) fn set_status(&mut self, msg: impl Into<String>, is_err: bool) {
        self.status_msg = msg.into();
        self.status_is_err = is_err;
    }

    pub(crate) fn save_current_sidecar(&self) {
        if let Some(meta) = &self.meta {
            let sc = ClipSidecar {
                grading: self.params.clone(),
                builtin_color_mode: self.builtin_color_mode,
                lut_path: self
                    .lut_path
                    .as_ref()
                    .map(|p| p.to_string_lossy().to_string()),
                pipeline_mode: match self.pipeline_mode {
                    ColorPipelineMode::Builtin => 0,
                    ColorPipelineMode::CubeLut => 1,
                    ColorPipelineMode::AdobeProfile => 2,
                },
                cube_input_space: match self.cube_input_space {
                    CubeInputSpace::SLog3 => 0,
                    CubeInputSpace::LinearRaw => 1,
                    CubeInputSpace::Rec709 => 2,
                    CubeInputSpace::SLog3SGamut3 => 3,
                },
                cube_lut_strength: self.cube_lut_strength,
                adobe_path: self
                    .adobe_profile
                    .as_ref()
                    .map(|p| p.path.to_string_lossy().to_string()),
                adobe_strength: self.adobe_strength,
                adobe_loaded_basic_to_sliders: self.adobe_loaded_basic_to_sliders,
                in_point: self.in_point,
                out_point: self.out_point,
                loop_enabled: self.loop_playback,
            };
            let _ = sc.save(&meta.path);
        }
    }

    fn scan_siblings(&mut self, current_path: &Path) {
        self.sibling_clips.clear();
        self.sibling_idx = None;
        let Some(parent) = current_path.parent() else {
            return;
        };
        let Ok(rd) = std::fs::read_dir(parent) else {
            return;
        };
        let mut list: Vec<PathBuf> = rd
            .filter_map(|e| e.ok().map(|x| x.path()))
            .filter(|p| {
                p.is_file()
                    && p.extension()
                        .map(|e| e.to_string_lossy().eq_ignore_ascii_case("sraw"))
                        .unwrap_or(false)
            })
            .collect();
        list.sort_by(|a, b| {
            a.file_name()
                .map(|s| s.to_string_lossy().to_ascii_lowercase())
                .cmp(&b.file_name().map(|s| s.to_string_lossy().to_ascii_lowercase()))
        });
        let cur_canon = current_path.file_name().map(|s| s.to_ascii_lowercase());
        self.sibling_idx = list
            .iter()
            .position(|p| p.file_name().map(|s| s.to_ascii_lowercase()) == cur_canon);
        self.sibling_clips = list;
        self.clip_library = scan_clip_library(parent);
        if !self.vfs_mount.is_mounted() {
            self.vfs_mount.src_dir = Some(parent.to_path_buf());
        }
    }

    pub(crate) fn open_folder(&mut self, dir: &Path) {
        let items = scan_clip_library(dir);
        if !self.vfs_mount.is_mounted() {
            self.vfs_mount.src_dir = Some(dir.to_path_buf());
        }
        if let Some(first) = items.first().map(|c| c.path.clone()) {
            self.clip_library = items;
            self.open_sraw(&first);
        } else {
            self.clip_library = items;
            self.set_status(format!("文件夹内未发现 .SRAW 文件: {}", dir.display()), true);
        }
    }

    fn open_sibling(&mut self, delta: isize) {
        let Some(idx) = self.sibling_idx else {
            return;
        };
        if self.sibling_clips.len() <= 1 {
            return;
        }
        let n = self.sibling_clips.len() as isize;
        let next = ((idx as isize + delta).rem_euclid(n)) as usize;
        let target = self.sibling_clips[next].clone();
        self.open_sraw(&target);
    }

    pub(crate) fn open_sraw(&mut self, path: &Path) {
        if self.is_destructive_trim_running() {
            self.set_status("正在执行原位覆盖裁切，完成后才可切换素材", true);
            return;
        }
        self.save_current_sidecar();
        self.cancel_export();
        self.export_job = None;
        self.cancel_live_export();
        self.live_job = None;
        self.cancel_ai_preview();
        self.ai_preview_job = None;
        self.clear_ai_preview();
        // Dropping TrimJob signals cancellation and joins the background thread cleanly
        self.trim_job = None;
        self.clip_gen = self.clip_gen.wrapping_add(1);

        match parse_sraw(path) {
            Ok((meta, entries)) => {
                if entries.is_empty() {
                    self.set_status("SRAW 文件不包含有效帧", true);
                    return;
                }
                let max_payload = entries
                    .iter()
                    .map(|e| e.payload_len as usize)
                    .max()
                    .unwrap_or(1024);
                let total = entries.len();
                let entries_saved = entries.clone();
                match SrawPrefetchReader::new(path, meta.frame_hdr_size, entries, 8) {
                    Ok(reader) => {
                        if let Err(e) =
                            self.gpu
                                .prepare_clip(&self.render_state, &meta, max_payload)
                        {
                            self.set_status(format!("GPU 显存/尺寸限制错误: {}", e), true);
                            return;
                        }

                        // Reset transient modes & overlays before applying clip state
                        self.last_trim_outcome = None;
                        self.last_live_outcome = None;
                        self.trim_mode = false;
                        self.live_mode = false;
                        self.trim_drag = TrimDragTarget::None;
                        self.live_drag = LiveDragTarget::None;
                        self.ab_split_dragging = false;
                        self.pending_adobe_prompt = None;
                        self.current_frame_meta = None;
                        self.current_frame_meta_idx = None;

                        let mut sidecar_note = "";
                        if let Some(sc) = ClipSidecar::load(path) {
                            self.params = sc.grading;
                            self.in_point = sc.in_point.map(|v| v.min(total.saturating_sub(1)));
                            self.out_point = sc.out_point.map(|v| v.min(total.saturating_sub(1)));
                            self.loop_playback = sc.loop_enabled;
                            self.cube_input_space = match sc.cube_input_space {
                                1 => CubeInputSpace::LinearRaw,
                                2 => CubeInputSpace::Rec709,
                                3 => CubeInputSpace::SLog3SGamut3,
                                _ => CubeInputSpace::SLog3,
                            };
                            self.cube_lut_strength = sc.cube_lut_strength;
                            self.adobe_strength = sc.adobe_strength;
                            self.adobe_loaded_basic_to_sliders = sc.adobe_loaded_basic_to_sliders;
                            self.builtin_color_mode = sc.builtin_color_mode;

                            self.cube_lut = None;
                            self.lut_path = None;
                            if let Some(lp) = sc.lut_path {
                                let p = PathBuf::from(&lp);
                                if p.is_file() {
                                    if let Ok(lut) = CubeLut3D::load_cube(&p) {
                                        self.cube_lut = Some(lut);
                                        self.lut_path = Some(p);
                                    }
                                }
                            }
                            self.adobe_profile = None;
                            self.adobe_baked_lut = None;
                            if let Some(ap) = sc.adobe_path {
                                let p = PathBuf::from(&ap);
                                if p.is_file() {
                                    if let Ok(prof) = AdobeProfile::load(&p) {
                                        let baked = prof.bake_to_lut3d(!self.adobe_loaded_basic_to_sliders);
                                        self.adobe_profile = Some(prof);
                                        self.adobe_baked_lut = Some(baked);
                                    }
                                }
                            }
                            self.pipeline_mode = match sc.pipeline_mode {
                                1 if self.cube_lut.is_some() => ColorPipelineMode::CubeLut,
                                2 if self.adobe_baked_lut.is_some() => ColorPipelineMode::AdobeProfile,
                                _ => ColorPipelineMode::Builtin,
                            };
                            if self.pipeline_mode == ColorPipelineMode::Builtin {
                                self.gpu.set_lut(None);
                            }
                            self.apply_active_color_pipeline();
                            sidecar_note = " · 已恢复调色记忆";
                        } else {
                            let mut fresh = GradingParams::default();
                            if self.gpu.is_software_adapter {
                                fresh.full_res_demosaic = false;
                            }
                            self.params = fresh;
                            self.pipeline_mode = ColorPipelineMode::Builtin;
                            self.builtin_color_mode = ColorMode::Rec709Filmic;
                            self.cube_lut = None;
                            self.lut_path = None;
                            self.cube_lut_strength = 1.0;
                            self.adobe_profile = None;
                            self.adobe_baked_lut = None;
                            self.adobe_strength = 1.0;
                            self.adobe_loaded_basic_to_sliders = false;
                            self.gpu.set_lut(None);
                            self.apply_active_color_pipeline();
                            self.in_point = None;
                            self.out_point = None;
                            if let Ok(f0) = reader.get_frame(0) {
                                let auto_ev = estimate_auto_exposure(&meta, &f0);
                                self.params.exposure = auto_ev;
                            }
                        }

                        self.audio = None;
                        let mut wav_candidates = Vec::new();
                        if let Some(parent) = path.parent() {
                            if let Some(safe_wav) = sanitize_companion_filename(&meta.wav_name) {
                                wav_candidates.push(parent.join(safe_wav));
                            }
                            if let Some(stem) = path.file_stem() {
                                let s = stem.to_string_lossy();
                                wav_candidates.push(parent.join(format!("{}.WAV", s)));
                                wav_candidates.push(parent.join(format!("{}.wav", s)));
                            }
                        }
                        let mut wav_note = String::new();
                        let mut wav_uid_warn: Option<String> = None;
                        for cand in wav_candidates {
                            if cand.is_file() {
                                if let Ok(engine) = AudioEngine::open(&cand) {
                                    if meta.clip_uid != 0 {
                                        if let Some(w_uid) = engine.info.bext_clip_uid {
                                            if w_uid != 0 && w_uid != meta.clip_uid {
                                                wav_uid_warn = Some(format!(
                                                    "警告：伴随 WAV clip_uid ({:016x}) 与 SRAW ({:016x}) 不匹配",
                                                    w_uid, meta.clip_uid
                                                ));
                                            }
                                        }
                                    }
                                    engine.set_muted(self.muted);
                                    engine.set_volume(self.volume);
                                    engine.set_speed(self.speed);
                                    wav_note = format!(
                                        " · 流式WAV {}Hz/{}bit{}",
                                        engine.info.sample_rate,
                                        engine.info.bits_per_sample,
                                        if wav_uid_warn.is_some() { " [UID不匹配]" } else { "" }
                                    );
                                    self.audio = Some(engine);
                                    break;
                                }
                            }
                        }
                        if self.audio.is_none() && meta.clip_uid != 0 {
                            if let Some(parent) = path.parent() {
                                if let Some(uid_wav) = find_wav_by_clip_uid(parent, meta.clip_uid) {
                                    if let Ok(engine) = AudioEngine::open(&uid_wav) {
                                        engine.set_muted(self.muted);
                                        engine.set_volume(self.volume);
                                        engine.set_speed(self.speed);
                                        wav_note = format!(
                                            " · UID匹配WAV {}Hz/{}bit",
                                            engine.info.sample_rate, engine.info.bits_per_sample
                                        );
                                        self.audio = Some(engine);
                                    }
                                }
                            }
                        }

                        self.scan_siblings(path);

                        let fname = path
                            .file_name()
                            .map(|s| s.to_string_lossy().to_string())
                            .unwrap_or_default();
                        let info_str = format!(
                            "{} · {}x{} {} · {:.2}fps · {} 帧{}{}",
                            fname,
                            meta.active_w,
                            meta.active_h,
                            meta.format_label(),
                            meta.fps(),
                            total,
                            wav_note,
                            sidecar_note
                        );

                        self.meta = Some(meta);
                        self.reader = Some(reader);
                        self.frame_entries = entries_saved;
                        self.total_frames = total;
                        self.trim_confirm_overwrite = false;
                        self.trim_confirm_trash = false;
                        self.live_key_frame = (total / 2).min(total.saturating_sub(1));
                        self.live_previewing = false;
                        if self.start_in_live && total > 1 {
                            self.start_in_live = false;
                            self.trim_mode = false;
                            self.live_mode = true;
                            self.live_key_frame = total / 2;
                            self.current_frame = self.live_key_frame;
                        } else if self.start_in_trim && total > 1 {
                            self.start_in_trim = false;
                            self.trim_mode = true;
                            if total >= 8 {
                                self.in_point = Some(total / 6);
                                self.out_point = Some((total * 3) / 4);
                                self.current_frame = total / 6;
                            } else {
                                self.in_point = Some(0);
                                self.out_point = Some(total - 1);
                                self.current_frame = 0;
                            }
                        } else {
                            self.current_frame = self.in_point.unwrap_or(0);
                        }
                        self.last_rendered_frame = None;
                        self.dropped_frames = 0;
                        self.playing = true;
                        self.speed = 1.0;
                        let start_secs = self.current_frame as f64 / self.fps();
                        self.wall_anchor_secs = start_secs;
                        self.wall_anchor_time = Instant::now();
                        if let Some(a) = &self.audio {
                            a.seek_secs(start_secs);
                            a.set_speed(1.0);
                            a.set_playing(true);
                        }
                        self.zoom_mode = ZoomMode::Fit;
                        self.pan_offset = egui::Vec2::ZERO;
                        self.wb_picker_active = false;
                        if let Some(warn) = wav_uid_warn {
                            self.set_status(format!("{} | {}", warn, info_str), true);
                        } else {
                            self.set_status(info_str, false);
                        }
                    }
                    Err(e) => self.set_status(format!("读取失败: {}", e), true),
                }
            }
            Err(e) => self.set_status(format!("SRAW 解析失败: {}", e), true),
        }
    }

    pub(crate) fn open_wav(&mut self, path: &Path) {
        match AudioEngine::open(path) {
            Ok(engine) => {
                let secs = self.current_time_secs();
                engine.seek_secs(secs);
                engine.set_muted(self.muted);
                engine.set_volume(self.volume);
                engine.set_speed(self.speed);
                engine.set_playing(self.playing);
                let msg = format!(
                    "已加载流式音频: {} ({}Hz / {}ch / {}bit)",
                    path.file_name()
                        .map(|s| s.to_string_lossy().to_string())
                        .unwrap_or_default(),
                    engine.info.sample_rate,
                    engine.info.channels,
                    engine.info.bits_per_sample
                );
                self.audio = Some(engine);
                self.set_status(msg, false);
            }
            Err(e) => self.set_status(format!("WAV 加载失败: {}", e), true),
        }
    }

    pub(crate) fn apply_active_color_pipeline(&mut self) {
        match self.pipeline_mode {
            ColorPipelineMode::Builtin => {
                self.params.color_mode = self.builtin_color_mode;
                self.params.lut_strength = 0.0;
                self.params.soft_rolloff = true;
                self.params.bypass_dcp_preprocessing = false;
            }
            ColorPipelineMode::CubeLut => {
                self.params.color_mode = match self.cube_input_space {
                    CubeInputSpace::SLog3 => ColorMode::SLog3,
                    CubeInputSpace::SLog3SGamut3 => ColorMode::SLog3SGamut3,
                    CubeInputSpace::LinearRaw => ColorMode::LinearRaw,
                    CubeInputSpace::Rec709 => ColorMode::Rec709Standard,
                };
                self.params.soft_rolloff = false;
                self.params.bypass_dcp_preprocessing = false;
                if let Some(ref lut) = self.cube_lut {
                    self.gpu.set_lut(Some(lut.clone()));
                    self.last_rendered_frame = None;
                    self.params.lut_strength = self.cube_lut_strength;
                } else {
                    self.params.lut_strength = 0.0;
                }
            }
            ColorPipelineMode::AdobeProfile => {
                self.params.color_mode = ColorMode::DisplaySrgb;
                self.params.soft_rolloff = false;
                self.params.bypass_dcp_preprocessing = true;
                if let Some(ref lut) = self.adobe_baked_lut {
                    self.gpu.set_lut(Some(lut.clone()));
                    self.last_rendered_frame = None;
                    self.params.lut_strength = self.adobe_strength;
                } else {
                    self.params.lut_strength = 0.0;
                }
            }
        }
    }

    pub(crate) fn effective_output_is_linear(&self) -> bool {
        let lut_applied = self.pipeline_mode == ColorPipelineMode::CubeLut
            && self.cube_lut.is_some()
            && self.params.lut_strength > 0.001;
        !lut_applied && self.params.color_mode == ColorMode::LinearRaw
    }

    pub(crate) fn effective_export_color_space(&self) -> crate::hw_encode::ExportColorSpace {
        use crate::hw_encode::ExportColorSpace;
        match self.pipeline_mode {
            ColorPipelineMode::CubeLut
                if self.cube_lut.is_some() && self.params.lut_strength > 0.001 =>
            {
                // Active 3D LUT converts Log/Linear input into graded display output (Rec.709).
                ExportColorSpace::Rec709
            }
            ColorPipelineMode::AdobeProfile => ExportColorSpace::Srgb,
            _ => match self.params.color_mode {
                ColorMode::Rec709Filmic | ColorMode::Rec709Standard => ExportColorSpace::Rec709,
                ColorMode::DisplaySrgb => ExportColorSpace::Srgb,
                ColorMode::SLog3 | ColorMode::SLog3SGamut3 => ExportColorSpace::SLog3,
                ColorMode::LinearRaw => ExportColorSpace::Linear,
            },
        }
    }

    pub(crate) fn open_lut(&mut self, path: &Path) {
        match CubeLut3D::load_cube(path) {
            Ok(lut) => {
                let name = lut.name.clone();
                let sz = lut.size;
                let stem = path
                    .file_name()
                    .map(|s| s.to_string_lossy().to_string())
                    .unwrap_or_default();
                if let Some(detected) = CubeInputSpace::detect_from_filename(&format!("{} {}", stem, name)) {
                    self.cube_input_space = detected;
                }
                self.lut_path = Some(path.to_path_buf());
                self.cube_lut = Some(lut);
                self.cube_lut_strength = 1.0;
                self.pipeline_mode = ColorPipelineMode::CubeLut;
                self.apply_active_color_pipeline();
                self.set_status(
                    format!(
                        "已切换至 3D LUT 管线: {} ({}³ · 输入: {}) · 已自动旁路内置709与Adobe",
                        name,
                        sz,
                        self.cube_input_space.label()
                    ),
                    false,
                );
            }
            Err(e) => {
                self.set_status(format!("LUT 加载失败: {}", e), true);
            }
        }
    }

    pub(crate) fn open_adobe_profile(&mut self, path: &Path) {
        match AdobeProfile::load(path) {
            Ok(prof) => {
                if prof.kind == AdobeProfileKind::XmpXml && prof.basic.has_any {
                    // Ask the user whether to populate the right-hand Primary Grading sliders
                    self.pending_adobe_prompt = Some(prof);
                } else {
                    self.commit_adobe_profile(prof, false);
                }
            }
            Err(e) => {
                self.set_status(format!("Adobe 配置文件加载失败: {}", e), true);
            }
        }
    }

    pub(crate) fn commit_adobe_profile(&mut self, prof: AdobeProfile, load_basic_to_sliders: bool) {
        let name = prof.name.clone();
        let badges = prof.summary_badges.join(" · ");
        if load_basic_to_sliders && prof.basic.has_any {
            self.params.exposure = prof.basic.exposure.clamp(-4.0, 4.0);
            self.params.contrast = prof.basic.contrast.clamp(-1.0, 1.0);
            self.params.highlights = prof.basic.highlights.clamp(-1.0, 1.0);
            self.params.shadows = prof.basic.shadows.clamp(-1.0, 1.0);
            self.params.temp = prof.basic.temp_shift.clamp(-1.0, 1.0);
            self.params.tint = prof.basic.tint_shift.clamp(-1.0, 1.0);
            self.params.saturation = (1.0 + prof.basic.saturation).clamp(0.0, 2.0);
        }
        // When basic params are loaded into sliders, omit them from baked 3D LUT to prevent double-grading
        let baked = prof.bake_to_lut3d(!load_basic_to_sliders);
        self.adobe_loaded_basic_to_sliders = load_basic_to_sliders;
        self.adobe_profile = Some(prof);
        self.adobe_baked_lut = Some(baked);
        self.adobe_strength = 1.0;
        self.pipeline_mode = ColorPipelineMode::AdobeProfile;
        self.apply_active_color_pipeline();
        self.set_status(
            format!("已切换至 Adobe 显影管线: {} [{}] · 已旁路内置709与LUT", name, badges),
            false,
        );
    }

    pub(crate) fn fps(&self) -> f64 {
        self.meta.as_ref().map(|m| m.fps()).unwrap_or(59.94)
    }

    pub(crate) fn current_time_secs(&self) -> f64 {
        self.current_frame as f64 / self.fps()
    }

    pub(crate) fn active_bounds(&self) -> (usize, usize) {
        if self.total_frames == 0 {
            return (0, 0);
        }
        let max_idx = self.total_frames - 1;
        let start = self.in_point.unwrap_or(0).min(max_idx);
        let end = self.out_point.unwrap_or(max_idx).min(max_idx);
        if start <= end {
            (start, end)
        } else {
            (end, start)
        }
    }

    pub(crate) fn seek_to_frame(&mut self, frame: usize) {
        if self.total_frames == 0 {
            return;
        }
        let target = frame.min(self.total_frames - 1);
        self.current_frame = target;
        let secs = target as f64 / self.fps();
        self.wall_anchor_secs = secs;
        self.wall_anchor_time = Instant::now();
        if let Some(a) = &self.audio {
            a.seek_secs(secs);
        }
        self.gpu.invalidate_temporal();
    }

    pub(crate) fn set_playing(&mut self, play: bool) {
        if self.total_frames == 0 || (play && self.has_active_job()) {
            return;
        }
        self.playing = play;
        let secs = self.current_time_secs();
        self.wall_anchor_secs = secs;
        self.wall_anchor_time = Instant::now();
        if let Some(a) = &self.audio {
            a.seek_secs(secs);
            a.set_speed(self.speed);
            a.set_playing(play && self.speed > 0.0);
        }
    }

    fn set_speed(&mut self, speed: f64) {
        self.speed = speed;
        if let Some(r) = &self.reader {
            r.set_direction(if speed < 0.0 { -1 } else { 1 });
        }
        let secs = self.current_time_secs();
        self.wall_anchor_secs = secs;
        self.wall_anchor_time = Instant::now();
        if let Some(a) = &self.audio {
            a.seek_secs(secs);
            a.set_speed(speed.max(0.0));
            a.set_playing(self.playing && speed > 0.0);
        }
    }

    pub(crate) fn auto_exposure_current(&mut self) {
        if self.total_frames == 0 {
            return;
        }
        let frame_idx = self.current_frame.min(self.total_frames - 1);
        if let (Some(meta), Some(reader)) = (&self.meta, &self.reader) {
            if let Ok(raw) = reader.get_frame(frame_idx) {
                self.params.exposure = estimate_auto_exposure(meta, &raw);
                self.set_status(
                    format!("自动曝光已调整至 {:+.2} EV", self.params.exposure),
                    false,
                );
            }
        }
    }

    /// Re-renders the current frame cleanly without monitoring overlays, A/B split, or 8-bit dither
    /// into the GPU render targets so readbacks (snapshot / AI preview) are bit-clean.
    fn render_clean_current_frame_for_readback(&mut self) -> Result<(), String> {
        let Some(reader) = &self.reader else {
            return Err("未加载 SRAW 文件".into());
        };
        if self.total_frames == 0 {
            return Err("当前素材无有效帧".into());
        }
        let f_idx = self.current_frame.min(self.total_frames - 1);
        let raw = reader
            .get_frame(f_idx)
            .map_err(|e| format!("读取当前帧失败: {}", e))?;
        let mut clean_params = self.params.clone();
        clean_params.overlay_mode = OverlayMode::Off;
        clean_params.aspect_mask = AspectMask::Off;
        clean_params.focus_peaking = 0.0;
        clean_params.ab_split_enabled = false;
        let nbs = if clean_params.nr_enabled && clean_params.denoise_mode.uses_temporal() {
            fetch_neighbors(reader, f_idx, self.total_frames, clean_params.temporal_window)
        } else {
            [None, None, None, None]
        };
        let nb_refs: [Option<&[u8]>; 4] = [
            nbs[0].as_deref().map(|v| v.as_slice()),
            nbs[1].as_deref().map(|v| v.as_slice()),
            nbs[2].as_deref().map(|v| v.as_slice()),
            nbs[3].as_deref().map(|v| v.as_slice()),
        ];
        self.gpu.process_frame_with_neighbors(
            f_idx,
            Some(&raw),
            &nb_refs,
            &clean_params,
            false,
            self.scope_mode,
            true,
        );
        // Mark viewport dirty so monitoring overlays re-render on the next GUI frame
        self.last_rendered_frame = None;
        Ok(())
    }

    pub(crate) fn save_snapshot(&mut self) {
        if self.meta.is_none() || self.total_frames == 0 || self.has_active_job() {
            return;
        }
        let default_name = format!(
            "{}_f{:06}_16bit.png",
            self.meta
                .as_ref()
                .and_then(|m| m.path.file_stem())
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_else(|| "sraw_frame".into()),
            self.current_frame
        );
        let Some(out_path) = rfd::FileDialog::new()
            .set_file_name(&default_name)
            .add_filter("16-bit PNG Image", &["png"])
            .save_file()
        else {
            return;
        };

        let use_ai = self.params.denoise_mode.uses_ai() && self.ai_engine.is_ready();
        let input_is_linear = self.effective_output_is_linear();
        let ai_model_path = if use_ai {
            self.ai_engine.model_path.clone()
        } else {
            None
        };
        let ai_strength = self.params.ai_strength;

        // Read back the single frame quickly on GPU, then offload AI denoise & 16-bit PNG compression to worker
        let cached_pkt = if use_ai {
            if let (Some((w, h)), Some(cached)) = (
                self.gpu.active_dimensions(),
                self.ai_preview_rgb16
                    .as_ref()
                    .filter(|_| self.ai_preview_frame == Some(self.current_frame)),
            ) {
                Some(ExportFramePacket {
                    frame_idx: self.current_frame,
                    width: w,
                    height: h,
                    rgb16: cached.clone(),
                    pre_denoised: true,
                })
            } else {
                None
            }
        } else {
            None
        };

        let pkt = match cached_pkt {
            Some(p) => p,
            None => {
                if let Err(e) = self.render_clean_current_frame_for_readback() {
                    self.set_status(format!("截图失败: {}", e), true);
                    return;
                }
                match self.gpu.readback_current_rgb16(self.params.nr_enabled) {
                    Ok((w, h, rgb16)) => ExportFramePacket {
                        frame_idx: self.current_frame,
                        width: w,
                        height: h,
                        rgb16,
                        pre_denoised: false,
                    },
                    Err(e) => {
                        self.set_status(format!("截图失败: {}", e), true);
                        return;
                    }
                }
            }
        };

        let was_playing = self.playing;
        let restore_frame = self.current_frame;
        self.set_playing(false);

        let cancel = Arc::new(AtomicBool::new(false));
        let progress = Arc::new(Mutex::new(ExportProgress {
            done_frames: 0,
            total_frames: 1,
            stage: if use_ai && !pkt.pre_denoised {
                "正在准备 AI 降噪单帧导出...".to_string()
            } else {
                "正在压缩写入 16-bit PNG...".to_string()
            },
            ai_active: false,
        }));
        let ai_progress = Arc::new(Mutex::new(AiDenoiseProgress {
            done_tiles: 0,
            total_tiles: 1,
            elapsed_sec: 0.0,
            stage: String::new(),
        }));
        let result: Arc<Mutex<Option<Result<ExportOutcome, String>>>> = Arc::new(Mutex::new(None));
        let started_at = Instant::now();

        let cancel_t = Arc::clone(&cancel);
        let progress_t = Arc::clone(&progress);
        let ai_progress_t = Arc::clone(&ai_progress);
        let result_t = Arc::clone(&result);
        let out_path_t = out_path.clone();

        let _ = thread::Builder::new()
            .name("snapshot-export-worker".into())
            .spawn(move || {
                let res = (|| -> Result<ExportOutcome, String> {
                    let mut rgb16 = pkt.rgb16;
                    if let Some(model_path) = ai_model_path {
                        if !pkt.pre_denoised {
                            if cancel_t.load(Ordering::Relaxed) {
                                return Err("已取消导出".to_string());
                            }
                            {
                                let mut p = progress_t.lock();
                                p.stage = "正在加载 ONNX AI 降噪模型...".to_string();
                                p.ai_active = true;
                            }
                            let mut ai = AiDenoiseEngine::from_model_path(model_path);
                            rgb16 = ai.denoise_rgb16(
                                pkt.width,
                                pkt.height,
                                &rgb16,
                                ai_strength,
                                input_is_linear,
                                Some(&cancel_t),
                                Some(&ai_progress_t),
                            )?;
                            progress_t.lock().ai_active = false;
                        }
                    }
                    if cancel_t.load(Ordering::Relaxed) {
                        return Err("已取消导出".to_string());
                    }
                    progress_t.lock().stage = "正在压缩保存 16-bit PNG...".to_string();
                    save_rgb16_png(&out_path_t, pkt.width, pkt.height, &rgb16)?;
                    progress_t.lock().done_frames = 1;
                    Ok(ExportOutcome {
                        count: 1,
                        elapsed_sec: started_at.elapsed().as_secs_f32(),
                        out_path: out_path_t,
                        used_ai: use_ai,
                        is_snapshot: true,
                    })
                })();
                *result_t.lock() = Some(res);
            });

        self.export_job = Some(ExportJob {
            start_frame: restore_frame,
            end_frame: restore_frame,
            next_frame: restore_frame + 1, // single frame already captured
            is_snapshot: true,
            frame_tx: None,
            in_flight: Arc::new(AtomicUsize::new(0)),
            cancel,
            progress,
            ai_progress,
            result,
            started_at,
            was_playing,
            restore_frame,
        });
        self.set_status(
            format!(
                "正在后台导出 16-bit PNG{}...",
                if use_ai { " (AI降噪)" } else { "" }
            ),
            false,
        );
    }

    pub(crate) fn start_export(&mut self) {
        if self.has_active_job() {
            self.set_status("已有后台任务正在运行，请等待完成或先取消", true);
            return;
        }
        let Some(meta) = self.meta.clone() else {
            return;
        };
        if self.total_frames == 0 {
            return;
        }
        let (start_frame, end_frame) = match self.export_range {
            ExportRange::CurrentFrame => (self.current_frame, self.current_frame),
            ExportRange::InOutRange => self.active_bounds(),
            ExportRange::FullClip => (0, self.total_frames - 1),
        };
        let stem = meta
            .path
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_else(|| "sraw_export".into());

        let out_path = match self.export_format {
            ExportFormat::Png16Sequence => match rfd::FileDialog::new()
                .set_title("选择 16-bit PNG 序列输出文件夹")
                .pick_folder()
            {
                Some(dir) => dir,
                None => return,
            },
            ExportFormat::ProRes422Hq => match rfd::FileDialog::new()
                .set_file_name(&format!("{}_prores422hq.mov", stem))
                .add_filter("QuickTime ProRes (.mov)", &["mov"])
                .save_file()
            {
                Some(p) => p,
                None => return,
            },
            ExportFormat::H265TenBit => match rfd::FileDialog::new()
                .set_file_name(&format!("{}_hevc10.mp4", stem))
                .add_filter("MP4 H.265 10-bit (.mp4)", &["mp4"])
                .save_file()
            {
                Some(p) => p,
                None => return,
            },
        };

        let was_playing = self.playing;
        let restore_frame = self.current_frame;
        self.set_playing(false);
        self.gpu.invalidate_temporal();

        let total_frames = end_frame.saturating_sub(start_frame) + 1;
        let format = self.export_format;
        let export_cs = self.effective_export_color_space();
        let input_is_linear = self.effective_output_is_linear();
        let run_ai = self.export_use_ai && self.ai_engine.is_ready();
        let ai_model_path = if run_ai {
            self.ai_engine.model_path.clone()
        } else {
            None
        };
        let ai_strength = self.params.ai_strength;
        let audio_path = self.audio.as_ref().map(|a| a.info.path.clone());
        let active_w = meta.active_w;
        let active_h = meta.active_h;
        let fps_num = meta.fps_num.max(1);
        let fps_den = meta.fps_den.max(1);

        let (tx, rx) = mpsc::sync_channel::<ExportFramePacket>(2);
        let in_flight = Arc::new(AtomicUsize::new(0));
        let cancel = Arc::new(AtomicBool::new(false));
        let progress = Arc::new(Mutex::new(ExportProgress {
            done_frames: 0,
            total_frames,
            stage: match format {
                ExportFormat::Png16Sequence => "正在准备 16-bit PNG 导出...".to_string(),
                ExportFormat::ProRes422Hq => "正在初始化 ProRes 422 HQ 编码器...".to_string(),
                ExportFormat::H265TenBit => "正在探测 H.265 10-bit 硬件编码器...".to_string(),
            },
            ai_active: false,
        }));
        let ai_progress = Arc::new(Mutex::new(AiDenoiseProgress {
            done_tiles: 0,
            total_tiles: 1,
            elapsed_sec: 0.0,
            stage: String::new(),
        }));
        let result: Arc<Mutex<Option<Result<ExportOutcome, String>>>> = Arc::new(Mutex::new(None));
        let started_at = Instant::now();

        let in_flight_t = Arc::clone(&in_flight);
        let cancel_t = Arc::clone(&cancel);
        let progress_t = Arc::clone(&progress);
        let ai_progress_t = Arc::clone(&ai_progress);
        let result_t = Arc::clone(&result);
        let out_path_t = out_path.clone();

        let _ = thread::Builder::new()
            .name("batch-export-worker".into())
            .spawn(move || {
                let res = (|| -> Result<ExportOutcome, String> {
                    // 1. Spawn ffmpeg on background thread (hardware encoder probe never blocks UI)
                    let mut ffmpeg_child: Option<std::process::Child> = None;
                    let mut ffmpeg_stdin: Option<std::process::ChildStdin> = None;
                    let mut stderr_tail: Arc<Mutex<String>> = Arc::new(Mutex::new(String::new()));
                    let mut encoder_note = String::new();

                    if matches!(format, ExportFormat::ProRes422Hq | ExportFormat::H265TenBit) {
                        if cancel_t.load(Ordering::Relaxed) {
                            return Err("已取消导出".to_string());
                        }
                        let fps_str = format!("{}/{}", fps_num, fps_den);
                        let size_str = format!("{}x{}", active_w, active_h);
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

                        let has_audio = if let Some(ref ap) = audio_path {
                            let ss = start_frame as f64 * (fps_den as f64) / (fps_num as f64);
                            let dur = total_frames as f64 * (fps_den as f64) / (fps_num as f64);
                            cmd.arg("-ss")
                                .arg(format!("{:.6}", ss))
                                .arg("-t")
                                .arg(format!("{:.6}", dur))
                                .arg("-i")
                                .arg(ap);
                            true
                        } else {
                            false
                        };

                        crate::hw_encode::append_color_vf_and_vui_args(&mut cmd, export_cs);

                        match format {
                            ExportFormat::ProRes422Hq => {
                                cmd.arg("-c:v")
                                    .arg("prores_ks")
                                    .arg("-profile:v")
                                    .arg("3")
                                    .arg("-pix_fmt")
                                    .arg("yuv422p10le");
                                if has_audio {
                                    cmd.arg("-c:a").arg("pcm_s24le").arg("-shortest");
                                }
                                encoder_note = "prores_ks".to_string();
                            }
                            ExportFormat::H265TenBit => {
                                let enc = crate::hw_encode::detect_hevc_encoder_for_size(
                                    active_w, active_h,
                                );
                                enc.append_ffmpeg_args(&mut cmd);
                                if has_audio {
                                    cmd.arg("-c:a")
                                        .arg("aac")
                                        .arg("-b:a")
                                        .arg("320k")
                                        .arg("-shortest");
                                }
                                encoder_note = enc.display_label().to_string();
                            }
                            ExportFormat::Png16Sequence => {}
                        }
                        cmd.arg(&out_path_t)
                            .stdin(Stdio::piped())
                            .stdout(Stdio::null())
                            .stderr(Stdio::piped());

                        let mut child = cmd.spawn().map_err(|e| {
                            format!("无法启动本机 ffmpeg (请确认已加入 PATH): {}", e)
                        })?;
                        stderr_tail = spawn_stderr_drain(child.stderr.take());
                        ffmpeg_stdin = child.stdin.take();
                        ffmpeg_child = Some(child);
                    }

                    // 2. Lazily initialize worker-local ONNX AI denoise session (reused across all frames)
                    let mut worker_ai = ai_model_path.map(AiDenoiseEngine::from_model_path);

                    let cleanup_ffmpeg = |stdin: &mut Option<std::process::ChildStdin>,
                                          child: &mut Option<std::process::Child>| {
                        drop(stdin.take());
                        if let Some(mut c) = child.take() {
                            let _ = c.kill();
                            let _ = c.wait();
                        }
                    };

                    let mut done = 0usize;
                    for pkt in rx {
                        in_flight_t.fetch_sub(1, Ordering::Relaxed);
                        if cancel_t.load(Ordering::Relaxed) {
                            cleanup_ffmpeg(&mut ffmpeg_stdin, &mut ffmpeg_child);
                            return Err("已取消导出".to_string());
                        }

                        let mut rgb16 = pkt.rgb16;
                        if let Some(ai) = worker_ai.as_mut() {
                            if !pkt.pre_denoised {
                                {
                                    let mut p = progress_t.lock();
                                    p.stage = format!(
                                        "AI 降噪帧 {}/{}...",
                                        done + 1,
                                        total_frames
                                    );
                                    p.ai_active = true;
                                }
                                match ai.denoise_rgb16(
                                    pkt.width,
                                    pkt.height,
                                    &rgb16,
                                    ai_strength,
                                    input_is_linear,
                                    Some(&cancel_t),
                                    Some(&ai_progress_t),
                                ) {
                                    Ok(den) => rgb16 = den,
                                    Err(e) => {
                                        progress_t.lock().ai_active = false;
                                        cleanup_ffmpeg(&mut ffmpeg_stdin, &mut ffmpeg_child);
                                        return Err(e);
                                    }
                                }
                                progress_t.lock().ai_active = false;
                            }
                        }

                        if cancel_t.load(Ordering::Relaxed) {
                            cleanup_ffmpeg(&mut ffmpeg_stdin, &mut ffmpeg_child);
                            return Err("已取消导出".to_string());
                        }

                        match format {
                            ExportFormat::Png16Sequence => {
                                progress_t.lock().stage = format!(
                                    "正在写入 16-bit PNG ({}/{})...",
                                    done + 1,
                                    total_frames
                                );
                                let fp = out_path_t.join(format!("{}_f{:06}.png", stem, pkt.frame_idx));
                                if let Err(e) = save_rgb16_png(&fp, pkt.width, pkt.height, &rgb16) {
                                    return Err(e);
                                }
                            }
                            ExportFormat::ProRes422Hq | ExportFormat::H265TenBit => {
                                progress_t.lock().stage = format!(
                                    "正在编码 [{}] ({}/{})...",
                                    encoder_note,
                                    done + 1,
                                    total_frames
                                );
                                let write_res = if let Some(stdin) = ffmpeg_stdin.as_mut() {
                                    let bytes: &[u8] = bytemuck::cast_slice(&rgb16);
                                    stdin
                                        .write_all(bytes)
                                        .map_err(|e| format!("ffmpeg 写入失败: {}", e))
                                } else {
                                    Err("ffmpeg stdin 不可用".to_string())
                                };
                                if let Err(e) = write_res {
                                    cleanup_ffmpeg(&mut ffmpeg_stdin, &mut ffmpeg_child);
                                    let tail = stderr_tail.lock().trim().to_string();
                                    return Err(if tail.is_empty() {
                                        e
                                    } else {
                                        format!("{} | ffmpeg: {}", e, tail)
                                    });
                                }
                            }
                        }

                        done += 1;
                        progress_t.lock().done_frames = done;
                    }

                    if cancel_t.load(Ordering::Relaxed) {
                        cleanup_ffmpeg(&mut ffmpeg_stdin, &mut ffmpeg_child);
                        return Err("已取消导出".to_string());
                    }

                    // 3. Finalize ffmpeg stream on worker thread
                    if let Some(mut child) = ffmpeg_child.take() {
                        progress_t.lock().stage = "正在封尾并等待 ffmpeg 完成...".to_string();
                        drop(ffmpeg_stdin.take());
                        match child.wait() {
                            Ok(st) if st.success() => {}
                            Ok(st) => {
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
                            Err(e) => return Err(format!("等待 ffmpeg 失败: {}", e)),
                        }
                    }

                    Ok(ExportOutcome {
                        count: done,
                        elapsed_sec: started_at.elapsed().as_secs_f32(),
                        out_path: out_path_t,
                        used_ai: run_ai,
                        is_snapshot: false,
                    })
                })();
                *result_t.lock() = Some(res);
            });

        self.export_job = Some(ExportJob {
            start_frame,
            end_frame,
            next_frame: start_frame,
            is_snapshot: false,
            frame_tx: Some(tx),
            in_flight,
            cancel,
            progress,
            ai_progress,
            result,
            started_at,
            was_playing,
            restore_frame,
        });
        self.set_status(
            format!(
                "正在后台导出 ({} 帧{})...",
                total_frames,
                if run_ai { " · AI降噪" } else { "" }
            ),
            false,
        );
    }

    pub(crate) fn cancel_export(&mut self) {
        if let Some(job) = &mut self.export_job {
            job.cancel.store(true, Ordering::Relaxed);
            job.frame_tx = None;
            job.progress.lock().stage = "正在中止导出...".to_string();
            self.set_status("正在取消导出...", false);
        }
    }

    fn step_export(&mut self) {
        // 1. Poll worker completion first (never blocks!)
        let finished = if let Some(job) = &self.export_job {
            job.result.lock().take()
        } else {
            None
        };
        if let Some(res) = finished {
            let job = self.export_job.take();
            if let Some(j) = job {
                self.seek_to_frame(j.restore_frame);
                self.last_rendered_frame = None;
                match res {
                    Ok(out) => {
                        if j.was_playing {
                            self.set_playing(true);
                        }
                        if out.is_snapshot {
                            self.set_status(
                                format!(
                                    "已导出 16-bit PNG{} ({:.1}s): {}",
                                    if out.used_ai { " (AI降噪)" } else { "" },
                                    out.elapsed_sec,
                                    out.out_path.display()
                                ),
                                false,
                            );
                        } else {
                            self.set_status(
                                format!(
                                    "导出完成 ({} 帧, {:.1}s): {}",
                                    out.count,
                                    out.elapsed_sec,
                                    out.out_path.display()
                                ),
                                false,
                            );
                        }
                    }
                    Err(e) => {
                        let is_cancel = e.contains("取消");
                        self.set_status(
                            if is_cancel {
                                e
                            } else {
                                format!("导出失败: {}", e)
                            },
                            !is_cancel,
                        );
                    }
                }
            }
            return;
        }

        // 2. Feed at most ONE GPU-rendered frame per GUI tick when worker queue has room (< 2 in-flight)
        let should_feed = if let Some(job) = &self.export_job {
            !job.cancel.load(Ordering::Relaxed)
                && job.next_frame <= job.end_frame
                && job.frame_tx.is_some()
                && job.in_flight.load(Ordering::Relaxed) < 2
        } else {
            false
        };
        if !should_feed {
            return;
        }

        let Some(reader) = &self.reader else {
            if let Some(job) = &mut self.export_job {
                job.frame_tx = None;
            }
            return;
        };

        let f_idx = match &self.export_job {
            Some(j) => j.next_frame,
            None => return,
        };

        let mut clean_params = self.params.clone();
        clean_params.overlay_mode = OverlayMode::Off;
        clean_params.aspect_mask = AspectMask::Off;
        clean_params.focus_peaking = 0.0;
        clean_params.ab_split_enabled = false;

        let readback_res = match reader.get_frame(f_idx) {
            Ok(raw) => {
                let nbs = if clean_params.nr_enabled && clean_params.denoise_mode.uses_temporal() {
                    fetch_neighbors(reader, f_idx, self.total_frames, clean_params.temporal_window)
                } else {
                    [None, None, None, None]
                };
                let nb_refs: [Option<&[u8]>; 4] = [
                    nbs[0].as_deref().map(|v| v.as_slice()),
                    nbs[1].as_deref().map(|v| v.as_slice()),
                    nbs[2].as_deref().map(|v| v.as_slice()),
                    nbs[3].as_deref().map(|v| v.as_slice()),
                ];
                self.gpu.process_frame_with_neighbors(
                    f_idx,
                    Some(&raw),
                    &nb_refs,
                    &clean_params,
                    false,
                    self.scope_mode,
                    true,
                );
                self.gpu.readback_current_rgb16(clean_params.nr_enabled)
            }
            Err(e) => Err(format!("读取帧 {} 失败: {}", f_idx, e)),
        };

        let Some(job) = &mut self.export_job else {
            return;
        };
        match readback_res {
            Ok((w, h, rgb16)) => {
                let pkt = ExportFramePacket {
                    frame_idx: f_idx,
                    width: w,
                    height: h,
                    rgb16,
                    pre_denoised: false,
                };
                if let Some(tx) = job.frame_tx.as_ref() {
                    job.in_flight.fetch_add(1, Ordering::Relaxed);
                    match tx.try_send(pkt) {
                        Ok(()) => {
                            job.next_frame += 1;
                            if job.next_frame > job.end_frame {
                                job.frame_tx = None; // Signal EOF to worker for finalization
                            }
                        }
                        Err(mpsc::TrySendError::Full(_)) => {
                            job.in_flight.fetch_sub(1, Ordering::Relaxed);
                        }
                        Err(mpsc::TrySendError::Disconnected(_)) => {
                            job.in_flight.fetch_sub(1, Ordering::Relaxed);
                            job.frame_tx = None;
                        }
                    }
                }
            }
            Err(e) => {
                job.cancel.store(true, Ordering::Relaxed);
                job.frame_tx = None;
                *job.result.lock() = Some(Err(e));
            }
        }
    }

    pub(crate) fn format_timecode(frame: usize, fps: f64) -> String {
        let fps_i = fps.round().max(1.0) as usize;
        let ff = frame % fps_i;
        let total_s = frame / fps_i;
        let ss = total_s % 60;
        let mm = (total_s / 60) % 60;
        let hh = total_s / 3600;
        format!("{:02}:{:02}:{:02}:{:02}", hh, mm, ss, ff)
    }

    fn handle_shortcuts(&mut self, ctx: &egui::Context) {
        if ctx.wants_keyboard_input() || self.has_active_job() {
            return;
        }
        ctx.input(|i| {
            if i.key_pressed(egui::Key::Space) || i.key_pressed(egui::Key::K) {
                let next = !self.playing;
                self.set_playing(next);
            } else if i.key_pressed(egui::Key::L) {
                let next_spd = if self.playing && self.speed >= 1.0 && self.speed < 2.0 {
                    2.0
                } else {
                    1.0
                };
                self.set_speed(next_spd);
                self.set_playing(true);
            } else if i.key_pressed(egui::Key::J) {
                let next_spd = if self.playing && self.speed <= -1.0 && self.speed > -2.0 {
                    -2.0
                } else {
                    -1.0
                };
                self.set_speed(next_spd);
                self.set_playing(true);
            } else if i.key_pressed(egui::Key::ArrowLeft) {
                self.set_playing(false);
                self.seek_to_frame(self.current_frame.saturating_sub(1));
            } else if i.key_pressed(egui::Key::ArrowRight) {
                self.set_playing(false);
                self.seek_to_frame(self.current_frame + 1);
            } else if i.key_pressed(egui::Key::Home) {
                let (s, _) = self.active_bounds();
                self.seek_to_frame(s);
            } else if i.key_pressed(egui::Key::End) && self.total_frames > 0 {
                let (_, e) = self.active_bounds();
                self.seek_to_frame(e);
            } else if i.key_pressed(egui::Key::I) && self.total_frames > 0 {
                self.in_point = Some(self.current_frame);
                if self.out_point.is_some_and(|o| o < self.current_frame) {
                    self.out_point = Some(self.current_frame);
                }
                self.trim_confirm_overwrite = false;
                self.set_status(format!("已设入点 I: 帧 {}", self.current_frame + 1), false);
            } else if i.key_pressed(egui::Key::O) && self.total_frames > 0 {
                self.out_point = Some(self.current_frame);
                if self.in_point.is_some_and(|inp| inp > self.current_frame) {
                    self.in_point = Some(self.current_frame);
                }
                self.trim_confirm_overwrite = false;
                self.set_status(format!("已设出点 O: 帧 {}", self.current_frame + 1), false);
            } else if i.key_pressed(egui::Key::X) && i.modifiers.alt {
                self.in_point = None;
                self.out_point = None;
                self.trim_confirm_overwrite = false;
                self.set_status("已清除出入点", false);
            } else if i.key_pressed(egui::Key::R) {
                self.loop_playback = !self.loop_playback;
            } else if i.key_pressed(egui::Key::W) {
                self.wb_picker_active = !self.wb_picker_active;
            } else if i.key_pressed(egui::Key::P) {
                self.params.focus_peaking = if self.params.focus_peaking > 0.01 {
                    0.0
                } else {
                    0.55
                };
            } else if i.key_pressed(egui::Key::PageUp) {
                self.open_sibling(-1);
            } else if i.key_pressed(egui::Key::PageDown) {
                self.open_sibling(1);
            } else if i.key_pressed(egui::Key::N) {
                let next = if self.params.denoise_mode == DenoiseMode::Off {
                    DenoiseMode::Temporal
                } else {
                    DenoiseMode::Off
                };
                self.set_denoise_mode(next);
            } else if i.key_pressed(egui::Key::B) {
                self.toggle_ab_split();
            } else if i.key_pressed(egui::Key::H) {
                self.show_frame_meta_hud = !self.show_frame_meta_hud;
            } else if i.key_pressed(egui::Key::Z) {
                self.params.overlay_mode = if self.params.overlay_mode == OverlayMode::Zebra {
                    OverlayMode::Off
                } else {
                    OverlayMode::Zebra
                };
            } else if i.key_pressed(egui::Key::C) {
                self.params.overlay_mode = if self.params.overlay_mode == OverlayMode::FalseColor {
                    OverlayMode::Off
                } else {
                    OverlayMode::FalseColor
                };
            } else if i.key_pressed(egui::Key::Tab) {
                self.show_inspector = !self.show_inspector;
            } else if i.key_pressed(egui::Key::F) {
                self.zoom_mode = ZoomMode::Fit;
                self.pan_offset = egui::Vec2::ZERO;
            } else if i.key_pressed(egui::Key::Num1) {
                self.zoom_mode = ZoomMode::Free;
                self.zoom_scale = 1.0;
                self.pan_offset = egui::Vec2::ZERO;
            } else if i.key_pressed(egui::Key::Num2) {
                self.zoom_mode = ZoomMode::Free;
                self.zoom_scale = 2.0;
                self.pan_offset = egui::Vec2::ZERO;
            } else if i.key_pressed(egui::Key::M) {
                self.muted = !self.muted;
                if let Some(a) = &self.audio {
                    a.set_muted(self.muted);
                }
            }
        });
    }

    fn advance_clock(&mut self) {
        if !self.playing || self.total_frames == 0 || self.has_active_job() {
            return;
        }
        let fps = self.fps();
        let (bound_start, bound_end) = self.active_bounds();
        if bound_start >= bound_end {
            self.current_frame = bound_start;
            self.set_playing(false);
            return;
        }

        let mut audio_drove = false;
        let secs = if let Some(audio) = self
            .audio
            .as_ref()
            .filter(|a| a.is_backend_active() && !a.is_clock_stalled() && self.speed > 0.0)
        {
            let a_secs = audio.current_secs();
            let a_dur = audio.info.duration_secs();
            if a_secs >= a_dur - 0.01 && a_dur > 0.1 {
                self.wall_anchor_secs + self.wall_anchor_time.elapsed().as_secs_f64() * self.speed
            } else {
                audio_drove = true;
                a_secs
            }
        } else {
            self.wall_anchor_secs + self.wall_anchor_time.elapsed().as_secs_f64() * self.speed
        };

        if audio_drove {
            // Keep wall clock continuously synced to audio clock so audio EOF handoff is seamless
            self.wall_anchor_secs = secs;
            self.wall_anchor_time = Instant::now();
        }

        let raw_idx = (secs * fps).floor() as isize;
        if raw_idx > bound_end as isize {
            if self.loop_playback {
                self.seek_to_frame(bound_start);
            } else {
                self.seek_to_frame(bound_end);
                self.set_playing(false);
            }
        } else if raw_idx < bound_start as isize {
            if self.loop_playback {
                self.seek_to_frame(bound_end);
                if self.speed < 0.0 {
                    // Anchor near the end of `bound_end` so reverse playback steps smoothly
                    self.wall_anchor_secs = (bound_end as f64 + 0.99) / fps;
                    self.wall_anchor_time = Instant::now();
                }
            } else {
                self.seek_to_frame(bound_start);
                self.set_playing(false);
            }
        } else {
            let next_f = raw_idx as usize;
            if self.speed > 0.0 && next_f > self.current_frame + 1 && (self.speed - 1.0).abs() < 0.05
            {
                self.dropped_frames += (next_f - self.current_frame - 1) as u64;
            }
            self.current_frame = next_f;
        }
    }

    fn toggle_ab_split(&mut self) {
        self.params.ab_split_enabled = !self.params.ab_split_enabled;
        self.ab_split_dragging = false;
        if self.params.ab_split_enabled && self.zoom_mode == ZoomMode::Fit {
            self.pan_offset = egui::Vec2::ZERO;
        }
    }

    fn sync_current_frame_meta(&mut self) {
        if self.total_frames == 0 {
            self.current_frame_meta = None;
            self.current_frame_meta_idx = None;
            return;
        }
        let idx = self.current_frame.min(self.total_frames - 1);
        if self.current_frame_meta_idx == Some(idx) && self.current_frame_meta.is_some() {
            return;
        }
        if let (Some(reader), Some(meta)) = (&self.reader, &self.meta) {
            self.current_frame_meta = reader.read_frame_meta(idx, meta);
            self.current_frame_meta_idx = Some(idx);
        }
    }

    fn render_current_frame_if_needed(&mut self) -> bool {
        if self.export_job.is_some() || self.live_job.is_some() || self.total_frames == 0 {
            return false;
        }
        let Some(reader) = &self.reader else {
            return false;
        };
        if self.current_frame >= self.total_frames {
            self.current_frame = self.total_frames - 1;
        }
        let frame_changed = self.last_rendered_frame != Some(self.current_frame);
        let params_changed = self.params != self.last_rendered_params;
        let scope_changed = self.scope_mode != self.last_rendered_scope_mode;
        if !frame_changed && !params_changed && !scope_changed {
            return false;
        }

        let ai_preview_reusable_change = !frame_changed && !scope_changed && {
            let mut a = self.params.clone();
            let mut b = self.last_rendered_params.clone();
            a.ab_split_enabled = false;
            a.ab_split_x = 0.5;
            a.ai_strength = 0.5;
            b.ab_split_enabled = false;
            b.ab_split_x = 0.5;
            b.ai_strength = 0.5;
            a == b
        };
        if ai_preview_reusable_change && self.ai_preview_frame == Some(self.current_frame) {
            self.refresh_ai_preview_split();
            self.last_rendered_params = self.params.clone();
            return true;
        }

        let payload = if frame_changed {
            let t0 = Instant::now();
            let res = reader.get_frame(self.current_frame).ok();
            let io_ms = t0.elapsed().as_secs_f32() * 1000.0;
            self.last_io_ms = self.last_io_ms * 0.8 + io_ms * 0.2;
            res
        } else {
            None
        };

        let update_scopes = self.show_inspector && self.show_scopes;

        let use_multi_temporal = self.params.nr_enabled && self.params.denoise_mode.uses_temporal();
        let nbs = if use_multi_temporal {
            let win = if self.playing {
                3
            } else {
                self.params.temporal_window
            };
            fetch_neighbors(reader, self.current_frame, self.total_frames, win)
        } else {
            [None, None, None, None]
        };
        let nb_refs: [Option<&[u8]>; 4] = [
            nbs[0].as_deref().map(|v| v.as_slice()),
            nbs[1].as_deref().map(|v| v.as_slice()),
            nbs[2].as_deref().map(|v| v.as_slice()),
            nbs[3].as_deref().map(|v| v.as_slice()),
        ];

        let cur_payload = if payload.is_some() {
            payload
        } else if use_multi_temporal && nb_refs.iter().any(|x| x.is_some()) {
            reader.get_frame(self.current_frame).ok()
        } else {
            None
        };

        self.gpu.process_frame_with_neighbors(
            self.current_frame,
            cur_payload.as_deref().map(|v| v.as_slice()),
            &nb_refs,
            &self.params,
            update_scopes,
            self.scope_mode,
            false,
        );

        if frame_changed || (params_changed && !ai_preview_reusable_change) {
            self.clear_ai_preview();
        } else if ai_preview_reusable_change && self.ai_preview_frame == Some(self.current_frame) {
            self.refresh_ai_preview_split();
        }

        if frame_changed {
            let dt = self.last_frame_tick.elapsed().as_secs_f32().max(1e-4);
            self.last_frame_tick = Instant::now();
            let inst_fps = (1.0 / dt).min(240.0);
            self.fps_est = if self.fps_est < 0.1 {
                inst_fps
            } else {
                self.fps_est * 0.85 + inst_fps * 0.15
            };
        }

        self.last_rendered_frame = Some(self.current_frame);
        self.last_rendered_params = self.params.clone();
        self.last_rendered_scope_mode = self.scope_mode;
        true
    }

    pub(crate) fn set_denoise_mode(&mut self, mode: DenoiseMode) {
        self.params.denoise_mode = mode;
        self.params.nr_enabled = mode.uses_gpu_nr();
        self.gpu.invalidate_temporal();
        if !mode.uses_ai() {
            self.clear_ai_preview();
        }
    }

    pub(crate) fn clear_ai_preview(&mut self) {
        let had_preview = self.ai_preview_frame.is_some() || self.ai_preview_tex_id.is_some();
        self.ai_preview_frame = None;
        self.ai_preview_orig_rgb16 = None;
        self.ai_preview_input_rgb16 = None;
        self.ai_preview_rgb16 = None;
        self.ai_preview_used_gpu_nr = false;
        self.ai_preview_tex_id = None;
        self.ai_preview_last_split = None;
        if had_preview {
            // Force GPU viewport texture to re-sync with current params (e.g. A/B split toggled during AI preview)
            self.last_rendered_params.ab_split_x = -999.0;
        }
    }

    pub(crate) fn refresh_ai_preview_split(&mut self) {
        let split = if self.params.ab_split_enabled {
            Some(self.params.ab_split_x)
        } else {
            None
        };
        if let Some(ref ai_rgb) = self.ai_preview_rgb16 {
            self.ai_preview_tex_id = self.gpu.upload_ai_preview(
                self.ai_preview_orig_rgb16.as_deref(),
                self.ai_preview_input_rgb16.as_deref(),
                ai_rgb,
                self.params.ai_strength,
                split,
            );
            self.ai_preview_last_split = split;
        }
    }

    pub(crate) fn start_ai_preview(&mut self) {
        if self.has_active_job() {
            self.set_status("已有后台任务正在运行，请等待完成或先取消", true);
            return;
        }
        let Some(model_path) = self.ai_engine.model_path.clone() else {
            self.set_status("请先在右侧面板选择或放入 .onnx 降噪模型到 models/ 目录", true);
            return;
        };
        if !model_path.exists() {
            self.set_status(format!("模型文件不存在: {}", model_path.display()), true);
            return;
        }
        self.set_playing(false);
        if let Err(e) = self.render_clean_current_frame_for_readback() {
            self.set_status(e, true);
            return;
        }
        let use_gpu_nr = self.params.nr_enabled;
        let input_is_linear = self.effective_output_is_linear();
        // Always capture the true un-denoised graded frame (`cur_tex`, nr=false) as A/B "Before",
        // and carry both `orig_rgb16` and `input_rgb16` inside the background job result so they
        // can never be cleared while ONNX inference is running.
        let (w, h, orig_rgb16) = match self.gpu.readback_current_rgb16(false) {
            Ok(v) => v,
            Err(e) => {
                self.set_status(format!("读取当前帧失败: {}", e), true);
                return;
            }
        };
        let input_rgb16 = if use_gpu_nr {
            match self.gpu.readback_current_rgb16(true) {
                Ok((_, _, v)) => v,
                Err(e) => {
                    self.set_status(format!("读取 GPU 降噪帧失败: {}", e), true);
                    return;
                }
            }
        } else {
            orig_rgb16.clone()
        };
        self.ai_preview_job = Some(spawn_ai_preview_job(
            self.clip_gen,
            self.current_frame,
            model_path,
            w,
            h,
            orig_rgb16,
            input_rgb16,
            use_gpu_nr,
            input_is_linear,
        ));
        self.set_status("正在运行 ONNX AI 降噪预览（512×512 分块羽化）...", false);
    }

    pub(crate) fn cancel_ai_preview(&mut self) {
        if let Some(job) = &self.ai_preview_job {
            job.cancel.store(true, std::sync::atomic::Ordering::Relaxed);
        }
    }

    fn poll_ai_preview(&mut self) {
        let finished = if let Some(job) = &self.ai_preview_job {
            job.result.lock().take()
        } else {
            None
        };
        if let Some(res) = finished {
            self.ai_preview_job = None;
            match res {
                Ok(out) => {
                    self.ai_engine.backend_label = out.backend.clone();
                    self.ai_engine.last_error = None;
                    let dims_match = self.gpu.active_dimensions() == Some((out.width, out.height));
                    if out.clip_gen == self.clip_gen
                        && out.frame_idx == self.current_frame
                        && dims_match
                    {
                        self.ai_preview_frame = Some(out.frame_idx);
                        self.ai_preview_orig_rgb16 = Some(out.orig_rgb16);
                        self.ai_preview_input_rgb16 = Some(out.input_rgb16);
                        self.ai_preview_rgb16 = Some(out.rgb16);
                        self.ai_preview_used_gpu_nr = out.used_gpu_nr;
                        self.refresh_ai_preview_split();
                        self.set_status(
                            format!(
                                "AI 降噪预览完成: {} [{}] ({:.2}s, {}×{}) — 按 B 分屏对比 · 拖动强度实时混合",
                                out.model_name, out.backend, out.elapsed_sec, out.width, out.height
                            ),
                            false,
                        );
                    }
                }
                Err(e) => {
                    if e.contains("取消") {
                        self.set_status(e, false);
                    } else {
                        self.ai_engine.last_error = Some(e.clone());
                        self.set_status(format!("AI 降噪失败: {}", e), true);
                    }
                }
            }
        }
    }

    pub(crate) fn live_window_bounds(&self) -> (usize, usize, usize) {
        if self.total_frames == 0 {
            return (0, 0, 0);
        }
        let last = self.total_frames - 1;
        let key = self.live_key_frame.min(last);
        let fps = self.fps().max(1.0);
        let pre_f = (self.live_pre_sec * fps).round().max(1.0) as usize;
        let post_f = (self.live_post_sec * fps).round().max(1.0) as usize;
        let start = key.saturating_sub(pre_f);
        let end = (key + post_f).min(last);
        (start, key, end)
    }

    pub(crate) fn start_live_preview(&mut self) {
        if self.total_frames <= 1 {
            return;
        }
        let (start, _, _) = self.live_window_bounds();
        self.live_previewing = true;
        self.seek_to_frame(start);
        self.set_playing(true);
    }

    pub(crate) fn start_live_export(&mut self) {
        if self.has_active_job() {
            self.set_status("已有后台任务正在运行，请等待完成或先取消", true);
            return;
        }
        let Some(meta) = self.meta.clone() else {
            return;
        };
        if self.total_frames == 0 {
            return;
        }
        let (start_frame, key_frame, end_frame) = self.live_window_bounds();
        let out_dir = meta
            .path
            .parent()
            .map(|p| p.join("LivePhotos"))
            .unwrap_or_else(|| PathBuf::from("LivePhotos"));
        if let Err(e) = std::fs::create_dir_all(&out_dir) {
            self.set_status(format!("无法创建 LivePhotos 输出目录: {}", e), true);
            return;
        }
        let base_stem = meta
            .path
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_else(|| "SRAW".into());
        let stem = format!("{}_f{:05}", base_stem, key_frame);
        let uuid = generate_uuid();

        let tmp_video_path = match self.live_format {
            LiveFormat::AppleLivePhoto => out_dir.join(format!(".{}_live_tmp.mov", stem)),
            LiveFormat::AndroidMotionPhoto => out_dir.join(format!(".{}_live_tmp.mp4", stem)),
        };

        let wav = if self.live_include_audio {
            self.current_wav_path()
        } else {
            None
        };

        let was_playing = self.playing;
        let restore_frame = self.current_frame;
        self.live_previewing = false;
        self.set_playing(false);
        self.last_live_outcome = None;
        self.gpu.invalidate_temporal();

        let (ai_mode, ai_model_path) =
            if self.live_ai_mode != LiveAiDenoiseMode::Off && self.ai_engine.is_ready() {
                (self.live_ai_mode, self.ai_engine.model_path.clone())
            } else {
                (LiveAiDenoiseMode::Off, None)
            };
        let input_is_linear = if self.live_apply_grading {
            self.effective_output_is_linear()
        } else {
            false
        };

        self.live_job = Some(LiveExportJob::spawn(LiveExportConfig {
            format: self.live_format,
            resolution: self.live_resolution,
            apply_grading: self.live_apply_grading,
            start_frame,
            end_frame,
            key_frame,
            fps_num: meta.fps_num,
            fps_den: meta.fps_den,
            fps: meta.fps(),
            width: meta.active_w,
            height: meta.active_h,
            wav_path: wav,
            uuid,
            out_dir,
            stem,
            tmp_video_path,
            ai_mode,
            ai_model_path,
            ai_strength: self.params.ai_strength,
            input_is_linear,
            was_playing,
            restore_frame,
        }));
        self.set_status(
            format!("正在后台导出 Live 实况图{}...", ai_mode.summary_tag()),
            false,
        );
    }

    pub(crate) fn cancel_live_export(&mut self) {
        if let Some(job) = &mut self.live_job {
            job.cancel.store(true, Ordering::Relaxed);
            job.frame_tx = None;
            job.progress.lock().stage = "正在中止实况导出...".to_string();
            self.set_status("正在取消 Live 实况图导出...".to_string(), false);
        }
    }

    fn step_live_export(&mut self) {
        // 1. Poll worker completion first (never blocks!)
        let finished = if let Some(job) = &self.live_job {
            job.result.lock().take()
        } else {
            None
        };
        if let Some(res) = finished {
            let job = self.live_job.take();
            if let Some(j) = job {
                self.seek_to_frame(j.restore_frame);
                self.last_rendered_frame = None;
                match res {
                    Ok(outcome) => {
                        let ai_tag = outcome.ai_mode.summary_tag();
                        let msg = match outcome.format {
                            LiveFormat::AppleLivePhoto => format!(
                                "Live 实况图已导出 ({} 帧, {:.1}s{}): {} + .MOV",
                                outcome.frames,
                                outcome.elapsed_sec,
                                ai_tag,
                                outcome
                                    .primary_jpg
                                    .file_name()
                                    .map(|n| n.to_string_lossy().to_string())
                                    .unwrap_or_default()
                            ),
                            LiveFormat::AndroidMotionPhoto => format!(
                                "安卓动态照片已导出 ({} 帧, {:.1}s{}): {}",
                                outcome.frames,
                                outcome.elapsed_sec,
                                ai_tag,
                                outcome
                                    .primary_jpg
                                    .file_name()
                                    .map(|n| n.to_string_lossy().to_string())
                                    .unwrap_or_default()
                            ),
                        };
                        self.set_status(msg, false);
                        self.last_live_outcome = Some(outcome);
                        if j.was_playing {
                            self.set_playing(true);
                        }
                    }
                    Err(e) => {
                        let is_cancel = e.contains("取消");
                        self.set_status(
                            if is_cancel {
                                e
                            } else {
                                format!("Live 导出失败: {}", e)
                            },
                            !is_cancel,
                        );
                    }
                }
            }
            return;
        }

        // 2. Feed at most ONE GPU-rendered frame when worker queue has room (< 2 in-flight)
        let should_feed = if let Some(job) = &self.live_job {
            !job.cancel.load(Ordering::Relaxed)
                && job.next_frame <= job.end_frame
                && job.frame_tx.is_some()
                && job.in_flight.load(Ordering::Relaxed) < 2
        } else {
            false
        };
        if !should_feed {
            return;
        }

        let Some(reader) = &self.reader else {
            if let Some(job) = &mut self.live_job {
                job.frame_tx = None;
            }
            return;
        };

        let (f_idx, apply_grading) = match &self.live_job {
            Some(j) => (j.next_frame, j.apply_grading),
            None => return,
        };

        let mut clean_params = if apply_grading {
            self.params.clone()
        } else {
            let mut d = GradingParams::default();
            d.lut_strength = 0.0;
            d.highlight_recovery = false;
            d.local_tone_strength = 0.0;
            d
        };
        clean_params.overlay_mode = OverlayMode::Off;
        clean_params.aspect_mask = AspectMask::Off;
        clean_params.focus_peaking = 0.0;
        clean_params.ab_split_enabled = false;

        let readback_res = match reader.get_frame(f_idx) {
            Ok(raw) => {
                let nbs = if clean_params.nr_enabled && clean_params.denoise_mode.uses_temporal() {
                    fetch_neighbors(reader, f_idx, self.total_frames, clean_params.temporal_window)
                } else {
                    [None, None, None, None]
                };
                let nb_refs: [Option<&[u8]>; 4] = [
                    nbs[0].as_deref().map(|v| v.as_slice()),
                    nbs[1].as_deref().map(|v| v.as_slice()),
                    nbs[2].as_deref().map(|v| v.as_slice()),
                    nbs[3].as_deref().map(|v| v.as_slice()),
                ];
                self.gpu.process_frame_with_neighbors(
                    f_idx,
                    Some(&raw),
                    &nb_refs,
                    &clean_params,
                    false,
                    self.scope_mode,
                    true,
                );
                self.gpu.readback_current_rgb16(clean_params.nr_enabled)
            }
            Err(e) => Err(format!("读取帧 {} 失败: {}", f_idx, e)),
        };

        let Some(job) = &mut self.live_job else {
            return;
        };
        match readback_res {
            Ok((_w, _h, rgb16)) => {
                if let Some(tx) = job.frame_tx.as_ref() {
                    job.in_flight.fetch_add(1, Ordering::Relaxed);
                    match tx.try_send(LiveFramePacket {
                        frame_idx: f_idx,
                        rgb16,
                    }) {
                        Ok(()) => {
                            job.next_frame += 1;
                            if job.next_frame > job.end_frame {
                                job.frame_tx = None;
                            }
                        }
                        Err(mpsc::TrySendError::Full(_)) => {
                            job.in_flight.fetch_sub(1, Ordering::Relaxed);
                        }
                        Err(mpsc::TrySendError::Disconnected(_)) => {
                            job.in_flight.fetch_sub(1, Ordering::Relaxed);
                            job.frame_tx = None;
                        }
                    }
                }
            }
            Err(e) => {
                job.cancel.store(true, Ordering::Relaxed);
                job.frame_tx = None;
                *job.result.lock() = Some(Err(e));
            }
        }
    }

    pub(crate) fn current_wav_path(&self) -> Option<PathBuf> {
        if let Some(a) = &self.audio {
            return Some(a.info.path.clone());
        }
        if let Some(meta) = &self.meta {
            if let Some(safe_wav) = sanitize_companion_filename(&meta.wav_name) {
                if let Some(parent) = meta.path.parent() {
                    let cand = parent.join(safe_wav);
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
            }
            let cand_upper = meta.path.with_extension("WAV");
            if cand_upper.is_file() {
                return Some(cand_upper);
            }
            let cand_lower = meta.path.with_extension("wav");
            if cand_lower.is_file() {
                return Some(cand_lower);
            }
            if meta.clip_uid != 0 {
                if let Some(parent) = meta.path.parent() {
                    if let Some(matched) = find_wav_by_clip_uid(parent, meta.clip_uid) {
                        if probe_wav_bext(&matched).and_then(|b| b.clip_uid) == Some(meta.clip_uid) {
                            return Some(matched);
                        }
                    }
                }
            }
        }
        None
    }

    pub(crate) fn start_trim(&mut self) {
        if self.has_active_job() {
            self.set_status("已有后台任务正在运行，请等待完成或先取消", true);
            return;
        }
        let Some(meta) = self.meta.clone() else {
            return;
        };
        if self.frame_entries.is_empty() {
            self.set_status("无可裁切的帧索引".to_string(), true);
            return;
        }
        let (in_f, out_f) = self.active_bounds();
        let wav_path = self.current_wav_path();
        self.set_playing(false);
        self.last_trim_outcome = None;
        self.trim_confirm_overwrite = false;
        self.trim_confirm_trash = false;

        // If overwriting in place, release open file handles & unmount VFS if pointing at same dir
        if self.trim_save_mode == TrimSaveMode::OverwriteInPlace {
            self.reader = None;
            self.audio = None;
            if self.vfs_mount.is_mounted() {
                let same_dir = meta
                    .path
                    .parent()
                    .map(|p| self.vfs_mount.src_dir.as_deref() == Some(p))
                    .unwrap_or(false);
                if same_dir {
                    let msg = self.vfs_mount.unmount();
                    self.set_status(format!("覆盖前已自动卸载虚拟盘: {}", msg), false);
                }
            }
        }

        let job = start_trim_job(
            meta,
            self.frame_entries.clone(),
            wav_path,
            in_f,
            out_f,
            self.trim_save_mode,
            self.trim_allow_inplace_shift,
        );
        self.trim_job = Some(job);
        self.set_status("正在执行无损裁切...".to_string(), false);
    }

    fn poll_trim_job(&mut self) {
        let finished = self
            .trim_job
            .as_ref()
            .map(|j| j.is_finished())
            .unwrap_or(false);
        if !finished {
            return;
        }
        if let Some(mut job) = self.trim_job.take() {
            if let Some(h) = job.handle.take() {
                let _ = h.join();
            }
            if let Some(res) = job.result.lock().take() {
                match res {
                    Ok(outcome) => {
                        let mode_tag = if outcome.tail_only_fast {
                            "极速裁尾完成"
                        } else if outcome.mode == TrimSaveMode::OverwriteInPlace {
                            "原位覆盖裁切完成"
                        } else {
                            "已另存为新剪辑"
                        };
                        self.set_status(
                            format!(
                                "{} ({} 帧, 节省 {}, {:.2}s): {}",
                                mode_tag,
                                outcome.kept_frames,
                                format_bytes_human(outcome.saved_bytes),
                                outcome.elapsed_sec,
                                outcome
                                    .output_sraw
                                    .file_name()
                                    .map(|n| n.to_string_lossy().to_string())
                                    .unwrap_or_default()
                            ),
                            false,
                        );
                        let out_path = outcome.output_sraw.clone();
                        let was_overwrite = outcome.mode == TrimSaveMode::OverwriteInPlace;
                        self.last_trim_outcome = Some(outcome);
                        if was_overwrite {
                            self.in_point = None;
                            self.out_point = None;
                            self.open_sraw(&out_path);
                        } else if let Some(cur_path) = self.meta.as_ref().map(|m| m.path.clone()) {
                            self.scan_siblings(&cur_path);
                        } else if let Some(dir) = out_path.parent() {
                            self.clip_library = scan_clip_library(dir);
                        }
                    }
                    Err(err) => {
                        self.set_status(format!("裁切失败: {}", err), true);
                        // Re-open original clip if we had dropped handles for overwrite
                        if self.reader.is_none() {
                            if let Some(p) = self.meta.as_ref().map(|m| m.path.clone()) {
                                self.open_sraw(&p);
                            }
                        }
                    }
                }
            }
        }
    }

    pub(crate) fn hide_to_tray(&mut self, ctx: &egui::Context, show_hint_balloon: bool) {
        if !self.tray.is_active() {
            self.set_status("当前环境不支持系统托盘", true);
            return;
        }
        if self.playing {
            self.set_playing(false);
        }
        self.tray.hide_main_window(ctx, show_hint_balloon);
    }
}

impl eframe::App for SrawPlayerApp {
    fn on_exit(&mut self) {
        self.save_current_sidecar();
        self.cancel_export();
        self.export_job = None;
        self.cancel_live_export();
        self.live_job = None;
        self.cancel_ai_preview();
        self.ai_preview_job = None;
        // Dropping TrimJob cancels & joins the background trim thread so no file write is truncated
        self.trim_job = None;
        if self.vfs_mount.is_mounted() {
            let _ = self.vfs_mount.unmount();
        }
        self.tray.shutdown();
    }

    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.tray.capture_main_hwnd_if_needed();
        self.vfs_mount.poll();
        if let Some((msg, is_err)) = self.vfs_mount.last_message.take() {
            self.set_status(msg, is_err);
        }
        let active_mount = if self.vfs_mount.is_mounted() {
            self.vfs_mount
                .mounted_point
                .as_deref()
                .or(Some(self.vfs_mount.mount_point.as_str()))
        } else {
            None
        };
        self.tray.sync_mount_status(active_mount);

        while let Some(ev) = self.tray.poll_event() {
            match ev {
                TrayEvent::Show => {}
                TrayEvent::Hide => {
                    self.hide_to_tray(ctx, true);
                }
                TrayEvent::Unmount => {
                    if self.vfs_mount.is_mounted() {
                        let msg = self.vfs_mount.unmount();
                        self.set_status(msg, false);
                        self.tray.sync_mount_status(None);
                    }
                }
                TrayEvent::Exit => {}
            }
        }

        if ctx.input(|i| i.viewport().close_requested()) {
            if !self.tray.is_force_exit()
                && self.minimize_to_tray_on_close
                && self.vfs_mount.is_mounted()
                && self.tray.is_active()
            {
                ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
                self.hide_to_tray(ctx, true);
            }
        }
        self.poll_trim_job();
        self.poll_ai_preview();
        if let Some(p) = self.initial_file.take() {
            if p.is_dir() {
                self.open_folder(&p);
            } else {
                self.open_sraw(&p);
            }
            if let Some(ap) = self.initial_adobe.take() {
                self.open_adobe_profile(&ap);
            }
        }

        let mut dropped: Vec<PathBuf> = ctx.input(|i| {
            i.raw
                .dropped_files
                .iter()
                .filter_map(|f| f.path.clone())
                .collect()
        });
        // Process folders and .sraw clips BEFORE companion .wav/.cube/.xmp/.dcp files
        dropped.sort_by_key(|p| {
            if p.is_dir() {
                0u8
            } else if p
                .extension()
                .is_some_and(|e| e.to_string_lossy().eq_ignore_ascii_case("sraw"))
            {
                1u8
            } else {
                2u8
            }
        });
        for p in dropped {
            if p.is_dir() {
                if self.is_destructive_trim_running() {
                    self.set_status("正在执行原位覆盖裁切，暂不可切换文件夹", true);
                } else {
                    self.open_folder(&p);
                }
                continue;
            }
            let ext = p
                .extension()
                .map(|e| e.to_string_lossy().to_ascii_lowercase())
                .unwrap_or_default();
            match ext.as_str() {
                "sraw" => self.open_sraw(&p),
                "wav" => self.open_wav(&p),
                "cube" => self.open_lut(&p),
                "xmp" | "xml" | "dcp" => self.open_adobe_profile(&p),
                _ => self.set_status(format!("不支持的文件格式: {}", p.display()), true),
            }
        }

        self.handle_shortcuts(ctx);
        if self.export_job.is_some() {
            self.step_export();
        }
        if self.live_job.is_some() {
            self.step_live_export();
        }
        self.advance_clock();
        if self.live_previewing && self.playing {
            let (_, key, end) = self.live_window_bounds();
            if self.current_frame >= end {
                self.live_previewing = false;
                self.set_playing(false);
                self.seek_to_frame(key);
            }
        }
        self.render_current_frame_if_needed();
        self.sync_current_frame_meta();

        // ==================== TOP STUDIO HEADER BAR ====================
        egui::TopBottomPanel::top("top_bar")
            .exact_height(44.0)
            .frame(
                egui::Frame::none()
                    .fill(BG_PANEL)
                    .inner_margin(egui::Margin::symmetric(10.0, 6.0))
                    .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE)),
            )
            .show(ctx, |ui| {
                ui.horizontal_centered(|ui| {
                    egui::Frame::none()
                        .fill(ACCENT_CYAN_DIM)
                        .stroke(egui::Stroke::new(1.0_f32, ACCENT_CYAN))
                        .rounding(egui::Rounding::same(4.0))
                        .inner_margin(egui::Margin::symmetric(6.0, 2.0))
                        .show(ui, |ui| {
                            ui.label(
                                egui::RichText::new("SRAW Studio v0.11")
                                    .strong()
                                    .size(11.0)
                                    .color(ACCENT_CYAN),
                            );
                        });

                    if pill_button(ui, "素材库", self.show_library)
                        .on_hover_text("展开/收起左侧素材库与 DNG 挂载面板")
                        .clicked()
                    {
                        self.show_library = !self.show_library;
                    }

                    if self.sibling_clips.len() > 1 {
                        if pill_button(ui, "◀", false)
                            .on_hover_text("上一个片段 (PgUp)")
                            .clicked()
                        {
                            self.open_sibling(-1);
                        }
                        if pill_button(ui, "▶", false)
                            .on_hover_text("下一个片段 (PgDn)")
                            .clicked()
                        {
                            self.open_sibling(1);
                        }
                    }

                    if pill_button(ui, "打开", false).clicked() {
                        if let Some(p) = rfd::FileDialog::new()
                            .add_filter("Sony SRAW v3", &["sraw", "SRAW"])
                            .pick_file()
                        {
                            self.open_sraw(&p);
                        }
                    }
                    if pill_button(ui, "WAV", self.audio.is_some()).clicked() {
                        if let Some(p) = rfd::FileDialog::new()
                            .add_filter("WAV Audio", &["wav", "WAV"])
                            .pick_file()
                        {
                            self.open_wav(&p);
                        }
                    }
                    if pill_button(ui, "LUT", self.gpu.lut_loaded).clicked() {
                        if let Some(p) = rfd::FileDialog::new()
                            .add_filter("3D LUT", &["cube", "CUBE"])
                            .pick_file()
                        {
                            self.open_lut(&p);
                        }
                    }
                    ui.add_enabled_ui(self.meta.is_some(), |ui| {
                        if pill_button(
                            ui,
                            "导出",
                            self.show_export_window || self.export_job.is_some(),
                        )
                        .on_hover_text("批量导出 16-bit PNG 序列 / ProRes / H.265 10-bit")
                        .clicked()
                        {
                            self.show_export_window = !self.show_export_window;
                        }
                        let trim_active = self.trim_mode || self.trim_job.is_some();
                        let trim_btn = egui::Button::new(
                            egui::RichText::new("裁切")
                                .size(12.0)
                                .strong()
                                .color(if trim_active { BG_CANVAS } else { TEXT_PRIMARY }),
                        )
                        .fill(if trim_active { ACCENT_AMBER } else { BG_CARD })
                        .stroke(egui::Stroke::new(
                            1.0_f32,
                            if trim_active { ACCENT_AMBER } else { BORDER_SUBTLE },
                        ))
                        .rounding(5.0);
                        if ui
                            .add(trim_btn)
                            .on_hover_text("无损裁切头部/尾部以节省空间（逐帧精准 · 零画质损失）")
                            .clicked()
                        {
                            self.trim_mode = !self.trim_mode;
                            self.trim_confirm_overwrite = false;
                            if self.trim_mode && self.total_frames > 1 {
                                if self.in_point.is_none() {
                                    self.in_point = Some(0);
                                }
                                if self.out_point.is_none() {
                                    self.out_point = Some(self.total_frames - 1);
                                }
                                self.live_mode = false;
                                self.live_previewing = false;
                            }
                        }
                        let live_active = self.live_mode || self.live_job.is_some();
                        let live_btn = egui::Button::new(
                            egui::RichText::new("◎ Live")
                                .size(12.0)
                                .strong()
                                .color(if live_active { BG_CANVAS } else { ACCENT_CYAN }),
                        )
                        .fill(if live_active { ACCENT_CYAN } else { BG_CARD })
                        .stroke(egui::Stroke::new(
                            1.0_f32,
                            if live_active { ACCENT_CYAN } else { BORDER_SUBTLE },
                        ))
                        .rounding(5.0);
                        if ui
                            .add(live_btn)
                            .on_hover_text("一键导出 Live 实况图（拖动封面帧平移 3s 实况窗口）")
                            .clicked()
                        {
                            self.live_mode = !self.live_mode;
                            self.live_previewing = false;
                            if self.live_mode {
                                self.trim_mode = false;
                                self.live_key_frame = self.current_frame.min(self.total_frames.saturating_sub(1));
                            }
                        }
                    });

                    ui.separator();

                    if pill_button(ui, "适应", self.zoom_mode == ZoomMode::Fit).clicked() {
                        self.zoom_mode = ZoomMode::Fit;
                        self.pan_offset = egui::Vec2::ZERO;
                    }
                    if pill_button(
                        ui,
                        "100%",
                        self.zoom_mode == ZoomMode::Free && (self.zoom_scale - 1.0).abs() < 0.05,
                    )
                    .clicked()
                    {
                        self.zoom_mode = ZoomMode::Free;
                        self.zoom_scale = 1.0;
                        self.pan_offset = egui::Vec2::ZERO;
                    }
                    if pill_button(
                        ui,
                        "200%",
                        self.zoom_mode == ZoomMode::Free && (self.zoom_scale - 2.0).abs() < 0.05,
                    )
                    .clicked()
                    {
                        self.zoom_mode = ZoomMode::Free;
                        self.zoom_scale = 2.0;
                        self.pan_offset = egui::Vec2::ZERO;
                    }

                    ui.separator();

                    if pill_button(ui, "吸管WB", self.wb_picker_active)
                        .on_hover_text("点击画面中性灰区域自动校正白平衡 (W)")
                        .clicked()
                    {
                        self.wb_picker_active = !self.wb_picker_active;
                    }
                    if pill_button(ui, "A/B", self.params.ab_split_enabled)
                        .on_hover_text("分屏对比原始画面与调色效果 (B)")
                        .clicked()
                    {
                        self.toggle_ab_split();
                    }
                    if pill_button(
                        ui,
                        "伪彩",
                        self.params.overlay_mode == OverlayMode::FalseColor,
                    )
                    .on_hover_text("曝光伪彩色 IRE 监看 (C)")
                    .clicked()
                    {
                        self.params.overlay_mode =
                            if self.params.overlay_mode == OverlayMode::FalseColor {
                                OverlayMode::Off
                            } else {
                                OverlayMode::FalseColor
                            };
                    }
                    if pill_button(
                        ui,
                        "斑马",
                        self.params.overlay_mode == OverlayMode::Zebra,
                    )
                    .on_hover_text("95% IRE 高光过曝斑马纹 (Z)")
                    .clicked()
                    {
                        self.params.overlay_mode =
                            if self.params.overlay_mode == OverlayMode::Zebra {
                                OverlayMode::Off
                            } else {
                                OverlayMode::Zebra
                            };
                    }
                    if pill_button(ui, "峰值", self.params.focus_peaking > 0.01)
                        .on_hover_text("对焦峰值边缘高亮 (P)")
                        .clicked()
                    {
                        self.params.focus_peaking = if self.params.focus_peaking > 0.01 {
                            0.0
                        } else {
                            0.55
                        };
                    }
                    if pill_button(ui, "参数", self.show_frame_meta_hud)
                        .on_hover_text("显示/隐藏当前帧拍摄参数叠加 HUD (H)")
                        .clicked()
                    {
                        self.show_frame_meta_hud = !self.show_frame_meta_hud;
                    }

                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if pill_button(
                            ui,
                            if self.show_inspector { "收起" } else { "面板" },
                            self.show_inspector,
                        )
                        .on_hover_text("切换右侧面板 (Tab)")
                        .clicked()
                        {
                            self.show_inspector = !self.show_inspector;
                        }

                        if self.vfs_mount.is_mounted() {
                            if self.tray.is_active()
                                && pill_button(ui, "托盘", false)
                                    .on_hover_text("隐藏主窗口到系统托盘（不占任务栏，保持虚拟盘后台挂载）")
                                    .clicked()
                            {
                                self.hide_to_tray(ctx, true);
                            }
                            let mp = self
                                .vfs_mount
                                .mounted_point
                                .clone()
                                .unwrap_or_else(|| self.vfs_mount.mount_point.clone());
                            if ui
                                .add(
                                    egui::Button::new(
                                        egui::RichText::new(format!("● {} 已挂载", mp))
                                            .strong()
                                            .size(10.5)
                                            .color(ACCENT_GREEN),
                                    )
                                    .fill(ACCENT_GREEN_DIM)
                                    .stroke(egui::Stroke::new(1.0_f32, ACCENT_GREEN))
                                    .rounding(egui::Rounding::same(10.0)),
                                )
                                .on_hover_text("点击在文件管理器中打开虚拟 DNG 盘")
                                .clicked()
                            {
                                open_in_file_manager(&mp);
                            }
                        }

                        let (badge_txt, badge_col, badge_bg) = match self.pipeline_mode {
                            ColorPipelineMode::Builtin => (
                                self.params.color_mode.short_badge().to_string(),
                                ACCENT_AMBER,
                                egui::Color32::from_rgb(42, 34, 20),
                            ),
                            ColorPipelineMode::CubeLut => (
                                format!(
                                    "LUT · {}",
                                    self.cube_lut
                                        .as_ref()
                                        .map(|l| l.name.as_str())
                                        .unwrap_or("未加载")
                                ),
                                ACCENT_CYAN,
                                ACCENT_CYAN_DIM,
                            ),
                            ColorPipelineMode::AdobeProfile => (
                                format!(
                                    "ADOBE · {}",
                                    self.adobe_profile
                                        .as_ref()
                                        .map(|p| p.name.as_str())
                                        .unwrap_or("未加载")
                                ),
                                ACCENT_PURPLE,
                                ACCENT_PURPLE_DIM,
                            ),
                        };
                        egui::Frame::none()
                            .fill(badge_bg)
                            .stroke(egui::Stroke::new(1.0_f32, badge_col))
                            .rounding(egui::Rounding::same(4.0))
                            .inner_margin(egui::Margin::symmetric(5.0, 2.0))
                            .show(ui, |ui| {
                                ui.label(
                                    egui::RichText::new(badge_txt)
                                        .monospace()
                                        .size(10.0)
                                        .strong()
                                        .color(badge_col),
                                );
                            });

                        if let Some(m) = &self.meta {
                            let drop_str = if self.dropped_frames > 0 {
                                format!(" | Drop {}", self.dropped_frames)
                            } else {
                                String::new()
                            };
                            let render_tag = if self.gpu.is_software_adapter {
                                "SW软渲染"
                            } else {
                                "GPU"
                            };
                            let telem = format!(
                                "{:.1} FPS | {}x{} {} | {} {:.1}ms | IO {:.1}ms{}",
                                if self.playing { self.fps_est } else { 0.0 },
                                m.active_w,
                                m.active_h,
                                m.format_label(),
                                render_tag,
                                self.gpu.last_gpu_ms,
                                self.last_io_ms,
                                drop_str
                            );
                            ui.label(
                                egui::RichText::new(telem)
                                    .monospace()
                                    .size(10.5)
                                    .color(TEXT_SECONDARY),
                            );
                        } else {
                            ui.label(
                                egui::RichText::new(&self.gpu.adapter_name)
                                    .monospace()
                                    .size(10.5)
                                    .color(TEXT_MUTED),
                            );
                        }
                    });
                });
            });

        // ==================== LEFT CLIP LIBRARY & DNG MOUNT PANEL ====================
        self.draw_left_studio_panel(ctx);

        // ==================== BOTTOM STUDIO TRANSPORT BAR ====================
        let show_trim =
            self.trim_mode || self.trim_job.is_some() || self.last_trim_outcome.is_some();
        let show_live =
            self.live_mode || self.live_job.is_some() || self.last_live_outcome.is_some();
        let bottom_h = if show_trim || show_live { 164.0 } else { 82.0 };
        egui::TopBottomPanel::bottom("bottom_bar")
            .exact_height(bottom_h)
            .frame(
                egui::Frame::none()
                    .fill(BG_PANEL)
                    .inner_margin(egui::Margin::symmetric(14.0, 8.0))
                    .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE)),
            )
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    let tc = Self::format_timecode(self.current_frame, self.fps());
                    ui.label(
                        egui::RichText::new(tc)
                            .monospace()
                            .size(13.0)
                            .strong()
                            .color(ACCENT_CYAN),
                    );

                    ui.add_space(6.0);
                    let right_reserve = 92.0;
                    let w = (ui.available_width() - right_reserve).max(120.0);
                    let tl_h = if self.trim_mode || self.live_mode { 28.0 } else { 22.0 };
                    ui.allocate_ui(egui::vec2(w, tl_h), |ui| {
                        self.draw_pro_timeline(ui);
                    });

                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.label(
                            egui::RichText::new(format!(
                                "{} / {}",
                                if self.total_frames > 0 {
                                    self.current_frame + 1
                                } else {
                                    0
                                },
                                self.total_frames
                            ))
                            .monospace()
                            .size(11.5)
                            .color(TEXT_SECONDARY),
                        );
                    });
                });

                if self.live_mode || self.live_job.is_some() {
                    ui.add_space(6.0);
                    self.draw_live_bar(ui);
                } else if self.trim_mode || self.trim_job.is_some() {
                    ui.add_space(6.0);
                    self.draw_trim_bar(ui);
                } else if self.last_live_outcome.is_some() {
                    ui.add_space(6.0);
                    self.draw_live_bar(ui);
                } else if self.last_trim_outcome.is_some() {
                    ui.add_space(6.0);
                    self.draw_trim_bar(ui);
                }

                ui.add_space(5.0);

                ui.horizontal(|ui| {
                    if pill_button(ui, "|<", false)
                        .on_hover_text("跳至起点/入点 (Home)")
                        .clicked()
                    {
                        let (s, _) = self.active_bounds();
                        self.seek_to_frame(s);
                    }
                    if pill_button(ui, "<", false)
                        .on_hover_text("上一帧 (Left)")
                        .clicked()
                    {
                        self.set_playing(false);
                        self.seek_to_frame(self.current_frame.saturating_sub(1));
                    }

                    let play_txt = if self.playing { "暂停" } else { "播放" };
                    if pill_button(ui, play_txt, self.playing)
                        .on_hover_text("播放 / 暂停 (Space)")
                        .clicked()
                    {
                        let next = !self.playing;
                        self.set_playing(next);
                    }

                    if pill_button(ui, ">", false)
                        .on_hover_text("下一帧 (Right)")
                        .clicked()
                    {
                        self.set_playing(false);
                        self.seek_to_frame(self.current_frame + 1);
                    }
                    if pill_button(ui, "循环", self.loop_playback)
                        .on_hover_text("区间/全片循环开关 (R)")
                        .clicked()
                    {
                        self.loop_playback = !self.loop_playback;
                    }

                    ui.separator();

                    if pill_button(ui, "设I", self.in_point.is_some())
                        .on_hover_text("将当前帧设为入点 (I)")
                        .clicked()
                        && self.total_frames > 0
                    {
                        self.in_point = Some(self.current_frame);
                        if self.out_point.is_some_and(|o| o < self.current_frame) {
                            self.out_point = Some(self.current_frame);
                        }
                        self.trim_confirm_overwrite = false;
                    }
                    if pill_button(ui, "设O", self.out_point.is_some())
                        .on_hover_text("将当前帧设为出点 (O)")
                        .clicked()
                        && self.total_frames > 0
                    {
                        self.out_point = Some(self.current_frame);
                        if self.in_point.is_some_and(|inp| inp > self.current_frame) {
                            self.in_point = Some(self.current_frame);
                        }
                        self.trim_confirm_overwrite = false;
                    }
                    if (self.in_point.is_some() || self.out_point.is_some())
                        && pill_button(ui, "清IO", false)
                            .on_hover_text("清除出入点 (Alt+X)")
                            .clicked()
                    {
                        self.in_point = None;
                        self.out_point = None;
                        self.trim_confirm_overwrite = false;
                    }

                    ui.separator();

                    for &(lbl, spd) in &[("0.5x", 0.5), ("1x", 1.0), ("2x", 2.0)] {
                        if pill_button(ui, lbl, (self.speed - spd).abs() < 0.01).clicked() {
                            self.set_speed(spd);
                        }
                    }

                    ui.separator();

                    if pill_button(
                        ui,
                        if self.muted { "静音" } else { "音量" },
                        self.muted,
                    )
                    .on_hover_text("静音开关 (M)")
                    .clicked()
                    {
                        self.muted = !self.muted;
                        if let Some(a) = &self.audio {
                            a.set_muted(self.muted);
                        }
                    }
                    let mut vol = self.volume;
                    ui.spacing_mut().slider_width = 64.0;
                    if ui
                        .add(
                            egui::Slider::new(&mut vol, 0.0..=1.5)
                                .show_value(false)
                                .trailing_fill(true),
                        )
                        .changed()
                    {
                        self.volume = vol;
                        if let Some(a) = &self.audio {
                            a.set_volume(vol);
                        }
                    }

                    let mut cancel_export_clicked = false;
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if let Some(job) = &self.export_job {
                            if pill_button(ui, "取消", false).clicked() {
                                cancel_export_clicked = true;
                            }
                            let frac = job.fraction();
                            let stage = job.stage_text();
                            ui.add(
                                egui::ProgressBar::new(frac)
                                    .desired_width(240.0)
                                    .desired_height(16.0)
                                    .text(format!("{} ({:.0}%)", stage, frac * 100.0))
                                    .animate(true),
                            );
                        } else {
                            let status_col = if self.status_is_err {
                                ACCENT_RED
                            } else {
                                TEXT_SECONDARY
                            };
                            ui.label(
                                egui::RichText::new(&self.status_msg)
                                    .size(11.0)
                                    .color(status_col),
                            );
                        }
                    });
                    if cancel_export_clicked {
                        self.cancel_export();
                    }
                });
            });

        // ==================== RIGHT STUDIO INSPECTOR DOCK ====================
        self.draw_right_inspector_panel(ctx);

        // ==================== CENTRAL ZERO-COPY GPU VIEWPORT ====================
        let mut viewport_rendered = false;
        egui::CentralPanel::default()
            .frame(egui::Frame::none().fill(BG_CANVAS))
            .show(ctx, |ui| {
                let avail = ui.available_rect_before_wrap();

                if let Some((vid_w, vid_h)) = self.gpu.active_dimensions() {
                    let resp = ui.allocate_rect(avail, egui::Sense::click_and_drag());

                    if resp.hovered() {
                        let scroll_y = ctx.input(|i| i.smooth_scroll_delta.y);
                        if scroll_y.abs() > 0.5 {
                            if self.zoom_mode == ZoomMode::Fit {
                                let fit_s = (avail.width() / vid_w as f32)
                                    .min(avail.height() / vid_h as f32);
                                self.zoom_scale = fit_s;
                                self.zoom_mode = ZoomMode::Free;
                            }
                            let factor = (1.0 + scroll_y * 0.0025).clamp(0.8, 1.25);
                            self.zoom_scale = (self.zoom_scale * factor).clamp(0.1, 8.0);
                        }
                    }

                    let scale = match self.zoom_mode {
                        ZoomMode::Fit => {
                            ((avail.width() - 16.0).max(64.0) / vid_w as f32)
                                .min((avail.height() - 16.0).max(64.0) / vid_h as f32)
                        }
                        ZoomMode::Free => self.zoom_scale,
                    };
                    let disp_size = egui::vec2(vid_w as f32 * scale, vid_h as f32 * scale);
                    let img_rect =
                        egui::Rect::from_center_size(avail.center() + self.pan_offset, disp_size);

                    if !self.params.ab_split_enabled
                        || !ctx.input(|i| i.pointer.primary_down())
                        || resp.drag_stopped()
                    {
                        self.ab_split_dragging = false;
                    }

                    // Click WB sampling on Bayer sensor data
                    if self.wb_picker_active && resp.clicked() {
                        if let Some(pos) = resp.interact_pointer_pos() {
                            if img_rect.contains(pos) {
                                let uv_x = (pos.x - img_rect.left()) / img_rect.width();
                                let uv_y = (pos.y - img_rect.top()) / img_rect.height();
                                if let Some((temp, tint)) = self.gpu.sample_click_wb(uv_x, uv_y) {
                                    self.params.temp = temp;
                                    self.params.tint = tint;
                                    self.wb_picker_active = false;
                                    self.set_status(
                                        format!("吸管白平衡已校正: Temp {:+.2}, Tint {:+.2}", temp, tint),
                                        false,
                                    );
                                }
                            }
                        }
                    } else if resp.double_clicked() {
                        self.zoom_mode = ZoomMode::Fit;
                        self.pan_offset = egui::Vec2::ZERO;
                        self.ab_split_dragging = false;
                    } else if self.params.ab_split_enabled {
                        // A/B split mode: lock viewport position on primary click/drag so the image
                        // never drifts while adjusting the comparison divider.
                        let primary_pressed_here = resp.is_pointer_button_down_on()
                            && ctx.input(|i| i.pointer.primary_pressed());
                        if primary_pressed_here || resp.drag_started_by(egui::PointerButton::Primary)
                        {
                            self.ab_split_dragging = true;
                        }
                        if (self.ab_split_dragging
                            || resp.clicked_by(egui::PointerButton::Primary))
                            && img_rect.width() > 1.0
                        {
                            if let Some(pos) = resp
                                .interact_pointer_pos()
                                .or_else(|| ctx.input(|i| i.pointer.interact_pos()))
                            {
                                self.params.ab_split_x =
                                    ((pos.x - img_rect.left()) / img_rect.width()).clamp(0.02, 0.98);
                            }
                        }
                        // Allow middle/right button drag to pan when zoomed in during A/B comparison
                        if self.zoom_mode == ZoomMode::Free
                            && (resp.dragged_by(egui::PointerButton::Middle)
                                || resp.dragged_by(egui::PointerButton::Secondary))
                        {
                            self.pan_offset += resp.drag_delta();
                        }
                    } else if resp.dragged() && self.zoom_mode == ZoomMode::Free {
                        self.pan_offset += resp.drag_delta();
                    }

                    if self.wb_picker_active && resp.hovered() {
                        ctx.set_cursor_icon(egui::CursorIcon::Crosshair);
                    } else if self.params.ab_split_enabled
                        && (self.ab_split_dragging || resp.hovered())
                    {
                        ctx.set_cursor_icon(egui::CursorIcon::ResizeHorizontal);
                    }

                    // Render immediately if top bar, inspector, or viewport interaction modified params
                    // so A/B toggle/drag and grading sliders apply with zero-frame lag even when paused.
                    if self.render_current_frame_if_needed() {
                        viewport_rendered = true;
                    }
                    self.sync_current_frame_meta();

                    if let Some(tex_id) = if self.ai_preview_frame == Some(self.current_frame) {
                        self.ai_preview_tex_id
                            .or_else(|| self.gpu.active_texture_id(self.params.nr_enabled))
                    } else {
                        self.gpu.active_texture_id(self.params.nr_enabled)
                    } {
                        let painter = ui.painter_at(avail);
                        painter.image(
                            tex_id,
                            img_rect,
                            egui::Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0)),
                            egui::Color32::WHITE,
                        );
                        painter.rect_stroke(
                            img_rect,
                            0.0,
                            egui::Stroke::new(1.0_f32, egui::Color32::from_rgb(30, 34, 42)),
                        );

                        if self.wb_picker_active {
                            let banner = egui::Rect::from_min_size(
                                egui::pos2(avail.center().x - 140.0, avail.top() + 12.0),
                                egui::vec2(280.0, 24.0),
                            );
                            painter.rect_filled(banner, 5.0, egui::Color32::from_black_alpha(200));
                            painter.rect_stroke(
                                banner,
                                5.0,
                                egui::Stroke::new(1.0_f32, ACCENT_CYAN),
                            );
                            painter.text(
                                banner.center(),
                                egui::Align2::CENTER_CENTER,
                                "白平衡吸管已激活 · 点击画面中性灰区域校正",
                                egui::FontId::proportional(11.5),
                                ACCENT_CYAN,
                            );
                        }

                        if self.params.overlay_mode == OverlayMode::FalseColor {
                            let leg = egui::Rect::from_min_size(
                                egui::pos2(avail.left() + 12.0, avail.bottom() - 28.0),
                                egui::vec2(390.0, 20.0),
                            );
                            painter.rect_filled(leg, 4.0, egui::Color32::from_black_alpha(185));
                            painter.text(
                                leg.center(),
                                egui::Align2::CENTER_CENTER,
                                "IRE: 紫<3%  蓝<10%  绿41%(中灰)  粉55%(肤色)  黄>82%  红>=94%",
                                egui::FontId::proportional(10.5),
                                TEXT_PRIMARY,
                            );
                        }

                        if self.show_frame_meta_hud {
                            if let Some(ref fm) = self.current_frame_meta {
                                let line1 = fm.hud_summary();
                                let has_lens = !fm.lens_model.is_empty();
                                let line2 = if let Some(ref m) = self.meta {
                                    let mut sub = Vec::new();
                                    if has_lens {
                                        sub.push(fm.lens_model.clone());
                                    }
                                    if !m.datetime_str.is_empty() {
                                        sub.push(m.datetime_str.clone());
                                    }
                                    sub.push(format!(
                                        "{}×{} {:.2}p {} {}-bit",
                                        m.active_w,
                                        m.active_h,
                                        m.fps(),
                                        m.format_label(),
                                        m.bit_depth
                                    ));
                                    sub.join("  ·  ")
                                } else {
                                    String::new()
                                };
                                let main_text = if line1.is_empty() {
                                    format!("帧 #{} · 无相机拍摄参数 (P1)", fm.frame_idx + 1)
                                } else {
                                    line1
                                };
                                let g1 = painter.layout_no_wrap(
                                    main_text,
                                    egui::FontId::monospace(11.5),
                                    TEXT_PRIMARY,
                                );
                                let g2 = if !line2.is_empty() {
                                    Some(painter.layout_no_wrap(
                                        line2,
                                        egui::FontId::proportional(10.0),
                                        TEXT_SECONDARY,
                                    ))
                                } else {
                                    None
                                };
                                let box_w = g1
                                    .size()
                                    .x
                                    .max(g2.as_ref().map_or(0.0, |g| g.size().x))
                                    + 18.0;
                                let box_h = if g2.is_some() { 38.0 } else { 22.0 };
                                let bottom_pad =
                                    if self.params.overlay_mode == OverlayMode::FalseColor {
                                        34.0
                                    } else {
                                        10.0
                                    };
                                let hud_rect = egui::Rect::from_min_size(
                                    egui::pos2(avail.left() + 12.0, avail.bottom() - bottom_pad - box_h),
                                    egui::vec2(box_w.min(avail.width() - 24.0), box_h),
                                );
                                painter.rect_filled(
                                    hud_rect,
                                    5.0,
                                    egui::Color32::from_black_alpha(185),
                                );
                                painter.rect_stroke(
                                    hud_rect,
                                    5.0,
                                    egui::Stroke::new(1.0_f32, BORDER_SUBTLE),
                                );
                                painter.galley(
                                    egui::pos2(hud_rect.left() + 9.0, hud_rect.top() + 4.0),
                                    g1,
                                    TEXT_PRIMARY,
                                );
                                if let Some(g2) = g2 {
                                    painter.galley(
                                        egui::pos2(hud_rect.left() + 9.0, hud_rect.top() + 21.0),
                                        g2,
                                        TEXT_SECONDARY,
                                    );
                                }
                            }
                        }

                        if self.params.ab_split_enabled {
                            let sx = img_rect.left() + img_rect.width() * self.params.ab_split_x;
                            painter.line_segment(
                                [
                                    egui::pos2(sx, img_rect.top()),
                                    egui::pos2(sx, img_rect.bottom()),
                                ],
                                egui::Stroke::new(1.5_f32, ACCENT_AMBER),
                            );
                            let knob_c = egui::pos2(sx, img_rect.center().y);
                            painter.circle_filled(knob_c, 10.0, BG_PANEL);
                            painter.circle_stroke(
                                knob_c,
                                10.0,
                                egui::Stroke::new(1.5_f32, ACCENT_AMBER),
                            );
                            painter.text(
                                knob_c,
                                egui::Align2::CENTER_CENTER,
                                "<>",
                                egui::FontId::monospace(9.5),
                                ACCENT_AMBER,
                            );

                            let is_ai_ab = self.ai_preview_frame == Some(self.current_frame);
                            let left_text = if is_ai_ab {
                                if self.ai_preview_used_gpu_nr {
                                    "降噪前 (原图)"
                                } else {
                                    "AI 降噪前"
                                }
                            } else {
                                "RAW 原始"
                            };
                            let right_text = if is_ai_ab {
                                if self.ai_preview_used_gpu_nr {
                                    "联合降噪后"
                                } else {
                                    "AI 降噪后"
                                }
                            } else {
                                self.params.color_mode.short_badge()
                            };

                            let left_w = 108.0_f32;
                            let left_x = (sx - left_w - 10.0)
                                .clamp(img_rect.left() + 8.0, (img_rect.right() - left_w - 8.0).max(img_rect.left() + 8.0));
                            let left_lbl = egui::Rect::from_min_size(
                                egui::pos2(left_x, img_rect.top() + 12.0),
                                egui::vec2(left_w, 22.0),
                            );
                            painter.rect_filled(
                                left_lbl,
                                4.0,
                                egui::Color32::from_black_alpha(175),
                            );
                            painter.text(
                                left_lbl.center(),
                                egui::Align2::CENTER_CENTER,
                                left_text,
                                egui::FontId::proportional(11.0),
                                ACCENT_AMBER,
                            );

                            let right_w = 142.0_f32;
                            let right_x = (sx + 10.0)
                                .clamp(img_rect.left() + 8.0, (img_rect.right() - right_w - 8.0).max(img_rect.left() + 8.0));
                            let right_lbl = egui::Rect::from_min_size(
                                egui::pos2(right_x, img_rect.top() + 12.0),
                                egui::vec2(right_w, 22.0),
                            );
                            painter.rect_filled(
                                right_lbl,
                                4.0,
                                egui::Color32::from_black_alpha(175),
                            );
                            painter.text(
                                right_lbl.center(),
                                egui::Align2::CENTER_CENTER,
                                right_text,
                                egui::FontId::monospace(10.5),
                                ACCENT_CYAN,
                            );
                        }
                    }
                } else {
                    let card_w = 500.0;
                    let card_h = 250.0;
                    let card_rect =
                        egui::Rect::from_center_size(avail.center(), egui::vec2(card_w, card_h));
                    let p = ui.painter_at(avail);
                    p.rect_filled(card_rect, 12.0, BG_CARD);
                    p.rect_stroke(card_rect, 12.0, egui::Stroke::new(1.0_f32, BORDER_SUBTLE));

                    ui.allocate_new_ui(
                        egui::UiBuilder::new().max_rect(card_rect.shrink(24.0)),
                        |ui| {
                            ui.vertical_centered(|ui| {
                                ui.add_space(10.0);
                                ui.label(
                                    egui::RichText::new("SRAW Studio v0.11 — Sony A7 IV RAW Player")
                                        .size(20.0)
                                        .strong()
                                        .color(TEXT_PRIMARY),
                                );
                                ui.add_space(6.0);
                                ui.label(
                                    egui::RichText::new(
                                        "16-bit 浮点管线 · 纯 GPU 示波器/矢量图 · 流式 WAV · 批量 ProRes/H.265 导出",
                                    )
                                    .size(11.5)
                                    .color(ACCENT_AMBER),
                                );
                                ui.add_space(18.0);
                                if ui
                                    .add(
                                        egui::Button::new(
                                            egui::RichText::new("打开 .SRAW 素材文件")
                                                .size(13.5)
                                                .strong()
                                                .color(egui::Color32::WHITE),
                                        )
                                        .fill(ACCENT_CYAN_DIM)
                                        .stroke(egui::Stroke::new(1.0_f32, ACCENT_CYAN))
                                        .rounding(egui::Rounding::same(6.0))
                                        .min_size(egui::vec2(190.0, 36.0)),
                                    )
                                    .clicked()
                                {
                                    if let Some(path) = rfd::FileDialog::new()
                                        .add_filter("Sony SRAW v3", &["sraw", "SRAW"])
                                        .pick_file()
                                    {
                                        self.open_sraw(&path);
                                    }
                                }
                                ui.add_space(14.0);
                                ui.label(
                                    egui::RichText::new(
                                        "Space 播放 | J/K/L 穿梭 | I/O 出入点 | W 白平衡吸管 | P 对焦峰值\nC 伪彩 | Z 斑马纹 | N 降噪 | B 分屏 | PgUp/PgDn 切集 | Tab 面板",
                                    )
                                    .size(11.0)
                                    .color(TEXT_SECONDARY),
                                );
                            });
                        },
                    );
                }
            });

        self.draw_export_modal(ctx);
        self.draw_adobe_prompt_modal(ctx);

        let export_needs_pump = self.export_job.as_ref().is_some_and(|j| {
            !j.cancel.load(Ordering::Relaxed)
                && j.next_frame <= j.end_frame
                && j.frame_tx.is_some()
                && j.in_flight.load(Ordering::Relaxed) < 2
        });
        let live_needs_pump = self.live_job.as_ref().is_some_and(|j| {
            !j.cancel.load(Ordering::Relaxed)
                && j.next_frame <= j.end_frame
                && j.frame_tx.is_some()
                && j.in_flight.load(Ordering::Relaxed) < 2
        });

        let render_dirty = self.reader.is_some()
            && self.total_frames > 0
            && self.export_job.is_none()
            && self.live_job.is_none()
            && (self.last_rendered_frame != Some(self.current_frame)
                || self.params != self.last_rendered_params
                || self.scope_mode != self.last_rendered_scope_mode);

        if self.tray.is_hidden() {
            if export_needs_pump || live_needs_pump {
                ctx.request_repaint();
            } else if self.export_job.is_some()
                || self.live_job.is_some()
                || self.trim_job.is_some()
                || self.ai_preview_job.is_some()
                || self.vfs_mount.benchmark_running.load(Ordering::Relaxed)
            {
                ctx.request_repaint_after(std::time::Duration::from_millis(50));
            } else if self.vfs_mount.is_mounted() {
                ctx.request_repaint_after(std::time::Duration::from_millis(500));
            }
        } else if self.playing
            || export_needs_pump
            || live_needs_pump
            || render_dirty
            || (viewport_rendered && self.show_inspector && self.show_scopes)
        {
            ctx.request_repaint();
        } else if self.export_job.is_some()
            || self.live_job.is_some()
            || self.trim_job.is_some()
            || self.ai_preview_job.is_some()
            || self.vfs_mount.benchmark_running.load(Ordering::Relaxed)
        {
            ctx.request_repaint_after(std::time::Duration::from_millis(50));
        }
    }
}

fn fetch_neighbors(
    reader: &SrawPrefetchReader,
    f_idx: usize,
    total_frames: usize,
    window: u32,
) -> [Option<std::sync::Arc<Vec<u8>>>; 4] {
    let m1 = if f_idx > 0 {
        reader.get_frame(f_idx - 1).ok()
    } else {
        None
    };
    let p1 = if f_idx + 1 < total_frames {
        reader.get_frame(f_idx + 1).ok()
    } else {
        None
    };
    let (m2, p2) = if window >= 5 {
        let a = if f_idx >= 2 {
            reader.get_frame(f_idx - 2).ok()
        } else {
            None
        };
        let b = if f_idx + 2 < total_frames {
            reader.get_frame(f_idx + 2).ok()
        } else {
            None
        };
        (a, b)
    } else {
        (None, None)
    };
    [m1, p1, m2, p2]
}

fn save_rgb16_png(out_path: &Path, width: u32, height: u32, rgb16: &[u16]) -> Result<(), String> {
    let img: image::ImageBuffer<image::Rgb<u16>, Vec<u16>> =
        image::ImageBuffer::from_raw(width, height, rgb16.to_vec())
            .ok_or_else(|| "构造 16-bit PNG 缓冲失败".to_string())?;
    img.save(out_path)
        .map_err(|e| format!("保存 16-bit PNG 失败: {}", e))
}

#[cfg(test)]
mod tests {
    use super::CubeInputSpace;

    #[test]
    fn test_cube_input_space_filename_detection() {
        assert_eq!(
            CubeInputSpace::detect_from_filename("FYLib_FujiXF_Sony_SLog3_Gam3_ASTIA.cube"),
            Some(CubeInputSpace::SLog3SGamut3)
        );
        assert_eq!(
            CubeInputSpace::detect_from_filename("SLog3SGamut3.CineToLC-709.cube"),
            Some(CubeInputSpace::SLog3)
        );
        assert_eq!(
            CubeInputSpace::detect_from_filename("Sony_S-Log3_S-Gamut3_to_Rec709.cube"),
            Some(CubeInputSpace::SLog3SGamut3)
        );
        assert_eq!(
            CubeInputSpace::detect_from_filename("Film_Rec709_Look.cube"),
            Some(CubeInputSpace::Rec709)
        );
        assert_eq!(
            CubeInputSpace::detect_from_filename("ACES_Linear_to_709.cube"),
            Some(CubeInputSpace::LinearRaw)
        );
    }
}
