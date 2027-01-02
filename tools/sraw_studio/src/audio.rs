use crate::sraw::extract_clip_uid_from_originator_ref;
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{SampleFormat, Stream, StreamConfig};
use parking_lot::{Condvar, Mutex};
use std::collections::{HashMap, VecDeque};
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicI8, AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

const CHUNK_FRAMES: usize = 16384; // ~0.34s at 48 kHz (~128 KB stereo f32)
const MAX_CACHED_CHUNKS: usize = 32; // ~11s in RAM (~4 MB cap even for multi-GB WAVs)

#[derive(Debug, Clone)]
pub struct WavInfo {
    pub path: PathBuf,
    pub sample_rate: u32,
    pub channels: u16,
    pub bits_per_sample: u16,
    pub audio_format: u16, // 1 = PCM, 3 = IEEE float
    pub data_offset: u64,
    #[allow(dead_code)]
    pub data_bytes: u64,
    pub total_frames: u64,
    #[allow(dead_code)]
    pub bext_originator_ref: Option<String>,
    pub bext_clip_uid: Option<u64>,
    #[allow(dead_code)]
    pub bext_time_ref: Option<u64>,
}

impl WavInfo {
    pub fn duration_secs(&self) -> f64 {
        if self.sample_rate == 0 {
            0.0
        } else {
            self.total_frames as f64 / self.sample_rate as f64
        }
    }
}

pub fn parse_wav(path: &Path) -> io::Result<WavInfo> {
    let mut fp = File::open(path)?;
    let mut riff = [0u8; 12];
    fp.read_exact(&mut riff)?;
    if &riff[0..4] != b"RIFF" || &riff[8..12] != b"WAVE" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Not a valid RIFF/WAVE file",
        ));
    }

    let mut audio_format = 1u16;
    let mut channels = 2u16;
    let mut sample_rate = 48000u32;
    let mut bits_per_sample = 16u16;
    let mut data_offset = 0u64;
    let mut data_bytes = 0u64;
    let mut found_fmt = false;
    let mut found_data = false;
    let mut bext_originator_ref: Option<String> = None;
    let mut bext_clip_uid: Option<u64> = None;
    let mut bext_time_ref: Option<u64> = None;

    let file_len = fp.metadata()?.len();
    let mut pos = 12u64;
    while pos + 8 <= file_len {
        fp.seek(SeekFrom::Start(pos))?;
        let mut chdr = [0u8; 8];
        if fp.read_exact(&mut chdr).is_err() {
            break;
        }
        let cid = &chdr[0..4];
        let csize = u32::from_le_bytes([chdr[4], chdr[5], chdr[6], chdr[7]]) as u64;
        let body_pos = pos + 8;

        if cid == b"fmt " && csize >= 16 {
            let mut fmt_buf = [0u8; 16];
            fp.read_exact(&mut fmt_buf)?;
            audio_format = u16::from_le_bytes([fmt_buf[0], fmt_buf[1]]);
            channels = u16::from_le_bytes([fmt_buf[2], fmt_buf[3]]);
            sample_rate = u32::from_le_bytes([fmt_buf[4], fmt_buf[5], fmt_buf[6], fmt_buf[7]]);
            bits_per_sample = u16::from_le_bytes([fmt_buf[14], fmt_buf[15]]);
            if audio_format == 0xFFFE && csize >= 40 {
                let mut ext = [0u8; 24];
                if fp.read_exact(&mut ext).is_ok() {
                    audio_format = u16::from_le_bytes([ext[8], ext[9]]);
                }
            }
            found_fmt = true;
        } else if cid == b"bext" && csize >= 346 && csize <= 65536 && body_pos + csize <= file_len {
            let mut bbuf = [0u8; 346];
            if fp.read_exact(&mut bbuf).is_ok() {
                let raw_ref = &bbuf[288..320];
                let end = raw_ref.iter().position(|&c| c == 0).unwrap_or(raw_ref.len());
                let orig_ref = String::from_utf8_lossy(&raw_ref[..end]).trim().to_string();
                bext_clip_uid = extract_clip_uid_from_originator_ref(&orig_ref);
                bext_originator_ref = Some(orig_ref);
                bext_time_ref = Some(u64::from_le_bytes([
                    bbuf[338], bbuf[339], bbuf[340], bbuf[341],
                    bbuf[342], bbuf[343], bbuf[344], bbuf[345],
                ]));
            }
        } else if cid == b"data" {
            data_offset = body_pos;
            let avail = file_len.saturating_sub(body_pos);
            // Recover power-loss / unfinalized WAVs where the `data` chunk size was left as 0
            data_bytes = if csize == 0 { avail } else { csize.min(avail) };
            found_data = true;
            break;
        }

        let Some(next_pos) = body_pos.checked_add(csize).and_then(|v| v.checked_add(csize & 1)) else {
            break;
        };
        if next_pos <= pos {
            break;
        }
        pos = next_pos;
    }

    let format_supported = matches!(
        (audio_format, bits_per_sample),
        (1, 16 | 24 | 32) | (3, 32)
    );
    if !found_fmt
        || !found_data
        || channels == 0
        || channels > 16
        || sample_rate == 0
        || !format_supported
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "WAV missing valid fmt/data chunk or unsupported PCM format",
        ));
    }

    let bytes_per_sample = (bits_per_sample / 8) as u64;
    let frame_stride = bytes_per_sample * channels as u64;
    let total_frames = data_bytes / frame_stride.max(1);

    Ok(WavInfo {
        path: path.to_path_buf(),
        sample_rate,
        channels,
        bits_per_sample,
        audio_format,
        data_offset,
        data_bytes,
        total_frames,
        bext_originator_ref,
        bext_clip_uid,
        bext_time_ref,
    })
}

