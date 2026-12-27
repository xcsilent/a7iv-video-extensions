# SRAW Studio (`tools/sraw_studio`, v0.11)

简体中文 | [English](README_EN.md) | [返回项目首页](../../README.md)

<img src="assets/sraw-studio-icon.png" alt="SRAW Studio Icon" width="84" />

面向 **Sony α7 IV (`ILCE-7M4` v6.02)** 自定义固件录制 **SRAW v3** RAW 视频的跨平台原生桌面工作站（Windows / macOS / Linux），基于 **Rust + egui + wgpu** 构建，集实时零拷贝 GPU 回放、CinemaDNG + Gyroflow 虚拟挂载、无损头尾裁切、一键实况图、混合时域/AI 降噪与三选一互斥色彩管线于一体。

---

## 界面导览与功能详解

![SRAW Studio v0.1 主界面演示](../../assets/sraw-studio-ui-demo.jpg)

上图为 **SRAW Studio v0.1** 加载 `3504×2336 50.00p RDC6 12-bit` 素材时的实机界面，工作区按专业调色软件逻辑划分为五个区域：

| 界面区域 | 图中实景功能说明 |
| :--- | :--- |
| **1. 顶部工具栏与性能状态条** | 快捷切换素材库、伴随 `WAV` 音频开关、`LUT`、批量导出、`裁切`（无损头尾裁切）、`Live`（实况图模式）、缩放比例（`适应 / 100% / 200%`）、监看辅助（`吸管 WB / A/B 分屏 / 伪彩 / 斑马纹 / 对焦峰值 / 参数 HUD`），右侧实时显示分辨率、编码（`RDC6`）、GPU 帧耗时（`0.9ms`）与当前色彩管线状态（`REC.709 FILMIC`）。 |
| **2. 左侧素材库与 DNG 虚拟挂载** | 上半部为 **4 KiB O(1) 极速扫描素材库**，自动识别每条 `.SRAW` 的分辨率、帧率、`RDC6` 编码及伴随 `WAV`、`GYRO` 标签；下半部为 **DNG 虚拟挂载面板**，自动检测 `WinFsp 就绪`（macOS/Linux 自动检测 FUSE），选定源目录与盘符后一键挂载为标准 CinemaDNG 1.4 序列 + `.WAV` + Gyroflow `.gcsv`。 |
| **3. 中央主视窗与帧级 EXIF HUD** | 全 GPU 零拷贝 RAW 渲染画面，图中已开启 **`B` 键分屏 A/B 对比**（拖动琥珀色中线实时对照「AI 降噪前 / AI 降噪后」效果）；底部半透明信息条为 **`H` 键逐帧 EXIF HUD**，实时解析当前 `FRM3` 帧头写入的机身光圈、快门、ISO、焦距、曝光补偿、白平衡色温、镜头型号与格式规格。 |
| **4. 右侧调色、时域 + AI 降噪与 GPU 示波器** | 上半部为实时 RAW 曝光/对比度/高光/阴影/色温/色调/饱和度滑块与记忆重置；中部为 **时域 + AI 混合降噪引擎**，支持在 `关 / 空间 / 时域 / AI / 联合` 间切换，调用本地 ONNX Runtime（图中为 `DirectML (GPU)` 加速 `scunet_color_real_psnr`）并实时拖动混合强度；底部为 **零回读纯 GPU 示波器**，支持亮度波形、RGB 分量、直方图与矢量图一键切换。 |
| **5. 底部时间轴与播放控制栏** | 显示当前时间码与帧号（`645 / 1220`），支持逐帧步进、循环播放、`设I / 设O` 入出点标记、`0.5x / 1x / 2x` 变速播放、伴随音频音量调节，以及右下角后台异步任务耗时与操作提示。 |

---

## 核心特性

1. **全 GPU 零拷贝 RAW 回放与专业监看**
   - 原生解码 `RDC6`（128 B 块压缩 12-bit 拜耳）与 `RAW16`（`raw_fmt ∈ 13..=16` 2×2 RGGB 16-bit 线性拜耳）数据；
   - GPU 实时示波器（亮度波形 / RGB 分量 / 矢量示波器 / 直方图）、对焦峰值、伪彩、斑马纹、画幅遮幅、白平衡吸管、零延迟 `B` 键分屏 A/B 对比，以及 `H` 键逐帧 EXIF 拍摄信息 HUD；
   - 伴随 `.WAV` 音画同步（机内录制已完成 `sync_adjust_frames` 对齐，播放器与裁切采用精确有理数采样映射与音频主时钟）。
