use parking_lot::{Condvar, Mutex};
use std::collections::{HashMap, VecDeque};
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Duration;

pub const SRAW_FILE_MAGIC: &[u8; 8] = b"A7M4SRAW";
pub const SRAW_FRAME_MAGIC: u32 = 0x334D_5246; // "FRM3" LE
pub const SRAW_INDX_MAGIC: &[u8; 8] = b"A7M4INDX";

// SRAW v3.1 poison-resistant STLV header extension (sector 0: 416..447, sector 1+: 512..4095)
pub const SRAW_STLV_OFFSET: usize = 416;
#[allow(dead_code)]
pub const SRAW_STLV_HDR_BYTES: usize = 32;
pub const SRAW_STLV_DATA_OFFSET: usize = 512;
pub const SRAW_STLV_MAX_PAYLOAD: usize = 4096 - SRAW_STLV_DATA_OFFSET; // 3584 B
pub const SRAW_STLV_MAGIC: &[u8; 4] = b"STLV";
pub const SRAW_STLV_VERSION: u16 = 1;

#[allow(dead_code)]
pub const STLV_STATE_DIRTY: u8 = 0;
#[allow(dead_code)]
pub const STLV_STATE_SEALED: u8 = 1;
#[allow(dead_code)]
pub const STLV_STATE_TRIMMED: u8 = 2;

#[allow(dead_code)]
pub const STLV_SEQ_CONTIGUOUS: u8 = 0;
pub const STLV_SEQ_HW_VFC_SKIP: u8 = 1;

pub const STLV_FLAG_DROP_ON_TRIM: u16 = 1 << 0;

pub const STLV_TAG_TCMX: u32 = 0x0001;
#[allow(dead_code)]
pub const STLV_TAG_SQFR: u32 = 0x0002;
pub const STLV_TAG_GEOM: u32 = 0x0003;
#[allow(dead_code)]
pub const STLV_TAG_CLKA: u32 = 0x0004;
#[allow(dead_code)]
pub const STLV_TAG_HLTH: u32 = 0x0005;

