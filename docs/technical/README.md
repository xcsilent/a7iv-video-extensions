# 核心代码实现原理与技术架构

简体中文 | [English](en/README.md) | [返回首页](../../README.md)

本目录面向固件逆向研究者与社区开发者，从**内存布局、数据结构、跨核协议、插件架构与核心 C/汇编逻辑**层面系统阐述 **A7 IV Video Extensions**（基于 Sony α7 IV / CXD90057 官方 Ver. 6.02）的软件实现与管线原理。

> 本文档体系中的所有地址、结构体偏移与代码逻辑均对应官方 6.02 基线、[src/](../../src/README.md) 公开主线源码与 [patch/](../../patch/) 中的全分类 JSON 差分（`0` 未归类项）。不分发任何 Sony 专有固件原件。

---

## 专题文档索引（共 18 篇）

| 专题文档 | 核心覆盖内容 | 对应公开源码 |
| --- | --- | --- |
| [1. AP/CP 协议、零 UXC 菜单注入与模式隔离](ap-cp-protocol-and-menu.md) | `appFw.so` 零 UXC 动态菜单注册（`menu 1567`）、`State` 布局、`0x4000` 尾字节令牌（`0xA5..0xAC`）、照片/直接录像隔离与 `0x4063/0x40A2` 延迟恢复状态机 | [ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) · [wire_format_abi.h](../../src/abi/wire_format_abi.h) |
| [2. 5.8K 超采样（`0x0882` 自定义模式前端与全链路）](hs58k-pipeline.md) | 自定义 `0x0882`（`5760×3240`）模式前端挂载、PAL 50p 双档扩展、全屏相位对焦、原生 4K 焦点图留白、`0x0882` 1:1 坏点映射与长录防护 | [cp_hs58k_catalog.c](../../src/cp/hs58k/cp_hs58k_catalog.c) · [cp_hs58k_hooks.S](../../src/cp/hs58k/cp_hs58k_hooks.S) · [cp_ddx.c](../../src/cp/splitee/cp_ddx.c) |
| [3. CP `0x5002` SplitEE 双路管线与呼吸效应补偿](cp-splitee-pipeline.md) | `k60_split5002_build` / `bind` ABI、私有 16 KB 栈、`4352×2904` 中间画布、L2 主描述符补齐、PFR DMM 扩容、Pin 0–3 分发与 SplitEE 坏点重投影 | [cp_splitee.c](../../src/cp/splitee/cp_splitee.c) · [cp_pipeline.c](../../src/cp/splitee/cp_pipeline.c) · [cp_ddx.c](../../src/cp/splitee/cp_ddx.c) |
| [4. 3.5K Open Gate（`3456×2304`）六环全链路](open-gate-3k5.md) | RC 3:2 比例旁路、`libmpr.so` / `M01.XML` 尺寸传递、`/dev/mem` 运行期 `AV-CAM.BIN` 幂等热补丁、ZPD 65×31 扩展与后屏触摸跟踪框映射 | [ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) · [open_gate/](../../src/ap/open_gate/) · [cp_pipeline.c](../../src/cp/splitee/cp_pipeline.c) |
| [5. S35 4K 3:2（`0x0822`）与 `0x0823` 管线、DDX 与 EVF 3:2 布局](s35-4k-32-pipeline.md) | 33 项私有目录 Row 31/32（`5024×3350` 1.395× → `3840×2560` PAL 50p 与 `4672×3114` 1.50×）、ZafSgcTable、ZPD 31 行、4 边 DDX 与 EVF 3:2 布局同步 | [cp_hs58k_catalog.c](../../src/cp/hs58k/cp_hs58k_catalog.c) · [cp_pipeline.c](../../src/cp/splitee/cp_pipeline.c) |
| [6. 3.2K 100p（`0x5220`）与 100p 陀螺仪/RTMD 全链路管线](k32-100p-and-gyro-pipeline.md) | PAL 100p 近全幅 `3200×1792`（`8.96 ms`）、28 枚原生菜单/HUD 图标、`280M/200M` 码率与余量对齐、CP `k58_lmb_100p_bridge` 与 `libmpr_gyro_100p` 50 Hz→100 fps 半槽拆分 | [libmpr_gyro_100p.c](../../src/ap/open_gate/libmpr_gyro_100p.c) · [ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) · [cp_hs58k_hooks.S](../../src/cp/hs58k/cp_hs58k_hooks.S) |
| [7. 原生 17³ VFX MLUT 3D-LUT 驱动与尾帧排空](vfx-mlut-3d-lut.md) | `menu_col=19` / HAITA 解锁、`cert-link`（保留 `AAA` 图层 ID + `nflasha15` 软链 `/cert/lut`）、`'LUT1'` 56 B UIPC、DMM `0x62A` 映射、124 B 网格提交与尾帧排空保护 | [ap_lut_uipc.c](../../src/ap/lut/ap_lut_uipc.c) · [cp_vfx_mlut.c](../../src/cp/vfx_mlut/cp_vfx_mlut.c) |
| [8. 双原生 ISO `800 / 3200` Cine EI 与副厂电池解限架构](cine-ei-dual-base-iso.md) | 四档 Log 拍摄解锁、`AP_LUT_EI_SLOT`/`EI2_SLOT`、26 档 EI 契约、`'LUT1'` `op=4` `SetEiGain` 跨核协议、防烧录护栏与 4 处副厂电池软认证解限边界 | [build_ap.py](../../src/ap/build_ap.py) · [ap_lut_uipc.c](../../src/ap/lut/ap_lut_uipc.c) · [cp_vfx_mlut.c](../../src/cp/vfx_mlut/cp_vfx_mlut.c) |
| [9. 创意外观+（`.clk` v1）跨核色彩管线、容器与离线拟合](custom-creative-look-pipeline.md) | `2,560 B` `CLK1` 容器 + `1,312 B` `CLKI` 图标块、`libclk.so` 菜单融合、`'CLK1'` 64×40 B 分片 UIPC、CP 3-Bank Seqlock 4 级色彩注入与离线/Pyodide 拟合转换 | [clk_abi.h](../../src/abi/clk_abi.h) · [clk_core.c](../../src/clk/plugin/src/clk_core.c) · [cp_clk.c](../../src/cp/clk/cp_clk.c) |
| [10. 自定义对焦模型（`.afm` / `AFM1 v1`）、双宿主热重载与 SA07 架构](custom-af-model-sa07.md) | `AFM1 v1` 容器（`AFMI`/`AFML`/`AFMX`）、9 份官方字典字节契约、`libaf.so` 原厂菜单融合与 `AED2`+`BED` 双宿主 `tmpfs` 热重载 | [af_abi.h](../../src/abi/af_abi.h) · [af_core.c](../../src/af_plugin/src/af_core.c) |
| [11. 自定义 SA07 对焦模型训练知识库（算法、量化、避坑与 SOP）](sa07-af-training-guide.md) | `AED2`/`BED` 网络拓扑与头极性对照、定点零饱和约束、8 条 QAT 训练铁律、避坑速查表、`Car/Airplane 2026` 指标、端到端命令与新主体 4 步迁移清单 | [sa07_af/](../../src/sa07_af/README.md) · [pack_afm.py](../../src/af_plugin/pack_afm.py) |
| [12. 统一 AArch64 插件加载器（`liba7iv_loader.so`）与单体插件架构](unified-plugin-loader.md) | 零 `.init_array` 防死锁装载、`liba7iv_loader.so` 统一加载 3 份业务单体 `.so`（`/usr/lib/`）、`RawPluginBridge` 级联回调、子集裁剪与 `/log/disable_*` 止损开关 | [a7iv_plugin_abi.h](../../src/plugin_loader/include/a7iv_plugin_abi.h) · [a7iv_loader.c](../../src/plugin_loader/src/a7iv_loader.c) · [test_loader.py](../../src/plugin_loader/test_loader.py) |
| [13. 图像前端、DMM 内存域与多路输出管线](isp-and-multi-output-pipeline.md) | ISP 四层处理域（`CamHead`→`Layer 1/2`→`Post-ISP`）、AP/CP 双 DMM 分配域与 Unit 自动选型、`Pin 0–3` 独立引用契约与 `prepared` 对象生命周期 | [cp_pipeline.c](../../src/cp/splitee/cp_pipeline.c) · [cp_hooks.S](../../src/cp/splitee/cp_hooks.S) |
| [14. 录制与编解码后端管线（MPR / AVBBC / Imola2）](recording-codec-backend.md) | `ExecReady`/`ExecEncStart`、AVBBC `0x210` 队列 `0x80550122` 转发、Imola2 编码器能力与标准边界、3.5K OG 与 3.5K HD 路线差异 | [ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) · [open_gate/](../../src/ap/open_gate/) |
| [15. CP 模式决策、状态副本与无撕裂切换时序](cp-mode-decision-and-sync.md) | `0x4000` 分派与组合表校验、`DesiredState (G)` → `Snapshot (B)` 双缓冲拷贝、完成应答回调 `0x30461D` 与 RC 几何生产同代约束 | [cp_pipeline.c](../../src/cp/splitee/cp_pipeline.c) · [cp_profiles.S](../../src/cp/profiles/cp_profiles.S) |
| [16. SplitEE 坏点重投影（DDX）与四层黑电平管线](splitee-ddx-and-black-level.md) | `2×2` 保相位投影、左右窗口重叠区保留、O(1) 栈堆排序与哨兵打包、缓存清理、校准表写入器失效与四层黑电平闭环 | [cp_ddx.c](../../src/cp/splitee/cp_ddx.c) · [cp_ddx.h](../../src/cp/splitee/cp_ddx.h) |
| [17. SRAW v3 二进制格式标准与 USB-C SSD 录制架构](sraw-v3-format-and-recording.md) | `liba7iv_loader.so` + 单体 `librawrec.so`、USB-C PD/DWC3 Host + 4 MiB `O_DIRECT` exFAT 直写、`A7M4SRAW`/`FRM3`/`RDC6`/`RAW16`/`A7M4INDX` 开放格式与无损裁切规范 | [src/raw_rec/](../../src/raw_rec/build_raw_rec.py) · [SRAW_V3_SPEC.md](../../tools/sraw_studio/docs/SRAW_V3_SPEC.md) |
| [18. 离线仿真验证手册（Unicorn + QEMU 双 ASLR）](offline-emulation-testing.md) | 不接真机运行 ARM Thumb-2 / AArch64 Unicorn、双 ASLR QEMU 与 4 插件门禁回归的环境、用例覆盖与验证边界 | [src/README.md](../../src/README.md) |

