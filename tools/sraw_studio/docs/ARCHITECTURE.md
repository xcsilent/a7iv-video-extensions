# SRAW Studio (`tools/sraw_studio`) 技术架构与工程细节文档

本文档记录 **SRAW Studio v0.11**（面向 Sony A7 IV `ILCE-7M4` v6.02 自定义固件录制的 SRAW v3 RAW 视频）的系统分层架构、GPU 渲染与懒加载显存拓扑、时域 + AI 混合降噪数据流、三选一互斥色彩管线、多线程与音画同步模型，以及跨硬件兼容性与导出编码探测机制。

## 1. 设计目标与核心取舍

1. **全 GPU 零回读实时播放管线**：CPU 仅负责异步磁盘预取与压缩帧字节上传；RDC6 位流解压、RAW16 解包、Malvar-He-Cutler / 双线性去马赛克、色彩空间转换、33³ RGBA16F 3D LUT 采样、3/5 帧运动自适应时域降噪与 4 种专业示波器统计全部运行于 `wgpu` Compute / Fragment Shader（`src/shaders.wgsl`）。仅在点击白平衡取样（6×6 区域）、AI 降噪单帧/批量导出、16-bit PNG / 视频编码时触发显存回读。
2. **统一 Studio 工作台（播 + 剪 + 挂 + 降噪 + 导出）**：将 O(1) 素材库、CinemaDNG 1.4 虚拟挂载（`srawfs`）、实时 RAW 调色、iOS 风格无损头尾裁切、一键实况图（Apple Live Photo / Android Motion Photo）与时域 + AI 混合降噪整合至单一原生桌面应用。
3. **色彩管线严格三选一互斥**：内置 Rec.709 / S-Log3 监看、外部 `.cube` 3D LUT、Adobe `.xmp`/`.xml`/`.dcp` 配置文件三者互斥，彻底避免曲线与矩阵双重叠加；同时各自保留独立缓存，支持瞬时切换与 `B` 键分屏 A/B 对比。
4. **跨硬件兼容与按需资源分配**：
   - `wgpu` 放宽至 `Backends::all()` 并对齐 `downlevel_defaults()` 硬件上限，兼顾现代 DX12 / Vulkan / Metal 与老旧 DX11 / OpenGL 显卡；
   - 时域降噪 4 张参考帧纹理采用**懒加载按需分配**（7K 素材关闭时域降噪可直省 ~1.05 GB 显存）；
   - 视频导出通过 `hw_encode.rs` 对本机 `ffmpeg` 执行 1 帧空编码实测探测，硬件编码可用即加速，不可用无缝回退 CPU 软编。
5. **默认无损与数据安全优先**：无损裁切默认「另存为新剪辑」；覆盖原文件前自动卸载 VFS 挂载句柄，只裁尾（`In == 0`）走零额外空间 `set_len` 极速截断，裁头采用临时文件原子替换或二次确认的原地左移。

## 2. 总体系统分层架构

```mermaid
flowchart TB
    subgraph UI["UI 视图层 (egui / src/ui/* + src/theme.rs)"]
        LP["left_panel.rs<br/>O(1) 素材库 / VFS DNG 挂载与测速"]
        TL["timeline.rs<br/>三态时间轴 (播放 / 裁切 / 实况) + GPU 示波器"]
        INS["inspector.rs<br/>三选一色彩管线 / 调色 / 时域 + AI 降噪"]
        BARS["trim_bar.rs & live_bar.rs<br/>无损裁切栏 / 实况图控制栏"]
        MOD["modals.rs<br/>批量导出弹窗 / Adobe XMP 加载策略弹窗"]
    end

    subgraph ORCH["状态编排与主时钟层 (src/main.rs + src/app.rs)"]
        MAIN["main.rs<br/>Panic 日志 / CLI 解析 / wgpu 设备初始化"]
        APP["SrawPlayerApp (app.rs)<br/>播放状态机 / 快捷键 / 后台任务调度 / 按需重绘"]
        CLK["Master Clock<br/>1.0x: cpal DAC 采样时钟 + sample_adj<br/>变速/无音频: Instant 单调墙钟"]
    end

    subgraph ENGINE["核心处理引擎层"]
        SRAW["sraw.rs<br/>SRAW v3 解析 / FNV-1a 校验 / 异步预取器"]
        GPU["gpu.rs + shaders.wgsl<br/>5-Pass wgpu 渲染与懒加载显存池"]
        AI["ai_denoise.rs<br/>ONNX SCUNet 512x512 重叠分块降噪"]
        COLOR["adobe_profile.rs + lut.rs<br/>XMP/DCP/CUBE 解析与 33^3 LUT 烘焙"]
        EXPORT["hw_encode.rs + live_photo.rs + trim.rs<br/>硬件编码探测 / 实况封装 / 零重编码裁切"]
        IO["audio.rs + vfs_mount.rs + sidecar.rs<br/>WAV 解码 / FUSE 挂载管理 / .sraw.json 侧车"]
    end

    subgraph RUNTIME["底层图形 / AI / OS 运行时"]
        WGPU["wgpu (DX12 / Vulkan / Metal / GL / WARP / llvmpipe)"]
        ORT["ONNX Runtime 1.24 (DirectML / CoreML / CPU)"]
        FFMPEG["本机 ffmpeg (NVENC / AMF / QSV / VideoToolbox / libx265 / libx264)"]
        FUSE["OS FUSE (WinFsp / FUSE-T / macFUSE / libfuse2) + srawfs"]
    end

    UI --> APP
    MAIN --> APP
    APP <--> CLK
    APP --> SRAW & GPU & AI & COLOR & EXPORT & IO
    GPU --> WGPU
    AI --> ORT
    EXPORT --> FFMPEG
    IO --> FUSE
```