/// Exact base-header slices mutated by legacy v3.0 `trim.rs::patch_sraw_header`.
pub const STLV_BOUND_HDR_RANGES: &[(usize, usize)] = &[
    (40, 48),   // num_frames
    (100, 112), // tc_packed (100..104) + bext_time_ref (104..112)
    (208, 240), // wav_name
    (264, 272), // index_off
    (400, 412), // gyro_slots_total + gyro_samples_total + first_lmb_seq
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum StlvStatus {
    #[default]
    Absent,
    Intact,
    LegacyTrimmed,
    Corrupt,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StlvRecord {
    pub tag: u32,
    pub flags: u16,
    pub data: Vec<u8>,
}

#[allow(dead_code)]
#[derive(Debug, Clone, Default)]
pub struct StlvInfo {
    pub status: StlvStatus,
    pub stlv_ver: u16,
    pub recording_state: u8,
    pub seq_mode: u8,
    pub dropped_count: usize,
    pub records: Vec<StlvRecord>,
    pub warning: Option<String>,
}

impl StlvInfo {
    pub fn find_tag(&self, tag: u32) -> Option<&StlvRecord> {
        self.records.iter().find(|r| r.tag == tag)
    }

    /// Return `df_flag` from `TCMX` (0x0001) if present and valid.
    pub fn tcmx_df_flag(&self) -> Option<bool> {
        let rec = self.find_tag(STLV_TAG_TCMX)?;
        if rec.data.len() >= 3 {
            Some(rec.data[2] != 0)
        } else {
            None
        }
    }

    /// Return rolling-shutter readout duration (ms) from `GEOM` (0x0003) if non-zero.
    pub fn geom_readout_ms(&self) -> Option<f64> {
        let rec = self.find_tag(STLV_TAG_GEOM)?;
        if rec.data.len() >= 4 {
            let us = u32::from_le_bytes([rec.data[0], rec.data[1], rec.data[2], rec.data[3]]);
            if us > 0 {
                return Some(us as f64 / 1000.0);
            }
        }
        None
    }

    /// Return gated start-of-clip gravity vector `[gx, gy, gz]` (in g) from `GEOM` (0x0003).
    pub fn geom_gravity(&self) -> Option<[f64; 3]> {
        let rec = self.find_tag(STLV_TAG_GEOM)?;
        if rec.data.len() >= 28 {
            let samples = u16::from_le_bytes([rec.data[14], rec.data[15]]);
            if samples > 0 {
                let gx = f32::from_le_bytes([rec.data[16], rec.data[17], rec.data[18], rec.data[19]]) as f64;
                let gy = f32::from_le_bytes([rec.data[20], rec.data[21], rec.data[22], rec.data[23]]) as f64;
                let gz = f32::from_le_bytes([rec.data[24], rec.data[25], rec.data[26], rec.data[27]]) as f64;
                if gx.is_finite() && gy.is_finite() && gz.is_finite() {
                    return Some([gx, gy, gz]);
                }
            }
        }
        None
    }
}

#[allow(dead_code)]
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WavBextInfo {
    pub originator_ref: String,
    pub clip_uid: Option<u64>,
    pub time_ref: u64,
}

/// Extract trailing 16-hex-digit 64-bit `clip_uid` from BWF `bext+288` OriginatorReference
/// (written by camera `rawrec_audio.c` as `"<clip>_<16hex>"` or `"SRAW_<16hex>"`).
pub fn extract_clip_uid_from_originator_ref(originator_ref: &str) -> Option<u64> {
    let trimmed = originator_ref.trim();
    if trimmed.len() < 16 {
        return None;
    }
    let tail = &trimmed[trimmed.len() - 16..];
    if !tail.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    // Require either exact 16-hex string or '_' delimiter before the 16-hex suffix
    if trimmed.len() > 16 && trimmed.as_bytes()[trimmed.len() - 17] != b'_' {
        return None;
    }
    u64::from_str_radix(tail, 16).ok().filter(|&v| v != 0)
}

/// Parse BWF `bext` chunk fields (`bext+288` OriginatorReference / `clip_uid`, `bext+338` TimeReference)
/// directly from a WAV file without loading audio backends (shared by `audio.rs`, `trim.rs`, `srawfs.rs`).
pub fn probe_wav_bext(path: &Path) -> Option<WavBextInfo> {
    let mut fp = File::open(path).ok()?;
    let file_len = fp.metadata().ok()?.len();
    if file_len < 12 {
        return None;
    }
    let mut riff = [0u8; 12];
    fp.read_exact(&mut riff).ok()?;
    if &riff[0..4] != b"RIFF" || &riff[8..12] != b"WAVE" {
        return None;
    }
    let mut pos = 12u64;
    while pos.checked_add(8).is_some_and(|e| e <= file_len) {
        fp.seek(SeekFrom::Start(pos)).ok()?;
        let mut chdr = [0u8; 8];
        fp.read_exact(&mut chdr).ok()?;
        let csize = u32::from_le_bytes([chdr[4], chdr[5], chdr[6], chdr[7]]) as u64;
        let body_pos = pos + 8;
        if &chdr[0..4] == b"bext" && csize >= 346 && csize <= 65536 && body_pos + csize <= file_len {
            let mut body = vec![0u8; 346];
            fp.read_exact(&mut body).ok()?;
            let orig_ref = read_cstr(&body[288..320]);
            let clip_uid = extract_clip_uid_from_originator_ref(&orig_ref);
            let time_ref = read_u64_le(&body, 338);
            return Some(WavBextInfo {
                originator_ref: orig_ref,
                clip_uid,
                time_ref,
            });
        }
        let step = 8u64.checked_add(csize)?.checked_add(csize & 1)?;
        pos = pos.checked_add(step)?;
    }
    None
}

/// Find a renamed companion WAV in `dir` matching `clip_uid` via BWF `bext+288`.
pub fn find_wav_by_clip_uid(dir: &Path, clip_uid: u64) -> Option<PathBuf> {
    if clip_uid == 0 {
        return None;
    }
    let rd = std::fs::read_dir(dir).ok()?;
    let mut wavs: Vec<PathBuf> = rd
        .flatten()
        .map(|e| e.path())
        .filter(|p| {
            p.is_file()
                && p.extension()
                    .and_then(|e| e.to_str())
                    .is_some_and(|e| e.eq_ignore_ascii_case("wav"))
        })
        .collect();
    wavs.sort();
    for p in wavs {
        if let Some(bext) = probe_wav_bext(&p) {
            if bext.clip_uid == Some(clip_uid) {
                return Some(p);
            }
        }
    }
    None
}

pub const P1_FLAG_PRESENT: u32 = 1 << 0;
pub const P1_FLAG_ISO_VALID: u32 = 1 << 1;
pub const P1_FLAG_SHUTTER_VALID: u32 = 1 << 2;
pub const P1_FLAG_FNUM_VALID: u32 = 1 << 3;
pub const P1_FLAG_FOCAL_VALID: u32 = 1 << 4;
pub const P1_FLAG_EV_VALID: u32 = 1 << 5;
pub const P1_FLAG_WB_VALID: u32 = 1 << 6;
#[allow(dead_code)]
pub const P1_FLAG_LENS_VALID: u32 = 1 << 7;
pub const P1_FLAG_ISO_AUTO: u32 = 1 << 8;

#[allow(dead_code)]
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FrameShootingMeta {
    pub frame_idx: usize,
    pub seq: u32,
    pub ts_ns: u64,
    pub gyro_bytes: u16,
    pub gyro_slots: u8,
    pub from_frame_p1: bool,
    pub flags: u32,
    pub iso: u32,
    pub shutter_num: u32,
    pub shutter_den: u32,
    pub fnumber_x100: u16,
    pub focal_mm_x10: u16,
    pub ev_x100: i16,
    pub wb_kelvin: u32,
    pub wb_mode: u8,
    pub exp_mode: u8,
    pub wb_ab: i8,
    pub wb_gm: i8,
    pub lens_model: String,
}

impl FrameShootingMeta {
    pub fn has_exposure_data(&self) -> bool {
        (self.flags & P1_FLAG_PRESENT) != 0
    }

    pub fn format_aperture(&self) -> Option<String> {
        if (self.flags & P1_FLAG_FNUM_VALID) == 0 || self.fnumber_x100 == 0 {
            return None;
        }
        let f = self.fnumber_x100;
        if f % 100 == 0 {
            Some(format!("F{}", f / 100))
        } else if f % 10 == 0 {
            Some(format!("F{:.1}", f as f32 / 100.0))
        } else {
            Some(format!("F{:.2}", f as f32 / 100.0))
        }
    }

    pub fn format_shutter(&self) -> Option<String> {
        if (self.flags & P1_FLAG_SHUTTER_VALID) == 0
            || self.shutter_num == 0
            || self.shutter_den == 0
        {
            return None;
        }
        let n = self.shutter_num;
        let d = self.shutter_den;
        if n >= d {
            let secs = n as f64 / d as f64;
            if (secs - secs.round()).abs() < 1e-3 {
                Some(format!("{:.0}s", secs))
            } else {
                Some(format!("{:.1}s", secs))
            }
        } else if n == 1 {
            Some(format!("1/{}s", d))
        } else if d % n == 0 {
            Some(format!("1/{}s", d / n))
        } else {
            Some(format!("1/{:.0}s", (d as f64 / n as f64).round()))
        }
    }

    pub fn format_iso(&self) -> Option<String> {
        if (self.flags & P1_FLAG_ISO_VALID) == 0 || self.iso == 0 {
            return None;
        }
        if (self.flags & P1_FLAG_ISO_AUTO) != 0 {
            Some(format!("ISO {} (Auto)", self.iso))
        } else {
            Some(format!("ISO {}", self.iso))
        }
    }

    pub fn format_focal(&self) -> Option<String> {
        if (self.flags & P1_FLAG_FOCAL_VALID) == 0 || self.focal_mm_x10 == 0 {
            return None;
        }
        if self.focal_mm_x10 % 10 == 0 {
            Some(format!("{}mm", self.focal_mm_x10 / 10))
        } else {
            Some(format!("{:.1}mm", self.focal_mm_x10 as f32 / 10.0))
        }
    }

    pub fn format_ev(&self) -> Option<String> {
        if (self.flags & P1_FLAG_EV_VALID) == 0 {
            return None;
        }
        let ev = self.ev_x100 as f32 / 100.0;
        if self.ev_x100 == 0 {
            Some("0.0 EV".to_string())
        } else {
            Some(format!("{:+.1} EV", ev))
        }
    }

    pub fn format_wb(&self) -> Option<String> {
        if (self.flags & P1_FLAG_WB_VALID) == 0 {
            return None;
        }
        let mut s = match self.wb_mode {
            0 => {
                if self.wb_kelvin > 0 {
                    format!("AWB ({}K)", self.wb_kelvin)
                } else {
                    "AWB".to_string()
                }
            }
            11 if self.wb_kelvin > 0 => format!("{}K", self.wb_kelvin),
            13..=15 => {
                let slot = self.wb_mode - 12;
                if self.wb_kelvin > 0 {
                    format!("自定义{} ({}K)", slot, self.wb_kelvin)
                } else {
                    format!("自定义{}", slot)
                }
            }
            _ => {
                if self.wb_kelvin > 0 {
                    format!("{}K", self.wb_kelvin)
                } else {
                    format!("WB#{}", self.wb_mode)
                }
            }
        };
        if self.wb_ab != 0 {
            if self.wb_ab > 0 {
                s.push_str(&format!(" A{}", self.wb_ab));
            } else {
                s.push_str(&format!(" B{}", -self.wb_ab));
            }
        }
        if self.wb_gm != 0 {
            if self.wb_gm > 0 {
                s.push_str(&format!(" G{}", self.wb_gm));
            } else {
                s.push_str(&format!(" M{}", -self.wb_gm));
            }
        }
        Some(s)
    }

    pub fn hud_summary(&self) -> String {
        let mut parts = Vec::with_capacity(6);
        if let Some(s) = self.format_aperture() {
            parts.push(s);
        }
        if let Some(s) = self.format_shutter() {
            parts.push(s);
        }
        if let Some(s) = self.format_iso() {
            parts.push(s);
        }
        if let Some(s) = self.format_focal() {
            parts.push(s);
        }
        if let Some(s) = self.format_ev() {
            parts.push(s);
        }
        if let Some(s) = self.format_wb() {
            parts.push(s);
        }
        parts.join("  ·  ")
    }
}

/// Parse per-frame shooting metadata from a 64-byte SRAW v3 `FRM3` header,
/// falling back to clip-level P1 metadata when per-frame P1 is absent.
pub fn parse_frame_shooting_meta(
    frame_idx: usize,
    fhdr: &[u8],
    clip_meta: &SrawMetadata,
) -> Option<FrameShootingMeta> {
    if fhdr.len() < 64 || read_u32_le(fhdr, 0) != SRAW_FRAME_MAGIC {
        return None;
    }
    let seq = read_u32_le(fhdr, 4);
    let gyro_bytes = read_u16_le(fhdr, 12);
    let gyro_slots = fhdr[14];
    let ts_ns = read_u64_le(fhdr, 16);

    let f_flags = read_u32_le(fhdr, 56);
    if (f_flags & P1_FLAG_PRESENT) != 0 {
        return Some(FrameShootingMeta {
            frame_idx,
            seq,
            ts_ns,
            gyro_bytes,
            gyro_slots,
            from_frame_p1: true,
            flags: f_flags,
            iso: read_u32_le(fhdr, 32),
            shutter_num: read_u32_le(fhdr, 36),
            shutter_den: read_u32_le(fhdr, 40),
            fnumber_x100: read_u16_le(fhdr, 44),
            focal_mm_x10: read_u16_le(fhdr, 46),
            ev_x100: read_i16_le(fhdr, 48),
            wb_kelvin: read_u16_le(fhdr, 50) as u32,
            wb_ab: fhdr[52] as i8,
            wb_gm: fhdr[53] as i8,
            wb_mode: fhdr[54],
            exp_mode: fhdr[55],
            lens_model: clip_meta.clip_lens_model.clone(),
        });
    }

    if let Some(cp1) = &clip_meta.clip_p1 {
        return Some(FrameShootingMeta {
            frame_idx,
            seq,
            ts_ns,
            gyro_bytes,
            gyro_slots,
            from_frame_p1: false,
            flags: cp1.flags,
            iso: cp1.iso,
            shutter_num: cp1.shutter_num,
            shutter_den: cp1.shutter_den,
            fnumber_x100: cp1.fnumber_x100,
            focal_mm_x10: cp1.focal_mm_x10,
            ev_x100: cp1.ev_x100,
            wb_kelvin: cp1.wb_kelvin,
            wb_mode: cp1.wb_mode,
            exp_mode: cp1.exp_mode,
            wb_ab: cp1.wb_ab,
            wb_gm: cp1.wb_gm,
            lens_model: if cp1.lens_model.is_empty() {
                clip_meta.clip_lens_model.clone()
            } else {
                cp1.lens_model.clone()
            },
        });
    }

    Some(FrameShootingMeta {
        frame_idx,
        seq,
        ts_ns,
        gyro_bytes,
        gyro_slots,
        from_frame_p1: false,
        flags: 0,
        iso: 0,
        shutter_num: 0,
        shutter_den: 0,
        fnumber_x100: 0,
        focal_mm_x10: 0,
        ev_x100: 0,
        wb_kelvin: clip_meta.wb_kelvin,
        wb_mode: 0,
        exp_mode: 0,
        wb_ab: 0,
        wb_gm: 0,
        lens_model: clip_meta.clip_lens_model.clone(),
    })
}

#[allow(dead_code)]
#[derive(Debug, Clone)]
pub struct ClipP1Meta {
    pub flags: u32,
    pub iso: u32,
    pub shutter_num: u32,
    pub shutter_den: u32,
    pub fnumber_x100: u16,
    pub focal_mm_x10: u16,
    pub ev_x100: i16,
    pub wb_kelvin: u32,
    pub wb_mode: u8,
    pub exp_mode: u8,
    pub wb_ab: i8,
    pub wb_gm: i8,
    pub lens_model: String,
}

#[allow(dead_code)]
#[derive(Debug, Clone)]
pub struct GyroCalib {
    pub hz: u32,
    pub scale_gyro: f32,
    pub scale_accel: f32,
    pub accel_offset: [f32; 3],
    pub dly_us: i32,
    pub ts_res_us: u32,
    pub slots_total: u32,
    pub samples_total: u32,
    pub first_lmb_seq: u32,
}

impl Default for GyroCalib {
    fn default() -> Self {
        Self {
            hz: 2000,
            scale_gyro: 65.5,
            scale_accel: 8192.0,
            accel_offset: [0.0, 0.0, 0.0],
            dly_us: 1056,
            ts_res_us: 1,
            slots_total: 0,
            samples_total: 0,
            first_lmb_seq: 0,
        }
    }
}

#[allow(dead_code)]
#[derive(Debug, Clone)]
pub struct SrawMetadata {
    pub path: PathBuf,
    pub version: u32,
    pub mode_key: u32,
    pub width: u32,
    pub height: u32,
    pub active_w: u32,
    pub active_h: u32,
    pub frame_bytes: u64,
    pub num_frames_hdr: u64,
    pub raw_fmt: u32, // 6 = RDC6, 16 = RAW16
    pub fps_num: u32,
    pub fps_den: u32,
    pub vfc_us: u32,
    pub header_size: u64,
    pub frame_hdr_size: u64,
    pub black_level: u32,
    pub white_level: u32,
    pub bit_depth: u32,
    pub wb_flags: u32,
    pub sample_adj: i32,
    pub tc_packed: u32,
    pub bext_time_ref: u64,
    pub audio_sr: u32,
    pub audio_ch: u16,
    pub audio_bits: u16,
    pub wb_kelvin: u32,
    pub reel_name: String,
    pub wav_name: String,
    pub datetime_str: String,
    pub index_off: u64,
    pub clip_uid: u64,
    pub ring_drops: u32,
    pub used_index: bool,
    pub tail_gyro: Vec<u8>,
    pub clip_lens_model: String,
    pub clip_p1: Option<ClipP1Meta>,
    pub gyro_calib: GyroCalib,
    pub stlv: StlvInfo,
}

impl SrawMetadata {
    pub fn fps(&self) -> f64 {
        if self.fps_den == 0 {
            59.94
        } else {
            self.fps_num as f64 / self.fps_den as f64
        }
    }

    pub fn is_raw16(&self) -> bool {
        (13..=16).contains(&self.raw_fmt)
    }

    pub fn format_label(&self) -> &'static str {
        if self.is_raw16() {
            "RAW16"
        } else {
            "RDC6"
        }
    }
}

/// Strictly validate a companion filename stored inside an untrusted SRAW header
/// (must be a single normal filename component — rejects `..`, absolute paths, and UNC paths).
pub fn sanitize_companion_filename(name: &str) -> Option<&str> {
    let trimmed = name.trim();
    if trimmed.is_empty() {
        return None;
    }
    let p = Path::new(trimmed);
    let mut comps = p.components();
    match (comps.next(), comps.next()) {
        (Some(std::path::Component::Normal(_)), None) => Some(trimmed),
        _ => None,
    }
}

#[allow(dead_code)]
#[derive(Debug, Clone, Copy)]
pub struct FrameEntry {
    pub file_offset: u64,
    pub payload_len: u32,
    pub gyro_bytes: u16,
    pub gyro_slots: u8,
    pub flags: u8,
}

pub fn fnv1a_64(data: &[u8]) -> u64 {
    fnv1a_64_continue(0xcbf2_9ce4_8422_2325, data)
}

pub fn fnv1a_64_continue(mut h: u64, data: &[u8]) -> u64 {
    for &b in data {
        h ^= b as u64;
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    h
}

pub fn compute_bound_hdr_hash64(hdr: &[u8]) -> u64 {
    let mut h = 0xcbf2_9ce4_8422_2325;
    for &(start, end) in STLV_BOUND_HDR_RANGES {
        if end <= hdr.len() {
            h = fnv1a_64_continue(h, &hdr[start..end]);
        }
    }
    h
}

pub fn compute_stlv_crc64(hdr: &[u8], payload_bytes: usize) -> Option<u64> {
    if (payload_bytes & 7) != 0 || payload_bytes > SRAW_STLV_MAX_PAYLOAD {
        return None;
    }
    let end = SRAW_STLV_DATA_OFFSET.checked_add(payload_bytes)?;
    if hdr.len() < end {
        return None;
    }
    let h = fnv1a_64(&hdr[SRAW_STLV_OFFSET..SRAW_STLV_OFFSET + 24]);
    Some(fnv1a_64_continue(h, &hdr[SRAW_STLV_DATA_OFFSET..end]))
}

pub fn pack_stlv_into_header(
    hdr: &mut [u8],
    records: &[StlvRecord],
    recording_state: u8,
    seq_mode: u8,
) -> Result<usize, String> {
    if hdr.len() < 4096 {
        return Err("Target header buffer smaller than 4096 B".to_string());
    }
    hdr[SRAW_STLV_OFFSET..4096].fill(0);
    let mut pos = SRAW_STLV_DATA_OFFSET;
    for r in records {
        let len = u16::try_from(r.data.len()).map_err(|_| "TLV record exceeds u16 length")?;
        let padded = (r.data.len() + 7) & !7;
        if pos + 8 + padded > 4096 {
            return Err("STLV payload exceeds 3584 B sector 1..7 budget".to_string());
        }
        hdr[pos..pos + 4].copy_from_slice(&r.tag.to_le_bytes());
        hdr[pos + 4..pos + 6].copy_from_slice(&len.to_le_bytes());
        hdr[pos + 6..pos + 8].copy_from_slice(&r.flags.to_le_bytes());
        hdr[pos + 8..pos + 8 + r.data.len()].copy_from_slice(&r.data);
        pos += 8 + padded;
    }
    let payload_bytes = pos - SRAW_STLV_DATA_OFFSET;
    let bound_hash = compute_bound_hdr_hash64(hdr);
    hdr[SRAW_STLV_OFFSET..SRAW_STLV_OFFSET + 4].copy_from_slice(SRAW_STLV_MAGIC);
    hdr[SRAW_STLV_OFFSET + 4..SRAW_STLV_OFFSET + 6].copy_from_slice(&SRAW_STLV_VERSION.to_le_bytes());
    hdr[SRAW_STLV_OFFSET + 6] = recording_state;
    hdr[SRAW_STLV_OFFSET + 7] = seq_mode;
    hdr[SRAW_STLV_OFFSET + 8..SRAW_STLV_OFFSET + 12].copy_from_slice(&(payload_bytes as u32).to_le_bytes());
    hdr[SRAW_STLV_OFFSET + 12..SRAW_STLV_OFFSET + 16].copy_from_slice(&0u32.to_le_bytes());
    hdr[SRAW_STLV_OFFSET + 16..SRAW_STLV_OFFSET + 24].copy_from_slice(&bound_hash.to_le_bytes());
    let crc = compute_stlv_crc64(hdr, payload_bytes).ok_or_else(|| "STLV CRC bounds error".to_string())?;
    hdr[SRAW_STLV_OFFSET + 24..SRAW_STLV_OFFSET + 32].copy_from_slice(&crc.to_le_bytes());
    Ok(payload_bytes)
}

/// Deterministically parse SRAW v3.1 `STLV` block with 3-state poison detection
/// (`Intact` / `LegacyTrimmed` / `Corrupt`), gated strictly on `version == 3 && file_len >= 4096`.
pub fn parse_stlv_header(hdr: &[u8], file_len: u64) -> StlvInfo {
    if file_len < 4096 || hdr.len() < 4096 {
        return StlvInfo::default();
    }
    if &hdr[0..8] != SRAW_FILE_MAGIC || read_u32_le(hdr, 8) != 3 {
        return StlvInfo::default();
    }
    let magic = &hdr[SRAW_STLV_OFFSET..SRAW_STLV_OFFSET + 4];
    if magic == [0, 0, 0, 0] {
        return StlvInfo::default();
    }
    if magic != SRAW_STLV_MAGIC {
        return StlvInfo {
            status: StlvStatus::Corrupt,
            warning: Some(format!("Unexpected bytes at +416: {:02X?}; falling back to v3.0 base header", magic)),
            ..Default::default()
        };
    }

    let stlv_ver = read_u16_le(hdr, SRAW_STLV_OFFSET + 4);
    let recording_state = hdr[SRAW_STLV_OFFSET + 6];
    let seq_mode = hdr[SRAW_STLV_OFFSET + 7];
    let payload_bytes = read_u32_le(hdr, SRAW_STLV_OFFSET + 8) as usize;
    let reserved = read_u32_le(hdr, SRAW_STLV_OFFSET + 12);
    let bound_hash = read_u64_le(hdr, SRAW_STLV_OFFSET + 16);
    let stored_crc = read_u64_le(hdr, SRAW_STLV_OFFSET + 24);

    if stlv_ver != SRAW_STLV_VERSION
        || reserved != 0
        || (payload_bytes & 7) != 0
        || payload_bytes > SRAW_STLV_MAX_PAYLOAD
    {
        return StlvInfo {
            status: StlvStatus::Corrupt,
            warning: Some("Invalid STLV header fields/alignment; falling back to v3.0 base header".to_string()),
            ..Default::default()
        };
    }

    if compute_stlv_crc64(hdr, payload_bytes) != Some(stored_crc) {
        return StlvInfo {
            status: StlvStatus::Corrupt,
            warning: Some("STLV stlv_crc64 mismatch; disabling STLV and falling back to v3.0 base header".to_string()),
            ..Default::default()
        };
    }

    let end = SRAW_STLV_DATA_OFFSET + payload_bytes;
    let mut pos = SRAW_STLV_DATA_OFFSET;
    let mut raw_records = Vec::new();
    while pos < end {
        if pos + 8 > end {
            return StlvInfo {
                status: StlvStatus::Corrupt,
                warning: Some("Truncated STLV record header; falling back to v3.0 base header".to_string()),
                ..Default::default()
            };
        }
        let tag = read_u32_le(hdr, pos);
        let len = read_u16_le(hdr, pos + 4) as usize;
        let flags = read_u16_le(hdr, pos + 6);
        let padded = (len + 7) & !7;
        let Some(next_pos) = pos.checked_add(8).and_then(|v| v.checked_add(padded)) else {
            return StlvInfo {
                status: StlvStatus::Corrupt,
                warning: Some("STLV record offset overflow; falling back to v3.0 base header".to_string()),
                ..Default::default()
            };
        };
        if next_pos > end {
            return StlvInfo {
                status: StlvStatus::Corrupt,
                warning: Some("STLV record exceeds payload_bytes; falling back to v3.0 base header".to_string()),
                ..Default::default()
            };
        }
        raw_records.push(StlvRecord {
            tag,
            flags,
            data: hdr[pos + 8..pos + 8 + len].to_vec(),
        });
        pos = next_pos;
    }

    if compute_bound_hdr_hash64(hdr) == bound_hash {
        StlvInfo {
            status: StlvStatus::Intact,
            stlv_ver,
            recording_state,
            seq_mode,
            dropped_count: 0,
            records: raw_records,
            warning: None,
        }
    } else {
        let orig_len = raw_records.len();
        raw_records.retain(|r| (r.flags & STLV_FLAG_DROP_ON_TRIM) == 0);
        let dropped_count = orig_len - raw_records.len();
        StlvInfo {
            status: StlvStatus::LegacyTrimmed,
            stlv_ver,
            recording_state,
            seq_mode,
            dropped_count,
            records: raw_records,
            warning: Some(format!(
                "Legacy v3.0 trimmed clip detected (bound_hdr_hash64 changed): dropped {} DROP_ON_TRIM TLV(s), kept COPY_ON_TRIM TLVs",
                dropped_count
            )),
        }
    }
}

#[derive(Debug, Clone)]
pub struct SrawClipPeek {
    pub active_w: u32,
    pub active_h: u32,
    pub fps: f64,
    pub format_label: &'static str,
    pub frame_count: u64,
    pub has_gyro: bool,
}

/// Fast O(1) header-only peek of a SRAW v3 file (used by Clip Library scanning).
pub fn peek_sraw_header(path: &Path) -> Option<SrawClipPeek> {
    let mut fp = File::open(path).ok()?;
    let mut hdr = [0u8; 416];
    fp.read_exact(&mut hdr).ok()?;
    if &hdr[0..8] != SRAW_FILE_MAGIC {
        return None;
    }
    if read_u32_le(&hdr, 8) != 3 {
        return None;
    }
    let width = read_u32_le(&hdr, 16);
    let height = read_u32_le(&hdr, 20);
    let aw = read_u32_le(&hdr, 24);
    let ah = read_u32_le(&hdr, 28);
    let frame_bytes = read_u64_le(&hdr, 32);
    let frame_count = read_u64_le(&hdr, 40);
    let fmt = read_u32_le(&hdr, 48);
    let fps_num = read_u32_le(&hdr, 52);
    let fps_den = read_u32_le(&hdr, 56);

    let active_w = if aw > 0 { aw } else { width };
    let active_h = if ah > 0 { ah } else { height };
    let raw_fmt = if fmt > 0 {
        fmt
    } else if frame_bytes >= (width as u64).saturating_mul(height as u64).saturating_mul(2) {
        16
    } else {
        6
    };
    let fps = if fps_num > 0 && fps_den > 0 {
        fps_num as f64 / fps_den as f64
    } else {
        59.94
    };
    let gyro_slots = read_u32_le(&hdr, 400);
    let gyro_samples = read_u32_le(&hdr, 404);
    Some(SrawClipPeek {
        active_w,
        active_h,
        fps,
        format_label: if (13..=16).contains(&raw_fmt) {
            "RAW16"
        } else {
            "RDC6"
        },
        frame_count,
        has_gyro: gyro_slots > 0 || gyro_samples > 0,
    })
}

fn read_u16_le(b: &[u8], off: usize) -> u16 {
    u16::from_le_bytes([b[off], b[off + 1]])
}

fn read_i16_le(b: &[u8], off: usize) -> i16 {
    i16::from_le_bytes([b[off], b[off + 1]])
}

fn read_u32_le(b: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

fn read_i32_le(b: &[u8], off: usize) -> i32 {
    i32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

fn read_f32_le(b: &[u8], off: usize) -> f32 {
    f32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

fn read_u64_le(b: &[u8], off: usize) -> u64 {
    u64::from_le_bytes([
        b[off],
        b[off + 1],
        b[off + 2],
        b[off + 3],
        b[off + 4],
        b[off + 5],
        b[off + 6],
        b[off + 7],
    ])
}

fn read_cstr(b: &[u8]) -> String {
    let end = b.iter().position(|&c| c == 0).unwrap_or(b.len());
    String::from_utf8_lossy(&b[..end]).trim().to_string()
}

pub fn read_exact_at(file: &File, offset: u64, buf: &mut [u8]) -> io::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::FileExt;
        let mut done = 0;
        while done < buf.len() {
            let n = match file.read_at(&mut buf[done..], offset + done as u64) {
                Ok(n) => n,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            };
            if n == 0 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "EOF"));
            }
            done += n;
        }
        Ok(())
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::FileExt;
        let mut done = 0;
        while done < buf.len() {
            let n = file.seek_read(&mut buf[done..], offset + done as u64)?;
            if n == 0 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "EOF"));
            }
            done += n;
        }
        Ok(())
    }
}

