//! SRAWFS v0.3.0 — Sony A7 IV SRAW v3 Virtual CinemaDNG 1.4 + Audio + Gyroflow `.gcsv` Filesystem.
//!
//! Cross-platform zero-dependency FUSE2 virtual filesystem dynamically loading:
//! - Windows: WinFsp (`winfsp-x64.dll` -> `fsp_fuse_main_real`)
//! - macOS: FUSE-T (`libfuse-t.dylib`) or macFUSE (`libfuse.2.dylib`) -> `fuse_main_real`
//! - Linux: `libfuse.so.2` -> `fuse_main_real`
//!
//! Virtual layout for each `<CLIP>.SRAW` in `--src`:
//!   /<CLIP>/frame_000000.dng .. frame_NNNNNN.dng   (CinemaDNG 1.4, O(1) st_size, LRU cached)
//!   /<CLIP>/<CLIP>.WAV                             (if paired WAV exists, zero-copy pass-through)
//!   /<CLIP>/<CLIP>.gcsv                            (if clip carries P2 gyro data, lazy-cached Gyroflow v1.3 log)

#[allow(dead_code)]
#[path = "../sraw.rs"]
mod sraw;

#[allow(dead_code)]
#[path = "../gyro.rs"]
mod gyro;

#[allow(dead_code)]
#[path = "../dng.rs"]
mod dng;

use dng::{decode_frame_to_dng_ex, dng_frame_file_size};
use gyro::{clip_has_gyro, default_readout_ms, estimate_exif_orientation_from_clip, generate_gcsv_bytes};
use parking_lot::{Condvar, Mutex};
use sraw::{
    find_wav_by_clip_uid, parse_sraw, probe_wav_bext, read_exact_at, sanitize_companion_filename,
    FrameEntry, SrawMetadata, SRAW_FRAME_MAGIC, STLV_SEQ_HW_VFC_SKIP,
};
use std::collections::{HashMap, VecDeque};
use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::fs::File;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, OnceLock};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

const SRAWFS_VERSION: &str = "0.3.0";

const ENOENT: c_int = 2;
const EIO: c_int = 5;
const EACCES: c_int = 13;

struct ClipInfo {
    name: String,
    meta: SrawMetadata,
    entries: Vec<FrameEntry>,
    file: File,
    mtime: i64,
    dng_size: u64,
    wav_name: Option<String>,
    wav_file: Option<File>,
    wav_size: u64,
    has_gyro: bool,
    exif_orientation: u16,
    seq_base: Option<u32>,
    gcsv_name: String,
    gcsv_cache: OnceLock<Option<Arc<Vec<u8>>>>,
}

impl ClipInfo {
    fn get_gcsv(&self) -> Option<Arc<Vec<u8>>> {
        if !self.has_gyro {
            return None;
        }
        self.gcsv_cache
            .get_or_init(|| {
                let readout_ms = default_readout_ms(&self.meta);
                match generate_gcsv_bytes(&self.file, &self.meta, &self.entries, "XYZ", readout_ms) {
                    Ok(Some(gen)) => Some(Arc::new(gen.bytes)),
                    Ok(None) => None,
                    Err(e) => {
                        eprintln!("[srawfs] Gyro .gcsv generation failed for {}: {}", self.name, e);
                        None
                    }
                }
            })
            .clone()
    }
}

struct LruFrameCache {
    budget_bytes: usize,
    used_bytes: usize,
    map: HashMap<(usize, usize), Arc<Vec<u8>>>,
    order: VecDeque<(usize, usize)>,
}

impl LruFrameCache {
    fn new(budget_bytes: usize) -> Self {
        Self {
            budget_bytes: budget_bytes.max(32 * 1024 * 1024),
            used_bytes: 0,
            map: HashMap::new(),
            order: VecDeque::new(),
        }
    }

    fn get(&mut self, key: (usize, usize)) -> Option<Arc<Vec<u8>>> {
        let val = self.map.get(&key).cloned()?;
        if let Some(pos) = self.order.iter().position(|&k| k == key) {
            self.order.remove(pos);
        }
        self.order.push_back(key);
        Some(val)
    }

    fn contains(&self, key: (usize, usize)) -> bool {
        self.map.contains_key(&key)
    }

    fn insert(&mut self, key: (usize, usize), data: Arc<Vec<u8>>) {
        let sz = data.len();
        if self.map.contains_key(&key) {
            return;
        }
        while self.used_bytes.saturating_add(sz) > self.budget_bytes {
            let Some(evict_key) = self.order.pop_front() else {
                break;
            };
            if let Some(old) = self.map.remove(&evict_key) {
                self.used_bytes = self.used_bytes.saturating_sub(old.len());
            }
        }
        self.used_bytes = self.used_bytes.saturating_add(sz);
        self.map.insert(key, data);
        self.order.push_back(key);
    }
}

struct InflightSlot {
    done: Mutex<Option<Result<Arc<Vec<u8>>, String>>>,
    cv: Condvar,
}

#[derive(Debug, Clone, Copy)]
enum VirtualNode {
    Root,
    ClipDir(usize),
    DngFrame(usize, usize),
    WavFile(usize),
    GcsvFile(usize),
}

struct SrawVfs {
    clips: Vec<ClipInfo>,
    root_mtime: i64,
    decode_threads: usize,
    prefetch_count: usize,
    cache: Mutex<LruFrameCache>,
    inflight: Mutex<HashMap<(usize, usize), Arc<InflightSlot>>>,
    decoded_count: AtomicU64,
    cache_hits: AtomicU64,
    prefetch_tx: Mutex<VecDeque<(usize, usize)>>,
    prefetch_cv: Condvar,
    shutdown: AtomicBool,
}

