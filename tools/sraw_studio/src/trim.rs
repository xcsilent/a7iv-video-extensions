use crate::sidecar::{sidecar_path_for, ClipSidecar};
use crate::sraw::{
    fnv1a_64, pack_stlv_into_header, parse_stlv_header, probe_wav_bext, read_exact_at,
    FrameEntry, SrawMetadata, StlvStatus, SRAW_INDX_MAGIC, STLV_FLAG_DROP_ON_TRIM,
    STLV_STATE_TRIMMED,
};
use parking_lot::Mutex;
use std::ffi::OsString;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Instant;

const COPY_BUF_BYTES: usize = 16 * 1024 * 1024; // 16 MiB sequential I/O buffer
const P2_GYRO_HEADER_BYTES: usize = 28;
const P2_GYRO_SAMPLE_BYTES: usize = 12;

struct TempFileGuard {
    path: Option<PathBuf>,
}

impl TempFileGuard {
    fn new(path: PathBuf) -> Self {
        Self { path: Some(path) }
    }
    fn disarm(&mut self) {
        self.path = None;
    }
}

impl Drop for TempFileGuard {
    fn drop(&mut self) {
        if let Some(p) = self.path.take() {
            let _ = fs::remove_file(p);
        }
    }
}

fn append_os_suffix(path: &Path, suffix: &str) -> PathBuf {
    let mut os: OsString = path.as_os_str().to_os_string();
    os.push(suffix);
    PathBuf::from(os)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrimSaveMode {
    SaveAsNew,
    OverwriteInPlace,
}

#[derive(Debug, Clone)]
pub struct TrimEstimate {
    pub in_frame: usize,
    pub out_frame: usize,
    pub keep_frames: usize,
    #[allow(dead_code)]
    pub total_frames: usize,
    pub keep_duration_sec: f64,
    pub orig_bytes: u64,
    pub est_out_bytes: u64,
    pub saved_bytes: u64,
    pub saved_pct: f64,
    pub is_tail_only: bool,
    pub is_no_op: bool,
}

#[derive(Debug, Clone)]
pub struct TrimProgress {
    pub done_bytes: u64,
    pub total_bytes: u64,
    pub done_frames: usize,
    #[allow(dead_code)]
    pub total_frames: usize,
    pub speed_mbps: f64,
    pub stage: String,
}

impl TrimProgress {
    pub fn fraction(&self) -> f32 {
        if self.total_bytes == 0 {
            0.0
        } else {
            (self.done_bytes as f64 / self.total_bytes as f64).clamp(0.0, 1.0) as f32
        }
    }
}

#[derive(Debug, Clone)]
pub struct TrimOutcome {
    pub output_sraw: PathBuf,
    #[allow(dead_code)]
    pub output_wav: Option<PathBuf>,
    pub source_sraw: PathBuf,
    pub source_wav: Option<PathBuf>,
    pub mode: TrimSaveMode,
    pub tail_only_fast: bool,
    pub kept_frames: usize,
    pub out_bytes: u64,
    pub saved_bytes: u64,
    pub elapsed_sec: f64,
}

pub struct TrimJob {
    pub mode: TrimSaveMode,
    pub cancel: Arc<AtomicBool>,
    pub progress: Arc<Mutex<TrimProgress>>,
    pub result: Arc<Mutex<Option<Result<TrimOutcome, String>>>>,
    pub handle: Option<JoinHandle<()>>,
}

impl TrimJob {
    pub fn cancel(&self) {
        self.cancel.store(true, Ordering::Relaxed);
    }

    pub fn is_finished(&self) -> bool {
        self.result.lock().is_some()
    }
}

impl Drop for TrimJob {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

pub fn estimate_trim(
    meta: &SrawMetadata,
    entries: &[FrameEntry],
    in_frame: usize,
    out_frame: usize,
) -> TrimEstimate {
    let total_frames = entries.len();
    let orig_bytes = fs::metadata(&meta.path).map(|m| m.len()).unwrap_or(0);
    if total_frames == 0 {
        return TrimEstimate {
            in_frame: 0,
            out_frame: 0,
            keep_frames: 0,
            total_frames: 0,
            keep_duration_sec: 0.0,
            orig_bytes,
            est_out_bytes: orig_bytes,
            saved_bytes: 0,
            saved_pct: 0.0,
            is_tail_only: false,
            is_no_op: true,
        };
    }

    let in_f = in_frame.min(total_frames - 1);
    let out_f = out_frame.clamp(in_f, total_frames - 1);
    let keep_frames = out_f - in_f + 1;
    let is_no_op = in_f == 0 && out_f + 1 == total_frames;
    let is_tail_only = in_f == 0 && out_f + 1 < total_frames;

    let mut payload_total: u64 = 0;
    for e in &entries[in_f..=out_f] {
        payload_total = payload_total
            .saturating_add(meta.frame_hdr_size)
            .saturating_add(e.payload_len as u64)
            .saturating_add(e.gyro_bytes as u64);
    }
    let idx_bytes = 32u64 + (keep_frames as u64) * 16u64;
    let est_out_bytes = meta.header_size + payload_total + idx_bytes;
    let saved_bytes = orig_bytes.saturating_sub(est_out_bytes);
    let saved_pct = if orig_bytes > 0 {
        (saved_bytes as f64 / orig_bytes as f64) * 100.0
    } else {
        0.0
    };
    let fps = meta.fps().max(1.0);
    let keep_duration_sec = keep_frames as f64 / fps;

    TrimEstimate {
        in_frame: in_f,
        out_frame: out_f,
        keep_frames,
        total_frames,
        keep_duration_sec,
        orig_bytes,
        est_out_bytes,
        saved_bytes,
        saved_pct,
        is_tail_only,
        is_no_op,
    }
}

pub fn format_bytes_human(b: u64) -> String {
    const GIB: f64 = 1024.0 * 1024.0 * 1024.0;
    const MIB: f64 = 1024.0 * 1024.0;
    const KIB: f64 = 1024.0;
    let bf = b as f64;
    if bf >= GIB {
        format!("{:.2} GB", bf / GIB)
    } else if bf >= MIB {
        format!("{:.1} MB", bf / MIB)
    } else if bf >= KIB {
        format!("{:.0} KB", bf / KIB)
    } else {
        format!("{} B", b)
    }
}

pub fn start_trim_job(
    meta: SrawMetadata,
    entries: Vec<FrameEntry>,
    wav_path: Option<PathBuf>,
    in_frame: usize,
    out_frame: usize,
    mode: TrimSaveMode,
    allow_inplace_shift: bool,
) -> TrimJob {
    let cancel = Arc::new(AtomicBool::new(false));
    let est = estimate_trim(&meta, &entries, in_frame, out_frame);
    let progress = Arc::new(Mutex::new(TrimProgress {
        done_bytes: 0,
        total_bytes: est.est_out_bytes.max(1),
        done_frames: 0,
        total_frames: est.keep_frames,
        speed_mbps: 0.0,
        stage: "准备裁切...".to_string(),
    }));
    let result = Arc::new(Mutex::new(None));

    let cancel_c = Arc::clone(&cancel);
    let progress_c = Arc::clone(&progress);
    let result_c = Arc::clone(&result);

    let handle = thread::spawn(move || {
        let res = execute_trim(
            &meta,
            &entries,
            wav_path.as_deref(),
            in_frame,
            out_frame,
            mode,
            allow_inplace_shift,
            &cancel_c,
            &progress_c,
        );
        *result_c.lock() = Some(res);
    });

    TrimJob {
        mode,
        cancel,
        progress,
        result,
        handle: Some(handle),
    }
}

fn write_u32_le(b: &mut [u8], off: usize, v: u32) {
    b[off..off + 4].copy_from_slice(&v.to_le_bytes());
}

fn write_u64_le(b: &mut [u8], off: usize, v: u64) {
    b[off..off + 8].copy_from_slice(&v.to_le_bytes());
}

/// Advance BCD-packed SMPTE timecode (HH:MM:SS:FF) by `delta_frames`.
/// Follows SMPTE ST 12-3 half-timebase for HFR >= 100p (matching camera raw_rec_meta.h
/// and decode_rdc_raw.py), and preserves valid midnight 00:00:00:00.
fn advance_bcd_tc(tc_packed: u32, delta_frames: usize, fps_num: u32, fps_den: u32) -> u32 {
    if delta_frames == 0 {
        return tc_packed;
    }
    let decode_bcd = |byte: u8| -> Option<u64> {
        let hi = (byte >> 4) as u64;
        let lo = (byte & 0x0F) as u64;
        if hi < 10 && lo < 10 {
            Some(hi * 10 + lo)
        } else {
            None
        }
    };
    let den = fps_den.max(1) as u64;
    let raw_tb = ((fps_num as u64) + den / 2) / den;
    let raw_tb = raw_tb.max(1);
    let halved = raw_tb >= 100;
    let tb = if halved { (raw_tb / 2).max(1) } else { raw_tb };
    let step = if halved {
        (delta_frames / 2) as u64
    } else {
        delta_frames as u64
    };

    let hh_b = ((tc_packed >> 24) & 0xFF) as u8;
    let mm_b = ((tc_packed >> 16) & 0xFF) as u8;
    let ss_b = ((tc_packed >> 8) & 0xFF) as u8;
    let ff_raw = (tc_packed & 0xFF) as u8;
    // For tb > 30 (50p/60p), BCD tens digits 4..5 occupy bit 6 (0x40); use bit 7 (0x80) for DF flag.
    let (df_flag, ff_b) = if tb > 30 {
        (ff_raw & 0x80, ff_raw & 0x7F)
    } else {
        (ff_raw & 0x40, ff_raw & 0x3F)
    };

    let (Some(hh), Some(mm), Some(ss), Some(ff)) = (
        decode_bcd(hh_b),
        decode_bcd(mm_b),
        decode_bcd(ss_b),
        decode_bcd(ff_b),
    ) else {
        return tc_packed;
    };

    if hh >= 24 || mm >= 60 || ss >= 60 || ff >= tb {
        return tc_packed;
    }
    let (nhh, nmm, nss, nff) = if df_flag != 0 && (tb == 30 || tb == 60) {
        // SMPTE drop-frame arithmetic: drop 2 (30p) or 4 (60p) frame numbers at every minute not divisible by 10.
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
        (mins / 60, mins % 60, sub_rem / tb, sub_rem % tb)
    } else {
        let total = (((hh * 60 + mm) * 60 + ss) * tb + ff + step) % (24 * 3600 * tb);
        let nff = total % tb;
        let rem = total / tb;
        let nss = rem % 60;
        let nmm = (rem / 60) % 60;
        let nhh = (rem / 3600) % 24;
        (nhh, nmm, nss, nff)
    };
    let to_bcd = |v: u64| -> u32 { (((v / 10) << 4) | (v % 10)) as u32 };
    (to_bcd(nhh) << 24)
        | (to_bcd(nmm) << 16)
        | (to_bcd(nss) << 8)
        | (to_bcd(nff) | (df_flag as u32))
}

fn exact_audio_sample_for_frame(frame_idx: usize, sample_rate: u32, fps_num: u32, fps_den: u32) -> u64 {
    let fnum = (fps_num.max(1)) as u128;
    let fden = (fps_den.max(1)) as u128;
    (((frame_idx as u128) * (sample_rate as u128) * fden + (fnum / 2)) / fnum) as u64
}

fn build_index_block(entries: &[FrameEntry], tail_gyro: &[u8]) -> Vec<u8> {
    let mut idx_blob = Vec::with_capacity(entries.len() * 16 + tail_gyro.len());
    for e in entries {
        idx_blob.extend_from_slice(&e.file_offset.to_le_bytes());
        idx_blob.extend_from_slice(&e.payload_len.to_le_bytes());
        idx_blob.extend_from_slice(&e.gyro_bytes.to_le_bytes());
        idx_blob.push(e.gyro_slots);
        idx_blob.push(e.flags);
    }
    idx_blob.extend_from_slice(tail_gyro);
    let crc = fnv1a_64(&idx_blob);
    let mut out = Vec::with_capacity(32 + idx_blob.len());
    out.extend_from_slice(SRAW_INDX_MAGIC);
    out.extend_from_slice(&1u32.to_le_bytes()); // version = 1
    out.extend_from_slice(&(entries.len() as u32).to_le_bytes());
    out.extend_from_slice(&16u32.to_le_bytes()); // ent_sz = 16
    out.extend_from_slice(&(tail_gyro.len() as u32).to_le_bytes());
    out.extend_from_slice(&crc.to_le_bytes());
    out.extend_from_slice(&idx_blob);
    out
}

/// Walk variable-length P2 gyro records inside a byte slice (`28 + n_samples * 12`, aligned to 8 B).
/// Returns `(slot_count, sample_count, first_lmb_seq)`.
fn count_gyro_records(blob: &[u8]) -> (u32, u32, Option<u32>) {
    let mut pos = 0usize;
    let mut slots = 0u32;
    let mut samples = 0u32;
    let mut first_seq = None;
    while pos + P2_GYRO_HEADER_BYTES <= blob.len() {
        let n_samples = blob[pos + 20] as usize;
        let raw_len = P2_GYRO_HEADER_BYTES + n_samples * P2_GYRO_SAMPLE_BYTES;
        let rec_len = (raw_len + 7) & !7;
        if rec_len < P2_GYRO_HEADER_BYTES || pos + rec_len > blob.len() {
            break;
        }
        if first_seq.is_none() {
            first_seq = Some(u32::from_le_bytes([
                blob[pos],
                blob[pos + 1],
                blob[pos + 2],
                blob[pos + 3],
            ]));
        }
        slots = slots.saturating_add(1);
        samples = samples.saturating_add(n_samples as u32);
        pos += rec_len;
    }
    (slots, samples, first_seq)
}

fn probe_kept_gyro_stats(
    src_file: &File,
    frame_hdr_size: u64,
    keep: &[FrameEntry],
    tail_gyro: &[u8],
) -> (u32, u32, Option<u32>) {
    let mut total_slots: u32 = 0;
    let mut total_samples: u32 = 0;
    let mut first_seq: Option<u32> = None;
    let mut gbuf = Vec::new();
    for e in keep {
        if e.gyro_bytes == 0 {
            continue;
        }
        let gbytes = e.gyro_bytes as usize;
        if let Some(goff) = e
            .file_offset
            .checked_add(frame_hdr_size)
            .and_then(|s| s.checked_add(e.payload_len as u64))
        {
            gbuf.resize(gbytes, 0);
            if read_exact_at(src_file, goff, &mut gbuf).is_ok() {
                let (sl, smp, seq) = count_gyro_records(&gbuf);
                total_slots = total_slots.saturating_add(sl);
                total_samples = total_samples.saturating_add(smp);
                if first_seq.is_none() {
                    first_seq = seq;
                }
            }
        }
    }
    let (tail_slots, tail_samples, tail_seq) = count_gyro_records(tail_gyro);
    total_slots = total_slots.saturating_add(tail_slots);
    total_samples = total_samples.saturating_add(tail_samples);
    if first_seq.is_none() {
        first_seq = tail_seq;
    }
    (total_slots, total_samples, first_seq)
}

#[allow(clippy::too_many_arguments)]
fn patch_sraw_header(
    hdr: &mut [u8],
    keep_frames: usize,
    new_index_off: u64,
    new_tc: u32,
    new_bext_time_ref: u64,
    new_wav_name: Option<&str>,
    gyro_slots: u32,
    gyro_samples: u32,
    first_lmb_seq: Option<u32>,
) {
    if hdr.len() >= 48 {
        write_u64_le(hdr, 40, keep_frames as u64);
    }
    if hdr.len() >= 104 {
        write_u32_le(hdr, 100, new_tc);
    }
    if hdr.len() >= 112 {
        write_u64_le(hdr, 104, new_bext_time_ref);
    }
    if let Some(wname) = new_wav_name {
        if hdr.len() >= 240 {
            hdr[208..240].fill(0);
            let bytes = wname.as_bytes();
            let n = bytes.len().min(31);
            hdr[208..208 + n].copy_from_slice(&bytes[..n]);
        }
    }
    if hdr.len() >= 272 {
        write_u64_le(hdr, 264, new_index_off);
    }
    if hdr.len() >= 412 {
        write_u32_le(hdr, 400, gyro_slots);
        write_u32_le(hdr, 404, gyro_samples);
        if let Some(seq) = first_lmb_seq {
            write_u32_le(hdr, 408, seq);
        } else if gyro_slots == 0 {
            write_u32_le(hdr, 408, 0);
        }
    }
    // SRAW v3.1 STLV maintenance: preserve COPY_ON_TRIM TLVs, drop DROP_ON_TRIM TLVs,
    // mark recording_state = TRIMMED (2), and recompute bound_hdr_hash64 + stlv_crc64.
    if hdr.len() >= 4096 {
        let stlv = parse_stlv_header(hdr, hdr.len() as u64);
        if matches!(stlv.status, StlvStatus::Intact | StlvStatus::LegacyTrimmed) {
            let kept: Vec<_> = stlv
                .records
                .into_iter()
                .filter(|r| (r.flags & STLV_FLAG_DROP_ON_TRIM) == 0)
                .collect();
            let _ = pack_stlv_into_header(hdr, &kept, STLV_STATE_TRIMMED, stlv.seq_mode);
        }
    }
}

/// Guard against silent WAV overwrite when both SRAW and companion WAV carry non-zero `clip_uid`
/// and they disagree.
fn verify_companion_wav_uid(meta: &SrawMetadata, wav_path: &Path) -> Result<(), String> {
    if meta.clip_uid == 0 || !wav_path.exists() {
        return Ok(());
    }
    if let Some(bext) = probe_wav_bext(wav_path) {
        if let Some(w_uid) = bext.clip_uid {
            if w_uid != 0 && w_uid != meta.clip_uid {
                return Err(format!(
                    "伴随 WAV ({}) 的 BWF clip_uid ({:016x}) 与 SRAW ({:016x}) 不匹配，已拒绝静默裁切/覆盖以保护音频文件",
                    wav_path.file_name().and_then(|s| s.to_str()).unwrap_or("WAV"),
                    w_uid,
                    meta.clip_uid
                ));
            }
        }
    }
    Ok(())
}

fn unique_trim_path(src: &Path) -> PathBuf {
    let parent = src.parent().unwrap_or_else(|| Path::new("."));
    let stem = src
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("clip");
    let ext = src
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("SRAW");
    let first = parent.join(format!("{}_trim.{}", stem, ext));
    if !first.exists() {
        return first;
    }
    for i in 2..=999 {
        let cand = parent.join(format!("{}_trim{}.{}", stem, i, ext));
        if !cand.exists() {
            return cand;
        }
    }
    parent.join(format!("{}_trim_out.{}", stem, ext))
}

#[allow(clippy::too_many_arguments)]
pub fn execute_trim(
    meta: &SrawMetadata,
    entries: &[FrameEntry],
    wav_path: Option<&Path>,
    in_frame: usize,
    out_frame: usize,
    mode: TrimSaveMode,
    allow_inplace_shift: bool,
    cancel: &AtomicBool,
    progress: &Mutex<TrimProgress>,
) -> Result<TrimOutcome, String> {
    let t0 = Instant::now();
    let est = estimate_trim(meta, entries, in_frame, out_frame);
    if est.total_frames == 0 || est.keep_frames == 0 {
        return Err("无可裁切的帧数据".to_string());
    }
    if est.is_no_op {
        return Err("当前裁切区间与原片一致，请先拖动头部或尾部手柄".to_string());
    }

    if let Some(wp) = wav_path {
        verify_companion_wav_uid(meta, wp)?;
    }

    let in_f = est.in_frame;
    let out_f = est.out_frame;
    let keep = &entries[in_f..=out_f];
    let new_tc = advance_bcd_tc(meta.tc_packed, in_f, meta.fps_num, meta.fps_den);
    let keep_tail_gyro: &[u8] = if out_f + 1 == entries.len() {
        &meta.tail_gyro
    } else {
        &[]
    };
    let audio_sr = if meta.audio_sr > 0 { meta.audio_sr } else { 48000 };
    let start_audio_sample = exact_audio_sample_for_frame(in_f, audio_sr, meta.fps_num, meta.fps_den);
    let new_bext_time_ref = meta.bext_time_ref.saturating_add(start_audio_sample);

    // Read full original file header & collect kept gyro stats before any mutation
    let hdr_sz = meta.header_size as usize;
    let mut orig_hdr = vec![0u8; hdr_sz];
    let (gyro_slots, gyro_samples, first_lmb_seq) = {
        let src_file = File::open(&meta.path).map_err(|e| format!("无法打开源文件: {}", e))?;
        read_exact_at(&src_file, 0, &mut orig_hdr).map_err(|e| format!("读取文件头失败: {}", e))?;
        probe_kept_gyro_stats(&src_file, meta.frame_hdr_size, keep, keep_tail_gyro)
    };

    // ------------------------------------------------------------------
    // FAST PATH: OverwriteInPlace + Tail-Only (in_f == 0)
    // Zero extra disk space, instant truncate! Prepare companion WAV BEFORE
    // mutating the SRAW so a WAV failure never leaves SRAW/WAV split-brained.
    // ------------------------------------------------------------------
    if mode == TrimSaveMode::OverwriteInPlace && est.is_tail_only {
        {
            let mut p = progress.lock();
            p.stage = "极速裁尾：准备音轨并重写尾部索引...".to_string();
        }
        let Some(last) = keep.last() else { return Err("无有效保留帧".to_string()); };
        let new_index_off = last
            .file_offset
            .checked_add(meta.frame_hdr_size)
            .and_then(|s| s.checked_add(last.payload_len as u64))
            .and_then(|s| s.checked_add(last.gyro_bytes as u64))
            .ok_or_else(|| "裁切偏移量溢出".to_string())?;
        let idx_block = build_index_block(keep, keep_tail_gyro);
        let new_len = new_index_off
            .checked_add(idx_block.len() as u64)
            .ok_or_else(|| "裁切后文件大小溢出".to_string())?;

        // Stage companion WAV temp file FIRST before modifying the original SRAW
        let mut staged_wav: Option<(PathBuf, PathBuf, TempFileGuard)> = None;
        if let Some(wp) = wav_path {
            if wp.exists() {
                let tmp_w = append_os_suffix(wp, ".trimtmp");
                let guard = TempFileGuard::new(tmp_w.clone());
                trim_wav_file(wp, &tmp_w, in_f, out_f, meta.fps_num, meta.fps_den)
                    .map_err(|e| format!("同步裁切 WAV 失败: {}", e))?;
                staged_wav = Some((tmp_w, wp.to_path_buf(), guard));
            }
        }

        patch_sraw_header(
            &mut orig_hdr,
            keep.len(),
            new_index_off,
            new_tc,
            new_bext_time_ref,
            None,
            gyro_slots,
            gyro_samples,
            first_lmb_seq,
        );

        let mut f = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&meta.path)
            .map_err(|e| format!("无法以写入方式打开原文件（请先卸载虚拟盘）: {}", e))?;

        f.seek(SeekFrom::Start(new_index_off))
            .map_err(|e| format!("定位索引位置失败: {}", e))?;
        f.write_all(&idx_block)
            .map_err(|e| format!("写入新索引失败: {}", e))?;
        f.seek(SeekFrom::Start(0))
            .map_err(|e| format!("定位文件头失败: {}", e))?;
        f.write_all(&orig_hdr)
            .map_err(|e| format!("更新文件头失败: {}", e))?;
        f.set_len(new_len)
            .map_err(|e| format!("截断文件失败: {}", e))?;
        f.sync_all()
            .map_err(|e| format!("落盘同步失败: {}", e))?;

        let out_wav = if let Some((tmp_w, wp, mut guard)) = staged_wav {
            replace_file(&tmp_w, &wp).map_err(|e| format!("替换原 WAV 失败: {}", e))?;
            guard.disarm();
            Some(wp)
        } else {
            None
        };

        {
            let mut p = progress.lock();
            p.done_bytes = p.total_bytes;
            p.done_frames = keep.len();
            p.stage = "极速裁尾完成".to_string();
        }

        return Ok(TrimOutcome {
            output_sraw: meta.path.clone(),
            output_wav: out_wav.clone(),
            source_sraw: meta.path.clone(),
            source_wav: wav_path.map(|p| p.to_path_buf()),
            mode,
            tail_only_fast: true,
            kept_frames: keep.len(),
            out_bytes: new_len,
            saved_bytes: est.orig_bytes.saturating_sub(new_len),
            elapsed_sec: t0.elapsed().as_secs_f64(),
        });
    }

    // ------------------------------------------------------------------
    // IN-PLACE LEFT-SHIFT PATH (OverwriteInPlace + in_f > 0 + allow_inplace_shift)
    // Zero extra disk space when disk is nearly full.
    // ------------------------------------------------------------------
    if mode == TrimSaveMode::OverwriteInPlace && allow_inplace_shift {
        // Verify monotonic non-overlapping left shift BEFORE mutating any byte
        {
            let mut chk_dst = meta.header_size;
            for (idx, e) in keep.iter().enumerate() {
                if chk_dst > e.file_offset {
                    return Err(format!(
                        "原位前移校验失败（第 {} 帧目标偏移超过源偏移，已中止以保护原文件）",
                        idx
                    ));
                }
                let step = meta
                    .frame_hdr_size
                    .checked_add(e.payload_len as u64)
                    .and_then(|s| s.checked_add(e.gyro_bytes as u64))
                    .ok_or_else(|| "裁切偏移量溢出".to_string())?;
                chk_dst = chk_dst
                    .checked_add(step)
                    .ok_or_else(|| "裁切偏移量溢出".to_string())?;
            }
        }

        // Stage companion WAV BEFORE destructive in-place shift
        let mut staged_wav: Option<(PathBuf, PathBuf, TempFileGuard)> = None;
        if let Some(wp) = wav_path {
            if wp.exists() {
                let tmp_w = append_os_suffix(wp, ".trimtmp");
                let guard = TempFileGuard::new(tmp_w.clone());
                trim_wav_file(wp, &tmp_w, in_f, out_f, meta.fps_num, meta.fps_den)
                    .map_err(|e| format!("同步裁切 WAV 失败: {}", e))?;
                staged_wav = Some((tmp_w, wp.to_path_buf(), guard));
            }
        }

        let mut f = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&meta.path)
            .map_err(|e| format!("无法以写入方式打开原文件（请先卸载虚拟盘）: {}", e))?;

        let mut buf = vec![0u8; COPY_BUF_BYTES];
        let mut dst_off = meta.header_size;
        let mut new_entries = Vec::with_capacity(keep.len());
        let mut done_bytes = meta.header_size;

        for (idx, e) in keep.iter().enumerate() {
            // Once byte 0 of frame 0 is overwritten in place, never leave file half-shifted on cancel.
            if idx == 0 && cancel.load(Ordering::Relaxed) {
                return Err("已取消原位裁切（原文件未修改）".to_string());
            }
            let chunk_total = meta
                .frame_hdr_size
                .checked_add(e.payload_len as u64)
                .and_then(|s| s.checked_add(e.gyro_bytes as u64))
                .ok_or_else(|| "帧长度溢出".to_string())?;
            let mut copied = 0u64;
            let frame_dst_start = dst_off;
            while copied < chunk_total {
                let to_read = ((chunk_total - copied) as usize).min(buf.len());
                let src_off = e
                    .file_offset
                    .checked_add(copied)
                    .ok_or_else(|| "源偏移量溢出".to_string())?;
                read_exact_at(&f, src_off, &mut buf[..to_read])
                    .map_err(|err| format!("读取第 {} 帧失败: {}", idx, err))?;
                f.seek(SeekFrom::Start(dst_off))
                    .map_err(|err| format!("写入定位失败: {}", err))?;
                f.write_all(&buf[..to_read])
                    .map_err(|err| format!("写入第 {} 帧失败: {}", idx, err))?;
                dst_off = dst_off
                    .checked_add(to_read as u64)
                    .ok_or_else(|| "目标偏移量溢出".to_string())?;
                copied += to_read as u64;
                done_bytes += to_read as u64;
            }
            new_entries.push(FrameEntry {
                file_offset: frame_dst_start,
                payload_len: e.payload_len,
                gyro_bytes: e.gyro_bytes,
                gyro_slots: e.gyro_slots,
                flags: e.flags,
            });
            let elapsed = t0.elapsed().as_secs_f64().max(0.001);
            let mut p = progress.lock();
            p.done_bytes = done_bytes;
            p.done_frames = idx + 1;
            p.speed_mbps = (done_bytes as f64 / (1024.0 * 1024.0)) / elapsed;
            p.stage = format!("原位前移 {}/{} 帧（请勿中断）", idx + 1, keep.len());
        }

        let new_index_off = dst_off;
        let idx_block = build_index_block(&new_entries, keep_tail_gyro);
        let new_len = new_index_off
            .checked_add(idx_block.len() as u64)
            .ok_or_else(|| "裁切后文件大小溢出".to_string())?;
        patch_sraw_header(
            &mut orig_hdr,
            keep.len(),
            new_index_off,
            new_tc,
            new_bext_time_ref,
            None,
            gyro_slots,
            gyro_samples,
            first_lmb_seq,
        );

        f.seek(SeekFrom::Start(new_index_off))
            .map_err(|e| format!("定位索引失败: {}", e))?;
        f.write_all(&idx_block)
            .map_err(|e| format!("写入索引失败: {}", e))?;
        f.seek(SeekFrom::Start(0))
            .map_err(|e| format!("定位文件头失败: {}", e))?;
        f.write_all(&orig_hdr)
            .map_err(|e| format!("更新文件头失败: {}", e))?;
        f.set_len(new_len)
            .map_err(|e| format!("截断文件失败: {}", e))?;
        f.sync_all()
            .map_err(|e| format!("落盘同步失败: {}", e))?;

        let out_wav = if let Some((tmp_w, wp, mut guard)) = staged_wav {
            replace_file(&tmp_w, &wp).map_err(|e| format!("替换原 WAV 失败: {}", e))?;
            guard.disarm();
            Some(wp)
        } else {
            None
        };

        return Ok(TrimOutcome {
            output_sraw: meta.path.clone(),
            output_wav: out_wav,
            source_sraw: meta.path.clone(),
            source_wav: wav_path.map(|p| p.to_path_buf()),
            mode,
            tail_only_fast: false,
            kept_frames: keep.len(),
            out_bytes: new_len,
            saved_bytes: est.orig_bytes.saturating_sub(new_len),
            elapsed_sec: t0.elapsed().as_secs_f64(),
        });
    }

    // ------------------------------------------------------------------
    // SAFE STREAM COPY PATH: SaveAsNew (or crash-safe OverwriteInPlace via temp file)
    // ------------------------------------------------------------------
    let final_sraw = match mode {
        TrimSaveMode::SaveAsNew => unique_trim_path(&meta.path),
        TrimSaveMode::OverwriteInPlace => meta.path.clone(),
    };
    let write_sraw = match mode {
        TrimSaveMode::SaveAsNew => final_sraw.clone(),
        TrimSaveMode::OverwriteInPlace => append_os_suffix(&meta.path, ".trimtmp"),
    };

    let final_wav = wav_path.and_then(|wp| {
        if !wp.exists() {
            return None;
        }
        match mode {
            TrimSaveMode::SaveAsNew => {
                let stem = final_sraw.file_stem()?.to_string_lossy();
                let parent = final_sraw.parent().unwrap_or_else(|| Path::new("."));
                Some(parent.join(format!("{}.WAV", stem)))
            }
            TrimSaveMode::OverwriteInPlace => Some(wp.to_path_buf()),
        }
    });
    let new_wav_filename = final_wav
        .as_ref()
        .and_then(|p| p.file_name())
        .map(|s| s.to_string_lossy().to_string());

    // RAII guard ensures `dst` File is always dropped BEFORE `remove_file` (critical on Windows).
    let mut sraw_guard = TempFileGuard::new(write_sraw.clone());
    let new_len: u64 = {
        let src = File::open(&meta.path).map_err(|e| format!("无法打开源文件: {}", e))?;
        let mut dst = File::create(&write_sraw).map_err(|e| format!("无法创建目标文件: {}", e))?;

        // Write placeholder header
        dst.write_all(&orig_hdr)
            .map_err(|e| format!("写入文件头失败: {}", e))?;

        let mut buf = vec![0u8; COPY_BUF_BYTES];
        let mut dst_off = meta.header_size;
        let mut new_entries = Vec::with_capacity(keep.len());
        let mut done_bytes = meta.header_size;

        for (idx, e) in keep.iter().enumerate() {
            if cancel.load(Ordering::Relaxed) {
                return Err("已取消裁切".to_string());
            }
            let chunk_total = meta
                .frame_hdr_size
                .checked_add(e.payload_len as u64)
                .and_then(|s| s.checked_add(e.gyro_bytes as u64))
                .ok_or_else(|| "帧长度溢出".to_string())?;
            let frame_dst_start = dst_off;
            let mut copied = 0u64;
            while copied < chunk_total {
                if cancel.load(Ordering::Relaxed) {
                    return Err("已取消裁切".to_string());
                }
                let to_read = ((chunk_total - copied) as usize).min(buf.len());
                let src_off = e
                    .file_offset
                    .checked_add(copied)
                    .ok_or_else(|| "源偏移量溢出".to_string())?;
                read_exact_at(&src, src_off, &mut buf[..to_read])
                    .map_err(|err| format!("读取第 {} 帧失败: {}", idx, err))?;
                dst.write_all(&buf[..to_read])
                    .map_err(|err| format!("写入第 {} 帧失败（请检查剩余磁盘空间）: {}", idx, err))?;
                dst_off = dst_off
                    .checked_add(to_read as u64)
                    .ok_or_else(|| "目标偏移量溢出".to_string())?;
                copied += to_read as u64;
                done_bytes += to_read as u64;
            }
            new_entries.push(FrameEntry {
                file_offset: frame_dst_start,
                payload_len: e.payload_len,
                gyro_bytes: e.gyro_bytes,
                gyro_slots: e.gyro_slots,
                flags: e.flags,
            });
            let elapsed = t0.elapsed().as_secs_f64().max(0.001);
            let mut p = progress.lock();
            p.done_bytes = done_bytes;
            p.done_frames = idx + 1;
            p.speed_mbps = (done_bytes as f64 / (1024.0 * 1024.0)) / elapsed;
            p.stage = format!("无损拷贝 {}/{} 帧", idx + 1, keep.len());
        }

        let new_index_off = dst_off;
        let idx_block = build_index_block(&new_entries, keep_tail_gyro);
        let total_len = new_index_off
            .checked_add(idx_block.len() as u64)
            .ok_or_else(|| "裁切后文件大小溢出".to_string())?;

        dst.write_all(&idx_block)
            .map_err(|e| format!("写入尾部索引失败: {}", e))?;
        patch_sraw_header(
            &mut orig_hdr,
            keep.len(),
            new_index_off,
            new_tc,
            new_bext_time_ref,
            new_wav_filename.as_deref(),
            gyro_slots,
            gyro_samples,
            first_lmb_seq,
        );
        dst.seek(SeekFrom::Start(0))
            .map_err(|e| format!("回写文件头定位失败: {}", e))?;
        dst.write_all(&orig_hdr)
            .map_err(|e| format!("回写文件头失败: {}", e))?;
        dst.sync_all()
            .map_err(|e| format!("落盘同步失败: {}", e))?;
        total_len
    };

    // Stage companion WAV BEFORE replacing original SRAW so failures never leave split state
    let mut staged_wav: Option<(PathBuf, PathBuf, TempFileGuard)> = None;
    if let (Some(src_wp), Some(dst_wp)) = (wav_path, final_wav.as_ref()) {
        {
            let mut p = progress.lock();
            p.stage = "同步无损裁切 WAV 音轨...".to_string();
        }
        let tmp_w = if mode == TrimSaveMode::OverwriteInPlace {
            append_os_suffix(dst_wp, ".trimtmp")
        } else {
            dst_wp.clone()
        };
        let guard = TempFileGuard::new(tmp_w.clone());
        trim_wav_file(src_wp, &tmp_w, in_f, out_f, meta.fps_num, meta.fps_den)
            .map_err(|e| format!("同步裁切 WAV 失败: {}", e))?;
        staged_wav = Some((tmp_w, dst_wp.clone(), guard));
    }

    if mode == TrimSaveMode::OverwriteInPlace {
        replace_file(&write_sraw, &final_sraw).map_err(|e| {
            format!("替换原 SRAW 失败（请确认未被占用或已卸载虚拟盘）: {}", e)
        })?;
    }
    sraw_guard.disarm();

    let out_wav = if let Some((tmp_w, dst_wp, mut wav_guard)) = staged_wav {
        if mode == TrimSaveMode::OverwriteInPlace {
            replace_file(&tmp_w, &dst_wp).map_err(|e| format!("替换原 WAV 失败: {}", e))?;
        }
        wav_guard.disarm();
        Some(dst_wp)
    } else {
        None
    };

    // Copy sidecar JSON if SaveAsNew — clear stale in/out points so the new clip isn't trapped on frame N-1
    if mode == TrimSaveMode::SaveAsNew {
        let src_sc = sidecar_path_for(&meta.path);
        if src_sc.exists() {
            if let Some(mut sc) = ClipSidecar::load(&meta.path) {
                sc.in_point = None;
                sc.out_point = None;
                let _ = sc.save(&final_sraw);
            }
        }
    }

    {
        let mut p = progress.lock();
        p.done_bytes = p.total_bytes;
        p.done_frames = keep.len();
        p.stage = "裁切完成".to_string();
    }

    Ok(TrimOutcome {
        output_sraw: final_sraw,
        output_wav: out_wav,
        source_sraw: meta.path.clone(),
        source_wav: wav_path.map(|p| p.to_path_buf()),
        mode,
        tail_only_fast: false,
        kept_frames: keep.len(),
        out_bytes: new_len,
        saved_bytes: est.orig_bytes.saturating_sub(new_len),
        elapsed_sec: t0.elapsed().as_secs_f64(),
    })
}

