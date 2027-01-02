//! Gyroflow `.gcsv` IMU log generator for Sony ILCE-7M4 SRAW v3 recordings.
//!
//! Streams inline P2 2000 Hz LMB IMU slots from each `FRM3` frame tail plus
//! optional EOF `tail_gyro` bytes into standard Gyroflow v1.3 `.gcsv` format,
//! matching `tools/raw_rec/host/decode_sraw.py::export_gyro_gcsv`.

use crate::sraw::{read_exact_at, FrameEntry, SrawMetadata};
use std::fmt::Write as _;
use std::fs::File;
use std::io;

const GYRO_SLOT_HDR_BYTES: usize = 28;

#[inline]
fn r_u16(b: &[u8], o: usize) -> u16 {
    u16::from_le_bytes([b[o], b[o + 1]])
}

#[inline]
fn r_i16(b: &[u8], o: usize) -> i16 {
    i16::from_le_bytes([b[o], b[o + 1]])
}

#[inline]
fn r_u32(b: &[u8], o: usize) -> u32 {
    u32::from_le_bytes([b[o], b[o + 1], b[o + 2], b[o + 3]])
}

/// Fast O(N) in-memory check whether a parsed SRAW v3 clip carries any gyro data.
pub fn clip_has_gyro(meta: &SrawMetadata, entries: &[FrameEntry]) -> bool {
    !meta.tail_gyro.is_empty()
        || entries
            .iter()
            .any(|e| e.gyro_bytes as usize >= GYRO_SLOT_HDR_BYTES && e.gyro_slots > 0)
}

#[derive(Debug, Clone)]
pub struct GeneratedGcsv {
    pub bytes: Vec<u8>,
    pub slots: usize,
    pub samples: usize,
    pub hz: u32,
}

struct SampleRow {
    t_us: f64,
    gx: i32,
    gy: i32,
    gz: i32,
    ax: i16,
    ay: i16,
    az: i16,
}

/// Resolve rolling-shutter readout duration (ms) for Sony ILCE-7M4 sensor modes.
/// Prefers explicit SRAW v3.1 `GEOM` TLV readout time when present, then falls back
/// to CPAPP-B.BIN ROM timing tables (`sub_130198`) verified against real-device RTMD.
pub fn default_readout_ms(meta: &SrawMetadata) -> f64 {
    if let Some(ms) = meta.stlv.geom_readout_ms() {
        return ms;
    }
    let fps = if meta.fps_num > 0 && meta.fps_den > 0 {
        (meta.fps_num as f64) / (meta.fps_den as f64)
    } else {
        0.0
    };
    let is_pal = fps > 0.0
        && ((fps - 25.0).abs() < 0.5 || (fps - 50.0).abs() < 0.5 || (fps - 100.0).abs() < 0.5);
    let is_24p = fps > 0.0 && (fps - 23.976).abs() < 0.2;

    match meta.mode_key {
        0x5002 => {
            if is_pal {
                11.563
            } else {
                11.551
            }
        }
        0x5220 => 8.961,
        0x0880 | 0x0820 => {
            if is_pal {
                26.727
            } else {
                26.734
            }
        }
        0x08C0 => {
            if is_pal {
                26.727
            } else {
                26.797
            }
        }
        0x0821 => {
            if is_pal {
                13.012
            } else {
                12.996
            }
        }
        0x0882 => 18.898,
        0x0822 => {
            if is_pal {
                16.586
            } else {
                16.566
            }
        }
        0x0823 => {
            if is_pal {
                15.414
            } else {
                15.398
            }
        }
        0x0AE0 => {
            if is_pal {
                6.504
            } else {
                6.523
            }
        }
        0x0B20 => 8.910,
        0x0BC0 => {
            if is_pal {
                8.910
            } else {
                8.934
            }
        }
        0 => {
            let w = if meta.active_w > 0 {
                meta.active_w
            } else {
                meta.width
            };
            let h = if meta.active_h > 0 {
                meta.active_h
            } else {
                meta.height
            };
            match (w, h) {
                (3504 | 3520, 2336) => {
                    if is_pal {
                        11.563
                    } else {
                        11.551
                    }
                }
                (3200, 1792) => 8.961,
                (7008, 3942) | (7040, 3960) => {
                    if is_24p {
                        26.797
                    } else if is_pal {
                        26.727
                    } else {
                        26.734
                    }
                }
                (4672, 2628) => {
                    if is_pal {
                        13.012
                    } else {
                        12.996
                    }
                }
                (5760, 3240) => 18.898,
                (5024, 3350) => {
                    if is_pal {
                        16.586
                    } else {
                        16.566
                    }
                }
                (4672, 3114) => {
                    if is_pal {
                        15.414
                    } else {
                        15.398
                    }
                }
                (2334, 1314) | (2368, 1322) => {
                    if fps >= 90.0 {
                        if is_pal {
                            6.504
                        } else {
                            6.523
                        }
                    } else if is_24p {
                        8.934
                    } else {
                        8.910
                    }
                }
                _ => 0.0,
            }
        }
        other => {
            eprintln!(
                "[gyro] WARN: unknown mode_key=0x{:04X} ({}x{} @{:.2}fps); rolling-shutter readout time unavailable",
                other, meta.active_w, meta.active_h, fps
            );
            0.0
        }
    }
}

