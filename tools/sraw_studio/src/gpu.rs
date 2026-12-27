use crate::lut::{f16_to_f32, CubeLut3D};
use crate::sraw::SrawMetadata;
use bytemuck::{Pod, Zeroable};
use eframe::egui;
use eframe::egui_wgpu;
use eframe::wgpu;
use std::path::Path;
use std::sync::Arc;
use std::time::Instant;

pub const SCOPE_W: u32 = 256;
pub const SCOPE_H: u32 = 144;
const SC_TOTAL_U32: u32 = 148_480;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ColorMode {
    Rec709Filmic = 0,
    Rec709Standard = 1,
    DisplaySrgb = 2,
    SLog3 = 3,
    LinearRaw = 4,
    SLog3SGamut3 = 5,
}

impl ColorMode {
    pub fn label(&self) -> &'static str {
        match self {
            ColorMode::Rec709Filmic => "RAW -> Rec.709 (Filmic)",
            ColorMode::Rec709Standard => "RAW -> Rec.709 (Standard)",
            ColorMode::DisplaySrgb => "RAW -> sRGB",
            ColorMode::SLog3 => "RAW -> S-Log3 / S-Gamut3.Cine",
            ColorMode::LinearRaw => "RAW -> Linear (直通)",
            ColorMode::SLog3SGamut3 => "RAW -> S-Log3 / S-Gamut3",
        }
    }

    pub fn short_badge(&self) -> &'static str {
        match self {
            ColorMode::Rec709Filmic => "REC.709 FILMIC",
            ColorMode::Rec709Standard => "REC.709 STD",
            ColorMode::DisplaySrgb => "sRGB",
            ColorMode::SLog3 => "S-LOG3 · CINE",
            ColorMode::LinearRaw => "LINEAR RAW",
            ColorMode::SLog3SGamut3 => "S-LOG3 · GAM3",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OverlayMode {
    Off = 0,
    FalseColor = 1,
    Zebra = 2,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AspectMask {
    Off = 0,
    Ratio239 = 1,
    Ratio185 = 2,
    Ratio43 = 3,
    Ratio916 = 4,
    ActionSafe90 = 5,
}

impl AspectMask {
    pub fn label(&self) -> &'static str {
        match self {
            AspectMask::Off => "无遮罩",
            AspectMask::Ratio239 => "2.39:1 宽银幕",
            AspectMask::Ratio185 => "1.85:1 电影",
            AspectMask::Ratio43 => "4:3 复古",
            AspectMask::Ratio916 => "9:16 竖屏",
            AspectMask::ActionSafe90 => "90%/80% 安全框",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ScopeMode {
    Waveform = 0,
    Parade = 1,
    Histogram = 2,
    Vectorscope = 3,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct DecodeUniforms {
    width: u32,
    height: u32,
    rows_half: u32,
    cols_tile: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct GradeUniforms {
    active_w: i32,
    active_h: i32,
    quality: i32,
    rolloff: i32,

    black: f32,
    inv_hi: f32,
    exposure: f32,
    contrast: f32,

    highlights: f32,
    shadows: f32,
    temp: f32,
    tint: f32,

    saturation: f32,
    lut_strength: f32,
    lut_size: f32,
    ab_split_x: f32,

    lut_min_r: f32,
    lut_min_g: f32,
    lut_min_b: f32,
    color_mode: i32,

    lut_max_r: f32,
    lut_max_g: f32,
    lut_max_b: f32,
    overlay_mode: i32,

    hot_pixel_thresh: f32,
    vignette: f32,
    aspect_mask: i32,
    peaking_strength: f32,

    local_tone_strength: f32,
    ltm_texel_x: f32,
    ltm_texel_y: f32,
    highlight_recovery: i32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DenoiseMode {
    Off,
    Spatial,
    Temporal,
    Ai,
    Hybrid,
}

impl DenoiseMode {
    pub fn uses_gpu_nr(self) -> bool {
        matches!(self, Self::Spatial | Self::Temporal | Self::Hybrid)
    }

    pub fn uses_temporal(self) -> bool {
        matches!(self, Self::Temporal | Self::Hybrid)
    }

    pub fn uses_ai(self) -> bool {
        matches!(self, Self::Ai | Self::Hybrid)
    }
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct DenoiseUniforms {
    texel_x: f32,
    texel_y: f32,
    has_prev: i32,
    ref_mask: u32,

    chroma_nr: f32,
    luma_nr: f32,
    temporal_nr: f32,
    ab_split_x: f32,

    motion_thresh: f32,
    _pad0: f32,
    _pad1: f32,
    _pad2: f32,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct ScopeUniforms {
    mode: u32,
    _p0: u32,
    _p1: u32,
    _p2: u32,
}

#[derive(Debug, Clone, PartialEq)]
pub struct GradingParams {
    pub color_mode: ColorMode,
    pub overlay_mode: OverlayMode,
    pub aspect_mask: AspectMask,
    pub exposure: f32,
    pub contrast: f32,
    pub highlights: f32,
    pub shadows: f32,
    pub local_tone_strength: f32,
    pub highlight_recovery: bool,
    /// Runtime-only flag set when `AdobeProfile` (DCP) is active so shader bypasses
    /// gamut compression & sensor highlight recovery, preserving exact `INV_SHADER_CAM_TO_REC709`.
    pub bypass_dcp_preprocessing: bool,
    pub temp: f32,
    pub tint: f32,
    pub saturation: f32,
    pub hot_pixel_thresh: f32,
    pub vignette: f32,
    pub focus_peaking: f32,
    pub soft_rolloff: bool,
    pub full_res_demosaic: bool,
    pub nr_enabled: bool,
    pub denoise_mode: DenoiseMode,
    pub temporal_window: u32,
    pub motion_thresh: f32,
    pub ai_strength: f32,
    pub chroma_nr: f32,
    pub luma_nr: f32,
    pub temporal_nr: f32,
    pub lut_strength: f32,
    pub ab_split_enabled: bool,
    pub ab_split_x: f32,
}

impl Default for GradingParams {
    fn default() -> Self {
        Self {
            color_mode: ColorMode::Rec709Filmic,
            overlay_mode: OverlayMode::Off,
            aspect_mask: AspectMask::Off,
            exposure: 0.0,
            contrast: 0.0,
            highlights: 0.0,
            shadows: 0.0,
            local_tone_strength: 0.65,
            highlight_recovery: true,
            bypass_dcp_preprocessing: false,
            temp: 0.0,
            tint: 0.0,
            saturation: 1.0,
            hot_pixel_thresh: 0.0,
            vignette: 0.0,
            focus_peaking: 0.0,
            soft_rolloff: true,
            full_res_demosaic: true,
            nr_enabled: false,
            denoise_mode: DenoiseMode::Off,
            temporal_window: 3,
            motion_thresh: 0.40,
            ai_strength: 0.75,
            chroma_nr: 0.55,
            luma_nr: 0.25,
            temporal_nr: 0.55,
            lut_strength: 1.0,
            ab_split_enabled: false,
            ab_split_x: 0.5,
        }
    }
}

struct ClipResources {
    width: u32,
    height: u32,
    active_w: u32,
    active_h: u32,
    is_raw16: bool,
    black: f32,
    inv_hi: f32,

    raw_bufs: [wgpu::Buffer; 3],
    raw_buf_size: u64,
    ring_idx: usize,

    bayer_tex: wgpu::Texture,
    bayer_view: wgpu::TextureView,

    cur_tex: wgpu::Texture,
    cur_view: wgpu::TextureView,

    disp_tex: wgpu::Texture,
    disp_view: wgpu::TextureView,

    _present_tex: wgpu::Texture,
    present_view: wgpu::TextureView,
    present_egui_id: egui::TextureId,

    _hist_tex: [wgpu::Texture; 2],
    hist_views: [wgpu::TextureView; 2],
    hist_idx: usize,
    has_prev: bool,
    last_decoded_frame: Option<usize>,

    // Lazily allocated only when multi-frame temporal NR (Scheme C / Hybrid B+C) is active.
    // Saves ~265 MB VRAM at 4K and ~1.05 GB VRAM at 7K (33MP) when off.
    ref_pool: Option<([wgpu::Texture; 4], [wgpu::TextureView; 4])>,

    // Lazily allocated 1/4-res R16Float ping-pong pair for Phase 2 Local Tone Mapping (~2 MB at 4K / ~7.8 MB at 7K).
    ltm_pool: Option<LtmResources>,

    // Lazily allocated persistent staging buffer reused across batch video / Live exports
    export_readback: Option<(wgpu::Buffer, u32)>,

    ai_tex: wgpu::Texture,
    ai_egui_id: egui::TextureId,

    _dec_uniform_buf: wgpu::Buffer,
    dec_bind_groups: [wgpu::BindGroup; 3],
    grade_bind_group: wgpu::BindGroup,
    denoise_bind_groups: [wgpu::BindGroup; 2],
    scope_bg_cur: wgpu::BindGroup,
    scope_bg_disp: wgpu::BindGroup,
    overlay_bg_cur: wgpu::BindGroup,
    overlay_bg_disp: wgpu::BindGroup,
}

struct LtmResources {
    width: u32,
    height: u32,
    _luma_a_tex: wgpu::Texture,
    luma_a_view: wgpu::TextureView,
    _luma_b_tex: wgpu::Texture,
    luma_b_view: wgpu::TextureView,
    ds_bg: wgpu::BindGroup,
    bf_h_bg: wgpu::BindGroup,
    bf_v_bg: wgpu::BindGroup,
}

pub struct GpuPipeline {
    device: Arc<wgpu::Device>,
    queue: Arc<wgpu::Queue>,
    pub adapter_name: String,
    pub backend_name: String,
    pub is_software_adapter: bool,

    rdc6_pipeline: wgpu::ComputePipeline,
    raw16_pipeline: wgpu::ComputePipeline,
    decode_bgl: wgpu::BindGroupLayout,

    ltm_ds_pipeline: wgpu::RenderPipeline,
    ltm_ds_bgl: wgpu::BindGroupLayout,
    ltm_bf_h_pipeline: wgpu::RenderPipeline,
    ltm_bf_v_pipeline: wgpu::RenderPipeline,
    ltm_bf_bgl: wgpu::BindGroupLayout,

    grade_pipeline: wgpu::RenderPipeline,
    grade_bgl: wgpu::BindGroupLayout,
    grade_uniform_buf: wgpu::Buffer,

    denoise_pipeline: wgpu::RenderPipeline,
    denoise_bgl: wgpu::BindGroupLayout,
    denoise_uniform_buf: wgpu::Buffer,

    overlay_pipeline: wgpu::RenderPipeline,
    overlay_bgl: wgpu::BindGroupLayout,

    scope_blit_pipeline: wgpu::RenderPipeline,
    scope_blit_bgl: wgpu::BindGroupLayout,
    _scope_in_tex: wgpu::Texture,
    scope_in_view: wgpu::TextureView,

    scope_clear_pipeline: wgpu::ComputePipeline,
    scope_accum_pipeline: wgpu::ComputePipeline,
    scope_render_pipeline: wgpu::ComputePipeline,
    scope_cs_bg: wgpu::BindGroup,
    scope_uniform_buf: wgpu::Buffer,
    _scope_accum_buf: wgpu::Buffer,
    _scope_out_tex: wgpu::Texture,
    pub scope_egui_id: egui::TextureId,

    linear_sampler: wgpu::Sampler,
    _dummy_ref_tex: wgpu::Texture,
    dummy_ref_view: wgpu::TextureView,

    _lut_tex: wgpu::Texture,
    lut_view: wgpu::TextureView,
    pub lut_name: String,
    pub lut_size: u32,
    pub lut_loaded: bool,
    lut_domain_min: [f32; 3],
    lut_domain_max: [f32; 3],

    clip: Option<ClipResources>,
    pub last_gpu_ms: f32,
}

impl GpuPipeline {
    pub fn new(render_state: &egui_wgpu::RenderState) -> Self {
        let device = Arc::clone(&render_state.device);
        let queue = Arc::clone(&render_state.queue);
        let adapter_info = render_state.adapter.get_info();
        let adapter_name = adapter_info.name.clone();
        let backend_name = format!("{:?}", adapter_info.backend);
        let name_lc = adapter_name.to_lowercase();
        let is_software_adapter = adapter_info.device_type == wgpu::DeviceType::Cpu
            || name_lc.contains("llvmpipe")
            || name_lc.contains("swiftshader")
            || name_lc.contains("basic render driver")
            || name_lc.contains("warp");

        let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("sraw_shaders"),
            source: wgpu::ShaderSource::Wgsl(include_str!("shaders.wgsl").into()),
        });

        let linear_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("linear_clamp_sampler"),
            address_mode_u: wgpu::AddressMode::ClampToEdge,
            address_mode_v: wgpu::AddressMode::ClampToEdge,
            address_mode_w: wgpu::AddressMode::ClampToEdge,
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            mipmap_filter: wgpu::FilterMode::Nearest,
            ..Default::default()
        });

        // --- Pass 0: Decode (RDC6 & RAW16) ---
        let decode_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("decode_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::StorageTexture {
                        access: wgpu::StorageTextureAccess::WriteOnly,
                        format: wgpu::TextureFormat::R32Uint,
                        view_dimension: wgpu::TextureViewDimension::D2,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
            ],
        });
        let decode_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("decode_pl"),
            bind_group_layouts: &[&decode_bgl],
            push_constant_ranges: &[],
        });
        let rdc6_pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some("rdc6_pipeline"),
            layout: Some(&decode_pl),
            module: &shader,
            entry_point: "rdc6_main",
            compilation_options: Default::default(),
            cache: None,
        });
        let raw16_pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some("raw16_pipeline"),
            layout: Some(&decode_pl),
            module: &shader,
            entry_point: "raw16_main",
            compilation_options: Default::default(),
            cache: None,
        });

        // --- Pass 1: Demosaic + Grade + 16F 3D LUT -> Rgba16Float ---
        let grade_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("grade_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Uint,
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D3,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
            ],
        });
        let grade_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("grade_pl"),
            bind_group_layouts: &[&grade_bgl],
            push_constant_ranges: &[],
        });
        let grade_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("grade_pipeline"),
            layout: Some(&grade_pl),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: "fs_quad_vert",
                buffers: &[],
                compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: "grade_frag",
                targets: &[Some(wgpu::ColorTargetState {
                    format: wgpu::TextureFormat::Rgba16Float,
                    blend: None,
                    write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState::default(),
            depth_stencil: None,
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });
        let grade_uniform_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("grade_uniform_buf"),
            size: std::mem::size_of::<GradeUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });

        // --- Pass 0.5: 1/4-Res Edge-Preserving Local Tone Mapping (R16Float) ---
        let ltm_ds_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("ltm_ds_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Uint,
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
            ],
        });
        let ltm_ds_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("ltm_ds_pl"),
            bind_group_layouts: &[&ltm_ds_bgl],
            push_constant_ranges: &[],
        });
        let ltm_ds_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("ltm_ds_pipeline"),
            layout: Some(&ltm_ds_pl),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: "fs_quad_vert",
                buffers: &[],
                compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: "luma_downsample_frag",
                targets: &[Some(wgpu::ColorTargetState {
                    format: wgpu::TextureFormat::R16Float,
                    blend: None,
                    write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState::default(),
            depth_stencil: None,
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        let ltm_bf_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("ltm_bf_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 10,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 11,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });
        let ltm_bf_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("ltm_bf_pl"),
            bind_group_layouts: &[&ltm_bf_bgl],
            push_constant_ranges: &[],
        });
        let make_ltm_bf = |label: &str, entry: &str| {
            device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some(label),
                layout: Some(&ltm_bf_pl),
                vertex: wgpu::VertexState {
                    module: &shader,
                    entry_point: "fs_quad_vert",
                    buffers: &[],
                    compilation_options: Default::default(),
                },
                fragment: Some(wgpu::FragmentState {
                    module: &shader,
                    entry_point: entry,
                    targets: &[Some(wgpu::ColorTargetState {
                        format: wgpu::TextureFormat::R16Float,
                        blend: None,
                        write_mask: wgpu::ColorWrites::ALL,
                    })],
                    compilation_options: Default::default(),
                }),
                primitive: wgpu::PrimitiveState::default(),
                depth_stencil: None,
                multisample: wgpu::MultisampleState::default(),
                multiview: None,
                cache: None,
            })
        };
        let ltm_bf_h_pipeline = make_ltm_bf("ltm_bf_h_pipeline", "bilateral_h_frag");
        let ltm_bf_v_pipeline = make_ltm_bf("ltm_bf_v_pipeline", "bilateral_v_frag");

        // --- Pass 2: 3-Layer MRT Denoise -> Rgba16Float ---
        let denoise_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("denoise_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 5,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 6,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 7,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
            ],
        });
        let denoise_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("denoise_pl"),
            bind_group_layouts: &[&denoise_bgl],
            push_constant_ranges: &[],
        });
        let denoise_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("denoise_pipeline"),
            layout: Some(&denoise_pl),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: "fs_quad_vert",
                buffers: &[],
                compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: "denoise_frag",
                targets: &[
                    Some(wgpu::ColorTargetState {
                        format: wgpu::TextureFormat::Rgba16Float,
                        blend: None,
                        write_mask: wgpu::ColorWrites::ALL,
                    }),
                    Some(wgpu::ColorTargetState {
                        format: wgpu::TextureFormat::Rgba16Float,
                        blend: None,
                        write_mask: wgpu::ColorWrites::ALL,
                    }),
                ],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState::default(),
            depth_stencil: None,
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });
        let denoise_uniform_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("denoise_uniform_buf"),
            size: std::mem::size_of::<DenoiseUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });

        // --- Pass 5: Post-Denoise Display Overlay + 8-bit IGN Dithering ---
        let overlay_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("overlay_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
            ],
        });
        let overlay_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("overlay_pl"),
            bind_group_layouts: &[&overlay_bgl],
            push_constant_ranges: &[],
        });
        let overlay_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("overlay_pipeline"),
            layout: Some(&overlay_pl),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: "fs_quad_vert",
                buffers: &[],
                compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: "overlay_frag",
                targets: &[Some(wgpu::ColorTargetState {
                    format: wgpu::TextureFormat::Rgba8UnormSrgb,
                    blend: None,
                    write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState::default(),
            depth_stencil: None,
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        // --- Pass 3: Scope Downsample Blit (256x144) ---
        let scope_blit_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("scope_blit_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });
        let scope_blit_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("scope_blit_pl"),
            bind_group_layouts: &[&scope_blit_bgl],
            push_constant_ranges: &[],
        });
        let scope_blit_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("scope_blit_pipeline"),
            layout: Some(&scope_blit_pl),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: "fs_quad_vert",
                buffers: &[],
                compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: "scope_blit_frag",
                targets: &[Some(wgpu::ColorTargetState {
                    format: wgpu::TextureFormat::Rgba8Unorm,
                    blend: None,
                    write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState::default(),
            depth_stencil: None,
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        let scope_in_tex = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("scope_in_tex"),
            size: wgpu::Extent3d {
                width: SCOPE_W,
                height: SCOPE_H,
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba8Unorm,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let scope_in_view = scope_in_tex.create_view(&Default::default());

        // --- Pass 4: Pure GPU Compute Scopes (Zero CPU Readback) ---
        let scope_out_tex = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("scope_out_tex"),
            size: wgpu::Extent3d {
                width: SCOPE_W,
                height: SCOPE_H,
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba8Unorm,
            usage: wgpu::TextureUsages::STORAGE_BINDING | wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let scope_out_view = scope_out_tex.create_view(&Default::default());

        let mut renderer = render_state.renderer.write();
        let scope_egui_id = renderer.register_native_texture(
            &device,
            &scope_out_view,
            wgpu::FilterMode::Linear,
        );
        drop(renderer);

        let scope_accum_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("scope_accum_buf"),
            size: (SC_TOTAL_U32 as u64) * 4,
            usage: wgpu::BufferUsages::STORAGE,
            mapped_at_creation: false,
        });
        let scope_uniform_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("scope_uniform_buf"),
            size: std::mem::size_of::<ScopeUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });

        let scope_cs_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("scope_cs_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: false },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::StorageTexture {
                        access: wgpu::StorageTextureAccess::WriteOnly,
                        format: wgpu::TextureFormat::Rgba8Unorm,
                        view_dimension: wgpu::TextureViewDimension::D2,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
            ],
        });
        let scope_cs_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("scope_cs_pl"),
            bind_group_layouts: &[&scope_cs_bgl],
            push_constant_ranges: &[],
        });
        let scope_clear_pipeline =
            device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("scope_clear_pipeline"),
                layout: Some(&scope_cs_pl),
                module: &shader,
                entry_point: "scope_clear_cs",
                compilation_options: Default::default(),
                cache: None,
            });
        let scope_accum_pipeline =
            device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("scope_accum_pipeline"),
                layout: Some(&scope_cs_pl),
                module: &shader,
                entry_point: "scope_accum_cs",
                compilation_options: Default::default(),
                cache: None,
            });
        let scope_render_pipeline =
            device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("scope_render_pipeline"),
                layout: Some(&scope_cs_pl),
                module: &shader,
                entry_point: "scope_render_cs",
                compilation_options: Default::default(),
                cache: None,
            });

        let scope_cs_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("scope_cs_bg"),
            layout: &scope_cs_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: scope_accum_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(&scope_in_view),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::TextureView(&scope_out_view),
                },
                wgpu::BindGroupEntry {
                    binding: 3,
                    resource: scope_uniform_buf.as_entire_binding(),
                },
            ],
        });

        let dummy_ref_tex = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("dummy_1x1_rgba16f"),
            size: wgpu::Extent3d {
                width: 1,
                height: 1,
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba16Float,
            usage: wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let dummy_ref_view = dummy_ref_tex.create_view(&Default::default());

        let identity_lut = CubeLut3D::identity(17);
        let (lut_tex, lut_view) = Self::upload_lut_texture(&device, &queue, &identity_lut);

        Self {
            device,
            queue,
            adapter_name,
            backend_name,
            is_software_adapter,
            rdc6_pipeline,
            raw16_pipeline,
            decode_bgl,
            ltm_ds_pipeline,
            ltm_ds_bgl,
            ltm_bf_h_pipeline,
            ltm_bf_v_pipeline,
            ltm_bf_bgl,
            grade_pipeline,
            grade_bgl,
            grade_uniform_buf,
            denoise_pipeline,
            denoise_bgl,
            denoise_uniform_buf,
            overlay_pipeline,
            overlay_bgl,
            scope_blit_pipeline,
            scope_blit_bgl,
            _scope_in_tex: scope_in_tex,
            scope_in_view,
            scope_clear_pipeline,
            scope_accum_pipeline,
            scope_render_pipeline,
            scope_cs_bg,
            scope_uniform_buf,
            _scope_accum_buf: scope_accum_buf,
            _scope_out_tex: scope_out_tex,
            scope_egui_id,
            linear_sampler,
            _dummy_ref_tex: dummy_ref_tex,
            dummy_ref_view,
            _lut_tex: lut_tex,
            lut_view,
            lut_name: "None".into(),
            lut_size: identity_lut.size,
            lut_loaded: false,
            lut_domain_min: identity_lut.domain_min,
            lut_domain_max: identity_lut.domain_max,
            clip: None,
            last_gpu_ms: 0.0,
        }
    }

    fn upload_lut_texture(
        device: &wgpu::Device,
        queue: &wgpu::Queue,
        lut: &CubeLut3D,
    ) -> (wgpu::Texture, wgpu::TextureView) {
        let size = wgpu::Extent3d {
            width: lut.size,
            height: lut.size,
            depth_or_array_layers: lut.size,
        };
        let tex = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("lut_3d_tex_16f"),
            size,
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D3,
            format: wgpu::TextureFormat::Rgba16Float,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        queue.write_texture(
            wgpu::ImageCopyTexture {
                texture: &tex,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            bytemuck::cast_slice(&lut.rgba16f),
            wgpu::ImageDataLayout {
                offset: 0,
                bytes_per_row: Some(lut.size * 8), // 4 * u16 = 8 bytes/texel
                rows_per_image: Some(lut.size),
            },
            size,
        );
        let view = tex.create_view(&Default::default());
        (tex, view)
    }

    pub fn set_lut(&mut self, lut: Option<CubeLut3D>) {
        match lut {
            Some(l) => {
                let (tex, view) = Self::upload_lut_texture(&self.device, &self.queue, &l);
                self._lut_tex = tex;
                self.lut_view = view;
                self.lut_name = l.name;
                self.lut_size = l.size;
                self.lut_domain_min = l.domain_min;
                self.lut_domain_max = l.domain_max;
                self.lut_loaded = true;
            }
            None => {
                let id = CubeLut3D::identity(17);
                let (tex, view) = Self::upload_lut_texture(&self.device, &self.queue, &id);
                self._lut_tex = tex;
                self.lut_view = view;
                self.lut_name = "None".into();
                self.lut_size = id.size;
                self.lut_domain_min = id.domain_min;
                self.lut_domain_max = id.domain_max;
                self.lut_loaded = false;
            }
        }
        if let Some(clip) = &mut self.clip {
            let base_luma_view = clip
                .ltm_pool
                .as_ref()
                .map(|p| &p.luma_a_view)
                .unwrap_or(&self.dummy_ref_view);
            clip.grade_bind_group = Self::build_grade_bind_group(
                &self.device,
                &self.grade_bgl,
                &clip.bayer_view,
                &self.lut_view,
                &self.linear_sampler,
                &self.grade_uniform_buf,
                base_luma_view,
            );
        }
    }

    pub fn prepare_clip(
        &mut self,
        render_state: &egui_wgpu::RenderState,
        meta: &SrawMetadata,
        max_payload_bytes: usize,
    ) -> Result<(), String> {
        let limits = self.device.limits();
        let max_dim = limits.max_texture_dimension_2d;
        if meta.width > max_dim
            || meta.height > max_dim
            || meta.active_w > max_dim
            || meta.active_h > max_dim
        {
            return Err(format!(
                "素材分辨率 {}x{} 超出当前 GPU 最大纹理限制 ({})",
                meta.width, meta.height, max_dim
            ));
        }

        let is_raw16 = meta.is_raw16();
        let expected_raw_bytes = if is_raw16 {
            (meta.width as usize)
                .saturating_mul(meta.height as usize)
                .saturating_mul(2)
        } else {
            ((meta.width as usize + 63) / 64)
                .saturating_mul((meta.height as usize + 1) / 2)
                .saturating_mul(128)
        };
        let buf_size = ((max_payload_bytes.max(expected_raw_bytes).max(128) + 255) & !255) as u64;
        if buf_size > limits.max_storage_buffer_binding_size as u64
            || buf_size > limits.max_buffer_size
        {
            return Err(format!(
                "单帧原始缓冲大小 ({:.1} MB) 超出当前 GPU Storage Buffer 限制 ({:.1} MB)",
                buf_size as f64 / (1024.0 * 1024.0),
                limits.max_storage_buffer_binding_size as f64 / (1024.0 * 1024.0)
            ));
        }

        if let Some(old) = self.clip.take() {
            let mut renderer = render_state.renderer.write();
            renderer.free_texture(&old.present_egui_id);
            renderer.free_texture(&old.ai_egui_id);
        }

        let make_raw_buf = |i: usize| {
            self.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(&format!("raw_ring_{}", i)),
                size: buf_size,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            })
        };
        let raw_bufs = [make_raw_buf(0), make_raw_buf(1), make_raw_buf(2)];

        let bayer_tex = self.device.create_texture(&wgpu::TextureDescriptor {
            label: Some("bayer_tex"),
            size: wgpu::Extent3d {
                width: meta.width.max(2),
                height: meta.height.max(2),
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::R32Uint,
            usage: wgpu::TextureUsages::STORAGE_BINDING
                | wgpu::TextureUsages::TEXTURE_BINDING
                | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        });
        let bayer_view = bayer_tex.create_view(&Default::default());

        let make_rgba16f_tex = |label: &str| {
            self.device.create_texture(&wgpu::TextureDescriptor {
                label: Some(label),
                size: wgpu::Extent3d {
                    width: meta.active_w.max(2),
                    height: meta.active_h.max(2),
                    depth_or_array_layers: 1,
                },
                mip_level_count: 1,
                sample_count: 1,
                dimension: wgpu::TextureDimension::D2,
                format: wgpu::TextureFormat::Rgba16Float,
                usage: wgpu::TextureUsages::RENDER_ATTACHMENT
                    | wgpu::TextureUsages::TEXTURE_BINDING
                    | wgpu::TextureUsages::COPY_SRC,
                view_formats: &[],
            })
        };

        let cur_tex = make_rgba16f_tex("cur_tex_16f");
        let cur_view = cur_tex.create_view(&Default::default());
        let disp_tex = make_rgba16f_tex("disp_tex_16f");
        let disp_view = disp_tex.create_view(&Default::default());
        let hist0 = make_rgba16f_tex("hist_tex_0");
        let hist1 = make_rgba16f_tex("hist_tex_1");
        let hist_views = [
            hist0.create_view(&Default::default()),
            hist1.create_view(&Default::default()),
        ];

        // Temporal reference textures (ref_tex_m1..p2) are allocated lazily on demand.

        let present_tex = self.device.create_texture(&wgpu::TextureDescriptor {
            label: Some("present_tex_rgba8_srgb"),
            size: wgpu::Extent3d {
                width: meta.active_w.max(2),
                height: meta.active_h.max(2),
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba8UnormSrgb,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let present_view = present_tex.create_view(&Default::default());

        let ai_tex = self.device.create_texture(&wgpu::TextureDescriptor {
            label: Some("ai_preview_rgba8_srgb"),
            size: wgpu::Extent3d {
                width: meta.active_w.max(2),
                height: meta.active_h.max(2),
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba8UnormSrgb,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        let ai_view = ai_tex.create_view(&Default::default());

        let mut renderer = render_state.renderer.write();
        let present_egui_id =
            renderer.register_native_texture(&self.device, &present_view, wgpu::FilterMode::Linear);
        let ai_egui_id =
            renderer.register_native_texture(&self.device, &ai_view, wgpu::FilterMode::Linear);
        drop(renderer);

        let dec_u = DecodeUniforms {
            width: meta.width,
            height: meta.height,
            rows_half: (meta.height + 1) / 2,
            cols_tile: (meta.width + 63) / 64,
        };
        let dec_uniform_buf = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("dec_uniform_buf"),
            size: std::mem::size_of::<DecodeUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        self.queue
            .write_buffer(&dec_uniform_buf, 0, bytemuck::bytes_of(&dec_u));

        let make_dec_bg = |i: usize| {
            self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(&format!("dec_bg_{}", i)),
                layout: &self.decode_bgl,
                entries: &[
                    wgpu::BindGroupEntry {
                        binding: 0,
                        resource: raw_bufs[i].as_entire_binding(),
                    },
                    wgpu::BindGroupEntry {
                        binding: 1,
                        resource: wgpu::BindingResource::TextureView(&bayer_view),
                    },
                    wgpu::BindGroupEntry {
                        binding: 2,
                        resource: dec_uniform_buf.as_entire_binding(),
                    },
                ],
            })
        };
        let dec_bind_groups = [make_dec_bg(0), make_dec_bg(1), make_dec_bg(2)];

        let grade_bind_group = Self::build_grade_bind_group(
            &self.device,
            &self.grade_bgl,
            &bayer_view,
            &self.lut_view,
            &self.linear_sampler,
            &self.grade_uniform_buf,
            &self.dummy_ref_view,
        );

        let denoise_bind_groups = Self::build_denoise_bind_groups(
            &self.device,
            &self.denoise_bgl,
            &cur_view,
            &hist_views,
            &self.linear_sampler,
            &self.denoise_uniform_buf,
            [
                &self.dummy_ref_view,
                &self.dummy_ref_view,
                &self.dummy_ref_view,
                &self.dummy_ref_view,
            ],
        );

        let make_scope_bg = |view: &wgpu::TextureView, label: &str| {
            self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(label),
                layout: &self.scope_blit_bgl,
                entries: &[
                    wgpu::BindGroupEntry {
                        binding: 0,
                        resource: wgpu::BindingResource::TextureView(view),
                    },
                    wgpu::BindGroupEntry {
                        binding: 1,
                        resource: wgpu::BindingResource::Sampler(&self.linear_sampler),
                    },
                ],
            })
        };
        let scope_bg_cur = make_scope_bg(&cur_view, "scope_bg_cur");
        let scope_bg_disp = make_scope_bg(&disp_view, "scope_bg_disp");

        let make_overlay_bg = |view: &wgpu::TextureView, label: &str| {
            self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(label),
                layout: &self.overlay_bgl,
                entries: &[
                    wgpu::BindGroupEntry {
                        binding: 0,
                        resource: wgpu::BindingResource::TextureView(view),
                    },
                    wgpu::BindGroupEntry {
                        binding: 1,
                        resource: wgpu::BindingResource::Sampler(&self.linear_sampler),
                    },
                    wgpu::BindGroupEntry {
                        binding: 2,
                        resource: self.grade_uniform_buf.as_entire_binding(),
                    },
                ],
            })
        };
        let overlay_bg_cur = make_overlay_bg(&cur_view, "overlay_bg_cur");
        let overlay_bg_disp = make_overlay_bg(&disp_view, "overlay_bg_disp");

        let inv_hi = 1.0 / (meta.white_level.saturating_sub(meta.black_level).max(1) as f32);

        self.clip = Some(ClipResources {
            width: meta.width,
            height: meta.height,
            active_w: meta.active_w,
            active_h: meta.active_h,
            is_raw16,
            black: meta.black_level as f32,
            inv_hi,
            raw_bufs,
            raw_buf_size: buf_size,
            ring_idx: 0,
            bayer_tex,
            bayer_view,
            cur_tex,
            cur_view,
            disp_tex,
            disp_view,
            _present_tex: present_tex,
            present_view,
            present_egui_id,
            _hist_tex: [hist0, hist1],
            hist_views,
            hist_idx: 0,
            has_prev: false,
            last_decoded_frame: None,
            ref_pool: None,
            ltm_pool: None,
            export_readback: None,
            ai_tex,
            ai_egui_id,
            _dec_uniform_buf: dec_uniform_buf,
            dec_bind_groups,
            grade_bind_group,
            denoise_bind_groups,
            scope_bg_cur,
            scope_bg_disp,
            overlay_bg_cur,
            overlay_bg_disp,
        });
        Ok(())
    }

    fn build_denoise_bind_groups(
        device: &wgpu::Device,
        denoise_bgl: &wgpu::BindGroupLayout,
        cur_view: &wgpu::TextureView,
        hist_views: &[wgpu::TextureView; 2],
        linear_sampler: &wgpu::Sampler,
        denoise_uniform_buf: &wgpu::Buffer,
        refs: [&wgpu::TextureView; 4],
    ) -> [wgpu::BindGroup; 2] {
        let make = |prev_idx: usize| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(&format!("dn_bg_{}", prev_idx)),
                layout: denoise_bgl,
                entries: &[
                    wgpu::BindGroupEntry {
                        binding: 0,
                        resource: wgpu::BindingResource::TextureView(cur_view),
                    },
                    wgpu::BindGroupEntry {
                        binding: 1,
                        resource: wgpu::BindingResource::TextureView(&hist_views[prev_idx]),
                    },
                    wgpu::BindGroupEntry {
                        binding: 2,
                        resource: wgpu::BindingResource::Sampler(linear_sampler),
                    },
                    wgpu::BindGroupEntry {
                        binding: 3,
                        resource: denoise_uniform_buf.as_entire_binding(),
                    },
                    wgpu::BindGroupEntry {
                        binding: 4,
                        resource: wgpu::BindingResource::TextureView(refs[0]),
                    },
                    wgpu::BindGroupEntry {
                        binding: 5,
                        resource: wgpu::BindingResource::TextureView(refs[1]),
                    },
                    wgpu::BindGroupEntry {
                        binding: 6,
                        resource: wgpu::BindingResource::TextureView(refs[2]),
                    },
                    wgpu::BindGroupEntry {
                        binding: 7,
                        resource: wgpu::BindingResource::TextureView(refs[3]),
                    },
                ],
            })
        };
        [make(0), make(1)]
    }

    fn ensure_temporal_refs(&mut self, needed: bool) {
        let Some(clip) = &mut self.clip else {
            return;
        };
        if needed && clip.ref_pool.is_none() {
            let make_ref = |label: &str| {
                self.device.create_texture(&wgpu::TextureDescriptor {
                    label: Some(label),
                    size: wgpu::Extent3d {
                        width: clip.active_w.max(2),
                        height: clip.active_h.max(2),
                        depth_or_array_layers: 1,
                    },
                    mip_level_count: 1,
                    sample_count: 1,
                    dimension: wgpu::TextureDimension::D2,
                    format: wgpu::TextureFormat::Rgba16Float,
                    usage: wgpu::TextureUsages::RENDER_ATTACHMENT
                        | wgpu::TextureUsages::TEXTURE_BINDING
                        | wgpu::TextureUsages::COPY_SRC,
                    view_formats: &[],
                })
            };
            let ref0 = make_ref("ref_tex_m1");
            let ref1 = make_ref("ref_tex_p1");
            let ref2 = make_ref("ref_tex_m2");
            let ref3 = make_ref("ref_tex_p2");
            let ref_views = [
                ref0.create_view(&Default::default()),
                ref1.create_view(&Default::default()),
                ref2.create_view(&Default::default()),
                ref3.create_view(&Default::default()),
            ];
            clip.denoise_bind_groups = Self::build_denoise_bind_groups(
                &self.device,
                &self.denoise_bgl,
                &clip.cur_view,
                &clip.hist_views,
                &self.linear_sampler,
                &self.denoise_uniform_buf,
                [&ref_views[0], &ref_views[1], &ref_views[2], &ref_views[3]],
            );
            clip.ref_pool = Some(([ref0, ref1, ref2, ref3], ref_views));
        } else if !needed && clip.ref_pool.is_some() {
            clip.denoise_bind_groups = Self::build_denoise_bind_groups(
                &self.device,
                &self.denoise_bgl,
                &clip.cur_view,
                &clip.hist_views,
                &self.linear_sampler,
                &self.denoise_uniform_buf,
                [
                    &self.dummy_ref_view,
                    &self.dummy_ref_view,
                    &self.dummy_ref_view,
                    &self.dummy_ref_view,
                ],
            );
            clip.ref_pool = None;
        }
    }

    fn build_grade_bind_group(
        device: &wgpu::Device,
        layout: &wgpu::BindGroupLayout,
        bayer_view: &wgpu::TextureView,
        lut_view: &wgpu::TextureView,
        sampler: &wgpu::Sampler,
        uniform_buf: &wgpu::Buffer,
        base_luma_view: &wgpu::TextureView,
    ) -> wgpu::BindGroup {
        device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("grade_bg"),
            layout,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::TextureView(bayer_view),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(lut_view),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::Sampler(sampler),
                },
                wgpu::BindGroupEntry {
                    binding: 3,
                    resource: uniform_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 4,
                    resource: wgpu::BindingResource::TextureView(base_luma_view),
                },
            ],
        })
    }

    fn ensure_ltm_pool(&mut self, needed: bool) {
        let Some(clip) = &mut self.clip else {
            return;
        };
        if needed && clip.ltm_pool.is_none() {
            let lw = (clip.active_w / 4).max(2);
            let lh = (clip.active_h / 4).max(2);
            let make_ltm = |label: &str| {
                self.device.create_texture(&wgpu::TextureDescriptor {
                    label: Some(label),
                    size: wgpu::Extent3d {
                        width: lw,
                        height: lh,
                        depth_or_array_layers: 1,
                    },
                    mip_level_count: 1,
                    sample_count: 1,
                    dimension: wgpu::TextureDimension::D2,
                    format: wgpu::TextureFormat::R16Float,
                    usage: wgpu::TextureUsages::RENDER_ATTACHMENT
                        | wgpu::TextureUsages::TEXTURE_BINDING,
                    view_formats: &[],
                })
            };
            let luma_a_tex = make_ltm("ltm_luma_a");
            let luma_a_view = luma_a_tex.create_view(&Default::default());
            let luma_b_tex = make_ltm("ltm_luma_b");
            let luma_b_view = luma_b_tex.create_view(&Default::default());
            let ds_bg = self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("ltm_ds_bg"),
                layout: &self.ltm_ds_bgl,
                entries: &[
                    wgpu::BindGroupEntry {
                        binding: 0,
                        resource: wgpu::BindingResource::TextureView(&clip.bayer_view),
                    },
                    wgpu::BindGroupEntry {
                        binding: 3,
                        resource: self.grade_uniform_buf.as_entire_binding(),
                    },
                ],
            });
            let make_bf_bg = |label: &str, src_view: &wgpu::TextureView| {
                self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some(label),
                    layout: &self.ltm_bf_bgl,
                    entries: &[
                        wgpu::BindGroupEntry {
                            binding: 3,
                            resource: self.grade_uniform_buf.as_entire_binding(),
                        },
                        wgpu::BindGroupEntry {
                            binding: 10,
                            resource: wgpu::BindingResource::TextureView(src_view),
                        },
                        wgpu::BindGroupEntry {
                            binding: 11,
                            resource: wgpu::BindingResource::Sampler(&self.linear_sampler),
                        },
                    ],
                })
            };
            let bf_h_bg = make_bf_bg("ltm_bf_h_bg", &luma_a_view);
            let bf_v_bg = make_bf_bg("ltm_bf_v_bg", &luma_b_view);
            clip.grade_bind_group = Self::build_grade_bind_group(
                &self.device,
                &self.grade_bgl,
                &clip.bayer_view,
                &self.lut_view,
                &self.linear_sampler,
                &self.grade_uniform_buf,
                &luma_a_view,
            );
            clip.ltm_pool = Some(LtmResources {
                width: lw,
                height: lh,
                _luma_a_tex: luma_a_tex,
                luma_a_view,
                _luma_b_tex: luma_b_tex,
                luma_b_view,
                ds_bg,
                bf_h_bg,
                bf_v_bg,
            });
        } else if !needed && clip.ltm_pool.is_some() {
            clip.grade_bind_group = Self::build_grade_bind_group(
                &self.device,
                &self.grade_bgl,
                &clip.bayer_view,
                &self.lut_view,
                &self.linear_sampler,
                &self.grade_uniform_buf,
                &self.dummy_ref_view,
            );
            clip.ltm_pool = None;
        }
    }

    fn encode_ltm_passes(
        ltm_ds_pipeline: &wgpu::RenderPipeline,
        ltm_bf_h_pipeline: &wgpu::RenderPipeline,
        ltm_bf_v_pipeline: &wgpu::RenderPipeline,
        encoder: &mut wgpu::CommandEncoder,
        ltm: &LtmResources,
    ) {
        // Pass 0.5a: 1/4-res EV log-luma downsample -> luma_a
        {
            let mut rpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("ltm_ds_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &ltm.luma_a_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            rpass.set_pipeline(ltm_ds_pipeline);
            rpass.set_bind_group(0, &ltm.ds_bg, &[]);
            rpass.draw(0..3, 0..1);
        }
        // Pass 0.5b: Horizontal 9-tap edge-preserving bilateral filter (luma_a -> luma_b)
        {
            let mut rpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("ltm_bf_h_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &ltm.luma_b_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            rpass.set_pipeline(ltm_bf_h_pipeline);
            rpass.set_bind_group(0, &ltm.bf_h_bg, &[]);
            rpass.draw(0..3, 0..1);
        }
        // Pass 0.5c: Vertical 9-tap edge-preserving bilateral filter (luma_b -> luma_a)
        {
            let mut rpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("ltm_bf_v_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &ltm.luma_a_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            rpass.set_pipeline(ltm_bf_v_pipeline);
            rpass.set_bind_group(0, &ltm.bf_v_bg, &[]);
            rpass.draw(0..3, 0..1);
        }
    }

    pub fn invalidate_temporal(&mut self) {
        if let Some(clip) = &mut self.clip {
            clip.has_prev = false;
        }
    }

    pub fn active_texture_id(&self, _nr_enabled: bool) -> Option<egui::TextureId> {
        self.clip.as_ref().map(|c| c.present_egui_id)
    }

    pub fn active_dimensions(&self) -> Option<(u32, u32)> {
        self.clip.as_ref().map(|c| (c.active_w, c.active_h))
    }

    pub fn upload_ai_preview(
        &mut self,
        orig_rgb16: Option<&[u16]>,
        ai_input_rgb16: Option<&[u16]>,
        ai_full_rgb16: &[u16],
        ai_strength: f32,
        ab_split: Option<f32>,
    ) -> Option<egui::TextureId> {
        let clip = self.clip.as_ref()?;
        let w = clip.active_w as usize;
        let h = clip.active_h as usize;
        let rgba8 = compose_ai_preview_rgba8(
            w,
            h,
            orig_rgb16,
            ai_input_rgb16,
            ai_full_rgb16,
            ai_strength,
            ab_split,
        )?;
        self.queue.write_texture(
            wgpu::ImageCopyTexture {
                texture: &clip.ai_tex,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            &rgba8,
            wgpu::ImageDataLayout {
                offset: 0,
                bytes_per_row: Some(clip.active_w * 4),
                rows_per_image: Some(clip.active_h),
            },
            wgpu::Extent3d {
                width: clip.active_w,
                height: clip.active_h,
                depth_or_array_layers: 1,
            },
        );
        Some(clip.ai_egui_id)
    }

    #[allow(dead_code)]
    pub fn process_frame(
        &mut self,
        frame_idx: usize,
        raw_payload: Option<&[u8]>,
        params: &GradingParams,
        update_scopes: bool,
        scope_mode: ScopeMode,
    ) {
        self.process_frame_with_neighbors(
            frame_idx,
            raw_payload,
            &[None, None, None, None],
            params,
            update_scopes,
            scope_mode,
            false,
        );
    }

    #[allow(clippy::too_many_arguments)]
    pub fn process_frame_with_neighbors(
        &mut self,
        frame_idx: usize,
        raw_payload: Option<&[u8]>,
        neighbor_raws: &[Option<&[u8]>; 4],
        params: &GradingParams,
        update_scopes: bool,
        scope_mode: ScopeMode,
        disable_dither: bool,
    ) {
        let use_multi_temporal = params.nr_enabled && params.denoise_mode.uses_temporal();
        self.ensure_temporal_refs(use_multi_temporal);
        let use_ltm = (params.highlights.abs() > 0.001 || params.shadows.abs() > 0.001)
            && params.local_tone_strength > 0.001;
        // Keep LTM textures allocated once activated while local_tone_strength > 0 to avoid
        // reallocating GPU textures & bind groups when dragging highlights/shadows across 0.
        let keep_ltm_pool = params.local_tone_strength > 0.001
            && (use_ltm || self.clip.as_ref().is_some_and(|c| c.ltm_pool.is_some()));
        self.ensure_ltm_pool(keep_ltm_pool);

        let Some(clip) = &mut self.clip else {
            return;
        };
        let t0 = Instant::now();

        let need_decode = raw_payload.is_some() && clip.last_decoded_frame != Some(frame_idx);
        let is_consecutive = clip
            .last_decoded_frame
            .map(|prev| frame_idx == prev + 1)
            .unwrap_or(false);
        if need_decode && !is_consecutive {
            clip.has_prev = false;
        }

        let bypass_gamut_and_hl =
            params.bypass_dcp_preprocessing || params.color_mode == ColorMode::LinearRaw;
        let eff_hl_recovery = if params.highlight_recovery && !bypass_gamut_and_hl {
            1
        } else {
            0
        };
        let bypass_gamut_bit = if bypass_gamut_and_hl { 4 } else { 0 };

        // Neighbor reference frames are always graded cleanly without overlays, A/B split, or 8-bit IGN dither
        let gu_common = GradeUniforms {
            active_w: clip.active_w as i32,
            active_h: clip.active_h as i32,
            quality: if params.full_res_demosaic { 1 } else { 0 },
            rolloff: (if params.soft_rolloff { 1 } else { 0 }) | 2 | bypass_gamut_bit,
            black: clip.black,
            inv_hi: clip.inv_hi,
            exposure: params.exposure,
            contrast: params.contrast,
            highlights: params.highlights,
            shadows: params.shadows,
            temp: params.temp,
            tint: params.tint,
            saturation: params.saturation,
            lut_strength: if self.lut_loaded {
                params.lut_strength
            } else {
                0.0
            },
            lut_size: self.lut_size as f32,
            ab_split_x: -1.0,
            lut_min_r: self.lut_domain_min[0],
            lut_min_g: self.lut_domain_min[1],
            lut_min_b: self.lut_domain_min[2],
            color_mode: params.color_mode as i32,
            lut_max_r: self.lut_domain_max[0],
            lut_max_g: self.lut_domain_max[1],
            lut_max_b: self.lut_domain_max[2],
            overlay_mode: 0,
            hot_pixel_thresh: params.hot_pixel_thresh,
            vignette: params.vignette,
            aspect_mask: 0,
            peaking_strength: 0.0,
            local_tone_strength: if use_ltm { params.local_tone_strength.clamp(0.0, 1.0) } else { 0.0 },
            ltm_texel_x: clip.ltm_pool.as_ref().map(|p| 1.0 / p.width.max(1) as f32).unwrap_or(0.0),
            ltm_texel_y: clip.ltm_pool.as_ref().map(|p| 1.0 / p.height.max(1) as f32).unwrap_or(0.0),
            highlight_recovery: eff_hl_recovery,
        };
        self.queue
            .write_buffer(&self.grade_uniform_buf, 0, bytemuck::bytes_of(&gu_common));

        // Decode & grade up to 4 neighbor frames (t-1, t+1, t-2, t+2) for true multi-frame temporal NR (Scheme C)
        let mut ref_mask: u32 = 0;
        if use_multi_temporal {
            for (k, nb_opt) in neighbor_raws.iter().enumerate() {
                let Some(nb_bytes) = nb_opt else { continue; };
                if clip.ref_pool.is_none() {
                    break;
                }
                let copy_len = ((nb_bytes.len() as u64).min(clip.raw_buf_size) as usize) & !3;
                if copy_len == 0 {
                    continue;
                }
                let slot = clip.ring_idx;
                clip.ring_idx = (clip.ring_idx + 1) % 3;
                self.queue
                    .write_buffer(&clip.raw_bufs[slot], 0, &nb_bytes[..copy_len]);

                let mut nb_enc = self
                    .device
                    .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                        label: Some("sraw_neighbor_enc"),
                    });
                {
                    let mut cpass = nb_enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("nb_decode_pass"),
                        timestamp_writes: None,
                    });
                    cpass.set_bind_group(0, &clip.dec_bind_groups[slot], &[]);
                    if clip.is_raw16 {
                        cpass.set_pipeline(&self.raw16_pipeline);
                        let gx = ((clip.width / 2) + 15) / 16;
                        let gy = ((clip.height / 2) + 15) / 16;
                        cpass.dispatch_workgroups(gx.max(1), gy.max(1), 1);
                    } else {
                        cpass.set_pipeline(&self.rdc6_pipeline);
                        let cols_tile = (clip.width + 63) / 64;
                        let rows_half = (clip.height + 1) / 2;
                        cpass.dispatch_workgroups((cols_tile * 2).max(1), rows_half.max(1), 1);
                    }
                }
                if use_ltm {
                    if let Some(ltm) = &clip.ltm_pool {
                        Self::encode_ltm_passes(
                            &self.ltm_ds_pipeline,
                            &self.ltm_bf_h_pipeline,
                            &self.ltm_bf_v_pipeline,
                            &mut nb_enc,
                            ltm,
                        );
                    }
                }
                {
                    let mut rpass = nb_enc.begin_render_pass(&wgpu::RenderPassDescriptor {
                        label: Some("nb_grade_pass"),
                        color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                            view: match &clip.ref_pool {
                                Some((_, views)) => &views[k],
                                None => &self.dummy_ref_view,
                            },
                            resolve_target: None,
                            ops: wgpu::Operations {
                                load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                                store: wgpu::StoreOp::Store,
                            },
                        })],
                        depth_stencil_attachment: None,
                        timestamp_writes: None,
                        occlusion_query_set: None,
                    });
                    rpass.set_pipeline(&self.grade_pipeline);
                    rpass.set_bind_group(0, &clip.grade_bind_group, &[]);
                    rpass.draw(0..3, 0..1);
                }
                self.queue.submit(std::iter::once(nb_enc.finish()));
                // Neighbor decode overwrote bayer_tex, so force current frame decode below
                clip.last_decoded_frame = None;
                ref_mask |= 1u32 << k;
            }
        }
        let need_decode = raw_payload.is_some() && clip.last_decoded_frame != Some(frame_idx);

        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("sraw_frame_enc"),
            });

        if need_decode {
            if let Some(bytes) = raw_payload {
                let copy_len = ((bytes.len() as u64).min(clip.raw_buf_size) as usize) & !3;
                if copy_len > 0 {
                    let slot = clip.ring_idx;
                    clip.ring_idx = (clip.ring_idx + 1) % 3;
                    self.queue
                        .write_buffer(&clip.raw_bufs[slot], 0, &bytes[..copy_len]);

                    let mut cpass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("decode_pass"),
                        timestamp_writes: None,
                    });
                    cpass.set_bind_group(0, &clip.dec_bind_groups[slot], &[]);
                    if clip.is_raw16 {
                        cpass.set_pipeline(&self.raw16_pipeline);
                        let gx = ((clip.width / 2) + 15) / 16;
                        let gy = ((clip.height / 2) + 15) / 16;
                        cpass.dispatch_workgroups(gx.max(1), gy.max(1), 1);
                    } else {
                        cpass.set_pipeline(&self.rdc6_pipeline);
                        let cols_tile = (clip.width + 63) / 64;
                        let rows_half = (clip.height + 1) / 2;
                        cpass.dispatch_workgroups((cols_tile * 2).max(1), rows_half.max(1), 1);
                    }
                    clip.last_decoded_frame = Some(frame_idx);
                }
            }
        }

        let ab_split = if params.ab_split_enabled {
            params.ab_split_x.clamp(0.0, 1.0)
        } else {
            -1.0
        };
        let rolloff_flags = (if params.soft_rolloff { 1 } else { 0 })
            | (if disable_dither { 2 } else { 0 })
            | bypass_gamut_bit;
        let gu = GradeUniforms {
            active_w: clip.active_w as i32,
            active_h: clip.active_h as i32,
            quality: if params.full_res_demosaic { 1 } else { 0 },
            rolloff: rolloff_flags,
            black: clip.black,
            inv_hi: clip.inv_hi,
            exposure: params.exposure,
            contrast: params.contrast,
            highlights: params.highlights,
            shadows: params.shadows,
            temp: params.temp,
            tint: params.tint,
            saturation: params.saturation,
            lut_strength: if self.lut_loaded {
                params.lut_strength
            } else {
                0.0
            },
            lut_size: self.lut_size as f32,
            ab_split_x: ab_split,
            lut_min_r: self.lut_domain_min[0],
            lut_min_g: self.lut_domain_min[1],
            lut_min_b: self.lut_domain_min[2],
            color_mode: params.color_mode as i32,
            lut_max_r: self.lut_domain_max[0],
            lut_max_g: self.lut_domain_max[1],
            lut_max_b: self.lut_domain_max[2],
            overlay_mode: params.overlay_mode as i32,
            hot_pixel_thresh: params.hot_pixel_thresh,
            vignette: params.vignette,
            aspect_mask: params.aspect_mask as i32,
            peaking_strength: params.focus_peaking,
            local_tone_strength: if use_ltm { params.local_tone_strength.clamp(0.0, 1.0) } else { 0.0 },
            ltm_texel_x: clip.ltm_pool.as_ref().map(|p| 1.0 / p.width.max(1) as f32).unwrap_or(0.0),
            ltm_texel_y: clip.ltm_pool.as_ref().map(|p| 1.0 / p.height.max(1) as f32).unwrap_or(0.0),
            highlight_recovery: eff_hl_recovery,
        };
        self.queue
            .write_buffer(&self.grade_uniform_buf, 0, bytemuck::bytes_of(&gu));

        if use_ltm {
            if let Some(ltm) = &clip.ltm_pool {
                Self::encode_ltm_passes(
                    &self.ltm_ds_pipeline,
                    &self.ltm_bf_h_pipeline,
                    &self.ltm_bf_v_pipeline,
                    &mut encoder,
                    ltm,
                );
            }
        }

        {
            let mut rpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("grade_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &clip.cur_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            rpass.set_pipeline(&self.grade_pipeline);
            rpass.set_bind_group(0, &clip.grade_bind_group, &[]);
            rpass.draw(0..3, 0..1);
        }

        if params.nr_enabled {
            let prev_idx = clip.hist_idx;
            let dst_idx = 1 - prev_idx;
            let eff_temporal = if params.denoise_mode.uses_temporal() {
                params.temporal_nr
            } else {
                0.0
            };
            let du = DenoiseUniforms {
                texel_x: 1.0 / clip.active_w.max(1) as f32,
                texel_y: 1.0 / clip.active_h.max(1) as f32,
                has_prev: if clip.has_prev && eff_temporal > 0.001 { 1 } else { 0 },
                ref_mask,
                chroma_nr: params.chroma_nr,
                luma_nr: params.luma_nr,
                temporal_nr: eff_temporal,
                ab_split_x: ab_split,
                motion_thresh: params.motion_thresh,
                _pad0: 0.0,
                _pad1: 0.0,
                _pad2: 0.0,
            };
            self.queue
                .write_buffer(&self.denoise_uniform_buf, 0, bytemuck::bytes_of(&du));

            {
                let mut rpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("denoise_pass"),
                    color_attachments: &[
                        Some(wgpu::RenderPassColorAttachment {
                            view: &clip.disp_view,
                            resolve_target: None,
                            ops: wgpu::Operations {
                                load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                                store: wgpu::StoreOp::Store,
                            },
                        }),
                        Some(wgpu::RenderPassColorAttachment {
                            view: &clip.hist_views[dst_idx],
                            resolve_target: None,
                            ops: wgpu::Operations {
                                load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                                store: wgpu::StoreOp::Store,
                            },
                        }),
                    ],
                    depth_stencil_attachment: None,
                    timestamp_writes: None,
                    occlusion_query_set: None,
                });
                rpass.set_pipeline(&self.denoise_pipeline);
                rpass.set_bind_group(0, &clip.denoise_bind_groups[prev_idx], &[]);
                rpass.draw(0..3, 0..1);
            }

            if need_decode {
                clip.hist_idx = dst_idx;
                clip.has_prev = true;
            }
        }

        // Pure GPU Compute Scopes (Zero CPU Readback!)
        if update_scopes {
            {
                let mut rpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("scope_blit_pass"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: &self.scope_in_view,
                        resolve_target: None,
                        ops: wgpu::Operations {
                            load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                            store: wgpu::StoreOp::Store,
                        },
                    })],
                    depth_stencil_attachment: None,
                    timestamp_writes: None,
                    occlusion_query_set: None,
                });
                rpass.set_pipeline(&self.scope_blit_pipeline);
                let bg = if params.nr_enabled {
                    &clip.scope_bg_disp
                } else {
                    &clip.scope_bg_cur
                };
                rpass.set_bind_group(0, bg, &[]);
                rpass.draw(0..3, 0..1);
            }

            let su = ScopeUniforms {
                mode: scope_mode as u32,
                _p0: 0,
                _p1: 0,
                _p2: 0,
            };
            self.queue
                .write_buffer(&self.scope_uniform_buf, 0, bytemuck::bytes_of(&su));

            {
                let mut cpass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
                    label: Some("scope_compute_pass"),
                    timestamp_writes: None,
                });
                cpass.set_bind_group(0, &self.scope_cs_bg, &[]);

                cpass.set_pipeline(&self.scope_clear_pipeline);
                cpass.dispatch_workgroups((SC_TOTAL_U32 + 255) / 256, 1, 1);

                cpass.set_pipeline(&self.scope_accum_pipeline);
                cpass.dispatch_workgroups(SCOPE_W / 16, SCOPE_H / 16, 1);

                cpass.set_pipeline(&self.scope_render_pipeline);
                cpass.dispatch_workgroups(SCOPE_W / 16, SCOPE_H / 16, 1);
            }
        }

        // Pass 5: Display Monitoring Overlays & 8-bit IGN Dither (skipped during 16-bit export/AI readback)
        if !disable_dither {
            let mut rpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("overlay_present_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &clip.present_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            rpass.set_pipeline(&self.overlay_pipeline);
            let ov_bg = if params.nr_enabled {
                &clip.overlay_bg_disp
            } else {
                &clip.overlay_bg_cur
            };
            rpass.set_bind_group(0, ov_bg, &[]);
            rpass.draw(0..3, 0..1);
        }

        self.queue.submit(Some(encoder.finish()));

        let elapsed = t0.elapsed().as_secs_f32() * 1000.0;
        self.last_gpu_ms = self.last_gpu_ms * 0.8 + elapsed * 0.2;
    }

    /// Click White Balance: samples a 6x6 RGGB patch from decoded Bayer texture on GPU
    /// and solves closed-form (temp, tint) so that white-balanced sensor RGB is neutral.
    pub fn sample_click_wb(&self, uv_x: f32, uv_y: f32) -> Option<(f32, f32)> {
        let clip = self.clip.as_ref()?;
        if clip.active_w < 6 || clip.active_h < 6 {
            return None;
        }
        let px = ((uv_x.clamp(0.0, 1.0) * clip.active_w as f32) as u32) & !1;
        let py = ((uv_y.clamp(0.0, 1.0) * clip.active_h as f32) as u32) & !1;
        let x0 = px.saturating_sub(2).min(clip.active_w.saturating_sub(6)) & !1;
        let y0 = py.saturating_sub(2).min(clip.active_h.saturating_sub(6)) & !1;
        let patch_w = 6u32;
        let patch_h = 6u32;
        let padded_bpr = wgpu::COPY_BYTES_PER_ROW_ALIGNMENT; // 256 bytes >= 6 * 4

        let readback = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("click_wb_readback"),
            size: (padded_bpr * patch_h) as u64,
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });

        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("click_wb_enc"),
            });
        encoder.copy_texture_to_buffer(
            wgpu::ImageCopyTexture {
                texture: &clip.bayer_tex,
                mip_level: 0,
                origin: wgpu::Origin3d { x: x0, y: y0, z: 0 },
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::ImageCopyBuffer {
                buffer: &readback,
                layout: wgpu::ImageDataLayout {
                    offset: 0,
                    bytes_per_row: Some(padded_bpr),
                    rows_per_image: Some(patch_h),
                },
            },
            wgpu::Extent3d {
                width: patch_w,
                height: patch_h,
                depth_or_array_layers: 1,
            },
        );
        self.queue.submit(Some(encoder.finish()));

        let slice = readback.slice(..);
        let (tx, rx) = std::sync::mpsc::channel();
        slice.map_async(wgpu::MapMode::Read, move |res| {
            let _ = tx.send(res);
        });
        self.device.poll(wgpu::Maintain::Wait);
        rx.recv().ok()?.ok()?;

        let mapped = slice.get_mapped_range();
        let mut r_sum = 0.0f64;
        let mut g_sum = 0.0f64;
        let mut b_sum = 0.0f64;
        for row in 0..patch_h as usize {
            let off = row * padded_bpr as usize;
            let row_u32: &[u32] = bytemuck::cast_slice(&mapped[off..off + (patch_w as usize) * 4]);
            for col in 0..patch_w as usize {
                let v = (row_u32[col] as f64 - clip.black as f64).max(1.0);
                match (row & 1, col & 1) {
                    (0, 0) => r_sum += v,
                    (1, 1) => b_sum += v,
                    _ => g_sum += v,
                }
            }
        }
        drop(mapped);
        readback.unmap();

        let r = r_sum / 9.0;
        let g = g_sum / 18.0;
        let b = b_sum / 9.0;
        if r <= 1.0 || g <= 1.0 || b <= 1.0 {
            return None;
        }
        // Solve: R * 2^(0.45*temp) = B * 2^(-0.45*temp) = G * 2^(-0.35*tint)
        let temp = ((b / r).log2() / 0.90).clamp(-2.0, 2.0) as f32;
        let rb_geo = (r * b).sqrt();
        let tint = ((g / rb_geo).log2() / 0.35).clamp(-2.0, 2.0) as f32;
        Some((temp, tint))
    }

    /// Reads back the current Rgba16Float frame as native 16-bit RGB (u16 per channel, RGB48LE).
    /// Lazily allocates and reuses a persistent staging buffer on `ClipResources` to avoid per-frame
    /// multi-megabyte GPU allocations during video / Live Photo export.
    pub fn readback_current_rgb16(&mut self, nr_enabled: bool) -> Result<(u32, u32, Vec<u16>), String> {
        let clip = self
            .clip
            .as_mut()
            .ok_or_else(|| "No frame loaded".to_string())?;
        let w = clip.active_w;
        let h = clip.active_h;
        let unpadded_bpr = w * 8; // Rgba16Float = 8 bytes/pixel
        let align = wgpu::COPY_BYTES_PER_ROW_ALIGNMENT;
        let padded_bpr = ((unpadded_bpr + align - 1) / align) * align;

        let device = &self.device;
        let (readback, _) = clip.export_readback.get_or_insert_with(|| {
            let buf = device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("export_16f_readback"),
                size: (padded_bpr as u64) * (h as u64),
                usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
                mapped_at_creation: false,
            });
            (buf, padded_bpr)
        });

        let src_tex = if nr_enabled {
            &clip.disp_tex
        } else {
            &clip.cur_tex
        };

        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("export_16f_enc"),
            });
        encoder.copy_texture_to_buffer(
            wgpu::ImageCopyTexture {
                texture: src_tex,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::ImageCopyBuffer {
                buffer: readback,
                layout: wgpu::ImageDataLayout {
                    offset: 0,
                    bytes_per_row: Some(padded_bpr),
                    rows_per_image: Some(h),
                },
            },
            wgpu::Extent3d {
                width: w,
                height: h,
                depth_or_array_layers: 1,
            },
        );
        self.queue.submit(Some(encoder.finish()));

        let slice = readback.slice(..);
        let (tx, rx) = std::sync::mpsc::channel();
        slice.map_async(wgpu::MapMode::Read, move |res| {
            let _ = tx.send(res);
        });
        self.device.poll(wgpu::Maintain::Wait);
        rx.recv()
            .map_err(|e| format!("Readback channel error: {}", e))?
            .map_err(|e| format!("GPU buffer map failed: {:?}", e))?;

        let mapped = slice.get_mapped_range();
        let mut rgb16 = Vec::with_capacity((w * h * 3) as usize);
        for row in 0..h as usize {
            let start = row * padded_bpr as usize;
            let row_u16: &[u16] =
                bytemuck::cast_slice(&mapped[start..start + unpadded_bpr as usize]);
            for px in row_u16.chunks_exact(4) {
                let r = (f16_to_f32(px[0]).clamp(0.0, 1.0) * 65535.0).round() as u16;
                let g = (f16_to_f32(px[1]).clamp(0.0, 1.0) * 65535.0).round() as u16;
                let b = (f16_to_f32(px[2]).clamp(0.0, 1.0) * 65535.0).round() as u16;
                rgb16.push(r);
                rgb16.push(g);
                rgb16.push(b);
            }
        }
        drop(mapped);
        readback.unmap();
        Ok((w, h, rgb16))
    }

    #[allow(dead_code)]
    pub fn export_snapshot_png16(
        &mut self,
        nr_enabled: bool,
        out_path: &Path,
    ) -> Result<(), String> {
        let (w, h, rgb16) = self.readback_current_rgb16(nr_enabled)?;
        let img = image::ImageBuffer::<image::Rgb<u16>, Vec<u16>>::from_raw(w, h, rgb16)
            .ok_or_else(|| "Failed to build 16-bit RGB image buffer".to_string())?;
        img.save(out_path)
            .map_err(|e| format!("Failed to save 16-bit PNG: {}", e))
    }
}

