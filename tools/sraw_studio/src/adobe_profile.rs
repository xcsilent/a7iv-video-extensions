use crate::lut::{f32_to_f16, CubeLut3D};
use flate2::read::ZlibDecoder;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AdobeProfileKind {
    XmpXml,
    Dcp,
}

#[derive(Debug, Clone, Default)]
pub struct AdobeBasicParams {
    pub has_any: bool,
    pub exposure: f32,   // EV (-5..+5)
    pub contrast: f32,   // normalized (-1..+1) from XMP -100..+100
    pub highlights: f32, // normalized (-1..+1)
    pub shadows: f32,    // normalized (-1..+1)
    pub whites: f32,     // normalized (-1..+1)
    pub blacks: f32,     // normalized (-1..+1)
    pub temp_shift: f32, // normalized (-1..+1)
    pub tint_shift: f32, // normalized (-1..+1)
    pub saturation: f32, // multiplier delta (-1..+1)
    pub vibrance: f32,   // normalized (-1..+1)
}

#[derive(Debug, Clone, Default)]
pub struct AdobeHsl8 {
    pub has_any: bool,
    // Order: Red, Orange, Yellow, Green, Aqua, Blue, Purple, Magenta
    pub hue: [f32; 8], // -1..+1 (maps to roughly +/- 30 deg)
    pub sat: [f32; 8], // -1..+1
    pub lum: [f32; 8], // -1..+1
}

#[derive(Debug, Clone)]
pub struct DcpHueSatMap {
    pub hue_divs: usize,
    pub sat_divs: usize,
    pub val_divs: usize,
    /// Each entry is [hue_shift_deg, sat_scale, val_scale]
    pub data: Vec<[f32; 3]>,
}

#[derive(Debug, Clone)]
pub struct EmbeddedRgbTable {
    pub size: usize,
    pub data: Vec<[f32; 3]>,
}

#[derive(Debug, Clone)]
pub struct AdobeProfile {
    pub kind: AdobeProfileKind,
    #[allow(dead_code)]
    pub path: PathBuf,
    pub name: String,
    #[allow(dead_code)]
    pub camera_model: Option<String>,
    pub basic: AdobeBasicParams,
    pub tone_curve_master: Vec<(f32, f32)>,
    pub tone_curve_r: Vec<(f32, f32)>,
    pub tone_curve_g: Vec<(f32, f32)>,
    pub tone_curve_b: Vec<(f32, f32)>,
    pub hsl: AdobeHsl8,
    pub dcp_color_matrix: Option<[f32; 9]>,
    pub dcp_forward_matrix: Option<[f32; 9]>,
    pub dcp_illuminant: Option<u16>,
    pub dcp_hue_sat_map: Option<DcpHueSatMap>,
    pub dcp_hsm_srgb_encoding: bool,
    pub dcp_look_table: Option<DcpHueSatMap>,
    pub dcp_look_srgb_encoding: bool,
    pub dcp_tone_curve: Vec<(f32, f32)>,
    pub xmp_rgb_table: Option<EmbeddedRgbTable>,
    pub summary_badges: Vec<String>,
}

impl AdobeProfile {
    pub fn load(path: &Path) -> Result<Self, String> {
        let ext = path
            .extension()
            .map(|e| e.to_string_lossy().to_ascii_lowercase())
            .unwrap_or_default();
        match ext.as_str() {
            "dcp" => parse_dcp(path),
            "xmp" | "xml" => parse_xmp_xml(path),
            _ => Err(format!("不支持的 Adobe 配置文件扩展名: .{}", ext)),
        }
    }

    /// Bake this Adobe XMP/XML/DCP profile into a 33x33x33 GPU 3D LUT on sRGB-encoded input.
    /// If `include_basic` is false, basic grading sliders (exposure/contrast/highlights/shadows/WB/sat)
    /// are omitted from the LUT because they were loaded into the UI Primary Grading sliders instead.
    pub fn bake_to_lut3d(&self, include_basic: bool) -> CubeLut3D {
        const SIZE: u32 = 33;
        let s = SIZE as usize;
        let denom = (s - 1) as f32;
        let mut rgba16f = Vec::with_capacity(s * s * s * 4);
        let one = f32_to_f16(1.0);

        // Precompute Linear sRGB (shader output) -> Linear ProPhoto RGB (D50) matrix for DCP pipeline
        let dcp_srgb_to_prophoto = if self.dcp_forward_matrix.is_some() || self.dcp_color_matrix.is_some() {
            Some(dcp_srgb_to_prophoto_matrix(
                self.dcp_forward_matrix,
                self.dcp_color_matrix,
                self.dcp_illuminant,
            ))
        } else {
            None
        };
        // Precompute 33-entry sRGB -> Linear table (eliminates 107,778 powf calls per bake)
        let srgb_grid: [f32; 33] = std::array::from_fn(|i| i as f32 / denom);
        let lin_grid: [f32; 33] = std::array::from_fn(|i| srgb_to_linear(srgb_grid[i]));

        let has_dcp_curve = self.dcp_tone_curve.len() >= 2;
        let has_dcp_stage = dcp_srgb_to_prophoto.is_some()
            || self.dcp_hue_sat_map.is_some()
            || self.dcp_look_table.is_some()
            || has_dcp_curve;
        let has_basic = include_basic && self.basic.has_any;
        let needs_linear = has_dcp_stage || has_basic;

        // Precompute monotonic cubic Hermite tangents for every active tone curve once
        let dcp_curve_spline = MonotonicSpline::new(&self.dcp_tone_curve);
        let tc_master_spline = MonotonicSpline::new(&self.tone_curve_master);
        let tc_r_spline = MonotonicSpline::new(&self.tone_curve_r);
        let tc_g_spline = MonotonicSpline::new(&self.tone_curve_g);
        let tc_b_spline = MonotonicSpline::new(&self.tone_curve_b);

        for bi in 0..s {
            let b_srgb = srgb_grid[bi];
            let b_lin = lin_grid[bi];
            for gi in 0..s {
                let g_srgb = srgb_grid[gi];
                let g_lin = lin_grid[gi];
                for ri in 0..s {
                    let mut rgb = if needs_linear {
                        let mut lin = [lin_grid[ri], g_lin, b_lin];

                        // 1. DNG/DCP Pipeline in ProPhoto RGB (D50) per Adobe DNG 1.4 Specification:
                        //    Linear sRGB (shader) -> Camera RGB -> XYZ_D50 -> ProPhoto RGB
                        //    -> HueSatMap (with optional sRGB encoding)
                        //    -> LookTable (with optional sRGB encoding)
                        //    -> ProfileToneCurve -> Bradford D50->D65 -> Linear sRGB
                        if has_dcp_stage {
                            let to_pp = dcp_srgb_to_prophoto.unwrap_or(SRGB_D65_TO_PROPHOTO);
                            let mut pp = mat3_mul(to_pp, lin);
                            pp = [pp[0].max(0.0), pp[1].max(0.0), pp[2].max(0.0)];

                            if let Some(ref hsm) = self.dcp_hue_sat_map {
                                pp = apply_dcp_huesatmap_encoded(pp, hsm, self.dcp_hsm_srgb_encoding);
                            }
                            if let Some(ref lt) = self.dcp_look_table {
                                pp = apply_dcp_huesatmap_encoded(pp, lt, self.dcp_look_srgb_encoding);
                            }
                            if let Some(ref sp) = dcp_curve_spline {
                                pp[0] = sp.eval(pp[0].clamp(0.0, 1.0));
                                pp[1] = sp.eval(pp[1].clamp(0.0, 1.0));
                                pp[2] = sp.eval(pp[2].clamp(0.0, 1.0));
                            }
                            lin = mat3_mul(PROPHOTO_TO_SRGB_D65, pp);
                            lin = [lin[0].max(0.0), lin[1].max(0.0), lin[2].max(0.0)];
                        }

                        // 2. XMP Basic parameters (only when user chose "keep sliders at 0 / overlay")
                        if has_basic {
                            lin = apply_basic_params(lin, &self.basic);
                        }

                        [
                            linear_to_srgb(lin[0].clamp(0.0, 1.0)),
                            linear_to_srgb(lin[1].clamp(0.0, 1.0)),
                            linear_to_srgb(lin[2].clamp(0.0, 1.0)),
                        ]
                    } else {
                        [srgb_grid[ri], g_srgb, b_srgb]
                    };

                    // 3. XMP ToneCurve (Master + R/G/B) in display/sRGB space
                    if let Some(ref sp) = tc_master_spline {
                        rgb[0] = sp.eval(rgb[0]);
                        rgb[1] = sp.eval(rgb[1]);
                        rgb[2] = sp.eval(rgb[2]);
                    }
                    if let Some(ref sp) = tc_r_spline {
                        rgb[0] = sp.eval(rgb[0]);
                    }
                    if let Some(ref sp) = tc_g_spline {
                        rgb[1] = sp.eval(rgb[1]);
                    }
                    if let Some(ref sp) = tc_b_spline {
                        rgb[2] = sp.eval(rgb[2]);
                    }

                    // 4. XMP 8-band HSL
                    if self.hsl.has_any {
                        rgb = apply_hsl8(rgb, &self.hsl);
                    }

                    // 5. XMP embedded Creative Profile 3D RGBTable
                    if let Some(ref tbl) = self.xmp_rgb_table {
                        rgb = sample_rgb_table(tbl, rgb);
                    }

                    rgba16f.push(f32_to_f16(rgb[0].clamp(0.0, 1.0)));
                    rgba16f.push(f32_to_f16(rgb[1].clamp(0.0, 1.0)));
                    rgba16f.push(f32_to_f16(rgb[2].clamp(0.0, 1.0)));
                    rgba16f.push(one);
                }
            }
        }

        CubeLut3D {
            name: self.name.clone(),
            size: SIZE,
            domain_min: [0.0, 0.0, 0.0],
            domain_max: [1.0, 1.0, 1.0],
            rgba16f,
        }
    }
}

