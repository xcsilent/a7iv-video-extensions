use std::fs::File;
use std::io::{self, BufRead, BufReader};
use std::path::Path;

/// Exact IEEE-754 f32 -> f16 bit conversion (zero external dependencies).
#[inline]
pub fn f32_to_f16(val: f32) -> u16 {
    let bits = val.to_bits();
    let sign = ((bits >> 16) & 0x8000) as u16;
    let exp = ((bits >> 23) & 0xFF) as i32;
    let mant = bits & 0x7FFFFF;

    if exp == 0xFF {
        // Inf or NaN
        let m = if mant != 0 { 0x0200 } else { 0 };
        return sign | 0x7C00 | m;
    }
    let new_exp = exp - 127 + 15;
    if new_exp >= 31 {
        return sign | 0x7C00; // Overflow -> Inf
    }
    if new_exp <= 0 {
        if new_exp < -10 {
            return sign; // Underflow -> 0
        }
        let m = (mant | 0x800000) >> (1 - new_exp);
        let round = (m + 0x1000) >> 13;
        return sign | (round as u16);
    }
    let round_mant = (mant + 0x1000) >> 13;
    if round_mant >= 0x400 {
        // Mantissa overflow into exponent
        let e = new_exp + 1;
        if e >= 31 {
            return sign | 0x7C00;
        }
        return sign | ((e as u16) << 10);
    }
    sign | ((new_exp as u16) << 10) | (round_mant as u16)
}

/// Exact IEEE-754 f16 bits -> f32 conversion.
#[inline]
pub fn f16_to_f32(h: u16) -> f32 {
    let sign = ((h as u32) & 0x8000) << 16;
    let exp = ((h >> 10) & 0x1F) as u32;
    let mant = (h & 0x03FF) as u32;
    let bits = if exp == 0 {
        if mant == 0 {
            sign
        } else {
            let mut m = mant;
            let mut e = 127 - 14;
            while (m & 0x0400) == 0 {
                m <<= 1;
                e -= 1;
            }
            m &= 0x03FF;
            sign | (e << 23) | (m << 13)
        }
    } else if exp == 31 {
        sign | 0x7F80_0000 | (mant << 13)
    } else {
        sign | ((exp + 127 - 15) << 23) | (mant << 13)
    };
    f32::from_bits(bits)
}

#[derive(Debug, Clone)]
pub struct CubeLut3D {
    pub name: String,
    pub size: u32,
    pub domain_min: [f32; 3],
    pub domain_max: [f32; 3],
    /// RGBA16F texture data (f16 bits) in Z-major, Y-middle, X(R)-fastest order (size^3 * 4)
    pub rgba16f: Vec<u16>,
}

impl CubeLut3D {
    pub fn identity(size: u32) -> Self {
        let s = size.clamp(2, 65);
        let mut rgba16f = Vec::with_capacity((s * s * s * 4) as usize);
        let denom = (s - 1) as f32;
        let one = f32_to_f16(1.0);
        for b in 0..s {
            for g in 0..s {
                for r in 0..s {
                    rgba16f.push(f32_to_f16(r as f32 / denom));
                    rgba16f.push(f32_to_f16(g as f32 / denom));
                    rgba16f.push(f32_to_f16(b as f32 / denom));
                    rgba16f.push(one);
                }
            }
        }
        Self {
            name: "Identity".into(),
            size: s,
            domain_min: [0.0, 0.0, 0.0],
            domain_max: [1.0, 1.0, 1.0],
            rgba16f,
        }
    }

    pub fn load_cube(path: &Path) -> io::Result<Self> {
        let file = File::open(path)?;
        let reader = BufReader::new(file);
        let mut title = path
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_else(|| "Custom LUT".into());
        let mut size: u32 = 0;
        let mut domain_min = [0.0f32; 3];
        let mut domain_max = [1.0f32; 3];
        let mut values: Vec<[f32; 3]> = Vec::new();

        for (line_idx, line_res) in reader.lines().enumerate() {
            let raw_line = line_res?;
            let line = if line_idx == 0 {
                raw_line.trim_start_matches('\u{FEFF}').trim()
            } else {
                raw_line.trim()
            };
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let kw = line.split_whitespace().next().unwrap_or("");
            if kw.eq_ignore_ascii_case("TITLE") {
                let rest = line[kw.len()..].trim();
                let t = rest.trim_matches('"');
                if !t.is_empty() {
                    title = t.to_string();
                }
                continue;
            }
            if kw.eq_ignore_ascii_case("LUT_3D_SIZE") {
                let rest = line[kw.len()..].trim();
                size = rest
                    .parse::<u32>()
                    .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "Invalid LUT_3D_SIZE"))?;
                if !(2..=65).contains(&size) {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        format!("Unsupported LUT_3D_SIZE {}", size),
                    ));
                }
                values.reserve((size * size * size) as usize);
                continue;
            }
            if kw.eq_ignore_ascii_case("DOMAIN_MIN") {
                let rest = &line[kw.len()..];
                let nums: Vec<f32> = rest
                    .split_whitespace()
                    .filter_map(|s| s.parse::<f32>().ok().filter(|v| v.is_finite()))
                    .collect();
                if nums.len() >= 3 {
                    domain_min = [nums[0], nums[1], nums[2]];
                }
                continue;
            }
            if kw.eq_ignore_ascii_case("DOMAIN_MAX") {
                let rest = &line[kw.len()..];
                let nums: Vec<f32> = rest
                    .split_whitespace()
                    .filter_map(|s| s.parse::<f32>().ok().filter(|v| v.is_finite()))
                    .collect();
                if nums.len() >= 3 {
                    domain_max = [nums[0], nums[1], nums[2]];
                }
                continue;
            }
            if kw.eq_ignore_ascii_case("LUT_1D_SIZE") {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "1D .cube LUT is not supported; please load a 3D .cube LUT",
                ));
            }

            let mut it = line.split_whitespace();
            if let (Some(rs), Some(gs), Some(bs)) = (it.next(), it.next(), it.next()) {
                if let (Ok(r), Ok(g), Ok(b)) = (rs.parse::<f32>(), gs.parse::<f32>(), bs.parse::<f32>())
                {
                    if r.is_finite() && g.is_finite() && b.is_finite() {
                        values.push([r, g, b]);
                    }
                }
            }
        }

        for c in 0..3 {
            if !(domain_min[c] < domain_max[c]) {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!(
                        "Invalid .cube LUT domain: DOMAIN_MIN[{}]={} >= DOMAIN_MAX[{}]={}",
                        c, domain_min[c], c, domain_max[c]
                    ),
                ));
            }
        }

        let expected = (size as usize).pow(3);
        if size == 0 || values.len() != expected {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!(
                    "Invalid .cube LUT: size={}, expected {} entries, got {}",
                    size,
                    expected,
                    values.len()
                ),
            ));
        }

        let mut rgba16f = Vec::with_capacity(expected * 4);
        let one = f32_to_f16(1.0);
        for [r, g, b] in values {
            // Preserve full finite IEEE-754 f16 HDR / scene-linear range instead of clipping at 4.0
            rgba16f.push(f32_to_f16(r.clamp(-65504.0, 65504.0)));
            rgba16f.push(f32_to_f16(g.clamp(-65504.0, 65504.0)));
            rgba16f.push(f32_to_f16(b.clamp(-65504.0, 65504.0)));
            rgba16f.push(one);
        }

        Ok(Self {
            name: title,
            size,
            domain_min,
            domain_max,
            rgba16f,
        })
    }
}