### 目录与模块职责清单

| 模块 | 职责说明 |
| :--- | :--- |
| `src/main.rs` | 入口点、全局 Panic 崩溃日志（`sraw_studio_crash.log`）、CLI 解析（`--trim` / `--live` / `--adobe=`）、`wgpu::Backends::all()` 与 `downlevel_defaults()` 适配初始化 |
| `src/app.rs` | `SrawPlayerApp` 顶层状态机、音画同步、快捷键分发、软件渲染器自动降级、导出 / 裁切 / 实况 / AI 降噪后台任务调度 |
| `src/theme.rs` | DaVinci Resolve / Sony Catalyst 深色主题色板、跨平台中文字体探测、`studio_card` / `pro_slider` / `pill_button` 控件 |
| `src/ui/*` | 拆分后的视图层：`left_panel.rs`、`timeline.rs`、`trim_bar.rs`、`live_bar.rs`、`inspector.rs`、`modals.rs` |
| `src/sraw.rs` | SRAW v3 文件头边界校验（`1..=16384`、256 MiB 索引上限）、FNV-1a 64-bit 校验、顺序扫描回退、自动曝光估算与异步环形预取器（`SrawPrefetchReader`） |
| `src/gpu.rs` + `src/shaders.wgsl` | 5-Pass `wgpu` 渲染管线、懒加载 `ref_pool[4]` 时域参考帧池、33³ RGBA16F 3D LUT、零回读 Compute 示波器、6×6 点击白平衡采样与 RGB48LE 16-bit 回读 |
| `src/ai_denoise.rs` | 基于 `ort`（`load-dynamic`）的 SCUNet ONNX 推理引擎，支持 DirectML / CoreML / CPU 自动回退、512×512 重叠分块（`overlap=32`）与 2D 升余弦羽化拼接 |
| `src/hw_encode.rs` | `ffmpeg` 硬件编码器在线 1 帧空编码探测与会话缓存（NVENC / AMF / QSV / VideoToolbox），失败无缝回退 `libx265` / `libx264` |
| `src/adobe_profile.rs` + `src/lut.rs` | 纯 Rust 解析 Adobe `.xmp`/`.xml` 与二进制 `.dcp`（TIFF IFD），预计算 33 阶 `sRGB->Linear` 查找表加速 33³ RGBA16F 3D LUT 烘焙 |
| `src/trim.rs` | 无损头尾裁切（16 MiB 顺序流拷贝、极速裁尾截断、原地左移、伴随 `.WAV` 同步切片与 `.sraw.json` 侧车拷贝） |
| `src/live_photo.rs` | Apple Live Photo（纯 Rust APP1 EXIF MakerNote `0x0011` UUID 注入 + QuickTime `.MOV`）与 Android Motion Photo（`GCamera:MotionPhoto` XMP + `.MP4` 拼接） |
| `src/audio.rs` / `src/vfs_mount.rs` / `src/sidecar.rs` | 伴随 `.WAV`（16/24/32-bit PCM）`cpal` 播放、跨平台 FUSE / `srawfs` 生命周期与测速、`.sraw.json` 调色侧车持久化 |

## 3. GPU 渲染管线与显存懒加载拓扑