// =========================================================================
// Adobe XMP / XML Parser
// =========================================================================

fn parse_xmp_xml(path: &Path) -> Result<AdobeProfile, String> {
    let text = fs::read_to_string(path).map_err(|e| format!("读取 XMP/XML 失败: {}", e))?;
    let default_name = path
        .file_stem()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| "Adobe XMP".into());

    let name = extract_xmp_attr(&text, "crs:Name")
        .or_else(|| extract_xmp_tag_text(&text, "crs:Name"))
        .filter(|s| !s.is_empty())
        .unwrap_or(default_name);

    let mut basic = AdobeBasicParams::default();
    let mut badges = vec!["XMP".to_string()];

    if let Some(v) = extract_xmp_f32(&text, "crs:Exposure2012")
        .or_else(|| extract_xmp_f32(&text, "crs:Exposure"))
    {
        basic.exposure = v.clamp(-5.0, 5.0);
        if basic.exposure.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:Contrast2012")
        .or_else(|| extract_xmp_f32(&text, "crs:Contrast"))
    {
        basic.contrast = (v / 100.0).clamp(-1.0, 1.0);
        if basic.contrast.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:Highlights2012") {
        basic.highlights = (v / 100.0).clamp(-1.0, 1.0);
        if basic.highlights.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:Shadows2012") {
        basic.shadows = (v / 100.0).clamp(-1.0, 1.0);
        if basic.shadows.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:Whites2012") {
        basic.whites = (v / 100.0).clamp(-1.0, 1.0);
        if basic.whites.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:Blacks2012") {
        basic.blacks = (v / 100.0).clamp(-1.0, 1.0);
        if basic.blacks.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:IncrementalTemperature") {
        basic.temp_shift = (v / 100.0).clamp(-1.0, 1.0);
        if basic.temp_shift.abs() > 0.001 {
            basic.has_any = true;
        }
    } else if let Some(k) = extract_xmp_f32(&text, "crs:Temperature") {
        // Map Kelvin relative to 5500K neutral
        basic.temp_shift = ((k - 5500.0) / 4500.0).clamp(-1.0, 1.0);
        if basic.temp_shift.abs() > 0.01 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:IncrementalTint")
        .or_else(|| extract_xmp_f32(&text, "crs:Tint"))
    {
        basic.tint_shift = (v / 100.0).clamp(-1.0, 1.0);
        if basic.tint_shift.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:Saturation") {
        basic.saturation = (v / 100.0).clamp(-1.0, 1.0);
        if basic.saturation.abs() > 0.001 {
            basic.has_any = true;
        }
    }
    if let Some(v) = extract_xmp_f32(&text, "crs:Vibrance") {
        basic.vibrance = (v / 100.0).clamp(-1.0, 1.0);
        if basic.vibrance.abs() > 0.001 {
            basic.has_any = true;
        }
    }

    if basic.has_any {
        badges.push("基础调色".to_string());
    }

    let tone_curve_master = extract_xmp_curve(&text, "crs:ToneCurvePV2012");
    let tone_curve_r = extract_xmp_curve(&text, "crs:ToneCurvePV2012Red");
    let tone_curve_g = extract_xmp_curve(&text, "crs:ToneCurvePV2012Green");
    let tone_curve_b = extract_xmp_curve(&text, "crs:ToneCurvePV2012Blue");
    if !is_identity_curve(&tone_curve_master)
        || !is_identity_curve(&tone_curve_r)
        || !is_identity_curve(&tone_curve_g)
        || !is_identity_curve(&tone_curve_b)
    {
        badges.push("曲线".to_string());
    }

    let mut hsl = AdobeHsl8::default();
    let colors = [
        "Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta",
    ];
    for (i, c) in colors.iter().enumerate() {
        if let Some(v) = extract_xmp_f32(&text, &format!("crs:HueAdjustment{}", c)) {
            hsl.hue[i] = (v / 100.0).clamp(-1.0, 1.0);
            if hsl.hue[i].abs() > 0.001 {
                hsl.has_any = true;
            }
        }
        if let Some(v) = extract_xmp_f32(&text, &format!("crs:SaturationAdjustment{}", c)) {
            hsl.sat[i] = (v / 100.0).clamp(-1.0, 1.0);
            if hsl.sat[i].abs() > 0.001 {
                hsl.has_any = true;
            }
        }
        if let Some(v) = extract_xmp_f32(&text, &format!("crs:LuminanceAdjustment{}", c)) {
            hsl.lum[i] = (v / 100.0).clamp(-1.0, 1.0);
            if hsl.lum[i].abs() > 0.001 {
                hsl.has_any = true;
            }
        }
    }
    if hsl.has_any {
        badges.push("HSL".to_string());
    }

    // Lightroom / ACR Creative Profiles put a 32-hex MD5 hash in `crs:RGBTable` and store
    // the ASCII85+zlib payload in `crs:Table_<MD5>` (inline payloads are also supported).
    let xmp_rgb_table = extract_xmp_attr(&text, "crs:RGBTable")
        .or_else(|| extract_xmp_tag_text(&text, "crs:RGBTable"))
        .and_then(|val| {
            let trimmed = val.trim();
            if trimmed.len() == 32 && trimmed.bytes().all(|b| b.is_ascii_hexdigit()) {
                let upper_key = format!("crs:Table_{}", trimmed.to_ascii_uppercase());
                let exact_key = format!("crs:Table_{}", trimmed);
                let lower_key = format!("crs:Table_{}", trimmed.to_ascii_lowercase());
                let payload = extract_xmp_attr(&text, &exact_key)
                    .or_else(|| extract_xmp_attr(&text, &upper_key))
                    .or_else(|| extract_xmp_attr(&text, &lower_key))
                    .or_else(|| extract_xmp_tag_text(&text, &exact_key))
                    .or_else(|| extract_xmp_tag_text(&text, &upper_key))
                    .or_else(|| extract_xmp_tag_text(&text, &lower_key))?;
                decode_adobe_rgb_table(&payload).ok()
            } else {
                decode_adobe_rgb_table(trimmed).ok()
            }
        });
    if xmp_rgb_table.is_some() {
        badges.push("3D RGBTable".to_string());
    }

    Ok(AdobeProfile {
        kind: AdobeProfileKind::XmpXml,
        path: path.to_path_buf(),
        name,
        camera_model: extract_xmp_attr(&text, "crs:CameraModelRestriction"),
        basic,
        tone_curve_master,
        tone_curve_r,
        tone_curve_g,
        tone_curve_b,
        hsl,
        dcp_color_matrix: None,
        dcp_forward_matrix: None,
        dcp_illuminant: None,
        dcp_hue_sat_map: None,
        dcp_hsm_srgb_encoding: false,
        dcp_look_table: None,
        dcp_look_srgb_encoding: false,
        dcp_tone_curve: Vec::new(),
        xmp_rgb_table,
        summary_badges: badges,
    })
}

fn extract_xmp_attr(text: &str, key: &str) -> Option<String> {
    let needle = format!("{}=", key);
    let idx = text.find(&needle)?;
    let rest = &text[idx + needle.len()..];
    let quote = rest.bytes().next()?;
    if quote != b'"' && quote != b'\'' {
        return None;
    }
    let after = &rest[1..];
    let end = after.find(quote as char)?;
    Some(after[..end].trim().to_string())
}

fn extract_xmp_tag_text(text: &str, tag: &str) -> Option<String> {
    let open = format!("<{}", tag);
    let close = format!("</{}>", tag);
    let i0 = text.find(&open)?;
    let body_start = text[i0..].find('>')? + i0 + 1;
    let i1 = text[body_start..].find(&close)? + body_start;
    let inner = &text[body_start..i1];
    // Handle <rdf:li xml:lang="x-default">Name</rdf:li>
    if let Some(li0) = inner.find("<rdf:li") {
        let s = inner[li0..].find('>')? + li0 + 1;
        let e = inner[s..].find("</rdf:li>")? + s;
        return Some(inner[s..e].trim().to_string());
    }
    Some(inner.trim().to_string())
}

fn extract_xmp_f32(text: &str, key: &str) -> Option<f32> {
    extract_xmp_attr(text, key)?.parse::<f32>().ok()
}

fn extract_xmp_curve(text: &str, tag: &str) -> Vec<(f32, f32)> {
    let open = format!("<{}>", tag);
    let close = format!("</{}>", tag);
    let Some(i0) = text.find(&open) else {
        return Vec::new();
    };
    let body_start = i0 + open.len();
    let Some(rel_end) = text[body_start..].find(&close) else {
        return Vec::new();
    };
    let inner = &text[body_start..body_start + rel_end];
    let mut pts = Vec::new();
    let mut cursor = inner;
    while let Some(li0) = cursor.find("<rdf:li>") {
        let after = &cursor[li0 + 8..];
        let Some(li1) = after.find("</rdf:li>") else {
            break;
        };
        let item = after[..li1].trim();
        let mut parts = item.split(',');
        if let (Some(xs), Some(ys)) = (parts.next(), parts.next()) {
            if let (Ok(x), Ok(y)) = (xs.trim().parse::<f32>(), ys.trim().parse::<f32>()) {
                pts.push(((x / 255.0).clamp(0.0, 1.0), (y / 255.0).clamp(0.0, 1.0)));
            }
        }
        cursor = &after[li1 + 9..];
    }
    pts.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    pts
}

fn is_identity_curve(pts: &[(f32, f32)]) -> bool {
    if pts.len() < 2 {
        return true;
    }
    pts.iter().all(|&(x, y)| (x - y).abs() < 0.005)
}

/// Decode Adobe Creative Profile `crs:RGBTable` / `crs:Table_<MD5>` (custom ASCII85 + zlib-compressed binary table).
fn decode_adobe_rgb_table(encoded: &str) -> Result<EmbeddedRgbTable, String> {
    // Adobe uses a 4-byte LE uncompressed length prefix followed by zlib stream, encoded in Adobe ASCII85
    let raw = decode_adobe_ascii85(encoded)?;
    if raw.len() < 8 {
        return Err("RGBTable 数据过短".into());
    }
    // Guard against Zlib bomb OOM: max valid 65^3 RGB u16 table + header/footer is < 2 MiB.
    const MAX_RGB_TABLE_DECOMP: u64 = 8 * 1024 * 1024;
    let decoder = ZlibDecoder::new(&raw[4..]);
    let mut decompressed = Vec::new();
    decoder
        .take(MAX_RGB_TABLE_DECOMP + 1)
        .read_to_end(&mut decompressed)
        .map_err(|e| format!("RGBTable zlib 解压失败: {}", e))?;
    if decompressed.len() as u64 > MAX_RGB_TABLE_DECOMP {
        return Err("RGBTable 解压后超出安全大小限制".into());
    }

    // Standard Adobe ACR RGBTable binary layout:
    //   [0..20)            : 20-byte header (dim = u32 LE at offset 16)
    //   [20..20 + dim^3*6) : dim^3 RGB u16 triples in R-major, G-middle, B-fastest order
    //   [tail .. +20)      : optional 20-byte footer (color space / gamma / min / max / gamut)
    const HEADER_BYTES: usize = 20;
    if decompressed.len() < HEADER_BYTES + 48 {
        return Err("RGBTable 解压后长度不足".into());
    }
    let dim = u32::from_le_bytes([
        decompressed[16],
        decompressed[17],
        decompressed[18],
        decompressed[19],
    ]) as usize;
    if !(2..=65).contains(&dim) {
        return Err("RGBTable 维度超出范围".into());
    }
    let needed = dim * dim * dim * 6;
    if decompressed.len() < HEADER_BYTES + needed {
        return Err("RGBTable 像素表长度不匹配".into());
    }
    let start = if decompressed.len() == 32 + needed {
        32
    } else {
        HEADER_BYTES
    };
    let mut data = Vec::with_capacity(dim * dim * dim);
    for chunk in decompressed[start..start + needed].chunks_exact(6) {
        let r = u16::from_le_bytes([chunk[0], chunk[1]]) as f32 / 65535.0;
        let g = u16::from_le_bytes([chunk[2], chunk[3]]) as f32 / 65535.0;
        let b = u16::from_le_bytes([chunk[4], chunk[5]]) as f32 / 65535.0;
        data.push([r, g, b]);
    }
    Ok(EmbeddedRgbTable { size: dim, data })
}

fn decode_adobe_ascii85(s: &str) -> Result<Vec<u8>, String> {
    // Adobe custom 85-char table (LSB-first base-85 per 4-byte LE word)
    const ALPHABET: &[u8; 85] =
        b"0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-:+=^!/*?&<>()[]{}@%$#";
    let mut lut = [255u8; 256];
    for (i, &c) in ALPHABET.iter().enumerate() {
        lut[c as usize] = i as u8;
    }
    let mut out = Vec::with_capacity(s.len() * 4 / 5);
    let mut group = [0u64; 5];
    let mut count = 0usize;
    for b in s.bytes() {
        if b.is_ascii_whitespace() {
            continue;
        }
        let v = lut[b as usize];
        if v == 255 {
            return Err("ASCII85 非法字符".into());
        }
        group[count] = v as u64;
        count += 1;
        if count == 5 {
            let val = group[0]
                + group[1] * 85
                + group[2] * 7_225
                + group[3] * 614_125
                + group[4] * 52_200_625;
            if val > u32::MAX as u64 {
                return Err("ASCII85 数值溢出".into());
            }
            out.extend_from_slice(&(val as u32).to_le_bytes());
            count = 0;
        }
    }
    if count > 1 {
        let mut val = 0u64;
        let mut mult = 1u64;
        for &g in group.iter().take(count) {
            val += g * mult;
            mult *= 85;
        }
        if val > u32::MAX as u64 {
            return Err("ASCII85 尾部数值溢出".into());
        }
        let bytes = (val as u32).to_le_bytes();
        out.extend_from_slice(&bytes[..(count - 1)]);
    }
    Ok(out)
}

// =========================================================================
// Adobe DCP (DNG Camera Profile) Binary Parser
// =========================================================================

fn parse_dcp(path: &Path) -> Result<AdobeProfile, String> {
    let data = fs::read(path).map_err(|e| format!("读取 DCP 文件失败: {}", e))?;
    if data.len() < 16 {
        return Err("DCP 文件过小".into());
    }
    let le = match (&data[0..2], &data[2..4]) {
        (b"II", [0x52, 0x43]) => true,  // Little-endian DNG Profile ("IIRC", magic 0x4352)
        (b"MM", [0x43, 0x52]) => false, // Big-endian DNG Profile ("MMCR")
        _ => return Err("无效的 DCP 文件魔数（需为 Adobe DNG Camera Profile）".into()),
    };

    let r16 = |o: usize| -> u16 {
        if o + 2 > data.len() {
            return 0;
        }
        if le {
            u16::from_le_bytes([data[o], data[o + 1]])
        } else {
            u16::from_be_bytes([data[o], data[o + 1]])
        }
    };
    let r32 = |o: usize| -> u32 {
        if o + 4 > data.len() {
            return 0;
        }
        if le {
            u32::from_le_bytes([data[o], data[o + 1], data[o + 2], data[o + 3]])
        } else {
            u32::from_be_bytes([data[o], data[o + 1], data[o + 2], data[o + 3]])
        }
    };
    let rf32 = |o: usize| -> f32 { f32::from_bits(r32(o)) };

    let ifd_off = r32(4) as usize;
    if ifd_off + 2 > data.len() {
        return Err("DCP IFD 偏移越界".into());
    }
    let num_entries = r16(ifd_off) as usize;

    let mut profile_name: Option<String> = None;
    let mut camera_model: Option<String> = None;
    let mut illum1: Option<u16> = None;
    let mut illum2: Option<u16> = None;
    let mut cm1: Option<[f32; 9]> = None;
    let mut cm2: Option<[f32; 9]> = None;
    let mut fm1: Option<[f32; 9]> = None;
    let mut fm2: Option<[f32; 9]> = None;
    let mut hsm_dims: Option<[usize; 3]> = None;
    let mut hsm_data1: Option<Vec<[f32; 3]>> = None;
    let mut hsm_data2: Option<Vec<[f32; 3]>> = None;
    let mut hsm_encoding: u32 = 0;
    let mut look_dims: Option<[usize; 3]> = None;
    let mut look_data: Option<Vec<[f32; 3]>> = None;
    let mut look_encoding: u32 = 0;
    let mut tone_curve: Vec<(f32, f32)> = Vec::new();

    for i in 0..num_entries {
        let eo = ifd_off + 2 + i * 12;
        if eo + 12 > data.len() {
            break;
        }
        let tag = r16(eo);
        let typ = r16(eo + 2);
        let count = r32(eo + 4) as usize;
        let val_or_off = r32(eo + 8) as usize;

        let type_size = match typ {
            1 | 2 | 6 | 7 => 1usize,
            3 | 8 => 2,
            4 | 9 | 11 => 4,
            5 | 10 | 12 => 8,
            _ => 1,
        };
        let total_bytes = count.saturating_mul(type_size);
        let data_off = if total_bytes <= 4 { eo + 8 } else { val_or_off };
        if data_off + total_bytes > data.len() {
            continue;
        }

        let read_str = || -> String {
            let slice = &data[data_off..data_off + total_bytes];
            let end = slice.iter().position(|&b| b == 0).unwrap_or(slice.len());
            String::from_utf8_lossy(&slice[..end]).trim().to_string()
        };

        let read_srational9 = || -> Option<[f32; 9]> {
            if count < 9 || typ != 10 {
                return None;
            }
            let mut m = [0.0f32; 9];
            for k in 0..9 {
                let num = r32(data_off + k * 8) as i32 as f32;
                let den = r32(data_off + k * 8 + 4) as i32 as f32;
                m[k] = if den.abs() > 1e-6 { num / den } else { 0.0 };
            }
            Some(m)
        };

        let read_f32_triples = || -> Option<Vec<[f32; 3]>> {
            if typ != 11 || count < 3 {
                return None;
            }
            let n = count / 3;
            let mut out = Vec::with_capacity(n);
            for k in 0..n {
                out.push([
                    rf32(data_off + (k * 3) * 4),
                    rf32(data_off + (k * 3 + 1) * 4),
                    rf32(data_off + (k * 3 + 2) * 4),
                ]);
            }
            Some(out)
        };

        match tag {
            0xC614 => camera_model = Some(read_str()),
            0xC6F8 => profile_name = Some(read_str()),
            0xC65A => {
                if count >= 1 && typ == 3 {
                    illum1 = Some(r16(data_off));
                }
            }
            0xC65B => {
                if count >= 1 && typ == 3 {
                    illum2 = Some(r16(data_off));
                }
            }
            0xC621 => cm1 = read_srational9(),
            0xC622 => cm2 = read_srational9(),
            0xC714 => fm1 = read_srational9(),
            0xC715 => fm2 = read_srational9(),
            0xC6F3 => {
                if count >= 3 && typ == 4 {
                    hsm_dims = Some([
                        r32(data_off) as usize,
                        r32(data_off + 4) as usize,
                        r32(data_off + 8) as usize,
                    ]);
                }
            }
            0xC6F4 => hsm_data1 = read_f32_triples(),
            0xC6F5 => hsm_data2 = read_f32_triples(),
            0xC7A3 => {
                if count >= 1 && typ == 4 {
                    hsm_encoding = r32(data_off);
                }
            }
            0xC725 => {
                if count >= 3 && typ == 4 {
                    look_dims = Some([
                        r32(data_off) as usize,
                        r32(data_off + 4) as usize,
                        r32(data_off + 8) as usize,
                    ]);
                }
            }
            0xC726 => look_data = read_f32_triples(),
            0xC7A4 => {
                if count >= 1 && typ == 4 {
                    look_encoding = r32(data_off);
                }
            }
            0xC6FC => {
                // ProfileToneCurve: pairs of f32 (x, y)
                if typ == 11 && count >= 4 {
                    let n = count / 2;
                    for k in 0..n {
                        let x = rf32(data_off + (k * 2) * 4).clamp(0.0, 1.0);
                        let y = rf32(data_off + (k * 2 + 1) * 4).clamp(0.0, 1.0);
                        tone_curve.push((x, y));
                    }
                }
            }
            _ => {}
        }
    }

    // Choose the daylight illuminant slot (D65=21, D55=20, D50=23, Daylight=1); fallback to slot 2 then slot 1
    let is_daylight = |il: Option<u16>| matches!(il, Some(21 | 20 | 23 | 1));
    let prefer_slot1 = is_daylight(illum1) && !is_daylight(illum2);
    let chosen_cm = if prefer_slot1 { cm1.or(cm2) } else { cm2.or(cm1) };
    let chosen_fm = if prefer_slot1 { fm1.or(fm2) } else { fm2.or(fm1) };
    let chosen_illum = if prefer_slot1 {
        illum1.or(illum2)
    } else {
        illum2.or(illum1)
    };
    let chosen_hsm_raw = if prefer_slot1 {
        hsm_data1.or(hsm_data2)
    } else {
        hsm_data2.or(hsm_data1)
    };
    let chosen_hsm = match (hsm_dims, chosen_hsm_raw) {
        (Some([hd, sd, vd]), Some(d))
            if hd > 0
                && sd > 0
                && vd > 0
                && hd
                    .checked_mul(sd)
                    .and_then(|v| v.checked_mul(vd))
                    .is_some_and(|tot| d.len() >= tot) =>
        {
            Some(DcpHueSatMap {
                hue_divs: hd,
                sat_divs: sd,
                val_divs: vd,
                data: d,
            })
        }
        _ => None,
    };
    let chosen_look = match (look_dims, look_data) {
        (Some([hd, sd, vd]), Some(d))
            if hd > 0
                && sd > 0
                && vd > 0
                && hd
                    .checked_mul(sd)
                    .and_then(|v| v.checked_mul(vd))
                    .is_some_and(|tot| d.len() >= tot) =>
        {
            Some(DcpHueSatMap {
                hue_divs: hd,
                sat_divs: sd,
                val_divs: vd,
                data: d,
            })
        }
        _ => None,
    };

    let mut badges = vec!["DCP".to_string()];
    if chosen_fm.is_some() {
        badges.push("ForwardMatrix".to_string());
    } else if chosen_cm.is_some() {
        badges.push("ColorMatrix".to_string());
    }
    if chosen_hsm.is_some() {
        badges.push("HueSatMap".to_string());
    }
    if chosen_look.is_some() {
        badges.push("LookTable".to_string());
    }
    if tone_curve.len() >= 2 {
        badges.push("ToneCurve".to_string());
    }

    let name = profile_name
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            path.file_stem()
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_else(|| "Adobe DCP".into())
        });

    Ok(AdobeProfile {
        kind: AdobeProfileKind::Dcp,
        path: path.to_path_buf(),
        name,
        camera_model,
        basic: AdobeBasicParams::default(),
        tone_curve_master: Vec::new(),
        tone_curve_r: Vec::new(),
        tone_curve_g: Vec::new(),
        tone_curve_b: Vec::new(),
        hsl: AdobeHsl8::default(),
        dcp_color_matrix: chosen_cm,
        dcp_forward_matrix: chosen_fm,
        dcp_illuminant: chosen_illum,
        dcp_hue_sat_map: chosen_hsm,
        dcp_hsm_srgb_encoding: hsm_encoding == 1,
        dcp_look_table: chosen_look,
        dcp_look_srgb_encoding: look_encoding == 1,
        dcp_tone_curve: tone_curve,
        xmp_rgb_table: None,
        summary_badges: badges,
    })
}