fn decode_chunk_stereo_f32(fp: &mut File, info: &WavInfo, chunk_idx: u64) -> io::Result<Vec<f32>> {
    let start_frame = chunk_idx * CHUNK_FRAMES as u64;
    if start_frame >= info.total_frames {
        return Ok(Vec::new());
    }
    let nframes = (info.total_frames - start_frame).min(CHUNK_FRAMES as u64) as usize;
    let ch = info.channels as usize;
    let bps = (info.bits_per_sample / 8).max(1) as usize;
    let frame_bytes = ch * bps;
    let byte_off = info.data_offset + start_frame * frame_bytes as u64;
    let read_bytes = nframes * frame_bytes;

    fp.seek(SeekFrom::Start(byte_off))?;
    let mut raw = vec![0u8; read_bytes];
    let mut got = 0usize;
    while got < read_bytes {
        match fp.read(&mut raw[got..]) {
            Ok(0) => break,
            Ok(n) => got += n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
    let actual_frames = got / frame_bytes;
    let mut out = Vec::with_capacity(actual_frames * 2);

    let read_sample = |slice: &[u8]| -> f32 {
        match (info.audio_format, info.bits_per_sample) {
            (1, 16) => i16::from_le_bytes([slice[0], slice[1]]) as f32 / 32768.0,
            (1, 24) => {
                let b0 = slice[0] as i32;
                let b1 = (slice[1] as i32) << 8;
                let b2 = ((slice[2] as i8) as i32) << 16;
                (b0 | b1 | b2) as f32 / 8388608.0
            }
            (1, 32) => {
                i32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]]) as f32 / 2147483648.0
            }
            (3, 32) => f32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]]),
            _ => 0.0,
        }
    };

    for i in 0..actual_frames {
        let base = i * frame_bytes;
        let l = read_sample(&raw[base..base + bps]);
        let r = if ch >= 2 {
            read_sample(&raw[base + bps..base + 2 * bps])
        } else {
            l
        };
        out.push(l);
        out.push(r);
    }
    Ok(out)
}

struct ChunkCache {
    map: HashMap<u64, Arc<Vec<f32>>>,
    lru: VecDeque<u64>,
}

