# 核心代码实现原理与技术架构

简体中文 | [English](en/README.md) | [返回首页](../../README.md)

本目录面向固件逆向研究者与社区开发者，从**内存布局、数据结构、跨核协议、硬件寄存器与核心 C/汇编逻辑**层面完整阐述 **A7 IV Video Extensions**（基于 Sony α7 IV / CXD90057 官方 Ver. 6.02）的实现原理。

> 本文档体系中的所有地址、结构体偏移与代码逻辑均对应官方 6.02 基线、[src/](../../src/) 公开主线源码与 [patch/](../../patch/) 中的全分类 JSON 差分（`0` 未归类项）。不分发任何 Sony 专有固件原件。

---

## 专题文档索引

| 专题文档 | 核心覆盖内容 | 对应公开源码 |
| --- | --- | --- |
| [1. AP/CP 协议、零 UXC 菜单注入与模式隔离](ap-cp-protocol-and-menu.md) | `appFw.so` 零 UXC 动态菜单注册（`menu 1567`）、`State` 布局、`0x4000` 尾字节标记（`0xA6..0xAA`）、照片模式与直接录像（Direct Rec）隔离、`0x4063/0x40A2` 延迟恢复状态机 | [ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) · [hs4k_menu_format.S](../../src/ap/ext_menu/ap_ext_menu.c) |
| [2. 5.8K 超采样（`0x0882` 自定义模式前端与全链路）](hs58k-pipeline.md) | 自定义 `0x0882`（`5760×3240`）模式前端挂载、PAL 50p 双档扩展、全屏相位对焦、原生 4K 焦点图留白、`0x0882` 1:1 坏点映射与长录防护 | [hs58k_catalog.c](../../src/cp/hs58k/cp_hs58k_catalog.c) · [hs58k_hooks.S](../../src/cp/hs58k/cp_hs58k_hooks.S) · [hs4k_ddx.c](../../src/cp/splitee/cp_ddx.c) |
| [3. CP `0x5002` SplitEE 双路管线与呼吸效应补偿](cp-splitee-pipeline.md) | `k60_split5002_build` / `bind` ABI、私有 16 KB 栈、`4352×2904` 中间画布、L2 主描述符（`0xBF5EC8/0xBF6A80`）补齐、PFR DMM 扩容、Pin 0–3 分发与 SplitEE 坏点重投影 | [hs4k_splitee.c](../../src/cp/splitee/cp_splitee.c) · [hs4k_pipeline.c](../../src/cp/splitee/cp_pipeline.c) · [hs4k_ddx.c](../../src/cp/splitee/cp_ddx.c) |
| [3. 3.5K Open Gate（3456×2304）六环全链路](open-gate-3k5.md) | RC 3:2 比例旁路、`libmpr.so` / `M01.XML` 尺寸传递、`/dev/mem` 运行期 `AV-CAM.BIN` 16 处幂等热补丁、ZPD 65×31 原地扩展与后屏触摸跟踪框 `sub_1297E8` 精确映射 | [ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) · [plans/](../../src/ap/open_gate/) · [hs4k_pipeline.c](../../src/cp/splitee/cp_pipeline.c) |
| [4. S35 4K 3:2（`0x0822`）管线、DDX 与 EVF 3:2 布局](s35-4k-32-pipeline.md) | 32 项目录 Row 31（`4672×3114` → `4336×2890` → `3840×2560` PAL 50p）、ZafSgcTable、ZPD 31 行、4 边 DDX（表 29/30）、EVF 3:2 焦点图与跟踪框同步 | [cp_hs58k_catalog.c](../../src/cp/hs58k/cp_hs58k_catalog.c) · [cp_pipeline.c](../../src/cp/splitee/cp_pipeline.c) |
| [5. 原生 17³ VFX MLUT 硬件 3D-LUT 驱动](vfx-mlut-3d-lut.md) | `menu_col=19` / HAITA 解锁、`cert-link`（保留 `AAA` 图层 ID + `nflasha15` 软链 `/cert/lut`）、`'LUT1'` 56 B UIPC 帧、DMM `0x62A` 物理地址映射、`MLUT_CONFIG_ENABLE` 124 B 非均匀网格 DMA、VSYNC 路由与 S-Log3 尾帧 `a9` 排空保护 | [ap_lut_uipc.c](../../src/ap/lut/ap_lut_uipc.c) · [vfx_mlut.c](../../src/cp/vfx_mlut/cp_vfx_mlut.c) |
| [6. 图像前端、DMM 内存域与多路输出管线](isp-and-multi-output-pipeline.md) | ISP 四层硬件域（`CamHead`→`Layer 1/2`→`Post-ISP`）、AP/CP 双 DMM 分配域与 Unit 自动选型、`Pin 0–3` 独立引用契约与 `prepared` 对象生命周期 | [hs4k_pipeline.c](../../src/cp/splitee/cp_pipeline.c) · [hs4k_hooks.S](../../src/cp/splitee/cp_hooks.S) |
| [7. 录制与编解码后端管线（MPR / AVBBC / Imola2）](recording-codec-backend.md) | `ExecReady`/`ExecEncStart`、AVBBC `0x210` 队列 `0x80550122` 转发、Imola2 编码器硬件能力与标准边界、3.5K OG 与 3.5K HD 路线差异 | [ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) · [plans/](../../src/ap/open_gate/) |
| [8. CP 模式决策、状态副本与无撕裂切换时序](cp-mode-decision-and-sync.md) | `0x4000` 分派与组合表校验、`DesiredState (G)` → `Snapshot (B)` 双缓冲拷贝、完成应答回调 `0x30461D` 与 RC 几何生产同代约束 | [hs4k_pipeline.c](../../src/cp/splitee/cp_pipeline.c) · [hs4k_format.S](../../src/cp/profiles/cp_profiles.S) |
| [9. SplitEE 坏点重投影（DDX）与四层黑电平管线](splitee-ddx-and-black-level.md) | `2×2` 保相位投影、左右窗口重叠区保留、O(1) 栈堆排序与哨兵打包、L1+L2 D-Cache 清理、校准表写入器失效与四层黑电平闭环 | [hs4k_ddx.c](../../src/cp/splitee/cp_ddx.c) · [hs4k_ddx.h](../../src/cp/splitee/cp_ddx.h) |
| [10. SRAW v3 二进制格式标准与 USB-C SSD 录制架构](sraw-v3-format-and-recording.md) | `RawPluginBridge` 薄壳/热重载架构、USB-C PD/DWC3 Host + 4 MiB `O_DIRECT` exFAT 直写、`A7M4SRAW`/`FRM3`/`RDC6`/`RAW16`/`A7M4INDX` 开放格式与无损裁切规范 | [tools/sraw_studio/](../../tools/sraw_studio/README.md) · [SRAW_V3_SPEC.md](../../tools/sraw_studio/docs/SRAW_V3_SPEC.md) |
| [11. 离线仿真验证手册（Unicorn + QEMU 双 ASLR）](offline-emulation-testing.md) | 不接真机运行 ARM Thumb-2 / AArch64 Unicorn 与双 ASLR QEMU 回归测试的环境、用例覆盖与验证边界 | [src/tests/](../../src/README.md) |

