# SRAW v3 / v3.1 二进制格式与解析开发标准

**适用设备**：Sony A7 IV (`ILCE-7M4` 固件 v6.02 扩展录制)  
**规范版本**：SRAW Format v3 / v3.1 (`A7M4SRAW` / `STLV` / `FRM3` / `A7M4INDX`)  
**字节序**：全文件统一采用 **Little-Endian（小端序）**

本标准定义 SRAW v3/v3.1 文件的二进制布局、防毒化 `STLV` 扩展规范、索引校验机制、时间码与伴随音频同步规则、无损裁切不变量、CinemaDNG 色彩/裁剪契约，以及第三方解析器/工具开发必须遵循的健壮性要求。

---

## 1. 文件整体物理结构

```text
+---------------------------------------------------------------+  offset = 0
|  File Header (固定对齐，默认 4096 字节，有效范围 416..=65536)  |
+---------------------------------------------------------------+  offset = header_size
|  Frame 0: [FRM3 Header (frame_hdr_size)]                      |
|           [RAW Payload (payload_len)]                         |
|           [Gyro Tail   (gyro_bytes)]                          |
+---------------------------------------------------------------+
|  Frame 1: ...                                                 |
+---------------------------------------------------------------+
|  ...                                                          |
+---------------------------------------------------------------+
|  Frame N-1: ...                                               |
+---------------------------------------------------------------+  offset = index_off
|  Footer Index Header ("A7M4INDX", 32 字节)                     |
|  FrameEntry Table   (count × 16 字节)                          |
|  Optional Tail Gyro (tail_gbytes 字节)                         |
+---------------------------------------------------------------+  EOF
```

> **设计原则**：文件头长度固定为 `4096` 字节（4 KiB 扇区对齐），任何文件管理器/素材库扫描工具均只需一次 4 KiB `pread` 即可完成 O(1) 元数据探测，无需遍历整段数十 GB 视频。

---

## 2. 文件头（File Header）字段定义

文件头最小有效读取长度为 `416` 字节，标准写入长度为 `4096` 字节（未定义保留区域填 `0x00`）。