impl ChunkCache {
    fn new() -> Self {
        Self {
            map: HashMap::with_capacity(MAX_CACHED_CHUNKS + 4),
            lru: VecDeque::with_capacity(MAX_CACHED_CHUNKS + 4),
        }
    }

    fn insert(&mut self, idx: u64, data: Arc<Vec<f32>>) {
        if self.map.contains_key(&idx) {
            return;
        }
        while self.lru.len() >= MAX_CACHED_CHUNKS {
            if let Some(old) = self.lru.pop_front() {
                self.map.remove(&old);
            }
        }
        self.map.insert(idx, data);
        self.lru.push_back(idx);
    }

    #[inline]
    fn get(&self, idx: u64) -> Option<&Arc<Vec<f32>>> {
        self.map.get(&idx)
    }

    #[inline]
    fn contains(&self, idx: u64) -> bool {
        self.map.contains_key(&idx)
    }
}

struct SharedAudioState {
    total_frames: u64,
    src_sr: f64,
    out_sr: f64,
    pos_frames: f64,
    speed: f64,
    volume: f32,
    clock_anchor_secs: f64,
    clock_anchor_time: Instant,
}

pub struct AudioEngine {
    pub info: WavInfo,
    shared: Arc<Mutex<SharedAudioState>>,
    cache: Arc<Mutex<ChunkCache>>,
    playing: Arc<AtomicBool>,
    muted: Arc<AtomicBool>,
    stop_flag: Arc<AtomicBool>,
    direction: Arc<AtomicI8>,
    target_chunk: Arc<AtomicU64>,
    clock_bits: Arc<AtomicU64>,
    backend_active: Arc<AtomicBool>,
    prefetch_wake: Arc<(Mutex<()>, Condvar)>,
    _stream: Option<Stream>,
    _prefetch_handle: Option<thread::JoinHandle<()>>,
}

