use crate::gpu::{AspectMask, ColorMode, DenoiseMode, GradingParams, OverlayMode};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct ClipSidecar {
    pub grading: GradingParams,
    pub builtin_color_mode: ColorMode,
    pub lut_path: Option<String>,
    pub pipeline_mode: u8,
    pub cube_input_space: u8,
    pub cube_lut_strength: f32,
    pub adobe_path: Option<String>,
    pub adobe_strength: f32,
    pub adobe_loaded_basic_to_sliders: bool,
    pub in_point: Option<usize>,
    pub out_point: Option<usize>,
    pub loop_enabled: bool,
}

impl Default for ClipSidecar {
    fn default() -> Self {
        Self {
            grading: GradingParams::default(),
            builtin_color_mode: ColorMode::Rec709Filmic,
            lut_path: None,
            pipeline_mode: 0,
            cube_input_space: 0,
            cube_lut_strength: 1.0,
            adobe_path: None,
            adobe_strength: 1.0,
            adobe_loaded_basic_to_sliders: false,
            in_point: None,
            out_point: None,
            loop_enabled: true,
        }
    }
}

fn parse_finite_clamped(v: &str, lo: f32, hi: f32) -> Option<f32> {
    let x = v.parse::<f32>().ok()?;
    if x.is_finite() {
        Some(x.clamp(lo, hi))
    } else {
        None
    }
}

fn denoise_mode_to_i32(m: DenoiseMode) -> i32 {
    match m {
        DenoiseMode::Off => 0,
        DenoiseMode::Spatial => 1,
        DenoiseMode::Temporal => 2,
        DenoiseMode::Ai => 3,
        DenoiseMode::Hybrid => 4,
    }
}

fn denoise_mode_from_i32(v: i32) -> DenoiseMode {
    match v {
        1 => DenoiseMode::Spatial,
        2 => DenoiseMode::Temporal,
        3 => DenoiseMode::Ai,
        4 => DenoiseMode::Hybrid,
        _ => DenoiseMode::Off,
    }
}

fn color_mode_from_i32(v: i32) -> ColorMode {
    match v {
        1 => ColorMode::Rec709Standard,
        2 => ColorMode::DisplaySrgb,
        3 => ColorMode::SLog3,
        4 => ColorMode::LinearRaw,
        5 => ColorMode::SLog3SGamut3,
        _ => ColorMode::Rec709Filmic,
    }
}

pub fn sidecar_path_for(sraw_path: &Path) -> PathBuf {
    let mut os = sraw_path.as_os_str().to_os_string();
    os.push(".json");
    PathBuf::from(os)
}

fn escape_json_str(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 8);
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c => out.push(c),
        }
    }
    out
}

fn unescape_json_str(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars();
    while let Some(c) = chars.next() {
        if c == '\\' {
            if let Some(n) = chars.next() {
                match n {
                    '"' => out.push('"'),
                    '\\' => out.push('\\'),
                    'n' => out.push('\n'),
                    'r' => out.push('\r'),
                    't' => out.push('\t'),
                    other => out.push(other),
                }
            }
        } else {
            out.push(c);
        }
    }
    out
}