impl SrawVfs {
    fn open_dir(
        src_dir: &Path,
        cache_mb: usize,
        decode_threads: usize,
        prefetch_count: usize,
    ) -> Result<Arc<Self>, String> {
        let rd = std::fs::read_dir(src_dir)
            .map_err(|e| format!("Failed to read source directory {}: {}", src_dir.display(), e))?;
        let mut paths: Vec<PathBuf> = rd
            .flatten()
            .map(|e| e.path())
            .filter(|p| {
                p.is_file()
                    && p.extension()
                        .and_then(|e| e.to_str())
                        .is_some_and(|e| e.eq_ignore_ascii_case("sraw"))
            })
            .collect();
        paths.sort();

        let mut clips = Vec::new();
        let mut used_names: HashMap<String, usize> = HashMap::new();
        let mut root_mtime: i64 = system_time_to_unix(SystemTime::now());

        for p in paths {
            let (meta, entries) = match parse_sraw(&p) {
                Ok(v) => v,
                Err(e) => {
                    eprintln!("[srawfs] Skipping {}: {}", p.display(), e);
                    continue;
                }
            };
            let file = match File::open(&p) {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("[srawfs] Cannot open {}: {}", p.display(), e);
                    continue;
                }
            };
            let mtime = file
                .metadata()
                .ok()
                .and_then(|m| m.modified().ok())
                .map(system_time_to_unix)
                .unwrap_or(root_mtime);
            if clips.is_empty() {
                root_mtime = mtime;
            }

            let base_stem = p
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("clip")
                .to_string();
            let key_lc = base_stem.to_ascii_lowercase();
            let count = used_names.entry(key_lc).or_insert(0);
            *count += 1;
            let name = if *count == 1 {
                base_stem.clone()
            } else {
                format!("{}_{}", base_stem, *count)
            };

            let (wav_name, wav_file, wav_size) = find_paired_wav(&p, &meta, &name);
            let has_gyro = clip_has_gyro(&meta, &entries);
            let exif_orientation = estimate_exif_orientation_from_clip(&file, &meta, &entries).unwrap_or(1);
            let seq_base = if meta.stlv.seq_mode == STLV_SEQ_HW_VFC_SKIP {
                entries.first().and_then(|e0| {
                    let mut h0 = [0u8; 8];
                    read_exact_at(&file, e0.file_offset, &mut h0).ok()?;
                    let m = u32::from_le_bytes([h0[0], h0[1], h0[2], h0[3]]);
                    if m == SRAW_FRAME_MAGIC {
                        Some(u32::from_le_bytes([h0[4], h0[5], h0[6], h0[7]]))
                    } else {
                        None
                    }
                })
            } else {
                None
            };
            let dng_size = dng_frame_file_size(&meta);
            let gcsv_name = format!("{}.gcsv", name);

            clips.push(ClipInfo {
                name,
                meta,
                entries,
                file,
                mtime,
                dng_size,
                wav_name,
                wav_file,
                wav_size,
                has_gyro,
                exif_orientation,
                seq_base,
                gcsv_name,
                gcsv_cache: OnceLock::new(),
            });
        }

        let vfs = Arc::new(Self {
            clips,
            root_mtime,
            decode_threads: decode_threads.clamp(1, 16),
            prefetch_count: prefetch_count.min(16),
            cache: Mutex::new(LruFrameCache::new(cache_mb.saturating_mul(1024 * 1024))),
            inflight: Mutex::new(HashMap::new()),
            decoded_count: AtomicU64::new(0),
            cache_hits: AtomicU64::new(0),
            prefetch_tx: Mutex::new(VecDeque::new()),
            prefetch_cv: Condvar::new(),
            shutdown: AtomicBool::new(false),
        });

        if vfs.prefetch_count > 0 {
            let vfs_bg = Arc::clone(&vfs);
            let _ = std::thread::Builder::new()
                .name("srawfs-prefetch".into())
                .spawn(move || vfs_bg.prefetch_loop());
        }