| 偏移 (Dec) | 长度 | 类型 | 字段名 | 说明与默认值 |
| :--- | :---: | :--- | :--- | :--- |
| `0` | 8 | `[u8; 8]` | `magic` | 固定 ASCII `"A7M4SRAW"`（必填校验） |
| `8` | 4 | `u32` | `version` | 版本号，当前规范必须为 `3` |
| `12` | 4 | `u32` | `mode_key` | 相机录制模式标识键 |
| `16` | 4 | `u32` | `width` | 传感器 RAW 帧宽度（像素），必须满足 `1..=16384` |
| `20` | 4 | `u32` | `height` | 传感器 RAW 帧高度（像素），必须满足 `1..=16384` |
| `24` | 4 | `u32` | `active_w` | 有效画面宽度；若为 `0` 则回退至 `width` |
| `28` | 4 | `u32` | `active_h` | 有效画面高度；若为 `0` 则回退至 `height` |
| `32` | 8 | `u64` | `frame_bytes` | 单帧名义字节数（RAW16 为 `width * height * 2`） |
| `40` | 8 | `u64` | `num_frames_hdr` | 文件头记录的总帧数（最终帧数以索引表或扫描结果为准） |
| `48` | 4 | `u32` | `raw_fmt` | 载荷编码格式：`6` = **RDC6**（128B 块压缩），`13..=16` = **RAW16**（16-bit 线性 2×2 RGGB 交错）；若为 `0`，当 `frame_bytes >= width * height * 2` 时推断为 `16`，否则为 `6` |
| `52` | 4 | `u32` | `fps_num` | 帧率分子；若 `fps_num == 0` 或 `fps_den == 0` 则成对回退为 `60000 / 1001` |
| `56` | 4 | `u32` | `fps_den` | 帧率分母；须与 `fps_num` 成对校验 |
| `60` | 4 | `u32` | `vfc_us` | 垂直场周期（微秒） |
| `64` | 4 | `u32` | `header_size` | 文件头总字节数；仅当位于 `416..=65536` 时采纳，否则回退为 `4096` |
| `68` | 4 | `u32` | `frame_hdr_size` | 每帧头部字节数；有效范围 `64..=65536` |
| `72` | 4 | `u32` | `cfa` | 拜耳滤色阵列（CFA）排列标识（A7 IV 标准为 `RGGB`） |
| `76` | 4 | `u32` | `black_level` | 黑电平；若为 `0` 默认 `512` |
| `80` | 4 | `u32` | `white_level` | 白电平；若为 `0` 默认 `65535` |
| `84` | 4 | `u32` | `bit_depth` | 位深；若为 `0`，RAW16 默认 `16`，RDC6 默认 `12` |
| `88` | 4 | `u32` | `wb_flags` | 白平衡与色彩空间标志：`bit 0 = 1` 表示 RDC6/RAW 像素已由硬件预乘白平衡（`WB_PREMULTIPLIED`），`bits 1..7 = 1` 表示 `ILCE-7M4 D65` 预乘矩阵空间（消费端必须保留 `UniqueCameraModel = "Sony ILCE-7M4 RDC-RAW"` 与 `AsShotNeutral = [1, 1, 1]`） |
| `92` | 4 | `u32` | `start_vfc_sync_flags` | `bits 0..23` 为首帧 24-bit 硬件 VFC，`bits 24..31` 为录制同步标志位（bit0=首帧VFC有效、bit1=音画VFC同步、bit2=含WAV、bit3=含Gyro、bit4=含A7M4INDX） |
| `96` | 4 | `i32` | `sync_adjust_frames` | **诊断记录字段**：相机录制时已直接在伴随 `.WAV` 头部施加的音画同步预裁切采样数（播放器与无损裁切**不得**重复加减此值） |
| `100` | 4 | `u32` | `tc_packed` | 起始时间码，BCD 打包格式 `HH:MM:SS:FF`（bit 6 of `FF` 为 DF 标志；`>=100p` 遵循 SMPTE ST 12-3 半时基，详见第 5 节） |
| `104` | 8 | `u64` | `bext_time_ref` | BWF `bext` 起始时间参考（采样点计数，与伴随 `.WAV` `bext+338` 一致） |
| `112` | 4 | `u32` | `audio_sr` | 伴随音频采样率（如 `48000`） |
| `116` | 2 | `u16` | `audio_ch` | 伴随音频声道数（如 `2`） |
| `118` | 2 | `u16` | `audio_bits` | 伴随音频位深（如 `16` / `24`） |
| `120` | 4 | `u32` | `media_slot_info` | 录制介质信息：`bits 0..7` 为 1-based 卡槽号，`bits 8..15` 为介质类型（`1=SD, 2=CFexpress, 3=USB SSD`） |
| `124` | 4 | `u32` | `wb_kelvin` | 录制时相机白平衡色温（K） |
| `128` | 16 | `[u8; 16]` | `make` | 机身品牌 NUL 结尾 ASCII（固定 `"SONY"`） |
| `144` | 32 | `[u8; 32]` | `model` | 机身型号 NUL 结尾 ASCII（固定 `"ILCE-7M4"`） |
| `176` | 32 | `[u8; 32]` | `reel_name` | 卷号（NUL 结尾 ASCII 字符串） |
| `208` | 32 | `[u8; 32]` | `wav_name` | 伴随音频文件名（纯文件名，不含路径分隔符；NUL 结尾 ASCII） |
| `240` | 24 | `[u8; 24]` | `datetime_str` | 录制日期时间字符串（NUL 结尾 ASCII，格式 `YYYY-MM-DD HH:MM:SS`） |
| `264` | 8 | `u64` | `index_off` | 尾部 `A7M4INDX` 索引表起始字节偏移量；`0` 表示无索引 |
| `272` | 64 | `[u8; 64]` | `clip_lens_model` | **P1 剪辑级镜头型号**（NUL 结尾 ASCII） |
| `336` | 4 | `u32` | `clip_p1_flags` | P1 有效标志位图（bit0=PRESENT, bit1=ISO, bit2=SHUTTER, bit3=FNUM, bit4=FOCAL, bit5=EV, bit6=WB, bit7=LENS, bit8=ISO_AUTO） |
| `340` | 4 | `u32` | `clip_iso` | 剪辑起始 ISO |
| `344` | 4 | `u32` | `clip_shutter_num` | 快门速度分子 |
| `348` | 4 | `u32` | `clip_shutter_den` | 快门速度分母 |
| `352` | 2 | `u16` | `clip_fnumber_x100` | 光圈值 × 100（如 `280 = F2.8`） |
| `354` | 2 | `u16` | `clip_focal_mm_x10` | 焦距 mm × 10 |
| `356` | 2 | `i16` | `clip_ev_x100` | 曝光补偿 EV × 100 |
| `358` | 1 | `u8` | `clip_wb_mode` | 白平衡模式枚举 |
| `359` | 1 | `u8` | `clip_exp_mode` | 曝光模式枚举 |
| `360` | 1 | `i8` | `clip_wb_ab` | 白平衡 A/B 微调 |
| `361` | 1 | `i8` | `clip_wb_gm` | 白平衡 G/M 微调 |
| `362` | 1 | `u8` | `clip_iso_is_auto` | 自动 ISO 标志 |
| `363` | 1 | `u8` | `clip_lens_attached` | 镜头安装状态 |
| `364` | 8 | `u64` | `clip_uid` | **64-bit 音画配对唯一 ID**（与伴随 `.WAV` `bext+288` OriginatorReference 尾部 16-hex 一致） |
| `372` | 4 | `u32` | `gyro_hz` | **P2 陀螺仪采样率**（Hz，默认 `2000`） |
| `376` | 4 | `f32` | `gyro_scale` | 陀螺仪灵敏度（LSB/(deg/s)，默认 `65.5`） |
| `380` | 4 | `f32` | `accel_scale` | 加速度计灵敏度（LSB/g，默认 `8192.0`） |
| `384` | 12 | `[f32; 3]` | `accel_offset` | 出厂加速度计三轴零偏 `[ox, oy, oz]` |
| `396` | 2 | `i16` | `gyro_dly_us` | 陀螺仪相对 VSync 延迟（微秒，默认 `1056`） |
| `398` | 2 | `u16` | `gyro_ts_res_us` | 时间戳分辨率（微秒，默认 `1`） |
| `400` | 4 | `u32` | `gyro_slots_total` | 全部保留帧（含尾部陀螺仪）累计陀螺仪槽位数 |
| `404` | 4 | `u32` | `gyro_samples_total` | 累计陀螺仪采样点数（每槽位最多 44 点，50p 约 40 点） |
| `408` | 4 | `u32` | `first_lmb_seq` | 首帧陀螺仪起始 24-bit LMB 序列号 |
| `412` | 4 | `u32` | `ring_drops` | 录制期间 Ring/DMM 累计掉帧计数 |