// =========================================================================
// Color Math Helpers for 33x33x33 LUT Baking
// =========================================================================

fn srgb_to_linear(v: f32) -> f32 {
    if v <= 0.04045 {
        v / 12.92
    } else {
        ((v + 0.055) / 1.055).powf(2.4)
    }
}

fn linear_to_srgb(v: f32) -> f32 {
    if v <= 0.0031308 {
        12.92 * v
    } else {
        1.055 * v.powf(1.0 / 2.4) - 0.055
    }
}

fn mat3_mul(m: [f32; 9], v: [f32; 3]) -> [f32; 3] {
    [
        m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
        m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
        m[6] * v[0] + m[7] * v[1] + m[8] * v[2],
    ]
}

fn mat3_mat3(a: [f32; 9], b: [f32; 9]) -> [f32; 9] {
    let mut o = [0.0f32; 9];
    for r in 0..3 {
        for c in 0..3 {
            o[r * 3 + c] =
                a[r * 3] * b[c] + a[r * 3 + 1] * b[3 + c] + a[r * 3 + 2] * b[6 + c];
        }
    }
    o
}

fn mat3_inv(m: [f32; 9]) -> Option<[f32; 9]> {
    let c00 = m[4] * m[8] - m[5] * m[7];
    let c01 = -(m[3] * m[8] - m[5] * m[6]);
    let c02 = m[3] * m[7] - m[4] * m[6];
    let det = m[0] * c00 + m[1] * c01 + m[2] * c02;
    if det.abs() < 1e-7 {
        return None;
    }
    let inv = 1.0 / det;
    Some([
        c00 * inv,
        -(m[1] * m[8] - m[2] * m[7]) * inv,
        (m[1] * m[5] - m[2] * m[4]) * inv,
        c01 * inv,
        (m[0] * m[8] - m[2] * m[6]) * inv,
        -(m[0] * m[5] - m[2] * m[3]) * inv,
        c02 * inv,
        -(m[0] * m[7] - m[1] * m[6]) * inv,
        (m[0] * m[4] - m[1] * m[3]) * inv,
    ])
}