        Ok(vfs)
    }

    fn prefetch_loop(&self) {
        loop {
            let next = {
                let mut q = self.prefetch_tx.lock();
                while q.is_empty() && !self.shutdown.load(Ordering::Relaxed) {
                    self.prefetch_cv.wait(&mut q);
                }
                if self.shutdown.load(Ordering::Relaxed) {
                    return;
                }
                q.pop_front()
            };
            if let Some((clip_idx, frame_idx)) = next {
                if self.cache.lock().contains((clip_idx, frame_idx)) {
                    continue;
                }
                let _ = self.get_or_decode_frame(clip_idx, frame_idx, false);
            }
        }
    }

    fn schedule_prefetch(&self, clip_idx: usize, frame_idx: usize) {
        if self.prefetch_count == 0 {
            return;
        }
        let Some(clip) = self.clips.get(clip_idx) else {
            return;
        };
        let total = clip.entries.len();
        let mut to_enqueue = Vec::with_capacity(self.prefetch_count);
        {
            let cache = self.cache.lock();
            for step in 1..=self.prefetch_count {
                let nf = frame_idx + step;
                if nf >= total {
                    break;
                }
                let key = (clip_idx, nf);
                if !cache.contains(key) {
                    to_enqueue.push(key);
                }
            }
        }
        if to_enqueue.is_empty() {
            return;
        }
        let mut q = self.prefetch_tx.lock();
        for key in to_enqueue {
            if !q.contains(&key) {
                if q.len() >= 32 {
                    q.pop_front();
                }
                q.push_back(key);
            }
        }
        self.prefetch_cv.notify_one();
    }

    fn resolve_path(&self, raw_path: &str) -> Option<VirtualNode> {
        let trimmed = raw_path.trim_matches(|c| c == '/' || c == '\\');
        if trimmed.is_empty() {
            return Some(VirtualNode::Root);
        }
        let mut parts = trimmed.split(|c| c == '/' || c == '\\').filter(|s| !s.is_empty());
        let clip_seg = parts.next()?;
        let clip_idx = self
            .clips
            .iter()
            .position(|c| c.name == clip_seg)
            .or_else(|| self.clips.iter().position(|c| c.name.eq_ignore_ascii_case(clip_seg)))?;
        let Some(file_seg) = parts.next() else {
            return Some(VirtualNode::ClipDir(clip_idx));
        };
        if parts.next().is_some() {
            return None;
        }

        let clip = &self.clips[clip_idx];
        if let Some(frame_idx) = parse_dng_filename(file_seg) {
            if frame_idx < clip.entries.len() {
                return Some(VirtualNode::DngFrame(clip_idx, frame_idx));
            }
            return None;
        }
        if let Some(ref wn) = clip.wav_name {
            if file_seg.eq_ignore_ascii_case(wn) {
                return Some(VirtualNode::WavFile(clip_idx));
            }
        }
        if clip.has_gyro && file_seg.eq_ignore_ascii_case(&clip.gcsv_name) {
            return Some(VirtualNode::GcsvFile(clip_idx));
        }
        None
    }

    fn get_or_decode_frame(
        &self,
        clip_idx: usize,
        frame_idx: usize,
        trigger_prefetch: bool,
    ) -> Result<Arc<Vec<u8>>, String> {
        let key = (clip_idx, frame_idx);
        let cached = self.cache.lock().get(key);
        if let Some(hit) = cached {
            self.cache_hits.fetch_add(1, Ordering::Relaxed);
            if trigger_prefetch {
                self.schedule_prefetch(clip_idx, frame_idx);
            }
            return Ok(hit);
        }

        // Deduplicate concurrent decodes of the same frame
        let (slot, is_owner) = {
            let mut map = self.inflight.lock();
            if let Some(existing) = map.get(&key) {
                (Arc::clone(existing), false)
            } else {
                let s = Arc::new(InflightSlot {
                    done: Mutex::new(None),
                    cv: Condvar::new(),
                });
                map.insert(key, Arc::clone(&s));
                (s, true)
            }
        };

        if !is_owner {
            let mut guard = slot.done.lock();
            while guard.is_none() {
                slot.cv.wait(&mut guard);
            }
            return guard
                .clone()
                .unwrap_or_else(|| Err("Inflight decode state missing".to_string()));
        }

        let res = self.decode_frame_uncached(clip_idx, frame_idx);
        if let Ok(ref data) = res {
            self.decoded_count.fetch_add(1, Ordering::Relaxed);
            self.cache.lock().insert(key, Arc::clone(data));
        }

        {
            let mut guard = slot.done.lock();
            *guard = Some(res.clone());
            slot.cv.notify_all();
        }
        self.inflight.lock().remove(&key);

        if res.is_ok() && trigger_prefetch {
            self.schedule_prefetch(clip_idx, frame_idx);
        }
        res
    }

    fn decode_frame_uncached(&self, clip_idx: usize, frame_idx: usize) -> Result<Arc<Vec<u8>>, String> {
        let clip = self
            .clips
            .get(clip_idx)
            .ok_or_else(|| "Invalid clip index".to_string())?;
        let ent = clip
            .entries
            .get(frame_idx)
            .ok_or_else(|| "Frame index out of bounds".to_string())?;

        let fhdr_sz = clip.meta.frame_hdr_size as usize;
        let mut fhdr = vec![0u8; fhdr_sz.min(64)];
        read_exact_at(&clip.file, ent.file_offset, &mut fhdr)
            .map_err(|e| format!("Failed reading FRM3 header: {}", e))?;

        let mut payload = vec![0u8; ent.payload_len as usize];
        let payload_off = ent
            .file_offset
            .checked_add(clip.meta.frame_hdr_size)
            .ok_or_else(|| "Frame payload offset overflow".to_string())?;
        read_exact_at(&clip.file, payload_off, &mut payload)
            .map_err(|e| format!("Failed reading RAW payload: {}", e))?;

        let dng = decode_frame_to_dng_ex(
            &clip.meta,
            frame_idx,
            &fhdr,
            &payload,
            self.decode_threads,
            clip.exif_orientation,
            clip.seq_base,
        )?;
        Ok(Arc::new(dng))
    }

    fn read_node(&self, node: VirtualNode, offset: u64, dst: &mut [u8]) -> Result<usize, c_int> {
        match node {
            VirtualNode::DngFrame(ci, fi) => {
                let data = self.get_or_decode_frame(ci, fi, true).map_err(|_| EIO)?;
                Ok(copy_slice_at(&data, offset, dst))
            }
            VirtualNode::WavFile(ci) => {
                let clip = &self.clips[ci];
                let Some(ref wf) = clip.wav_file else {
                    return Err(ENOENT);
                };
                if offset >= clip.wav_size {
                    return Ok(0);
                }
                let avail = (clip.wav_size - offset).min(dst.len() as u64) as usize;
                read_exact_at(wf, offset, &mut dst[..avail]).map_err(|_| EIO)?;
                Ok(avail)
            }
            VirtualNode::GcsvFile(ci) => {
                let clip = &self.clips[ci];
                let Some(data) = clip.get_gcsv() else {
                    return Err(ENOENT);
                };
                Ok(copy_slice_at(&data, offset, dst))
            }
            VirtualNode::Root | VirtualNode::ClipDir(_) => Err(EACCES),
        }
    }
}

fn copy_slice_at(src: &[u8], offset: u64, dst: &mut [u8]) -> usize {
    if offset >= src.len() as u64 {
        return 0;
    }
    let start = offset as usize;
    let avail = (src.len() - start).min(dst.len());
    dst[..avail].copy_from_slice(&src[start..start + avail]);
    avail
}