pub fn parse_sraw(path: &Path) -> io::Result<(SrawMetadata, Vec<FrameEntry>)> {
    let mut fp = File::open(path)?;
    let file_len = fp.metadata()?.len();
    if file_len < 416 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "File too small to be SRAW v3",
        ));
    }

    let initial_read = file_len.min(4096) as usize;
    let mut hdr = vec![0u8; initial_read];
    fp.read_exact(&mut hdr)?;

    if &hdr[0..8] != SRAW_FILE_MAGIC {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Invalid SRAW magic (expected A7M4SRAW)",
        ));
    }

    let version = read_u32_le(&hdr, 8);
    if version != 3 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("Unsupported SRAW version {} (expected 3)", version),
        ));
    }
    // Dynamically extend header buffer when header_size > 4096 (up to 65536 B)
    let hsz_probe = read_u32_le(&hdr, 64);
    let eff_hdr_sz = if (416..=65536).contains(&hsz_probe) {
        hsz_probe as usize
    } else {
        4096
    };
    if eff_hdr_sz > hdr.len() && (eff_hdr_sz as u64) <= file_len {
        let old_len = hdr.len();
        hdr.resize(eff_hdr_sz, 0);
        fp.read_exact(&mut hdr[old_len..])?;
    }
    let mode_key = read_u32_le(&hdr, 12);
    let width = read_u32_le(&hdr, 16);
    let height = read_u32_le(&hdr, 20);
    if width == 0 || height == 0 || width > 16384 || height > 16384 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("Invalid SRAW frame dimensions: {}x{}", width, height),
        ));
    }
    let aw = read_u32_le(&hdr, 24);
    let ah = read_u32_le(&hdr, 28);
    let frame_bytes = read_u64_le(&hdr, 32);
    let num_frames_hdr = read_u64_le(&hdr, 40);
    let fmt = read_u32_le(&hdr, 48);
    let fn_fps = read_u32_le(&hdr, 52);
    let fd_fps = read_u32_le(&hdr, 56);
    let vfc_us = read_u32_le(&hdr, 60);

    let hsz = read_u32_le(&hdr, 64);
    let fhsz = read_u32_le(&hdr, 68);
    let _cfa = read_u32_le(&hdr, 72);
    let blk = read_u32_le(&hdr, 76);
    let wht = read_u32_le(&hdr, 80);
    let bd = read_u32_le(&hdr, 84);
    let wb_flags = read_u32_le(&hdr, 88);
    let _svfc = read_u32_le(&hdr, 92);
    let sample_adj = read_i32_le(&hdr, 96);
    let tc_packed = read_u32_le(&hdr, 100);
    let bext_time_ref = read_u64_le(&hdr, 104);
    let audio_sr = read_u32_le(&hdr, 112);
    let audio_ch = read_u16_le(&hdr, 116);
    let audio_bits = read_u16_le(&hdr, 118);
    let _sm = read_u32_le(&hdr, 120);
    let wb_kelvin = read_u32_le(&hdr, 124);
    let reel_name = read_cstr(&hdr[176..208]);
    let wav_name = read_cstr(&hdr[208..240]);
    let datetime_str = read_cstr(&hdr[240..264]);
    let index_off = read_u64_le(&hdr, 264);

    // P1 clip exposure / lens metadata (272..364)
    let clip_lens_model = read_cstr(&hdr[272..336]);
    let p1_flags = read_u32_le(&hdr, 336);
    let clip_p1 = if (p1_flags & P1_FLAG_PRESENT) != 0 {
        Some(ClipP1Meta {
            flags: p1_flags,
            iso: read_u32_le(&hdr, 340),
            shutter_num: read_u32_le(&hdr, 344),
            shutter_den: read_u32_le(&hdr, 348),
            fnumber_x100: read_u16_le(&hdr, 352),
            focal_mm_x10: read_u16_le(&hdr, 354),
            ev_x100: read_i16_le(&hdr, 356),
            wb_kelvin,
            wb_mode: hdr[358],
            exp_mode: hdr[359],
            wb_ab: hdr[360] as i8,
            wb_gm: hdr[361] as i8,
            lens_model: clip_lens_model.clone(),
        })
    } else {
        None
    };

    // P2 clip gyro calibration + clip_uid + ring_drops (364..416)
    let clip_uid = read_u64_le(&hdr, 364);
    let ghz_raw = read_u32_le(&hdr, 372);
    let gscale_raw = read_f32_le(&hdr, 376);
    let ascale_raw = read_f32_le(&hdr, 380);
    let oax = read_f32_le(&hdr, 384);
    let oay = read_f32_le(&hdr, 388);
    let oaz = read_f32_le(&hdr, 392);
    let gdly_raw = read_i16_le(&hdr, 396);
    let gres_raw = read_u16_le(&hdr, 398);
    let ring_drops = read_u32_le(&hdr, 412);
    let stlv = parse_stlv_header(&hdr, file_len);
    if let Some(ref w) = stlv.warning {
        eprintln!("[sraw] WARN ({}): {}", path.display(), w);
    }
    let gyro_calib = GyroCalib {
        hz: if ghz_raw > 0 { ghz_raw } else { 2000 },
        scale_gyro: if gscale_raw.is_finite() && gscale_raw > 1.0 {
            gscale_raw
        } else {
            65.5
        },
        scale_accel: if ascale_raw.is_finite() && ascale_raw > 1.0 {
            ascale_raw
        } else {
            8192.0
        },
        accel_offset: [
            if oax.is_finite() { oax } else { 0.0 },
            if oay.is_finite() { oay } else { 0.0 },
            if oaz.is_finite() { oaz } else { 0.0 },
        ],
        dly_us: if ghz_raw > 0 { gdly_raw as i32 } else { 1056 },
        ts_res_us: (gres_raw as u32).max(1),
        slots_total: read_u32_le(&hdr, 400),
        samples_total: read_u32_le(&hdr, 404),
        first_lmb_seq: read_u32_le(&hdr, 408),
    };

    // Clamp active dimensions to coded sensor dimensions and force even Bayer parity
    let raw_aw = if aw > 0 { aw.min(width) } else { width };
    let raw_ah = if ah > 0 { ah.min(height) } else { height };
    let active_w = if raw_aw >= 2 { raw_aw & !1 } else { raw_aw.max(1) };
    let active_h = if raw_ah >= 2 { raw_ah & !1 } else { raw_ah.max(1) };
    let raw_fmt = if fmt > 0 {
        fmt
    } else if frame_bytes >= (width as u64) * (height as u64) * 2 {
        16
    } else {
        6
    };
    let (fps_num, fps_den) = if fn_fps > 0 && fd_fps > 0 {
        (fn_fps, fd_fps)
    } else {
        (60000, 1001)
    };
    let black_level = if blk > 0 { blk } else { 512 };
    let white_level = if wht > 0 { wht } else { 65535 };
    let header_size = if (416..=65536).contains(&hsz) {
        hsz as u64
    } else {
        4096
    };
    let frame_hdr_size = if (64..=65536).contains(&fhsz) {
        fhsz as u64
    } else {
        64
    };

    let mut entries = Vec::new();
    let mut used_index = false;
    let mut tail_gyro = Vec::new();

    // Cap footer index allocation to 256 MiB and per-frame payload to 128 MiB.
    const MAX_INDEX_PAYLOAD: usize = 256 * 1024 * 1024;
    const MAX_FRAME_PAYLOAD: u32 = 128 * 1024 * 1024;
    if index_off >= header_size
        && index_off.checked_add(32).is_some_and(|e| e <= file_len)
    {
        let mut ihdr = [0u8; 32];
        if read_exact_at(&fp, index_off, &mut ihdr).is_ok() && &ihdr[0..8] == SRAW_INDX_MAGIC {
            let iver = read_u32_le(&ihdr, 8);
            let count = read_u32_le(&ihdr, 12) as usize;
            let ent_sz = read_u32_le(&ihdr, 16) as usize;
            let tail_gbytes = read_u32_le(&ihdr, 20) as usize;
            let stored_crc = read_u64_le(&ihdr, 24);
            let total_idx_payload = count
                .checked_mul(ent_sz)
                .and_then(|ent_len| ent_len.checked_add(tail_gbytes));
            if let Some(total_idx_payload) = total_idx_payload {
                let idx_end = index_off
                    .checked_add(32)
                    .and_then(|s| s.checked_add(total_idx_payload as u64));
                if iver == 1
                    && ent_sz == 16
                    && count > 0
                    && total_idx_payload <= MAX_INDEX_PAYLOAD
                    && idx_end.is_some_and(|e| e <= file_len)
                {
                    let mut idx_blob = vec![0u8; total_idx_payload];
                    if read_exact_at(&fp, index_off + 32, &mut idx_blob).is_ok()
                        && fnv1a_64(&idx_blob) == stored_crc
                    {
                        let mut valid_all = true;
                        entries.reserve(count);
                        for i in 0..count {
                            let o = i * 16;
                            let foff = read_u64_le(&idx_blob, o);
                            let plen = read_u32_le(&idx_blob, o + 8);
                            let gbytes = read_u16_le(&idx_blob, o + 12);
                            let span_ok = foff >= header_size
                                && plen <= MAX_FRAME_PAYLOAD
                                && foff
                                    .checked_add(frame_hdr_size)
                                    .and_then(|s| s.checked_add(plen as u64))
                                    .and_then(|s| s.checked_add(gbytes as u64))
                                    .is_some_and(|e| e <= file_len);
                            if !span_ok {
                                valid_all = false;
                                break;
                            }
                            entries.push(FrameEntry {
                                file_offset: foff,
                                payload_len: plen,
                                gyro_bytes: gbytes,
                                gyro_slots: idx_blob[o + 14],
                                flags: idx_blob[o + 15],
                            });
                        }
                        if valid_all {
                            used_index = true;
                            if tail_gbytes > 0 {
                                let ent_end = count * 16;
                                tail_gyro = idx_blob[ent_end..ent_end + tail_gbytes].to_vec();
                            }
                        } else {
                            entries.clear();
                        }
                    }
                }
            }
        }
    }

    if entries.is_empty() {
        let mut off = header_size;
        let scan_hdr_len = (frame_hdr_size as usize).min(64).max(16);
        let mut fhdr = vec![0u8; scan_hdr_len];
        fp.seek(SeekFrom::Start(off))?;
        while off.checked_add(frame_hdr_size).is_some_and(|e| e <= file_len) {
            if read_exact_at(&fp, off, &mut fhdr).is_err() {
                break;
            }
            let fmagic = read_u32_le(&fhdr, 0);
            if fmagic != SRAW_FRAME_MAGIC {
                break;
            }
            let plen = read_u32_le(&fhdr, 8);
            if plen > MAX_FRAME_PAYLOAD {
                break;
            }
            let gbytes = read_u16_le(&fhdr, 12);
            let gslots = fhdr[14];
            let flags = fhdr[15];
            let Some(step) = frame_hdr_size
                .checked_add(plen as u64)
                .and_then(|s| s.checked_add(gbytes as u64))
            else {
                break;
            };
            let Some(next_off) = off.checked_add(step) else {
                break;
            };
            if next_off > file_len {
                break;
            }
            entries.push(FrameEntry {
                file_offset: off,
                payload_len: plen,
                gyro_bytes: gbytes,
                gyro_slots: gslots,
                flags,
            });
            off = next_off;
        }
    }

    if entries.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "No valid SRAW v3 frames found",
        ));
    }

    let meta = SrawMetadata {
        path: path.to_path_buf(),
        version,
        mode_key,
        width,
        height,
        active_w,
        active_h,
        frame_bytes,
        num_frames_hdr,
        raw_fmt,
        fps_num,
        fps_den,
        vfc_us,
        header_size,
        frame_hdr_size,
        black_level,
        white_level,
        bit_depth: if bd > 0 {
            bd
        } else if (13..=16).contains(&raw_fmt) {
            16
        } else {
            12
        },
        wb_flags,
        sample_adj,
        tc_packed,
        bext_time_ref,
        audio_sr,
        audio_ch,
        audio_bits,
        wb_kelvin,
        reel_name,
        wav_name,
        datetime_str,
        index_off,
        clip_uid,
        ring_drops,
        used_index,
        tail_gyro,
        clip_lens_model,
        clip_p1,
        gyro_calib,
        stlv,
    };

    Ok((meta, entries))
}

