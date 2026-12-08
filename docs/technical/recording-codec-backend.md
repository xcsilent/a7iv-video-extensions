# 录制与编解码后端管线（MPR / AVBBC / Imola2）

简体中文 | [English](en/recording-codec-backend.md) | [技术索引](README.md)

本文梳理 AP 录制控制（`appFw.so` + `libmpr.so`）、AVBBC 消息转发（`libInfraAvbbc.so`）与视频编解码协处理器（`AV-CAM.BIN` / Imola2 硬件 VCD）之间的协同链路与硬件能力边界。

---

## 1. 录制启停与编解码后端架构图

```mermaid
flowchart LR
    AP["appFw.so: 选档与录像控制"] --> MPR["libmpr.so: ExecReady (0xDC830)"]
    MPR --> READY["SetMainReadyParam (0xCBCF4) / SetProxyReadyParam (0xCBFB4)"]
    READY --> START["ExecEncStart -> Codec::EncStart (0x2833DC): MsgId=0x210, Cmd=1"]
    START --> AVIF["libInfraAvbbc.so: InfraAvbbcIf::Main (0xA29F4)"]
    AVIF --> FWD["0x210 Cmd 0/1 -> OsalSndMsg (0x139188) -> QID 0x80550122"]
    FWD --> ENC["InfraMovieEncoder::Main (0xADC64) -> ExecuteCommand (0xAE75C)"]
    ENC --> AVCAM["AV-CAM.BIN (保留 DRAM 0x401000000): 参数校验与作业调度"]
    AVCAM --> IMOLA["Imola2 硬件 VCD (EBC 参考帧压缩 + H.264 / H.265)"]
    CP["CP Pin 0 (unit 729 YC 帧流)"] --> IMOLA
    IMOLA --> MUX["XavcsMovieWriter -> MP4 轨道 + M01.XML (<VideoLayout>)"]
```

---

## 2. MPR → AVBBC 录制启动序列

1. **录制准备（`libmpr.so` `ExecReady` `0xDC830`）**：
   - 调用 `Codec::SetBufferInfo`（`0x288FAC`）与 `SearchRecMngInfoList` 准备录制管理列表；
   - 分别经 `SetMainReadyParam`（`0xCBCF4`）与 `SetProxyReadyParam`（`0xCBFB4`）向主码流与代理流 `XavcsMovieWriter` 写入 `RecAttribute`、`BufferAreaInfo` 与 `TableAreaInfo`。
2. **启动编码（`ExecEncStart` → `Codec::EncStart` `0x2833DC`）**：
   - `SetEncStartParam`（`0xCB840`）组装 `0x80` 字节启动控制载荷；
   - `Codec::EncStart` 发送 `MessageId = 0x210, CommandId = 1`（区别于打开编码器的 `0x210 / CommandId = 0`）至 AVBBC。
3. **AVBBC 外层接收与电影编码器队列转发（`libInfraAvbbc.so`）**：
   - `InfraAvbbcIf::Main`（`0xA29F4`）经 `ReceiveCommand`（`0x139B94`）读取外层消息，命中 `0x210`（命令 `0 / 1`）后经 `OsalSndMsg`（`0x139188`）转发至电影编码器队列 **`0x80550122`**；
   - `InfraMovieEncoder::Main`（`0xADC64`）从同一队列收包，经虚槽 `+0x30` 调用 `InfraMovieEncoder::ExecuteCommand`（`0xAE75C`）驱动序列管理器与 `AV-CAM.BIN`。

---

## 3. Imola2 视频编解码硬件能力与边界

基于对 `AV-CAM.BIN` 与 `vcd_firmware_imola2.bin` 底层校验逻辑的静态核实，Imola2 硬件核心能力边界如下：

| 维度 | 硬件实支持范围 | 备注 |
| --- | --- | --- |
| **视频编码标准（`CodecType`）** | `1`: **H.264 / AVC**（Main / High / High 4:2:2 / Intra，Level 最高 6.1）<br/>`2`: **H.265 / HEVC**（Main / Main 10 / Main 4:2:2 10，Level 5.0–6.1） | `0`（MPEG-2）仅留于微码，A7M4 675 项视频表中为 0 项 |
| **位深上限** | **8-bit（`0`） / 10-bit（`1`）** | `AV-CAM.BIN` 在 `0x26B2D0` / `0x26E8B0` / `0x26EA90` 三处硬代码拒绝 `BitDepth > 1`（无 12-bit 视频编码） |
| **参考帧内置压缩（EBC）** | 8 档固定压缩比（`EBC_10_10x2` ～ `EBC_8_4`） | 大幅降低高码率 4:2:2 10-bit 重建参考帧的 DDR 带宽 |
| **不支持标准** | 无 Apple ProRes / DNxHD / AV1 / VP9 硬件编解码 | 字符串表中的 ProRes 枚举属电影机外挂 FPGA 共用控制层 |
| **核心互斥约束** | 同一 VCD 核心禁止混用 DDR 与 ESRAM；双核合并模式（`UseCore == 2`）禁止 `ChMode == 1` | 见 `AV-CAM.BIN` 硬件校验入口 |

---

## 4. 对扩展格式设计的工程启示

- **为什么 3.5K HD（`1920×1080`）完全不需要动 `AV-CAM.BIN` 或 `libmpr.so`？**
  因为 AP 侧直接复用原厂 `format = 8`（XAVC S HD，H.264），其宽高、码率档位（50M 4:2:2 10b / 50M 4:2:0 8b / 25M 4:2:0 8b）、MP4 轨道头与回放解码器全部命中 Imola2 与 `libmpr.so` 原厂白名单。
- **为什么 3.5K Open Gate（`3456×2304`）需要热补丁 `AV-CAM.BIN`？**
  Imola2 硬件本身支持任意 16 对齐的 HEVC 10-bit 分辨率，但 `AV-CAM.BIN` 软件校验表仅放行原厂 16:9 尺寸；因此只需在保留 DRAM（`0x401000000`）对 16 处软件分辨率边界做幂等热补丁，即可解锁原生 `3456×2304` 硬件编码与机内 3:2 解码。