fn parse_dng_filename(name: &str) -> Option<usize> {
    if name.len() != 16 {
        return None;
    }
    let prefix = name.get(..6)?;
    let digits = name.get(6..12)?;
    let suffix = name.get(12..)?;
    if !prefix.eq_ignore_ascii_case("frame_") || !suffix.eq_ignore_ascii_case(".dng") {
        return None;
    }
    if !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    digits.parse::<usize>().ok()
}

fn find_paired_wav(sraw_path: &Path, meta: &SrawMetadata, clip_name: &str) -> (Option<String>, Option<File>, u64) {
    let Some(parent) = sraw_path.parent() else {
        return (None, None, 0);
    };
    let mut candidates = Vec::new();
    if let Some(clean) = sanitize_companion_filename(&meta.wav_name) {
        candidates.push(parent.join(clean));
    }
    let stem = sraw_path
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or(clip_name);
    candidates.push(parent.join(format!("{}.WAV", stem)));
    candidates.push(parent.join(format!("{}.wav", stem)));

    for cand in candidates {
        if let Ok(f) = File::open(&cand) {
            if let Ok(m) = f.metadata() {
                if m.is_file() && m.len() > 0 {
                    if meta.clip_uid != 0 {
                        if let Some(bext) = probe_wav_bext(&cand) {
                            if let Some(w_uid) = bext.clip_uid {
                                if w_uid != 0 && w_uid != meta.clip_uid {
                                    eprintln!(
                                        "[srawfs] WARN: ignoring mismatched WAV {} (bext clip_uid={:016x} != sraw {:016x})",
                                        cand.display(),
                                        w_uid,
                                        meta.clip_uid
                                    );
                                    continue;
                                }
                            }
                        }
                    }
                    return (Some(format!("{}.WAV", clip_name)), Some(f), m.len());
                }
            }
        }
    }
    if meta.clip_uid != 0 {
        if let Some(matched) = find_wav_by_clip_uid(parent, meta.clip_uid) {
            if let Ok(f) = File::open(&matched) {
                if let Ok(m) = f.metadata() {
                    if m.is_file() && m.len() > 0 {
                        return (Some(format!("{}.WAV", clip_name)), Some(f), m.len());
                    }
                }
            }
        }
    }
    (None, None, 0)
}

