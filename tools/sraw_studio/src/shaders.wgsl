// ============================================================================
// Sony A7 IV SRAW v3 Real-Time GPU Shaders (WGSL) — v4 Studio Edition
//   - Pass 0a: Zero-spill Shared-SRAM RDC6 Compute Shader -> r32uint Bayer
//   - Pass 0b: RAW16 Unpack Compute Shader -> r32uint Bayer
//   - Pass 1 : Bayer Hot-Pixel Removal + Edge-Aware RGGB Demosaic + Vignette
//              + Sony CAM_TO_REC709 / CAM_TO_SGAMUT3_CINE + 8-Param Grading
//              + Color Pipeline + 16-bit Float 3D LUT (clean RGBA16F)
//   - Pass 2 : MRT 3-Layer GPU Denoise (Temporal + Luma Bilateral + Chroma Joint)
//   - Pass 3 : Lightweight Downsample Blit (256x144) from clean image
//   - Pass 4 : Pure GPU Compute Scopes (Waveform / Parade / Histogram / Vectorscope)
//   - Pass 5 : Display Overlay & IGN Dithering (False Color / Zebra / Peaking / Mask)
// ============================================================================

struct DecodeUniforms {
    width: u32,
    height: u32,
    rows_half: u32,
    cols_tile: u32,
};

@group(0) @binding(0) var<storage, read> raw_u32: array<u32>;
@group(0) @binding(1) var out_bayer: texture_storage_2d<r32uint, write>;
@group(0) @binding(2) var<uniform> u_dec: DecodeUniforms;

var<private> SCALE14_X2: array<u32, 16> = array<u32, 16>(
    2u, 3u, 4u, 6u, 8u, 12u, 16u, 24u, 32u, 48u, 64u, 96u, 128u, 192u, 256u, 384u
);

var<private> IDX_B: array<u32, 31> = array<u32, 31>(
    4u, 15u, 14u, 13u, 12u, 23u, 22u, 21u, 20u, 31u, 30u, 29u, 28u, 39u, 38u, 37u,
    36u, 47u, 46u, 45u, 44u, 55u, 54u, 53u, 52u, 63u, 62u, 61u, 60u, 59u, 58u
);

var<private> IDX_A: array<u32, 26> = array<u32, 26>(
    11u, 10u, 9u, 8u, 19u, 18u, 17u, 16u, 27u, 26u, 25u, 24u, 35u, 34u, 33u, 32u,
    43u, 42u, 41u, 40u, 51u, 50u, 49u, 48u, 57u, 56u
);

var<workgroup> s_raw: array<u32, 16>;

fn hb_at(idx: u32) -> u32 {
    return (s_raw[idx >> 2u] >> ((idx & 3u) * 8u)) & 0xFFu;
}

fn buf29_at(idx: u32) -> u32 {
    if (idx == 0u) {
        return hb_at(1u) & 1u;
    } else if (idx == 1u) {
        return hb_at(0u);
    } else if (idx < 28u) {
        return hb_at(IDX_A[idx - 2u]);
    }
    return 0u;
}

fn va_at(ia: u32) -> u32 {
    if (ia >= 31u) {
        return 0u;
    }
    let g = ia >> 3u;
    let rem = ia & 7u;
    let b = g * 7u;
    if (rem <= 5u) {
        return ((buf29_at(b + rem) << (6u - rem)) | (buf29_at(b + rem + 1u) >> (2u + rem))) & 0x7Fu;
    } else if (rem == 6u) {
        return buf29_at(b + 6u) & 0x7Fu;
    }
    return (buf29_at(b + 7u) >> 1u) & 0x7Fu;
}

fn inv_compand_u16(v_x2: u32) -> u32 {
    let x = f32(min(v_x2, 32768u)) * 0.5;
    var out_v: f32;
    if (x < 4096.0) {
        out_v = x * 0.25;
    } else if (x < 6144.0) {
        out_v = 1024.0 + (x - 4096.0) * 0.5;
    } else if (x < 8192.0) {
        out_v = 2048.0 + (x - 6144.0);
    } else if (x < 10240.0) {
        out_v = 4096.0 + (x - 8192.0) * 2.0;
    } else if (x < 12288.0) {
        out_v = 8192.0 + (x - 10240.0) * 4.0;
    } else if (x < 14336.0) {
        out_v = 16384.0 + (x - 12288.0) * 8.0;
    } else {
        out_v = 32768.0 + (x - 14336.0) * 16.0;
    }
    return u32(clamp(round(out_v), 0.0, 65535.0));
}

@compute @workgroup_size(32, 1, 1)
fn rdc6_main(
    @builtin(workgroup_id) wg_id: vec3<u32>,
    @builtin(local_invocation_id) lid: vec3<u32>,
) {
    let h_row = wg_id.x & 1u;
    let c_tile = wg_id.x >> 1u;
    let r_half = wg_id.y;
    if (c_tile >= u_dec.cols_tile || r_half >= u_dec.rows_half) {
        return;
    }
    let tile_idx = r_half * u_dec.cols_tile + c_tile;
    let tile_u32_base = tile_idx * 32u;

    let j = lid.x;
    if (j < 16u) {
        let k = j >> 1u;
        let u_base = tile_u32_base + (k * 2u + h_row) * 2u + (j & 1u);
        s_raw[j] = raw_u32[u_base];
    }
    workgroupBarrier();

    let w0_lo = s_raw[0];
    let w0_hi = s_raw[1];

    let b_step = (w0_hi >> 27u) & 0xFu;
    let b_b14_x2 = ((w0_hi >> 13u) & 0x3FFFu) << 1u;
    let b_imin = (w0_hi >> 8u) & 31u;
    let b_scale = SCALE14_X2[b_step];

    let a_step = (w0_lo >> 28u) & 0xFu;
    let a_b14_x2 = ((w0_lo >> 14u) & 0x3FFFu) << 1u;
    let a_imin = (w0_lo >> 9u) & 31u;
    let a_scale = SCALE14_X2[a_step];

    let ia = select(select(j - 1u, 31u, j == a_imin), j, j < a_imin);
    let ib = select(select(j - 1u, 31u, j == b_imin), j, j < b_imin);

    let va_v = va_at(ia);
    let vb_v = select(hb_at(IDX_B[min(ib, 30u)]), 0u, ib >= 31u);

    let a_val = inv_compand_u16(a_b14_x2 + va_v * a_scale);
    let b_val = inv_compand_u16(b_b14_x2 + vb_v * b_scale);

    let y = i32(r_half * 2u + h_row);
    let x0 = i32(c_tile * 64u + j * 2u);
    if (y >= i32(u_dec.height)) {
        return;
    }
    if (h_row == 0u) {
        if (x0 < i32(u_dec.width)) {
            textureStore(out_bayer, vec2<i32>(x0, y), vec4<u32>(a_val, 0u, 0u, 0u));
        }
        if (x0 + 1 < i32(u_dec.width)) {
            textureStore(out_bayer, vec2<i32>(x0 + 1, y), vec4<u32>(b_val, 0u, 0u, 0u));
        }
    } else {
        if (x0 < i32(u_dec.width)) {
            textureStore(out_bayer, vec2<i32>(x0, y), vec4<u32>(b_val, 0u, 0u, 0u));
        }
        if (x0 + 1 < i32(u_dec.width)) {
            textureStore(out_bayer, vec2<i32>(x0 + 1, y), vec4<u32>(a_val, 0u, 0u, 0u));
        }
    }
}

@compute @workgroup_size(16, 16, 1)
fn raw16_main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let pair_x = gid.x;
    let pair_y = gid.y;
    let cols_pair = u_dec.width / 2u;
    let rows_half = u_dec.height / 2u;
    if (pair_x >= cols_pair || pair_y >= rows_half) {
        return;
    }
    let base = (pair_y * cols_pair + pair_x) * 2u;
    let w_even = raw_u32[base];
    let w_odd = raw_u32[base + 1u];
    let x = i32(pair_x * 2u);
    let y = i32(pair_y * 2u);
    if (x + 1 < i32(u_dec.width) && y + 1 < i32(u_dec.height)) {
        textureStore(out_bayer, vec2<i32>(x, y), vec4<u32>(w_even & 0xFFFFu, 0u, 0u, 0u));
        textureStore(out_bayer, vec2<i32>(x + 1, y), vec4<u32>(w_even >> 16u, 0u, 0u, 0u));
        textureStore(out_bayer, vec2<i32>(x, y + 1), vec4<u32>(w_odd & 0xFFFFu, 0u, 0u, 0u));
        textureStore(out_bayer, vec2<i32>(x + 1, y + 1), vec4<u32>(w_odd >> 16u, 0u, 0u, 0u));
    }
}

// ============================================================================
// Fullscreen Triangle Vertex Shader
// ============================================================================

struct VsOut {
    @builtin(position) pos: vec4<f32>,
    @location(0) uv: vec2<f32>,
};