---

## 双核总体架构图

```mermaid
flowchart TB
    subgraph AP["AP: Linux / AArch64 (appFw.so + libmpr.so)"]
        M["零 UXC 动态菜单 (menu 1567)"]
        ISO["照片/直接录像隔离 & 延迟恢复"]
        MPR["libmpr.so + M01.XML 3:2 同步"]
        AVP["/dev/mem 幂等热补丁 AV-CAM.BIN"]
        LUTAP["LUT 菜单/HAITA + /usr/data/lut -> /cert/lut + S-Log3 ISP"]
        M --> ISO
        M --> MPR
        M --> AVP
    end

    subgraph IPC["跨核通信与共享内存"]
        CMD4000["0x4000 尾字节令牌 (0xA6 / 0xA7 / 0xA8)"]
        CMD4063["0x4063 / 0x40A2 / 0x4029 / 0x4056"]
        UIPC["'LUT1' 56 B UIPC (QID 0x92AE085A) + DMM 0x62A"]
    end

    subgraph CP["CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN)"]
        BOOT["启动搬运器 -> .text (7712 B) + .stream (15344 B)"]
        SPLIT["0x5002 SplitEE 双路构造 + L2 主描述符"]
        BPC["SplitEE 本机坏点重投影 + 缓存失效"]
        OG["3.5K OG 几何 + ZPD 65x31 + 触摸跟踪映射"]
        MLUT["Task 160 + DMAC-5 + 124 B 网格 DMA + VSYNC 路由"]
        SPLIT --> BPC
        SPLIT --> OG
        OG --> MLUT
    end

    ISO --> CMD4000
    ISO --> CMD4063
    LUTAP --> CMD4063
    LUTAP --> UIPC
    CMD4000 --> SPLIT
    CMD4063 --> SPLIT
    CMD4063 --> MLUT
    UIPC --> MLUT
```