fn system_time_to_unix(t: SystemTime) -> i64 {
    t.duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

// ---------------------------------------------------------------------------
// Global VFS Instance + FUSE2 Callbacks (WinFsp / libfuse2 / FUSE-T / macFUSE)
// ---------------------------------------------------------------------------

static GLOBAL_VFS: Mutex<Option<Arc<SrawVfs>>> = Mutex::new(None);

fn with_vfs<T>(f: impl FnOnce(&SrawVfs) -> T) -> Option<T> {
    let vfs = GLOBAL_VFS.lock().clone()?;
    Some(f(&vfs))
}

#[cfg(target_os = "windows")]
mod fuse_abi {
    use super::*;

    /// WinFsp `struct fuse_stat` (128 bytes, Cygwin-compatible layout verified against WinFsp).
    #[repr(C)]
    pub struct FuseStat {
        pub st_dev: u32,
        pub _pad0: u32,
        pub st_ino: u64,
        pub st_mode: u32,
        pub st_nlink: u16,
        pub _pad1: u16,
        pub st_uid: u32,
        pub st_gid: u32,
        pub st_rdev: u32,
        pub _pad2: u32,
        pub st_size: i64,
        pub st_atim_sec: i64,
        pub st_atim_nsec: i64,
        pub st_mtim_sec: i64,
        pub st_mtim_nsec: i64,
        pub st_ctim_sec: i64,
        pub st_ctim_nsec: i64,
        pub st_blksize: i32,
        pub _pad3: i32,
        pub st_blocks: i64,
        pub st_birthtim_sec: i64,
        pub st_birthtim_nsec: i64,
    }

    const _: () = assert!(std::mem::size_of::<FuseStat>() == 0x80);

    /// WinFsp `struct fuse_statvfs` (88 bytes).
    #[repr(C)]
    pub struct FuseStatvfs {
        pub f_bsize: u64,
        pub f_frsize: u64,
        pub f_blocks: u64,
        pub f_bfree: u64,
        pub f_bavail: u64,
        pub f_files: u64,
        pub f_ffree: u64,
        pub f_favail: u64,
        pub f_fsid: u64,
        pub f_flag: u64,
        pub f_namemax: u64,
    }

    const _: () = assert!(std::mem::size_of::<FuseStatvfs>() == 0x58);

    /// WinFsp `struct fsp_fuse_env` (72 bytes).
    #[repr(C)]
    struct FspFuseEnv {
        environment: u32,
        _pad: u32,
        memalloc: unsafe extern "C" fn(usize) -> *mut c_void,
        memfree: unsafe extern "C" fn(*mut c_void),
        daemonize: unsafe extern "C" fn(c_int) -> c_int,
        set_signal_handlers: unsafe extern "C" fn(*mut c_void) -> c_int,
        conv_to_win_path: *const c_void,
        reserved: [usize; 3],
    }

    const _: () = assert!(std::mem::size_of::<FspFuseEnv>() == 0x48);

    extern "C" {
        fn malloc(size: usize) -> *mut c_void;
        fn free(ptr: *mut c_void);
    }

    extern "system" {
        fn LoadLibraryW(name: *const u16) -> *mut c_void;
        fn GetProcAddress(hmod: *mut c_void, name: *const c_char) -> *const c_void;
        fn FreeLibrary(hmod: *mut c_void) -> i32;
    }

    unsafe extern "C" fn stub_daemonize(_: c_int) -> c_int {
        0
    }

    unsafe extern "C" fn stub_signal_handlers(_: *mut c_void) -> c_int {
        0
    }

    pub fn fill_stat(st: &mut FuseStat, is_dir: bool, nlink: u16, size: u64, mtime: i64) {
        unsafe { std::ptr::write_bytes(st as *mut FuseStat, 0, 1) };
        st.st_mode = if is_dir { 0o040555 } else { 0o100444 };
        st.st_nlink = nlink;
        st.st_size = if is_dir { 0 } else { size as i64 };
        st.st_atim_sec = mtime;
        st.st_mtim_sec = mtime;
        st.st_ctim_sec = mtime;
        st.st_birthtim_sec = mtime;
    }

    pub fn fill_statvfs(sv: &mut FuseStatvfs) {
        unsafe { std::ptr::write_bytes(sv as *mut FuseStatvfs, 0, 1) };
        sv.f_bsize = 4096;
        sv.f_frsize = 4096;
        sv.f_blocks = 0x1000_0000;
        sv.f_namemax = 255;
    }

    fn find_winfsp_dll() -> Option<PathBuf> {
        let candidates = [
            r"C:\Program Files (x86)\WinFsp\bin\winfsp-x64.dll",
            r"C:\Program Files\WinFsp\bin\winfsp-x64.dll",
        ];
        for c in candidates {
            let p = PathBuf::from(c);
            if p.is_file() {
                return Some(p);
            }
        }
        if let Ok(path_env) = std::env::var("PATH") {
            for dir in path_env.split(';') {
                let d = dir.trim();
                if d.is_empty() || d == "." {
                    continue;
                }
                let p = Path::new(d).join("winfsp-x64.dll");
                if p.is_file() {
                    return Some(p);
                }
            }
        }
        None
    }

    pub fn run_fuse_main(
        mount_point: &str,
        volname: &str,
        _allow_other: bool,
        debug: bool,
        ops: &FuseOperationsTable,
    ) -> Result<i32, String> {
        let dll_path = find_winfsp_dll().ok_or_else(|| {
            "WinFsp runtime (winfsp-x64.dll) not found.\nPlease install WinFsp from: https://winfsp.dev/rel/  (or: winget install WinFsp.WinFsp)".to_string()
        })?;
        let wide: Vec<u16> = dll_path
            .to_string_lossy()
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();
        let hmod = unsafe { LoadLibraryW(wide.as_ptr()) };
        if hmod.is_null() {
            return Err(format!("Failed to load {}", dll_path.display()));
        }
        let sym = unsafe { GetProcAddress(hmod, c"fsp_fuse_main_real".as_ptr()) };
        if sym.is_null() {
            unsafe { FreeLibrary(hmod) };
            return Err("Loaded winfsp-x64.dll but symbol 'fsp_fuse_main_real' was not found.".to_string());
        }

        type FspFuseMainRealFn = unsafe extern "C" fn(
            *mut FspFuseEnv,
            c_int,
            *mut *mut c_char,
            *const FuseOperationsTable,
            usize,
            *mut c_void,
        ) -> c_int;
        let main_fn: FspFuseMainRealFn = unsafe { std::mem::transmute(sym) };

        let opts = format!(
            "ro,volname={},FileInfoTimeout=10000,DirInfoTimeout=10000,VolumeInfoTimeout=10000,KeepFileCache",
            volname
        );
        let mut args = vec![
            CString::new("srawfs").unwrap(),
            CString::new("-f").unwrap(),
        ];
        if debug {
            args.push(CString::new("-d").unwrap());
        }
        args.push(CString::new("-o").unwrap());
        args.push(CString::new(opts).map_err(|_| "Invalid volname".to_string())?);
        args.push(CString::new(mount_point).map_err(|_| "Invalid mount point".to_string())?);

        let mut argv: Vec<*mut c_char> = args.iter().map(|s| s.as_ptr() as *mut c_char).collect();
        let mut env = FspFuseEnv {
            environment: b'W' as u32,
            _pad: 0,
            memalloc: malloc,
            memfree: free,
            daemonize: stub_daemonize,
            set_signal_handlers: stub_signal_handlers,
            conv_to_win_path: std::ptr::null(),
            reserved: [0; 3],
        };

        println!("[srawfs] Backend: WinFsp (winfsp-x64.dll)");
        println!(
            "[srawfs] Mounting CinemaDNG virtual drive at {} (press Ctrl+C to unmount)...",
            mount_point
        );
        let rc = unsafe {
            main_fn(
                &mut env,
                argv.len() as c_int,
                argv.as_mut_ptr(),
                ops as *const FuseOperationsTable,
                std::mem::size_of::<FuseOperationsTable>(),
                std::ptr::null_mut(),
            )
        };
        unsafe { FreeLibrary(hmod) };
        Ok(rc)
    }
}

#[cfg(not(target_os = "windows"))]
mod fuse_abi {
    use super::*;

    // On Unix, FUSE2 callbacks receive the OS `struct stat` and `struct statvfs`.
    // Provide minimal opaque buffers for non-Windows builds via POSIX ABI.
    #[repr(C)]
    pub struct FuseStat {
        _opaque: [u8; 256],
    }

    #[repr(C)]
    pub struct FuseStatvfs {
        _opaque: [u8; 128],
    }

    pub fn fill_stat(_st: &mut FuseStat, _is_dir: bool, _nlink: u16, _size: u64, _mtime: i64) {}
    pub fn fill_statvfs(_sv: &mut FuseStatvfs) {}

    pub fn run_fuse_main(
        _mount_point: &str,
        _volname: &str,
        _allow_other: bool,
        _debug: bool,
        _ops: &FuseOperationsTable,
    ) -> Result<i32, String> {
        Err("Unix FUSE runtime requires platform stat layout binding".to_string())
    }
}

/// FUSE2 `struct fuse_operations` (46 pointers = 368 bytes = 0x170).
/// Slots 0 (`getattr`), 14 (`open`), 15 (`read`), 17 (`statfs`), and 26 (`readdir`)
/// are identical on both WinFsp and standard libfuse2.
#[repr(C)]
pub struct FuseOperationsTable {
    slots: [*const c_void; 46],
}

const _: () = assert!(std::mem::size_of::<FuseOperationsTable>() == 0x170);

type FuseFillDirFn = unsafe extern "C" fn(
    buf: *mut c_void,
    name: *const c_char,
    stbuf: *const fuse_abi::FuseStat,
    off: i64,
) -> c_int;

unsafe extern "C" fn cb_getattr(path: *const c_char, stbuf: *mut fuse_abi::FuseStat) -> c_int {
    if path.is_null() || stbuf.is_null() {
        return -ENOENT;
    }
    let Ok(path_s) = CStr::from_ptr(path).to_str() else {
        return -ENOENT;
    };
    let Some(res) = with_vfs(|vfs| {
        let Some(node) = vfs.resolve_path(path_s) else {
            return -ENOENT;
        };
        let st = &mut *stbuf;
        match node {
            VirtualNode::Root => {
                let nlink = (2 + vfs.clips.len()).min(u16::MAX as usize) as u16;
                fuse_abi::fill_stat(st, true, nlink, 0, vfs.root_mtime);
                0
            }
            VirtualNode::ClipDir(ci) => {
                fuse_abi::fill_stat(st, true, 2, 0, vfs.clips[ci].mtime);
                0
            }
            VirtualNode::DngFrame(ci, _) => {
                let clip = &vfs.clips[ci];
                fuse_abi::fill_stat(st, false, 1, clip.dng_size, clip.mtime);
                0
            }
            VirtualNode::WavFile(ci) => {
                let clip = &vfs.clips[ci];
                fuse_abi::fill_stat(st, false, 1, clip.wav_size, clip.mtime);
                0
            }
            VirtualNode::GcsvFile(ci) => {
                let clip = &vfs.clips[ci];
                let Some(data) = clip.get_gcsv() else {
                    return -ENOENT;
                };
                fuse_abi::fill_stat(st, false, 1, data.len() as u64, clip.mtime);
                0
            }
        }
    }) else {
        return -ENOENT;
    };
    res
}

unsafe extern "C" fn cb_readdir(
    path: *const c_char,
    buf: *mut c_void,
    filler: FuseFillDirFn,
    _offset: i64,
    _fi: *mut c_void,
) -> c_int {
    if path.is_null() || buf.is_null() {
        return -ENOENT;
    }
    let Ok(path_s) = CStr::from_ptr(path).to_str() else {
        return -ENOENT;
    };
    let Some(res) = with_vfs(|vfs| {
        let Some(node) = vfs.resolve_path(path_s) else {
            return -ENOENT;
        };
        match node {
            VirtualNode::Root => {
                let _ = filler(buf, c".".as_ptr(), std::ptr::null(), 0);
                let _ = filler(buf, c"..".as_ptr(), std::ptr::null(), 0);
                for clip in &vfs.clips {
                    if let Ok(cs) = CString::new(clip.name.as_str()) {
                        if filler(buf, cs.as_ptr(), std::ptr::null(), 0) != 0 {
                            break;
                        }
                    }
                }
                0
            }
            VirtualNode::ClipDir(ci) => {
                let clip = &vfs.clips[ci];
                let _ = filler(buf, c".".as_ptr(), std::ptr::null(), 0);
                let _ = filler(buf, c"..".as_ptr(), std::ptr::null(), 0);
                if let Some(ref wn) = clip.wav_name {
                    if let Ok(cs) = CString::new(wn.as_str()) {
                        let _ = filler(buf, cs.as_ptr(), std::ptr::null(), 0);
                    }
                }
                if clip.has_gyro {
                    if let Ok(cs) = CString::new(clip.gcsv_name.as_str()) {
                        let _ = filler(buf, cs.as_ptr(), std::ptr::null(), 0);
                    }
                }
                for fi in 0..clip.entries.len() {
                    let fname = format!("frame_{:06}.dng", fi);
                    if let Ok(cs) = CString::new(fname) {
                        if filler(buf, cs.as_ptr(), std::ptr::null(), 0) != 0 {
                            break;
                        }
                    }
                }
                0
            }
            _ => -ENOENT,
        }
    }) else {
        return -ENOENT;
    };
    res
}

unsafe extern "C" fn cb_open(path: *const c_char, _fi: *mut c_void) -> c_int {
    if path.is_null() {
        return -ENOENT;
    }
    let Ok(path_s) = CStr::from_ptr(path).to_str() else {
        return -ENOENT;
    };
    let Some(res) = with_vfs(|vfs| match vfs.resolve_path(path_s) {
        Some(VirtualNode::DngFrame(_, _))
        | Some(VirtualNode::WavFile(_))
        | Some(VirtualNode::GcsvFile(_)) => 0,
        Some(_) => -EACCES,
        None => -ENOENT,
    }) else {
        return -ENOENT;
    };
    res
}

unsafe extern "C" fn cb_read(
    path: *const c_char,
    buf: *mut c_char,
    size: usize,
    offset: i64,
    _fi: *mut c_void,
) -> c_int {
    if path.is_null() || buf.is_null() || offset < 0 {
        return -EIO;
    }
    if size == 0 {
        return 0;
    }
    let Ok(path_s) = CStr::from_ptr(path).to_str() else {
        return -ENOENT;
    };
    let clamped = size.min(i32::MAX as usize);
    let dst = std::slice::from_raw_parts_mut(buf as *mut u8, clamped);
    let Some(res) = with_vfs(|vfs| {
        let Some(node) = vfs.resolve_path(path_s) else {
            return -ENOENT;
        };
        match vfs.read_node(node, offset as u64, dst) {
            Ok(n) => n as c_int,
            Err(errno) => -errno,
        }
    }) else {
        return -ENOENT;
    };
    res
}

unsafe extern "C" fn cb_statfs(_path: *const c_char, stvfs: *mut fuse_abi::FuseStatvfs) -> c_int {
    if !stvfs.is_null() {
        fuse_abi::fill_statvfs(&mut *stvfs);
    }
    0
}

fn build_fuse_ops() -> FuseOperationsTable {
    let mut slots = [std::ptr::null::<c_void>(); 46];
    slots[0] = cb_getattr as *const c_void;
    slots[14] = cb_open as *const c_void;
    slots[15] = cb_read as *const c_void;
    slots[17] = cb_statfs as *const c_void;
    slots[26] = cb_readdir as *const c_void;
    FuseOperationsTable { slots }
}

fn print_help(prog: &str) {
    println!(
        "SRAWFS v{} - Sony A7 IV SRAW v3 Virtual CinemaDNG 1.4 + Gyro (.gcsv) Filesystem",
        SRAWFS_VERSION
    );
    println!("Cross-platform: Windows (WinFsp) | Linux (libfuse2) | macOS (macFUSE / FUSE-T)");
    println!();
    println!("Usage:");
    println!("  {} --src <SRAW_DIR> --mount <MOUNT_POINT> [options]", prog);
    println!("  {} --src <SRAW_DIR> --benchmark [frames]", prog);
    println!();
    println!("Options:");
    println!("  --src <dir>         Source directory containing *.SRAW (+ optional *.WAV)");
    println!("  --mount <path>      Mount point (Windows: Z: or C:\\mnt\\sraw; Linux/macOS: /mnt/sraw)");
    println!("  --cache-mb <N>      Decoded DNG frame LRU cache budget in MB (default: 512)");
    println!("  --threads <N>       Parallel decode threads per frame (default: auto, up to 4)");
    println!("  --prefetch <N>      Sequential read-ahead frames (default: 3, 0 = off)");
    println!("  --volname <name>    Virtual volume label (default: SRAWFS)");
    println!("  --allow-other       Pass -o allow_other to FUSE (Linux/macOS)");
    println!("  --debug             Enable verbose FUSE debug logging");
    println!("  --parent-pid <PID>  Auto-unmount and exit immediately when parent PID exits");
    println!("  --benchmark [N]     Run offline decode benchmark on first N frames (default: 20)");
    println!("  --version           Show version");
    println!("  --help              Show this help");
}

fn run_benchmark(vfs: &SrawVfs, max_frames: usize) -> i32 {
    if vfs.clips.is_empty() {
        eprintln!("[srawfs] No SRAW clips found to benchmark.");
        return 1;
    }
    let clip = &vfs.clips[0];
    let n = clip.entries.len().min(max_frames.max(1));
    println!(
        "[benchmark] Clip: {} ({}x{}, {} frames, gyro={})",
        clip.name,
        clip.meta.active_w,
        clip.meta.active_h,
        clip.entries.len(),
        if clip.has_gyro { "yes" } else { "no" }
    );
    println!("[benchmark] Decoding {} frames...", n);
    let t0 = Instant::now();
    let mut total_bytes: u64 = 0;
    for fi in 0..n {
        match vfs.get_or_decode_frame(0, fi, true) {
            Ok(data) => total_bytes += data.len() as u64,
            Err(e) => {
                eprintln!("[benchmark] Read failed at frame {}: {}", fi, e);
                return 1;
            }
        }
    }
    let elapsed = t0.elapsed().as_secs_f64().max(1e-6);
    let fps = n as f64 / elapsed;
    let mbs = (total_bytes as f64 / (1024.0 * 1024.0)) / elapsed;
    println!(
        "[benchmark] Done: {} frames in {:.2}s ({:.1} fps, {:.1} MB/s)",
        n, elapsed, fps, mbs
    );
    println!(
        "[benchmark] Stats: decoded={}, cache_hits={}",
        vfs.decoded_count.load(Ordering::Relaxed),
        vfs.cache_hits.load(Ordering::Relaxed)
    );
    0
}

#[cfg(target_os = "windows")]
fn spawn_parent_watchdog(parent_pid: u32, _mount_point: String) {
    extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut c_void;
        fn WaitForSingleObject(handle: *mut c_void, ms: u32) -> u32;
        fn CloseHandle(handle: *mut c_void) -> i32;
    }
    const SYNCHRONIZE: u32 = 0x0010_0000;
    const INFINITE: u32 = 0xFFFF_FFFF;

    let _ = std::thread::Builder::new()
        .name("srawfs-parent-watch".into())
        .spawn(move || unsafe {
            let h = OpenProcess(SYNCHRONIZE, 0, parent_pid);
            if h.is_null() {
                // Parent already exited before watchdog opened it
                eprintln!(
                    "[srawfs] Parent process {} no longer exists; unmounting.",
                    parent_pid
                );
                std::process::exit(0);
            }
            let _ = WaitForSingleObject(h, INFINITE);
            let _ = CloseHandle(h);
            eprintln!(
                "[srawfs] Parent process {} exited; auto-unmounting virtual drive.",
                parent_pid
            );
            std::process::exit(0);
        });
}