/// Sparse tile auto-exposure estimator (samples ~128 tiles of the current frame).
pub fn estimate_auto_exposure(meta: &SrawMetadata, frame_bytes: &[u8]) -> f32 {
    const SCALE14_X2: [u32; 16] = [
        2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384,
    ];
    fn inv_compand_u16(v_x2: u32) -> f32 {
        let x = (v_x2.min(32768) as f32) * 0.5;
        let out = if x < 4096.0 {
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
        out.clamp(0.0, 65535.0)
    }

    let blk = meta.black_level as f32;
    let inv_hi = 1.0 / (meta.white_level.saturating_sub(meta.black_level).max(1) as f32);
    let mut samples = Vec::with_capacity(256);

    if meta.is_raw16() {
        let step = (frame_bytes.len() / 2 / 256).max(1);
        for i in (0..(frame_bytes.len() / 2)).step_by(step) {
            let v = u16::from_le_bytes([frame_bytes[i * 2], frame_bytes[i * 2 + 1]]) as f32;
            let lin = ((v - blk).max(0.0)) * inv_hi;
            samples.push(lin);
        }
    } else {
        let num_tiles = frame_bytes.len() / 128;
        let step = (num_tiles / 128).max(1);
        for t in (0..num_tiles).step_by(step) {
            let off = t * 128;
            if off + 8 > frame_bytes.len() {
                break;
            }
            let w0_lo = read_u32_le(frame_bytes, off);
            let w0_hi = read_u32_le(frame_bytes, off + 4);
            let a_step = ((w0_lo >> 28) & 0xF) as usize;
            let a_b14_x2 = ((w0_lo >> 14) & 0x3FFF) << 1;
            let b_step = ((w0_hi >> 27) & 0xF) as usize;
            let b_b14_x2 = ((w0_hi >> 13) & 0x3FFF) << 1;
            let va = inv_compand_u16(a_b14_x2 + 32 * SCALE14_X2[a_step]);
            let vb = inv_compand_u16(b_b14_x2 + 32 * SCALE14_X2[b_step]);
            let lin = ((0.5 * (va + vb) - blk).max(0.0)) * inv_hi;
            samples.push(lin);
        }
    }

    if samples.is_empty() {
        return 0.0;
    }
    samples.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let p75 = samples[(samples.len() * 3) / 4].max(1e-4);
    (0.26 / p75).log2().clamp(-3.0, 5.0)
}

/// Direction-aware multi-threaded prefetch ring with zero-reallocation buffer recycling.
struct PrefetchState {
    cursor: usize,
    direction: isize, // +1 forward, -1 reverse
    stop: bool,
    cache: HashMap<usize, Arc<Vec<u8>>>,
    lru: VecDeque<usize>,
    free_bufs: Vec<Vec<u8>>,
}

impl PrefetchState {
    fn take_buffer(&mut self, len: usize) -> Vec<u8> {
        if let Some(mut buf) = self.free_bufs.pop() {
            if buf.len() != len {
                buf.resize(len, 0);
            }
            buf
        } else {
            vec![0u8; len]
        }
    }

    fn touch_lru(&mut self, idx: usize) {
        if let Some(pos) = self.lru.iter().position(|&x| x == idx) {
            self.lru.remove(pos);
            self.lru.push_back(idx);
        }
    }

    fn insert_and_evict(&mut self, idx: usize, arc: Arc<Vec<u8>>, max_entries: usize) {
        if self.cache.contains_key(&idx) {
            self.touch_lru(idx);
            return;
        }
        self.cache.insert(idx, arc);
        self.lru.push_back(idx);
        while self.lru.len() > max_entries {
            if let Some(old_idx) = self.lru.pop_front() {
                if let Some(old_arc) = self.cache.remove(&old_idx) {
                    if self.free_bufs.len() < 4 {
                        if let Ok(recycled) = Arc::try_unwrap(old_arc) {
                            self.free_bufs.push(recycled);
                        }
                    }
                }
            }
        }
    }
}

pub struct SrawPrefetchReader {
    file_sync: File,
    frame_hdr_size: u64,
    entries: Arc<Vec<FrameEntry>>,
    state: Arc<(Mutex<PrefetchState>, Condvar)>,
    worker: Option<JoinHandle<()>>,
    capacity: usize,
}

impl SrawPrefetchReader {
    pub fn new(
        path: &Path,
        frame_hdr_size: u64,
        entries: Vec<FrameEntry>,
        capacity: usize,
    ) -> io::Result<Self> {
        if entries.is_empty() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Cannot open SRAW reader with 0 frames",
            ));
        }
        let file_sync = File::open(path)?;
        let file_worker = File::open(path)?;
        let entries = Arc::new(entries);
        let cap = capacity.max(4);

        let state = Arc::new((
            Mutex::new(PrefetchState {
                cursor: 0,
                direction: 1,
                stop: false,
                cache: HashMap::with_capacity(cap + 4),
                lru: VecDeque::with_capacity(cap + 4),
                free_bufs: Vec::with_capacity(4),
            }),
            Condvar::new(),
        ));

        let entries_w = Arc::clone(&entries);
        let state_w = Arc::clone(&state);

        let worker = thread::Builder::new()
            .name("sraw-prefetch".into())
            .spawn(move || {
                let (lock, cv) = &*state_w;
                let total = entries_w.len();
                loop {
                    let (target, mut buf) = {
                        let mut st = lock.lock();
                        if st.stop {
                            return;
                        }
                        let mut found = None;
                        let base = st.cursor as isize;
                        let dir = if st.direction < 0 { -1isize } else { 1isize };
                        for off in 0..(cap as isize) {
                            let cand = base + off * dir;
                            if cand < 0 || cand >= total as isize {
                                break;
                            }
                            let idx = cand as usize;
                            if !st.cache.contains_key(&idx) {
                                found = Some(idx);
                                break;
                            }
                        }
                        let Some(idx) = found else {
                            cv.wait_for(&mut st, Duration::from_millis(25));
                            continue;
                        };
                        let plen = entries_w[idx].payload_len as usize;
                        let buf = st.take_buffer(plen);
                        (idx, buf)
                    };

                    let ent = entries_w[target];
                    let payload_off = ent.file_offset.checked_add(frame_hdr_size);
                    if let Some(poff) = payload_off {
                        if read_exact_at(&file_worker, poff, &mut buf).is_ok() {
                            let arc = Arc::new(buf);
                            let mut st = lock.lock();
                            if st.stop {
                                return;
                            }
                            st.insert_and_evict(target, arc, cap + 4);
                            continue;
                        }
                    }
                    // Recycle buffer and back off on I/O failure so disconnected storage never busy-spins.
                    {
                        let mut st = lock.lock();
                        if st.stop {
                            return;
                        }
                        if st.free_bufs.len() < 4 {
                            st.free_bufs.push(buf);
                        }
                        cv.wait_for(&mut st, Duration::from_millis(50));
                    }
                }
            })?;

        Ok(Self {
            file_sync,
            frame_hdr_size,
            entries,
            state,
            worker: Some(worker),
            capacity: cap,
        })
    }

    pub fn set_direction(&self, dir: isize) {
        let (lock, cv) = &*self.state;
        let mut st = lock.lock();
        let d = if dir < 0 { -1 } else { 1 };
        if st.direction != d {
            st.direction = d;
            cv.notify_one();
        }
    }

    pub fn get_frame(&self, idx: usize) -> io::Result<Arc<Vec<u8>>> {
        if self.entries.is_empty() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "SRAW clip contains 0 frames",
            ));
        }
        let idx = idx.min(self.entries.len() - 1);
        let (lock, cv) = &*self.state;
        let mut buf = {
            let mut st = lock.lock();
            st.cursor = idx;
            cv.notify_one();
            if let Some(data) = st.cache.get(&idx).cloned() {
                st.touch_lru(idx);
                return Ok(data);
            }
            let plen = self.entries[idx].payload_len as usize;
            st.take_buffer(plen)
        };

        let ent = self.entries[idx];
        let payload_off = ent.file_offset.checked_add(self.frame_hdr_size).ok_or_else(|| {
            io::Error::new(io::ErrorKind::InvalidData, "Frame payload offset overflow")
        })?;
        if let Err(e) = read_exact_at(&self.file_sync, payload_off, &mut buf) {
            let mut st = lock.lock();
            if st.free_bufs.len() < 4 {
                st.free_bufs.push(buf);
            }
            return Err(e);
        }
        let arc = Arc::new(buf);
        let mut st = lock.lock();
        st.insert_and_evict(idx, Arc::clone(&arc), self.capacity + 4);
        cv.notify_one();
        Ok(arc)
    }

    /// Read the 64-byte per-frame `FRM3` header (including live P1 shooting parameters) for `idx`.
    pub fn read_frame_meta(
        &self,
        idx: usize,
        clip_meta: &SrawMetadata,
    ) -> Option<FrameShootingMeta> {
        if self.entries.is_empty() {
            return None;
        }
        let idx = idx.min(self.entries.len() - 1);
        let ent = self.entries[idx];
        let mut fhdr = [0u8; 64];
        read_exact_at(&self.file_sync, ent.file_offset, &mut fhdr).ok()?;
        parse_frame_shooting_meta(idx, &fhdr, clip_meta)
    }
}