// Exact inverse of `CAM_TO_REC709` in `src/shaders.wgsl` (row-major, row sums = 1.0)
const INV_SHADER_CAM_TO_REC709: [f32; 9] = [
    0.6094374, 0.2523563, 0.1382063,
    0.0767073, 0.7091201, 0.2141725,
    0.0238957, 0.2232776, 0.7528267,
];

// XYZ_D50 -> Linear ProPhoto RGB (ISO 22028-2 / DNG 1.4)
const XYZ_D50_TO_PROPHOTO: [f32; 9] = [
     1.3459434, -0.2556075, -0.0511118,
    -0.5445988,  1.5081673,  0.0205351,
     0.0000000,  0.0000000,  1.2118128,
];

// Linear ProPhoto RGB (D50) -> Bradford D50->D65 -> Linear sRGB (D65)
const PROPHOTO_TO_SRGB_D65: [f32; 9] = [
     2.0343025, -0.7275153, -0.3067872,
    -0.2288044,  1.2317274, -0.0029229,
    -0.0085626, -0.1532634,  1.1618260,
];

// Linear sRGB (D65) -> Bradford D65->D50 -> Linear ProPhoto RGB (D50)
const SRGB_D65_TO_PROPHOTO: [f32; 9] = [
    0.5292901, 0.3301172, 0.1405927,
    0.0983604, 0.8734694, 0.0281701,
    0.0168762, 0.1176575, 0.8654663,
];