```mermaid
flowchart LR
    subgraph CPU["CPU 预取上传"]
        RING["raw_bufs[3]<br/>3 槽 Storage Buffer 环形队列"]
    end

    subgraph PASS0["Pass 0: RAW 解码 (Compute)"]
        DEC["rdc6_main / raw16_main<br/>解压缩 / 解包至 16-bit 拜耳"]
        BAYER["bayer_tex<br/>R32Uint (width x height)"]
    end

    subgraph PASS1["Pass 1: 去马赛克与调色 (Fragment)"]
        GRADE["grade_frag<br/>Malvar-He-Cutler / Bilinear<br/>白平衡 / 曝光 / 色彩空间 / 33^3 LUT / 辅助叠加"]
        CUR["cur_tex<br/>Rgba16Float (active_w x active_h)"]
    end

    subgraph PASS2["Pass 2: 空时域降噪 MRT (Fragment)"]
        REF{"uses_temporal()?<br/>(TemporalC / HybridBC)"}
        REFPOOL["懒分配 ref_pool[4]<br/>t-1, t+1, t-2, t+2 (Rgba16Float)"]
        DUMMY["dummy_1x1_rgba16f<br/>8 Bytes 占位纹理 (ref_mask = 0)"]
        HIST["hist_tex[2]<br/>乒乓递归历史帧 (Rgba16Float)"]
        DN["denoise_frag (MRT)<br/>色度/亮度空域 + 5-tap 运动自适应时域"]
        DISP["disp_tex<br/>Rgba16Float 显示输出"]
    end

    subgraph PASS34["Pass 3 & 4: 零回读 GPU 示波器"]
        BLIT["scope_blit_frag -> scope_in_tex (256x144)"]
        CS["scope_clear -> scope_accum -> scope_render (Compute)"]
        SCOUT["scope_out_tex (Rgba8Unorm -> egui)"]
    end

    RING --> DEC --> BAYER --> GRADE --> CUR
    CUR --> DN
    REF -- "开启: 按需创建并重绑" --> REFPOOL --> DN
    REF -- "关闭: 立即释放并回绑" --> DUMMY --> DN
    HIST <--> DN
    DN --> DISP
    CUR -. "nr_enabled = false" .-> BLIT
    DISP -. "nr_enabled = true" .-> BLIT
    BLIT --> CS --> SCOUT
```

### 显存占用与懒加载收益核算（单片段）

| 显存对象 | 格式与单像素开销 | 4K (`3840×2160`) | 7K 33MP (`7008×4672`) | 分配策略 |
| :--- | :--- | ---: | ---: | :--- |
| `raw_bufs[3]` | 3 槽压缩 RAW 缓冲 | ~60–120 MB | ~150–240 MB | 打开素材时分配 |
| `bayer_tex` | `R32Uint` (4 B/px) | 31.6 MB | 124.9 MB | 打开素材时分配 |
| `cur_tex` + `disp_tex` + `hist_tex[2]` | 4 × `Rgba16Float` (32 B/px) | 253.1 MB | 999.2 MB | 打开素材时分配 |
| `ai_tex` | `Rgba8Unorm` (4 B/px) | 31.6 MB | 124.9 MB | 打开素材时分配 |
| **`ref_pool[4]` (`t-1..t+2`)** | **4 × `Rgba16Float` (32 B/px)** | **253.1 MB** | **999.2 MB** | **按需懒加载，关闭立即释放** |
| **常驻显存合计（未开时域降噪）** | — | **~380–440 MB** | **~1.40–1.49 GB** | 2–4 GB 核显 / 老卡安全运行 |
| **峰值显存合计（开启时域 / 联合降噪）** | — | **~630–700 MB** | **~2.40–2.50 GB** | 4 GB+ 显卡流畅运行 |

## 4. 时域 + AI 混合降噪数据流