> **像素黑电平与 Overscan 说明**：硅片实测有效像素存在少量 `<512` 负向噪声样本（约 1%），消费端写 DNG 时必须保持 `BlackLevel = 512` 且**严禁截断（clamp）`<512` 原始像素**；编码画幅超出 `active_w × active_h` 的边缘列（如 `2368 -> 2334` 右侧 34 列）属于**有效光敏 overscan 而非光学黑边（OB）**，严禁作为 OB 参与黑电平扣减，仅按模式对应偶对齐 `crop_origin` + `active_w × active_h`（或 DNG `ActiveArea`/`DefaultCrop`）裁切。

### 2.1 SRAW v3.1 头内防毒化 TLV 扩展（`416..4095`，向后兼容 `version = 3`）

解析器必须先确认 `version == 3 && file_len >= 4096`，再探测 `416..420 == "STLV"`（若为全零则为纯 v3.0 文件）：

- **`416..447`（32B `STLV` 总头，落于第 0 扇区 `0..511`）**：
  - `416..420`: `magic` = `"STLV"` (`0x564C5453` LE)
  - `420..422`: `u16 stlv_ver` = `1`
  - `422`: `u8 recording_state`（`0=DIRTY, 1=SEALED, 2=TRIMMED`）
  - `423`: `u8 seq_mode`（`0=CONTIGUOUS, 1=HW_VFC_SKIP`）
  - `424..428`: `u32 tlv_payload_bytes`（自偏移 `512` 起的 TLV 总字节数，`% 8 == 0` 且 `<= 3584`）
  - `428..432`: `u32 reserved`（填 `0`）
  - `432..440`: `u64 bound_hdr_hash64`（FNV-1a 64-bit，仅覆盖旧版 `trim.rs` 易改的基础头切片：`40..48`、`100..112`、`208..240`、`264..272`、`400..412`）
  - `440..448`: `u64 stlv_crc64`（FNV-1a 64-bit，仅覆盖 `416..440` + `512..(512 + tlv_payload_bytes)`）
