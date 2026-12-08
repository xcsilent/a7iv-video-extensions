# 图像前端、DMM 内存域与多路输出管线

简体中文 | [English](en/isp-and-multi-output-pipeline.md) | [技术索引](README.md)

本文梳理 Sony α7 IV（CXD90057 / BIONZ XR）CP 侧从 **ISP 硬件分层**、**DMM 缓冲分配域** 到 **Pin 0–3 多路输出交接与 `prepared` 对象生命周期** 的完整数据流与接口契约。

---

## 1. 图像全链路过程架构图

```mermaid
flowchart TD
    L0["Layer 0 CamHead (0x241288): SNR / PGA / OLC-KRO / DDX / MXC / SHD / LGA"] --> L1["Layer 1 中段光学与时域 (0x2415D4): Arc -> Cas -> Dcv -> Nrv (3D 时域降噪)"]
    L1 --> L2["Layer 2 空域降噪与显影 (0x241904): Nrs -> Sig (去马赛克) -> Lrc -> Dev (13 子块显影)"]
    L2 --> POST["Post-ISP (0x43B148): TDL (SplitEE 拼合) -> DST/RC (畸变与缩放) -> MBL -> VFX/MLUT -> SRC"]
    POST --> PRE["通道规划与去重 preflight_channels (0x446D7C) -> mapped[0..3]"]
    PRE --> UNIT["DMM Unit 自动选型 setup_channels (0xA1FAE0 / calc_yc_bytes 0x444814)"]
    UNIT --> U661["<= 3.31 MB -> unit 661 / 1219"]
    UNIT --> U729["<= 13.27 MB -> unit 729 (4K 主录)"]
    UNIT --> U1087["> 13.27 MB -> unit 1087 / 1220"]
    U729 --> SYNC["SyncYCOut (0x13CA78): 按 Pin 独立增持 DMM 引用 (0xA328C8) + 写 72 B SSYC"]
    U661 --> SYNC
    SYNC --> P0["Pin 0 (k60_sink_local @ 0xA20550): AV 主录像编码器"]
    SYNC --> P13["Pin 1/2/3 (k60_sink_global @ 0xA20582): LCD / EVF / HDMI / Proxy / UVC"]
    SYNC --> VD["原生 VD 发布链 (0x44FAEC -> 0x451AA2 -> 0x3EB4A4)"]
```

---

## 2. ISP 硬件四层域与每帧软件调度顺序

CP `CamCore` 严格按硬件流水线顺序下发各层配置：

| 硬件层 | 核心子块 | 关键 CP VA | 主要职责 |
| --- | --- | --- | --- |
| **Layer 0 `CamHead`** | `HeadSnr`、`HeadPga/Pwg`、`HeadOlc/Kro`、`HeadDdx`、`HeadMxc`、`HeadShd/Sca`、`HeadLga` | `0x241288`、`0x12DE80`（SplitEE 双核 MMIO `0xF3C10000` / `0xF3510000`） | RAW 前置降噪、预白平衡增益、OLC/KRO 暗电平与 2D 暗电流扣除、静/动态坏点校正 DDX、4 通道串扰、阴影/色彩暗角与局部增益 |
| **Layer 1 中段光学与时域** | `CamArc` → `CamCas` → `CamDcv` → `CamNrv` | `0x2415D4` | 黑电平对齐、RAW 缩放/白平衡、倍率色差抑制、PSF 衍射去卷积、视频 3D 时域降噪 |
| **Layer 2 空域降噪与显影** | `CamNrs` → `CamSig` → `CamLrc` → `CamDev` | `0x241904` | 空域多频降噪（NLAP/LFNR/CNR）、去马赛克与锐度、局部几何、13 子块显影（`Ofst/Awc/Lmx/Lut/Kne/Gma/Yc/Edge/Yap/Pfr`） |
| **Post-ISP** | `TDL` → `DST` → `MBL` → `VFX/SPC` → `SRC` | `0x43B148`、`0x332838`、`0x6F605C` | SplitEE 左右拼合（`TDL`）、畸变校正与裁切缩放（`DST`/RC）、YUV 多频降噪（`MBL`）、3D-LUT 与多路输出 |