fn replace_file(tmp: &Path, target: &Path) -> io::Result<()> {
    #[cfg(target_os = "windows")]
    {
        if target.exists() {
            let bak = append_os_suffix(target, ".trimbak");
            let _ = fs::remove_file(&bak);
            fs::rename(target, &bak)?;
            match fs::rename(tmp, target) {
                Ok(()) => {
                    let _ = fs::remove_file(&bak);
                    Ok(())
                }
                Err(e) => {
                    let _ = fs::rename(&bak, target);
                    Err(e)
                }
            }
        } else {
            fs::rename(tmp, target)
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        fs::rename(tmp, target)
    }
}

/// Lossless PCM/BWF WAV range extraction synced to `[in_frame..=out_frame]`.
/// Camera WAV files on disk are ALREADY frame-0 aligned by `raw_rec_audio.h`
/// (`sync_adjust_frames` at header +96 is diagnostic only — do NOT re-apply it).
/// Preserves the exact `fmt ` chunk (including WAVE_FORMAT_EXTENSIBLE) and BWF `bext`
/// chunk (advancing `TimeReference` at `bext+338` by `start_sample` and keeping 4096 B
/// sector alignment when `bext` is present).
pub fn trim_wav_file(
    src_path: &Path,
    dst_path: &Path,
    in_frame: usize,
    out_frame: usize,
    fps_num: u32,
    fps_den: u32,
) -> io::Result<()> {
    let mut f = File::open(src_path)?;
    let mut riff = [0u8; 12];
    f.read_exact(&mut riff)?;
    if &riff[0..4] != b"RIFF" || &riff[8..12] != b"WAVE" {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "Not a RIFF WAVE file"));
    }

    let mut fmt_body: Option<Vec<u8>> = None;
    let mut bext_body: Option<Vec<u8>> = None;
    let mut sample_rate: u32 = 48000;
    let mut block_align: u16 = 4;
    let mut data_off: u64 = 0;
    let mut data_size: u64 = 0;

    let file_len = f.metadata()?.len();
    let mut pos = 12u64;
    while pos.checked_add(8).is_some_and(|e| e <= file_len) {
        f.seek(SeekFrom::Start(pos))?;
        let mut chdr = [0u8; 8];
        f.read_exact(&mut chdr)?;
        let csize = u32::from_le_bytes([chdr[4], chdr[5], chdr[6], chdr[7]]) as u64;
        let body_pos = pos + 8;
        if &chdr[0..4] == b"fmt " && csize >= 16 && csize <= 4096 && body_pos + csize <= file_len {
            let mut body = vec![0u8; csize as usize];
            f.read_exact(&mut body)?;
            sample_rate = u32::from_le_bytes([body[4], body[5], body[6], body[7]]).max(1);
            block_align = u16::from_le_bytes([body[12], body[13]]).max(1);
            fmt_body = Some(body);
        } else if &chdr[0..4] == b"bext" && csize >= 346 && csize <= 65536 && body_pos + csize <= file_len {
            let mut body = vec![0u8; csize as usize];
            f.read_exact(&mut body)?;
            bext_body = Some(body);
        } else if &chdr[0..4] == b"data" {
            data_off = body_pos;
            let avail = file_len.saturating_sub(data_off);
            // Recover power-loss unclosed camera WAVs whose header data size is 0 or 0xFFFFFFFF
            if csize == 0 || csize == u32::MAX as u64 {
                data_size = avail;
                break;
            }
            data_size = csize.min(avail);
        }
        let step = 8u64.saturating_add(csize).saturating_add(csize & 1);
        let Some(next) = pos.checked_add(step) else {
            break;
        };
        if next <= pos {
            break;
        }
        pos = next;
    }

    let fmt_bytes = fmt_body.ok_or_else(|| {
        io::Error::new(io::ErrorKind::InvalidData, "WAV missing fmt chunk")
    })?;
    if data_off == 0 {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "WAV missing data chunk"));
    }

    let total_samples = data_size / (block_align as u64);
    let start_sample = exact_audio_sample_for_frame(in_frame, sample_rate, fps_num, fps_den)
        .min(total_samples);
    let end_sample = exact_audio_sample_for_frame(out_frame + 1, sample_rate, fps_num, fps_den)
        .clamp(start_sample, total_samples);
    let out_bytes = (end_sample - start_sample) * (block_align as u64);

    // Advance BWF TimeReference (+338, u64 LE) by start_sample if bext chunk is present
    if let Some(ref mut bext) = bext_body {
        let old_ref = u64::from_le_bytes([
            bext[338], bext[339], bext[340], bext[341], bext[342], bext[343], bext[344], bext[345],
        ]);
        let new_ref = old_ref.saturating_add(start_sample);
        bext[338..346].copy_from_slice(&new_ref.to_le_bytes());
    }

    // Build WAV header preserving fmt + optional bext (+ JUNK padding to 4096 B when BWF)
    let mut hdr = Vec::with_capacity(4096);
    hdr.extend_from_slice(b"RIFF");
    hdr.extend_from_slice(&0u32.to_le_bytes()); // RIFF size patched below
    hdr.extend_from_slice(b"WAVE");

    hdr.extend_from_slice(b"fmt ");
    hdr.extend_from_slice(&(fmt_bytes.len() as u32).to_le_bytes());
    hdr.extend_from_slice(&fmt_bytes);
    if fmt_bytes.len() & 1 == 1 {
        hdr.push(0);
    }

    if let Some(ref bext) = bext_body {
        hdr.extend_from_slice(b"bext");
        hdr.extend_from_slice(&(bext.len() as u32).to_le_bytes());
        hdr.extend_from_slice(bext);
        if bext.len() & 1 == 1 {
            hdr.push(0);
        }
        // Maintain 4096-byte sector alignment for BWF data start (matching camera raw_rec_audio.h)
        let needed_for_data_hdr = hdr.len() + 8;
        if needed_for_data_hdr + 8 <= 4096 {
            let junk_payload = 4096 - needed_for_data_hdr - 8;
            hdr.extend_from_slice(b"JUNK");
            hdr.extend_from_slice(&(junk_payload as u32).to_le_bytes());
            hdr.resize(hdr.len() + junk_payload, 0);
        }
    }

    let max_data_bytes = (u32::MAX as u64)
        .saturating_sub(hdr.len() as u64)
        .saturating_sub(8);
    let max_aligned_data = (max_data_bytes / (block_align as u64)) * (block_align as u64);
    if out_bytes > max_aligned_data {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Trimmed WAV exceeds 4 GiB RIFF limit",
        ));
    }
    let out_bytes_u32 = out_bytes as u32;
    hdr.extend_from_slice(b"data");
    hdr.extend_from_slice(&out_bytes_u32.to_le_bytes());
    let riff_size = ((hdr.len() as u64 - 8) + out_bytes) as u32;
    hdr[4..8].copy_from_slice(&riff_size.to_le_bytes());

    let mut out = File::create(dst_path)?;
    out.write_all(&hdr)?;

    f.seek(SeekFrom::Start(data_off + start_sample * (block_align as u64)))?;
    let mut rem = out_bytes_u32 as u64;
    let mut buf = vec![0u8; 1024 * 1024];
    while rem > 0 {
        let n = (rem as usize).min(buf.len());
        f.read_exact(&mut buf[..n])?;
        out.write_all(&buf[..n])?;
        rem -= n as u64;
    }
    out.sync_all()?;
    Ok(())
}

