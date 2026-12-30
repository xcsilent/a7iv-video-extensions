# 自定义对焦识别模型（`.afm` / `AFM1 v1`）、双宿主热重载与 SA07 训练管线

简体中文 | [English](en/custom-af-model-sa07.md) | [返回技术索引](README.md)

> [!NOTE]
> 本实现已完成真机验收、QEMU 插件回归（[test_af_plugin.py](../../src/af_plugin/test_af_plugin.py)、[test_afm.py](../../src/af_plugin/test_afm.py)）与纯 `int64` 硬件不变量门禁验证，对应单体插件 `libaf.so`（`v1`）已内置于 [patch/plugins/](../../patch/plugins/manifest.json)。

本文阐述 **自定义对焦识别模型（`.afm` / `AFM1 v1`）** 的全栈架构：包括 `AFM1 v1` 模块化容器格式、`libaf.so`（`v1`）如何将最多 16 套自定义模型无缝融入原厂「脸/眼摄体检测」列表、如何通过 `AED2` + `BED` 双宿主机制与后台异步工作线程实现无撕裂热重载，以及 [src/sa07_af/](../../src/sa07_af/README.md) 离线量化感知训练（QAT）与 `int64` 验包流水线。

---

## 1. 全链路数据流

```mermaid
flowchart LR
    TRAIN["PC 离线训练 (src/sa07_af/)<br/>PyTorch 硬件精确 QAT<br/>纯 int64 零溢出/零饱和门禁"] --> PACK["pack_afm.py (AFM1 v1)<br/>256 B 头 + 字典段 + AFMI/AFML/AFMX<br/>--check-invariants 验包"]
    PACK --> CARD["SD / CFA 卡<br/>PRIVATE/SONY/PRO/AF/<br/>或 SONY/PRO/AF/"]
    CARD --> LIBAF["AP: libaf.so (v1)<br/>校验 CRC-32 与字典精确字节数<br/>持久存至 /cert/af/ (上限 16 套)"]
    LIBAF --> MERGE["原厂「脸/眼摄体检测」列表<br/>(raw_page=537)<br/>主菜单 / Fn / 自定义键自动共享"]
    LIBAF --> WORKER["异步 Worker 线程<br/>解压至 /tmp_wbshd/af_active/ (tmpfs)<br/>两步卸载 -> bind 挂载 -> 重载 CP"]
    WORKER --> SA07["CXD90057 SA07 识别引擎<br/>AED2 (Target=1) / BED (Target=2)"]
```

---

## 2. `.afm`（`AFM1 v1`）二进制容器规范（[af_abi.h](../../src/abi/af_abi.h)）

单文件大小上限 **`1.5 MiB`**（`1,572,864 B`），由 `256 B` 定长文件头、1–4 个连续字典负载段以及 3 类可选尾部扩展块组成，每一段与每一块均携带独立 IEEE CRC-32 校验：

### 2.1 `AFM1` 文件头与官方字典精确字节契约
- **文件头（`256 B`）**：包含魔数 `"AFM1"`、容器版本 `1`、机型标识 `0x0704`、目标宿主槽位 `host_slot`、段数 `section_count`（`1..4`）、模型版本号 `model_ver`（`0x0100 = v1.0`）、目标类别 `subject_class`（用于可选绑定索尼原生 `70×60` 汽车/飞机/昆虫图标）、`badge[4]`、默认名称/描述、作者与 `sections[4]` 索引表。
- **官方只读字典精确字节契约（位于 `/usr/sabin/`）**：加载器强制校验每个字典段的字节长度与原厂严格相等，避免越界或结构错位：

| 宿主模式 (`host_slot`) | 对应原生目标槽 | 包含字典文件与精确字节数 | 典型无扩展块总大小 |
| :--- | :--- | :--- | ---: |
| **`AED2`（主力双字典，slot=4）** | Animal（`Target=1`） | `aed2_dic1.bin`（`460,032 B`）+ `aed2_dic2.bin`（`568,000 B`）+ `aed2_dica_s2f.bin`（`580 B`）+ `aed2_dicb_s2f.bin`（`580 B`） | `1,029,448 B` |
| **`BED`（轻量单字典，slot=1）** | Bird（`Target=2`） | `bed_dic1.bin`（`460,032 B`）+ `bed_dic2.bin`（`78,828 B`） | `539,116 B` |
| **`HUMAN_PDN`（slot=2）** | Human（`Target=0`） | `pdn_dic.bin`（`72,988 B`） | `73,244 B` |
| **`HUMAN_TRIO`（slot=3）** | Human（`Target=0`） | `fdn_front_dict.bin`（`103,316 B`）+ `fdn_side_dict.bin`（`103,316 B`）+ `pdn_dic.bin`（`72,988 B`） | `279,876 B` |