fn illuminant_xyz_white(illum: Option<u16>) -> [f32; 3] {
    match illum {
        Some(17 | 3) => [1.09850, 1.00000, 0.35585],  // Standard Illuminant A (2856K)
        Some(23) => [0.96422, 1.00000, 0.82521],      // D50 (5003K)
        Some(20) => [0.95682, 1.00000, 0.92149],      // D55 (5503K)
        Some(19) => [0.94972, 1.00000, 1.22638],      // D75 (7504K)
        _ => [0.950456, 1.00000, 1.089058],           // D65 (6504K, Daylight / default)
    }
}

fn bradford_cat_matrix(src_white: [f32; 3], dst_white: [f32; 3]) -> [f32; 9] {
    const M_BRAD: [f32; 9] = [
         0.8951000,  0.2664000, -0.1614000,
        -0.7502000,  1.7135000,  0.0367000,
         0.0389000, -0.0685000,  1.0296000,
    ];
    const M_BRAD_INV: [f32; 9] = [
         0.9869929, -0.1470543,  0.1599627,
         0.4323053,  0.5183603,  0.0492912,
        -0.0085287,  0.0400428,  0.9684867,
    ];
    let src_cone = mat3_mul(M_BRAD, src_white);
    let dst_cone = mat3_mul(M_BRAD, dst_white);
    let scale = [
        if src_cone[0].abs() > 1e-6 { dst_cone[0] / src_cone[0] } else { 1.0 }, 0.0, 0.0,
        0.0, if src_cone[1].abs() > 1e-6 { dst_cone[1] / src_cone[1] } else { 1.0 }, 0.0,
        0.0, 0.0, if src_cone[2].abs() > 1e-6 { dst_cone[2] / src_cone[2] } else { 1.0 },
    ];
    mat3_mat3(M_BRAD_INV, mat3_mat3(scale, M_BRAD))
}

/// Compute Linear sRGB (shader output) -> Linear ProPhoto RGB (D50) transform for a DCP profile:
/// 1. Undo shader's exact `CAM_TO_REC709` to recover white-balanced Camera RGB.
/// 2. Map white-balanced Camera RGB -> XYZ_D50 via `ForwardMatrix` (if present), or
///    per Adobe DNG 1.4 Section 6: `Bradford(Illum -> D50) * inv(ColorMatrix) * diag(ColorMatrix * XYZ_Illum)`.
/// 3. Convert `XYZ_D50` -> Linear ProPhoto RGB (where HueSatMap, LookTable & ToneCurve live).
fn dcp_srgb_to_prophoto_matrix(
    forward_matrix: Option<[f32; 9]>,
    color_matrix: Option<[f32; 9]>,
    illuminant: Option<u16>,
) -> [f32; 9] {
    const XYZ_D50_WHITE: [f32; 3] = [0.96422, 1.00000, 0.82521];
    let cam_to_xyz_d50 = if let Some(fm) = forward_matrix {
        fm
    } else if let Some(cm) = color_matrix {
        let Some(inv_cm) = mat3_inv(cm) else {
            return SRGB_D65_TO_PROPHOTO;
        };
        let xyz_illum = illuminant_xyz_white(illuminant);
        let cam_neutral = mat3_mul(cm, xyz_illum);
        let diag = [
            cam_neutral[0], 0.0, 0.0,
            0.0, cam_neutral[1], 0.0,
            0.0, 0.0, cam_neutral[2],
        ];
        let cam_to_xyz_illum = mat3_mat3(inv_cm, diag);
        let cat = bradford_cat_matrix(xyz_illum, XYZ_D50_WHITE);
        mat3_mat3(cat, cam_to_xyz_illum)
    } else {
        return SRGB_D65_TO_PROPHOTO;
    };

    let cam_to_prophoto = mat3_mat3(XYZ_D50_TO_PROPHOTO, cam_to_xyz_d50);
    mat3_mat3(cam_to_prophoto, INV_SHADER_CAM_TO_REC709)
}