- **`448..511`**：64 字节扇区对齐保留区（填 `0x00`）。
- **`512..(512 + tlv_payload_bytes)`**：顺序存放 8 字节对齐的 TLV 条目（`u32 tag`, `u16 len`, `u16 flags` [bit0=`DROP_ON_TRIM`], `[u8; len]`, zero-pad to 8B）。
- **三态确定性读取**：
  1. `stlv_crc64` 通过且 `bound_hdr_hash64` 匹配 → **完整态**（全量采信）；
  2. `stlv_crc64` 通过但 `bound_hdr_hash64` 不匹配 → **旧版 v3.0 裁切态**（不报错，自动丢弃 `DROP_ON_TRIM` 条目、保留 `COPY_ON_TRIM` 条目）；
  3. `stlv_crc64` 失败或长度越界/非 8B 对齐 → **损坏/撕裂态**（禁用 `STLV`，安全回退至 `0..415`）。

#### v3.1 TLV Tag 注册表（Little-Endian，遇未知 Tag 按 `8 + align8(len)` 跳过）

| Tag ID | 4CC | 载荷 | `flags` | 载荷布局与语义 |
| :---: | :---: | :---: | :---: | :--- |
| `0x0001` | `TCMX` | 12 B | `COPY` | `u8 tc_source` (0=AP_RTC_TOD, 1=CP_TC_COLLO_LMB), `u8 tc_mode` (0=TOD, 1=RecRun, 2=FreeRun, 3=Ext), `u8 df_flag` (0=NDF, 1=DF), `u8 rsv0`, `u32 user_bits`, `u32 rsv1` |
| `0x0002` | `SQFR` | 16 B | `COPY` | `u32 capture_fps_num`, `u32 capture_fps_den`, `u32 playback_fps_num`, `u32 playback_fps_den`（S&Q 双帧率预留，待 Prop ID 实证后启用） |
| `0x0003` | `GEOM` | 28 B | `COPY` | `u32 readout_time_us`, `u16 active_x`, `u16 active_y`, `u16 active_w`, `u16 active_h`, `u16 sensor_flags` (bit0=APS-C, bit1=RIGHT_OVERSCAN_NOT_OB), `u16 grav_samples` (0=无效), `f32 grav_xyz[3]`（开录前 ~100 ms LMB 门控均值重力矢量：`||g|| ∈ [0.85g, 1.15g]` 且单轴 `std ≤ 0.15g`） |
| `0x0004` | `CLKA` | 40 B | `DROP` | `u64 start_rt_ns`（由 `mpr::time::GetLTM()` 换算的真实 Unix UTC 纪元纳秒，非未同步的内核 `CLOCK_REALTIME`）, `u64 start_mono_ns`, `u64 start_audio_sample`, `u64 stop_mono_ns`, `u64 stop_audio_sample` |
| `0x0005` | `HLTH` | 24 B | `DROP` | `u32 drop_reason_mask` (bit0=DMM, bit1=Ring, bit2=SlowStop, bit3=DMAErr), `u32 ring_peak_pct_x100`, `u32 max_write_us`, `u32 max_copy_us`, `i16 soc_temp_c_x10`, `i16 sensor_temp_c_x10`, `u32 vfc_drop_total` |