impl AudioEngine {
    pub fn open(path: &Path) -> io::Result<Self> {
        let info = parse_wav(path)?;
        let total_chunks = (info.total_frames + CHUNK_FRAMES as u64 - 1) / CHUNK_FRAMES as u64;

        let cache = Arc::new(Mutex::new(ChunkCache::new()));
        // Preload first 2 chunks synchronously (<1ms) so playback starts instantaneously
        if let Ok(mut fp) = File::open(&info.path) {
            for c in 0..total_chunks.min(2) {
                if let Ok(data) = decode_chunk_stereo_f32(&mut fp, &info, c) {
                    cache.lock().insert(c, Arc::new(data));
                }
            }
        }

        let playing = Arc::new(AtomicBool::new(false));
        let muted = Arc::new(AtomicBool::new(false));
        let stop_flag = Arc::new(AtomicBool::new(false));
        let direction = Arc::new(AtomicI8::new(1));
        let target_chunk = Arc::new(AtomicU64::new(0));
        let clock_bits = Arc::new(AtomicU64::new(0.0f64.to_bits()));
        let backend_active = Arc::new(AtomicBool::new(false));
        let prefetch_wake = Arc::new((Mutex::new(()), Condvar::new()));

        // Spawn lightweight background streaming prefetch thread
        let pf_info = info.clone();
        let pf_cache = Arc::clone(&cache);
        let pf_stop = Arc::clone(&stop_flag);
        let pf_dir = Arc::clone(&direction);
        let pf_target = Arc::clone(&target_chunk);
        let pf_wake = Arc::clone(&prefetch_wake);
        let prefetch_handle = thread::spawn(move || {
            let Ok(mut fp) = File::open(&pf_info.path) else {
                return;
            };
            let (wlock, wcv) = &*pf_wake;
            while !pf_stop.load(Ordering::Relaxed) {
                let base = pf_target.load(Ordering::Relaxed);
                let dir = pf_dir.load(Ordering::Relaxed) as i64;
                let mut loaded_any = false;

                for step in 0..6i64 {
                    if pf_stop.load(Ordering::Relaxed) {
                        return;
                    }
                    let cid = base as i64 + step * dir;
                    if cid < 0 || cid as u64 >= total_chunks {
                        continue;
                    }
                    let cid_u = cid as u64;
                    if pf_cache.lock().contains(cid_u) {
                        continue;
                    }
                    if let Ok(data) = decode_chunk_stereo_f32(&mut fp, &pf_info, cid_u) {
                        pf_cache.lock().insert(cid_u, Arc::new(data));
                        loaded_any = true;
                        break;
                    }
                }
                if !loaded_any {
                    let mut g = wlock.lock();
                    if !pf_stop.load(Ordering::Relaxed) {
                        wcv.wait_for(&mut g, Duration::from_millis(50));
                    }
                }
            }
        });

        let host = cpal::default_host();
        let mut out_sr = info.sample_rate as f64;
        let mut stream_opt: Option<Stream> = None;

        let shared = Arc::new(Mutex::new(SharedAudioState {
            total_frames: info.total_frames,
            src_sr: info.sample_rate as f64,
            out_sr,
            pos_frames: 0.0,
            speed: 1.0,
            volume: 1.0,
            clock_anchor_secs: 0.0,
            clock_anchor_time: Instant::now(),
        }));

        if let Some(device) = host.default_output_device() {
            if let Ok(default_cfg) = device.default_output_config() {
                let sample_format = default_cfg.sample_format();
                let out_ch = default_cfg.channels() as usize;
                let config: StreamConfig = default_cfg.into();
                out_sr = config.sample_rate.0 as f64;
                shared.lock().out_sr = out_sr;

                let sh = Arc::clone(&shared);
                let ca = Arc::clone(&cache);
                let pl = Arc::clone(&playing);
                let mu = Arc::clone(&muted);
                let tc = Arc::clone(&target_chunk);
                let ck = Arc::clone(&clock_bits);
                let ba_err = Arc::clone(&backend_active);
                let wake_cb = Arc::clone(&prefetch_wake);

                let err_fn = move |_err| {
                    ba_err.store(false, Ordering::Release);
                };

                let built = match sample_format {
                    SampleFormat::F32 => device.build_output_stream(
                        &config,
                        move |data: &mut [f32], _| {
                            Self::fill_buffer_f32(data, out_ch, &sh, &ca, &pl, &mu, &tc, &ck, &wake_cb);
                        },
                        err_fn,
                        None,
                    ),
                    SampleFormat::I16 => {
                        // Fixed-size stack/heap scratch buffer — zero heap allocations inside RT callback
                        let scratch_len = (4096 / out_ch.max(1)).max(1) * out_ch.max(1);
                        let mut tmp = vec![0.0f32; scratch_len];
                        device.build_output_stream(
                            &config,
                            move |data: &mut [i16], _| {
                                for chunk in data.chunks_mut(tmp.len()) {
                                    let sub = &mut tmp[..chunk.len()];
                                    Self::fill_buffer_f32(
                                        sub, out_ch, &sh, &ca, &pl, &mu, &tc, &ck, &wake_cb,
                                    );
                                    for (dst, &src) in chunk.iter_mut().zip(sub.iter()) {
                                        *dst = (src.clamp(-1.0, 1.0) * 32767.0) as i16;
                                    }
                                }
                            },
                            err_fn,
                            None,
                        )
                    }
                    SampleFormat::U16 => {
                        let scratch_len = (4096 / out_ch.max(1)).max(1) * out_ch.max(1);
                        let mut tmp = vec![0.0f32; scratch_len];
                        device.build_output_stream(
                            &config,
                            move |data: &mut [u16], _| {
                                for chunk in data.chunks_mut(tmp.len()) {
                                    let sub = &mut tmp[..chunk.len()];
                                    Self::fill_buffer_f32(
                                        sub, out_ch, &sh, &ca, &pl, &mu, &tc, &ck, &wake_cb,
                                    );
                                    for (dst, &src) in chunk.iter_mut().zip(sub.iter()) {
                                        *dst = ((src.clamp(-1.0, 1.0) * 0.5 + 0.5) * 65535.0) as u16;
                                    }
                                }
                            },
                            err_fn,
                            None,
                        )
                    }
                    _ => Err(cpal::BuildStreamError::StreamConfigNotSupported),
                };

                if let Ok(stream) = built {
                    if stream.play().is_ok() {
                        stream_opt = Some(stream);
                        backend_active.store(true, Ordering::Release);
                    }
                }
            }
        }

        Ok(Self {
            info,
            shared,
            cache,
            playing,
            muted,
            stop_flag,
            direction,
            target_chunk,
            clock_bits,
            backend_active,
            prefetch_wake,
            _stream: stream_opt,
            _prefetch_handle: Some(prefetch_handle),
        })
    }