impl ClipSidecar {
    pub fn save(&self, sraw_path: &Path) -> std::io::Result<()> {
        let g = &self.grading;
        let lut_json = match &self.lut_path {
            Some(p) => format!("\"{}\"", escape_json_str(p)),
            None => "null".to_string(),
        };
        let adobe_json = match &self.adobe_path {
            Some(p) => format!("\"{}\"", escape_json_str(p)),
            None => "null".to_string(),
        };
        let in_json = self
            .in_point
            .map(|v| v.to_string())
            .unwrap_or_else(|| "null".to_string());
        let out_json = self
            .out_point
            .map(|v| v.to_string())
            .unwrap_or_else(|| "null".to_string());

        let finite = |x: f32, fallback: f32| if x.is_finite() { x } else { fallback };

        let text = format!(
            "{{\n\
  \"color_mode\": {},\n\
  \"builtin_color_mode\": {},\n\
  \"overlay_mode\": {},\n\
  \"aspect_mask\": {},\n\
  \"exposure\": {:.4},\n\
  \"contrast\": {:.4},\n\
  \"highlights\": {:.4},\n\
  \"shadows\": {:.4},\n\
  \"local_tone_strength\": {:.4},\n\
  \"highlight_recovery\": {},\n\
  \"temp\": {:.4},\n\
  \"tint\": {:.4},\n\
  \"saturation\": {:.4},\n\
  \"hot_pixel_thresh\": {:.4},\n\
  \"vignette\": {:.4},\n\
  \"focus_peaking\": {:.4},\n\
  \"soft_rolloff\": {},\n\
  \"full_res_demosaic\": {},\n\
  \"nr_enabled\": {},\n\
  \"denoise_mode\": {},\n\
  \"temporal_window\": {},\n\
  \"motion_thresh\": {:.4},\n\
  \"ai_strength\": {:.4},\n\
  \"chroma_nr\": {:.4},\n\
  \"luma_nr\": {:.4},\n\
  \"temporal_nr\": {:.4},\n\
  \"lut_strength\": {:.4},\n\
  \"lut_path\": {},\n\
  \"pipeline_mode\": {},\n\
  \"cube_input_space\": {},\n\
  \"cube_lut_strength\": {:.4},\n\
  \"adobe_path\": {},\n\
  \"adobe_strength\": {:.4},\n\
  \"adobe_loaded_basic_to_sliders\": {},\n\
  \"in_point\": {},\n\
  \"out_point\": {},\n\
  \"loop_enabled\": {}\n\
}}\n",
            g.color_mode as i32,
            self.builtin_color_mode as i32,
            g.overlay_mode as i32,
            g.aspect_mask as i32,
            finite(g.exposure, 0.0),
            finite(g.contrast, 0.0),
            finite(g.highlights, 0.0),
            finite(g.shadows, 0.0),
            finite(g.local_tone_strength, 0.65),
            g.highlight_recovery,
            finite(g.temp, 0.0),
            finite(g.tint, 0.0),
            finite(g.saturation, 1.0),
            finite(g.hot_pixel_thresh, 0.0),
            finite(g.vignette, 0.0),
            finite(g.focus_peaking, 0.0),
            g.soft_rolloff,
            g.full_res_demosaic,
            g.nr_enabled,
            denoise_mode_to_i32(g.denoise_mode),
            g.temporal_window,
            finite(g.motion_thresh, 0.40),
            finite(g.ai_strength, 0.75),
            finite(g.chroma_nr, 0.55),
            finite(g.luma_nr, 0.25),
            finite(g.temporal_nr, 0.55),
            finite(g.lut_strength, 1.0),
            lut_json,
            self.pipeline_mode,
            self.cube_input_space,
            finite(self.cube_lut_strength, 1.0),
            adobe_json,
            finite(self.adobe_strength, 1.0),
            self.adobe_loaded_basic_to_sliders,
            in_json,
            out_json,
            self.loop_enabled,
        );
        let dst = sidecar_path_for(sraw_path);
        let mut tmp_os = dst.as_os_str().to_os_string();
        tmp_os.push(".tmp");
        let tmp = PathBuf::from(tmp_os);
        {
            let mut f = fs::File::create(&tmp)?;
            f.write_all(text.as_bytes())?;
            f.flush()?;
        }
        if let Err(e) = fs::rename(&tmp, &dst) {
            if dst.exists() {
                let _ = fs::remove_file(&dst);
                if fs::rename(&tmp, &dst).is_ok() {
                    return Ok(());
                }
            }
            let _ = fs::remove_file(&tmp);
            return Err(e);
        }
        Ok(())
    }