/// Infer EXIF Orientation (Tag 274: 1=Normal, 3=180°, 6=90° CW, 8=90° CCW) from a gated
/// gravity vector `[ax, ay, az]` in g-units (decoupled from mechanical IMU `"XYZ"` axes).
/// Returns `None` when motion/tilt violates the `[0.85g, 1.15g]` magnitude or `|a_axis| > 0.7g` gate.
pub fn exif_orientation_from_gravity(g_xyz: [f64; 3]) -> Option<u16> {
    let [gx, gy, gz] = g_xyz;
    if !gx.is_finite() || !gy.is_finite() || !gz.is_finite() {
        return None;
    }
    let norm = (gx * gx + gy * gy + gz * gz).sqrt();
    if !(0.85..=1.15).contains(&norm) {
        return None;
    }
    let ax = gx.abs();
    let ay = gy.abs();
    let az = gz.abs();
    // Require clear horizontal/vertical gravity dominance (not flat top-down / bottom-up)
    if ax <= 0.7 && ay <= 0.7 {
        return None;
    }
    if az > ax && az > ay {
        return None;
    }
    if ay >= ax {
        if gy >= 0.7 {
            Some(1) // Landscape normal
        } else if gy <= -0.7 {
            Some(3) // Landscape 180° inverted
        } else {
            None
        }
    } else if gx >= 0.7 {
        Some(6) // Portrait 90° CW
    } else if gx <= -0.7 {
        Some(8) // Portrait 90° CCW
    } else {
        None
    }
}

