# SRAW v3 二进制格式标准与机内 USB-C SSD 录制架构

简体中文 | [English](en/sraw-v3-format-and-recording.md) | [返回技术索引](README.md)

本文档完整阐述两大部分：
1. **机内 USB-C SSD 视频 RAW 录制子系统架构**（`RAW6` 插件、`RawPluginBridge`、DWC3 Host 与零二次拷贝 exFAT 直写）；
2. **开放的 SRAW v3（`.SRAW`）二进制容器格式标准**（完整逐字节规范另见 [tools/sraw_studio/docs/SRAW_V3_SPEC.md](../../tools/sraw_studio/docs/SRAW_V3_SPEC.md)）。

---

## 一、机内 USB-C SSD RAW 录制架构

```mermaid
flowchart TB
    subgraph AP["AP: appFw.so + RawPluginBridge (0x8F60F00)"]
        LOADER["统一加载器 /usr/lib/liba7iv_loader.so (v1)<br/>按顺序调用 a7iv_plugin_init()"]
        CORE["单体插件 /usr/lib/librawrec.so (v1)<br/>注册菜单 1568 并承载采集/存储/UI"]
        UI["UI / REC 键 / 状态栏接管<br/>RAW1 · NO SSD · R&REC · 计时/强调框"]
        LOADER --> CORE --> UI
    end

    subgraph CAP["零拷贝采集与元数据包"]
        DMA["CP DDR 双槽 RAW 帧<br/>-> AP DMM (cached + O_SYNC mmap)"]
        RING["4 MiB 对齐无锁环形缓冲<br/>(零二次拷贝)"]
        META["P0 硬件 VFC + RTC SMPTE TC<br/>+ P1 实时 EXIF + 陀螺仪槽位 + BWF WAV"]
        DMA --> RING
        META --> RING
    end

    subgraph USB["外接 USB-C SSD 存储后端"]
        PD["libUsbBusPower::SetPortRole<br/>(/dev/usb/buspwr ioctl 0xF20D)"]
        HOST["libUsbControl::UsbIfWrapper<br/>DWC3 xHCI StartHost / StopHost"]
        EXFAT["用户态零拷贝 exFAT 引擎<br/>O_DIRECT QD=2 直写 /A7IV_RAW/"]
        PD --> HOST --> EXFAT
    end

    CORE --> DMA
    CORE --> PD
    RING --> EXFAT
```

### 关键工程设计

1. **统一加载器 + 单体插件架构（详见 [unified-plugin-loader.md](unified-plugin-loader.md)）**：
   - `appFw.so` 在开机完成扩展格式初始化后加载 `/usr/lib/liba7iv_loader.so`（零 `.init_array` 构造器），通过 `RawPluginBridge`（`0x8F60F00`）统一初始化单体插件 `/usr/lib/librawrec.so`（`v1`），向原厂菜单注册正交的 `RAW Rec`（`menu 1568`）与 Setup > USB 菜单（USB 菜单实现参考 [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) 仓库）；
   - 采集、exFAT 存储与 UI 回调全部收敛至单一 `librawrec.so`（与 `liba7iv_loader.so`、`libclk.so`、`libaf.so` 同置于 `/usr/lib/`，支持 `/log/librawrec.so` 开发覆写与 `/log/disable_rawrec` 止损开关）。
2. **独立 USB-C Host、UASP 32-Stream 与零依赖 exFAT 直写**：
   - 通过 `libUsbBusPower` 与 `libUsbControl` 独立切换 Type-C 供电角色与 DWC3 xHCI Host 模式，不干扰原厂 Wi-Fi / 有线网络与机内 SD/CFexpress 槽位；
   - 配套开源 GPLv2 模块 `/usr/kmod/{uas.ko,usb-storage.ko}`（移除 RTL9210 误封黑名单，构建自 [src/raw_rec/build_uasp_kmod.py](../../src/raw_rec/build_uasp_kmod.py)），支持开机自动移交 **32-stream UASP（`qd=30`）** 与无锁双槽并发 `QD=2` 写入（实测 **943.6 MB/s**）；大帧（>10.48 MiB）在单 20 MiB DMM 内切分 4-Stripe × 6 槽流水线，同时支持 `0.98` 测速门限与持续欠速自动停录保护；
   - 自动探测 `/dev/sd[a-z]` 链路速率（USB SuperSpeed / SuperSpeedPlus）与 exFAT VBR 几何，使用内置 exFAT 引擎以 **4 MiB / 8 MiB 对齐 `O_DIRECT`** 持续写入 `/A7IV_RAW/Cxxxx.SRAW` 与伴随 `Cxxxx.WAV`，每段素材停录后立即 `fdatasync` 并安全卸载（遇 I/O 断盘错误自动跳过元数据落盘防损文件系统）。