#### 容器边界与主版本 `v4` 门禁
- **容器黄金边界（严禁纳入 `STLV`）**：① 不收录 `GAIN` / `BL4C`（实证 RDC6 为硬件 WB 预乘空间且 `CPAPP-B.BIN` 无独立 `Gr/Gb` 符号）；② 不伪造无源 `TimeZone`（UTC 已由 `CLKA.start_rt_ns` + `datetime_str` 本地时间联合承载）；③ 色彩矩阵 / 双光源 DCP / `NoiseProfile (51041)` / 镜头光学表归消费端与离线标定库；④ 监看 LUT、调色与场记归 `.sraw.json` 侧车。
- **升主版本 `v4` 触发红线**（当前 `version = 3` 已满足需求，暂缓）：仅当需要扩容 `FRM3` 帧头（`> 64 B`，纳入逐帧硬件 `frameid_vfc_a`/`vfcMainDiff`/`SET_PROISP_DELAY` 与全帧校验）、新增强制压缩算法或变更 `A7M4INDX` 条目大小/引入 RF64 时，才将偏移 `8` 升为 `4`。

---

## 3. 帧块结构（`FRM3`）与载荷编码

每一帧由「帧头 + 原始载荷 + 陀螺仪尾数据」连续拼接而成，总步进长度为：

$$\text{step} = \text{frame\_hdr\_size} + \text{payload\_len} + \text{gyro\_bytes}$$

### 3.1 `FRM3` 帧头（固定 `64` 字节）

| 偏移 | 长度 | 类型 | 字段名 | 说明 |
| :---: | :---: | :--- | :--- | :--- |
| `0` | 4 | `u32` | `frame_magic` | 固定 `"FRM3"`（小端整数 `0x334D5246`） |
| `4` | 4 | `u32` | `seq` | 帧序号（`seq_mode=0` 为已拷贝计数；`seq_mode=1` 反映真实帧序号/掉帧跳号） |
| `8` | 4 | `u32` | `payload_len` | 紧随帧头之后的 RAW 载荷字节数 |
| `12` | 2 | `u16` | `gyro_bytes` | 紧随 RAW 载荷之后的陀螺仪元数据字节数 |
| `14` | 1 | `u8` | `gyro_slots` | 陀螺仪采样槽位数量 |
| `15` | 1 | `u8` | `flags` | 帧状态标志位（bit0=SAME_SLOT, bit1=P1_PRESENT, bit2=GYRO_INLINE, bit3=SLOT_ID_BIT） |
| `16` | 8 | `u64` | `ts_ns` | 相对首帧的单调时间戳（纳秒） |
| `24` | 8 | `u64` | `head4k_hash64` | FNV-1a 64-bit 快速指纹，**仅覆盖帧载荷前 `min(payload_len, 4096)` 字节**（非全帧完整性校验） |
| `32` | 4 | `u32` | `p1_iso` | 逐帧 ISO |
| `36` | 4 | `u32` | `p1_shutter_num` | 逐帧快门分子 |
| `40` | 4 | `u32` | `p1_shutter_den` | 逐帧快门分母 |
| `44` | 2 | `u16` | `p1_fnumber_x100` | 逐帧光圈值 × 100 |
| `46` | 2 | `u16` | `p1_focal_mm_x10` | 逐帧焦距 mm × 10 |
| `48` | 2 | `i16` | `p1_ev_x100` | 逐帧曝光补偿 EV × 100 |
| `50` | 2 | `u16` | `p1_wb_kelvin` | 逐帧白平衡色温（K） |
| `52` | 1 | `i8` | `p1_wb_ab` | 逐帧白平衡 A/B 微调 |
| `53` | 1 | `i8` | `p1_wb_gm` | 逐帧白平衡 G/M 微调 |
| `54` | 1 | `u8` | `p1_wb_mode` | 逐帧白平衡模式枚举 |
| `55` | 1 | `u8` | `p1_exp_mode` | 逐帧曝光模式枚举 |
| `56` | 4 | `u32` | `p1_flags` | 逐帧 P1 有效标志位图（`bit 0 = P1_FLAG_PRESENT`） |
| `60` | 4 | `u32` | `lmb_seq` | 关联的 24-bit CP LMB 陀螺仪序列号 |

