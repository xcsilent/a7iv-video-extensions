#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod adobe_profile;
mod ai_denoise;
mod app;
mod audio;
#[allow(dead_code)]
mod dng;
mod gpu;
#[allow(dead_code)]
mod gyro;
mod hw_encode;
mod live_photo;
mod lut;
mod sidecar;
mod sraw;
mod theme;
mod tray;
mod trim;
mod ui;
mod vfs_mount;

use app::SrawPlayerApp;
use eframe::egui;
use eframe::egui_wgpu::WgpuConfiguration;
use eframe::wgpu;
use std::path::PathBuf;
use std::sync::Arc;

fn load_app_icon() -> Option<egui::IconData> {
    const ICON_PNG: &[u8] = include_bytes!("../assets/sraw-studio-icon.png");
    let img = image::load_from_memory(ICON_PNG).ok()?.into_rgba8();
    let (width, height) = img.dimensions();
    Some(egui::IconData {
        rgba: img.into_raw(),
        width,
        height,
    })
}

fn main() -> eframe::Result<()> {
    // Write crash log (with backtrace) next to executable, falling back to temp dir if read-only
    std::panic::set_hook(Box::new(|info| {
        let bt = std::backtrace::Backtrace::force_capture();
        let msg = format!("SRAW Studio panic:\n{}\n\nBacktrace:\n{}\n", info, bt);
        eprintln!("{}", msg);
        let mut wrote = false;
        if let Ok(exe) = std::env::current_exe() {
            if let Some(dir) = exe.parent() {
                wrote = std::fs::write(dir.join("sraw_studio_crash.log"), &msg).is_ok();
            }
        }
        if !wrote {
            let _ = std::fs::write(std::env::temp_dir().join("sraw_studio_crash.log"), &msg);
        }
    }));

    let mut initial_file: Option<PathBuf> = None;
    let mut initial_adobe: Option<PathBuf> = None;
    let mut start_in_trim = false;
    let mut start_in_live = false;
    for arg in std::env::args().skip(1) {
        if arg == "--trim" {
            start_in_trim = true;
        } else if arg == "--live" {
            start_in_live = true;
        } else if let Some(rest) = arg.strip_prefix("--adobe=") {
            initial_adobe = Some(PathBuf::from(rest));
        } else if arg.starts_with("--") {
            eprintln!("Ignoring unrecognized flag: {}", arg);
        } else if initial_file.is_none() {
            initial_file = Some(PathBuf::from(arg));
        }
    }

    // Support DX12 / Vulkan / Metal first, while allowing GL/DX11 fallback on older GPUs.
    let wgpu_options = WgpuConfiguration {
        supported_backends: wgpu::Backends::all(),
        power_preference: wgpu::PowerPreference::HighPerformance,
        device_descriptor: Arc::new(|adapter| {
            let adapter_limits = adapter.limits();
            let mut limits = wgpu::Limits::downlevel_defaults().using_resolution(adapter_limits.clone());
            limits.max_storage_buffer_binding_size =
                adapter_limits.max_storage_buffer_binding_size;
            limits.max_buffer_size = adapter_limits.max_buffer_size;
            limits.max_texture_dimension_2d = adapter_limits.max_texture_dimension_2d;
            limits.max_texture_dimension_3d = adapter_limits.max_texture_dimension_3d;
            limits.max_storage_textures_per_shader_stage =
                adapter_limits.max_storage_textures_per_shader_stage.min(4);
            limits.max_storage_buffers_per_shader_stage =
                adapter_limits.max_storage_buffers_per_shader_stage.min(4);
            wgpu::DeviceDescriptor {
                label: Some("sraw_studio_device"),
                required_features: wgpu::Features::empty(),
                required_limits: limits,
                memory_hints: wgpu::MemoryHints::Performance,
            }
        }),
        ..Default::default()
    };

    let mut viewport = egui::ViewportBuilder::default()
        .with_title("SRAW Studio v0.11 — Sony A7 IV RAW Player & DNG Mounter")
        .with_inner_size([1560.0, 900.0])
        .with_min_inner_size([1060.0, 640.0])
        .with_drag_and_drop(true);
    if let Some(icon) = load_app_icon() {
        viewport = viewport.with_icon(Arc::new(icon));
    }

    let options = eframe::NativeOptions {
        viewport,
        renderer: eframe::Renderer::Wgpu,
        wgpu_options,
        ..Default::default()
    };

    eframe::run_native(
        "SRAW Studio",
        options,
        Box::new(move |cc| {
            let app = SrawPlayerApp::new(
                cc,
                initial_file,
                initial_adobe,
                start_in_trim,
                start_in_live,
            )?;
            Ok(Box::new(app))
        }),
    )
}
