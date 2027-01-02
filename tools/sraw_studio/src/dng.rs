//! Bit-exact Sony ILCE-7M4 RDC6 / RAW16 decoder & CinemaDNG 1.4 writer.
//!
//! Produces uncompressed 16-bit RGGB CFA DNG 1.4 frames (DaVinci Resolve / ACR /
//! Premiere / Lightroom ready) with fixed 4096-byte sector-aligned TIFF/EXIF headers
//! so virtual filesystems (`srawfs`) can report exact `st_size` in O(1).

use crate::sraw::{
    ClipP1Meta, SrawMetadata, P1_FLAG_EV_VALID, P1_FLAG_FNUM_VALID, P1_FLAG_FOCAL_VALID,
    P1_FLAG_ISO_VALID, P1_FLAG_PRESENT, P1_FLAG_SHUTTER_VALID, P1_FLAG_WB_VALID,
    SRAW_FRAME_MAGIC, STLV_SEQ_HW_VFC_SKIP,
};
use std::sync::OnceLock;

/// Sector-aligned fixed CinemaDNG header size (always large enough for IFD0 + EXIF SubIFD + tags).
pub const FIXED_DNG_HEADER_BYTES: usize = 4096;

const SCALE14_X2: [i32; 16] = [
    2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384,
];

const IDX_B: [usize; 31] = [
    4, 15, 14, 13, 12, 23, 22, 21, 20, 31, 30, 29, 28, 39, 38, 37, 36, 47, 46, 45, 44, 55, 54, 53,
    52, 63, 62, 61, 60, 59, 58,
];

const IDX_A: [usize; 26] = [
    11, 10, 9, 8, 19, 18, 17, 16, 27, 26, 25, 24, 35, 34, 33, 32, 43, 42, 41, 40, 51, 50, 49, 48,
    57, 56,
];

const CM1_ILCE7M4: [i32; 9] = [
    17382, -4917, -1473, -4268, 11687, 2176, -971, 2286, 7932,
];

fn inv_compand_lut() -> &'static [u16; 32769] {
    static LUT: OnceLock<Box<[u16; 32769]>> = OnceLock::new();
    LUT.get_or_init(|| {
        let mut arr = Box::new([0u16; 32769]);
        for i in 0..=32768usize {
            let x = (i as f32) * 0.5;
            let y = if x < 4096.0 {
                x * 0.25
            } else if x < 6144.0 {
                1024.0 + (x - 4096.0) * 0.5
            } else if x < 8192.0 {
                2048.0 + (x - 6144.0)
            } else if x < 10240.0 {
                4096.0 + (x - 8192.0) * 2.0
            } else if x < 12288.0 {
                8192.0 + (x - 10240.0) * 4.0
            } else if x < 14336.0 {
                16384.0 + (x - 12288.0) * 8.0
            } else {
                32768.0 + (x - 14336.0) * 16.0
            };
            arr[i] = y.round_ties_even().clamp(0.0, 65535.0) as u16;
        }
        arr
    })
}

/// Exact byte size of every virtual CinemaDNG 1.4 frame for this clip.
pub fn dng_frame_file_size(meta: &SrawMetadata) -> u64 {
    let aw = (meta.active_w & !1).max(2) as u64;
    let ah = (meta.active_h & !1).max(2) as u64;
    FIXED_DNG_HEADER_BYTES as u64 + aw * ah * 2
}

/// Unpack per-frame P1 EXIF metadata from the second half (`+32..64`) of a 64-byte `FRM3` header.
pub fn parse_frame_p1(frame_hdr: &[u8], clip_lens: &str, fallback: Option<&ClipP1Meta>) -> Option<ClipP1Meta> {
    if frame_hdr.len() < 64 {
        return fallback.cloned();
    }
    let p = &frame_hdr[32..64];
    let flags = u32::from_le_bytes([p[24], p[25], p[26], p[27]]);
    if (flags & P1_FLAG_PRESENT) == 0 {
        return fallback.cloned();
    }
    Some(ClipP1Meta {
        flags,
        iso: u32::from_le_bytes([p[0], p[1], p[2], p[3]]),
        shutter_num: u32::from_le_bytes([p[4], p[5], p[6], p[7]]),
        shutter_den: u32::from_le_bytes([p[8], p[9], p[10], p[11]]),
        fnumber_x100: u16::from_le_bytes([p[12], p[13]]),
        focal_mm_x10: u16::from_le_bytes([p[14], p[15]]),
        ev_x100: i16::from_le_bytes([p[16], p[17]]),
        wb_kelvin: u16::from_le_bytes([p[18], p[19]]) as u32,
        wb_ab: p[20] as i8,
        wb_gm: p[21] as i8,
        wb_mode: p[22],
        exp_mode: p[23],
        lens_model: clip_lens.to_string(),
    })
}

/// Even-aligned `(crop_x, crop_y)` active origin inside CP Port-7 padded RDC/RAW16 canvas
/// (matches `tools/raw_rec/host/decode_sraw.py::_MODE_CROP_ORIGIN` and preserves RGGB Bayer phase).
pub fn mode_crop_origin(mode_key: u32, width: usize, height: usize, aw: usize, ah: usize) -> (usize, usize) {
    let (raw_cx, raw_cy) = match mode_key {
        0x5002 => (6usize, 4usize),
        0x5220 => (6, 16),
        0x0821 | 0x0823 | 0x0822 | 0x0882 | 0x0820 | 0x0880 | 0x08C0 => (12, 8),
        _ => (0, 0),
    };
    let cx = raw_cx & !1;
    let cy = raw_cy & !1;
    let eff_cx = if cx + aw <= width { cx } else { 0 };
    let eff_cy = if cy + ah <= height { cy } else { 0 };
    (eff_cx, eff_cy)
}

/// Decouple DNG `BaselineExposure` (x100 EV) from `WhiteLevel` thresholds:
/// BIONZ XR 16-bit inverse-companded RDC6 (`raw_fmt == 6`) and 16-bit linear RAW16 (`bit_depth >= 16`)
/// are referenced +1.50 EV below 14-bit ARW scaling; 14-bit native streams use 0.00 EV.
pub fn default_baseline_exposure_x100(meta: &SrawMetadata) -> i32 {
    if meta.raw_fmt == 6 || meta.bit_depth >= 16 || meta.is_raw16() {
        150
    } else {
        0
    }
}