@vertex
fn fs_quad_vert(@builtin(vertex_index) vi: u32) -> VsOut {
    var out: VsOut;
    let x = f32((vi << 1u) & 2u);
    let y = f32(vi & 2u);
    out.pos = vec4<f32>(x * 2.0 - 1.0, 1.0 - y * 2.0, 0.0, 1.0);
    out.uv = vec2<f32>(x, y);
    return out;
}

// ============================================================================
// Pass 1: Hot-Pixel Removal + Edge-Aware Demosaic + Grading + 16F 3D LUT + Overlays
// ============================================================================

struct GradeUniforms {
    active_w: i32,
    active_h: i32,
    quality: i32,       // 0 = Half-Res, 1 = Edge-Aware Full-Res
    rolloff: i32,       // bit 0: soft shoulder rolloff; bit 1 (0x2): disable 8-bit IGN dither; bit 2 (0x4): bypass Rec.709 gamut compression (DCP / Linear)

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
    color_mode: i32,    // 0 = Rec.709 Filmic, 1 = Rec.709 Std, 2 = sRGB, 3 = S-Log3/S-Gamut3.Cine, 4 = Linear, 5 = S-Log3/S-Gamut3

    lut_max_r: f32,
    lut_max_g: f32,
    lut_max_b: f32,
    overlay_mode: i32,  // 0 = Off, 1 = False Color (IRE), 2 = Zebra (95% IRE)

    hot_pixel_thresh: f32, // 0.0 = Off, >0 = Bayer same-color impulse filter
    vignette: f32,         // Radial vignette compensation (-0.6..1.5)
    aspect_mask: i32,      // 0=Off, 1=2.39:1, 2=1.85:1, 3=4:3, 4=9:16, 5=90% Safe
    peaking_strength: f32, // 0.0 = Off, >0 = Focus Peaking overlay

    local_tone_strength: f32, // 0.0 = global EV curve only; >0 = blend 1/4-res edge-preserving base
    ltm_texel_x: f32,         // 1.0 / ltm_w
    ltm_texel_y: f32,         // 1.0 / ltm_h
    highlight_recovery: i32,  // 1 = sensor-domain soft highlight reconstruction, 0 = off
};

@group(0) @binding(0) var t_bayer: texture_2d<u32>;
@group(0) @binding(1) var t_lut: texture_3d<f32>;
@group(0) @binding(2) var s_lut: sampler;
@group(0) @binding(3) var<uniform> u_g: GradeUniforms;
@group(0) @binding(4) var t_base_luma: texture_2d<f32>;

// Sony ILCE-7M4 Camera RGB -> Linear Rec.709 / sRGB primaries (D65, column-major, row sums = 1.0)
// Derived directly from `CM1_ILCE7M4` (dng.rs) for bit-consistent CinemaDNG <-> GPU color science.
const CAM_TO_REC709 = mat3x3<f32>(
    vec3<f32>( 1.717733, -0.186006,  0.000644),
    vec3<f32>(-0.562378,  1.609845, -0.459606),
    vec3<f32>(-0.155355, -0.423839,  1.458963),
);

// Sony ILCE-7M4 Camera RGB -> Linear S-Gamut3.Cine primaries (D65, column-major, row sums = 1.0)
// Computed as XYZ_to_SGamut3Cine * Rec709_to_XYZ * CAM_TO_REC709 so wide-gamut colors
// are preserved without premature Rec.709 gamut clipping in S-Log3 / S-Gamut3.Cine mode.
const CAM_TO_SGAMUT3_CINE = mat3x3<f32>(
    vec3<f32>( 1.060969,  0.009143,  0.039973),
    vec3<f32>( 0.010261,  1.103559, -0.195864),
    vec3<f32>(-0.071231, -0.112702,  1.155891),
);

// Sony ILCE-7M4 Camera RGB -> Linear S-Gamut3 primaries (D65, column-major, row sums = 1.0)
// Computed as XYZ_to_SGamut3 * Rec709_to_XYZ * CAM_TO_REC709 for native S-Log3 / S-Gamut3 LUTs.
const CAM_TO_SGAMUT3 = mat3x3<f32>(
    vec3<f32>( 0.908624, -0.016350,  0.018750),
    vec3<f32>( 0.191552,  1.186089, -0.237136),
    vec3<f32>(-0.100176, -0.169739,  1.218386),
);

// Linear S-Gamut3 -> Linear Rec.709 / sRGB (exact CAM_TO_REC709 * inv(CAM_TO_SGAMUT3), row sums = 1.0)
const SGAMUT3_TO_REC709 = mat3x3<f32>(
    vec3<f32>( 1.877915, -0.176807, -0.026201),
    vec3<f32>(-0.794169,  1.350999, -0.148422),
    vec3<f32>(-0.083746, -0.174192,  1.174624),
);

// Linear S-Gamut3 -> Linear S-Gamut3.Cine (exact CAM_TO_SGAMUT3_CINE * inv(CAM_TO_SGAMUT3), row sums = 1.0)
const SGAMUT3_TO_SGAMUT3_CINE = mat3x3<f32>(
    vec3<f32>( 1.164223,  0.026051,  0.024700),
    vec3<f32>(-0.176846,  0.934165,  0.021559),
    vec3<f32>( 0.012622,  0.039784,  0.953741),
);

// CIE Y linear luminance weights in S-Gamut3 working space
const SGAMUT3_LUMA_W = vec3<f32>(0.270980, 0.786606, -0.057586);

// Safe CIE Y luminance in S-Gamut3 working space: bit-exact CIE Y for all colors inside the
// Rec.709/positive-Y gamut, while enforcing a positive energy floor (0.06 * peak) for extreme
// short-wave blue LEDs whose negative S-Gamut3 B weight (-0.057586) would otherwise clamp luma to 0.
fn sgamut3_safe_luma(rgb: vec3<f32>) -> f32 {
    let cie_y = dot(rgb, SGAMUT3_LUMA_W);
    let peak = max(rgb.r, max(rgb.g, rgb.b));
    return max(cie_y, 0.06 * max(peak, 0.0));
}

fn fetch_lin_raw(p_in: vec2<i32>) -> f32 {
    // Parity-preserving Bayer border reflection: 2*(active-1) - c always keeps (c & 1) identical
    var x = p_in.x;
    var y = p_in.y;
    if (x < 0) {
        x = -x;
    } else if (x >= u_g.active_w) {
        x = 2 * (u_g.active_w - 1) - x;
    }
    if (y < 0) {
        y = -y;
    } else if (y >= u_g.active_h) {
        y = 2 * (u_g.active_h - 1) - y;
    }
    let p = clamp(vec2<i32>(x, y), vec2<i32>(0, 0), vec2<i32>(u_g.active_w - 1, u_g.active_h - 1));
    let v = f32(textureLoad(t_bayer, p, 0).r) - u_g.black;
    return max(0.0, v) * u_g.inv_hi;
}

fn fetch_lin(p_in: vec2<i32>) -> f32 {
    let c = fetch_lin_raw(p_in);
    if (u_g.hot_pixel_thresh <= 0.0005) {
        return c;
    }
    let n0 = fetch_lin_raw(p_in + vec2<i32>(-2, 0));
    let n1 = fetch_lin_raw(p_in + vec2<i32>( 2, 0));
    let n2 = fetch_lin_raw(p_in + vec2<i32>( 0,-2));
    let n3 = fetch_lin_raw(p_in + vec2<i32>( 0, 2));
    let n_max = max(max(n0, n1), max(n2, n3));
    let n_min = min(min(n0, n1), min(n2, n3));
    let th = u_g.hot_pixel_thresh;
    if (c > n_max + th || c < n_min - th) {
        return 0.25 * (n0 + n1 + n2 + n3);
    }
    return c;
}