fn rgb_to_hsv(rgb: [f32; 3]) -> [f32; 3] {
    let (r, g, b) = (rgb[0], rgb[1], rgb[2]);
    let max = r.max(g).max(b);
    let min = r.min(g).min(b);
    let d = max - min;
    let h = if d < 1e-6 {
        0.0
    } else if (max - r).abs() < 1e-6 {
        60.0 * (((g - b) / d).rem_euclid(6.0))
    } else if (max - g).abs() < 1e-6 {
        60.0 * (((b - r) / d) + 2.0)
    } else {
        60.0 * (((r - g) / d) + 4.0)
    };
    let s = if max > 1e-6 { d / max } else { 0.0 };
    [h, s, max]
}

fn hsv_to_rgb(hsv: [f32; 3]) -> [f32; 3] {
    let h = hsv[0].rem_euclid(360.0);
    let s = hsv[1].clamp(0.0, 1.0);
    let v = hsv[2].max(0.0);
    let c = v * s;
    let x = c * (1.0 - ((h / 60.0).rem_euclid(2.0) - 1.0).abs());
    let m = v - c;
    let (r, g, b) = if h < 60.0 {
        (c, x, 0.0)
    } else if h < 120.0 {
        (x, c, 0.0)
    } else if h < 180.0 {
        (0.0, c, x)
    } else if h < 240.0 {
        (0.0, x, c)
    } else if h < 300.0 {
        (x, 0.0, c)
    } else {
        (c, 0.0, x)
    };
    [r + m, g + m, b + m]
}

fn apply_dcp_huesatmap(rgb: [f32; 3], map: &DcpHueSatMap) -> [f32; 3] {
    let [h, s, v] = rgb_to_hsv(rgb);
    let hf = (h / 360.0) * (map.hue_divs as f32);
    let sf = s.clamp(0.0, 1.0) * (map.sat_divs.saturating_sub(1) as f32);
    let vf = v.clamp(0.0, 1.0) * (map.val_divs.saturating_sub(1) as f32);

    let h0 = (hf.floor() as usize) % map.hue_divs;
    let h1 = (h0 + 1) % map.hue_divs;
    let ht = hf - hf.floor();

    let s0 = (sf.floor() as usize).min(map.sat_divs.saturating_sub(1));
    let s1 = (s0 + 1).min(map.sat_divs.saturating_sub(1));
    let st = sf - sf.floor();

    let v0 = (vf.floor() as usize).min(map.val_divs.saturating_sub(1));
    let v1 = (v0 + 1).min(map.val_divs.saturating_sub(1));
    let vt = vf - vf.floor();

    let idx = |vi: usize, hi: usize, si: usize| -> [f32; 3] {
        let i = (vi * map.hue_divs + hi) * map.sat_divs + si;
        map.data.get(i).copied().unwrap_or([0.0, 1.0, 1.0])
    };

    let lerp3 = |a: [f32; 3], b: [f32; 3], t: f32| -> [f32; 3] {
        [
            a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t,
        ]
    };

    let c000 = idx(v0, h0, s0);
    let c001 = idx(v0, h0, s1);
    let c010 = idx(v0, h1, s0);
    let c011 = idx(v0, h1, s1);
    let c100 = idx(v1, h0, s0);
    let c101 = idx(v1, h0, s1);
    let c110 = idx(v1, h1, s0);
    let c111 = idx(v1, h1, s1);

    let c00 = lerp3(c000, c001, st);
    let c01 = lerp3(c010, c011, st);
    let c10 = lerp3(c100, c101, st);
    let c11 = lerp3(c110, c111, st);
    let c0 = lerp3(c00, c01, ht);
    let c1 = lerp3(c10, c11, ht);
    let [dh, ms, mv] = lerp3(c0, c1, vt);

    hsv_to_rgb([(h + dh).rem_euclid(360.0), (s * ms).clamp(0.0, 1.0), v * mv])
}

fn apply_dcp_huesatmap_encoded(
    rgb_lin: [f32; 3],
    map: &DcpHueSatMap,
    srgb_encoding: bool,
) -> [f32; 3] {
    if srgb_encoding {
        let enc = [
            linear_to_srgb(rgb_lin[0].clamp(0.0, 1.0)),
            linear_to_srgb(rgb_lin[1].clamp(0.0, 1.0)),
            linear_to_srgb(rgb_lin[2].clamp(0.0, 1.0)),
        ];
        let mapped = apply_dcp_huesatmap(enc, map);
        [
            srgb_to_linear(mapped[0].clamp(0.0, 1.0)),
            srgb_to_linear(mapped[1].clamp(0.0, 1.0)),
            srgb_to_linear(mapped[2].clamp(0.0, 1.0)),
        ]
    } else {
        apply_dcp_huesatmap(rgb_lin, map)
    }
}

/// Fritsch–Carlson monotonic cubic Hermite spline (C¹ continuous, zero overshoot, zero staircase).
struct MonotonicSpline {
    xs: Vec<f32>,
    ys: Vec<f32>,
    ms: Vec<f32>,
}

impl MonotonicSpline {
    fn new(raw_pts: &[(f32, f32)]) -> Option<Self> {
        if raw_pts.len() < 2 {
            return None;
        }
        let mut pts: Vec<(f32, f32)> = raw_pts
            .iter()
            .copied()
            .filter(|(x, y)| x.is_finite() && y.is_finite())
            .collect();
        pts.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        // Deduplicate near-identical x knots
        let mut clean: Vec<(f32, f32)> = Vec::with_capacity(pts.len());
        for (x, y) in pts {
            if let Some(last) = clean.last_mut() {
                if (x - last.0).abs() < 1e-6 {
                    last.1 = y;
                    continue;
                }
            }
            clean.push((x, y));
        }
        let n = clean.len();
        if n < 2 {
            return None;
        }
        let xs: Vec<f32> = clean.iter().map(|p| p.0).collect();
        let ys: Vec<f32> = clean.iter().map(|p| p.1).collect();

        let mut d = vec![0.0f32; n - 1];
        for k in 0..(n - 1) {
            let h = xs[k + 1] - xs[k];
            d[k] = if h > 1e-7 { (ys[k + 1] - ys[k]) / h } else { 0.0 };
        }

        let mut m = vec![0.0f32; n];
        m[0] = d[0];
        m[n - 1] = d[n - 2];
        for k in 1..(n - 1) {
            if d[k - 1] * d[k] <= 0.0 {
                m[k] = 0.0;
            } else {
                m[k] = 0.5 * (d[k - 1] + d[k]);
            }
        }

        // Fritsch–Carlson monotonicity clamping
        for k in 0..(n - 1) {
            if d[k].abs() < 1e-7 {
                m[k] = 0.0;
                m[k + 1] = 0.0;
            } else {
                let alpha = m[k] / d[k];
                let beta = m[k + 1] / d[k];
                let r2 = alpha * alpha + beta * beta;
                if r2 > 9.0 {
                    let tau = 3.0 / r2.sqrt();
                    m[k] = tau * alpha * d[k];
                    m[k + 1] = tau * beta * d[k];
                }
            }
        }

        Some(Self { xs, ys, ms: m })
    }

    fn eval(&self, x: f32) -> f32 {
        let n = self.xs.len();
        if x <= self.xs[0] {
            return self.ys[0].clamp(0.0, 1.0);
        }
        if x >= self.xs[n - 1] {
            return self.ys[n - 1].clamp(0.0, 1.0);
        }
        let idx = match self.xs.binary_search_by(|v| v.partial_cmp(&x).unwrap_or(std::cmp::Ordering::Equal)) {
            Ok(i) => return self.ys[i].clamp(0.0, 1.0),
            Err(i) => i.saturating_sub(1).min(n - 2),
        };
        let h = self.xs[idx + 1] - self.xs[idx];
        if h <= 1e-7 {
            return self.ys[idx].clamp(0.0, 1.0);
        }
        let t = ((x - self.xs[idx]) / h).clamp(0.0, 1.0);
        let t2 = t * t;
        let t3 = t2 * t;
        let h00 = 2.0 * t3 - 3.0 * t2 + 1.0;
        let h10 = t3 - 2.0 * t2 + t;
        let h01 = -2.0 * t3 + 3.0 * t2;
        let h11 = t3 - t2;
        let y = h00 * self.ys[idx]
            + h10 * h * self.ms[idx]
            + h01 * self.ys[idx + 1]
            + h11 * h * self.ms[idx + 1];
        y.clamp(0.0, 1.0)
    }
}

