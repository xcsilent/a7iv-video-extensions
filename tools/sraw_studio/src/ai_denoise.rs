//! Local ONNX Runtime AI Denoise Engine (Phase B).
//!
//! Dynamically loads `onnxruntime.dll` (Windows DirectML) / `libonnxruntime.dylib` (macOS CoreML) /
//! `libonnxruntime.so` (Linux CPU) via `ort` (`load-dynamic`), executes generic `[1, 3, H, W]`
//! photographic denoising models (such as bundled `scunet_color_real_psnr.onnx`, NAFNet, DnCNN)
//! using 512×512 overlap-tile inference with 2D raised-cosine feathering for zero seam artifacts
//! and low VRAM footprint.

use ort::environment::Environment;
use ort::session::Session;
use ort::value::Tensor;
use parking_lot::Mutex;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Instant;

#[derive(Debug, Clone)]
pub struct AiDenoiseProgress {
    pub done_tiles: usize,
    pub total_tiles: usize,
    pub elapsed_sec: f64,
    pub stage: String,
}

impl AiDenoiseProgress {
    pub fn fraction(&self) -> f32 {
        if self.total_tiles == 0 {
            0.0
        } else {
            (self.done_tiles as f32 / self.total_tiles as f32).clamp(0.0, 1.0)
        }
    }
}

pub struct AiPreviewResult {
    pub clip_gen: u64,
    pub frame_idx: usize,
    pub width: u32,
    pub height: u32,
    pub orig_rgb16: Vec<u16>,
    pub input_rgb16: Vec<u16>,
    pub rgb16: Vec<u16>,
    pub used_gpu_nr: bool,
    pub elapsed_sec: f64,
    pub backend: String,
    pub model_name: String,
}

pub struct AiPreviewJob {
    #[allow(dead_code)]
    pub clip_gen: u64,
    #[allow(dead_code)]
    pub frame_idx: usize,
    pub cancel: Arc<AtomicBool>,
    pub progress: Arc<Mutex<AiDenoiseProgress>>,
    pub result: Arc<Mutex<Option<Result<AiPreviewResult, String>>>>,
}

impl Drop for AiPreviewJob {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
    }
}

pub struct AiDenoiseEngine {
    session: Option<Session>,
    pub model_path: Option<PathBuf>,
    pub model_name: String,
    pub backend_label: String,
    pub runtime_path: Option<PathBuf>,
    pub last_error: Option<String>,
    pub available_models: Vec<PathBuf>,
}

static ORT_ENV: Mutex<Option<&'static (Environment, PathBuf)>> = Mutex::new(None);

impl Default for AiDenoiseEngine {
    fn default() -> Self {
        let available_models = scan_available_models();
        let default_model = available_models.first().cloned();
        let mut eng = Self {
            session: None,
            model_path: None,
            model_name: String::new(),
            backend_label: "未初始化".to_string(),
            runtime_path: find_ort_dylib(),
            last_error: None,
            available_models,
        };
        if let Some(m) = default_model {
            eng.model_name = m
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("model")
                .to_string();
            eng.model_path = Some(m);
        }
        eng
    }
}

impl AiDenoiseEngine {
    /// Construct a worker-local engine pinned to a specific ONNX model path (without re-scanning disk).
    pub fn from_model_path(path: PathBuf) -> Self {
        let model_name = path
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("model")
            .to_string();
        Self {
            session: None,
            model_path: Some(path),
            model_name,
            backend_label: "初始化中".to_string(),
            runtime_path: find_ort_dylib(),
            last_error: None,
            available_models: Vec::new(),
        }
    }

    pub fn refresh_models(&mut self) {
        self.available_models = scan_available_models();
        self.runtime_path = find_ort_dylib();
        if self.model_path.as_ref().map_or(true, |p| !p.is_file()) {
            self.model_path = None;
            self.session = None;
            if let Some(m) = self.available_models.first().cloned() {
                self.model_name = m
                    .file_stem()
                    .and_then(|s| s.to_str())
                    .unwrap_or("model")
                    .to_string();
                self.model_path = Some(m);
            } else {
                self.model_name.clear();
            }
        }
    }

    pub fn is_ready(&self) -> bool {
        self.model_path.is_some() && self.runtime_path.is_some()
    }

    pub fn select_model(&mut self, path: PathBuf) {
        if self.model_path.as_ref() != Some(&path) {
            self.session = None;
            self.model_name = path
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("model")
                .to_string();
            self.model_path = Some(path);
            self.last_error = None;
        }
    }

    pub fn ensure_session(&mut self) -> Result<&mut Session, String> {
        if self.session.is_some() {
            return self
                .session
                .as_mut()
                .ok_or_else(|| "ONNX Session 状态异常".to_string());
        }

        let model_path = self
            .model_path
            .clone()
            .ok_or_else(|| "未选择 ONNX 降噪模型（请将 .onnx 放入 models/ 目录）".to_string())?;
        if !model_path.exists() {
            return Err(format!("模型文件不存在: {}", model_path.display()));
        }

        let (session, backend, dylib) = create_ort_session(&model_path)?;
        self.runtime_path = Some(dylib);
        self.backend_label = backend;
        self.last_error = None;
        self.session = Some(session);
        self.session
            .as_mut()
            .ok_or_else(|| "ONNX Session 初始化失败".to_string())
    }

    /// Synchronously denoise a 16-bit RGB frame in-place/returned (used by batch export & Live Photo cover).
    pub fn denoise_rgb16(
        &mut self,
        width: u32,
        height: u32,
        rgb16: &[u16],
        strength: f32,
        input_is_linear: bool,
        cancel: Option<&Arc<AtomicBool>>,
        progress: Option<&Arc<Mutex<AiDenoiseProgress>>>,
    ) -> Result<Vec<u16>, String> {
        let session = self.ensure_session()?;
        run_tiled_denoise_rgb16(
            session,
            width,
            height,
            rgb16,
            strength,
            input_is_linear,
            512,
            32,
            cancel,
            progress,
        )
    }
}