---

## 双核总体分工与常驻内存布局

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ AP: Linux / AArch64 (appFw.so + libmpr.so)                                   │
│  ├─ 独立菜单注入: menu=1567 / raw_page=1589 (零 UXC 改动, 零 .rela.dyn)      │
│  ├─ 静态死槽代码段: ext_init / ext_display / ext_callbacks / ext_wire        │
│  │                 + lut_main / lut_isp / lut_iso / lut_sync (0x3137FE0+)    │
│  ├─ 自有 BSS 尾部: ext_state @ 0x8F60000 (<=4 KB), g_lut_isp_state @ 0x8F5FFD0│
│  └─ 跨核通道: 0x4000 尾字节标记 (0xA6/A7/A8) · 'LUT1' UIPC (QID 0x92AE085A)  │
└────────────────────────────────────┬─────────────────────────────────────────┘
                                     │ UIPC / Infra Exec / DMM 0x62A 共享物理内存
┌────────────────────────────────────▼─────────────────────────────────────────┐
│ CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN, VA = file_offset + 0x108000)            │
│  ├─ 启动搬运器: 0x1044110..0x10441E0 -> 常驻跳板 .text @ 0x10441E0 (7712 B)  │
│  ├─ 核心逻辑与状态: .stream @ 0x1564410..0x1568000 (15344 B, 无 libgcc 依赖)  │
│  ├─ SplitEE 管线: 0x5002 双侧前端 + L2 主描述符 + Pin 0–3 Sink + 坏点重投影   │
│  └─ VFX MLUT 驱动: Task 160 + DMAC-5 + 124 B 网格 DMA + VSYNC 逐帧路由        │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 关键工程约束

1. **零 `.rela.dyn` / 零外部运行时依赖**：
   - AP 侧补丁编译为 freestanding AArch64（`-fvisibility=hidden`），全部链接进原厂已验证 `0-xref` 死槽与 `PT_LOAD[0]` 尾部，不新增动态重定位项；
   - CP 侧编译为 freestanding ARM Thumb-2（无 `.data` / 无 `.bss` / 无 `libgcc` 除法辅助函数），所有持久化状态显式映射到 `.stream` 预留区间。
2. **向后兼容的拦截策略**：所有 ROM / ELF Hook 在未激活扩展模式或未启用自定义 LUT 时，均严格走原厂逻辑，保证原厂拍录、拍照与 S&Q 行为零回归。
3. **离线验证门禁**：
   - **CP Unicorn（Thumb-2）回归**：覆盖 SplitEE 双路构造、呼吸效应补偿 L2 矩形重配、3.5K OG 几何/焦点图/触控、VFX MLUT 初始化/DMA/尾帧排空。
   - **AP Unicorn + QEMU 双 ASLR 回归**：覆盖菜单注册、帧率约束、照片模式与直接录像状态机隔离、S-Log3 Base ISO 800 同步。
   - **全分类 JSON 差分审计**：[patch/](../../patch/) 中每一项字节替换均归属 5 类功能标签之一（`recording-profiles` / `open-gate` / `bad-pixels` / `lut` / `shared-runtime`），要求 `unclassified == 0` 且经 `patch/apply.py` 逐字节复现一致。