impl Drop for SrawPrefetchReader {
    fn drop(&mut self) {
        let (lock, cv) = &*self.state;
        {
            let mut st = lock.lock();
            st.stop = true;
            cv.notify_all();
        }
        if let Some(h) = self.worker.take() {
            let _ = h.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn test_sraw_header_bounds_and_index_fallback() {
        let dir = std::env::temp_dir().join(format!("sraw_spec_test_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);

        // 1. Reject zero/oversized dimensions cleanly (no panic)
        let bad_dim = dir.join("bad_dim.sraw");
        let mut hdr = vec![0u8; 4096];
        hdr[0..8].copy_from_slice(SRAW_FILE_MAGIC);
        hdr[8..12].copy_from_slice(&3u32.to_le_bytes());
        hdr[16..20].copy_from_slice(&0u32.to_le_bytes()); // width = 0
        hdr[20..24].copy_from_slice(&1080u32.to_le_bytes());
        std::fs::write(&bad_dim, &hdr).unwrap();
        assert!(parse_sraw(&bad_dim).is_err());

        // 2. Corrupted index_off (u64::MAX) falls back safely to FRM3 scan without overflow
        let fallback_path = dir.join("fallback_scan.sraw");
        hdr[16..20].copy_from_slice(&64u32.to_le_bytes());
        hdr[20..24].copy_from_slice(&64u32.to_le_bytes());
        hdr[48..52].copy_from_slice(&16u32.to_le_bytes());
        hdr[64..68].copy_from_slice(&4096u32.to_le_bytes());
        hdr[68..72].copy_from_slice(&64u32.to_le_bytes());
        hdr[264..272].copy_from_slice(&u64::MAX.to_le_bytes()); // malicious overflow offset

        let mut f = File::create(&fallback_path).unwrap();
        f.write_all(&hdr).unwrap();
        let mut fhdr = [0u8; 64];
        fhdr[0..4].copy_from_slice(&SRAW_FRAME_MAGIC.to_le_bytes());
        fhdr[8..12].copy_from_slice(&16u32.to_le_bytes()); // payload_len = 16
        f.write_all(&fhdr).unwrap();
        f.write_all(&[0x5Au8; 16]).unwrap();
        drop(f);

        let (meta, entries) = parse_sraw(&fallback_path).unwrap();
        assert!(!meta.used_index);
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].file_offset, 4096);
        assert_eq!(entries[0].payload_len, 16);

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_parse_frame_shooting_meta_and_formatting() {
        let clip_meta = SrawMetadata {
            path: PathBuf::from("C0003.SRAW"),
            version: 3,
            mode_key: 0x5002,
            width: 3520,
            height: 2336,
            active_w: 3504,
            active_h: 2336,
            frame_bytes: 8_222_720,
            num_frames_hdr: 9388,
            raw_fmt: 6,
            fps_num: 60000,
            fps_den: 1001,
            vfc_us: 16683,
            header_size: 4096,
            frame_hdr_size: 64,
            black_level: 512,
            white_level: 65535,
            bit_depth: 12,
            wb_flags: 3,
            sample_adj: 0,
            tc_packed: 0,
            bext_time_ref: 0,
            audio_sr: 48000,
            audio_ch: 2,
            audio_bits: 16,
            wb_kelvin: 0,
            reel_name: String::new(),
            wav_name: String::new(),
            datetime_str: "2026-12-19 14:14:35".to_string(),
            index_off: 0,
            clip_uid: 0,
            ring_drops: 0,
            used_index: true,
            tail_gyro: Vec::new(),
            clip_lens_model: "28-70mm F2.8 DG DN".to_string(),
            clip_p1: None,
            gyro_calib: GyroCalib::default(),
            stlv: StlvInfo::default(),
        };

        let mut fhdr = [0u8; 64];
        fhdr[0..4].copy_from_slice(&SRAW_FRAME_MAGIC.to_le_bytes());
        fhdr[4..8].copy_from_slice(&900u32.to_le_bytes());
        fhdr[12..14].copy_from_slice(&1288u16.to_le_bytes());
        fhdr[14] = 3;
        fhdr[16..24].copy_from_slice(&15_015_383_000u64.to_le_bytes());
        // P1: ISO 12800 (Auto), 1/125s, F5.6, 29.1mm, +0.3 EV, AWB A2 M1
        fhdr[32..36].copy_from_slice(&12800u32.to_le_bytes());
        fhdr[36..40].copy_from_slice(&1u32.to_le_bytes());
        fhdr[40..44].copy_from_slice(&125u32.to_le_bytes());
        fhdr[44..46].copy_from_slice(&560u16.to_le_bytes());
        fhdr[46..48].copy_from_slice(&291u16.to_le_bytes());
        fhdr[48..50].copy_from_slice(&30i16.to_le_bytes());
        fhdr[50..52].copy_from_slice(&0u16.to_le_bytes());
        fhdr[52] = 2u8;
        fhdr[53] = (-1i8) as u8;
        fhdr[54] = 0; // AWB
        fhdr[55] = 9;
        let flags = P1_FLAG_PRESENT
            | P1_FLAG_ISO_VALID
            | P1_FLAG_SHUTTER_VALID
            | P1_FLAG_FNUM_VALID
            | P1_FLAG_FOCAL_VALID
            | P1_FLAG_EV_VALID
            | P1_FLAG_WB_VALID
            | P1_FLAG_ISO_AUTO;
        fhdr[56..60].copy_from_slice(&flags.to_le_bytes());

        let fm = parse_frame_shooting_meta(900, &fhdr, &clip_meta).expect("parse FRM3");
        assert!(fm.from_frame_p1);
        assert_eq!(fm.seq, 900);
        assert_eq!(fm.gyro_slots, 3);
        assert_eq!(fm.format_aperture().as_deref(), Some("F5.6"));
        assert_eq!(fm.format_shutter().as_deref(), Some("1/125s"));
        assert_eq!(fm.format_iso().as_deref(), Some("ISO 12800 (Auto)"));
        assert_eq!(fm.format_focal().as_deref(), Some("29.1mm"));
        assert_eq!(fm.format_ev().as_deref(), Some("+0.3 EV"));
        assert_eq!(fm.format_wb().as_deref(), Some("AWB A2 M1"));
        assert_eq!(fm.lens_model, "28-70mm F2.8 DG DN");
    }

    #[test]
    fn test_stlv_three_state_and_v1_gate_and_extended_hdr() {
        let dir = std::env::temp_dir().join(format!("sraw_stlv_test_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);

        // 1. v1 file with fake "STLV" at +416 must be gated to Absent
        let mut v1_hdr = vec![0u8; 4096];
        v1_hdr[0..8].copy_from_slice(SRAW_FILE_MAGIC);
        v1_hdr[8..12].copy_from_slice(&1u32.to_le_bytes()); // version = 1
        v1_hdr[416..420].copy_from_slice(SRAW_STLV_MAGIC);
        assert_eq!(parse_stlv_header(&v1_hdr, 8192).status, StlvStatus::Absent);

        // 2. Build valid v3.1 header with COPY_ON_TRIM (TCMX) + DROP_ON_TRIM (HLTH)
        let mut hdr = vec![0u8; 4096];
        hdr[0..8].copy_from_slice(SRAW_FILE_MAGIC);
        hdr[8..12].copy_from_slice(&3u32.to_le_bytes());
        hdr[16..20].copy_from_slice(&64u32.to_le_bytes());
        hdr[20..24].copy_from_slice(&4u32.to_le_bytes());
        hdr[40..48].copy_from_slice(&10u64.to_le_bytes());
        hdr[48..52].copy_from_slice(&16u32.to_le_bytes());
        hdr[64..68].copy_from_slice(&4096u32.to_le_bytes());
        hdr[68..72].copy_from_slice(&64u32.to_le_bytes());
        hdr[88..92].copy_from_slice(&3u32.to_le_bytes());
        hdr[100..104].copy_from_slice(&0x0100_0040u32.to_le_bytes());
        hdr[104..112].copy_from_slice(&48000u64.to_le_bytes());
        hdr[364..372].copy_from_slice(&0xDEAD_BEEF_CAFE_BABEu64.to_le_bytes());
        hdr[412..416].copy_from_slice(&7u32.to_le_bytes());

        let tcmx = StlvRecord {
            tag: STLV_TAG_TCMX,
            flags: 0, // COPY_ON_TRIM
            data: vec![1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0], // df_flag = 1
        };
        let hlth = StlvRecord {
            tag: STLV_TAG_HLTH,
            flags: STLV_FLAG_DROP_ON_TRIM,
            data: vec![0xAA; 24],
        };
        let payload_len = pack_stlv_into_header(
            &mut hdr,
            &[tcmx.clone(), hlth.clone()],
            STLV_STATE_SEALED,
            STLV_SEQ_HW_VFC_SKIP,
        )
        .unwrap();
        assert_eq!(payload_len % 8, 0);

        // State 1: Intact
        let st1 = parse_stlv_header(&hdr, 8192);
        assert_eq!(st1.status, StlvStatus::Intact);
        assert_eq!(st1.seq_mode, STLV_SEQ_HW_VFC_SKIP);
        assert_eq!(st1.tcmx_df_flag(), Some(true));
        assert_eq!(st1.records.len(), 2);

        // State 2: Simulate legacy v3.0 trim.rs mutating bext_time_ref (+108 high bytes) without touching STLV
        let mut legacy = hdr.clone();
        legacy[104..112].copy_from_slice(&0x0000_0001_0000_BB80u64.to_le_bytes());
        let st2 = parse_stlv_header(&legacy, 8192);
        assert_eq!(st2.status, StlvStatus::LegacyTrimmed);
        assert_eq!(st2.dropped_count, 1);
        assert_eq!(st2.records.len(), 1);
        assert_eq!(st2.records[0].tag, STLV_TAG_TCMX);
        assert_eq!(st2.tcmx_df_flag(), Some(true));

        // State 3: Flip 1 bit in STLV header or TLV payload -> Corrupt & safe fallback
        let mut bad_hdr = hdr.clone();
        bad_hdr[422] ^= 0x01;
        assert_eq!(parse_stlv_header(&bad_hdr, 8192).status, StlvStatus::Corrupt);
        let mut bad_tlv = hdr.clone();
        bad_tlv[520] ^= 0x80;
        assert_eq!(parse_stlv_header(&bad_tlv, 8192).status, StlvStatus::Corrupt);

        // 3. Extended header_size = 8192 + wb_flags + clip_uid + ring_drops + 64B FRM3 fallback scan
        let ext_path = dir.join("ext_hdr_8k.sraw");
        let mut hdr8k = vec![0u8; 8192];
        hdr8k[..4096].copy_from_slice(&hdr);
        hdr8k[64..68].copy_from_slice(&8192u32.to_le_bytes());
        let mut f = File::create(&ext_path).unwrap();
        f.write_all(&hdr8k).unwrap();
        let mut fhdr = [0u8; 64];
        fhdr[0..4].copy_from_slice(&SRAW_FRAME_MAGIC.to_le_bytes());
        fhdr[4..8].copy_from_slice(&42u32.to_le_bytes());
        fhdr[8..12].copy_from_slice(&16u32.to_le_bytes());
        f.write_all(&fhdr).unwrap();
        f.write_all(&[0x11u8; 16]).unwrap();
        drop(f);

        let (meta, entries) = parse_sraw(&ext_path).unwrap();
        assert_eq!(meta.header_size, 8192);
        assert_eq!(meta.wb_flags, 3);
        assert_eq!(meta.clip_uid, 0xDEAD_BEEF_CAFE_BABE);
        assert_eq!(meta.ring_drops, 7);
        assert_eq!(meta.stlv.status, StlvStatus::Intact);
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].file_offset, 8192);

        // 4. BWF OriginatorReference clip_uid extraction
        assert_eq!(
            extract_clip_uid_from_originator_ref("C0001_0123456789abcdef"),
            Some(0x0123_4567_89ab_cdef)
        );
        assert_eq!(
            extract_clip_uid_from_originator_ref("SRAW_deadbeefcafebabe"),
            Some(0xdead_beef_cafe_babe)
        );
        assert_eq!(extract_clip_uid_from_originator_ref("C0001"), None);

        let _ = std::fs::remove_dir_all(&dir);
    }
}