3. **机内音画同步与功耗保护**：
   - 伴随 `.WAV` 写入标准 Broadcast WAV（`bext` Chunk 含 `TimeReference`），且机内已完成 `sync_adjust_frames` 对齐（第 0 采样即对齐视频第 0 帧）；
   - 录制期间自动挂起原厂自动关机/休眠策略（UPM MSS + APS 抑制），防止长录中断。

---

## 二、SRAW v3 二进制容器格式概要

**规范版本**：`SRAW Format v3`（`A7M4SRAW` / `FRM3` / `A7M4INDX`），全文件 **Little-Endian（小端序）**。

```text
+---------------------------------------------------------------+  offset = 0
|  File Header (4 KiB 对齐，有效范围 416..=65536 B，默认 4096 B) |
+---------------------------------------------------------------+  offset = header_size
|  Frame 0: [FRM3 Header (frame_hdr_size)]                      |
|           [RAW Payload (payload_len)]                         |
|           [Gyro Tail   (gyro_bytes)]                          |
+---------------------------------------------------------------+
|  Frame 1 .. Frame N-1                                         |
+---------------------------------------------------------------+  offset = index_off
|  Footer Index Header ("A7M4INDX", 32 B, 含 FNV-1a 64-bit CRC) |
|  FrameEntry Table   (count × 16 B)                            |
|  Optional Tail Gyro (tail_gbytes B)                           |
+---------------------------------------------------------------+  EOF
```

### 1. 文件头核心字段（4 KiB O(1) 扫描）
- `0..8`：`magic = "A7M4SRAW"`；`8..12`：`version = 3`；`12..16`：`mode_key`
- `16..32`：`width`、`height`（`1..=16384`）、`active_w`、`active_h`
- `48..52`：`raw_fmt`：
  - **`6` = `RDC6`**：Sony 硬件 128 B 固定块压缩拜耳码流（每 128 B Tile 覆盖 `64×2` 拜耳像素，约 12-bit / ~8 bpp）；
  - **`13..=16` = `RAW16`**：Sony 2×2 RGGB 交错 16-bit 无符号小端线性拜耳（每 2×2 超像素占 8 B：`[R, Gr, Gb, B]`）。
- `52..64`：`fps_num`、`fps_den`、`vfc_us`（垂直场周期 µs）
- `72..88`：`cfa`（RGGB）、`black_level`（默认 `512`）、`white_level`（默认 `65535`）、`bit_depth`
- `96..128`：`sync_adjust_frames`（诊断记录，播放器不得重复偏移）、`tc_packed`（BCD `HH:MM:SS:FF`，`>=100p` 遵循 SMPTE ST 12-3 半时基）、`bext_time_ref`、伴随音频参数（`audio_sr` / `audio_ch` / `audio_bits`）、`wb_kelvin`
- `176..272`：`reel_name`、`wav_name`、`datetime_str`、`index_off`
- `400..412`：`gyro_slots_total`、`gyro_samples_total`（每 512 B 槽位含 40 采样点）、`first_lmb_seq`
- `416..4095`（**SRAW v3.1 `STLV` 扩展区**）：`416..447` 为 32 B `STLV` 总头（独立 `stlv_crc64` 与基础头绑定哈希，防旧版裁切自毒化），`512..4095` 扇区对齐存放 `TCMX`（高精度时间码/帧率）、`GEOM`（含开录重力矢量与裁剪原点）、`CLKA`（由 `mpr::time::GetLTM()` 换算的真实 UTC epoch ns 锚点）与 `HLTH`（掉帧/环健康统计）；同时 `FRM3+4` 升级为单调 `seq_mode=1` 真实帧号以支持掉帧跳号。

### 2. 索引校验与断电容错
- 正常停录在 `index_off` 写入 `"A7M4INDX"` 索引头 + `count × 16 B` 帧条目表 + 尾部陀螺仪，并以 **FNV-1a 64-bit**（Offset Basis `0xCBF29CE484222325`，Prime `0x00000100000001B3`）覆盖校验。
- **强制容错回退**：当 `index_off == 0`、CRC 不匹配或任一索引条目越界（例如录制中意外断电）时，解析器从 `header_size` 起顺序扫描 `FRM3` 帧链重建索引，保留断电前全部完整帧。

### 3. 完整字段表与第三方解析器合规清单
关于全部字段偏移、伴随 `.WAV` 有理数采样同步公式、帧级无损裁切 6 条不变量及 CinemaDNG 1.4 映射规范，请参阅 **[SRAW v3 二进制格式与解析开发标准](../../tools/sraw_studio/docs/SRAW_V3_SPEC.md)** 与 **[SRAW Studio 系统架构文档](../../tools/sraw_studio/docs/ARCHITECTURE.md)**。
