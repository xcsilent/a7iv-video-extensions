//! Bit-exact Sony ILCE-7M4 RDC6 / RAW16 decoder & CinemaDNG 1.4 writer.
//!
//! Produces uncompressed 16-bit RGGB CFA DNG 1.4 frames (DaVinci Resolve / ACR /
//! Premiere / Lightroom ready) with fixed 4096-byte sector-aligned TIFF/EXIF headers
//! so virtual filesystems (`srawfs`) can report exact `st_size` in O(1).

use crate::sraw::{
    ClipP1Meta, SrawMetadata, P1_FLAG_EV_VALID, P1_FLAG_FNUM_VALID, P1_FLAG_FOCAL_VALID,
    P1_FLAG_ISO_VALID, P1_FLAG_PRESENT, P1_FLAG_SHUTTER_VALID, P1_FLAG_WB_VALID,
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

/// Decode a single SRAW v3 frame payload (`RDC6` or `RAW16`) directly into a complete
/// CinemaDNG 1.4 byte buffer (`FIXED_DNG_HEADER_BYTES + active_w * active_h * 2`).
pub fn decode_frame_to_dng(
    meta: &SrawMetadata,
    frame_idx: usize,
    frame_hdr: &[u8],
    payload: &[u8],
    threads: usize,
) -> Result<Vec<u8>, String> {
    let w = meta.width as usize;
    let h = meta.height as usize;
    let aw = ((meta.active_w as usize).min(w) & !1).max(2);
    let ah = ((meta.active_h as usize).min(h) & !1).max(2);
    let pixel_bytes = aw
        .checked_mul(ah)
        .and_then(|v| v.checked_mul(2))
        .ok_or_else(|| "DNG pixel buffer size overflow".to_string())?;
    let total_bytes = FIXED_DNG_HEADER_BYTES + pixel_bytes;

    let mut out = vec![0u8; total_bytes];
    let p1 = parse_frame_p1(frame_hdr, &meta.clip_lens_model, meta.clip_p1.as_ref());
    write_dng_header(&mut out[..FIXED_DNG_HEADER_BYTES], meta, frame_idx, aw as u32, ah as u32, p1.as_ref())?;

    let pix_dst = &mut out[FIXED_DNG_HEADER_BYTES..];
    if meta.is_raw16() {
        decode_raw16_into(payload, w, h, aw, ah, pix_dst, threads)?;
    } else {
        decode_rdc6_into(payload, w, h, aw, ah, pix_dst, threads)?;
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

fn decode_rdc6_strip(
    payload: &[u8],
    cols_tile: usize,
    aw: usize,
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

    for local_rh in 0..rh_count {
        let rh = rh_start + local_rh;
        let tile_row_off = rh * cols_tile * 128;
        let out_row0 = local_rh * 2 * row_bytes;
        let out_row1 = out_row0 + row_bytes;

        for ct in 0..cols_tile {
            let x_base = ct * 64;
            if x_base >= aw {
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

            let pairs = ((aw - x_base) / 2).min(32);
            for k in 0..pairs {
                let c_off = (x_base + k * 2) * 2;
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

fn decode_rdc6_into(
    payload: &[u8],
    w: usize,
    h: usize,
    aw: usize,
    ah: usize,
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
    let active_rh = ah / 2;
    let lut = inv_compand_lut();
    let workers = threads.clamp(1, 16).min(active_rh.max(1));

    if workers <= 1 || active_rh < 32 {
        decode_rdc6_strip(payload, cols_tile, aw, 0, active_rh, dst_bytes, lut);
        return Ok(());
    }

    let rh_per_chunk = (active_rh + workers - 1) / workers;
    let strip_bytes = rh_per_chunk * 2 * aw * 2;
    std::thread::scope(|s| {
        for (idx, chunk) in dst_bytes.chunks_mut(strip_bytes).enumerate() {
            let rh_start = idx * rh_per_chunk;
            let rh_count = (active_rh - rh_start).min(rh_per_chunk);
            s.spawn(move || {
                decode_rdc6_strip(payload, cols_tile, aw, rh_start, rh_count, chunk, lut);
            });
        }
    });
    Ok(())
}

fn decode_raw16_strip(
    payload: &[u8],
    w: usize,
    aw: usize,
    rh_start: usize,
    rh_count: usize,
    dst_bytes: &mut [u8],
) {
    let src_pair_row_bytes = w * 4; // 2 rows * w pixels * 2 bytes
    let dst_row_bytes = aw * 2;
    let col_pairs = aw / 2;

    for local_rh in 0..rh_count {
        let rh = rh_start + local_rh;
        let src_base = rh * src_pair_row_bytes;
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

fn decode_raw16_into(
    payload: &[u8],
    w: usize,
    h: usize,
    aw: usize,
    ah: usize,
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
    let active_rh = ah / 2;
    let workers = threads.clamp(1, 16).min(active_rh.max(1));
    if workers <= 1 || active_rh < 32 {
        decode_raw16_strip(payload, w, aw, 0, active_rh, dst_bytes);
        return Ok(());
    }
    let rh_per_chunk = (active_rh + workers - 1) / workers;
    let strip_bytes = rh_per_chunk * 2 * aw * 2;
    std::thread::scope(|s| {
        for (idx, chunk) in dst_bytes.chunks_mut(strip_bytes).enumerate() {
            let rh_start = idx * rh_per_chunk;
            let rh_count = (active_rh - rh_start).min(rh_per_chunk);
            s.spawn(move || {
                decode_raw16_strip(payload, w, aw, rh_start, rh_count, chunk);
            });
        }
    });
    Ok(())
}

// ---------------------------------------------------------------------------
// SMPTE 12M / ST 12-3 Timecode & CinemaDNG 1.4 TIFF/IFD Writer
// ---------------------------------------------------------------------------

fn decode_smpte_timecode_bcd(tc_bcd: u32, fps_num: u32, fps_den: u32) -> u64 {
    let mut tb = ((fps_num as f64) / (fps_den.max(1) as f64)).round() as u64;
    tb = tb.max(1);
    if tb >= 100 {
        tb /= 2;
    }
    let ff = ((((tc_bcd >> 4) & 0xF) * 10 + (tc_bcd & 0xF)) as u64).min(tb - 1);
    let ss = ((((tc_bcd >> 12) & 0xF) * 10 + ((tc_bcd >> 8) & 0xF)) as u64).min(59);
    let mm = ((((tc_bcd >> 20) & 0xF) * 10 + ((tc_bcd >> 16) & 0xF)) as u64).min(59);
    let hh = ((((tc_bcd >> 28) & 0xF) * 10 + ((tc_bcd >> 24) & 0xF)) as u64).min(23);
    (hh * 3600 + mm * 60 + ss) * tb + ff
}

fn encode_smpte_timecode_bcd(frame_idx: usize, fps_num: u32, fps_den: u32, start_tc_bcd: u32) -> [u8; 8] {
    let raw_tb = (((fps_num as f64) / (fps_den.max(1) as f64)).round() as u64).max(1);
    let halved = raw_tb >= 100;
    let tb = if halved { raw_tb / 2 } else { raw_tb };
    let base = if start_tc_bcd != 0 {
        decode_smpte_timecode_bcd(start_tc_bcd, fps_num, fps_den)
    } else {
        0
    };
    let step = if halved { frame_idx as u64 / 2 } else { frame_idx as u64 };
    let total = base + step;
    let ff = (total % tb) as u8;
    let total_sec = total / tb;
    let ss = (total_sec % 60) as u8;
    let total_min = total_sec / 60;
    let mm = (total_min % 60) as u8;
    let hh = ((total_min / 60) % 24) as u8;
    [
        ((ff / 10) << 4) | (ff % 10),
        ((ss / 10) << 4) | (ss % 10),
        ((mm / 10) << 4) | (mm % 10),
        ((hh / 10) << 4) | (hh % 10),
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
    frame_idx: usize,
    w: u32,
    h: u32,
    p1: Option<&ClipP1Meta>,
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
    let baseline_exp_x100: i32 = if white_level >= 32768 { 150 } else { 0 };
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
        IfdEntry { tag: 274, typ: 3, cnt: 1, val: 1u16.to_le_bytes().to_vec() },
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
        IfdEntry { tag: 50721, typ: 10, cnt: 9, val: cm1 },
        IfdEntry { tag: 50728, typ: 5, cnt: 3, val: as_shot },
        IfdEntry { tag: 50730, typ: 10, cnt: 1, val: base_exp },
        IfdEntry { tag: 50778, typ: 3, cnt: 1, val: 21u16.to_le_bytes().to_vec() },
    ];
    if !dt_tiff.is_empty() {
        entries.push(IfdEntry { tag: 306, typ: 2, cnt: dt_tiff.len() as u32, val: dt_tiff });
    }
    if has_exif {
        entries.push(IfdEntry { tag: 34665, typ: 4, cnt: 1, val: 0u32.to_le_bytes().to_vec() });
    }
    if meta.fps_num > 0 && meta.fps_den > 0 {
        let tc = encode_smpte_timecode_bcd(frame_idx, meta.fps_num, meta.fps_den, meta.tc_packed);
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
            used_index: true,
            tail_gyro: Vec::new(),
            clip_lens_model: "FE 35mm F1.4 GM".to_string(),
            clip_p1: None,
            gyro_calib: Default::default(),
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
}