/// Spawn an asynchronous background AI denoise preview job so the GUI stays 60fps responsive.
/// Always runs ONNX at full strength (1.0) and carries both `orig_rgb16` (un-denoised) and
/// `input_rgb16` (pre-AI input) inside the result so A/B comparison and live strength blending
/// are always intact and zero-wait after inference finishes.
#[allow(clippy::too_many_arguments)]
pub fn spawn_ai_preview_job(
    clip_gen: u64,
    frame_idx: usize,
    model_path: PathBuf,
    width: u32,
    height: u32,
    orig_rgb16: Vec<u16>,
    input_rgb16: Vec<u16>,
    used_gpu_nr: bool,
    input_is_linear: bool,
) -> AiPreviewJob {
    let cancel = Arc::new(AtomicBool::new(false));
    let progress = Arc::new(Mutex::new(AiDenoiseProgress {
        done_tiles: 0,
        total_tiles: 1,
        elapsed_sec: 0.0,
        stage: "正在加载 ONNX 降噪模型...".to_string(),
    }));
    let result = Arc::new(Mutex::new(None));

    let cancel_t = Arc::clone(&cancel);
    let progress_t = Arc::clone(&progress);
    let result_t = Arc::clone(&result);

    thread::spawn(move || {
        let t0 = Instant::now();
        let model_name = model_path
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("ONNX")
            .to_string();

        let res = (|| -> Result<AiPreviewResult, String> {
            let (mut session, backend, _dylib) = create_ort_session(&model_path)?;
            if cancel_t.load(Ordering::Relaxed) {
                return Err("已取消 AI 降噪预览".to_string());
            }
            let out = run_tiled_denoise_rgb16(
                &mut session,
                width,
                height,
                &input_rgb16,
                1.0,
                input_is_linear,
                512,
                32,
                Some(&cancel_t),
                Some(&progress_t),
            )?;
            Ok(AiPreviewResult {
                clip_gen,
                frame_idx,
                width,
                height,
                orig_rgb16,
                input_rgb16,
                rgb16: out,
                used_gpu_nr,
                elapsed_sec: t0.elapsed().as_secs_f64(),
                backend,
                model_name,
            })
        })();

        *result_t.lock() = Some(res);
    });

    AiPreviewJob {
        clip_gen,
        frame_idx,
        cancel,
        progress,
        result,
    }
}

/// Locate the ONNX Runtime shared library across exe dir, runtime_win/, env var, and system paths.
pub fn find_ort_dylib() -> Option<PathBuf> {
    if let Ok(env_p) = std::env::var("ORT_DYLIB_PATH") {
        let p = PathBuf::from(env_p);
        if p.is_file() {
            return Some(p);
        }
    }

    let mut search_dirs: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            search_dirs.push(dir.to_path_buf());
            search_dirs.push(dir.join("runtime_win"));
        }
    }

    #[cfg(target_os = "windows")]
    let names = ["onnxruntime.dll"];
    #[cfg(target_os = "macos")]
    let names = ["libonnxruntime.dylib"];
    #[cfg(target_os = "linux")]
    let names = ["libonnxruntime.so", "libonnxruntime.so.1"];

    for dir in &search_dirs {
        for n in &names {
            let p = dir.join(n);
            if p.is_file() {
                return Some(p);
            }
        }
    }

    #[cfg(target_os = "linux")]
    {
        let extra = [
            "/opt/spark/local/lib/python3.11/dist-packages/onnxruntime/capi",
            "/usr/local/lib",
            "/usr/lib/x86_64-linux-gnu",
        ];
        for d in extra {
            if let Ok(rd) = std::fs::read_dir(d) {
                for ent in rd.flatten() {
                    let fname = ent.file_name();
                    let s = fname.to_string_lossy();
                    if s.starts_with("libonnxruntime.so") && ent.path().is_file() {
                        return Some(ent.path());
                    }
                }
            }
        }
    }

    None
}

/// Scan `<exe_dir>/models/` and `./models/` for `.onnx` denoising models.
pub fn scan_available_models() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(d) = exe.parent() {
            dirs.push(d.join("models"));
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        dirs.push(cwd.join("models"));
    }

    let mut out = Vec::new();
    for dir in dirs {
        if let Ok(rd) = std::fs::read_dir(&dir) {
            for ent in rd.flatten() {
                let p = ent.path();
                let fname = ent.file_name();
                let fname_s = fname.to_string_lossy();
                if fname_s.starts_with('.') || fname_s.ends_with(".dml_compat.onnx") {
                    continue;
                }
                if p.is_file()
                    && p.extension()
                        .and_then(|e| e.to_str())
                        .is_some_and(|e| e.eq_ignore_ascii_case("onnx"))
                {
                    if !out.iter().any(|x: &PathBuf| x.file_name() == p.file_name()) {
                        out.push(p);
                    }
                }
            }
        }
    }
    // Prefer scunet_color_real_psnr first if present
    out.sort_by(|a, b| {
        let a_pref = a.to_string_lossy().contains("scunet_color_real_psnr");
        let b_pref = b.to_string_lossy().contains("scunet_color_real_psnr");
        b_pref.cmp(&a_pref).then_with(|| a.cmp(b))
    });
    out
}

fn ensure_ort_env() -> Result<&'static (Environment, PathBuf), String> {
    let mut guard = ORT_ENV.lock();
    if let Some(cached) = *guard {
        return Ok(cached);
    }
    let dylib = find_ort_dylib().ok_or_else(|| {
        "未找到 ONNX Runtime 动态库（Windows 需将 onnxruntime.dll 放在 sraw_studio.exe 同目录）"
            .to_string()
    })?;
    let env = ort::init_from(&dylib)
        .map_err(|e| format!("加载 ONNX Runtime ({}) 失败: {}", dylib.display(), e))?
        .with_name("sraw_studio_ai")
        .build()
        .map_err(|e| format!("初始化 ONNX Runtime 环境失败: {}", e))?;
    let leaked: &'static (Environment, PathBuf) = Box::leak(Box::new((env, dylib)));
    *guard = Some(leaked);
    Ok(leaked)
}