```mermaid
flowchart LR
    subgraph STAGE_T["实时阶段: GPU 多帧运动自适应时域降噪"]
        NB["预取邻帧原始字节<br/>3 帧模式: t-1, t+1<br/>5 帧模式: t-1, t+1, t-2, t+2"]
        NBDEC["Pass 0 + Pass 1 渲染至 ref_pool[k]<br/>置位 ref_mask bit k"]
        TNR["denoise_frag<br/>5-tap 亮度/暗部加权块匹配<br/>motion_thresh 门控抑鬼影"]
    end

    subgraph BRIDGE["GPU -> CPU 桥接"]
        RB["readback_current_rgb16()<br/>Rgba16Float -> f16_to_f32 -> RGB48LE (u16)"]
    end

    subgraph STAGE_AI["离线/预览阶段: 本地 ONNX SCUNet AI 降噪"]
        TILE["512x512 重叠分块引擎<br/>overlap = 32px, 镜像填充至 8px 对齐<br/>支持 AtomicBool 实时取消与分块进度汇报"]
        ORT_EP["ONNX Runtime Execution Provider<br/>Windows: DirectML (N/A/I 全显卡)<br/>macOS: CoreML (GPU/ANE)<br/>兜底: 多线程 CPU (1..=8 线程)"]
        FEATHER["2D 升余弦羽化窗口拼接<br/>消除块边界接缝 + ai_strength 与原图线性混合"]
    end

    subgraph OUT["输出与对比"]
        PREV["upload_ai_preview() -> ai_tex (Rgba8Unorm)<br/>支持 B 键左右分屏 A/B 对比"]
        FILE["16-bit PNG 单帧保存 /<br/>批量视频导出 / Live Photo 封面帧降噪"]
    end

    NB --> NBDEC --> TNR --> RB
    RB --> TILE --> ORT_EP --> FEATHER
    FEATHER --> PREV & FILE
```

- **单帧实时与高质量离线互补**：回放时运行纯 GPU 的 **多帧时域降噪**（0 回读、实时帧率）；定格检查或最终导出时可叠加 **本地 AI 联合降噪（`Hybrid`）**，先用多帧时域压低高频彩噪与暗部颗粒，再喂入 SCUNet 做语义级去噪，避免纯单帧 AI 在极高 ISO 下丢失细节或出现涂抹感。

## 5. 三选一互斥色彩管线与 Adobe XMP/DCP 烘焙

```mermaid
flowchart TD
    RAW["Bayer Linear Sensor RGB<br/>(Pass 1: grade_frag)"] --> MODE{"ColorPipelineMode<br/>(严格三选一互斥)"}

    MODE -- "1. Builtin709" --> B709["GPU 内置色彩科学<br/>Rec.709 Filmic / Standard / sRGB / S-Log3 / Linear<br/>lut_strength 强制为 0.0"]
    MODE -- "2. CubeLut" --> CUBE["按 cube_input_space 编码<br/>(S-Log3 / Linear / Rec.709)<br/>采样外部 .cube 33^3 LUT 纹理"]
    MODE -- "3. AdobeProfile" --> AD["GPU 切换 ColorMode::LinearRaw (mode = 4)<br/>采样烘焙后的 33^3 RGBA16F LUT"]

    subgraph BAKE["adobe_profile.rs 烘焙管线"]
        PARSE["解析 .xmp / .xml (Basic / Curve / HSL / RGBTable)<br/>或二进制 .dcp (TIFF IFD ColorMatrix / HueSatMap / LookTable)"]
        PROMPT{"XMP 含 Basic 滑块?"}
        SLIDER["载入右侧滑块<br/>(LUT 内跳过 Basic 防双重叠加)"]
        OVERLAY["保持滑块归零<br/>(全量烘焙至 LUT 叠加模式)"]
        OPT["性能优化:<br/>预计算 33 阶 sRGB->Linear 查找表<br/>仅显示空间变换时跳过线性往返"]
    end

    PARSE --> PROMPT
    PROMPT -- "用户选择: 载入滑块" --> SLIDER --> OPT --> AD
    PROMPT -- "用户选择: 叠加烘焙" --> OVERLAY --> OPT --> AD
    B709 & CUBE & AD --> POST["IGN 抖动 / 伪彩 / 斑马纹 / 峰值对焦 / 画幅遮罩"]
```

## 6. 线程模型、音画同步与按需重绘

```mermaid
flowchart TB
    subgraph MAIN_T["UI 主线程 (eframe / egui / wgpu)"]
        LOOP["SrawPlayerApp::update()"]
        REPAINT{"重绘调度策略"}
        IDLE["暂停且无活跃任务:<br/>不请求重绘 (CPU/GPU ~0%)"]
        POLL["裁切 / VFS 测速 / AI 推理中:<br/>50ms 节流刷新进度条"]
        CONT["播放 / 视频导出 / 实况导出:<br/>连续帧驱动"]
    end

    subgraph PREFETCH_T["异步帧预取线程 (SrawPrefetchReader)"]
        RING_IO["顺序预读后续帧载荷至内存滑窗缓存<br/>Seek 时即时丢弃旧队列并重新定位"]
    end

    subgraph AUDIO_T["音频回调线程 (cpal)"]
        WAV["伴随 .WAV 16/24/32-bit PCM 流式播放<br/>输出硬件 DAC 已播放采样计数"]
    end

    subgraph WORKER_T["独立重计算 / 重 I/O 工作线程"]
        W_TRIM["trim.rs: 16 MiB 流式无损裁切 / 截断"]
        W_AI["ai_denoise.rs: SCUNet 分块推理"]
        W_FF["ffmpeg 子进程管道: rgb48le stdin -> 编码输出"]
        W_VFS["vfs_mount.rs: srawfs 挂载守护与磁盘测速"]
    end

    LOOP --> REPAINT
    REPAINT --> IDLE & POLL & CONT
    RING_IO -- "零阻塞读取帧字节" --> LOOP
    WAV -- "1.0x 主时钟 + sample_adj" --> LOOP
    LOOP <-- "Arc<AtomicBool> 取消令牌 & Arc<Mutex<Progress>>" --> WORKER_T
```