---

## 双核与统一插件总体架构图

```mermaid
flowchart TB
    subgraph AP["AP: Linux / AArch64 (appFw.so + libmpr.so + /usr/lib/ 4 插件)"]
        M["零 UXC 7 档扩展菜单 (menu 1567) + 28 原生图标"]
        MPR["libmpr.so: 3:2 封装回放 + 100p Gyro 半槽拆分"]
        LUTAP["LUT & 双原生 ISO Cine EI + /usr/data/lut -> /cert/lut"]
        BATT["副厂电池 4 处软认证解限"]
        LOADER["liba7iv_loader.so (v1) via RawPluginBridge"]
        P_RAW["librawrec.so (v1)<br/>USB-C SSD SRAW v3"]
        P_CLK["libclk.so (v1)<br/>创意外观+ .clk"]
        P_AF["libaf.so (v1)<br/>自定义对焦 .afm (tmpfs bind)"]
        M --> MPR
        LOADER --> P_RAW
        LOADER --> P_CLK
        LOADER --> P_AF
    end

    subgraph IPC["跨核通信与共享内存"]
        CMD4000["0x4000 尾字节令牌 (0xA5..0xAC)"]
        UIPC["Task 160 UIPC (0x92AE085A): 'LUT1' (含 EIGAIN) + 'CLK1' 分片"]
        LMB["50 Hz LMB 陀螺仪/OIS 共享环"]
        SABIN["/usr/sabin/*.bin -> /tmp_wbshd/af_active/"]
    end

    subgraph CP["CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN)"]
        BOOT["启动搬运器 -> .text + .ext_code + .stream"]
        PIPE["SplitEE (0x5002/0x5220) + 33 项目录 (0x0882/0x0822/0x0823) + DDX"]
        MLUT["VFX MLUT 17^3 3D-LUT + Cine EI 监看增益 + 尾帧排空"]
        CPCLK["CP 创意外观+ 3-Bank Seqlock (CC1/DevGma/DevLmx/DevLut)"]
        SA07["SA07 识别引擎 (AED2 / BED 双宿主)"]
    end

    M --> CMD4000 --> PIPE
    PIPE --> LMB --> MPR
    LUTAP --> UIPC --> MLUT
    P_CLK --> UIPC --> CPCLK
    P_AF --> SABIN --> SA07
```