/// Decode a single SRAW v3 frame payload (`RDC6` or `RAW16`) directly into a complete
/// CinemaDNG 1.4 byte buffer (`FIXED_DNG_HEADER_BYTES + active_w * active_h * 2`).
/// Preserves raw `<black_level` pixels (never clamps) and applies even-aligned mode `crop_origin`.
pub fn decode_frame_to_dng(
    meta: &SrawMetadata,
    frame_idx: usize,
    frame_hdr: &[u8],
    payload: &[u8],
    threads: usize,
) -> Result<Vec<u8>, String> {
    decode_frame_to_dng_ex(meta, frame_idx, frame_hdr, payload, threads, 1, None)
}

/// Extended CinemaDNG 1.4 decoder supporting EXIF Orientation (Tag 274) and `seq_mode == 1`
/// drop-frame timecode stepping via `FRM3+4 (seq)` relative to optional `seq_base`.
pub fn decode_frame_to_dng_ex(
    meta: &SrawMetadata,
    frame_idx: usize,
    frame_hdr: &[u8],
    payload: &[u8],
    threads: usize,
    orientation: u16,
    seq_base: Option<u32>,
) -> Result<Vec<u8>, String> {
    let w = meta.width as usize;
    let h = meta.height as usize;
    let aw = ((meta.active_w as usize).min(w) & !1).max(2);
    let ah = ((meta.active_h as usize).min(h) & !1).max(2);
    let (crop_x, crop_y) = mode_crop_origin(meta.mode_key, w, h, aw, ah);
    let pixel_bytes = aw
        .checked_mul(ah)
        .and_then(|v| v.checked_mul(2))
        .ok_or_else(|| "DNG pixel buffer size overflow".to_string())?;
    let total_bytes = FIXED_DNG_HEADER_BYTES + pixel_bytes;

    // When STLV seq_mode == 1 (HW_VFC_SKIP), use true FRM3+4 seq delta so dropped frames skip timecode
    let tc_frame_step = if meta.stlv.seq_mode == STLV_SEQ_HW_VFC_SKIP
        && frame_hdr.len() >= 8
        && u32::from_le_bytes([frame_hdr[0], frame_hdr[1], frame_hdr[2], frame_hdr[3]]) == SRAW_FRAME_MAGIC
    {
        let seq = u32::from_le_bytes([frame_hdr[4], frame_hdr[5], frame_hdr[6], frame_hdr[7]]);
        seq.saturating_sub(seq_base.unwrap_or(0)) as usize
    } else {
        frame_idx
    };

    let mut out = vec![0u8; total_bytes];
    let p1 = parse_frame_p1(frame_hdr, &meta.clip_lens_model, meta.clip_p1.as_ref());
    let eff_orient = if (1..=8).contains(&orientation) { orientation } else { 1 };
    write_dng_header(
        &mut out[..FIXED_DNG_HEADER_BYTES],
        meta,
        tc_frame_step,
        aw as u32,
        ah as u32,
        p1.as_ref(),
        eff_orient,
    )?;

    let pix_dst = &mut out[FIXED_DNG_HEADER_BYTES..];
    if meta.is_raw16() {
        decode_raw16_into(payload, w, h, aw, ah, crop_x, crop_y, pix_dst, threads)?;
    } else {
        decode_rdc6_into(payload, w, h, aw, ah, crop_x, crop_y, pix_dst, threads)?;
    }
    Ok(out)
}

#[inline]
fn decode_rdc6_half(half: &[u8; 64], lut: &[u16; 32769], a_out: &mut [u16; 32], b_out: &mut [u16; 32]) {
    let w0 = u64::from_le_bytes([
        half[0], half[1], half[2], half[3], half[4], half[5], half[6], half[7],
    ]);

    // Ch B (Green, 8-bit delta)
    let b_step = ((w0 >> 59) & 0xF) as usize;
    let b_b14_x2 = (((w0 >> 45) & 0x3FFF) << 1) as i32;
    let b_imin = ((w0 >> 40) & 31) as usize;
    let b_scale = SCALE14_X2[b_step];
    let mut vb = [0u8; 32];
    for i in 0..31 {
        vb[i] = half[IDX_B[i]];
    }
    for k in 0..32 {
        let src = if k < b_imin {
            k
        } else if k == b_imin {
            31
        } else {
            k - 1
        };
        let x2 = (b_b14_x2 + (vb[src] as i32) * b_scale).min(32768) as usize;
        b_out[k] = lut[x2];
    }

    // Ch A (Red/Blue, 7-bit delta)
    let a_step = ((w0 >> 28) & 0xF) as usize;
    let a_b14_x2 = (((w0 >> 14) & 0x3FFF) << 1) as i32;
    let a_imin = ((w0 >> 9) & 31) as usize;
    let a_scale = SCALE14_X2[a_step];
    let mut buf29 = [0u8; 29];
    buf29[0] = half[1] & 1;
    buf29[1] = half[0];
    for i in 0..26 {
        buf29[2 + i] = half[IDX_A[i]];
    }
    let mut va = [0u8; 32];
    for grp in 0..4 {
        let g = &buf29[grp * 7..grp * 7 + 8];
        let base = grp * 8;
        va[base] = ((g[0] << 6) | (g[1] >> 2)) & 0x7F;
        va[base + 1] = ((g[1] << 5) | (g[2] >> 3)) & 0x7F;
        va[base + 2] = ((g[2] << 4) | (g[3] >> 4)) & 0x7F;
        va[base + 3] = ((g[3] << 3) | (g[4] >> 5)) & 0x7F;
        va[base + 4] = ((g[4] << 2) | (g[5] >> 6)) & 0x7F;
        va[base + 5] = ((g[5] << 1) | (g[6] >> 7)) & 0x7F;
        va[base + 6] = g[6] & 0x7F;
        va[base + 7] = (g[7] >> 1) & 0x7F;
    }
    va[31] = 0;
    for k in 0..32 {
        let src = if k < a_imin {
            k
        } else if k == a_imin {
            31
        } else {
            k - 1
        };
        let x2 = (a_b14_x2 + (va[src] as i32) * a_scale).min(32768) as usize;
        a_out[k] = lut[x2];
    }
}