// Gradient-directed edge-aware RGGB demosaic (eliminates zippering on sharp edges)
fn demosaic_rggb(uv: vec2<f32>) -> vec3<f32> {
    let fpos = uv * vec2<f32>(f32(u_g.active_w), f32(u_g.active_h));
    if (u_g.quality == 0) {
        let base = vec2<i32>(floor(fpos)) & vec2<i32>(~1, ~1);
        let r  = fetch_lin(base);
        let g1 = fetch_lin(base + vec2<i32>(1, 0));
        let g2 = fetch_lin(base + vec2<i32>(0, 1));
        let b  = fetch_lin(base + vec2<i32>(1, 1));
        return vec3<f32>(r, 0.5 * (g1 + g2), b);
    }

    let p = clamp(vec2<i32>(floor(fpos)), vec2<i32>(0, 0), vec2<i32>(u_g.active_w - 1, u_g.active_h - 1));
    let px = p.x & 1;
    let py = p.y & 1;
    let c = fetch_lin(p);

    if (py == 0 && px == 0) {
        let gl = fetch_lin(p + vec2<i32>(-1, 0));
        let gr = fetch_lin(p + vec2<i32>( 1, 0));
        let gu = fetch_lin(p + vec2<i32>( 0,-1));
        let gd = fetch_lin(p + vec2<i32>( 0, 1));
        let rll = fetch_lin_raw(p + vec2<i32>(-2, 0));
        let rrr = fetch_lin_raw(p + vec2<i32>( 2, 0));
        let ruu = fetch_lin_raw(p + vec2<i32>( 0,-2));
        let rdd = fetch_lin_raw(p + vec2<i32>( 0, 2));

        let dh = abs(gl - gr) + abs(2.0 * c - rll - rrr);
        let dv = abs(gu - gd) + abs(2.0 * c - ruu - rdd);
        let gh = 0.5 * (gl + gr) + 0.125 * (2.0 * c - rll - rrr);
        let gv = 0.5 * (gu + gd) + 0.125 * (2.0 * c - ruu - rdd);
        let wh = 1.0 / (dh + 1e-4);
        let wv = 1.0 / (dv + 1e-4);
        let g = max(0.0, (gh * wh + gv * wv) / (wh + wv));

        let b = 0.25 * (fetch_lin(p + vec2<i32>(-1, -1)) + fetch_lin(p + vec2<i32>(1, -1)) +
                        fetch_lin(p + vec2<i32>(-1,  1)) + fetch_lin(p + vec2<i32>(1,  1)));
        return vec3<f32>(c, g, b);
    } else if (py == 0 && px == 1) {
        let r = 0.5 * (fetch_lin(p + vec2<i32>(-1, 0)) + fetch_lin(p + vec2<i32>(1, 0)));
        let b = 0.5 * (fetch_lin(p + vec2<i32>(0, -1)) + fetch_lin(p + vec2<i32>(0, 1)));
        return vec3<f32>(r, c, b);
    } else if (py == 1 && px == 0) {
        let r = 0.5 * (fetch_lin(p + vec2<i32>(0, -1)) + fetch_lin(p + vec2<i32>(0, 1)));
        let b = 0.5 * (fetch_lin(p + vec2<i32>(-1, 0)) + fetch_lin(p + vec2<i32>(1, 0)));
        return vec3<f32>(r, c, b);
    } else {
        let gl = fetch_lin(p + vec2<i32>(-1, 0));
        let gr = fetch_lin(p + vec2<i32>( 1, 0));
        let gu = fetch_lin(p + vec2<i32>( 0,-1));
        let gd = fetch_lin(p + vec2<i32>( 0, 1));
        let bll = fetch_lin_raw(p + vec2<i32>(-2, 0));
        let brr = fetch_lin_raw(p + vec2<i32>( 2, 0));
        let buu = fetch_lin_raw(p + vec2<i32>( 0,-2));
        let bdd = fetch_lin_raw(p + vec2<i32>( 0, 2));

        let dh = abs(gl - gr) + abs(2.0 * c - bll - brr);
        let dv = abs(gu - gd) + abs(2.0 * c - buu - bdd);
        let gh = 0.5 * (gl + gr) + 0.125 * (2.0 * c - bll - brr);
        let gv = 0.5 * (gu + gd) + 0.125 * (2.0 * c - buu - bdd);
        let wh = 1.0 / (dh + 1e-4);
        let wv = 1.0 / (dv + 1e-4);
        let g = max(0.0, (gh * wh + gv * wv) / (wh + wv));

        let r = 0.25 * (fetch_lin(p + vec2<i32>(-1, -1)) + fetch_lin(p + vec2<i32>(1, -1)) +
                        fetch_lin(p + vec2<i32>(-1,  1)) + fetch_lin(p + vec2<i32>(1,  1)));
        return vec3<f32>(r, g, c);
    }
}

fn linear_to_srgb(x: vec3<f32>) -> vec3<f32> {
    let lo = x * 12.92;
    let hi = 1.055 * pow(max(x, vec3<f32>(1e-7)), vec3<f32>(1.0 / 2.4)) - 0.055;
    return mix(lo, hi, step(vec3<f32>(0.0031308), x));
}

fn srgb_to_linear(c: vec3<f32>) -> vec3<f32> {
    let x = clamp(c, vec3<f32>(0.0), vec3<f32>(1.0));
    let lo = x / 12.92;
    let hi = pow(max((x + vec3<f32>(0.055)) / 1.055, vec3<f32>(0.0)), vec3<f32>(2.4));
    return mix(lo, hi, step(vec3<f32>(0.04045), x));
}

fn linear_to_rec709(x: vec3<f32>) -> vec3<f32> {
    // ITU-R BT.709-6 exact C0-continuous constants (alpha = 1.0992968268, beta = 0.0180539685)
    let lo = x * 4.5;
    let hi = 1.0992968 * pow(max(x, vec3<f32>(1e-7)), vec3<f32>(0.45)) - 0.0992968;
    return mix(lo, hi, step(vec3<f32>(0.01805397), x));
}

fn filmic_tonemap_rec709(x: vec3<f32>) -> vec3<f32> {
    let a = 2.15;
    let b = 0.025;
    let c = 1.95;
    let d = 0.52;
    let e = 0.12;
    let mapped = (x * (a * x + b)) / (x * (c * x + d) + e);
    return clamp(mapped, vec3<f32>(0.0), vec3<f32>(1.0));
}

fn linear_to_slog3(x_in: vec3<f32>) -> vec3<f32> {
    let x = max(x_in, vec3<f32>(0.0));
    let cut = vec3<f32>(0.01125);
    let lo = (x * (171.2102946929 - 95.0) / 0.01125 + 95.0) / 1023.0;
    let hi = (420.0 + log2((x + 0.01) / (0.18 + 0.01)) * 0.30102999566 * 261.5) / 1023.0;
    return clamp(mix(lo, hi, step(cut, x)), vec3<f32>(0.0), vec3<f32>(1.0));
}

// Broadcast False Color (ARRI / Atomos style IRE exposure zones)
fn false_color_ire(luma: f32) -> vec3<f32> {
    if (luma < 0.03) {
        return vec3<f32>(0.48, 0.12, 0.72);
    } else if (luma < 0.10) {
        return vec3<f32>(0.10, 0.25, 0.85);
    } else if (luma < 0.20) {
        return vec3<f32>(0.15, 0.65, 0.85);
    } else if (luma >= 0.38 && luma <= 0.44) {
        return vec3<f32>(0.22, 0.78, 0.32);
    } else if (luma >= 0.52 && luma <= 0.58) {
        return vec3<f32>(0.92, 0.55, 0.68);
    } else if (luma >= 0.82 && luma < 0.94) {
        return vec3<f32>(0.95, 0.85, 0.15);
    } else if (luma >= 0.94) {
        return vec3<f32>(0.95, 0.12, 0.12);
    }
    return vec3<f32>(luma, luma, luma);
}

// Interleaved Gradient Noise (eliminates 8-bit display banding)
fn ign_dither(p: vec2<f32>) -> f32 {
    return fract(52.9829189 * fract(dot(p, vec2<f32>(0.06711056, 0.00583715))));
}

// Numerically stable softplus(x, k) = ln(1 + exp(k * x)) / k
fn softplus_k(x: f32, k: f32) -> f32 {
    let kx = k * x;
    if (kx > 20.0) {
        return x;
    }
    if (kx < -20.0) {
        return 0.0;
    }
    return log(1.0 + exp(kx)) / k;
}

// Unbounded EV-domain strictly monotonic Highlights/Shadows delta (in stops) from EV input.
// Anchored around 18% middle gray with offset softplus knees (+-0.5 EV).
// Guaranteed d(log2 L_out)/d(log2 L_in) >= 0.57 across all (highlights, shadows) in [-1, 1]^2.
fn ev_highlights_shadows_delta_ev(e: f32, highlights: f32, shadows: f32) -> f32 {
    let k = 1.4;
    let u = softplus_k(e - 0.5, k);
    let v = softplus_k(-e - 0.5, k);
    let f_hi = u / (1.0 + 0.22 * u);
    let f_sh = v / (1.0 + 0.24 * v);
    return shadows * 0.72 * f_sh + highlights * 0.72 * f_hi;
}

// ============================================================================
// Pass 0.5: 1/4-Res Edge-Preserving Local Tone Mapping Base Layer (R16Float)
// ============================================================================

@group(0) @binding(10) var t_ltm_src: texture_2d<f32>;
@group(0) @binding(11) var s_ltm: sampler;

fn sample_superpixel_cam(base: vec2<i32>) -> vec3<f32> {
    let r  = fetch_lin(base);
    let g1 = fetch_lin(base + vec2<i32>(1, 0));
    let g2 = fetch_lin(base + vec2<i32>(0, 1));
    let b  = fetch_lin(base + vec2<i32>(1, 1));
    return vec3<f32>(r, 0.5 * (g1 + g2), b);
}