    pub fn load(sraw_path: &Path) -> Option<Self> {
        let text = fs::read_to_string(sidecar_path_for(sraw_path)).ok()?;
        let mut sc = Self::default();
        let mut has_denoise_mode = false;
        let mut has_pipeline_mode = false;
        let mut has_builtin_color_mode = false;
        for line in text.lines() {
            let line = line.trim().trim_end_matches(',');
            let Some((k_raw, v_raw)) = line.split_once(':') else {
                continue;
            };
            let k = k_raw.trim().trim_matches('"');
            let v = v_raw.trim();
            match k {
                "color_mode" => {
                    sc.grading.color_mode = color_mode_from_i32(v.parse::<i32>().unwrap_or(0));
                }
                "builtin_color_mode" => {
                    sc.builtin_color_mode = color_mode_from_i32(v.parse::<i32>().unwrap_or(0));
                    has_builtin_color_mode = true;
                }
                "overlay_mode" => {
                    sc.grading.overlay_mode = match v.parse::<i32>().unwrap_or(0) {
                        1 => OverlayMode::FalseColor,
                        2 => OverlayMode::Zebra,
                        _ => OverlayMode::Off,
                    };
                }
                "aspect_mask" => {
                    sc.grading.aspect_mask = match v.parse::<i32>().unwrap_or(0) {
                        1 => AspectMask::Ratio239,
                        2 => AspectMask::Ratio185,
                        3 => AspectMask::Ratio43,
                        4 => AspectMask::Ratio916,
                        5 => AspectMask::ActionSafe90,
                        _ => AspectMask::Off,
                    };
                }
                "exposure" => {
                    if let Some(x) = parse_finite_clamped(v, -6.0, 6.0) {
                        sc.grading.exposure = x;
                    }
                }
                "contrast" => {
                    if let Some(x) = parse_finite_clamped(v, -1.0, 1.0) {
                        sc.grading.contrast = x;
                    }
                }
                "highlights" => {
                    if let Some(x) = parse_finite_clamped(v, -1.0, 1.0) {
                        sc.grading.highlights = x;
                    }
                }
                "shadows" => {
                    if let Some(x) = parse_finite_clamped(v, -1.0, 1.0) {
                        sc.grading.shadows = x;
                    }
                }
                "local_tone_strength" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.grading.local_tone_strength = x;
                    }
                }
                "highlight_recovery" => sc.grading.highlight_recovery = v == "true",
                "temp" => {
                    if let Some(x) = parse_finite_clamped(v, -2.0, 2.0) {
                        sc.grading.temp = x;
                    }
                }
                "tint" => {
                    if let Some(x) = parse_finite_clamped(v, -2.0, 2.0) {
                        sc.grading.tint = x;
                    }
                }
                "saturation" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 2.5) {
                        sc.grading.saturation = x;
                    }
                }
                "hot_pixel_thresh" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 0.5) {
                        sc.grading.hot_pixel_thresh = x;
                    }
                }
                "vignette" => {
                    if let Some(x) = parse_finite_clamped(v, -0.6, 1.5) {
                        sc.grading.vignette = x;
                    }
                }
                "focus_peaking" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.grading.focus_peaking = x;
                    }
                }
                "soft_rolloff" => sc.grading.soft_rolloff = v == "true",
                "full_res_demosaic" => sc.grading.full_res_demosaic = v == "true",
                "nr_enabled" => sc.grading.nr_enabled = v == "true",
                "denoise_mode" => {
                    if let Ok(x) = v.parse::<i32>() {
                        sc.grading.denoise_mode = denoise_mode_from_i32(x);
                        has_denoise_mode = true;
                    }
                }
                "temporal_window" => {
                    if let Ok(x) = v.parse::<u32>() {
                        sc.grading.temporal_window = if x >= 5 { 5 } else { 3 };
                    }
                }
                "motion_thresh" => {
                    if let Some(x) = parse_finite_clamped(v, 0.05, 1.0) {
                        sc.grading.motion_thresh = x;
                    }
                }
                "ai_strength" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.grading.ai_strength = x;
                    }
                }
                "chroma_nr" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.grading.chroma_nr = x;
                    }
                }
                "luma_nr" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.grading.luma_nr = x;
                    }
                }
                "temporal_nr" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.grading.temporal_nr = x;
                    }
                }
                "lut_strength" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.grading.lut_strength = x;
                    }
                }
                "lut_path" => {
                    if v != "null" && v.starts_with('"') && v.ends_with('"') && v.len() >= 2 {
                        sc.lut_path = Some(unescape_json_str(&v[1..v.len() - 1]));
                    }
                }
                "pipeline_mode" => {
                    if let Ok(x) = v.parse::<u8>() {
                        sc.pipeline_mode = x.min(2);
                        has_pipeline_mode = true;
                    }
                }
                "cube_input_space" => {
                    if let Ok(x) = v.parse::<u8>() {
                        sc.cube_input_space = x.min(3);
                    }
                }
                "cube_lut_strength" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.cube_lut_strength = x;
                    }
                }
                "adobe_path" => {
                    if v != "null" && v.starts_with('"') && v.ends_with('"') && v.len() >= 2 {
                        sc.adobe_path = Some(unescape_json_str(&v[1..v.len() - 1]));
                    }
                }
                "adobe_strength" => {
                    if let Some(x) = parse_finite_clamped(v, 0.0, 1.0) {
                        sc.adobe_strength = x;
                    }
                }
                "adobe_loaded_basic_to_sliders" => {
                    sc.adobe_loaded_basic_to_sliders = v == "true";
                }
                "in_point" => {
                    sc.in_point = v.parse::<usize>().ok();
                }
                "out_point" => {
                    sc.out_point = v.parse::<usize>().ok();
                }
                "loop_enabled" => sc.loop_enabled = v == "true",
                _ => {}
            }
        }
        // Backward compatibility with legacy sidecars written before denoise_mode/pipeline_mode existed
        if !has_builtin_color_mode {
            sc.builtin_color_mode = sc.grading.color_mode;
        }
        if !has_denoise_mode && sc.grading.nr_enabled {
            sc.grading.denoise_mode = DenoiseMode::Temporal;
        }
        if !has_pipeline_mode && sc.lut_path.is_some() && sc.grading.lut_strength > 0.0 {
            sc.pipeline_mode = 1;
            sc.cube_lut_strength = sc.grading.lut_strength;
        }
        Some(sc)
    }
}