## 7. 跨硬件兼容策略与导出硬件编码探测

```mermaid
flowchart TD
    subgraph GPU_INIT["启动阶段: wgpu 适配器适配 (main.rs + gpu.rs)"]
        G1["supported_backends = Backends::all()<br/>power_preference = HighPerformance<br/>limits = downlevel_defaults().using_resolution(adapter)"]
        G2{"检测适配器类型<br/>(DeviceType::Cpu / WARP / llvmpipe / SwiftShader)?"}
        G_HW["硬件 GPU 模式<br/>DX12 / Vulkan / Metal / GL 硬件加速<br/>默认全分辨率 Malvar-He-Cutler 去马赛克"]
        G_SW["软件渲染降级模式<br/>自动关闭 full_res_demosaic (提速 2-3x)<br/>状态栏警示 + 顶部遥测标记 SW软渲染"]
    end

    subgraph ENC_PROBE["首次导出阶段: ffmpeg 硬件编码探测 (hw_encode.rs, OnceLock 缓存)"]
        E0{"SRAW_DISABLE_HW_ENCODE=1?"}
        E1["执行 ffmpeg -hide_banner -encoders<br/>筛选当前 OS 候选列表<br/>Win: NVENC/AMF/QSV · macOS: VideoToolbox · Linux: NVENC"]
        E2["逐个执行 1 帧 256x256 黑帧空编码实测<br/>(p010le 测 10-bit HEVC / yuv420p 测 H.264)"]
        E_HW["验证通过: 启用 GPU 硬件编码<br/>状态栏显示实际编码器名称"]
        E_CPU["全部未通过 / 驱动受限:<br/>无缝回退 libx265 (10-bit) / libx264 (8-bit)"]
    end

    G1 --> G2
    G2 -- "否" --> G_HW
    G2 -- "是" --> G_SW

    E0 -- "是" --> E_CPU
    E0 -- "否" --> E1 --> E2
    E2 -- "exit_code == 0" --> E_HW
    E2 -- "均失败" --> E_CPU
```

## 8. 无损裁切与实况图封装规格

### 8.1 无损头尾裁切（`src/trim.rs`）
- **帧级零重编码**：直接流式搬运 `FRM3` 帧头 + 压缩 RAW 载荷 + 陀螺仪尾数据（16 MiB 缓冲），重建 `A7M4INDX` 索引表并重算 FNV-1a 64-bit 校验和，同步更新文件头 `num_frames`、`index_off` 与起始 BCD 时间码 `tc_packed`。
- **三种写入策略**：默认「另存为新剪辑」；覆盖模式在 `In == 0` 时走零额外空间的 `File::set_len` 极速裁尾；裁头时优先原子替换，空间不足时提供二次确认的原地左移。
- **伴随资源同步**：按 `in_frame / fps` 与 `sample_adj` 精确对齐 PCM 样本边界裁切 `.WAV`，重写 `RIFF`/`data` Chunk 长度，并复制 `.sraw.json` 调色侧车。

### 8.2 iPhone 风格实况图（`src/live_photo.rs`）
- **联动交互**：拖动金色封面帧（Key Photo）手柄时，整个实况时间窗口（默认 3s，支持 2s/3s/5s）随封面帧同步平移并在素材边界自动限位，左右边柄仍可独立微调。
- **Apple Live Photo**：纯 Rust 构造 TIFF IFD + Apple MakerNote Tag `0x0011` 注入随机 RFC 4122 v4 `ContentIdentifier` UUID 至 `.JPG`，并同步写入 `.MOV` 的 `com.apple.quicktime.content.identifier` 与 `+use_metadata_tags+faststart`。
- **Android Motion Photo**：在标准 `.JPG` 的 APP1 段注入 `GCamera:MotionPhoto=1` 与 `Container:Directory` XMP 元数据，并在 JPEG EOI（`FF D9`）后直接拼接 `.MP4` 码流。