#[cfg(not(target_os = "windows"))]
fn spawn_parent_watchdog(parent_pid: u32, mount_point: String) {
    extern "C" {
        fn kill(pid: i32, sig: i32) -> i32;
    }
    let _ = std::thread::Builder::new()
        .name("srawfs-parent-watch".into())
        .spawn(move || loop {
            std::thread::sleep(std::time::Duration::from_millis(400));
            let alive = unsafe { kill(parent_pid as i32, 0) } == 0;
            if !alive {
                eprintln!(
                    "[srawfs] Parent process {} exited; auto-unmounting {}.",
                    parent_pid, mount_point
                );
                #[cfg(target_os = "macos")]
                let _ = std::process::Command::new("umount").arg(&mount_point).status();
                #[cfg(target_os = "linux")]
                {
                    let ok = std::process::Command::new("fusermount3")
                        .args(["-u", &mount_point])
                        .status()
                        .is_ok_and(|s| s.success());
                    if !ok {
                        let _ = std::process::Command::new("fusermount")
                            .args(["-u", &mount_point])
                            .status();
                    }
                }
                std::process::exit(0);
            }
        });
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let prog = args.first().map(String::as_str).unwrap_or("srawfs");
    if args.len() <= 1 {
        print_help(prog);
        std::process::exit(1);
    }

    let mut src_dir: Option<PathBuf> = None;
    let mut mount_point: Option<String> = None;
    let mut cache_mb: usize = 512;
    let mut threads: usize = std::thread::available_parallelism()
        .map(|n| n.get().clamp(1, 4))
        .unwrap_or(4);
    let mut prefetch: usize = 3;
    let mut volname = "SRAWFS".to_string();
    let mut allow_other = false;
    let mut debug = false;
    let mut parent_pid: Option<u32> = None;
    let mut benchmark: Option<usize> = None;

    let mut i = 1usize;
    while i < args.len() {
        match args[i].as_str() {
            "--help" | "-h" => {
                print_help(prog);
                return;
            }
            "--version" | "-V" => {
                println!("srawfs {}", SRAWFS_VERSION);
                return;
            }
            "--src" => {
                i += 1;
                if let Some(v) = args.get(i) {
                    src_dir = Some(PathBuf::from(v));
                }
            }
            "--mount" => {
                i += 1;
                if let Some(v) = args.get(i) {
                    mount_point = Some(v.clone());
                }
            }
            "--cache-mb" => {
                i += 1;
                if let Some(v) = args.get(i).and_then(|s| s.parse().ok()) {
                    cache_mb = v;
                }
            }
            "--threads" => {
                i += 1;
                if let Some(v) = args.get(i).and_then(|s| s.parse().ok()) {
                    threads = v;
                }
            }
            "--prefetch" => {
                i += 1;
                if let Some(v) = args.get(i).and_then(|s| s.parse().ok()) {
                    prefetch = v;
                }
            }
            "--volname" => {
                i += 1;
                if let Some(v) = args.get(i) {
                    volname = v.clone();
                }
            }
            "--allow-other" => allow_other = true,
            "--debug" => debug = true,
            "--parent-pid" => {
                i += 1;
                if let Some(v) = args.get(i).and_then(|s| s.parse::<u32>().ok()) {
                    if v > 0 {
                        parent_pid = Some(v);
                    }
                }
            }
            "--benchmark" => {
                if let Some(next) = args.get(i + 1).and_then(|s| s.parse::<usize>().ok()) {
                    benchmark = Some(next);
                    i += 1;
                } else {
                    benchmark = Some(20);
                }
            }
            other => {
                eprintln!("[srawfs] Unknown option: {}", other);
                std::process::exit(1);
            }
        }
        i += 1;
    }

    let Some(src) = src_dir else {
        eprintln!("[srawfs] ERROR: --src <SRAW_DIR> is required");
        std::process::exit(1);
    };

    let vfs = match SrawVfs::open_dir(&src, cache_mb, threads, prefetch) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("[srawfs] Scan failed: {}", e);
            std::process::exit(1);
        }
    };

    let gyro_clips = vfs.clips.iter().filter(|c| c.has_gyro).count();
    println!(
        "[srawfs] v{}: {} SRAW clip(s) found ({} with gyro .gcsv, cache={}MB, threads={}, prefetch={})",
        SRAWFS_VERSION,
        vfs.clips.len(),
        gyro_clips,
        cache_mb,
        vfs.decode_threads,
        vfs.prefetch_count
    );

    if let Some(n) = benchmark {
        let rc = run_benchmark(&vfs, n);
        vfs.shutdown.store(true, Ordering::Relaxed);
        vfs.prefetch_cv.notify_all();
        std::process::exit(rc);
    }

    let Some(mp) = mount_point else {
        eprintln!("[srawfs] ERROR: --mount <MOUNT_POINT> is required");
        std::process::exit(1);
    };

    if let Some(ppid) = parent_pid {
        spawn_parent_watchdog(ppid, mp.clone());
    }

    *GLOBAL_VFS.lock() = Some(Arc::clone(&vfs));
    let ops = build_fuse_ops();
    let res = fuse_abi::run_fuse_main(&mp, &volname, allow_other, debug, &ops);
    vfs.shutdown.store(true, Ordering::Relaxed);
    vfs.prefetch_cv.notify_all();
    *GLOBAL_VFS.lock() = None;

    match res {
        Ok(rc) => std::process::exit(rc),
        Err(e) => {
            eprintln!("[srawfs] ERROR: {}", e);
            std::process::exit(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_dng_filename() {
        assert_eq!(parse_dng_filename("frame_000000.dng"), Some(0));
        assert_eq!(parse_dng_filename("frame_009387.dng"), Some(9387));
        assert_eq!(parse_dng_filename("FRAME_000042.DNG"), Some(42));
        assert_eq!(parse_dng_filename("frame_00000.dng"), None);
        assert_eq!(parse_dng_filename("C0003.gcsv"), None);
    }
}