---

## 双核总体分工与常驻内存布局

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ AP: Linux / AArch64 (appFw.so + libmpr.so + 4 份 /usr/lib/ 单体插件)          │
│  ├─ 独立菜单注入: menu=1567 / raw_page=1589 (零 UXC 改动, 零 .rela.dyn)      │
│  ├─ 静态死槽代码段: ext_* 死槽 + lut_* / AP_LUT_EI_SLOT / AP_LUT_EI2_SLOT    │
│  ├─ 自有 BSS 尾部: ext_state @ 0x8F60000, RawPluginBridge @ 0x8F60F00        │
│  ├─ libmpr.so: sub_25D6D4 (4,164 B 死槽) 承载 100p Gyro 半槽拆分 PIC 代码     │
│  └─ 统一插件: liba7iv_loader.so -> librawrec.so / libclk.so / libaf.so       │
└────────────────────────────────────┬─────────────────────────────────────────┘
                                     │ UIPC / LMB / DMM / tmpfs bind-mount
┌────────────────────────────────────▼─────────────────────────────────────────┐
│ CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN, VA = file_offset + 0x108000)            │
│  ├─ 启动搬运器: .text 跳板 (7,648 B) + .ext_code (98,304 B) + .stream        │
│  ├─ 视频管线: 0x5002 / 0x5220 / 0x0882 / 0x0822 / 0x0823 + DDX + EVF 3:2     │
│  ├─ 色彩管线: VFX MLUT (LUT + Cine EI 监看增益) + CP 创意外观+ 3-Bank 引擎    │
│  └─ 兼容层: 副厂镜头 4 字节过滤绕过 + SA07 AED2/BED 字典热重载支持            │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 关键工程约束