/// Estimate EXIF Orientation (Tag 274) from `GEOM` TLV gravity vector or median-filtered
/// opening `0.5–1.0 s` window of inline 2000 Hz LMB accelerometer samples.
/// Never alters Gyroflow's mechanical IMU axis string (`"XYZ"`).
pub fn estimate_exif_orientation_from_clip(
    file: &File,
    meta: &SrawMetadata,
    entries: &[FrameEntry],
) -> Option<u16> {
    if let Some(g) = meta.stlv.geom_gravity() {
        return exif_orientation_from_gravity(g);
    }
    let cal = &meta.gyro_calib;
    let scale_a = if cal.scale_accel.is_finite() && cal.scale_accel > 1.0 {
        cal.scale_accel as f64
    } else {
        8192.0
    };
    let off_ax = cal.accel_offset[0] as f64;
    let off_ay = cal.accel_offset[1] as f64;
    let off_az = cal.accel_offset[2] as f64;
    let max_samples = (cal.hz as usize).clamp(500, 2000); // ~0.5..1.0 s window

    let mut xs = Vec::with_capacity(max_samples);
    let mut ys = Vec::with_capacity(max_samples);
    let mut zs = Vec::with_capacity(max_samples);
    let mut chunk_buf = Vec::new();

    for e in entries {
        if xs.len() >= max_samples {
            break;
        }
        let gbytes = e.gyro_bytes as usize;
        let gslots = e.gyro_slots as usize;
        if gbytes < GYRO_SLOT_HDR_BYTES || gslots == 0 {
            continue;
        }
        let Some(off) = e
            .file_offset
            .checked_add(meta.frame_hdr_size)
            .and_then(|v| v.checked_add(e.payload_len as u64))
        else {
            continue;
        };
        chunk_buf.resize(gbytes, 0);
        if read_exact_at(file, off, &mut chunk_buf).is_err() {
            continue;
        }
        let mut pos = 0usize;
        let mut local = 0usize;
        while pos + GYRO_SLOT_HDR_BYTES <= chunk_buf.len() && local < gslots && xs.len() < max_samples {
            let scnt = chunk_buf[pos + 20] as usize;
            if scnt == 0 || scnt > 44 {
                break;
            }
            pos += GYRO_SLOT_HDR_BYTES;
            let need = scnt * 12;
            if pos + need > chunk_buf.len() {
                break;
            }
            for s in 0..scnt {
                if xs.len() >= max_samples {
                    break;
                }
                let so = pos + s * 12;
                xs.push((r_i16(&chunk_buf, so + 6) as f64 - off_ax) / scale_a);
                ys.push((r_i16(&chunk_buf, so + 8) as f64 - off_ay) / scale_a);
                zs.push((r_i16(&chunk_buf, so + 10) as f64 - off_az) / scale_a);
            }
            pos += need;
            local += 1;
        }
    }

    if xs.len() < 40 {
        return None;
    }
    let median = |v: &mut Vec<f64>| -> f64 {
        v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        v[v.len() / 2]
    };
    exif_orientation_from_gravity([median(&mut xs), median(&mut ys), median(&mut zs)])
}