**每帧刷新三段调度**：
1. `HS_Main`（`0x44AE9C` → `0x330428`）：计算黑电平基准与显影查表联动；
2. `BOF LV / CamHead`（`0x330080` → `0x843364`）：固定 9 步刷新 `CamHead`（OLC/KRO → LGA → MXC → SHD 等）；
3. `Developing`（`0xA11B26` → `0x843534`）：固定 10 步刷新 Layer 1/2（6 级 `*Ofst` → `CamNrs` → `DevelopingMain Clp/SHD/CAS`）。

---

## 3. AP / CP 双 DMM 分配域与 Unit 选型规则

AP 与 CP 虽然共享同一套 `DmmCfg` 二进制格式，但各自运行独立的 DMM 配置与服务分派表：

| 域 | 配置文件来源 | 解析规模 | 典型 Unit |
| --- | --- | --- | --- |
| **CP 域** | `/cp/DMMCFG.BIN`（`ilc8g8g32m-ipsxcp`） | 1 根表、169 分配组、339 个唯一 unit | `661`（3.31 MB）、`662`（2.79 MB）、`729`（13.27 MB 主录）、`1087`、`1219/1220` |
| **AP 域** | `/setting/DmmCfg.bin`（`ilc32g32m-ipsxmp`） | 1 根表、293 分配组、596 个唯一 unit | `0x62A`（用户 3D-LUT 共享缓冲）、`1880`（8 MiB）等应用级池 |

在 CP 侧 `setup_channels`（`0xA1FAE0`）中，通过 `calc_yc_bytes(W, H, comp, bd)`（`0x444814`）自动为逻辑通道选择 DMM unit：
- `bytes <= 3,317,760` → **`661`**（分池时 `1219`）；
- `3,317,760 < bytes <= 13,271,040` → **`729`**（4K 10-bit 主录缓冲）；
- `bytes > 13,271,040` → **`1087`**（分池时 `1220`）。

---

## 4. 四路 Pin 输出契约与缓冲生命周期

CP 原生 YC 管线支持 **4 个逻辑 Pin（`0..3`）** 映射到 **4 个物理通道（`mapped[0..3]` 去重）**：

1. **去重与绑定**：`preflight_channels`（`0x446D7C`）将宽高/裁切/压缩格式完全一致的逻辑通道合并到同一物理通道；`0x43A512` 按 `refcnt != 0` 分配缓冲，`0x43B440` 接线 VFX 二级输出端口 `0xB / 0xC / 0xD`。
2. **独立引用增持（`0x13CA78` `SyncYCOut.cpp`）**：
   - `Pin 0` 经 `k60_sink_local`（`0xA20550`，`kind = 0`）进入主录像通道，校验 `unit 729`、`13,271,040 B` 容量与目标尺寸；
   - `Pin 1 / 2 / 3` 经 `k60_sink_global`（`0xA20582`，`kind = 1`）服务 LCD、EVF、HDMI、Proxy、UVC；
   - 每个活跃 Pin 通过 `0xA328C8`（`AllocShare`，同步 UIPC `type 33 / selector 85`）**独立增持一次 DMM 引用**并写入 72 字节 `SSYC` 元数据，确保多消费者共享同一物理通道时互不踩踏；
   - `Extra` 入口（`0xA2073C`，`kind = 2`）对应 `SyncRawOut.cpp`（HDMI RAW 输出），在纯 YC 的 `0x5002` 模式下安全隔离返回 `1`。
3. **`prepared` 对象引用与释放**：
   - `prepared` 对象池固定 12 块（`0x143F718`），经虚表 `0xD34CB4` 的 `retain (0xA1CEEC)` / `release (0xA1CF2A)` 管理；
   - 仅当引用归零时调用 `cp_ClearPreparedBufferDescriptors`（`0x431158`）逐通道发起 `0xA329A2`（`Free`，`type 35 / selector 85`）释放原句柄，不影响已交出给下游 Pin 的独立共享句柄。