fn create_ort_session(model_path: &Path) -> Result<(Session, String, PathBuf), String> {
    let (env, dylib) = ensure_ort_env()?;
    let force_cpu = std::env::var("SRAW_AI_FORCE_CPU")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false);

    #[cfg(target_os = "windows")]
    if !force_cpu {
        // Windows DirectML EP crashes (0xC0000005 in DirectML.dll) on 5D+ Einsum operators
        // (e.g., SCUNet/Swin W-MSA attention). Automatically lower supported batched-MatMul
        // Einsum nodes into 3D MatMul+Transpose subgraphs for full GPU acceleration, or
        // safely skip DirectML when unsupported Einsum equations are present.
        let prep = prepare_directml_compatible_model(model_path);
        if !matches!(prep, DmlModelPrep::SkipDirectMl) {
            // DirectML requires disabling parallel execution and memory pattern planning.
            // `.error_on_failure()` ensures we do not falsely label a silent CPU fallback as DirectML.
            let dml_res: Result<Session, ort::Error> = (|| {
                let mut b = Session::builder(env)?
                    .with_parallel_execution(false)?
                    .with_memory_pattern(false)?
                    .with_execution_providers([
                        ort::ep::DirectML::default().build().error_on_failure(),
                    ])?;
                match &prep {
                    DmlModelPrep::UseOriginal => b.commit_from_file(model_path),
                    DmlModelPrep::PatchedFile(p) => b.commit_from_file(p),
                    DmlModelPrep::PatchedMemory(bytes) => b.commit_from_memory(bytes),
                    DmlModelPrep::SkipDirectMl => unreachable!(),
                }
            })();
            if let Ok(sess) = dml_res {
                return Ok((sess, "DirectML (GPU)".to_string(), dylib.clone()));
            }
        }
    }

    #[cfg(target_os = "macos")]
    if !force_cpu {
        let coreml_res: Result<Session, ort::Error> = (|| {
            let mut b = Session::builder(env)?.with_execution_providers([
                ort::ep::CoreML::default().build().error_on_failure(),
            ])?;
            b.commit_from_file(model_path)
        })();
        if let Ok(sess) = coreml_res {
            return Ok((sess, "CoreML (GPU/ANE)".to_string(), dylib.clone()));
        }
    }

    let threads = std::thread::available_parallelism()
        .map(|n| n.get().clamp(1, 8))
        .unwrap_or(4);
    let sess = Session::builder(env)
        .map_err(|e| format!("创建 ONNX SessionBuilder 失败: {}", e))?
        .with_intra_threads(threads)
        .map_err(|e| format!("设置 ONNX 线程数失败: {}", e))?
        .commit_from_file(model_path)
        .map_err(|e| format!("加载 ONNX 模型失败 ({}): {}", model_path.display(), e))?;
    Ok((sess, format!("CPU ({}T)", threads), dylib.clone()))
}

// ---------------------------------------------------------------------------
// DirectML-safe ONNX Protobuf Einsum -> 3D Batched MatMul Lowering
// ---------------------------------------------------------------------------