### 3.2 载荷格式说明
- **`RAW16` (`raw_fmt ∈ 13..=16`)**：Sony 2×2 RGGB 4 字节交错 16-bit 无符号小端序拜耳布局，总长度 `width * height * 2` 字节。每个 2×2 超像素（位于 `(2x, 2y)`）连续占用 8 字节：`[R(2y,2x), Gr(2y,2x+1), Gb(2y+1,2x), B(2y+1,2x+1)]`，像素值范围 `[black_level, white_level]`。
- **`RDC6` (`raw_fmt == 6`)**：Sony 硬件 128 字节固定块压缩拜耳码流。每个 128-byte Tile 覆盖 64×2 拜耳像素，包含头部基值/缩放参数与差分编码像素，解析器或 GPU 着色器需按 128-byte 对齐边界解码，避免越界读取。

---

## 4. 尾部索引表（`A7M4INDX`）与容错回退

为实现 O(1) 随机寻帧，正常封尾的 SRAW v3 文件在 `index_off` 处写入索引表：

### 4.1 索引头（32 字节）

| 偏移 | 长度 | 类型 | 字段名 | 说明 |
| :---: | :---: | :--- | :--- | :--- |
| `0` | 8 | `[u8; 8]` | `magic` | 固定 ASCII `"A7M4INDX"` |
| `8` | 4 | `u32` | `iver` | 索引版本，当前必须为 `1` |
| `12` | 4 | `u32` | `count` | 帧条目总数（必须 `> 0`） |
| `16` | 4 | `u32` | `ent_sz` | 单条目字节数，当前必须为 `16` |
| `20` | 4 | `u32` | `tail_gbytes` | 索引表尾部附加陀螺仪字节数 |
| `24` | 8 | `u64` | `stored_crc` | 载荷区 FNV-1a 64-bit 校验和 |

### 4.2 帧索引条目（`FrameEntry`，16 字节/帧）

| 偏移 | 长度 | 类型 | 字段名 | 说明 |
| :---: | :---: | :--- | :--- | :--- |
| `0` | 8 | `u64` | `file_offset` | 该帧 `FRM3` 帧头在文件中的绝对字节偏移 |
| `8` | 4 | `u32` | `payload_len` | RAW 载荷字节数 |
| `12` | 2 | `u16` | `gyro_bytes` | 陀螺仪尾字节数 |
| `14` | 1 | `u8` | `gyro_slots` | 陀螺仪槽位数 |
| `15` | 1 | `u8` | `flags` | 帧标志位 |

### 4.3 FNV-1a 64-bit 校验算法
校验范围覆盖 `index_off + 32` 起始、长度为 `count * 16 + tail_gbytes` 的完整索引载荷区：
- 初始值（Offset Basis）：`0xCBF2_9CE4_8422_2325`
- 质数（Prime）：`0x0000_0100_0000_01B3`
- 逐字节更新：`hash = (hash ^ byte as u64).wrapping_mul(PRIME)`

### 4.4 强制容错回退策略（异常断电/未封尾文件）
当以下任一条件不满足时，解析器 **不得直接报错退出**，而必须从 `offset = header_size` 起顺序扫描 `FRM3` 帧链重建 `Vec<FrameEntry>`：
1. `index_off == 0` 或 `index_off + 32 > file_len`；
2. 索引魔数非 `"A7M4INDX"`、`iver != 1`、`ent_sz != 16` 或 `count == 0`；
3. `fnv1a_64(idx_blob) != stored_crc`；
4. 顺序扫描遇到非 `FRM3` 魔数或 `offset + step > file_len` 时，保留此前全部完整帧并正常返回。