/// Move a file to OS Recycle Bin / Trash (falls back to remove_file if unavailable).
pub fn move_to_trash(path: &Path) -> Result<(), String> {
    if !path.exists() {
        return Ok(());
    }
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let ps_exe = std::env::var_os("SystemRoot")
            .map(PathBuf::from)
            .map(|r| r.join(r"System32\WindowsPowerShell\v1.0\powershell.exe"))
            .filter(|p| p.is_file())
            .unwrap_or_else(|| PathBuf::from("powershell.exe"));
        let status = std::process::Command::new(ps_exe)
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($env:SRAW_TRASH_PATH,'OnlyErrorDialogs','SendToRecycleBin')",
            ])
            .env("SRAW_TRASH_PATH", path.as_os_str())
            .creation_flags(CREATE_NO_WINDOW)
            .status();
        if let Ok(s) = status {
            if s.success() && !path.exists() {
                return Ok(());
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(s) = std::process::Command::new("osascript")
            .args([
                "-e",
                "on run argv",
                "-e",
                "tell application \"Finder\" to delete POSIX file (item 1 of argv)",
                "-e",
                "end run",
                "--",
            ])
            .arg(path)
            .status()
        {
            if s.success() && !path.exists() {
                return Ok(());
            }
        }
    }
    #[cfg(target_os = "linux")]
    {
        if let Ok(s) = std::process::Command::new("gio")
            .arg("trash")
            .arg("--")
            .arg(path)
            .status()
        {
            if s.success() && !path.exists() {
                return Ok(());
            }
        }
    }
    fs::remove_file(path).map_err(|e| format!("删除文件失败: {}", e))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sraw::parse_sraw;

    fn write_test_sraw(path: &Path, nframes: usize) {
        let w = 64u32;
        let h = 32u32;
        let hsz = 4096usize;
        let fhsz = 64usize;
        let frame_bytes = (w * h * 2) as usize;
        let mut hdr = vec![0u8; hsz];
        hdr[0..8].copy_from_slice(b"A7M4SRAW");
        write_u32_le(&mut hdr, 8, 3);
        write_u32_le(&mut hdr, 16, w);
        write_u32_le(&mut hdr, 20, h);
        write_u32_le(&mut hdr, 24, w);
        write_u32_le(&mut hdr, 28, h);
        write_u64_le(&mut hdr, 32, frame_bytes as u64);
        write_u64_le(&mut hdr, 40, nframes as u64);
        write_u32_le(&mut hdr, 48, 16);
        write_u32_le(&mut hdr, 52, 60000);
        write_u32_le(&mut hdr, 56, 1001);
        write_u32_le(&mut hdr, 64, hsz as u32);
        write_u32_le(&mut hdr, 68, fhsz as u32);
        write_u32_le(&mut hdr, 76, 512);
        write_u32_le(&mut hdr, 80, 65535);
        write_u32_le(&mut hdr, 84, 16);
        // tc = 01:00:00:00
        write_u32_le(&mut hdr, 100, 0x0100_0000);

        let mut entries = Vec::new();
        let mut off = hsz as u64;
        let mut body = Vec::new();
        for i in 0..nframes {
            let mut fh = vec![0u8; fhsz];
            write_u32_le(&mut fh, 0, crate::sraw::SRAW_FRAME_MAGIC);
            write_u32_le(&mut fh, 8, frame_bytes as u32);
            body.extend_from_slice(&fh);
            body.extend(std::iter::repeat((i as u8).wrapping_add(10)).take(frame_bytes));
            entries.push(FrameEntry {
                file_offset: off,
                payload_len: frame_bytes as u32,
                gyro_bytes: 0,
                gyro_slots: 0,
                flags: 0,
            });
            off += (fhsz + frame_bytes) as u64;
        }
        let idx = build_index_block(&entries, &[]);
        write_u64_le(&mut hdr, 264, off);
        let mut f = File::create(path).unwrap();
        f.write_all(&hdr).unwrap();
        f.write_all(&body).unwrap();
        f.write_all(&idx).unwrap();
    }

    #[test]
    fn test_smpte_st12_3_and_midnight_tc() {
        // Midnight 00:00:00:00 must advance (not freeze)
        assert_eq!(advance_bcd_tc(0x0000_0000, 30, 60000, 1001), 0x0000_0030);
        // 119.88p uses ST 12-3 half-timebase (tb=60, step=delta/2) -> never emits non-BCD >= 0x60
        assert_eq!(advance_bcd_tc(0x0100_0000, 120, 120000, 1001), 0x0100_0100);
        assert_eq!(advance_bcd_tc(0x0100_0000, 210, 120000, 1001), 0x0100_0145);
        // Drop-frame 29.97p: 00:00:59:29 + 1 frame -> 00:01:00:02 (skipping 00 and 01)
        assert_eq!(advance_bcd_tc(0x0000_5969, 1, 30000, 1001), 0x0001_0042);
        // 50p NDF frame 45 (0x45 has bit6=1 as tens=4) must advance to 0x46, not misread as DF!
        assert_eq!(advance_bcd_tc(0x0100_0145, 1, 50000, 1000), 0x0100_0146);
        // 59.94p DF (bit7=0x80): 00:00:59:59 DF (0xD9) + 1 -> 00:01:00:04 DF (0x84)
        assert_eq!(advance_bcd_tc(0x0000_59D9, 1, 60000, 1001), 0x0001_0084);
    }

    #[test]
    fn test_variable_length_gyro_record_counting() {
        // Record 0: 20 samples -> 28 + 240 = 268 -> aligned 272 B, seq = 0x100
        let mut blob = vec![0u8; 272 + 512];
        blob[0..4].copy_from_slice(&0x100u32.to_le_bytes());
        blob[20] = 20;
        // Record 1: 40 samples -> 28 + 480 = 508 -> aligned 512 B, seq = 0x101
        blob[272..276].copy_from_slice(&0x101u32.to_le_bytes());
        blob[272 + 20] = 40;
        let (slots, samples, first_seq) = count_gyro_records(&blob);
        assert_eq!(slots, 2);
        assert_eq!(samples, 60);
        assert_eq!(first_seq, Some(0x100));
    }

    #[test]
    fn test_trim_save_as_new_and_tail_fast_and_inplace() {
        let dir = std::env::temp_dir().join("sraw_trim_unit_test");
        let _ = fs::create_dir_all(&dir);
        let src = dir.join("clip_test.SRAW");
        let _ = fs::remove_file(&src);
        let _ = fs::remove_file(dir.join("clip_test_trim.SRAW"));
        write_test_sraw(&src, 10);

        let (meta, entries) = parse_sraw(&src).unwrap();
        assert_eq!(entries.len(), 10);
        assert!(meta.used_index);

        let cancel = AtomicBool::new(false);
        let prog = Mutex::new(TrimProgress {
            done_bytes: 0,
            total_bytes: 1,
            done_frames: 0,
            total_frames: 1,
            speed_mbps: 0.0,
            stage: String::new(),
        });

        // 1. SaveAsNew [2..=6] -> 5 frames
        let out1 = execute_trim(&meta, &entries, None, 2, 6, TrimSaveMode::SaveAsNew, false, &cancel, &prog).unwrap();
        assert_eq!(out1.kept_frames, 5);
        let (m1, e1) = parse_sraw(&out1.output_sraw).unwrap();
        assert!(m1.used_index);
        assert_eq!(e1.len(), 5);
        assert_eq!(m1.tc_packed, 0x0100_0002);

        // Verify frame 0 payload of trimmed clip equals original frame 2 payload (byte = 12)
        let f1 = File::open(&out1.output_sraw).unwrap();
        let mut b = [0u8; 4];
        read_exact_at(&f1, e1[0].file_offset + m1.frame_hdr_size, &mut b).unwrap();
        assert_eq!(b, [12, 12, 12, 12]);

        // 2. Tail-only fast overwrite [0..=4] on out1 -> 3 frames? No, [0..=2] -> 3 frames
        let out2 = execute_trim(&m1, &e1, None, 0, 2, TrimSaveMode::OverwriteInPlace, false, &cancel, &prog).unwrap();
        assert!(out2.tail_only_fast);
        let (m2, e2) = parse_sraw(&out2.output_sraw).unwrap();
        assert!(m2.used_index);
        assert_eq!(e2.len(), 3);

        // 3. In-place left-shift overwrite [1..=2] -> 2 frames
        let out3 = execute_trim(&m2, &e2, None, 1, 2, TrimSaveMode::OverwriteInPlace, true, &cancel, &prog).unwrap();
        assert!(!out3.tail_only_fast);
        let (m3, e3) = parse_sraw(&out3.output_sraw).unwrap();
        assert!(m3.used_index);
        assert_eq!(e3.len(), 2);
        let f3 = File::open(&out3.output_sraw).unwrap();
        read_exact_at(&f3, e3[0].file_offset + m3.frame_hdr_size, &mut b).unwrap();
        assert_eq!(b, [13, 13, 13, 13]);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_trim_stlv_preservation_and_wav_uid_guard() {
        use crate::sraw::{
            pack_stlv_into_header, StlvRecord, StlvStatus, STLV_FLAG_DROP_ON_TRIM,
            STLV_SEQ_HW_VFC_SKIP, STLV_STATE_SEALED, STLV_STATE_TRIMMED, STLV_TAG_HLTH,
            STLV_TAG_TCMX,
        };

        let dir = std::env::temp_dir().join(format!("sraw_trim_stlv_uid_{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let src = dir.join("clip_uid.SRAW");
        let wav_bad = dir.join("clip_uid.WAV");
        write_test_sraw(&src, 6);

        // Inject clip_uid + v3.1 STLV (TCMX COPY + HLTH DROP) into src header
        let mut raw = fs::read(&src).unwrap();
        let sraw_uid = 0x1122_3344_5566_7788u64;
        write_u64_le(&mut raw, 364, sraw_uid);
        let recs = vec![
            StlvRecord { tag: STLV_TAG_TCMX, flags: 0, data: vec![1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0] },
            StlvRecord { tag: STLV_TAG_HLTH, flags: STLV_FLAG_DROP_ON_TRIM, data: vec![0x55; 24] },
        ];
        pack_stlv_into_header(&mut raw[..4096], &recs, STLV_STATE_SEALED, STLV_SEQ_HW_VFC_SKIP).unwrap();
        fs::write(&src, &raw).unwrap();

        // Write a minimal BWF WAV with a DIFFERENT clip_uid at bext+288
        let mut whdr = vec![0u8; 4096];
        whdr[0..4].copy_from_slice(b"RIFF");
        write_u32_le(&mut whdr, 4, 4096 - 8 + 16);
        whdr[8..12].copy_from_slice(b"WAVE");
        whdr[12..16].copy_from_slice(b"fmt ");
        write_u32_le(&mut whdr, 16, 16);
        whdr[20] = 1;
        whdr[22] = 2;
        write_u32_le(&mut whdr, 24, 48000);
        write_u32_le(&mut whdr, 28, 192000);
        whdr[32] = 4;
        whdr[34] = 16;
        whdr[36..40].copy_from_slice(b"bext");
        write_u32_le(&mut whdr, 40, 602);
        let bad_ref = b"clip_uid_9999888877776666";
        whdr[44 + 288..44 + 288 + bad_ref.len()].copy_from_slice(bad_ref);
        whdr[646..650].copy_from_slice(b"JUNK");
        write_u32_le(&mut whdr, 650, 3434);
        whdr[4088..4092].copy_from_slice(b"data");
        write_u32_le(&mut whdr, 4092, 16);
        whdr.extend_from_slice(&[0u8; 16]);
        fs::write(&wav_bad, &whdr).unwrap();

        let (meta, entries) = parse_sraw(&src).unwrap();
        assert_eq!(meta.clip_uid, sraw_uid);
        assert_eq!(meta.stlv.status, StlvStatus::Intact);
        assert_eq!(meta.stlv.records.len(), 2);

        let cancel = AtomicBool::new(false);
        let prog = Mutex::new(TrimProgress {
            done_bytes: 0, total_bytes: 1, done_frames: 0, total_frames: 1,
            speed_mbps: 0.0, stage: String::new(),
        });

        // 1. Mismatched WAV clip_uid must be rejected cleanly before mutating any file
        let err = execute_trim(&meta, &entries, Some(&wav_bad), 1, 4, TrimSaveMode::OverwriteInPlace, false, &cancel, &prog);
        assert!(err.is_err());

        // 2. Trimming without mismatched WAV produces a valid v3.1 STLV header (TRIMMED, HLTH dropped, TCMX kept)
        let out = execute_trim(&meta, &entries, None, 1, 4, TrimSaveMode::SaveAsNew, false, &cancel, &prog).unwrap();
        let (m_out, _) = parse_sraw(&out.output_sraw).unwrap();
        assert_eq!(m_out.stlv.status, StlvStatus::Intact);
        assert_eq!(m_out.stlv.recording_state, STLV_STATE_TRIMMED);
        assert_eq!(m_out.stlv.seq_mode, STLV_SEQ_HW_VFC_SKIP);
        assert_eq!(m_out.stlv.records.len(), 1);
        assert_eq!(m_out.stlv.records[0].tag, STLV_TAG_TCMX);

        let _ = fs::remove_dir_all(&dir);
    }
}