#[cfg_attr(not(target_os = "windows"), allow(dead_code))]
enum DmlModelPrep {
    UseOriginal,
    PatchedFile(PathBuf),
    PatchedMemory(Vec<u8>),
    SkipDirectMl,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum BatchedMatMulKind {
    AB,   // ...ij,...jk->...ik
    ABt,  // ...ij,...kj->...ik  (e.g. SCUNet hbwpc,hbwqc->hbwpq)
    AtB,  // ...ji,...jk->...ik
    AtBt, // ...ji,...kj->...ik
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct BatchedMatMulSpec {
    rank: usize,
    kind: BatchedMatMulKind,
}

fn parse_batched_matmul_einsum(eq: &str) -> Option<BatchedMatMulSpec> {
    let clean: String = eq.chars().filter(|c| !c.is_ascii_whitespace()).collect();
    let (lhs, out) = clean.split_once("->")?;
    let (a, b) = lhs.split_once(',')?;
    if b.contains(',') || clean.contains('.') {
        return None;
    }
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    let ob = out.as_bytes();
    let rank = ab.len();
    if rank < 3 || bb.len() != rank || ob.len() != rank {
        return None;
    }
    if !ab.iter().all(u8::is_ascii_alphabetic)
        || !bb.iter().all(u8::is_ascii_alphabetic)
        || !ob.iter().all(u8::is_ascii_alphabetic)
    {
        return None;
    }
    let batch = rank - 2;
    if &ab[..batch] != &bb[..batch] || &ab[..batch] != &ob[..batch] {
        return None;
    }
    // Batch indices must all be pairwise distinct and disjoint from matrix dims
    for i in 0..batch {
        if ab[i + 1..batch].contains(&ab[i]) {
            return None;
        }
    }
    let (a0, a1) = (ab[batch], ab[batch + 1]);
    let (b0, b1) = (bb[batch], bb[batch + 1]);
    let (o0, o1) = (ob[batch], ob[batch + 1]);
    if a0 == a1 || b0 == b1 || o0 == o1 {
        return None;
    }
    for &c in &[a0, a1, b0, b1, o0, o1] {
        if ab[..batch].contains(&c) {
            return None;
        }
    }

    let kind = if o0 == a0 && o1 == b1 && a1 == b0 {
        BatchedMatMulKind::AB
    } else if o0 == a0 && o1 == b0 && a1 == b1 {
        BatchedMatMulKind::ABt
    } else if o0 == a1 && o1 == b1 && a0 == b0 {
        BatchedMatMulKind::AtB
    } else if o0 == a1 && o1 == b0 && a0 == b1 {
        BatchedMatMulKind::AtBt
    } else {
        return None;
    };
    Some(BatchedMatMulSpec { rank, kind })
}

#[derive(Clone)]
enum PbVal {
    Varint(u64),
    Fixed64([u8; 8]),
    Bytes(Vec<u8>),
    Fixed32([u8; 4]),
}

struct PbField {
    num: u32,
    val: PbVal,
}

fn pb_read_varint(b: &[u8], pos: &mut usize) -> Option<u64> {
    let mut val = 0u64;
    let mut shift = 0u32;
    while *pos < b.len() && shift < 64 {
        let byte = b[*pos];
        *pos += 1;
        val |= ((byte & 0x7F) as u64) << shift;
        if (byte & 0x80) == 0 {
            return Some(val);
        }
        shift += 7;
    }
    None
}

fn pb_write_varint(out: &mut Vec<u8>, mut v: u64) {
    loop {
        let b = (v & 0x7F) as u8;
        v >>= 7;
        if v != 0 {
            out.push(b | 0x80);
        } else {
            out.push(b);
            break;
        }
    }
}

fn pb_parse(b: &[u8]) -> Option<Vec<PbField>> {
    let mut pos = 0usize;
    let mut out = Vec::new();
    while pos < b.len() {
        let tag = pb_read_varint(b, &mut pos)?;
        let num = (tag >> 3) as u32;
        let wt = (tag & 7) as u8;
        let val = match wt {
            0 => PbVal::Varint(pb_read_varint(b, &mut pos)?),
            1 => {
                if pos + 8 > b.len() {
                    return None;
                }
                let arr: [u8; 8] = b[pos..pos + 8].try_into().ok()?;
                pos += 8;
                PbVal::Fixed64(arr)
            }
            2 => {
                let len = pb_read_varint(b, &mut pos)? as usize;
                if pos.checked_add(len)? > b.len() {
                    return None;
                }
                let v = b[pos..pos + len].to_vec();
                pos += len;
                PbVal::Bytes(v)
            }
            5 => {
                if pos + 4 > b.len() {
                    return None;
                }
                let arr: [u8; 4] = b[pos..pos + 4].try_into().ok()?;
                pos += 4;
                PbVal::Fixed32(arr)
            }
            _ => return None,
        };
        out.push(PbField { num, val });
    }
    Some(out)
}

fn pb_encode_field(out: &mut Vec<u8>, f: &PbField) {
    match &f.val {
        PbVal::Varint(v) => {
            pb_write_varint(out, ((f.num as u64) << 3) | 0);
            pb_write_varint(out, *v);
        }
        PbVal::Fixed64(arr) => {
            pb_write_varint(out, ((f.num as u64) << 3) | 1);
            out.extend_from_slice(arr);
        }
        PbVal::Bytes(bytes) => {
            pb_write_varint(out, ((f.num as u64) << 3) | 2);
            pb_write_varint(out, bytes.len() as u64);
            out.extend_from_slice(bytes);
        }
        PbVal::Fixed32(arr) => {
            pb_write_varint(out, ((f.num as u64) << 3) | 5);
            out.extend_from_slice(arr);
        }
    }
}

fn pb_serialize(fields: &[PbField]) -> Vec<u8> {
    let mut out = Vec::new();
    for f in fields {
        pb_encode_field(&mut out, f);
    }
    out
}

fn onnx_make_int_attr(name: &str, val: i64) -> Vec<u8> {
    pb_serialize(&[
        PbField { num: 1, val: PbVal::Bytes(name.as_bytes().to_vec()) },
        PbField { num: 3, val: PbVal::Varint(val as u64) },
        PbField { num: 20, val: PbVal::Varint(2) }, // AttributeType::INT
    ])
}

fn onnx_make_ints_attr(name: &str, vals: &[i64]) -> Vec<u8> {
    let mut fields = Vec::with_capacity(vals.len() + 2);
    fields.push(PbField { num: 1, val: PbVal::Bytes(name.as_bytes().to_vec()) });
    for &v in vals {
        fields.push(PbField { num: 8, val: PbVal::Varint(v as u64) }); // repeated int64 ints = 8
    }
    fields.push(PbField { num: 20, val: PbVal::Varint(7) }); // AttributeType::INTS
    pb_serialize(&fields)
}

fn onnx_make_node(inputs: &[&str], outputs: &[&str], name: &str, op_type: &str, attrs: &[Vec<u8>]) -> Vec<u8> {
    let mut fields = Vec::with_capacity(inputs.len() + outputs.len() + attrs.len() + 2);
    for inp in inputs {
        fields.push(PbField { num: 1, val: PbVal::Bytes(inp.as_bytes().to_vec()) });
    }
    for out in outputs {
        fields.push(PbField { num: 2, val: PbVal::Bytes(out.as_bytes().to_vec()) });
    }
    if !name.is_empty() {
        fields.push(PbField { num: 3, val: PbVal::Bytes(name.as_bytes().to_vec()) });
    }
    fields.push(PbField { num: 4, val: PbVal::Bytes(op_type.as_bytes().to_vec()) });
    for a in attrs {
        fields.push(PbField { num: 5, val: PbVal::Bytes(a.clone()) });
    }
    pb_serialize(&fields)
}

fn onnx_make_i64_initializer(name: &str, vals: &[i64]) -> Vec<u8> {
    let mut raw = Vec::with_capacity(vals.len() * 8);
    for &v in vals {
        raw.extend_from_slice(&v.to_le_bytes());
    }
    pb_serialize(&[
        PbField { num: 1, val: PbVal::Varint(vals.len() as u64) }, // dims
        PbField { num: 2, val: PbVal::Varint(7) },                  // TensorProto::INT64
        PbField { num: 8, val: PbVal::Bytes(name.as_bytes().to_vec()) },
        PbField { num: 9, val: PbVal::Bytes(raw) },
    ])
}

fn tensor_has_external_data(tensor_bytes: &[u8]) -> bool {
    let Some(fields) = pb_parse(tensor_bytes) else {
        return false;
    };
    fields.iter().any(|f| {
        (f.num == 14 && matches!(f.val, PbVal::Varint(1))) // data_location == EXTERNAL
            || f.num == 13                                 // external_data kv pairs
    })
}

enum RewriteOutcome {
    Unchanged,
    Rewritten { bytes: Vec<u8>, has_external_data: bool },
    UnsupportedEinsum,
}

fn rewrite_onnx_einsum_for_dml(model_bytes: &[u8]) -> Option<RewriteOutcome> {
    let top = pb_parse(model_bytes)?;
    let mut new_top = Vec::with_capacity(top.len());
    let mut total_replaced = 0usize;
    let mut has_external_data = false;

    for f in top {
        if f.num != 7 {
            new_top.push(f);
            continue;
        }
        let PbVal::Bytes(graph_bytes) = f.val else {
            return None;
        };
        let g_fields = pb_parse(&graph_bytes)?;
        let mut new_g = Vec::with_capacity(g_fields.len());
        let mut needed_consts: std::collections::BTreeSet<i64> = std::collections::BTreeSet::new();

        for gf in g_fields {
            if gf.num == 5 {
                if let PbVal::Bytes(ref tb) = gf.val {
                    if tensor_has_external_data(tb) {
                        has_external_data = true;
                    }
                }
                new_g.push(gf);
                continue;
            }
            if gf.num != 1 {
                new_g.push(gf);
                continue;
            }
            let PbVal::Bytes(ref node_bytes) = gf.val else {
                new_g.push(gf);
                continue;
            };
            let nf = pb_parse(node_bytes)?;
            let op_type = nf
                .iter()
                .find_map(|x| match (&x.num, &x.val) {
                    (4, PbVal::Bytes(b)) => std::str::from_utf8(b).ok(),
                    _ => None,
                })
                .unwrap_or("");
            if op_type != "Einsum" {
                new_g.push(gf);
                continue;
            }

            let inputs: Vec<&str> = nf
                .iter()
                .filter_map(|x| match (&x.num, &x.val) {
                    (1, PbVal::Bytes(b)) => std::str::from_utf8(b).ok(),
                    _ => None,
                })
                .collect();
            let outputs: Vec<&str> = nf
                .iter()
                .filter_map(|x| match (&x.num, &x.val) {
                    (2, PbVal::Bytes(b)) => std::str::from_utf8(b).ok(),
                    _ => None,
                })
                .collect();
            let name = nf
                .iter()
                .find_map(|x| match (&x.num, &x.val) {
                    (3, PbVal::Bytes(b)) => std::str::from_utf8(b).ok(),
                    _ => None,
                })
                .unwrap_or("");
            let mut equation: Option<String> = None;
            for x in &nf {
                if x.num == 5 {
                    if let PbVal::Bytes(ab) = &x.val {
                        if let Some(af) = pb_parse(ab) {
                            let aname = af.iter().find_map(|a| match (&a.num, &a.val) {
                                (1, PbVal::Bytes(b)) => std::str::from_utf8(b).ok(),
                                _ => None,
                            });
                            if aname == Some("equation") {
                                equation = af.iter().find_map(|a| match (&a.num, &a.val) {
                                    (4, PbVal::Bytes(b)) => std::str::from_utf8(b).ok().map(str::to_string),
                                    _ => None,
                                });
                            }
                        }
                    }
                }
            }

            if inputs.len() != 2 || outputs.len() != 1 {
                return Some(RewriteOutcome::UnsupportedEinsum);
            }
            let Some(spec) = equation.as_deref().and_then(parse_batched_matmul_einsum) else {
                return Some(RewriteOutcome::UnsupportedEinsum);
            };

            let r = spec.rank as i64;
            let r_m2 = r - 2;
            let r_m1 = r - 1;
            needed_consts.insert(-1);
            needed_consts.insert(0);
            needed_consts.insert(r_m2);
            needed_consts.insert(r_m1);
            needed_consts.insert(r);

            let c_name = |v: i64| -> String {
                if v < 0 {
                    format!("__sraw_dml_cm{}", -v)
                } else {
                    format!("__sraw_dml_c{}", v)
                }
            };
            let c_neg1 = c_name(-1);
            let c_0 = c_name(0);
            let c_rm2 = c_name(r_m2);
            let c_rm1 = c_name(r_m1);
            let c_r = c_name(r);

            let prefix = if name.is_empty() {
                format!("__sraw_dml_es{}", total_replaced)
            } else {
                format!("{}_sraw_dml_{}", name, total_replaced)
            };
            let a_in = inputs[0];
            let b_in = inputs[1];
            let out_name = outputs[0];

            let s_a = format!("{}_sA", prefix);
            let s_b = format!("{}_sB", prefix);
            let tail_a = format!("{}_tA", prefix);
            let tail_b = format!("{}_tB", prefix);
            let sh_a3 = format!("{}_shA3", prefix);
            let sh_b3 = format!("{}_shB3", prefix);
            let a3 = format!("{}_A3", prefix);
            let b3 = format!("{}_B3", prefix);
            let out3 = format!("{}_out3", prefix);
            let batch_sh = format!("{}_bsh", prefix);
            let dim_m = format!("{}_dM", prefix);
            let dim_n = format!("{}_dN", prefix);
            let out_sh = format!("{}_osh", prefix);

            let cat0 = [onnx_make_int_attr("axis", 0)];
            let trans_perm = [onnx_make_ints_attr("perm", &[0, 2, 1])];

            let mut sub: Vec<Vec<u8>> = vec![
                onnx_make_node(&[a_in], &[&s_a], &format!("{}_shA", prefix), "Shape", &[]),
                onnx_make_node(&[b_in], &[&s_b], &format!("{}_shB", prefix), "Shape", &[]),
                onnx_make_node(&[&s_a, &c_rm2, &c_r], &[&tail_a], &format!("{}_slA", prefix), "Slice", &[]),
                onnx_make_node(&[&s_b, &c_rm2, &c_r], &[&tail_b], &format!("{}_slB", prefix), "Slice", &[]),
                onnx_make_node(&[&c_neg1, &tail_a], &[&sh_a3], &format!("{}_catA", prefix), "Concat", &cat0),
                onnx_make_node(&[&c_neg1, &tail_b], &[&sh_b3], &format!("{}_catB", prefix), "Concat", &cat0),
                onnx_make_node(&[a_in, &sh_a3], &[&a3], &format!("{}_resA", prefix), "Reshape", &[]),
                onnx_make_node(&[b_in, &sh_b3], &[&b3], &format!("{}_resB", prefix), "Reshape", &[]),
            ];

            let mm_a = if matches!(spec.kind, BatchedMatMulKind::AtB | BatchedMatMulKind::AtBt) {
                let a3t = format!("{}_A3T", prefix);
                sub.push(onnx_make_node(&[&a3], &[&a3t], &format!("{}_trA", prefix), "Transpose", &trans_perm));
                a3t
            } else {
                a3
            };
            let mm_b = if matches!(spec.kind, BatchedMatMulKind::ABt | BatchedMatMulKind::AtBt) {
                let b3t = format!("{}_B3T", prefix);
                sub.push(onnx_make_node(&[&b3], &[&b3t], &format!("{}_trB", prefix), "Transpose", &trans_perm));
                b3t
            } else {
                b3
            };
            sub.push(onnx_make_node(&[&mm_a, &mm_b], &[&out3], &format!("{}_mm", prefix), "MatMul", &[]));

            // Reconstruct original N-D output shape: [batch..., M, N]
            sub.push(onnx_make_node(&[&s_a, &c_0, &c_rm2], &[&batch_sh], &format!("{}_slBat", prefix), "Slice", &[]));
            let (m_start, m_end) = match spec.kind {
                BatchedMatMulKind::AB | BatchedMatMulKind::ABt => (&c_rm2, &c_rm1),
                BatchedMatMulKind::AtB | BatchedMatMulKind::AtBt => (&c_rm1, &c_r),
            };
            let (n_start, n_end) = match spec.kind {
                BatchedMatMulKind::AB | BatchedMatMulKind::AtB => (&c_rm1, &c_r),
                BatchedMatMulKind::ABt | BatchedMatMulKind::AtBt => (&c_rm2, &c_rm1),
            };
            sub.push(onnx_make_node(&[&s_a, m_start, m_end], &[&dim_m], &format!("{}_slM", prefix), "Slice", &[]));
            sub.push(onnx_make_node(&[&s_b, n_start, n_end], &[&dim_n], &format!("{}_slN", prefix), "Slice", &[]));
            sub.push(onnx_make_node(&[&batch_sh, &dim_m, &dim_n], &[&out_sh], &format!("{}_catO", prefix), "Concat", &cat0));
            sub.push(onnx_make_node(&[&out3, &out_sh], &[out_name], &format!("{}_resO", prefix), "Reshape", &[]));

            for nb in sub {
                new_g.push(PbField { num: 1, val: PbVal::Bytes(nb) });
            }
            total_replaced += 1;
        }

        if total_replaced > 0 {
            for v in needed_consts {
                let cname = if v < 0 {
                    format!("__sraw_dml_cm{}", -v)
                } else {
                    format!("__sraw_dml_c{}", v)
                };
                new_g.push(PbField {
                    num: 5,
                    val: PbVal::Bytes(onnx_make_i64_initializer(&cname, &[v])),
                });
            }
            new_top.push(PbField {
                num: 7,
                val: PbVal::Bytes(pb_serialize(&new_g)),
            });
        } else {
            new_top.push(PbField {
                num: 7,
                val: PbVal::Bytes(graph_bytes),
            });
        }
    }

    if total_replaced == 0 {
        Some(RewriteOutcome::Unchanged)
    } else {
        Some(RewriteOutcome::Rewritten {
            bytes: pb_serialize(&new_top),
            has_external_data,
        })
    }
}

#[cfg_attr(not(target_os = "windows"), allow(dead_code))]
fn prepare_directml_compatible_model(model_path: &Path) -> DmlModelPrep {
    let Ok(meta) = std::fs::metadata(model_path) else {
        return DmlModelPrep::SkipDirectMl;
    };
    // Cap in-memory protobuf scan to 512 MiB
    if meta.len() > 512 * 1024 * 1024 {
        return DmlModelPrep::UseOriginal;
    }

    // Fast path: reuse an up-to-date sibling `.dml_compat.onnx` cache if already built
    let cache_path = model_path.parent().and_then(|dir| {
        let fname = model_path.file_name()?.to_string_lossy();
        Some(dir.join(format!(".{}.dml_compat.onnx", fname)))
    });
    if let (Some(ref cp), Ok(src_mod)) = (&cache_path, meta.modified()) {
        if let Ok(cm) = std::fs::metadata(cp) {
            if cm.len() > 0 && cm.modified().is_ok_and(|cm_t| cm_t >= src_mod) {
                return DmlModelPrep::PatchedFile(cp.clone());
            }
        }
    }

    let Ok(bytes) = std::fs::read(model_path) else {
        return DmlModelPrep::SkipDirectMl;
    };
    match rewrite_onnx_einsum_for_dml(&bytes) {
        Some(RewriteOutcome::Unchanged) => DmlModelPrep::UseOriginal,
        Some(RewriteOutcome::UnsupportedEinsum) | None => DmlModelPrep::SkipDirectMl,
        Some(RewriteOutcome::Rewritten {
            bytes: patched,
            has_external_data,
        }) => {
            if !has_external_data {
                return DmlModelPrep::PatchedMemory(patched);
            }
            // External weight files (.onnx.data) must resolve relative to the model directory
            if let Some(cp) = cache_path {
                let tmp = cp.with_extension("onnx.tmp");
                if std::fs::write(&tmp, &patched).is_ok() {
                    if std::fs::rename(&tmp, &cp).is_ok() {
                        return DmlModelPrep::PatchedFile(cp);
                    }
                    let _ = std::fs::remove_file(&tmp);
                }
            }
            DmlModelPrep::SkipDirectMl
        }
    }
}

#[inline]
fn linear_to_srgb_f32(v: f32) -> f32 {
    let x = v.clamp(0.0, 1.0);
    if x <= 0.0031308 {
        12.92 * x
    } else {
        1.055 * x.powf(1.0 / 2.4) - 0.055
    }
}

#[inline]
fn srgb_to_linear_f32(v: f32) -> f32 {
    let x = v.clamp(0.0, 1.0);
    if x <= 0.04045 {
        x / 12.92
    } else {
        ((x + 0.055) / 1.055).powf(2.4)
    }
}

#[inline]
fn sanitize_unit_f32(v: f32) -> f32 {
    if v.is_finite() {
        v.clamp(0.0, 1.0)
    } else {
        0.0
    }
}

/// Core Overlap-Tile ONNX inference on 16-bit interleaved RGB (`w * h * 3`).
/// Pads each tile to a multiple of 8 (required by SCUNet/NAFNet/UNet architectures) and
/// blends overlapping borders using a smooth 2D raised-cosine window.
/// When `input_is_linear` is true (Linear RAW mode), wraps inference in sRGB OETF/EOTF
/// because standard photographic denoisers (SCUNet/NAFNet) are trained on display-referred sRGB.
#[allow(clippy::too_many_arguments)]
pub fn run_tiled_denoise_rgb16(
    session: &mut Session,
    width: u32,
    height: u32,
    rgb16: &[u16],
    strength: f32,
    input_is_linear: bool,
    tile_size: usize,
    overlap: usize,
    cancel: Option<&Arc<AtomicBool>>,
    progress: Option<&Arc<Mutex<AiDenoiseProgress>>>,
) -> Result<Vec<u16>, String> {
    let w = width as usize;
    let h = height as usize;
    let expected = w
        .checked_mul(h)
        .and_then(|px| px.checked_mul(3))
        .ok_or_else(|| "图像尺寸溢出".to_string())?;
    if rgb16.len() < expected || w == 0 || h == 0 {
        return Err("输入 RGB16 帧尺寸无效".to_string());
    }

    let mix_amt = strength.clamp(0.0, 1.0);
    if mix_amt <= 1e-4 {
        return Ok(rgb16[..expected].to_vec());
    }

    let in_name = session
        .inputs()
        .first()
        .map(|i| i.name().to_string())
        .ok_or_else(|| "ONNX 模型缺少输入张量".to_string())?;

    let tile_w = tile_size.min(w).max(64);
    let tile_h = tile_size.min(h).max(64);
    let ov_x = if tile_w >= w { 0 } else { overlap.min(tile_w / 4) };
    let ov_y = if tile_h >= h { 0 } else { overlap.min(tile_h / 4) };

    let xs = tile_starts(w, tile_w, ov_x);
    let ys = tile_starts(h, tile_h, ov_y);
    let total_tiles = xs.len() * ys.len();
    let t0 = Instant::now();

    if let Some(p) = progress {
        let mut g = p.lock();
        g.done_tiles = 0;
        g.total_tiles = total_tiles;
        g.elapsed_sec = 0.0;
        g.stage = format!("AI 分块推理中 (0/{})...", total_tiles);
    }

    let mut acc_rgb = vec![0.0f32; w * h * 3];
    let mut acc_w = vec![0.0f32; w * h];
    let inv_u16 = 1.0 / 65535.0f32;
    let mut done_tiles = 0usize;

    for &y0 in &ys {
        let th = (h - y0).min(tile_h);
        let pad_h = (th + 7) & !7; // multiple of 8
        let wy = raised_cosine_1d(th, y0 > 0, y0 + th < h, ov_y);

        for &x0 in &xs {
            if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
                return Err("AI 降噪已取消".to_string());
            }

            let tw = (w - x0).min(tile_w);
            let pad_w = (tw + 7) & !7;
            let wx = raised_cosine_1d(tw, x0 > 0, x0 + tw < w, ov_x);

            // Pack NCHW [1, 3, pad_h, pad_w] with edge-clamp padding
            let plane = pad_h * pad_w;
            let mut nchw = vec![0.0f32; 3 * plane];
            for ty in 0..pad_h {
                let sy = y0 + ty.min(th - 1);
                let dst_row = ty * pad_w;
                let src_row = sy * w;
                for tx in 0..pad_w {
                    let sx = x0 + tx.min(tw - 1);
                    let p_idx = (src_row + sx) * 3;
                    let d_idx = dst_row + tx;
                    let r = rgb16[p_idx] as f32 * inv_u16;
                    let g = rgb16[p_idx + 1] as f32 * inv_u16;
                    let b = rgb16[p_idx + 2] as f32 * inv_u16;
                    if input_is_linear {
                        nchw[d_idx] = linear_to_srgb_f32(r);
                        nchw[plane + d_idx] = linear_to_srgb_f32(g);
                        nchw[2 * plane + d_idx] = linear_to_srgb_f32(b);
                    } else {
                        nchw[d_idx] = r;
                        nchw[plane + d_idx] = g;
                        nchw[2 * plane + d_idx] = b;
                    }
                }
            }

            let input_tensor = Tensor::from_array(([1usize, 3, pad_h, pad_w], nchw))
                .map_err(|e| format!("构造 ONNX 输入张量失败: {}", e))?;
            let outputs = session
                .run(ort::inputs![in_name.as_str() => input_tensor])
                .map_err(|e| format!("ONNX 推理失败: {}", e))?;
            let out0 = outputs
                .iter()
                .next()
                .map(|(_, v)| v)
                .ok_or_else(|| "ONNX 模型未返回输出张量".to_string())?;
            let (out_shape, out_data) = out0
                .try_extract_tensor::<f32>()
                .map_err(|e| format!("读取 ONNX 输出张量失败: {}", e))?;

            let dims: &[i64] = out_shape;
            if dims.len() != 4
                || dims[0] != 1
                || dims[1] != 3
                || dims[2] as usize != pad_h
                || dims[3] as usize != pad_w
            {
                return Err(format!(
                    "ONNX 输出张量维度不匹配: 期望 [1, 3, {}, {}], 实际 {:?}",
                    pad_h, pad_w, dims
                ));
            }
            if out_data.len() < 3 * plane {
                return Err(format!(
                    "ONNX 输出元素数不足: 期望至少 {}, 实际 {}",
                    3 * plane,
                    out_data.len()
                ));
            }

            // Accumulate weighted tile output back into full frame
            for ty in 0..th {
                let fy = y0 + ty;
                let w_row = wy[ty];
                let dst_row = fy * w;
                let src_row = ty * pad_w;
                for tx in 0..tw {
                    let fx = x0 + tx;
                    let wt = w_row * wx[tx];
                    let s_idx = src_row + tx;
                    let f_idx = dst_row + fx;
                    let c_idx = f_idx * 3;
                    let mut r = sanitize_unit_f32(out_data[s_idx]);
                    let mut g = sanitize_unit_f32(out_data[plane + s_idx]);
                    let mut b = sanitize_unit_f32(out_data[2 * plane + s_idx]);
                    if input_is_linear {
                        r = srgb_to_linear_f32(r);
                        g = srgb_to_linear_f32(g);
                        b = srgb_to_linear_f32(b);
                    }
                    acc_rgb[c_idx] += r * wt;
                    acc_rgb[c_idx + 1] += g * wt;
                    acc_rgb[c_idx + 2] += b * wt;
                    acc_w[f_idx] += wt;
                }
            }

            done_tiles += 1;
            if let Some(p) = progress {
                let mut g = p.lock();
                g.done_tiles = done_tiles;
                g.elapsed_sec = t0.elapsed().as_secs_f64();
                g.stage = format!("AI 分块推理中 ({}/{})...", done_tiles, total_tiles);
            }
        }
    }

    // Normalize weights and blend with original according to `strength`
    let mut out = vec![0u16; w * h * 3];
    for i in 0..(w * h) {
        let inv_w = if acc_w[i] > 1e-6 { 1.0 / acc_w[i] } else { 1.0 };
        let c = i * 3;
        for ch in 0..3 {
            let orig = rgb16[c + ch] as f32 * inv_u16;
            let den = (acc_rgb[c + ch] * inv_w).clamp(0.0, 1.0);
            let blended = (orig * (1.0 - mix_amt) + den * mix_amt).clamp(0.0, 1.0);
            out[c + ch] = (blended * 65535.0 + 0.5) as u16;
        }
    }

    Ok(out)
}

fn tile_starts(full: usize, tile: usize, overlap: usize) -> Vec<usize> {
    if full <= tile {
        return vec![0];
    }
    let step = (tile - overlap).max(1);
    let mut out = Vec::new();
    let mut pos = 0usize;
    loop {
        if pos + tile >= full {
            out.push(full - tile);
            break;
        }
        out.push(pos);
        pos += step;
    }
    out
}

fn raised_cosine_1d(len: usize, fade_start: bool, fade_end: bool, overlap: usize) -> Vec<f32> {
    let mut w = vec![1.0f32; len];
    if overlap == 0 {
        return w;
    }
    let ramp = overlap.min(len / 2);
    if fade_start && ramp > 0 {
        for (i, val) in w.iter_mut().take(ramp).enumerate() {
            let t = (i as f32 + 0.5) / ramp as f32;
            *val *= 0.5 - 0.5 * (std::f32::consts::PI * t).cos();
        }
    }
    if fade_end && ramp > 0 {
        for i in 0..ramp {
            let t = (i as f32 + 0.5) / ramp as f32;
            let f = 0.5 - 0.5 * (std::f32::consts::PI * t).cos();
            w[len - 1 - i] *= f;
        }
    }
    w
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_batched_matmul_einsum_variants() {
        assert_eq!(
            parse_batched_matmul_einsum("hbwpc,hbwqc->hbwpq"),
            Some(BatchedMatMulSpec {
                rank: 5,
                kind: BatchedMatMulKind::ABt,
            })
        );
        assert_eq!(
            parse_batched_matmul_einsum("hbwij,hbwjc->hbwic"),
            Some(BatchedMatMulSpec {
                rank: 5,
                kind: BatchedMatMulKind::AB,
            })
        );
        assert_eq!(
            parse_batched_matmul_einsum("bij,bjk->bik"),
            Some(BatchedMatMulSpec {
                rank: 3,
                kind: BatchedMatMulKind::AB,
            })
        );
        assert_eq!(
            parse_batched_matmul_einsum("bji,bjk->bik"),
            Some(BatchedMatMulSpec {
                rank: 3,
                kind: BatchedMatMulKind::AtB,
            })
        );
        assert_eq!(parse_batched_matmul_einsum("ij,jk->ik"), None); // rank 2
        assert_eq!(parse_batched_matmul_einsum("bij,bjk,bkl->bil"), None); // 3 inputs
        assert_eq!(parse_batched_matmul_einsum("...ij,...jk->...ik"), None); // ellipsis
        assert_eq!(parse_batched_matmul_einsum("bii->bi"), None); // trace/diag
    }

    #[test]
    fn test_scunet_onnx_tile_denoise_reduces_noise() {
        let model = PathBuf::from("models/scunet_color_real_psnr.onnx");
        if !model.exists() || find_ort_dylib().is_none() {
            eprintln!("Skipping ONNX integration test: model or ORT dylib not present");
            return;
        }

        let (mut sess, backend, _dylib) = create_ort_session(&model).expect("create ORT session");
        assert!(!backend.is_empty());

        // Synthesize a 96x72 clean gradient + strong deterministic Gaussian-like noise
        let w = 96u32;
        let h = 72u32;
        let mut clean = vec![0u16; (w * h * 3) as usize];
        let mut noisy = vec![0u16; (w * h * 3) as usize];
        let mut seed: u64 = 0x1234_5678_9ABC_DEF0;
        let mut next_noise = || -> f32 {
            // Sum of 4 uniform draws -> approximate zero-mean Gaussian
            let mut sum = 0.0f32;
            for _ in 0..4 {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                let u = ((seed >> 32) as f32) / (u32::MAX as f32) * 2.0 - 1.0;
                sum += u;
            }
            sum * 0.06 // ~sigma 0.07 in [0, 1]
        };

        for y in 0..h {
            for x in 0..w {
                let r = 0.25 + 0.5 * (x as f32 / w as f32);
                let g = 0.30 + 0.4 * (y as f32 / h as f32);
                let b = 0.40f32;
                let idx = ((y * w + x) * 3) as usize;
                for (c, base) in [r, g, b].into_iter().enumerate() {
                    clean[idx + c] = (base.clamp(0.0, 1.0) * 65535.0) as u16;
                    let n = (base + next_noise()).clamp(0.0, 1.0);
                    noisy[idx + c] = (n * 65535.0) as u16;
                }
            }
        }

        // Force multi-tile (tile_size=64, overlap=16) to also test feathering & padding!
        let denoised =
            run_tiled_denoise_rgb16(&mut sess, w, h, &noisy, 1.0, false, 64, 16, None, None)
                .expect("tiled SCUNet denoise");
        assert_eq!(denoised.len(), noisy.len());

        let mse = |a: &[u16], b: &[u16]| -> f64 {
            let s: f64 = a
                .iter()
                .zip(b.iter())
                .map(|(&x, &y)| {
                    let d = (x as f64 - y as f64) / 65535.0;
                    d * d
                })
                .sum();
            s / a.len() as f64
        };

        let mse_before = mse(&noisy, &clean);
        let mse_after = mse(&denoised, &clean);
        eprintln!(
            "SCUNet tiled regression: backend={} MSE before={:.6}, after={:.6} ({:.1}x cleaner)",
            backend,
            mse_before,
            mse_after,
            mse_before / mse_after.max(1e-9)
        );
        assert!(
            mse_after < mse_before * 0.25,
            "Expected SCUNet to reduce MSE by at least 4x (before={}, after={})",
            mse_before,
            mse_after
        );
    }
}