### 2.2 可选扩展块（均带独立 CRC-32）
- **`AFMI`（`2,192 B`）**：`70×60` 4-bit 16 色双 RGBA4444 调色板图标（常规态 + 选中态，居中对齐至 80 px 步幅），完全匹配索尼原厂摄体检测行图标尺寸。
- **`AFML`（变长，最多 34 语种）**：严格对齐 ILCE-7M4 原厂语言 ID 表（`0=en`、`1=ja`、`24=zh-TW`、`25=zh-CN` 等共 34 种语言），自动跟随相机系统语言显示本地化名称与帮助说明。
- **`AFMX`（4 B 对齐 TLV）**：承载训练数据集备注、盲测指标摘要、推荐机身对焦设置提示与模型指纹。

---

## 3. AP 侧单体插件与双宿主无撕裂热重载（[af_core.c](../../src/af_plugin/src/af_core.c)）

### 3.1 原生菜单无缝融合
- `libaf.so`（`v1`）零 `.init_array` 构造器、零 AP 代码区 Patch、零 RELRO 修改，通过替换 `MAP_PAGES[537]`（原厂「脸/眼摄体检测」页）的选项表指针，将已导入的最多 **16 套** `.afm` 模型直接追加在「人 / 动物 / 鸟类」之后，并级联注册「管理 AF 模型」入口。
- 由于主菜单、实时取景 Fn 菜单与自定义键「切换被摄体检测目标（`UI=1373`）」共用同一底层页表，自定义模型在这三个入口自动同步出现并参与循环切换。
- 图标渲染严格在 UI 线程执行，按 **`AFMI` 文件内嵌图标 → 原厂类别图标（若设置 `PREFER_STOCK_ICON`）→ 基于 `badge` 自动合成的索尼风格方框徽标** 三级回退，采用原子发布与负缓存防止反复解码。

### 3.2 `AED2` + `BED` 双宿主共存与两步热重载
- **不侵入 `/cert` 校准区与只读 `/usr`**：导入的 `.afm` 原文件保存在 `/cert/af/`（导入前通过 `statvfs()` 按 16 KiB 簇对齐计算实际占用，并强制保留 `≥ 2 MiB` 剩余空间以保护校准分区余量）。
- **后台异步 Worker 线程**：为避免阻塞 UI 线程，所有文件解包、CRC 复核与挂载切换均由按需唤醒的后台 condvar 线程执行：
  1. 若目标宿主槽当前正在运行，先通过原厂属性事务将识别目标短暂切离该宿主并等待 CP 卸载完成（约 `220 ms`）；
  2. 将选中 `.afm` 内的字典段展开至纯内存盘 **`/tmp_wbshd/af_active/`**（`tmpfs`，不写闪存），校验后原子 `mount --bind` 映射到只读 `/usr/sabin/<dict>.bin`；
  3. 切回对应宿主目标（`AED2 → Target=1`、`BED → Target=2`），触发 CP 将新字典加载进 SA07 识别流水线；
  4. 用户选回原厂「人 / 动物 / 鸟类」时，后台线程自动解除该宿主的 bind 挂载并重新装载原厂只读字典，恢复 100% 原生识别。

---

## 4. SA07 离线训练与 `int64` 位精确验包流水线（[src/sa07_af/](../../src/sa07_af/README.md)）

社区开发者可直接复用 [src/sa07_af/](../../src/sa07_af/README.md) 训练新的对焦目标：
1. **无损字典编解码（[sa07/codec.py](../../src/sa07_af/sa07/codec.py)）**：支持全部 9 份官方字典的 0 字节无损解包与回包校验（`--verify-all`）。
2. **双架构硬件精确 QAT 模型**：
   - **主力 `AED2`（[sa07/aed2_stage1.py](../../src/sa07_af/sa07/aed2_stage1.py) + [sa07_stage2_2026.py](../../src/sa07_af/train/sa07_stage2_2026.py)）**：双视角（`dicA` 正后/3/4、`dicB` 侧面/3/4）Stage-1（28 层 `HardSwish` + 逐通道 SE + 9 头）搭配 `OV9` Q7 Stage-2 与 Split-Pool `s2f` 分数映射标定；已落地 **`Car 2026`**（`sa07_aed2_car_2026.py`）与 **`Airplane 2026`**（`sa07_aed2_airplane_2026.py`）。
   - **轻量 `BED`（[sa07/bed_stage1.py](../../src/sa07_af/sa07/bed_stage1.py)）**：单字典 28 层 `LeakyReLU` + 5 头搭配 `OV8` Q11 Stage-2，适合轻量目标快速迭代。
3. **纯 `int64` 零溢出/零饱和门禁（[verify_2026_exports.py](../../src/sa07_af/verify_2026_exports.py)）**：导出权重必须通过纯 `int64` 位精确前向仿真、正交退化盲测（噪声/散焦/压缩/暗角）以及 `pack_afm.py verify --check-invariants --strict-filename` 检查，确保在机内定点加速器上零溢出与零饱和失真。

> **完整训练方法论、定点规范、避坑速查表与新主体 4 步迁移 SOP**：详见 [自定义 SA07 对焦模型训练知识库](sa07-af-training-guide.md)。
