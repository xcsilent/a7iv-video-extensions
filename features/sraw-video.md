# 外接 USB-C SSD 视频 sRAW 录制（SRAW v3）

简体中文 | [English](en/sraw-video.md) | [返回首页](../README.md)

> [!NOTE]
> **同步与部署方式**：`patch/appFw.so.json` 已默认启用 `RawPluginBridge`。统一加载器 `liba7iv_loader.so`、单体插件 `librawrec.so`（`v1`，支持 UASP `QD=2` + SRAW v3.1 `STLV`）与 GPLv2 UASP 内核模块 `uas.ko` / `usb-storage.ko` 均为 100% 开源代码（不含 Sony 专有二进制），已直接内置于 [patch/plugins/](../patch/plugins/manifest.json)，运行 `python patch/apply.py` 会自动校验并一并输出（也可按 [src/raw_rec/build_raw_rec.py](../src/raw_rec/build_raw_rec.py) 与 [src/raw_rec/build_uasp_kmod.py](../src/raw_rec/build_uasp_kmod.py) 本地交叉编译）；封装完整 SD 包时将 `.so` 放入 `dev/nflasha15/lib/`（`/usr/lib/`）、将 `.ko` 放入 `dev/nflasha15/kmod/`（`/usr/kmod/`）即可免 SSH 开箱启用 32-stream UASP 满速录制（实测 `943.6 MB/s`）。配套桌面工作站位于 **[tools/sraw_studio/](../tools/sraw_studio/README.md)**。

**视频 sRAW（SRAW v3）** 允许 Sony α7 IV 通过机身 **USB-C 接口直连外接高速 SSD**，绕过机内 YUV/H.265 压缩链路，将传感器前端原始拜耳数据直接以开放的 **`.SRAW`（SRAW v3）** 容器录制到 SSD 的 exFAT 分区，并同步录制精确对齐的 **伴随 `.WAV` 音频**、**逐帧陀螺仪数据** 与 **逐帧拍摄 EXIF 元数据**。

## 核心特性

- **正交独立菜单（`RAW Rec`）**：独立于原厂/扩展格式存在，提供 `Off` 与 `Lossless Comp`（`RAW6`，Sony 硬件 128 B 块压缩 12-bit 拜耳；开发构建亦可选 `RAW16` 16-bit 线性拜耳）。开启后状态栏显示 `RAW1`（就绪）或 `NO SSD`（未检测到高速 SSD），按下 REC 后显示红色 `R&REC`、红点、计时器与录制强调框。
- **机身 USB-C 直连外接 SSD（免外录机）**：插件独立接管机身 Type-C PD Role 与 DWC3 xHCI Host（不干扰 Wi-Fi / 有线网络），自动发现外接 SSD 的 **exFAT** 分区，采用 **4 MiB 对齐零二次拷贝环形缓冲 + `O_DIRECT` 流式直写** 到 `/A7IV_RAW/` 目录，每条素材录完自动落盘并安全卸载。
- **音画与防抖完整闭环**：
  - **伴随 `.WAV` 音频**：机内已完成 `sync_adjust_frames` 硬件帧对齐，并写入带时间码参考（`bext`）的 Broadcast WAV。
  - **逐帧陀螺仪 + 帧级 EXIF**：每帧尾部附带传感器陀螺仪采样槽位，帧头记录实时 P1 拍摄参数（快门、光圈、ISO、焦距等），后期在 **SRAW Studio** 中可直接虚拟挂载出 **Gyroflow `.gcsv`** 与实时 EXIF HUD。
  - **异常断电可恢复**：正常停录会在文件尾写入带 FNV-1a 64-bit 校验的 `A7M4INDX` 索引表实现 O(1) 寻帧；即使意外断电未封尾，解析器也能按 `FRM3` 帧链顺序扫描无损找回所有完整帧。

## 典型码率与 SSD 要求

`RAW6` 压缩拜耳单帧大小约 `width × height` 字节（约 8 bpp），不同模式下的持续写入带宽参考：

| 拍摄模式（源 RAW 几何） | 帧率 | `RAW6` 理论持续写入带宽 | 介质建议 |
| --- | ---: | ---: | --- |
| 全画幅 3.5K (`3504×2336`) | 59.94p | 约 **`490 MB/s`** | USB 3.2 Gen 2 (10 Gbps) SSD |
| S35 4K 3:2 (`5024×3350`) | 50.00p | 约 **`842 MB/s`** | 高持续写入 USB 3.2 Gen 2 SSD（缓外 ≥ 850 MB/s） |
| S35 4K 16:9 (`4672×2628`) | 59.94p | 约 **`736 MB/s`** | 高持续写入 USB 3.2 Gen 2 SSD |
| 全画幅 7K (`7008×3942`) | 29.97p | 约 **`828 MB/s`** | 高持续写入 USB 3.2 Gen 2 SSD（缓外 ≥ 850 MB/s） |
| 5.8K 1.2x (`5760×3240`) | 50.00p | 约 **`933 MB/s`** | 旗舰级持续写入 USB 3.2 Gen 2 SSD |

> **选盘提示**：请使用标注支持 **USB 3.2 Gen 2（10 Gbps）** 的可靠短线（避免仅支持 USB 2.0 的充电线），将外接 SSD 格式化为 **exFAT**，并优先选用缓外持续写入稳定高于目标带宽的固态硬盘；同时确保机身供电充足（建议高电量原厂电池或外接供电方案）。

## 与 SRAW Studio 的后期闭环

```mermaid
flowchart LR
    CAM["α7 IV (RAW Rec)<br/>USB-C 直写 SSD /A7IV_RAW/"] --> FILES[".SRAW (v3) + 伴随 .WAV<br/>含陀螺仪与帧级 EXIF"]
    FILES --> STUDIO["SRAW Studio (Rust + wgpu)<br/>全 GPU 零拷贝实时回放 / 示波器 / 调色"]
    STUDIO --> VFS["srawfs 虚拟挂载<br/>CinemaDNG 1.4 + WAV + Gyroflow .gcsv"]
    STUDIO --> TRIM["iOS 风格无损头尾裁切<br/>同步裁切 WAV / BWF / 陀螺仪"]
    STUDIO --> LIVE["一键导出实况图<br/>Apple Live Photo / Android Motion Photo"]
    STUDIO --> EXP["批量硬件加速导出<br/>ProRes / H.265 / 16-bit PNG + AI 降噪"]
    VFS --> NLE["DaVinci Resolve / Premiere / Lightroom / Gyroflow"]
```

- **桌面工作站文档与源码**：[tools/sraw_studio/README.md](../tools/sraw_studio/README.md)
- **开放格式与机内录制架构**：[SRAW v3 二进制格式标准与 USB-C SSD 录制架构](../docs/technical/sraw-v3-format-and-recording.md)

> **参考与致谢**：本功能机内 USB 菜单的集成与实现参考了 [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) 仓库的 USB 菜单代码。