@fragment
fn luma_downsample_frag(in: VsOut) -> @location(0) vec4<f32> {
    let fpos = in.uv * vec2<f32>(f32(u_g.active_w), f32(u_g.active_h));
    // Align to RGGB 2x2 Bayer parity and cover full frame including non-4-multiple edges
    let b0 = clamp(
        vec2<i32>(floor(fpos - vec2<f32>(1.0, 1.0))) & vec2<i32>(~1, ~1),
        vec2<i32>(0, 0),
        vec2<i32>(max(0, u_g.active_w - 4), max(0, u_g.active_h - 4)),
    );
    // Average 2x2 RGGB superpixels across the 4x4 full-res footprint to prevent aliasing
    let cam_raw = 0.25 * (
        sample_superpixel_cam(b0)
        + sample_superpixel_cam(b0 + vec2<i32>(2, 0))
        + sample_superpixel_cam(b0 + vec2<i32>(0, 2))
        + sample_superpixel_cam(b0 + vec2<i32>(2, 2))
    );
    let wb = vec3<f32>(exp2(u_g.temp * 0.45), exp2(-u_g.tint * 0.35), exp2(-u_g.temp * 0.45));
    let cam = select(cam_raw * wb, reconstruct_raw_highlights(cam_raw, wb), u_g.highlight_recovery != 0);
    var rgb = CAM_TO_SGAMUT3 * cam;
    if (abs(u_g.vignette) > 0.001) {
        let d = in.uv - vec2<f32>(0.5, 0.5);
        let r2 = dot(d, d) * 2.0;
        rgb = rgb * max(0.2, 1.0 + u_g.vignette * r2);
    }
    rgb = rgb * exp2(u_g.exposure);
    let luma = sgamut3_safe_luma(rgb);
    let eps = 1e-4;
    let e = log2((luma + eps) / (0.18 + eps));
    return vec4<f32>(e, 0.0, 0.0, 1.0);
}

// 9-tap separable edge-preserving bilateral filter (sigma_s = 3.2, sigma_r = 1.25 EV)
// Offsets +-1, +-2, +-4, +-6 in 1/4-res texels = 49x49 full-res smooth receptive field.
fn bilateral_1d(uv: vec2<f32>, axis_step: vec2<f32>) -> f32 {
    let center = textureSampleLevel(t_ltm_src, s_ltm, uv, 0.0).r;
    let inv_2sr2 = 0.32; // 1 / (2 * 1.25^2)
    var sum = center;
    var wsum = 1.0;

    var offsets = array<f32, 4>(1.0, 2.0, 4.0, 6.0);
    var sw = array<f32, 4>(0.952, 0.823, 0.458, 0.172);
    for (var i = 0; i < 4; i = i + 1) {
        let delta = axis_step * offsets[i];
        let sp = textureSampleLevel(t_ltm_src, s_ltm, uv + delta, 0.0).r;
        let sm = textureSampleLevel(t_ltm_src, s_ltm, uv - delta, 0.0).r;
        let dp = sp - center;
        let dm = sm - center;
        let wp = sw[i] * exp(-dp * dp * inv_2sr2);
        let wm = sw[i] * exp(-dm * dm * inv_2sr2);
        sum = sum + sp * wp + sm * wm;
        wsum = wsum + wp + wm;
    }
    return sum / wsum;
}

@fragment
fn bilateral_h_frag(in: VsOut) -> @location(0) vec4<f32> {
    let v = bilateral_1d(in.uv, vec2<f32>(u_g.ltm_texel_x, 0.0));
    return vec4<f32>(v, 0.0, 0.0, 1.0);
}

@fragment
fn bilateral_v_frag(in: VsOut) -> @location(0) vec4<f32> {
    let v = bilateral_1d(in.uv, vec2<f32>(0.0, u_g.ltm_texel_y));
    return vec4<f32>(v, 0.0, 0.0, 1.0);
}

// Sensor-domain luminance-preserving soft highlight reconstruction: smoothly
// desaturates multi-channel clipped sensor highlights toward neutral gray/white at
// identical safe CIE Y luminance. Gated by the second-brightest sensor channel (`mid_raw`)
// so single-channel saturated light sources (blue LEDs, red taillights, lasers) are never
// collapsed into black/gray cores.
fn reconstruct_raw_highlights(cam_raw: vec3<f32>, wb: vec3<f32>) -> vec3<f32> {
    let cam_wb = cam_raw * wb;
    let max_raw = max(cam_raw.r, max(cam_raw.g, cam_raw.b));
    if (max_raw <= 0.94) {
        return cam_wb;
    }
    let min_raw = min(cam_raw.r, min(cam_raw.g, cam_raw.b));
    let mid_raw = cam_raw.r + cam_raw.g + cam_raw.b - max_raw - min_raw;
    let t_clip = smoothstep(0.94, 0.995, max_raw) * smoothstep(0.55, 0.90, mid_raw);
    if (t_clip <= 1e-6) {
        return cam_wb;
    }
    let hi_luma = sgamut3_safe_luma(CAM_TO_SGAMUT3 * cam_wb);
    return mix(cam_wb, vec3<f32>(hi_luma), t_clip);
}

// ACES RGC-style finite-limit smooth gamut compression (C1-continuous at th = 0.95, maps
// lim = 1.50 -> 1.0 with power p = 1.5). Keeps core Rec.709 gamut (dist <= 0.95) bit-identical
// and preserves ~98.2% linear purity on Rec.709 primaries while smoothly rolling out-of-gamut
// negative tails to 0 without hard clipping bands.
fn compress_gamut_smooth(rgb: vec3<f32>) -> vec3<f32> {
    let ach = max(rgb.r, max(rgb.g, rgb.b));
    if (ach <= 1e-6) {
        return vec3<f32>(0.0);
    }
    let dist = (vec3<f32>(ach) - rgb) / ach;
    let th = 0.95;
    // Exact inverse scale for (th = 0.95, lim = 1.50, p = 1.5): 1 / 0.05093506
    let inv_s = 19.632841;
    let over = max(dist - vec3<f32>(th), vec3<f32>(0.0));
    let u = over * inv_s;
    let u_p = u * sqrt(u);
    let denom = pow(vec3<f32>(1.0) + u_p, vec3<f32>(1.0 / 1.5));
    let compressed = min(vec3<f32>(th) + over / denom, vec3<f32>(1.0));
    let d_out = select(dist, compressed, dist > vec3<f32>(th));
    return max(vec3<f32>(0.0), vec3<f32>(ach) * (vec3<f32>(1.0) - d_out));
}