fn apply_basic_params(mut lin: [f32; 3], b: &AdobeBasicParams) -> [f32; 3] {
    // Exposure
    let exp_mult = 2.0f32.powf(b.exposure);
    lin[0] *= exp_mult;
    lin[1] *= exp_mult;
    lin[2] *= exp_mult;

    // White balance relative shift
    if b.temp_shift.abs() > 0.001 || b.tint_shift.abs() > 0.001 {
        let r_g = 2.0f32.powf(b.temp_shift * 0.45);
        let b_g = 2.0f32.powf(-b.temp_shift * 0.45);
        let g_g = 2.0f32.powf(-b.tint_shift * 0.35);
        lin[0] *= r_g;
        lin[1] *= g_g;
        lin[2] *= b_g;
    }

    // Shadows & Highlights (unbounded EV-domain strictly monotonic curve, matching shaders.wgsl)
    let luma = (0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]).max(0.0);
    let hi_eff = (b.highlights + b.whites * 0.45).clamp(-1.0, 1.0);
    let sh_eff = (b.shadows + b.blacks * 0.45).clamp(-1.0, 1.0);
    if hi_eff.abs() > 0.001 || sh_eff.abs() > 0.001 {
        let gain = 2.0f32.powf(ev_highlights_shadows_delta(luma, hi_eff, sh_eff));
        lin[0] = (lin[0] * gain).max(0.0);
        lin[1] = (lin[1] * gain).max(0.0);
        lin[2] = (lin[2] * gain).max(0.0);
    }

    // Contrast around 18% middle gray
    if b.contrast.abs() > 0.001 {
        let c_pow = 2.0f32.powf(b.contrast * 0.75);
        for ch in &mut lin {
            *ch = 0.18 * ((*ch).max(1e-6) / 0.18).powf(c_pow);
        }
    }

    // Saturation + Vibrance
    let l2 = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
    let max_c = lin[0].max(lin[1]).max(lin[2]);
    let min_c = lin[0].min(lin[1]).min(lin[2]);
    let cur_sat = if max_c > 1e-6 {
        (max_c - min_c) / max_c
    } else {
        0.0
    };
    let sat_mult = (1.0 + b.saturation + b.vibrance * (1.0 - cur_sat) * 0.6).max(0.0);
    for ch in &mut lin {
        *ch = (l2 + (*ch - l2) * sat_mult).max(0.0);
    }
    lin
}

fn softplus_k(x: f32, k: f32) -> f32 {
    let kx = k * x;
    if kx > 20.0 {
        x
    } else if kx < -20.0 {
        0.0
    } else {
        (1.0 + kx.exp()).ln() / k
    }
}

/// Unbounded EV-domain strictly monotonic Highlights/Shadows delta (in stops).
/// Mirrors `ev_highlights_shadows_delta` in `src/shaders.wgsl`.
pub(crate) fn ev_highlights_shadows_delta(luma: f32, highlights: f32, shadows: f32) -> f32 {
    let eps = 1e-4_f32;
    let e = ((luma.max(0.0) + eps) / (0.18 + eps)).log2();
    let k = 1.4_f32;
    let u = softplus_k(e - 0.5, k);
    let v = softplus_k(-e - 0.5, k);
    let f_hi = u / (1.0 + 0.22 * u);
    let f_sh = v / (1.0 + 0.24 * v);
    shadows * 0.72 * f_sh + highlights * 0.72 * f_hi
}

fn apply_hsl8(rgb: [f32; 3], hsl: &AdobeHsl8) -> [f32; 3] {
    // 8 standard Lightroom hue centers in degrees (partition-of-unity across full 360° circle)
    const CENTERS: [f32; 8] = [0.0, 30.0, 60.0, 120.0, 180.0, 240.0, 280.0, 325.0];
    let [mut h, mut s, mut v] = rgb_to_hsv(rgb);
    if s < 0.01 {
        return rgb;
    }
    h = h.rem_euclid(360.0);

    // Find the adjacent bracket [c0, c1] containing h so weights w0 + w1 == 1.0 everywhere (no dead zones!)
    let mut i0 = 7usize;
    let mut i1 = 0usize;
    let mut c0 = CENTERS[7];
    let mut c1 = 360.0f32;
    for k in 0..7 {
        if h >= CENTERS[k] && h < CENTERS[k + 1] {
            i0 = k;
            i1 = k + 1;
            c0 = CENTERS[k];
            c1 = CENTERS[k + 1];
            break;
        }
    }
    let span = (c1 - c0).max(1.0);
    let t = ((h - c0) / span).clamp(0.0, 1.0);
    let w1 = t * t * (3.0 - 2.0 * t); // smooth C¹ partition of unity
    let w0 = 1.0 - w1;

    let dh = (hsl.hue[i0] * w0 + hsl.hue[i1] * w1) * 28.0;
    let ds = hsl.sat[i0] * w0 + hsl.sat[i1] * w1;
    let dl = (hsl.lum[i0] * w0 + hsl.lum[i1] * w1) * 0.35;

    h = (h + dh).rem_euclid(360.0);
    s = (s * (1.0 + ds)).clamp(0.0, 1.0);
    v = (v * (1.0 + dl * s)).clamp(0.0, 1.0);
    hsv_to_rgb([h, s, v])
}