---

## 5. 时间码、音频同步与无损裁切不变量

### 5.1 BCD 打包时间码（`tc_packed`）
`tc_packed` 按高到低字节依次存储两位十进制 BCD 编码的 `HH`、`MM`、`SS`、`FF`（每个半字节必须 `< 10`；`00:00:00:00` 为合法午夜时间码）：
- `HH = decode_bcd((tc >> 24) & 0xFF)`
- `MM = decode_bcd((tc >> 16) & 0xFF)`
- `SS = decode_bcd((tc >> 8)  & 0xFF)`
- `DF = (tc & 0x40) != 0`（当 `tb <= 30` 时；当 `tb > 30` 即 `50p/59.94p/60p` 时，十位 `4..5` 占用 bit 6，故 `FF = decode_bcd(tc & 0x7F)`、DF 标志位于 `bit 7 (0x80)` 或由 v3.1 `TCMX.df_flag` 提供；输出 CinemaDNG Tag `51043` 对 `59.94p DF` 采用 SMPTE ST 12-3 帧对编码 `bcd(ff/2) | 0x40 | ((ff&1)<<7)`）
- `FF = decode_bcd(tc & 0x3F)`（`tb <= 30`）或 `decode_bcd(tc & 0x7F)`（`tb > 30`）
- **SMPTE ST 12-3 高帧率规则**：当标称帧率 `round(fps_num / fps_den) >= 100`（如 100p / 119.88p / 120p）时，时间码采用半时基（`tb = raw_tb / 2`），每 2 个视频帧递增 1 个时间码帧（`step = delta_frames / 2`）。

### 5.2 伴随 `.WAV` 音画同步与 `clip_uid` 配对保护
播放器优先按经路径净化校验的文件头 `wav_name` 查找同目录音频文件（拒绝绝对路径与 `..` / 路径分隔符），其次查找同主文件名 `.WAV`/`.wav`，均缺失且 `clip_uid != 0` 时按 BWF `bext+288` OriginatorReference 尾部 16-hex 匹配改名 `.WAV`。当 SRAW 与伴随 `.WAV` 均携带非零 `clip_uid` 且不相等时，播放器必须显式告警、无损裁切**必须拒绝静默覆写**。相机录制端已在写入 `.WAV` 时直接完成了 `sync_adjust_frames`（`+96`）对齐，因此 `.WAV` 第 `0` 个采样点即与视频第 `0` 帧对齐，帧索引 `frame_idx` 对应的精确采样位置为：

$$\text{sample\_offset} = \left\lfloor \frac{\text{frame\_idx} \cdot \text{audio\_sr} \cdot \text{fps\_den} + \lfloor \text{fps\_num} / 2 \rfloor}{\text{fps\_num}} \right\rfloor$$

