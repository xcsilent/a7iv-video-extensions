# SRAW v3 二进制格式与解析开发标准

**适用设备**：Sony A7 IV (`ILCE-7M4` 固件 v6.02 扩展录制)  
**规范版本**：SRAW Format v3 (`A7M4SRAW` / `FRM3` / `A7M4INDX`)  
**字节序**：全文件统一采用 **Little-Endian（小端序）**

本标准定义 SRAW v3 文件的二进制布局、索引校验机制、时间码与伴随音频同步规则、无损裁切不变量，以及第三方解析器/工具开发必须遵循的健壮性要求。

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
| `88` | 4 | `u32` | `reserved_cf` | 保留字段 |
| `92` | 4 | `u32` | `reserved_svfc` | 保留字段 |
| `96` | 4 | `i32` | `sync_adjust_frames` | **诊断记录字段**：相机录制时已直接在伴随 `.WAV` 头部施加的音画同步预裁切采样数（播放器与无损裁切**不得**重复加减此值） |
| `100` | 4 | `u32` | `tc_packed` | 起始时间码，BCD 打包格式 `HH:MM:SS:FF`（bit 6 of `FF` 为 DF 标志；`>=100p` 遵循 SMPTE ST 12-3 半时基，详见第 5 节） |
| `104` | 8 | `u64` | `bext_time_ref` | BWF `bext` 起始时间参考（采样点计数，与伴随 `.WAV` `bext+338` 一致） |
| `112` | 4 | `u32` | `audio_sr` | 伴随音频采样率（如 `48000`） |
| `116` | 2 | `u16` | `audio_ch` | 伴随音频声道数（如 `2`） |
| `118` | 2 | `u16` | `audio_bits` | 伴随音频位深（如 `16` / `24`） |
| `120` | 4 | `u32` | `reserved_sm` | 保留字段 |
| `124` | 4 | `u32` | `wb_kelvin` | 录制时相机白平衡色温（K） |
| `176` | 32 | `[u8; 32]` | `reel_name` | 卷号（NUL 结尾 ASCII 字符串） |
| `208` | 32 | `[u8; 32]` | `wav_name` | 伴随音频文件名（纯文件名，不含路径分隔符；NUL 结尾 ASCII） |
| `240` | 24 | `[u8; 24]` | `datetime_str` | 录制日期时间字符串（NUL 结尾 ASCII） |
| `264` | 8 | `u64` | `index_off` | 尾部 `A7M4INDX` 索引表起始字节偏移量；`0` 表示无索引 |
| `400` | 4 | `u32` | `gyro_slots_total` | 全部保留帧（含尾部陀螺仪）累计陀螺仪槽位数 |
| `404` | 4 | `u32` | `gyro_samples_total` | 累计陀螺仪采样点数（每 512B 槽位含 40 个采样点） |
| `408` | 4 | `u32` | `first_lmb_seq` | 首帧陀螺仪起始序列号 |

---

## 3. 帧块结构（`FRM3`）与载荷编码

每一帧由「帧头 + 原始载荷 + 陀螺仪尾数据」连续拼接而成，总步进长度为：

$$\text{step} = \text{frame\_hdr\_size} + \text{payload\_len} + \text{gyro\_bytes}$$

### 3.1 `FRM3` 帧头（至少 `64` 字节）

| 偏移 | 长度 | 类型 | 字段名 | 说明 |
| :---: | :---: | :--- | :--- | :--- |
| `0` | 4 | `u32` | `frame_magic` | 固定 `"FRM3"`（小端整数 `0x334D5246`） |
| `4` | 4 | `u32` | `reserved` | 保留 / 帧序号辅助字段 |
| `8` | 4 | `u32` | `payload_len` | 紧随帧头之后的 RAW 载荷字节数 |
| `12` | 2 | `u16` | `gyro_bytes` | 紧随 RAW 载荷之后的陀螺仪元数据字节数 |
| `14` | 1 | `u8` | `gyro_slots` | 陀螺仪采样槽位数量 |
| `15` | 1 | `u8` | `flags` | 帧状态标志位 |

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
- `DF = (tc & 0x40) != 0`（Drop-Frame 标志位，前移时必须原样保留）
- `FF = decode_bcd(tc & 0x3F)`
- **SMPTE ST 12-3 高帧率规则**：当标称帧率 `round(fps_num / fps_den) >= 100`（如 100p / 119.88p / 120p）时，时间码采用半时基（`tb = raw_tb / 2`），每 2 个视频帧递增 1 个时间码帧（`step = delta_frames / 2`）。