    pub fn is_backend_active(&self) -> bool {
        self.backend_active.load(Ordering::Acquire)
    }

    /// Returns true if playback is active but the audio hardware callback has not advanced
    /// the anchor for >250ms (e.g., USB DAC / Bluetooth headphone disconnected without firing err_fn).
    pub fn is_clock_stalled(&self) -> bool {
        if !self.playing.load(Ordering::Relaxed) {
            return false;
        }
        let st = self.shared.lock();
        st.clock_anchor_time.elapsed() > Duration::from_millis(250)
    }

    #[inline]
    fn sample_at(cache: &ChunkCache, frame_idx: u64) -> (f32, f32) {
        let cid = frame_idx / CHUNK_FRAMES as u64;
        let local = (frame_idx % CHUNK_FRAMES as u64) as usize;
        if let Some(chunk) = cache.get(cid) {
            let p = local * 2;
            if p + 1 < chunk.len() {
                return (chunk[p], chunk[p + 1]);
            }
        }
        (0.0, 0.0)
    }

    #[allow(clippy::too_many_arguments)]
    fn fill_buffer_f32(
        data: &mut [f32],
        out_ch: usize,
        shared: &Mutex<SharedAudioState>,
        cache: &Mutex<ChunkCache>,
        playing: &AtomicBool,
        muted: &AtomicBool,
        target_chunk: &AtomicU64,
        clock_bits: &AtomicU64,
        prefetch_wake: &(Mutex<()>, Condvar),
    ) {
        if !playing.load(Ordering::Relaxed) || out_ch == 0 {
            data.fill(0.0);
            return;
        }
        let mut st = shared.lock();
        let total_frames = st.total_frames;
        if total_frames == 0 {
            data.fill(0.0);
            return;
        }
        let step = (st.src_sr / st.out_sr) * st.speed;
        let vol = if muted.load(Ordering::Relaxed) {
            0.0
        } else {
            st.volume
        };
        let out_frames = data.len() / out_ch;
        let cache_guard = cache.lock();

        for f in 0..out_frames {
            let idx = st.pos_frames;
            if idx < 0.0 || idx >= total_frames as f64 {
                for c in 0..out_ch {
                    data[f * out_ch + c] = 0.0;
                }
            } else {
                let i0 = (idx as u64).min(total_frames - 1);
                let frac = (idx - i0 as f64) as f32;
                let i1 = (i0 + 1).min(total_frames - 1);
                let (l0, r0) = Self::sample_at(&cache_guard, i0);
                let (l1, r1) = Self::sample_at(&cache_guard, i1);
                let l = l0 * (1.0 - frac) + l1 * frac;
                let r = r0 * (1.0 - frac) + r1 * frac;
                if out_ch == 1 {
                    data[f] = 0.5 * (l + r) * vol;
                } else {
                    data[f * out_ch] = l * vol;
                    data[f * out_ch + 1] = r * vol;
                    for c in 2..out_ch {
                        data[f * out_ch + c] = 0.0;
                    }
                }
            }
            st.pos_frames += step;
            if st.pos_frames < 0.0 {
                // Keep slightly negative so reverse playback outputs silence instead of DC buzz at sample 0
                st.pos_frames = -1.0;
            } else if st.pos_frames > total_frames as f64 {
                st.pos_frames = total_frames as f64;
            }
        }
        let clamped_pos = st.pos_frames.clamp(0.0, total_frames as f64);
        let cur_chunk = (clamped_pos as u64) / CHUNK_FRAMES as u64;
        if target_chunk.swap(cur_chunk, Ordering::Relaxed) != cur_chunk {
            prefetch_wake.1.notify_one();
        }
        let secs = clamped_pos / st.src_sr.max(1.0);
        st.clock_anchor_secs = secs;
        st.clock_anchor_time = Instant::now();
        clock_bits.store(secs.to_bits(), Ordering::Relaxed);
    }