### 5.3 无损裁切写入不变量
任何工具对 SRAW v3/v3.1 执行帧级无损裁切（保留闭区间 `[in_f, out_f]`）时，**必须同时维护以下 7 条不变量**：
1. **文件头更新**：写入新的 `num_frames_hdr = kept_frames`、`index_off = new_index_off`、前移 `in_f` 帧后的 `tc_packed`、前移对应采样数的 `bext_time_ref`（`+104`）、重算后的 `+400..412` 陀螺仪统计（`gyro_slots_total` / `gyro_samples_total` / `first_lmb_seq`），以及新伴随 WAV 的 `wav_name`；
2. **`STLV` 扩展维护**：若源文件存在完整或旧版裁切态 `STLV`，必须剥离所有 `DROP_ON_TRIM` 条目（如 `CLKA`/`HLTH`）、搬运 `COPY_ON_TRIM` 条目（如 `TCMX`/`GEOM`），将 `recording_state` 置为 `2 (TRIMMED)`，保留 `seq_mode`，并重算 `tlv_payload_bytes`、`bound_hdr_hash64` 与 `stlv_crc64`；
3. **帧头原样保留**：不得篡改 `FRM3` 内部字节，`payload_len` 与 `gyro_bytes` 保持不变；
4. **索引偏移与尾部陀螺仪**：每条 `FrameEntry.file_offset` 必须精确指向新文件中的 `FRM3` 起始字节；当 `out_f` 包含原文件最后一帧时，必须原样保留 `tail_gyro` 与 `tail_gbytes`；
5. **CRC 重算**：重写 `A7M4INDX` 头与所有 `FrameEntry`（及保留的 `tail_gyro`），并以标准 FNV-1a 64-bit 重算 `stored_crc`；
6. **伴随 WAV 字节与 BWF 保护**：先校验 `bext+288` `clip_uid` 一致性，原样保留源 `fmt ` Chunk（兼容 `WAVE_FORMAT_EXTENSIBLE`）与 `bext` Chunk（将 `bext+338` `TimeReference` 前移 `start_sample` 并维持 4096B 扇区对齐），裁切范围以精确 128-bit 有理数算术换算且按 `block_align` 对齐，且必须在覆写 `.SRAW` 前先校验伴随 `.WAV` 裁切成功；
7. **索引条目逐项边界校验**：解析 `A7M4INDX` 时除校验 CRC 外，须验证每条 `FrameEntry` 满足 `file_offset >= header_size`、`payload_len <= 128 MiB` 且 `file_offset + frame_hdr_size + payload_len + gyro_bytes <= file_len`，任一条目越界即回退至 `FRM3` 顺序扫描。

---

## 6. 第三方解析器与工具开发合规清单

开发任何读取或修改 SRAW v3 的工具（播放器、FUSE 虚拟挂载、转码器、剪辑插件）时，必须满足以下工程底线：

- [ ] **溢出防护**：所有 `index_off + 32`、`count * ent_sz`、`off + step` 必须使用饱和或受检算术（`checked_add` / `checked_mul`），严禁裸加法溢出。
- [ ] **内存上限**：读取 `A7M4INDX` 载荷前必须校验上限（建议 `<= 256 MiB`），防止损坏文件头触发 OOM。
- [ ] **维度边界**：校验 `width`、`height` 非零且不超过合理上限（如 `16384`），防止下游 GPU 纹理分配崩溃。
- [ ] **零 `unwrap()` 契约**：生产路径禁止对不可信文件数据、外部进程输出或可选 UI 状态使用 `.unwrap()` / `.expect()`，所有异常须以结构化 `Result` 向上传播并展示可读错误信息。
- [ ] **CinemaDNG 1.4 色彩与裁剪红线**：
  - **永久保留 `UniqueCameraModel (50708) = "Sony ILCE-7M4 RDC-RAW"`** 与 `AsShotNeutral = [1, 1, 1]`（严禁改为 `"Sony ILCE-7M4"` 套用原生 ARW DCP，否则硬件预乘像素会触发 R +166% / G -50% 品红偏移）；
  - **保留 `<512` 暗部像素**：写 DNG 时保持 `BlackLevel = 512` 且严禁截断 `<512` 负向噪声像素；`BaselineExposure (50730)` 按 `raw_fmt`/`bit_depth` 解耦（RDC6/16-bit `+1.5 EV`），不与 `WhiteLevel` 数值硬耦合；
  - **偶对齐裁剪与旋转解耦**：按模式 `crop_origin`（`0x5002 (6,4)`、`0x5220 (6,16)`、`0x0820..0x08C0 (12,8)`）裁切并同步写入 `DefaultCropOrigin (50719)` / `DefaultCropSize (50720)` / `ActiveArea (50829)`；竖拍朝向由 `GEOM` 或 LMB 加速度计门控驱动 `EXIF Orientation (274)`（实机标定 `gx ≈ -1.0g → EXIF 8`），**绝不修改 Gyroflow `.gcsv` 机械安装轴系 `"XYZ"`**；`seq_mode == 1` 时 DNG `TimeCodes (51043)` 按 `FRM3+4 (seq)` 跳码。