@fragment
fn grade_frag(in: VsOut) -> @location(0) vec4<f32> {
    let cam_raw = demosaic_rggb(in.uv);
    let is_before = (u_g.ab_split_x >= 0.0) && (in.uv.x < u_g.ab_split_x);

    var rgb: vec3<f32>;
    if (is_before) {
        rgb = max(vec3<f32>(0.0), CAM_TO_REC709 * cam_raw);
    } else {
        // 1. White balance + optional sensor-domain soft highlight reconstruction
        let wb = vec3<f32>(exp2(u_g.temp * 0.45), exp2(-u_g.tint * 0.35), exp2(-u_g.temp * 0.45));
        let cam = select(cam_raw * wb, reconstruct_raw_highlights(cam_raw, wb), u_g.highlight_recovery != 0);

        // 2. Enter wide-gamut Linear S-Gamut3 working space without premature Rec.709 clipping
        rgb = CAM_TO_SGAMUT3 * cam;

        // 3. Radial lens vignette compensation in linear light
        if (abs(u_g.vignette) > 0.001) {
            let d = in.uv - vec2<f32>(0.5, 0.5);
            let r2 = dot(d, d) * 2.0;
            rgb = rgb * max(0.2, 1.0 + u_g.vignette * r2);
        }

        // 4. Linear exposure
        rgb = rgb * exp2(u_g.exposure);

        // 5. Unbounded EV-domain strictly monotonic Highlights / Shadows (+ Phase 2 Local Tone Mapping)
        if (abs(u_g.highlights) > 0.001 || abs(u_g.shadows) > 0.001) {
            let luma = sgamut3_safe_luma(rgb);
            let eps = 1e-4;
            let e_pix = log2((luma + eps) / (0.18 + eps));
            var e_eff = e_pix;
            if (u_g.local_tone_strength > 0.001) {
                let e_base = textureSampleLevel(t_base_luma, s_lut, in.uv, 0.0).r;
                // Anti-halo soft clamp keeps micro-contrast crisp without ringing on hard backlit edges
                let diff = clamp(e_pix - e_base, -1.5, 1.5);
                let e_base_safe = e_pix - diff;
                e_eff = mix(e_pix, e_base_safe, clamp(u_g.local_tone_strength, 0.0, 1.0));
            }
            let de = ev_highlights_shadows_delta_ev(e_eff, u_g.highlights, u_g.shadows);
            rgb = rgb * exp2(de);
        }

        // 6. Contrast around 18% middle gray (strictly monotonic & C1-continuous for both signs)
        if (abs(u_g.contrast) > 0.001) {
            let c_pow = exp2(u_g.contrast * 0.85);
            let pos_rgb = max(rgb, vec3<f32>(0.0));
            let pow_rgb = 0.18 * pow(max(pos_rgb, vec3<f32>(1e-7)) / 0.18, vec3<f32>(c_pow));
            var contrasted = pow_rgb;
            if (u_g.contrast < 0.0) {
                // Only negative contrast (c_pow < 1) has unbounded slope at 0; smoothstep into linear
                // is strictly monotonic because pow_rgb > pos_rgb on (0, 0.18).
                let t_zero = smoothstep(vec3<f32>(0.0), vec3<f32>(1e-4), pos_rgb);
                contrasted = mix(pos_rgb, pow_rgb, t_zero);
            }
            rgb = select(rgb, contrasted, rgb > vec3<f32>(0.0));
        }

        // 7. Wide-gamut saturation
        let luma2 = sgamut3_safe_luma(rgb);
        rgb = mix(vec3<f32>(luma2), rgb, u_g.saturation);

        // 8. Convert S-Gamut3 -> target output primaries:
        // - S-Log3 / S-Gamut3[.Cine]: preserve full wide-gamut saturation
        // - LinearRaw or Adobe DCP (rolloff bit 2): preserve exact CAM_TO_REC709 matrix passthrough
        // - Builtin Rec.709 / sRGB: apply ACES RGC-style finite-limit smooth gamut compression
        let bypass_gamut = (u_g.rolloff & 4) != 0;
        if (u_g.color_mode == 3) {
            rgb = max(vec3<f32>(0.0), SGAMUT3_TO_SGAMUT3_CINE * rgb);
        } else if (u_g.color_mode == 5) {
            rgb = max(vec3<f32>(0.0), rgb);
        } else if (u_g.color_mode == 4 || bypass_gamut) {
            rgb = max(vec3<f32>(0.0), SGAMUT3_TO_REC709 * rgb);
        } else {
            rgb = compress_gamut_smooth(SGAMUT3_TO_REC709 * rgb);
        }
    }

    let soft_rolloff = (u_g.rolloff & 1) != 0;

    var display_rgb: vec3<f32>;
    if (is_before) {
        display_rgb = linear_to_srgb(clamp(rgb, vec3<f32>(0.0), vec3<f32>(1.0)));
    } else if (u_g.color_mode == 0) {
        let mapped = filmic_tonemap_rec709(rgb * 1.15);
        display_rgb = linear_to_rec709(mapped);
    } else if (u_g.color_mode == 1) {
        if (soft_rolloff) {
            let shoulder = 0.85 + 0.15 * tanh(max(rgb - 0.85, vec3<f32>(0.0)) / 0.35);
            rgb = mix(rgb, shoulder, step(vec3<f32>(0.85), rgb));
        }
        display_rgb = linear_to_rec709(clamp(rgb, vec3<f32>(0.0), vec3<f32>(1.0)));
    } else if (u_g.color_mode == 3 || u_g.color_mode == 5) {
        display_rgb = linear_to_slog3(rgb);
    } else if (u_g.color_mode == 4) {
        // Preserve >1.0 scene-linear headroom when feeding a 3D LUT with DOMAIN_MAX > 1.0
        if (u_g.lut_strength > 0.001) {
            display_rgb = max(rgb, vec3<f32>(0.0));
        } else {
            display_rgb = clamp(rgb, vec3<f32>(0.0), vec3<f32>(1.0));
        }
    } else {
        if (soft_rolloff) {
            let shoulder = 0.85 + 0.15 * tanh(max(rgb - 0.85, vec3<f32>(0.0)) / 0.35);
            rgb = mix(rgb, shoulder, step(vec3<f32>(0.85), rgb));
        }
        display_rgb = linear_to_srgb(clamp(rgb, vec3<f32>(0.0), vec3<f32>(1.0)));
    }

    if (!is_before && u_g.lut_strength > 0.001) {
        let dmin = vec3<f32>(u_g.lut_min_r, u_g.lut_min_g, u_g.lut_min_b);
        let dmax = vec3<f32>(u_g.lut_max_r, u_g.lut_max_g, u_g.lut_max_b);
        let norm = clamp((display_rgb - dmin) / max(dmax - dmin, vec3<f32>(1e-5)), vec3<f32>(0.0), vec3<f32>(1.0));
        let scale = (u_g.lut_size - 1.0) / u_g.lut_size;
        let offset = 0.5 / u_g.lut_size;
        let lut_rgb = textureSampleLevel(t_lut, s_lut, norm * scale + offset, 0.0).rgb;
        display_rgb = mix(display_rgb, lut_rgb, u_g.lut_strength);
    }

    display_rgb = clamp(display_rgb, vec3<f32>(0.0), vec3<f32>(1.0));
    return vec4<f32>(display_rgb, 1.0);
}

// ============================================================================
// Pass 5: Display Monitoring Overlays + 8-bit IGN Dithering (Post-Denoise & Post-Scopes)
// ============================================================================

@group(0) @binding(0) var t_ov_src: texture_2d<f32>;
@group(0) @binding(1) var s_ov: sampler;
@group(0) @binding(2) var<uniform> u_ov: GradeUniforms;

fn apply_aspect_mask_ov(rgb_in: vec3<f32>, uv: vec2<f32>) -> vec3<f32> {
    if (u_ov.aspect_mask <= 0) {
        return rgb_in;
    }
    let src_ar = f32(u_ov.active_w) / max(1.0, f32(u_ov.active_h));
    if (u_ov.aspect_mask == 5) {
        let dx = abs(uv.x - 0.5);
        let dy = abs(uv.y - 0.5);
        let px = 1.0 / max(1.0, f32(u_ov.active_w));
        let py = 1.0 / max(1.0, f32(u_ov.active_h));
        let on_90 = (abs(dx - 0.45) < px * 1.2 && dy <= 0.45) || (abs(dy - 0.45) < py * 1.2 && dx <= 0.45);
        let on_80 = (abs(dx - 0.40) < px * 1.0 && dy <= 0.40) || (abs(dy - 0.40) < py * 1.0 && dx <= 0.40);
        if (on_90) {
            return mix(rgb_in, vec3<f32>(0.95, 0.95, 0.95), 0.55);
        } else if (on_80) {
            return mix(rgb_in, vec3<f32>(0.70, 0.85, 1.0), 0.35);
        }
        return rgb_in;
    }

    var target_ar = src_ar;
    if (u_ov.aspect_mask == 1) {
        target_ar = 2.39;
    } else if (u_ov.aspect_mask == 2) {
        target_ar = 1.85;
    } else if (u_ov.aspect_mask == 3) {
        target_ar = 4.0 / 3.0;
    } else if (u_ov.aspect_mask == 4) {
        target_ar = 9.0 / 16.0;
    }

    let px = 1.0 / max(1.0, f32(u_ov.active_w));
    let py = 1.0 / max(1.0, f32(u_ov.active_h));
    if (target_ar > src_ar) {
        let half_h = 0.5 * (src_ar / target_ar);
        let dy = abs(uv.y - 0.5);
        if (abs(dy - half_h) < py * 1.2) {
            return mix(rgb_in, vec3<f32>(0.92, 0.92, 0.92), 0.65);
        } else if (dy > half_h) {
            return rgb_in * 0.24;
        }
    } else if (target_ar < src_ar) {
        let half_w = 0.5 * (target_ar / src_ar);
        let dx = abs(uv.x - 0.5);
        if (abs(dx - half_w) < px * 1.2) {
            return mix(rgb_in, vec3<f32>(0.92, 0.92, 0.92), 0.65);
        } else if (dx > half_w) {
            return rgb_in * 0.24;
        }
    }
    return rgb_in;
}