    pub fn set_playing(&self, play: bool) {
        if play {
            let mut st = self.shared.lock();
            st.clock_anchor_secs = st.pos_frames.clamp(0.0, st.total_frames as f64) / st.src_sr.max(1.0);
            st.clock_anchor_time = Instant::now();
        }
        self.playing.store(play, Ordering::Relaxed);
    }

    pub fn set_muted(&self, mute: bool) {
        self.muted.store(mute, Ordering::Relaxed);
    }

    pub fn set_volume(&self, vol: f32) {
        self.shared.lock().volume = vol.clamp(0.0, 2.0);
    }

    pub fn set_speed(&self, speed: f64) {
        let mut st = self.shared.lock();
        st.speed = speed;
        st.clock_anchor_secs = st.pos_frames.clamp(0.0, st.total_frames as f64) / st.src_sr.max(1.0);
        st.clock_anchor_time = Instant::now();
        drop(st);
        self.direction
            .store(if speed < 0.0 { -1 } else { 1 }, Ordering::Relaxed);
    }

    pub fn seek_secs(&self, secs: f64) {
        let target_c = {
            let mut st = self.shared.lock();
            let max_f = st.total_frames as f64;
            st.pos_frames = (secs * st.src_sr).clamp(0.0, max_f);
            let actual = st.pos_frames / st.src_sr.max(1.0);
            st.clock_anchor_secs = actual;
            st.clock_anchor_time = Instant::now();
            let c = (st.pos_frames.max(0.0) as u64) / CHUNK_FRAMES as u64;
            // Update atomics while holding `shared` lock so audio callback cannot race and overwrite them
            self.target_chunk.store(c, Ordering::Relaxed);
            self.clock_bits.store(actual.to_bits(), Ordering::Relaxed);
            c
        };

        self.prefetch_wake.1.notify_one();
        // Preload target chunk synchronously if missing so scrub-play has zero gap
        if !self.cache.lock().contains(target_c) {
            if let Ok(mut fp) = File::open(&self.info.path) {
                if let Ok(data) = decode_chunk_stereo_f32(&mut fp, &self.info, target_c) {
                    self.cache.lock().insert(target_c, Arc::new(data));
                }
            }
        }
    }

    pub fn current_secs(&self) -> f64 {
        if !self.playing.load(Ordering::Relaxed) {
            return f64::from_bits(self.clock_bits.load(Ordering::Relaxed));
        }
        // Smoothly interpolate between audio device callback ticks (bounded to 60ms max extrapolation)
        let st = self.shared.lock();
        let dt = st.clock_anchor_time.elapsed().as_secs_f64().min(0.06);
        let dur = self.info.duration_secs();
        (st.clock_anchor_secs + dt * st.speed).clamp(0.0, dur)
    }
}

impl Drop for AudioEngine {
    fn drop(&mut self) {
        self.stop_flag.store(true, Ordering::Relaxed);
        {
            let _g = self.prefetch_wake.0.lock();
            self.prefetch_wake.1.notify_all();
        }
        if let Some(h) = self._prefetch_handle.take() {
            let _ = h.join();
        }
    }
}