### 5.2 伴随 `.WAV` 音画同步
播放器优先按经路径净化校验的文件头 `wav_name` 查找同目录音频文件（拒绝绝对路径与 `..` / 路径分隔符）；若缺失则回退查找同主文件名 `.WAV`/`.wav`。相机录制端已在写入 `.WAV` 时直接完成了 `sync_adjust_frames`（`+96`）对齐，因此 `.WAV` 第 `0` 个采样点即与视频第 `0` 帧对齐，帧索引 `frame_idx` 对应的精确采样位置为：

$$\text{sample\_offset} = \left\lfloor \frac{\text{frame\_idx} \cdot \text{audio\_sr} \cdot \text{fps\_den} + \lfloor \text{fps\_num} / 2 \rfloor}{\text{fps\_num}} \right\rfloor$$

### 5.3 无损裁切写入不变量
任何工具对 SRAW v3 执行帧级无损裁切（保留闭区间 `[in_f, out_f]`）时，**必须同时维护以下 6 条不变量**：
1. **文件头更新**：写入新的 `num_frames_hdr = kept_frames`、`index_off = new_index_off`、前移 `in_f` 帧后的 `tc_packed`、前移对应采样数的 `bext_time_ref`（`+104`）、重算后的 `+400..412` 陀螺仪统计（`gyro_slots_total` / `gyro_samples_total` / `first_lmb_seq`），以及新伴随 WAV 的 `wav_name`；
2. **帧头原样保留**：不得篡改 `FRM3` 内部字节，`payload_len` 与 `gyro_bytes` 保持不变；
3. **索引偏移与尾部陀螺仪**：每条 `FrameEntry.file_offset` 必须精确指向新文件中的 `FRM3` 起始字节；当 `out_f` 包含原文件最后一帧时，必须原样保留 `tail_gyro` 与 `tail_gbytes`；
4. **CRC 重算**：重写 `A7M4INDX` 头与所有 `FrameEntry`（及保留的 `tail_gyro`），并以标准 FNV-1a 64-bit 重算 `stored_crc`；
5. **伴随 WAV 字节与 BWF 保护**：原样保留源 `fmt ` Chunk（兼容 `WAVE_FORMAT_EXTENSIBLE`）与 `bext` Chunk（将 `bext+338` `TimeReference` 前移 `start_sample` 并维持 4096B 扇区对齐），裁切范围以精确 128-bit 有理数算术换算且按 `block_align` 对齐，且必须在覆写 `.SRAW` 前先校验伴随 `.WAV` 裁切成功；
6. **索引条目逐项边界校验**：解析 `A7M4INDX` 时除校验 CRC 外，须验证每条 `FrameEntry` 满足 `file_offset >= header_size`、`payload_len <= 128 MiB` 且 `file_offset + frame_hdr_size + payload_len + gyro_bytes <= file_len`，任一条目越界即回退至 `FRM3` 顺序扫描。

---

## 6. 第三方解析器与工具开发合规清单

开发任何读取或修改 SRAW v3 的工具（播放器、FUSE 虚拟挂载、转码器、剪辑插件）时，必须满足以下工程底线：

- [ ] **溢出防护**：所有 `index_off + 32`、`count * ent_sz`、`off + step` 必须使用饱和或受检算术（`checked_add` / `checked_mul`），严禁裸加法溢出。
- [ ] **内存上限**：读取 `A7M4INDX` 载荷前必须校验上限（建议 `<= 256 MiB`），防止损坏文件头触发 OOM。
- [ ] **维度边界**：校验 `width`、`height` 非零且不超过合理上限（如 `16384`），防止下游 GPU 纹理分配崩溃。
- [ ] **零 `unwrap()` 契约**：生产路径禁止对不可信文件数据、外部进程输出或可选 UI 状态使用 `.unwrap()` / `.expect()`，所有异常须以结构化 `Result` 向上传播并展示可读错误信息。
- [ ] **CinemaDNG 1.4 虚拟映射兼容**：挂载为虚拟 `.dng` 序列时（如 `srawfs`），必须将 `width`/`height`、`black_level`/`white_level`、RGGB CFA 与 `fps_num`/`fps_den` 如实映射至 DNG IFD 标签，确保 DaVinci Resolve / Premiere / Lightroom 可直接识别并套用 DCP/XMP 色彩科学。