2. **一体化素材库与 CinemaDNG + Gyroflow 虚拟挂载（`srawfs`）**
   - 4 KiB O(1) 文件头极速扫描目录内全部 `.SRAW` 素材；
   - 自动检测 WinFsp（Windows）/ FUSE-T / macFUSE（macOS）/ libfuse2（Linux），一键挂载为标准 **CinemaDNG 1.4** 序列 + 伴随 **`.WAV`** + **Gyroflow `.gcsv`**，供 DaVinci Resolve / Premiere / Lightroom / Gyroflow 直接剪辑与防抖，内置进程看门狗并在退出时自动安全卸载；Windows 端支持原生系统托盘最小化，后台保持虚拟盘持续挂载。
3. **时域 + AI 混合降噪（实时 GPU 时域 + 本地 ONNX AI）**
   - 回放时运行纯 GPU 3/5 帧运动自适应时域降噪（显存按需懒加载，关闭即释放）；
   - 定格预览、批量导出与实况图导出可叠加本地 ONNX SCUNet AI 降噪（Windows DirectML / macOS CoreML / 多线程 CPU 自动回退），支持后台异步导出、实时进度与取消。
4. **iOS 风格无损头尾裁切**
   - 顶栏一键进入「裁切」模式，琥珀色双柄时间轴实时估算节省空间；
   - **另存为新剪辑（默认）**：16 MiB 顺序流无损拷贝 + 伴随 `.WAV` / BWF 时间码同步裁切 + 陀螺仪统计重算 + `.sraw.json` 侧车拷贝；
   - **覆盖原文件**：仅裁尾（`In == 0`）走零额外空间极速截断，裁头支持原子替换或低空间原地左移。
5. **一键导出实况图（Live Photo / Motion Photo）**
   - 参考 iPhone 选新瞬间体验：**拖动金色封面帧手柄时，3 秒实况窗口随封面帧整体平移**，支持 `3s` / `2s` / `5s` 预设、`▶ 试看实况` 与三档 AI 降噪（关闭 / 仅封面帧 / 全帧）；
   - 支持 **Apple Live Photo**（纯 Rust 注入 Apple MakerNote `ContentIdentifier` UUID 的 `.JPG` + 配对 `.MOV`）与 **Android Motion Photo**（单文件 `GCamera:MotionPhoto` XMP + `.MP4`）。
6. **三选一互斥色彩管线（内置 709 / 3D LUT / Adobe XMP·DCP）**
   - 右侧面板分段单选 `内置 709` | `3D LUT` | `Adobe XMP/DCP`，严格互斥杜绝重复叠加，支持各模式独立缓存与瞬时 A/B 切换；内置 **S-Gamut3 广色域调色管线、局部色调映射（Local Tone）与高光削波重建（Highlight Recovery）**；
   - 纯 Rust 解析 Adobe Camera Raw / Lightroom `.xmp` / `.xml`（Basic、ToneCurve、8-Band HSL、ASCII85+zlib `RGBTable`）与二进制 `.dcp` 相机配置文件（`ColorMatrix`、`HueSatMap`、`LookTable`、`ToneCurve`），毫秒级烘焙为 `33³ RGBA16F` GPU 3D LUT。

---

## 工程文档与开发标准

- **系统架构与设计思路**：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **SRAW v3 二进制格式与解析开发标准**：[docs/SRAW_V3_SPEC.md](docs/SRAW_V3_SPEC.md)

---

## 常用快捷键

| 快捷键 | 功能 |
| :--- | :--- |
| `Space` | 播放 / 暂停 |
| `J` / `K` / `L` | 倒放 / 暂停 / 倍速快进穿梭 |
| `←` / `→` | 逐帧步进 |
| `I` / `O` | 设置入点 / 出点 |
| `W` | 切换白平衡吸管 |
| `H` | 显示 / 隐藏帧级 EXIF HUD |
| `P` / `C` / `Z` / `N` / `B` | 对焦峰值 / 伪彩 / 斑马纹 / 降噪 / 分屏对比 |
| `PgUp` / `PgDn` | 上一条 / 下一条素材 |
| `Tab` | 折叠 / 展开右侧调色面板 |

---

## 构建与测试

```bash
# 运行单元测试（覆盖 SRAW 边界解析、无损裁切、实况图封装、Adobe XMP/DCP 烘焙）
cargo test

# 编译本机 Release 版本（同时产出 sraw_studio 与 srawfs）
cargo build --release

# macOS 打包 .app（含 srawfs）
./scripts/build_macos_app.sh
```

> **可选运行时依赖**：批量导出 ProRes / H.265 或实况图视频轨需要系统 `PATH`（或程序同目录）存在 `ffmpeg`；AI 降噪需另行放置 ONNX Runtime 动态库与 SCUNet `.onnx` 模型权重（本仓库不分发大型二进制与模型权重）。16-bit PNG 序列、无损头尾裁切、Adobe XMP/DCP 烘焙、基础 GPU 回放与 DNG 虚拟挂载均为纯 Rust 运行。