/// Compose an RGBA8 preview buffer from un-denoised original (`orig_rgb16`), pre-AI input
/// (`ai_input_rgb16`), and 100% AI-denoised output (`ai_full_rgb16`), supporting instant
/// A/B split comparison (left = true un-denoised original) and live `ai_strength` blending.
pub fn compose_ai_preview_rgba8(
    w: usize,
    h: usize,
    orig_rgb16: Option<&[u16]>,
    ai_input_rgb16: Option<&[u16]>,
    ai_full_rgb16: &[u16],
    ai_strength: f32,
    ab_split: Option<f32>,
) -> Option<Vec<u8>> {
    let needed = w.checked_mul(h)?.checked_mul(3)?;
    if ai_full_rgb16.len() < needed {
        return None;
    }
    let orig_ok = orig_rgb16.filter(|b| b.len() >= needed);
    let input_ok = ai_input_rgb16.filter(|b| b.len() >= needed).or(orig_ok);
    let split_col = ab_split.map(|x| ((x.clamp(0.0, 1.0)) * w as f32).round() as usize);
    let w_ai = (ai_strength.clamp(0.0, 1.0) * 256.0).round() as u32;
    let w_in = 256u32 - w_ai;

    let mut rgba8 = vec![255u8; w * h * 4];
    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            let px = row + x;
            let s_idx = px * 3;
            let d_idx = px * 4;
            if let (Some(sc), Some(orig)) = (split_col, orig_ok) {
                if x < sc {
                    rgba8[d_idx] = (orig[s_idx] >> 8) as u8;
                    rgba8[d_idx + 1] = (orig[s_idx + 1] >> 8) as u8;
                    rgba8[d_idx + 2] = (orig[s_idx + 2] >> 8) as u8;
                    continue;
                }
            }
            if w_ai >= 256 || input_ok.is_none() {
                rgba8[d_idx] = (ai_full_rgb16[s_idx] >> 8) as u8;
                rgba8[d_idx + 1] = (ai_full_rgb16[s_idx + 1] >> 8) as u8;
                rgba8[d_idx + 2] = (ai_full_rgb16[s_idx + 2] >> 8) as u8;
            } else {
                let inp = input_ok.unwrap();
                for ch in 0..3 {
                    let v_in = inp[s_idx + ch] as u32;
                    let v_ai = ai_full_rgb16[s_idx + ch] as u32;
                    let blended16 = (v_in * w_in + v_ai * w_ai + 128) >> 8;
                    rgba8[d_idx + ch] = (blended16 >> 8) as u8;
                }
            }
        }
    }
    Some(rgba8)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_compose_ai_preview_rgba8_split_and_strength() {
        // 4x1 strip: orig=(100<<8, 0, 0), gpu_nr_input=(160<<8, 0, 0), ai_full=(240<<8, 0, 0)
        let orig = vec![100u16 << 8, 0, 0].repeat(4);
        let inp = vec![160u16 << 8, 0, 0].repeat(4);
        let ai = vec![240u16 << 8, 0, 0].repeat(4);

        // 50% split + 50% AI strength -> left 2 px = 100 (true un-denoised orig), right 2 px = 200 (mid of 160 & 240)
        let out = compose_ai_preview_rgba8(4, 1, Some(&orig), Some(&inp), &ai, 0.5, Some(0.5))
            .expect("compose");
        assert_eq!(out[0], 100);
        assert_eq!(out[4], 100);
        assert_eq!(out[8], 200);
        assert_eq!(out[12], 200);

        // No split + 100% AI strength -> all 4 px = 240
        let full = compose_ai_preview_rgba8(4, 1, Some(&orig), Some(&inp), &ai, 1.0, None)
            .expect("compose full");
        assert_eq!([full[0], full[4], full[8], full[12]], [240, 240, 240, 240]);
    }

    #[test]
    fn test_shader_color_math_invariants() {
        // Mirror exact constants & formulas from shaders.wgsl to guard against regressions.
        let cam_to_sg3 = |c: [f32; 3]| -> [f32; 3] {
            [
                0.908624 * c[0] + 0.191552 * c[1] - 0.100176 * c[2],
                -0.016350 * c[0] + 1.186089 * c[1] - 0.169739 * c[2],
                0.018750 * c[0] - 0.237136 * c[1] + 1.218386 * c[2],
            ]
        };
        let safe_luma = |rgb: [f32; 3]| -> f32 {
            let cie_y = 0.270980 * rgb[0] + 0.786606 * rgb[1] - 0.057586 * rgb[2];
            let peak = rgb[0].max(rgb[1]).max(rgb[2]);
            cie_y.max(0.06 * peak.max(0.0))
        };
        let smoothstep = |e0: f32, e1: f32, x: f32| -> f32 {
            let t = ((x - e0) / (e1 - e0)).clamp(0.0, 1.0);
            t * t * (3.0 - 2.0 * t)
        };
        let reconstruct_hl = |cam_raw: [f32; 3], wb: [f32; 3]| -> [f32; 3] {
            let cam_wb = [cam_raw[0] * wb[0], cam_raw[1] * wb[1], cam_raw[2] * wb[2]];
            let max_raw = cam_raw[0].max(cam_raw[1]).max(cam_raw[2]);
            if max_raw <= 0.94 {
                return cam_wb;
            }
            let min_raw = cam_raw[0].min(cam_raw[1]).min(cam_raw[2]);
            let mid_raw = cam_raw[0] + cam_raw[1] + cam_raw[2] - max_raw - min_raw;
            let t_clip = smoothstep(0.94, 0.995, max_raw) * smoothstep(0.55, 0.90, mid_raw);
            if t_clip <= 1e-6 {
                return cam_wb;
            }
            let hi_luma = safe_luma(cam_to_sg3(cam_wb));
            [
                cam_wb[0] + (hi_luma - cam_wb[0]) * t_clip,
                cam_wb[1] + (hi_luma - cam_wb[1]) * t_clip,
                cam_wb[2] + (hi_luma - cam_wb[2]) * t_clip,
            ]
        };
        let compress_gamut = |rgb: [f32; 3]| -> [f32; 3] {
            let ach = rgb[0].max(rgb[1]).max(rgb[2]);
            if ach <= 1e-6 {
                return [0.0; 3];
            }
            let th = 0.95f32;
            let inv_s = 19.632841f32;
            let mut out = [0.0f32; 3];
            for i in 0..3 {
                let d = (ach - rgb[i]) / ach;
                let d_out = if d > th {
                    let over = d - th;
                    let u = over * inv_s;
                    let u_p = u * u.sqrt();
                    let denom = (1.0 + u_p).powf(1.0 / 1.5);
                    (th + over / denom).min(1.0)
                } else {
                    d
                };
                out[i] = (ach * (1.0 - d_out)).max(0.0);
            }
            out
        };

        // 1. Safe luma keeps positive energy floor for short-wave 450nm blue LEDs (no zero-luma collapse)
        let blue_led_sg3 = cam_to_sg3([0.05, 0.12, 0.995]);
        assert!(safe_luma(blue_led_sg3) > 0.06);

        // 2. Single-channel saturated blue LED & red taillight are not collapsed to black/gray
        let blue_rec = reconstruct_hl([0.02, 0.05, 0.995], [1.0, 1.0, 1.0]);
        assert!((blue_rec[2] - 0.995).abs() < 1e-6);
        let red_rec = reconstruct_hl([0.995, 0.05, 0.02], [1.0, 1.0, 1.0]);
        assert!((red_rec[0] - 0.995).abs() < 1e-6);

        // 3. Multi-channel clipped magenta highlight recovers to neutral at preserved safe luma
        let mag_wb = [1.6, 1.0, 1.4];
        let mag_raw = [0.95, 1.0, 0.90];
        let mag_rec = reconstruct_hl(mag_raw, mag_wb);
        assert!((mag_rec[0] - mag_rec[1]).abs() < 1e-5 && (mag_rec[1] - mag_rec[2]).abs() < 1e-5);
        assert!(mag_rec[0] > 0.9);

        // 4. Finite-limit gamut compression keeps core Rec.709 exact and preserves >98% linear purity on primaries
        let core = compress_gamut([1.0, 0.10, 0.06]);
        assert!((core[0] - 1.0).abs() < 1e-6 && (core[1] - 0.10).abs() < 1e-6 && (core[2] - 0.06).abs() < 1e-6);
        let pure_red = compress_gamut([1.0, 0.0, 0.0]);
        assert!((pure_red[0] - 1.0).abs() < 1e-6 && pure_red[1] < 0.02 && pure_red[2] < 0.02);
        let oog = compress_gamut([-0.50, -0.20, 1.0]);
        assert!(oog[0] >= 0.0 && oog[1] >= 0.0 && (oog[2] - 1.0).abs() < 1e-6);

        // 5. Contrast curve is strictly monotonic on [0, 0.01] for both negative and positive signs
        for &contrast in &[-1.0f32, -0.5, 0.5, 1.0] {
            let c_pow = 2.0f32.powf(contrast * 0.85);
            let mut prev = -1.0f32;
            for step in 0..=2000 {
                let x = (step as f32) * 1e-6;
                let pow_x = 0.18 * (x.max(1e-7) / 0.18).powf(c_pow);
                let y = if x <= 0.0 {
                    0.0
                } else if contrast < 0.0 {
                    let t = smoothstep(0.0, 1e-4, x);
                    x + (pow_x - x) * t
                } else {
                    pow_x
                };
                assert!(
                    y >= prev,
                    "contrast={contrast} non-monotonic at x={x}: {y} < {prev}"
                );
                prev = y;
            }
        }
    }
}