1. **零 `.rela.dyn` / 零 `.init_array`**：
   - AP 侧固件补丁编译为 freestanding AArch64（`-fvisibility=hidden`），全部链接进已验证 `0-xref` 死槽与 `PT_LOAD[0]` 尾部，不新增动态重定位项；
   - 4 份原生插件均满足零 `.init_array` 构造器与 `GLIBC <= 2.25` 符号边界，由 `liba7iv_loader.so` 在 `dlopen()` 返回后有序初始化；
   - CP 侧编译为 freestanding ARM Thumb-2（无 `.data` / 无 `.bss` / 无 `libgcc` 除法辅助函数）。
2. **向后兼容的拦截策略**：所有 ROM / ELF Hook 在未激活扩展模式、自定义 LUT、`.clk` 或 `.afm` 时均严格走原厂逻辑，保证原厂拍录、拍照、回放与 S&Q 行为零回归。
3. **离线验证门禁**：
   - **CP Unicorn（Thumb-2）回归**：覆盖 7 档扩展格式、呼吸效应补偿、3:2 几何/EVF/触控、VFX MLUT 与 Cine EI、CP 创意外观+ 及坏点重投影；
   - **AP Unicorn + QEMU 双 ASLR + 插件回归**：覆盖菜单、Cine EI 合同、100p 陀螺仪、4 插件装载与 `librawrec` / `libclk` / `libaf` 独立回归；
   - **全分类 JSON 差分审计**：[patch/](../../patch/) 中每一项字节替换均归属 11 类功能标签之一（`recording-profiles` / `hs58k` / `open-gate` / `bad-pixels` / `lut` / `raw-recorder` / `custom-creative-look` / `custom-af-model` / `battery-bypass` / `lens-af` / `shared-runtime`），要求 `unclassified == 0` 且经 `patch/apply.py` 逐字节复现一致。