fn sample_rgb_table(tbl: &EmbeddedRgbTable, rgb: [f32; 3]) -> [f32; 3] {
    let n = tbl.size;
    if n < 2 || tbl.data.len() < n * n * n {
        return rgb;
    }
    let nf = (n - 1) as f32;
    let rf = rgb[0].clamp(0.0, 1.0) * nf;
    let gf = rgb[1].clamp(0.0, 1.0) * nf;
    let bf = rgb[2].clamp(0.0, 1.0) * nf;
    let r0 = (rf.floor() as usize).min(n - 1);
    let r1 = (r0 + 1).min(n - 1);
    let g0 = (gf.floor() as usize).min(n - 1);
    let g1 = (g0 + 1).min(n - 1);
    let b0 = (bf.floor() as usize).min(n - 1);
    let b1 = (b0 + 1).min(n - 1);
    let rt = rf - rf.floor();
    let gt = gf - gf.floor();
    let bt = bf - bf.floor();
    // Adobe ACR RGBTable is stored R-outermost, G-middle, B-fastest
    let at = |r: usize, g: usize, b: usize| -> [f32; 3] { tbl.data[(r * n + g) * n + b] };
    let lerp3 = |a: [f32; 3], b: [f32; 3], t: f32| -> [f32; 3] {
        [
            a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t,
        ]
    };
    let c00 = lerp3(at(r0, g0, b0), at(r1, g0, b0), rt);
    let c10 = lerp3(at(r0, g1, b0), at(r1, g1, b0), rt);
    let c01 = lerp3(at(r0, g0, b1), at(r1, g0, b1), rt);
    let c11 = lerp3(at(r0, g1, b1), at(r1, g1, b1), rt);
    let c0 = lerp3(c00, c10, gt);
    let c1 = lerp3(c01, c11, gt);
    lerp3(c0, c1, bt)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_ev_highlights_shadows_strictly_monotonic() {
        let levels = [-1.0_f32, -0.5, 0.0, 0.5, 1.0];
        let n = 2000usize;
        let log_min = 1e-5_f32.log2();
        let log_max = 32.0_f32.log2();
        for &hi in &levels {
            for &sh in &levels {
                let mut prev = -1.0_f32;
                for i in 0..n {
                    let t = i as f32 / (n - 1) as f32;
                    let l = 2.0_f32.powf(log_min + t * (log_max - log_min));
                    let de = ev_highlights_shadows_delta(l, hi, sh);
                    let l_out = l * 2.0_f32.powf(de);
                    assert!(l_out.is_finite() && l_out > 0.0);
                    assert!(
                        l_out > prev,
                        "monotonicity violated at hi={hi}, sh={sh}, l={l}: {l_out} <= {prev}"
                    );
                    prev = l_out;
                }
            }
        }
    }

    #[test]
    fn test_parse_xmp_and_bake_lut() {
        let dir = std::env::temp_dir().join("sraw_adobe_test");
        let _ = fs::create_dir_all(&dir);
        let xmp_path = dir.join("film_warm.xmp");
        let xmp = r#"<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    crs:Name="Kodak Gold Warm"
    crs:Exposure2012="+0.50"
    crs:Contrast2012="+20"
    crs:Highlights2012="-35"
    crs:Shadows2012="+25"
    crs:Saturation="+12"
    crs:HueAdjustmentOrange="-10"
    crs:SaturationAdjustmentBlue="-20">
   <crs:ToneCurvePV2012>
    <rdf:Seq>
     <rdf:li>0, 12</rdf:li>
     <rdf:li>128, 136</rdf:li>
     <rdf:li>255, 245</rdf:li>
    </rdf:Seq>
   </crs:ToneCurvePV2012>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"#;
        fs::write(&xmp_path, xmp).unwrap();

        let prof = AdobeProfile::load(&xmp_path).unwrap();
        assert_eq!(prof.kind, AdobeProfileKind::XmpXml);
        assert_eq!(prof.name, "Kodak Gold Warm");
        assert!(prof.basic.has_any);
        assert!((prof.basic.exposure - 0.5).abs() < 0.001);
        assert!(prof.hsl.has_any);
        assert_eq!(prof.tone_curve_master.len(), 3);

        let lut_with_basic = prof.bake_to_lut3d(true);
        let lut_without_basic = prof.bake_to_lut3d(false);
        assert_eq!(lut_with_basic.size, 33);
        assert_eq!(lut_with_basic.rgba16f.len(), 33 * 33 * 33 * 4);
        assert_ne!(lut_with_basic.rgba16f, lut_without_basic.rgba16f);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_parse_dcp_and_bake_lut() {
        let dir = std::env::temp_dir().join("sraw_dcp_test");
        let _ = fs::create_dir_all(&dir);
        let dcp_path = dir.join("sony_a7iv_custom.dcp");

        // Build minimal valid Little-Endian DCP ("IIRC") with ProfileName + ColorMatrix1 + ProfileToneCurve
        let mut buf = Vec::new();
        buf.extend_from_slice(&[b'I', b'I', 0x52, 0x43]); // "IIRC"
        buf.extend_from_slice(&8u32.to_le_bytes()); // IFD0 at offset 8
        let num_entries = 3u16;
        buf.extend_from_slice(&num_entries.to_le_bytes());
        let data_start = 8 + 2 + (num_entries as usize) * 12 + 4; // 50
        let name_bytes = b"A7IV Cinema FL\0";
        let name_off = data_start as u32;
        let cm_off = name_off + name_bytes.len() as u32;
        let tc_off = cm_off + 9 * 8;

        // Entry 1: ProfileName (0xC6F8), ASCII (2)
        buf.extend_from_slice(&0xC6F8u16.to_le_bytes());
        buf.extend_from_slice(&2u16.to_le_bytes());
        buf.extend_from_slice(&(name_bytes.len() as u32).to_le_bytes());
        buf.extend_from_slice(&name_off.to_le_bytes());

        // Entry 2: ColorMatrix1 (0xC621), SRATIONAL (10), count 9
        buf.extend_from_slice(&0xC621u16.to_le_bytes());
        buf.extend_from_slice(&10u16.to_le_bytes());
        buf.extend_from_slice(&9u32.to_le_bytes());
        buf.extend_from_slice(&cm_off.to_le_bytes());

        // Entry 3: ProfileToneCurve (0xC6FC), FLOAT (11), count 4 (2 points)
        buf.extend_from_slice(&0xC6FCu16.to_le_bytes());
        buf.extend_from_slice(&11u16.to_le_bytes());
        buf.extend_from_slice(&4u32.to_le_bytes());
        buf.extend_from_slice(&tc_off.to_le_bytes());

        buf.extend_from_slice(&0u32.to_le_bytes()); // next IFD = 0

        // Data payload
        buf.extend_from_slice(name_bytes);
        let cm = [
            7429i32, -2010, -532, -4616, 12530, 2323, -680, 1450, 6596,
        ];
        for v in cm {
            buf.extend_from_slice(&v.to_le_bytes());
            buf.extend_from_slice(&10000i32.to_le_bytes());
        }
        for v in [0.0f32, 0.02, 1.0, 0.98] {
            buf.extend_from_slice(&v.to_le_bytes());
        }

        fs::write(&dcp_path, &buf).unwrap();

        let prof = AdobeProfile::load(&dcp_path).unwrap();
        assert_eq!(prof.kind, AdobeProfileKind::Dcp);
        assert_eq!(prof.name, "A7IV Cinema FL");
        assert!(prof.dcp_color_matrix.is_some());
        assert_eq!(prof.dcp_tone_curve.len(), 2);

        let lut = prof.bake_to_lut3d(false);
        assert_eq!(lut.size, 33);
        assert_eq!(lut.rgba16f.len(), 33 * 33 * 33 * 4);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_monotonic_spline_and_hsl_partition_of_unity() {
        let sp = MonotonicSpline::new(&[(0.0, 0.0), (0.25, 0.15), (0.75, 0.85), (1.0, 1.0)]).unwrap();
        let mut prev = -1.0f32;
        for i in 0..=100 {
            let x = i as f32 / 100.0;
            let y = sp.eval(x);
            assert!(y >= prev - 1e-6, "Spline not monotonic at x={}: {} < {}", x, y, prev);
            prev = y;
        }
        // Verify 90°, 150°, 210° (former dead zones) respond to uniform HSL saturation shift
        let mut hsl = AdobeHsl8::default();
        hsl.has_any = true;
        hsl.sat = [-0.5; 8];
        for deg in [90.0f32, 150.0, 210.0] {
            let rgb = hsv_to_rgb([deg, 0.8, 0.7]);
            let out = apply_hsl8(rgb, &hsl);
            let [_, s_out, _] = rgb_to_hsv(out);
            assert!((s_out - 0.4).abs() < 0.02, "HSL dead zone at {} deg: s={}", deg, s_out);
        }
    }

    #[test]
    fn test_dcp_d65_bradford_and_matrix_inverses() {
        // 1. ProPhoto <-> sRGB D65 roundtrip must be identity
        let rt_pp = mat3_mat3(PROPHOTO_TO_SRGB_D65, SRGB_D65_TO_PROPHOTO);
        for r in 0..3 {
            for c in 0..3 {
                let exp = if r == c { 1.0 } else { 0.0 };
                assert!(
                    (rt_pp[r * 3 + c] - exp).abs() < 1e-5,
                    "ProPhoto<->sRGB mismatch at ({},{}): {}",
                    r, c, rt_pp[r * 3 + c]
                );
            }
        }

        // 2. Feeding the exact same D65 CM1_ILCE7M4 as dng.rs into dcp_srgb_to_prophoto_matrix
        //    and converting back to Linear sRGB must yield exact identity (zero color shift)!
        let cm1_d65 = [
            1.7382, -0.4917, -0.1473,
            -0.4268, 1.1687, 0.2176,
            -0.0971, 0.2286, 0.7932,
        ];
        let to_pp = dcp_srgb_to_prophoto_matrix(None, Some(cm1_d65), Some(21));
        let net = mat3_mat3(PROPHOTO_TO_SRGB_D65, to_pp);
        for r in 0..3 {
            for c in 0..3 {
                let exp = if r == c { 1.0 } else { 0.0 };
                assert!(
                    (net[r * 3 + c] - exp).abs() < 2e-4,
                    "D65 DCP roundtrip not identity at ({},{}): got {} (Bradford D65->D50 broken?)",
                    r, c, net[r * 3 + c]
                );
            }
        }

        // 3. Neutral white [1, 1, 1] must remain neutral [1, 1, 1] for Adobe ILCE-7M4 CM2 (D65)
        let cm2_adobe = [
            0.7460, -0.2365, -0.0588,
            -0.5687, 1.3442, 0.2474,
            -0.0624, 0.1156, 0.6584,
        ];
        let to_pp2 = dcp_srgb_to_prophoto_matrix(None, Some(cm2_adobe), Some(21));
        let w = mat3_mul(PROPHOTO_TO_SRGB_D65, mat3_mul(to_pp2, [1.0, 1.0, 1.0]));
        for ch in 0..3 {
            assert!((w[ch] - 1.0).abs() < 1e-4, "White point drift ch {}: {}", ch, w[ch]);
        }
    }
}