/// Generate a complete Gyroflow v1.3 `.gcsv` payload in memory from a SRAW v3 file.
/// Returns `Ok(None)` if no valid gyro slots exist in the clip.
/// `readout_ms`: `> 0.0` overrides, `0.0` auto-resolves via `default_readout_ms(meta)`, `< 0.0` omits.
pub fn generate_gcsv_bytes(
    file: &File,
    meta: &SrawMetadata,
    entries: &[FrameEntry],
    orientation: &str,
    readout_ms: f64,
) -> io::Result<Option<GeneratedGcsv>> {
    let cal = &meta.gyro_calib;
    let hz_gyro = cal.hz.max(1);
    let scale_g = if cal.scale_gyro.is_finite() && cal.scale_gyro > 1.0 {
        cal.scale_gyro as f64
    } else {
        65.5
    };
    let scale_a = if cal.scale_accel.is_finite() && cal.scale_accel > 1.0 {
        cal.scale_accel as f64
    } else {
        8192.0
    };
    let off_ax = cal.accel_offset[0] as f64;
    let off_ay = cal.accel_offset[1] as f64;
    let off_az = cal.accel_offset[2] as f64;
    let dly_us = cal.dly_us as f64;
    let ts_res_us = cal.ts_res_us.max(1) as f64;
    let dt_us_nom = 1_000_000.0 / (hz_gyro as f64);

    let est_samples = if cal.samples_total > 0 {
        (cal.samples_total as usize).min(16_000_000)
    } else {
        entries.len().saturating_mul(40).min(16_000_000)
    };
    let mut rows: Vec<SampleRow> = Vec::with_capacity(est_samples);
    let mut parsed_slots: usize = 0;
    let mut t0_offset_us: Option<f64> = None;
    let mut cur_t_us: f64 = 0.0;
    let mut prev_lseq: Option<u32> = None;

    let mut consume_chunk = |buf: &[u8], max_slots: Option<usize>| {
        let total = buf.len();
        let mut pos = 0usize;
        let mut local = 0usize;
        while pos + GYRO_SLOT_HDR_BYTES <= total && max_slots.map_or(true, |m| local < m) {
            let lseq = r_u32(buf, pos);
            let fms_x1000 = r_u32(buf, pos + 8);
            let gbx = r_i16(buf, pos + 12) as i32;
            let gby = r_i16(buf, pos + 14) as i32;
            let gbz = r_i16(buf, pos + 16) as i32;
            let vsub = r_u16(buf, pos + 18) as f64;
            let scnt = buf[pos + 20] as usize;
            let vidx = buf[pos + 21];
            if scnt == 0 || scnt > 44 {
                break;
            }
            pos += GYRO_SLOT_HDR_BYTES;
            let need = scnt * 12;
            if pos + need > total {
                break;
            }
            let slot_dur_us = if (500..=1_000_000).contains(&fms_x1000) {
                fms_x1000 as f64
            } else {
                (scnt as f64) * dt_us_nom
            };
            if let Some(prev) = prev_lseq {
                let gap = lseq.wrapping_sub(prev) & 0x00FF_FFFF;
                if gap > 1 && gap < 0x0080_0000 {
                    cur_t_us += ((gap - 1) as f64) * slot_dur_us;
                }
            }
            prev_lseq = Some(lseq);
            if t0_offset_us.is_none() {
                // Match Sony libmpr.so ExecuteSerialize_Gyroscope (sub_19A36C):
                //   t_sample0_rel_vsync = +vsub * ts_res_us - vidx * dt_us_nom - dly_us
                //   => t(s) = cur_t_us + s * dt_us_nom - t0_offset_us
                t0_offset_us = Some(if vidx != 0xFF && (vidx as usize) < scnt {
                    (vidx as f64) * dt_us_nom - vsub * ts_res_us + dly_us
                } else {
                    dly_us
                });
            }

            for s in 0..scnt {
                let so = pos + s * 12;
                let gx = r_i16(buf, so) as i32 - gbx;
                let gy = r_i16(buf, so + 2) as i32 - gby;
                let gz = r_i16(buf, so + 4) as i32 - gbz;
                let ax = r_i16(buf, so + 6);
                let ay = r_i16(buf, so + 8);
                let az = r_i16(buf, so + 10);
                rows.push(SampleRow {
                    t_us: cur_t_us + (s as f64) * dt_us_nom,
                    gx,
                    gy,
                    gz,
                    ax,
                    ay,
                    az,
                });
            }
            cur_t_us += (scnt as f64) * dt_us_nom;
            pos += need;
            local += 1;
            parsed_slots += 1;
        }
    };

    let mut chunk_buf = Vec::new();
    for e in entries {
        let gbytes = e.gyro_bytes as usize;
        let gslots = e.gyro_slots as usize;
        if gbytes >= GYRO_SLOT_HDR_BYTES && gslots > 0 {
            let Some(off) = e
                .file_offset
                .checked_add(meta.frame_hdr_size)
                .and_then(|v| v.checked_add(e.payload_len as u64))
            else {
                continue;
            };
            chunk_buf.resize(gbytes, 0);
            if read_exact_at(file, off, &mut chunk_buf).is_ok() {
                consume_chunk(&chunk_buf, Some(gslots));
            }
        }
    }
    if !meta.tail_gyro.is_empty() {
        consume_chunk(&meta.tail_gyro, None);
    }

    if rows.is_empty() {
        return Ok(None);
    }

    let gscale_rads = (std::f64::consts::PI / 180.0) / scale_g;
    let ascale_g = 1.0 / scale_a;
    let reel = if !meta.reel_name.is_empty() {
        meta.reel_name.as_str()
    } else {
        meta.path
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("SRAW")
    };
    let lens = if !meta.clip_lens_model.is_empty() {
        meta.clip_lens_model.as_str()
    } else {
        "Unknown"
    };

    let mut out = String::with_capacity(512 + rows.len() * 44);
    let _ = writeln!(out, "GYROFLOW IMU LOG");
    let _ = writeln!(out, "version,1.3");
    let _ = writeln!(out, "id,Sony_ILCE-7M4_RAW");
    let _ = writeln!(out, "orientation,{}", orientation);
    let _ = writeln!(
        out,
        "note,Sony ILCE-7M4 SRAW v3 Native {}Hz Inline LMB IMU (dly={}us slots={})",
        hz_gyro, cal.dly_us, parsed_slots
    );
    let _ = writeln!(out, "fwversion,6.02-v27");
    let _ = writeln!(out, "vendor,Sony");
    let _ = writeln!(out, "videofilename,{}", reel);
    let _ = writeln!(out, "lensprofile,{}", lens);
    let _ = writeln!(out, "tscale,0.000001");
    let _ = writeln!(out, "gscale,{:.10}", gscale_rads);
    let _ = writeln!(out, "ascale,{:.10}", ascale_g);
    let eff_readout_ms = if readout_ms > 0.0 {
        readout_ms
    } else if readout_ms < 0.0 {
        0.0
    } else {
        default_readout_ms(meta)
    };
    if eff_readout_ms > 0.0 {
        let _ = writeln!(out, "frame_readout_time,{:.3}", eff_readout_ms);
    }
    let _ = writeln!(out, "t,gx,gy,gz,ax,ay,az");

    let t0 = t0_offset_us.unwrap_or(0.0);
    let zero_accel_off = off_ax == 0.0 && off_ay == 0.0 && off_az == 0.0;
    for r in &rows {
        let t = (r.t_us - t0).round_ties_even() as i64;
        if zero_accel_off {
            let _ = writeln!(
                out,
                "{},{},{},{},{}.0,{}.0,{}.0",
                t, r.gx, r.gy, r.gz, r.ax, r.ay, r.az
            );
        } else {
            let ax = format_f64_2((r.ax as f64) - off_ax);
            let ay = format_f64_2((r.ay as f64) - off_ay);
            let az = format_f64_2((r.az as f64) - off_az);
            let _ = writeln!(
                out,
                "{},{},{},{},{},{},{}",
                t, r.gx, r.gy, r.gz, ax, ay, az
            );
        }
    }

    Ok(Some(GeneratedGcsv {
        samples: rows.len(),
        bytes: out.into_bytes(),
        slots: parsed_slots,
        hz: hz_gyro,
    }))
}