@fragment
fn overlay_frag(in: VsOut) -> @location(0) vec4<f32> {
    var display_rgb = clamp(textureSampleLevel(t_ov_src, s_ov, in.uv, 0.0).rgb, vec3<f32>(0.0), vec3<f32>(1.0));
    let is_before = (u_ov.ab_split_x >= 0.0) && (in.uv.x < u_ov.ab_split_x);
    let dither_enabled = (u_ov.rolloff & 2) == 0;

    // Compute screen-space luma gradient unconditionally (uniform control flow for dpdx/dpdy)
    let y_ire = dot(display_rgb, vec3<f32>(0.2126, 0.7152, 0.0722));
    let gx = dpdx(y_ire);
    let gy = dpdy(y_ire);
    let edge_mag = sqrt(gx * gx + gy * gy);

    // Subtle IGN dithering when viewing clean image on 8-bit display (applied AFTER denoise so NR never blurs dither)
    if (dither_enabled && u_ov.overlay_mode == 0 && u_ov.peaking_strength <= 0.001) {
        let dith = (ign_dither(in.pos.xy) - 0.5) / 255.0;
        display_rgb = clamp(display_rgb + vec3<f32>(dith), vec3<f32>(0.0), vec3<f32>(1.0));
    }

    // Monitoring Overlays (never blurred by denoise, never pollute GPU Scopes)
    if (!is_before && u_ov.overlay_mode == 1) {
        display_rgb = false_color_ire(y_ire);
    } else if (!is_before && u_ov.overlay_mode == 2) {
        let peak = max(display_rgb.r, max(display_rgb.g, display_rgb.b));
        if (peak >= 0.95) {
            let stripe = (i32(in.pos.x) + i32(in.pos.y)) & 15;
            if (stripe < 6) {
                display_rgb = vec3<f32>(0.98, 0.18, 0.18);
            }
        }
    }

    // Focus Peaking (vivid red-orange edge highlight)
    if (!is_before && u_ov.peaking_strength > 0.001) {
        let thresh = mix(0.11, 0.025, clamp(u_ov.peaking_strength, 0.0, 1.0));
        if (edge_mag > thresh) {
            let amt = clamp((edge_mag - thresh) * 8.0, 0.35, 1.0);
            display_rgb = mix(display_rgb, vec3<f32>(1.0, 0.18, 0.12), amt);
        }
    }

    display_rgb = apply_aspect_mask_ov(display_rgb, in.uv);
    // Target is `Rgba8UnormSrgb` (required by egui-wgpu 0.29 `register_native_texture`, which
    // unconditionally applies `gamma_from_linear_rgba` after hardware sRGB->linear sampling).
    // Convert already-display-encoded `display_rgb` to linear so the hardware sRGB write stores
    // exact `round(display_rgb * 255)` with zero double-gamma across all wgpu backends.
    return vec4<f32>(srgb_to_linear(display_rgb), 1.0);
}

// ============================================================================
// Pass 2 (MRT): 3-Layer GPU Denoise
// ============================================================================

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
};

@group(0) @binding(0) var t_cur: texture_2d<f32>;
@group(0) @binding(1) var t_prev: texture_2d<f32>;
@group(0) @binding(2) var s_lin: sampler;
@group(0) @binding(3) var<uniform> u_dn: DenoiseUniforms;
@group(0) @binding(4) var t_ref0: texture_2d<f32>; // t - 1
@group(0) @binding(5) var t_ref1: texture_2d<f32>; // t + 1
@group(0) @binding(6) var t_ref2: texture_2d<f32>; // t - 2
@group(0) @binding(7) var t_ref3: texture_2d<f32>; // t + 2

struct DenoiseOut {
    @location(0) out_display: vec4<f32>,
    @location(1) out_hist: vec4<f32>,
};

fn rgb_to_ycbcr(c: vec3<f32>) -> vec3<f32> {
    let y  = dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
    let cb = (c.b - y) * 0.5389;
    let cr = (c.r - y) * 0.6350;
    return vec3<f32>(y, cb, cr);
}

fn ycbcr_to_rgb(ycc: vec3<f32>) -> vec3<f32> {
    let y  = ycc.x;
    let cb = ycc.y;
    let cr = ycc.z;
    let r  = y + 1.5748 * cr;
    let g  = y - 0.1873 * cb - 0.4681 * cr;
    let b  = y + 1.8556 * cb;
    return clamp(vec3<f32>(r, g, b), vec3<f32>(0.0), vec3<f32>(1.0));
}

var<private> CHROMA_OFFS: array<vec2<f32>, 12> = array<vec2<f32>, 12>(
    vec2<f32>(-2.0,  0.0), vec2<f32>( 2.0,  0.0), vec2<f32>( 0.0, -2.0), vec2<f32>( 0.0,  2.0),
    vec2<f32>(-2.0, -2.0), vec2<f32>( 2.0, -2.0), vec2<f32>(-2.0,  2.0), vec2<f32>( 2.0,  2.0),
    vec2<f32>(-4.0,  0.0), vec2<f32>( 4.0,  0.0), vec2<f32>( 0.0, -4.0), vec2<f32>( 0.0,  4.0),
);

fn sample_temporal_rgb(s_uv: vec2<f32>, m_lo: f32, m_hi: f32) -> vec3<f32> {
    let sc = textureSampleLevel(t_cur, s_lin, s_uv, 0.0).rgb;
    if (u_dn.temporal_nr <= 0.001) {
        return sc;
    }
    if (u_dn.ref_mask != 0u) {
        var acc = sc;
        var wt = 1.0;
        if ((u_dn.ref_mask & 1u) != 0u) {
            let r0 = textureSampleLevel(t_ref0, s_lin, s_uv, 0.0).rgb;
            let w0 = u_dn.temporal_nr * (1.0 - smoothstep(m_lo, m_hi, length(sc - r0)));
            acc = acc + r0 * w0;
            wt = wt + w0;
        }
        if ((u_dn.ref_mask & 2u) != 0u) {
            let r1 = textureSampleLevel(t_ref1, s_lin, s_uv, 0.0).rgb;
            let w1 = u_dn.temporal_nr * (1.0 - smoothstep(m_lo, m_hi, length(sc - r1)));
            acc = acc + r1 * w1;
            wt = wt + w1;
        }
        return acc / wt;
    } else if (u_dn.has_prev == 1) {
        let sp = textureSampleLevel(t_prev, s_lin, s_uv, 0.0).rgb;
        let alpha = u_dn.temporal_nr * 0.72 * (1.0 - smoothstep(m_lo, m_hi, length(sc - sp)));
        return mix(sc, sp, alpha);
    }
    return sc;
}