#[allow(clippy::too_many_arguments)]
fn decode_rdc6_strip(
    payload: &[u8],
    cols_tile: usize,
    aw: usize,
    crop_x: usize,
    crop_y_rh: usize,
    rh_start: usize,
    rh_count: usize,
    dst_bytes: &mut [u8],
    lut: &[u16; 32769],
) {
    let row_bytes = aw * 2;
    let mut half0 = [0u8; 64];
    let mut half1 = [0u8; 64];
    let mut a0 = [0u16; 32];
    let mut b0 = [0u16; 32];
    let mut a1 = [0u16; 32];
    let mut b1 = [0u16; 32];
    let x_end = crop_x + aw;
    let first_ct = crop_x / 64;

    for local_rh in 0..rh_count {
        let rh = crop_y_rh + rh_start + local_rh;
        let tile_row_off = rh * cols_tile * 128;
        let out_row0 = local_rh * 2 * row_bytes;
        let out_row1 = out_row0 + row_bytes;

        for ct in first_ct..cols_tile {
            let x_base = ct * 64;
            if x_base >= x_end {
                break;
            }
            let t_off = tile_row_off + ct * 128;
            for g in 0..8 {
                let s = t_off + g * 16;
                half0[g * 8..g * 8 + 8].copy_from_slice(&payload[s..s + 8]);
                half1[g * 8..g * 8 + 8].copy_from_slice(&payload[s + 8..s + 16]);
            }
            decode_rdc6_half(&half0, lut, &mut a0, &mut b0);
            decode_rdc6_half(&half1, lut, &mut a1, &mut b1);

            let k_start = crop_x.saturating_sub(x_base) / 2;
            let k_end = ((x_end - x_base) / 2).min(32);
            for k in k_start..k_end {
                let dst_x = x_base + k * 2 - crop_x;
                let c_off = dst_x * 2;
                let r0 = out_row0 + c_off;
                let r1 = out_row1 + c_off;
                dst_bytes[r0..r0 + 2].copy_from_slice(&a0[k].to_le_bytes());
                dst_bytes[r0 + 2..r0 + 4].copy_from_slice(&b0[k].to_le_bytes());
                dst_bytes[r1..r1 + 2].copy_from_slice(&b1[k].to_le_bytes());
                dst_bytes[r1 + 2..r1 + 4].copy_from_slice(&a1[k].to_le_bytes());
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn decode_rdc6_into(
    payload: &[u8],
    w: usize,
    h: usize,
    aw: usize,
    ah: usize,
    crop_x: usize,
    crop_y: usize,
    dst_bytes: &mut [u8],
    threads: usize,
) -> Result<(), String> {
    if w % 64 != 0 || h % 2 != 0 {
        return Err(format!("RDC6 geometry must have W%64==0 and H%2==0, got {}x{}", w, h));
    }
    let expected = w * h;
    if payload.len() < expected {
        return Err(format!("RDC6 payload too small: {} < {}", payload.len(), expected));
    }
    let cols_tile = w / 64;
    let crop_y_rh = crop_y / 2;
    let active_rh = ah / 2;
    let lut = inv_compand_lut();
    let workers = threads.clamp(1, 16).min(active_rh.max(1));

    if workers <= 1 || active_rh < 32 {
        decode_rdc6_strip(payload, cols_tile, aw, crop_x, crop_y_rh, 0, active_rh, dst_bytes, lut);
        return Ok(());
    }

    let rh_per_chunk = (active_rh + workers - 1) / workers;
    let strip_bytes = rh_per_chunk * 2 * aw * 2;
    std::thread::scope(|s| {
        for (idx, chunk) in dst_bytes.chunks_mut(strip_bytes).enumerate() {
            let rh_start = idx * rh_per_chunk;
            let rh_count = (active_rh - rh_start).min(rh_per_chunk);
            s.spawn(move || {
                decode_rdc6_strip(payload, cols_tile, aw, crop_x, crop_y_rh, rh_start, rh_count, chunk, lut);
            });
        }
    });
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn decode_raw16_strip(
    payload: &[u8],
    w: usize,
    aw: usize,
    crop_x_pair: usize,
    crop_y_rh: usize,
    rh_start: usize,
    rh_count: usize,
    dst_bytes: &mut [u8],
) {
    let src_pair_row_bytes = w * 4; // 2 rows * w pixels * 2 bytes
    let dst_row_bytes = aw * 2;
    let col_pairs = aw / 2;

    for local_rh in 0..rh_count {
        let rh = crop_y_rh + rh_start + local_rh;
        let src_base = rh * src_pair_row_bytes + crop_x_pair * 8;
        let out_row0 = local_rh * 2 * dst_row_bytes;
        let out_row1 = out_row0 + dst_row_bytes;
        for c in 0..col_pairs {
            let s = src_base + c * 8;
            let d = c * 4;
            dst_bytes[out_row0 + d..out_row0 + d + 4].copy_from_slice(&payload[s..s + 4]);
            dst_bytes[out_row1 + d..out_row1 + d + 4].copy_from_slice(&payload[s + 4..s + 8]);
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn decode_raw16_into(
    payload: &[u8],
    w: usize,
    h: usize,
    aw: usize,
    ah: usize,
    crop_x: usize,
    crop_y: usize,
    dst_bytes: &mut [u8],
    threads: usize,
) -> Result<(), String> {
    if w % 2 != 0 || h % 2 != 0 {
        return Err(format!("RAW16 geometry must be even, got {}x{}", w, h));
    }
    let expected = w * h * 2;
    if payload.len() < expected {
        return Err(format!("RAW16 payload too small: {} < {}", payload.len(), expected));
    }
    let crop_x_pair = crop_x / 2;
    let crop_y_rh = crop_y / 2;
    let active_rh = ah / 2;
    let workers = threads.clamp(1, 16).min(active_rh.max(1));
    if workers <= 1 || active_rh < 32 {
        decode_raw16_strip(payload, w, aw, crop_x_pair, crop_y_rh, 0, active_rh, dst_bytes);
        return Ok(());
    }
    let rh_per_chunk = (active_rh + workers - 1) / workers;
    let strip_bytes = rh_per_chunk * 2 * aw * 2;
    std::thread::scope(|s| {
        for (idx, chunk) in dst_bytes.chunks_mut(strip_bytes).enumerate() {
            let rh_start = idx * rh_per_chunk;
            let rh_count = (active_rh - rh_start).min(rh_per_chunk);
            s.spawn(move || {
                decode_raw16_strip(payload, w, aw, crop_x_pair, crop_y_rh, rh_start, rh_count, chunk);
            });
        }
    });
    Ok(())
}

// ---------------------------------------------------------------------------
// SMPTE 12M / ST 12-3 Timecode (NDF + Drop-Frame) & CinemaDNG 1.4 TIFF/IFD Writer
// ---------------------------------------------------------------------------

fn decode_bcd_u8(b: u8) -> u64 {
    let hi = ((b >> 4) & 0xF).min(9) as u64;
    let lo = (b & 0xF).min(9) as u64;
    hi * 10 + lo
}

/// Decode BCD-packed SMPTE timecode `HH:MM:SS:FF` into `(hh, mm, ss, ff, df_flag)`.
/// - For `tb <= 30` (24p/25p/29.97p/30p): `ff` tens are `0..2`, so bit 6 (`0x40`) is SMPTE 12M DF flag.
/// - For `tb > 30` (50p/59.94p/60p): `ff` tens `4..5` occupy bit 6, so `ff` uses `& 0x7F` and bit 7 (`0x80`) carries DF flag.
fn decode_smpte_timecode_parts(tc_bcd: u32, tb: u64) -> (u64, u64, u64, u64, bool) {
    let ff_raw = (tc_bcd & 0xFF) as u8;
    let (df_flag, ff_bcd) = if tb > 30 {
        ((ff_raw & 0x80) != 0, ff_raw & 0x7F)
    } else {
        ((ff_raw & 0x40) != 0, ff_raw & 0x3F)
    };
    let ff = decode_bcd_u8(ff_bcd).min(tb.saturating_sub(1));
    let ss = decode_bcd_u8(((tc_bcd >> 8) & 0xFF) as u8).min(59);
    let mm = decode_bcd_u8(((tc_bcd >> 16) & 0xFF) as u8).min(59);
    let hh = decode_bcd_u8(((tc_bcd >> 24) & 0xFF) as u8).min(23);
    (hh, mm, ss, ff, df_flag)
}

#[allow(dead_code)]
fn decode_smpte_timecode_bcd(tc_bcd: u32, fps_num: u32, fps_den: u32) -> u64 {
    let mut tb = ((fps_num as f64) / (fps_den.max(1) as f64)).round() as u64;
    tb = tb.max(1);
    if tb >= 100 {
        tb /= 2;
    }
    let (hh, mm, ss, ff, df) = decode_smpte_timecode_parts(tc_bcd, tb);
    if df && (tb == 30 || tb == 60) {
        let drop_cnt: u64 = if tb == 60 { 4 } else { 2 };
        let fpm_ten = 10 * 60 * tb - 9 * drop_cnt;
        let fpm_one = 60 * tb - drop_cnt;
        let total_mins = hh * 60 + mm;
        (total_mins / 10) * fpm_ten
            + (total_mins % 10) * fpm_one
            + ss * tb
            + ff
            - if (total_mins % 10) != 0 && ss == 0 && ff >= drop_cnt {
                drop_cnt
            } else {
                0
            }
    } else {
        (hh * 3600 + mm * 60 + ss) * tb + ff
    }
}

pub fn encode_smpte_timecode_bcd(
    frame_step: usize,
    fps_num: u32,
    fps_den: u32,
    start_tc_bcd: u32,
) -> [u8; 8] {
    encode_smpte_timecode_bcd_ex(frame_step, fps_num, fps_den, start_tc_bcd, None)
}

pub fn encode_smpte_timecode_bcd_ex(
    frame_step: usize,
    fps_num: u32,
    fps_den: u32,
    start_tc_bcd: u32,
    force_df: Option<bool>,
) -> [u8; 8] {
    let raw_tb = (((fps_num as f64) / (fps_den.max(1) as f64)).round() as u64).max(1);
    let halved = raw_tb >= 100;
    let tb = if halved { (raw_tb / 2).max(1) } else { raw_tb };
    let (hh, mm, ss, ff, hdr_df) = decode_smpte_timecode_parts(start_tc_bcd, tb);
    let df_enabled = force_df.unwrap_or(hdr_df) && (tb == 30 || tb == 60);
    let step = if halved { frame_step as u64 / 2 } else { frame_step as u64 };

    let (nhh, nmm, nss, nff) = if df_enabled {
        let drop_cnt: u64 = if tb == 60 { 4 } else { 2 };
        let fpm_ten = 10 * 60 * tb - 9 * drop_cnt;
        let fpm_one = 60 * tb - drop_cnt;
        let frames_per_day = 24 * 6 * fpm_ten;
        let total_mins = hh * 60 + mm;
        let cur_df = (total_mins / 10) * fpm_ten
            + (total_mins % 10) * fpm_one
            + ss * tb
            + ff
            - if (total_mins % 10) != 0 && ss == 0 && ff >= drop_cnt {
                drop_cnt
            } else {
                0
            };
        let mut rem = (cur_df + step) % frames_per_day;
        let ten_blocks = rem / fpm_ten;
        rem %= fpm_ten;
        let (sub_min, sub_rem) = if rem < 60 * tb {
            (0, rem)
        } else {
            let after_min0 = rem - 60 * tb;
            let m = 1 + after_min0 / fpm_one;
            let r = after_min0 % fpm_one + drop_cnt;
            (m, r)
        };
        let mins = ten_blocks * 10 + sub_min;
        ((mins / 60) as u8, (mins % 60) as u8, (sub_rem / tb) as u8, (sub_rem % tb) as u8)
    } else {
        let total = (((hh * 60 + mm) * 60 + ss) * tb + ff + step) % (24 * 3600 * tb);
        let nff = (total % tb) as u8;
        let total_sec = total / tb;
        let nss = (total_sec % 60) as u8;
        let total_min = total_sec / 60;
        let nmm = (total_min % 60) as u8;
        let nhh = ((total_min / 60) % 24) as u8;
        (nhh, nmm, nss, nff)
    };

    // Encode byte 0 per SMPTE 12M / ST 12-3:
    // - 29.97p DF (tb==30): BCD(0..29) | 0x40 (DF bit)
    // - 59.94p DF (tb==60): SMPTE ST 12-3 frame-pair BCD(nff/2 in 0..29) | 0x40 (DF bit) | ((nff&1)<<7)
    //   so bit 6 never collides with tens digit 4/5!
    let ff_byte = if df_enabled && tb == 60 {
        let pair_ff = nff / 2;
        let odd_bit = (nff & 1) << 7;
        (((pair_ff / 10) << 4) | (pair_ff % 10)) | 0x40u8 | odd_bit
    } else if df_enabled {
        (((nff / 10) << 4) | (nff % 10)) | 0x40u8
    } else {
        ((nff / 10) << 4) | (nff % 10)
    };
    [
        ff_byte,
        ((nss / 10) << 4) | (nss % 10),
        ((nmm / 10) << 4) | (nmm % 10),
        ((nhh / 10) << 4) | (nhh % 10),
        0,
        0,
        0,
        0,
    ]
}

struct IfdEntry {
    tag: u16,
    typ: u16,
    cnt: u32,
    val: Vec<u8>,
}

fn pack_ifd(entries: &[IfdEntry], base_off: u32) -> (Vec<u8>, Vec<u8>, Vec<(u16, usize)>) {
    let extra_off = base_off + 2 + (entries.len() as u32) * 12 + 4;
    let mut ifd = Vec::with_capacity(2 + entries.len() * 12 + 4);
    ifd.extend_from_slice(&(entries.len() as u16).to_le_bytes());
    let mut extra = Vec::new();
    let mut pos = Vec::with_capacity(entries.len());

    for e in entries {
        pos.push((e.tag, ifd.len()));
        if e.val.len() <= 4 {
            ifd.extend_from_slice(&e.tag.to_le_bytes());
            ifd.extend_from_slice(&e.typ.to_le_bytes());
            ifd.extend_from_slice(&e.cnt.to_le_bytes());
            let mut inline = [0u8; 4];
            inline[..e.val.len()].copy_from_slice(&e.val);
            ifd.extend_from_slice(&inline);
        } else {
            if (extra.len() & 1) != 0 {
                extra.push(0);
            }
            let off = extra_off + extra.len() as u32;
            extra.extend_from_slice(&e.val);
            ifd.extend_from_slice(&e.tag.to_le_bytes());
            ifd.extend_from_slice(&e.typ.to_le_bytes());
            ifd.extend_from_slice(&e.cnt.to_le_bytes());
            ifd.extend_from_slice(&off.to_le_bytes());
        }
    }
    ifd.extend_from_slice(&0u32.to_le_bytes());
    (ifd, extra, pos)
}

fn write_dng_header(
    hdr_slot: &mut [u8],
    meta: &SrawMetadata,
    tc_frame_step: usize,
    w: u32,
    h: u32,
    p1: Option<&ClipP1Meta>,
    orientation: u16,
) -> Result<(), String> {
    let dt_tiff: Vec<u8> = if !meta.datetime_str.is_empty() {
        let s = meta.datetime_str.as_str();
        let prefix = s.get(..10).unwrap_or(s).replace('-', ":");
        let suffix = s.get(10..19.min(s.len())).unwrap_or("");
        let mut b = format!("{}{}", prefix, suffix).into_bytes();
        b.push(0);
        b
    } else {
        Vec::new()
    };

    let mut exif_entries: Vec<IfdEntry> = Vec::new();
    if let Some(p1) = p1 {
        if (p1.flags & P1_FLAG_SHUTTER_VALID) != 0 && p1.shutter_num > 0 && p1.shutter_den > 0 {
            let mut v = Vec::with_capacity(8);
            v.extend_from_slice(&p1.shutter_num.to_le_bytes());
            v.extend_from_slice(&p1.shutter_den.to_le_bytes());
            exif_entries.push(IfdEntry { tag: 33434, typ: 5, cnt: 1, val: v });
        }
        if (p1.flags & P1_FLAG_FNUM_VALID) != 0 && p1.fnumber_x100 > 0 {
            let mut v = Vec::with_capacity(8);
            v.extend_from_slice(&(p1.fnumber_x100 as u32).to_le_bytes());
            v.extend_from_slice(&100u32.to_le_bytes());
            exif_entries.push(IfdEntry { tag: 33437, typ: 5, cnt: 1, val: v });
        }
        if (p1.flags & P1_FLAG_ISO_VALID) != 0 && p1.iso > 0 {
            let iso16 = p1.iso.min(65535) as u16;
            exif_entries.push(IfdEntry { tag: 34855, typ: 3, cnt: 1, val: iso16.to_le_bytes().to_vec() });
            exif_entries.push(IfdEntry { tag: 34864, typ: 3, cnt: 1, val: 2u16.to_le_bytes().to_vec() });
            exif_entries.push(IfdEntry { tag: 34867, typ: 4, cnt: 1, val: p1.iso.to_le_bytes().to_vec() });
        }
        if (p1.flags & P1_FLAG_EV_VALID) != 0 {
            let mut v = Vec::with_capacity(8);
            v.extend_from_slice(&(p1.ev_x100 as i32).to_le_bytes());
            v.extend_from_slice(&100i32.to_le_bytes());
            exif_entries.push(IfdEntry { tag: 37380, typ: 10, cnt: 1, val: v });
        }
        if (p1.flags & P1_FLAG_FOCAL_VALID) != 0 && p1.focal_mm_x10 > 0 {
            let mut v = Vec::with_capacity(8);
            v.extend_from_slice(&(p1.focal_mm_x10 as u32).to_le_bytes());
            v.extend_from_slice(&10u32.to_le_bytes());
            exif_entries.push(IfdEntry { tag: 37386, typ: 5, cnt: 1, val: v });
        }
        if (p1.flags & P1_FLAG_WB_VALID) != 0 {
            let wbv: u16 = if p1.wb_mode == 0 { 0 } else { 1 };
            exif_entries.push(IfdEntry { tag: 41987, typ: 3, cnt: 1, val: wbv.to_le_bytes().to_vec() });
        }
        if !p1.lens_model.is_empty() {
            let mut lb = p1.lens_model.as_bytes().to_vec();
            lb.push(0);
            exif_entries.push(IfdEntry { tag: 42036, typ: 2, cnt: lb.len() as u32, val: lb });
        }
    }
    if !dt_tiff.is_empty() {
        exif_entries.push(IfdEntry { tag: 36867, typ: 2, cnt: dt_tiff.len() as u32, val: dt_tiff.clone() });
        exif_entries.push(IfdEntry { tag: 36868, typ: 2, cnt: dt_tiff.len() as u32, val: dt_tiff.clone() });
    }
    let has_exif = !exif_entries.is_empty();
    if has_exif {
        exif_entries.push(IfdEntry { tag: 36864, typ: 7, cnt: 4, val: b"0231".to_vec() });
        exif_entries.sort_by_key(|e| e.tag);
    }

    let white_level = meta.white_level;
    let baseline_exp_x100: i32 = default_baseline_exposure_x100(meta);
    let mut cm1 = Vec::with_capacity(72);
    for &v in &CM1_ILCE7M4 {
        cm1.extend_from_slice(&v.to_le_bytes());
        cm1.extend_from_slice(&10000i32.to_le_bytes());
    }
    let mut as_shot = Vec::with_capacity(24);
    for _ in 0..3 {
        as_shot.extend_from_slice(&10000u32.to_le_bytes());
        as_shot.extend_from_slice(&10000u32.to_le_bytes());
    }
    let mut base_exp = Vec::with_capacity(8);
    base_exp.extend_from_slice(&baseline_exp_x100.to_le_bytes());
    base_exp.extend_from_slice(&100i32.to_le_bytes());

    let mut default_crop_origin = Vec::with_capacity(8);
    default_crop_origin.extend_from_slice(&0u32.to_le_bytes());
    default_crop_origin.extend_from_slice(&0u32.to_le_bytes());

    let mut default_crop_size = Vec::with_capacity(8);
    default_crop_size.extend_from_slice(&w.to_le_bytes());
    default_crop_size.extend_from_slice(&h.to_le_bytes());

    let mut active_area = Vec::with_capacity(16);
    active_area.extend_from_slice(&0u32.to_le_bytes()); // top
    active_area.extend_from_slice(&0u32.to_le_bytes()); // left
    active_area.extend_from_slice(&h.to_le_bytes());    // bottom
    active_area.extend_from_slice(&w.to_le_bytes());    // right

    let make_b = b"SONY\0";
    let model_b = b"ILCE-7M4\0";
    let uniq_b = b"Sony ILCE-7M4 RDC-RAW\0";
    let strip_bytes = w.checked_mul(h).and_then(|v| v.checked_mul(2)).ok_or("Strip size overflow")?;

    let mut entries = vec![
        IfdEntry { tag: 254, typ: 4, cnt: 1, val: 0u32.to_le_bytes().to_vec() },
        IfdEntry { tag: 256, typ: 4, cnt: 1, val: w.to_le_bytes().to_vec() },
        IfdEntry { tag: 257, typ: 4, cnt: 1, val: h.to_le_bytes().to_vec() },
        IfdEntry { tag: 258, typ: 3, cnt: 1, val: 16u16.to_le_bytes().to_vec() },
        IfdEntry { tag: 259, typ: 3, cnt: 1, val: 1u16.to_le_bytes().to_vec() },
        IfdEntry { tag: 262, typ: 3, cnt: 1, val: 32803u16.to_le_bytes().to_vec() },
        IfdEntry { tag: 271, typ: 2, cnt: make_b.len() as u32, val: make_b.to_vec() },
        IfdEntry { tag: 272, typ: 2, cnt: model_b.len() as u32, val: model_b.to_vec() },
        IfdEntry { tag: 273, typ: 4, cnt: 1, val: (FIXED_DNG_HEADER_BYTES as u32).to_le_bytes().to_vec() },
        IfdEntry { tag: 274, typ: 3, cnt: 1, val: orientation.to_le_bytes().to_vec() },
        IfdEntry { tag: 277, typ: 3, cnt: 1, val: 1u16.to_le_bytes().to_vec() },
        IfdEntry { tag: 278, typ: 4, cnt: 1, val: h.to_le_bytes().to_vec() },
        IfdEntry { tag: 279, typ: 4, cnt: 1, val: strip_bytes.to_le_bytes().to_vec() },
        IfdEntry { tag: 284, typ: 3, cnt: 1, val: 1u16.to_le_bytes().to_vec() },
        IfdEntry { tag: 33421, typ: 3, cnt: 2, val: [2u8, 0, 2, 0].to_vec() },
        IfdEntry { tag: 33422, typ: 1, cnt: 4, val: vec![0, 1, 1, 2] },
        IfdEntry { tag: 50706, typ: 1, cnt: 4, val: vec![1, 4, 0, 0] },
        IfdEntry { tag: 50707, typ: 1, cnt: 4, val: vec![1, 4, 0, 0] },
        IfdEntry { tag: 50708, typ: 2, cnt: uniq_b.len() as u32, val: uniq_b.to_vec() },
        IfdEntry { tag: 50714, typ: 4, cnt: 1, val: meta.black_level.to_le_bytes().to_vec() },
        IfdEntry { tag: 50717, typ: 4, cnt: 1, val: white_level.to_le_bytes().to_vec() },
        IfdEntry { tag: 50719, typ: 4, cnt: 2, val: default_crop_origin },
        IfdEntry { tag: 50720, typ: 4, cnt: 2, val: default_crop_size },
        IfdEntry { tag: 50721, typ: 10, cnt: 9, val: cm1 },
        IfdEntry { tag: 50728, typ: 5, cnt: 3, val: as_shot },
        IfdEntry { tag: 50730, typ: 10, cnt: 1, val: base_exp },
        IfdEntry { tag: 50778, typ: 3, cnt: 1, val: 21u16.to_le_bytes().to_vec() },
        IfdEntry { tag: 50829, typ: 4, cnt: 4, val: active_area },
    ];
    if !dt_tiff.is_empty() {
        entries.push(IfdEntry { tag: 306, typ: 2, cnt: dt_tiff.len() as u32, val: dt_tiff });
    }
    if has_exif {
        entries.push(IfdEntry { tag: 34665, typ: 4, cnt: 1, val: 0u32.to_le_bytes().to_vec() });
    }
    if meta.fps_num > 0 && meta.fps_den > 0 {
        let tc = encode_smpte_timecode_bcd_ex(
            tc_frame_step,
            meta.fps_num,
            meta.fps_den,
            meta.tc_packed,
            meta.stlv.tcmx_df_flag(),
        );
        entries.push(IfdEntry { tag: 51043, typ: 1, cnt: 8, val: tc.to_vec() });
        let mut fr = Vec::with_capacity(8);
        fr.extend_from_slice(&(meta.fps_num as i32).to_le_bytes());
        fr.extend_from_slice(&(meta.fps_den as i32).to_le_bytes());
        entries.push(IfdEntry { tag: 51044, typ: 10, cnt: 1, val: fr });
    }
    if !meta.reel_name.is_empty() {
        let mut rb = meta.reel_name.as_bytes().to_vec();
        rb.push(0);
        entries.push(IfdEntry { tag: 51081, typ: 2, cnt: rb.len() as u32, val: rb });
    }
    entries.sort_by_key(|e| e.tag);

    let (mut ifd0, mut extra, pos) = pack_ifd(&entries, 8);
    if has_exif {
        while (extra.len() & 3) != 0 {
            extra.push(0);
        }
        let exif_off = 8 + ifd0.len() as u32 + extra.len() as u32;
        if let Some(&(_, p)) = pos.iter().find(|&&(t, _)| t == 34665) {
            ifd0[p + 8..p + 12].copy_from_slice(&exif_off.to_le_bytes());
        }
        let (e_ifd, e_ext, _) = pack_ifd(&exif_entries, exif_off);
        extra.extend_from_slice(&e_ifd);
        extra.extend_from_slice(&e_ext);
    }

    let used = 8 + ifd0.len() + extra.len();
    if used > hdr_slot.len() {
        return Err(format!("DNG header overflow: {} > {}", used, hdr_slot.len()));
    }
    hdr_slot[0..2].copy_from_slice(b"II");
    hdr_slot[2..4].copy_from_slice(&42u16.to_le_bytes());
    hdr_slot[4..8].copy_from_slice(&8u32.to_le_bytes());
    hdr_slot[8..8 + ifd0.len()].copy_from_slice(&ifd0);
    hdr_slot[8 + ifd0.len()..used].copy_from_slice(&extra);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_inv_compand_lut_key_points() {
        let lut = inv_compand_lut();
        assert_eq!(lut[0], 0);
        assert_eq!(lut[8192], 1024); // x = 4096 -> 1024
        assert_eq!(lut[12288], 2048); // x = 6144 -> 2048
        assert_eq!(lut[16384], 4096); // x = 8192 -> 4096
        assert_eq!(lut[20480], 8192); // x = 10240 -> 8192
        assert_eq!(lut[24576], 16384); // x = 12288 -> 16384
        assert_eq!(lut[28672], 32768); // x = 14336 -> 32768
        assert_eq!(lut[32768], 65535); // x = 16384 -> clamped 65535
    }

    #[test]
    fn test_raw16_deinterleave_and_dng_header() {
        let mut meta = SrawMetadata {
            path: std::path::PathBuf::from("C0001.SRAW"),
            version: 3,
            mode_key: 0x5002,
            width: 4,
            height: 2,
            active_w: 4,
            active_h: 2,
            frame_bytes: 16,
            num_frames_hdr: 1,
            raw_fmt: 16,
            fps_num: 60000,
            fps_den: 1001,
            vfc_us: 16683,
            header_size: 4096,
            frame_hdr_size: 64,
            black_level: 512,
            white_level: 65535,
            bit_depth: 16,
            wb_flags: 3,
            sample_adj: 0,
            tc_packed: 0x01020304,
            bext_time_ref: 0,
            audio_sr: 48000,
            audio_ch: 2,
            audio_bits: 16,
            wb_kelvin: 5500,
            reel_name: "C0001".to_string(),
            wav_name: String::new(),
            datetime_str: "2026-12-20 12:00:00".to_string(),
            index_off: 0,
            clip_uid: 0,
            ring_drops: 0,
            used_index: true,
            tail_gyro: Vec::new(),
            clip_lens_model: "FE 35mm F1.4 GM".to_string(),
            clip_p1: None,
            gyro_calib: Default::default(),
            stlv: Default::default(),
        };
        // 2 superpixels: [R0, Gr0, Gb0, B0, R1, Gr1, Gb1, B1]
        let vals: [u16; 8] = [1000, 2000, 3000, 4000, 1100, 2100, 3100, 4100];
        let mut payload = Vec::new();
        for v in vals {
            payload.extend_from_slice(&v.to_le_bytes());
        }
        let dng = decode_frame_to_dng(&meta, 0, &[0u8; 64], &payload, 1).unwrap();
        assert_eq!(dng.len() as u64, dng_frame_file_size(&meta));
        assert_eq!(&dng[0..4], b"II\x2a\x00");
        let pix = &dng[FIXED_DNG_HEADER_BYTES..];
        let got: Vec<u16> = pix.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        // Row 0: R0, Gr0, R1, Gr1; Row 1: Gb0, B0, Gb1, B1
        assert_eq!(got, vec![1000, 2000, 1100, 2100, 3000, 4000, 3100, 4100]);
        meta.active_w = 2;
        let dng_crop = decode_frame_to_dng(&meta, 0, &[0u8; 64], &payload, 1).unwrap();
        let pix_c = &dng_crop[FIXED_DNG_HEADER_BYTES..];
        let got_c: Vec<u16> = pix_c.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(got_c, vec![1000, 2000, 3000, 4000]);
    }

    #[test]
    fn test_smpte_df_hfr_and_seq_mode_and_sub_black_preservation() {
        // 1. 29.97p Drop-Frame: 00:00:59:29 DF + 1 -> 00:01:00:02 DF (bit6 = 0x40 set)
        let tc29 = encode_smpte_timecode_bcd(1, 30000, 1001, 0x0000_5969);
        assert_eq!(&tc29[0..4], &[0x42, 0x00, 0x01, 0x00]);
        // 29.97p 10-minute boundary does NOT drop frames: 00:09:59:29 DF + 1 -> 00:10:00:00 DF
        let tc29_10m = encode_smpte_timecode_bcd(1, 30000, 1001, 0x0009_5969);
        assert_eq!(&tc29_10m[0..4], &[0x40, 0x00, 0x10, 0x00]);

        // 2. 59.94p Drop-Frame: 00:00:59:59 DF (bit7=0x80 -> 0xD9) + 1 -> 00:01:00:04 DF (drops 00..03)
        //    Encoded per SMPTE ST 12-3: pair_ff=4/2=2 -> 0x02 | 0x40 (DF) = 0x42; +2 -> 00:01:00:05 -> 0xC2
        let tc59 = encode_smpte_timecode_bcd(1, 60000, 1001, 0x0000_59D9);
        assert_eq!(&tc59[0..4], &[0x42, 0x00, 0x01, 0x00]);
        let tc59_odd = encode_smpte_timecode_bcd(2, 60000, 1001, 0x0000_59D9);
        assert_eq!(&tc59_odd[0..4], &[0xC2, 0x00, 0x01, 0x00]);

        // 3. >=100p SMPTE ST 12-3 half timebase: 119.88p 120 frames = +1s (00:00:01:00)
        let tc120 = encode_smpte_timecode_bcd(120, 120000, 1001, 0x0100_0000);
        assert_eq!(&tc120[0..4], &[0x00, 0x01, 0x00, 0x01]);
        // Force DF via STLV TCMX flag even if start_tc_bcd lacked DF bit (0x59 = 59 frames intact!)
        let tc59_forced = encode_smpte_timecode_bcd_ex(1, 60000, 1001, 0x0000_5959, Some(true));
        assert_eq!(&tc59_forced[0..4], &[0x42, 0x00, 0x01, 0x00]);
        // 50p NDF frame 45 (0x45 has bit6=1 as BCD tens digit 4) must NOT be misread as DF!
        let tc50_45 = encode_smpte_timecode_bcd(1, 50000, 1000, 0x0100_0145);
        assert_eq!(&tc50_45[0..4], &[0x46, 0x01, 0x00, 0x01]);

        // 4. Verify <512 dark pixels (e.g. 396) are preserved without clamping & seq_mode=1 skips dropped frames
        let mut meta = SrawMetadata {
            path: std::path::PathBuf::from("C0002.SRAW"),
            version: 3,
            mode_key: 0x0B20,
            width: 4,
            height: 2,
            active_w: 4,
            active_h: 2,
            frame_bytes: 16,
            num_frames_hdr: 2,
            raw_fmt: 16,
            fps_num: 30000,
            fps_den: 1001,
            vfc_us: 33367,
            header_size: 4096,
            frame_hdr_size: 64,
            black_level: 512,
            white_level: 65535,
            bit_depth: 16,
            wb_flags: 3,
            sample_adj: 0,
            tc_packed: 0x0000_5969, // 00:00:59:29 DF
            bext_time_ref: 0,
            audio_sr: 48000,
            audio_ch: 2,
            audio_bits: 16,
            wb_kelvin: 5600,
            reel_name: "C0002".to_string(),
            wav_name: String::new(),
            datetime_str: String::new(),
            index_off: 0,
            clip_uid: 0,
            ring_drops: 0,
            used_index: true,
            tail_gyro: Vec::new(),
            clip_lens_model: String::new(),
            clip_p1: None,
            gyro_calib: Default::default(),
            stlv: crate::sraw::StlvInfo {
                status: crate::sraw::StlvStatus::Intact,
                seq_mode: STLV_SEQ_HW_VFC_SKIP,
                ..Default::default()
            },
        };
        let vals: [u16; 8] = [396, 509, 509, 485, 500, 512, 515, 490];
        let mut payload = Vec::new();
        for v in vals {
            payload.extend_from_slice(&v.to_le_bytes());
        }
        let mut fhdr = [0u8; 64];
        fhdr[0..4].copy_from_slice(&SRAW_FRAME_MAGIC.to_le_bytes());
        fhdr[4..8].copy_from_slice(&15u32.to_le_bytes()); // seq=15, base=10 -> step=5 (dropped frames skipped!)
        let dng = decode_frame_to_dng_ex(&meta, 1, &fhdr, &payload, 1, 6, Some(10)).unwrap();
        let pix = &dng[FIXED_DNG_HEADER_BYTES..];
        let got: Vec<u16> = pix.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(got[0], 396); // Never clamped to 512!
        assert_eq!(got[5], 485);

        // Verify crop_origin for 0x5002 (6, 4)
        assert_eq!(mode_crop_origin(0x5002, 3520, 2344, 3504, 2336), (6, 4));
        assert_eq!(mode_crop_origin(0x0880, 7040, 3960, 7008, 3942), (12, 8));
        // Decoupled BaselineExposure: changing white_level to 16383 on RDC6 still yields +150
        meta.raw_fmt = 6;
        meta.white_level = 16383;
        assert_eq!(default_baseline_exposure_x100(&meta), 150);
    }
}