#[inline]
fn format_f64_2(v: f64) -> String {
    let r = (v * 100.0).round_ties_even() / 100.0;
    let r = if r == 0.0 { 0.0 } else { r };
    // Match Python float formatting for values rounded to 2 decimals (e.g. 12.0, 12.5, 12.34)
    let mut s = format!("{:.2}", r);
    if s.ends_with('0') && !s.ends_with(".0") {
        s.pop();
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sraw::{fnv1a_64, parse_sraw, SRAW_FILE_MAGIC, SRAW_FRAME_MAGIC, SRAW_INDX_MAGIC};

    fn make_gyro_slot(lseq: u32, bias: [i16; 3], vidx: u8, vsub: u16, samples: &[[i16; 6]]) -> Vec<u8> {
        let mut slot = vec![0u8; GYRO_SLOT_HDR_BYTES + samples.len() * 12];
        slot[0..4].copy_from_slice(&lseq.to_le_bytes());
        slot[8..12].copy_from_slice(&16683u32.to_le_bytes());
        slot[12..14].copy_from_slice(&bias[0].to_le_bytes());
        slot[14..16].copy_from_slice(&bias[1].to_le_bytes());
        slot[16..18].copy_from_slice(&bias[2].to_le_bytes());
        slot[18..20].copy_from_slice(&vsub.to_le_bytes());
        slot[20] = samples.len() as u8;
        slot[21] = vidx;
        for (i, s) in samples.iter().enumerate() {
            let o = GYRO_SLOT_HDR_BYTES + i * 12;
            for (c, &v) in s.iter().enumerate() {
                slot[o + c * 2..o + c * 2 + 2].copy_from_slice(&v.to_le_bytes());
            }
        }
        slot
    }

    #[test]
    fn test_generate_gcsv_inline_and_tail_with_gap() {
        let dir = std::env::temp_dir().join(format!("sraw_gyro_test_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let p = dir.join("TEST01.SRAW");

        let slot0 = make_gyro_slot(10, [5, -3, 2], 1, 100, &[[15, 7, 12, 100, -200, 8192], [25, -13, 22, 110, -210, 8200]]);
        let slot_tail = make_gyro_slot(12, [1, 1, 1], 0xFF, 0, &[[11, 21, 31, 120, -220, 8190]]);

        let payload = vec![0u8; 64 * 2];
        let hdr_sz = 4096usize;
        let fhdr_sz = 64usize;
        let f0_off = hdr_sz as u64;
        let index_off = f0_off + (fhdr_sz + payload.len() + slot0.len()) as u64;

        let mut hdr = vec![0u8; hdr_sz];
        hdr[0..8].copy_from_slice(SRAW_FILE_MAGIC);
        hdr[8..12].copy_from_slice(&3u32.to_le_bytes());
        hdr[16..20].copy_from_slice(&64u32.to_le_bytes());
        hdr[20..24].copy_from_slice(&2u32.to_le_bytes());
        hdr[40..48].copy_from_slice(&1u64.to_le_bytes());
        hdr[48..52].copy_from_slice(&6u32.to_le_bytes());
        hdr[52..56].copy_from_slice(&60000u32.to_le_bytes());
        hdr[56..60].copy_from_slice(&1001u32.to_le_bytes());
        hdr[64..68].copy_from_slice(&(hdr_sz as u32).to_le_bytes());
        hdr[68..72].copy_from_slice(&(fhdr_sz as u32).to_le_bytes());
        hdr[176..182].copy_from_slice(b"TEST01");
        hdr[264..272].copy_from_slice(&index_off.to_le_bytes());
        hdr[272..282].copy_from_slice(b"FE 35mm F1");
        // P2 gyro calib
        hdr[372..376].copy_from_slice(&2000u32.to_le_bytes());
        hdr[376..380].copy_from_slice(&65.5f32.to_le_bytes());
        hdr[380..384].copy_from_slice(&8192.0f32.to_le_bytes());
        hdr[384..388].copy_from_slice(&0.5f32.to_le_bytes());
        hdr[396..398].copy_from_slice(&1000i16.to_le_bytes());
        hdr[398..400].copy_from_slice(&1u16.to_le_bytes());

        let mut fhdr = vec![0u8; fhdr_sz];
        fhdr[0..4].copy_from_slice(&SRAW_FRAME_MAGIC.to_le_bytes());
        fhdr[8..12].copy_from_slice(&(payload.len() as u32).to_le_bytes());
        fhdr[12..14].copy_from_slice(&(slot0.len() as u16).to_le_bytes());
        fhdr[14] = 1;

        let mut idx_blob = Vec::new();
        idx_blob.extend_from_slice(&f0_off.to_le_bytes());
        idx_blob.extend_from_slice(&(payload.len() as u32).to_le_bytes());
        idx_blob.extend_from_slice(&(slot0.len() as u16).to_le_bytes());
        idx_blob.push(1);
        idx_blob.push(0);
        idx_blob.extend_from_slice(&slot_tail);
        let crc = fnv1a_64(&idx_blob);

        let mut idx_hdr = Vec::with_capacity(32);
        idx_hdr.extend_from_slice(SRAW_INDX_MAGIC);
        idx_hdr.extend_from_slice(&1u32.to_le_bytes());
        idx_hdr.extend_from_slice(&1u32.to_le_bytes());
        idx_hdr.extend_from_slice(&16u32.to_le_bytes());
        idx_hdr.extend_from_slice(&(slot_tail.len() as u32).to_le_bytes());
        idx_hdr.extend_from_slice(&crc.to_le_bytes());

        let mut file_bytes = Vec::new();
        file_bytes.extend_from_slice(&hdr);
        file_bytes.extend_from_slice(&fhdr);
        file_bytes.extend_from_slice(&payload);
        file_bytes.extend_from_slice(&slot0);
        file_bytes.extend_from_slice(&idx_hdr);
        file_bytes.extend_from_slice(&idx_blob);
        std::fs::write(&p, &file_bytes).unwrap();

        let (meta, entries) = parse_sraw(&p).unwrap();
        assert!(clip_has_gyro(&meta, &entries));
        let fp = File::open(&p).unwrap();
        let gcsv = generate_gcsv_bytes(&fp, &meta, &entries, "XYZ", 0.0)
            .unwrap()
            .expect("expected gcsv");
        assert_eq!(gcsv.slots, 2);
        assert_eq!(gcsv.samples, 3);
        let text = String::from_utf8(gcsv.bytes).unwrap();
        assert!(text.starts_with("GYROFLOW IMU LOG\nversion,1.3\n"));
        assert!(text.contains("videofilename,TEST01\n"));
        assert!(text.contains("lensprofile,FE 35mm F1\n"));
        assert!(!text.contains("frame_readout_time,"));
        // Sony sub_19A36C formula: t0 = vidx*dt - vsub*ts_res + dly = 1*500 - 100 + 1000 = 1400
        // => sample 0 at t = -1400, gx=15-5=10, gy=7-(-3)=10, gz=12-2=10, ax=100-0.5=99.5
        assert!(text.contains("-1400,10,10,10,99.5,-200.0,8192.0\n"), "got:\n{}", text);
        // sample 1 at t = -900
        assert!(text.contains("-900,20,-10,20,109.5,-210.0,8200.0\n"), "got:\n{}", text);
        // slot_tail has lseq=12 (gap=2 from 10 -> +1*16683us), cur_t = 1000 + 16683 = 17683, - 1400 = 16283
        assert!(text.contains("16283,10,20,30,119.5,-220.0,8190.0\n"), "got:\n{}", text);

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_default_readout_ms_and_sony_exact_vsync_alignment() {
        let dir = std::env::temp_dir().join(format!("sraw_gyro_ro_test_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);

        // Verify exact mode_key + PAL/NTSC readout table across all supported sensor modes
        let cases: &[(u32, u32, u32, u32, u32, f64)] = &[
            (0x5002, 3504, 2336, 50000, 1000, 11.563),
            (0x5002, 3504, 2336, 60000, 1001, 11.551),
            (0x5220, 3200, 1792, 100000, 1000, 8.961),
            (0x0880, 7008, 3942, 25000, 1000, 26.727),
            (0x0880, 7008, 3942, 30000, 1001, 26.734),
            (0x08C0, 7008, 3942, 24000, 1001, 26.797),
            (0x0821, 4672, 2628, 50000, 1000, 13.012),
            (0x0821, 4672, 2628, 60000, 1001, 12.996),
            (0x0882, 5760, 3240, 50000, 1000, 18.898),
            (0x0822, 5024, 3350, 50000, 1000, 16.586),
            (0x0822, 5024, 3350, 60000, 1001, 16.566),
            (0x0823, 4672, 3114, 50000, 1000, 15.414),
            (0x0823, 4672, 3114, 60000, 1001, 15.398),
            (0x0AE0, 2334, 1314, 100000, 1000, 6.504),
            (0x0AE0, 2334, 1314, 120000, 1001, 6.523),
            (0x0B20, 2334, 1314, 50000, 1000, 8.910),
            (0x0BC0, 2334, 1314, 24000, 1001, 8.934),
            // Geometry fallback when mode_key == 0
            (0, 3504, 2336, 50000, 1000, 11.563),
            (0, 3504, 2336, 60000, 1001, 11.551),
            (0, 3200, 1792, 100000, 1000, 8.961),
        ];

        for &(mode_key, aw, ah, fnum, fden, exp_ro) in cases {
            let p = dir.join(format!("M_{:04X}_{}_{}.SRAW", mode_key, fnum, fden));
            let samples = [[0i16; 6]; 8];
            // Real-device C0039/C0040 VSYNC geometry: vidx=6, vsub=372, dly=800 -> t[0] = -3428 us
            let slot0 = make_gyro_slot(1, [0, 0, 0], 6, 372, &samples);
            let payload = vec![0u8; 64 * 2];
            let hdr_sz = 4096usize;
            let fhdr_sz = 64usize;
            let f0_off = hdr_sz as u64;
            let index_off = f0_off + (fhdr_sz + payload.len() + slot0.len()) as u64;

            let mut hdr = vec![0u8; hdr_sz];
            hdr[0..8].copy_from_slice(SRAW_FILE_MAGIC);
            hdr[8..12].copy_from_slice(&3u32.to_le_bytes());
            hdr[12..16].copy_from_slice(&mode_key.to_le_bytes());
            hdr[16..20].copy_from_slice(&aw.to_le_bytes());
            hdr[20..24].copy_from_slice(&ah.to_le_bytes());
            hdr[24..28].copy_from_slice(&aw.to_le_bytes());
            hdr[28..32].copy_from_slice(&ah.to_le_bytes());
            hdr[40..48].copy_from_slice(&1u64.to_le_bytes());
            hdr[48..52].copy_from_slice(&6u32.to_le_bytes());
            hdr[52..56].copy_from_slice(&fnum.to_le_bytes());
            hdr[56..60].copy_from_slice(&fden.to_le_bytes());
            hdr[64..68].copy_from_slice(&(hdr_sz as u32).to_le_bytes());
            hdr[68..72].copy_from_slice(&(fhdr_sz as u32).to_le_bytes());
            hdr[264..272].copy_from_slice(&index_off.to_le_bytes());
            hdr[372..376].copy_from_slice(&2000u32.to_le_bytes());
            hdr[376..380].copy_from_slice(&65.5f32.to_le_bytes());
            hdr[380..384].copy_from_slice(&8192.0f32.to_le_bytes());
            hdr[396..398].copy_from_slice(&800i16.to_le_bytes());
            hdr[398..400].copy_from_slice(&1u16.to_le_bytes());

            let mut fhdr = vec![0u8; fhdr_sz];
            fhdr[0..4].copy_from_slice(&SRAW_FRAME_MAGIC.to_le_bytes());
            fhdr[8..12].copy_from_slice(&(payload.len() as u32).to_le_bytes());
            fhdr[12..14].copy_from_slice(&(slot0.len() as u16).to_le_bytes());
            fhdr[14] = 1;

            let mut idx_blob = Vec::new();
            idx_blob.extend_from_slice(&f0_off.to_le_bytes());
            idx_blob.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            idx_blob.extend_from_slice(&(slot0.len() as u16).to_le_bytes());
            idx_blob.push(1);
            idx_blob.push(0);
            let crc = fnv1a_64(&idx_blob);

            let mut idx_hdr = Vec::with_capacity(32);
            idx_hdr.extend_from_slice(SRAW_INDX_MAGIC);
            idx_hdr.extend_from_slice(&1u32.to_le_bytes());
            idx_hdr.extend_from_slice(&1u32.to_le_bytes());
            idx_hdr.extend_from_slice(&16u32.to_le_bytes());
            idx_hdr.extend_from_slice(&0u32.to_le_bytes());
            idx_hdr.extend_from_slice(&crc.to_le_bytes());

            let mut fb = Vec::new();
            fb.extend_from_slice(&hdr);
            fb.extend_from_slice(&fhdr);
            fb.extend_from_slice(&payload);
            fb.extend_from_slice(&slot0);
            fb.extend_from_slice(&idx_hdr);
            fb.extend_from_slice(&idx_blob);
            std::fs::write(&p, &fb).unwrap();

            let (meta, entries) = parse_sraw(&p).unwrap();
            assert!(
                (default_readout_ms(&meta) - exp_ro).abs() < 1e-6,
                "mode=0x{:04X} {}/{}: got {}",
                mode_key,
                fnum,
                fden,
                default_readout_ms(&meta)
            );
            let fp = File::open(&p).unwrap();
            let gcsv = generate_gcsv_bytes(&fp, &meta, &entries, "XYZ", 0.0)
                .unwrap()
                .expect("expected gcsv");
            let text = String::from_utf8(gcsv.bytes).unwrap();
            let exp_line = format!("frame_readout_time,{:.3}\n", exp_ro);
            assert!(text.contains(&exp_line), "missing {} in:\n{}", exp_line, text);
            assert!(text.contains("-3428,0,0,0,0.0,0.0,0.0\n"), "t0 mismatch in:\n{}", text);
        }

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_exif_orientation_from_gravity_gating() {
        assert_eq!(exif_orientation_from_gravity([0.02, 0.99, 0.05]), Some(1));
        assert_eq!(exif_orientation_from_gravity([-0.03, -0.98, 0.04]), Some(3));
        assert_eq!(exif_orientation_from_gravity([0.97, 0.05, 0.02]), Some(6));
        assert_eq!(exif_orientation_from_gravity([-0.96, -0.04, 0.03]), Some(8));
        // Flat top-down (Z-axis dominant) or excessive motion (>1.15g) must be gated out
        assert_eq!(exif_orientation_from_gravity([0.0, 0.0, 1.0]), None);
        assert_eq!(exif_orientation_from_gravity([0.0, 1.5, 0.0]), None);
        assert_eq!(exif_orientation_from_gravity([0.5, 0.5, 0.5]), None);
    }
}