@fragment
fn denoise_frag(in: VsOut) -> DenoiseOut {
    let uv = in.uv;
    let texel = vec2<f32>(u_dn.texel_x, u_dn.texel_y);
    let cur = textureSampleLevel(t_cur, s_lin, uv, 0.0).rgb;

    var res: DenoiseOut;

    if (u_dn.ab_split_x >= 0.0 && uv.x < u_dn.ab_split_x) {
        res.out_hist = vec4<f32>(cur, 1.0);
        res.out_display = vec4<f32>(cur, 1.0);
        return res;
    }

    var base_rgb = cur;
    let cur_y = dot(cur, vec3<f32>(0.2126, 0.7152, 0.0722));
    // Shadow-aware noise sigma scaling (dark shadows carry stronger shot noise)
    let shadow_scale = 1.0 + 0.75 * (1.0 - clamp(cur_y, 0.0, 1.0));
    let m_lo = (0.010 + u_dn.motion_thresh * 0.055) * shadow_scale;
    let m_hi = m_lo * 2.6;

    if (u_dn.ref_mask != 0u && u_dn.temporal_nr > 0.001) {
        // Multi-frame 3/5-frame bidirectional Motion-Adaptive Temporal Denoise (Scheme C)
        let cur_p = 0.2 * (
            cur +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>( texel.x, 0.0), 0.0).rgb +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>(-texel.x, 0.0), 0.0).rgb +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>(0.0,  texel.y), 0.0).rgb +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>(0.0, -texel.y), 0.0).rgb
        );
        var acc = cur;
        var w_tot = 1.0;

        if ((u_dn.ref_mask & 1u) != 0u) {
            let r0 = textureSampleLevel(t_ref0, s_lin, uv, 0.0).rgb;
            let r0_p = 0.2 * (
                r0 +
                textureSampleLevel(t_ref0, s_lin, uv + vec2<f32>( texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref0, s_lin, uv + vec2<f32>(-texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref0, s_lin, uv + vec2<f32>(0.0,  texel.y), 0.0).rgb +
                textureSampleLevel(t_ref0, s_lin, uv + vec2<f32>(0.0, -texel.y), 0.0).rgb
            );
            let w0 = u_dn.temporal_nr * (1.0 - smoothstep(m_lo, m_hi, length(cur_p - r0_p)));
            acc = acc + r0 * w0;
            w_tot = w_tot + w0;
        }
        if ((u_dn.ref_mask & 2u) != 0u) {
            let r1 = textureSampleLevel(t_ref1, s_lin, uv, 0.0).rgb;
            let r1_p = 0.2 * (
                r1 +
                textureSampleLevel(t_ref1, s_lin, uv + vec2<f32>( texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref1, s_lin, uv + vec2<f32>(-texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref1, s_lin, uv + vec2<f32>(0.0,  texel.y), 0.0).rgb +
                textureSampleLevel(t_ref1, s_lin, uv + vec2<f32>(0.0, -texel.y), 0.0).rgb
            );
            let w1 = u_dn.temporal_nr * (1.0 - smoothstep(m_lo, m_hi, length(cur_p - r1_p)));
            acc = acc + r1 * w1;
            w_tot = w_tot + w1;
        }
        if ((u_dn.ref_mask & 4u) != 0u) {
            let r2 = textureSampleLevel(t_ref2, s_lin, uv, 0.0).rgb;
            let r2_p = 0.2 * (
                r2 +
                textureSampleLevel(t_ref2, s_lin, uv + vec2<f32>( texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref2, s_lin, uv + vec2<f32>(-texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref2, s_lin, uv + vec2<f32>(0.0,  texel.y), 0.0).rgb +
                textureSampleLevel(t_ref2, s_lin, uv + vec2<f32>(0.0, -texel.y), 0.0).rgb
            );
            let w2 = 0.78 * u_dn.temporal_nr * (1.0 - smoothstep(m_lo, m_hi, length(cur_p - r2_p)));
            acc = acc + r2 * w2;
            w_tot = w_tot + w2;
        }
        if ((u_dn.ref_mask & 8u) != 0u) {
            let r3 = textureSampleLevel(t_ref3, s_lin, uv, 0.0).rgb;
            let r3_p = 0.2 * (
                r3 +
                textureSampleLevel(t_ref3, s_lin, uv + vec2<f32>( texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref3, s_lin, uv + vec2<f32>(-texel.x, 0.0), 0.0).rgb +
                textureSampleLevel(t_ref3, s_lin, uv + vec2<f32>(0.0,  texel.y), 0.0).rgb +
                textureSampleLevel(t_ref3, s_lin, uv + vec2<f32>(0.0, -texel.y), 0.0).rgb
            );
            let w3 = 0.78 * u_dn.temporal_nr * (1.0 - smoothstep(m_lo, m_hi, length(cur_p - r3_p)));
            acc = acc + r3 * w3;
            w_tot = w_tot + w3;
        }
        base_rgb = acc / w_tot;
    } else if (u_dn.has_prev == 1 && u_dn.temporal_nr > 0.001) {
        let prev = textureSampleLevel(t_prev, s_lin, uv, 0.0).rgb;
        let cur_avg = 0.2 * (
            cur +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>( texel.x, 0.0), 0.0).rgb +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>(-texel.x, 0.0), 0.0).rgb +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>(0.0,  texel.y), 0.0).rgb +
            textureSampleLevel(t_cur, s_lin, uv + vec2<f32>(0.0, -texel.y), 0.0).rgb
        );
        let prev_avg = 0.2 * (
            prev +
            textureSampleLevel(t_prev, s_lin, uv + vec2<f32>( texel.x, 0.0), 0.0).rgb +
            textureSampleLevel(t_prev, s_lin, uv + vec2<f32>(-texel.x, 0.0), 0.0).rgb +
            textureSampleLevel(t_prev, s_lin, uv + vec2<f32>(0.0,  texel.y), 0.0).rgb +
            textureSampleLevel(t_prev, s_lin, uv + vec2<f32>(0.0, -texel.y), 0.0).rgb
        );
        let diff = length(cur_avg - prev_avg);
        let motion = smoothstep(m_lo, m_hi, diff);
        let alpha = u_dn.temporal_nr * 0.72 * (1.0 - motion);
        base_rgb = mix(cur, prev, alpha);
    }

    res.out_hist = vec4<f32>(base_rgb, 1.0);

    let ycc0 = rgb_to_ycbcr(base_rgb);
    var y_out = ycc0.x;
    var c_out = ycc0.yz;

    if (u_dn.luma_nr > 0.001) {
        let shadow_boost = 1.0 + 0.45 * (1.0 - clamp(ycc0.x, 0.0, 1.0));
        let sigma_y = (0.012 + u_dn.luma_nr * 0.075) * shadow_boost;
        let inv_2sy2 = 0.5 / (sigma_y * sigma_y);

        var y_sum = ycc0.x;
        var w_sum = 1.0;
        for (var dy: i32 = -1; dy <= 1; dy = dy + 1) {
            for (var dx: i32 = -1; dx <= 1; dx = dx + 1) {
                if (dx == 0 && dy == 0) {
                    continue;
                }
                let s_uv = uv + vec2<f32>(f32(dx), f32(dy)) * texel;
                let s_rgb = sample_temporal_rgb(s_uv, m_lo, m_hi);
                let sy = dot(s_rgb, vec3<f32>(0.2126, 0.7152, 0.0722));
                let d = sy - ycc0.x;
                let w_s = select(0.5, 0.75, dx == 0 || dy == 0);
                let w = w_s * exp(-d * d * inv_2sy2);
                y_sum = y_sum + sy * w;
                w_sum = w_sum + w;
            }
        }
        y_out = mix(ycc0.x, y_sum / w_sum, u_dn.luma_nr);
    }

    if (u_dn.chroma_nr > 0.001) {
        let sigma_ey = 0.06 + u_dn.chroma_nr * 0.14;
        let inv_2ey2 = 0.5 / (sigma_ey * sigma_ey);
        let sigma_c = 0.05 + u_dn.chroma_nr * 0.20;
        let inv_2c2 = 0.5 / (sigma_c * sigma_c);

        var c_sum = ycc0.yz;
        var wc_sum = 1.0;
        for (var i: i32 = 0; i < 12; i = i + 1) {
            let s_uv = uv + CHROMA_OFFS[i] * texel;
            let s_ycc = rgb_to_ycbcr(sample_temporal_rgb(s_uv, m_lo, m_hi));
            let dy = s_ycc.x - ycc0.x;
            let dc = s_ycc.yz - ycc0.yz;
            let w_spatial = select(select(0.40, 0.60, i < 8), 0.85, i < 4);
            let w = w_spatial * exp(-dy * dy * inv_2ey2 - dot(dc, dc) * inv_2c2);
            c_sum = c_sum + s_ycc.yz * w;
            wc_sum = wc_sum + w;
        }
        c_out = mix(ycc0.yz, c_sum / wc_sum, u_dn.chroma_nr);
    }

    res.out_display = vec4<f32>(ycbcr_to_rgb(vec3<f32>(y_out, c_out)), 1.0);
    return res;
}

// ============================================================================
// Pass 3: Lightweight Scope Downsample Blit (256x144)
// ============================================================================

@group(0) @binding(0) var t_scope_src: texture_2d<f32>;
@group(0) @binding(1) var s_scope: sampler;

@fragment
fn scope_blit_frag(in: VsOut) -> @location(0) vec4<f32> {
    return textureSample(t_scope_src, s_scope, in.uv);
}

// ============================================================================
// Pass 4: Pure GPU Compute Scopes (Zero CPU Readback!)
//   Buffer layout (u32 counts):
//     [0 .. 1024)         : Histogram R(256), G(256), B(256), Y(256)
//     [1024 .. 33792)     : Luma Waveform 256 x 128
//     [33792 .. 132096)   : RGB Parade 3 x (256 x 128) (sampled at 85px per channel)
//     [132096 .. 148480)  : Vectorscope 128 x 128 (Cb, Cr)
//     Total = 148480 u32s (~580 KB)
// ============================================================================

const SC_HIST_OFF: u32   = 0u;
const SC_WF_OFF: u32     = 1024u;
const SC_PARADE_OFF: u32 = 33792u;
const SC_VEC_OFF: u32    = 132096u;
const SC_TOTAL_U32: u32  = 148480u;

struct ScopeUniforms {
    mode: u32, // 0 = Waveform, 1 = RGB Parade, 2 = Histogram, 3 = Vectorscope
    _p0: u32,
    _p1: u32,
    _p2: u32,
};

@group(0) @binding(0) var<storage, read_write> scope_buf: array<atomic<u32>>;
@group(0) @binding(1) var t_scope_in: texture_2d<f32>;
@group(0) @binding(2) var out_scope_tex: texture_storage_2d<rgba8unorm, write>;
@group(0) @binding(3) var<uniform> u_sc: ScopeUniforms;

@compute @workgroup_size(256, 1, 1)
fn scope_clear_cs(@builtin(global_invocation_id) gid: vec3<u32>) {
    let idx = gid.x;
    if (idx < SC_TOTAL_U32) {
        atomicStore(&scope_buf[idx], 0u);
    }
}

@compute @workgroup_size(16, 16, 1)
fn scope_accum_cs(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (gid.x >= 256u || gid.y >= 144u) {
        return;
    }
    let c = clamp(textureLoad(t_scope_in, vec2<i32>(i32(gid.x), i32(gid.y)), 0).rgb, vec3<f32>(0.0), vec3<f32>(1.0));
    let r_u = u32(clamp(round(c.r * 255.0), 0.0, 255.0));
    let g_u = u32(clamp(round(c.g * 255.0), 0.0, 255.0));
    let b_u = u32(clamp(round(c.b * 255.0), 0.0, 255.0));
    let y_f = dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
    let y_u = u32(clamp(round(y_f * 255.0), 0.0, 255.0));

    // Histogram
    atomicAdd(&scope_buf[SC_HIST_OFF + r_u], 1u);
    atomicAdd(&scope_buf[SC_HIST_OFF + 256u + g_u], 1u);
    atomicAdd(&scope_buf[SC_HIST_OFF + 512u + b_u], 1u);
    atomicAdd(&scope_buf[SC_HIST_OFF + 768u + y_u], 1u);

    // Luma Waveform (256 x 128)
    let wf_y = 127u - (y_u >> 1u);
    atomicAdd(&scope_buf[SC_WF_OFF + wf_y * 256u + gid.x], 1u);

    // RGB Parade (3 bands in 256 x 128)
    let ry = 127u - (r_u >> 1u);
    let gy = 127u - (g_u >> 1u);
    let by = 127u - (b_u >> 1u);
    atomicAdd(&scope_buf[SC_PARADE_OFF + ry * 256u + gid.x], 1u);
    atomicAdd(&scope_buf[SC_PARADE_OFF + 32768u + gy * 256u + gid.x], 1u);
    atomicAdd(&scope_buf[SC_PARADE_OFF + 65536u + by * 256u + gid.x], 1u);

    // Vectorscope (128 x 128, Cb horizontal, Cr vertical upward)
    let cb = (c.b - y_f) * 0.5389; // approx [-0.5, 0.5]
    let cr = (c.r - y_f) * 0.6350; // approx [-0.5, 0.5]
    let vx = u32(clamp(round((cb * 0.92 + 0.5) * 127.0), 0.0, 127.0));
    let vy = u32(clamp(round((0.5 - cr * 0.92) * 127.0), 0.0, 127.0));
    atomicAdd(&scope_buf[SC_VEC_OFF + vy * 128u + vx], 1u);
}

@compute @workgroup_size(16, 16, 1)
fn scope_render_cs(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (gid.x >= 256u || gid.y >= 144u) {
        return;
    }
    let x = gid.x;
    let y = gid.y;
    // Deep studio scope background
    var col = vec3<f32>(0.043, 0.047, 0.063);

    if (u_sc.mode == 0u) {
        // Luma Waveform
        let sy = (y * 128u) / 144u;
        // Broadcast IRE graticules at 0, 25, 50, 75, 100%
        if (y == 4u || y == 39u || y == 72u || y == 106u || y == 140u) {
            col = vec3<f32>(0.13, 0.15, 0.20);
        }
        let cnt = atomicLoad(&scope_buf[SC_WF_OFF + sy * 256u + x]);
        if (cnt > 0u) {
            let v = clamp(log2(1.0 + f32(cnt) * 2.2) * 0.26, 0.0, 1.0);
            let glow = vec3<f32>(0.18 + 0.52 * v, 0.78 + 0.22 * v, 0.48 + 0.45 * v);
            col = mix(col, glow, clamp(v * 1.15, 0.15, 1.0));
        }
    } else if (u_sc.mode == 1u) {
        // RGB Parade (3 side-by-side panels)
        let sy = (y * 128u) / 144u;
        if (y == 4u || y == 39u || y == 72u || y == 106u || y == 140u) {
            col = vec3<f32>(0.13, 0.15, 0.20);
        }
        if (x == 85u || x == 171u) {
            col = vec3<f32>(0.18, 0.20, 0.26);
        } else if (x < 85u) {
            let sx = min(255u, (x * 256u) / 85u);
            let cnt = atomicLoad(&scope_buf[SC_PARADE_OFF + sy * 256u + sx]);
            if (cnt > 0u) {
                let v = clamp(log2(1.0 + f32(cnt) * 2.2) * 0.28, 0.0, 1.0);
                col = mix(col, vec3<f32>(0.98, 0.28 + 0.35 * v, 0.24 + 0.25 * v), clamp(v * 1.2, 0.18, 1.0));
            }
        } else if (x < 171u) {
            let sx = min(255u, ((x - 86u) * 256u) / 85u);
            let cnt = atomicLoad(&scope_buf[SC_PARADE_OFF + 32768u + sy * 256u + sx]);
            if (cnt > 0u) {
                let v = clamp(log2(1.0 + f32(cnt) * 2.2) * 0.28, 0.0, 1.0);
                col = mix(col, vec3<f32>(0.24 + 0.25 * v, 0.96, 0.36 + 0.35 * v), clamp(v * 1.2, 0.18, 1.0));
            }
        } else {
            let sx = min(255u, ((x - 172u) * 256u) / 84u);
            let cnt = atomicLoad(&scope_buf[SC_PARADE_OFF + 65536u + sy * 256u + sx]);
            if (cnt > 0u) {
                let v = clamp(log2(1.0 + f32(cnt) * 2.2) * 0.28, 0.0, 1.0);
                col = mix(col, vec3<f32>(0.28 + 0.30 * v, 0.52 + 0.35 * v, 1.0), clamp(v * 1.2, 0.18, 1.0));
            }
        }
    } else if (u_sc.mode == 2u) {
        // RGBY Histogram
        if (y == 36u || y == 72u || y == 108u || x == 64u || x == 128u || x == 192u) {
            col = vec3<f32>(0.11, 0.125, 0.17);
        }
        let hr = f32(atomicLoad(&scope_buf[SC_HIST_OFF + x]));
        let hg = f32(atomicLoad(&scope_buf[SC_HIST_OFF + 256u + x]));
        let hb = f32(atomicLoad(&scope_buf[SC_HIST_OFF + 512u + x]));
        let hy = f32(atomicLoad(&scope_buf[SC_HIST_OFF + 768u + x]));
        let norm = 1.0 / 900.0;
        let fr = clamp(sqrt(hr * norm), 0.0, 1.0);
        let fg = clamp(sqrt(hg * norm), 0.0, 1.0);
        let fb = clamp(sqrt(hb * norm), 0.0, 1.0);
        let fy = clamp(sqrt(hy * norm), 0.0, 1.0);
        let yf = 1.0 - f32(y) / 143.0;
        if (yf <= fy) {
            col = col + vec3<f32>(0.16, 0.17, 0.19);
        }
        if (yf <= fr) {
            col.r = min(1.0, col.r + 0.65);
        }
        if (yf <= fg) {
            col.g = min(1.0, col.g + 0.60);
        }
        if (yf <= fb) {
            col.b = min(1.0, col.b + 0.72);
        }
    } else {
        // Vectorscope (centered circular graticule + Skin Tone I-line at 123 deg)
        let cx = 128.0;
        let cy = 72.0;
        let rad = 64.0;
        let dx = (f32(x) - cx) / rad;
        let dy = (cy - f32(y)) / rad; // +dy is +Cr (upward)
        let dist = sqrt(dx * dx + dy * dy);

        // Outer & inner rings + crosshairs
        if (abs(dist - 1.0) < 0.018 || abs(dist - 0.5) < 0.015) {
            col = vec3<f32>(0.18, 0.21, 0.27);
        } else if ((abs(dx) < 0.015 || abs(dy) < 0.015) && dist <= 1.0) {
            col = vec3<f32>(0.14, 0.16, 0.21);
        }

        // Skin Tone Line (I-line: Cb = -0.354, Cr = +0.545 direction, ~123 deg in Cb-Cr plane)
        if (dist <= 1.0 && dx < 0.0 && dy > 0.0) {
            let line_dist = abs(dx * 0.8387 + dy * 0.5446);
            if (line_dist < 0.018) {
                col = vec3<f32>(0.78, 0.48, 0.34);
            }
        }

        // Sample Vectorscope 128x128 accumulator
        if (abs(dx) <= 1.0 && abs(dy) <= 1.0) {
            let vx = u32(clamp(round((dx * 0.5 + 0.5) * 127.0), 0.0, 127.0));
            let vy = u32(clamp(round((0.5 - dy * 0.5) * 127.0), 0.0, 127.0));
            let cnt = atomicLoad(&scope_buf[SC_VEC_OFF + vy * 128u + vx]);
            if (cnt > 0u) {
                let v = clamp(log2(1.0 + f32(cnt) * 2.5) * 0.26, 0.0, 1.0);
                // Colorize trace by its own Cb/Cr hue
                let cb = dx * 0.5;
                let cr = dy * 0.5;
                let hue_rgb = clamp(vec3<f32>(0.62 + 1.4 * cr, 0.62 - 0.2 * cb - 0.5 * cr, 0.62 + 1.6 * cb), vec3<f32>(0.15), vec3<f32>(1.0));
                col = mix(col, hue_rgb, clamp(v * 1.15, 0.22, 1.0));
            }
        }
    }

    // `out_scope_tex` is an `Rgba8Unorm` storage texture sampled by egui-wgpu's sRGB-expecting
    // shader (`gamma_from_linear_rgba`), so store linear-light values to prevent double-gamma washout.
    textureStore(out_scope_tex, vec2<i32>(i32(x), i32(y)), vec4<f32>(srgb_to_linear(clamp(col, vec3<f32>(0.0), vec3<f32>(1.0))), 1.0));
}
