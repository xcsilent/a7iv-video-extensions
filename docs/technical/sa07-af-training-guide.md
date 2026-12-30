# 自定义 SA07 对焦模型训练知识库（算法、量化规范、避坑复盘与端到端 SOP）

简体中文 | [English](en/sa07-af-training-guide.md) | [返回技术索引](README.md) | [插件容器与热重载架构](custom-af-model-sa07.md)

> **适用基线**：Sony ILCE-7M4（CXD90057 / 官方 Ver. 6.02）  
> **配套公开源码**：[src/sa07_af/](../../src/sa07_af/README.md)（训练/编解码/验证） + [src/af_plugin/pack_afm.py](../../src/af_plugin/pack_afm.py)（`AFM1 v1` 打包与验包）

本知识库面向希望为 ILCE-7M4 训练**全新自定义对焦被摄体**（如汽车、飞机、火车、摩托、昆虫、野生动物等）的开发者，系统整理 **SA07 神经网络引擎拓扑、定点算术约束、已定型 `SA_AED2_SA07 v1` QAT 训练方法论、常见翻车根因与排查表、实测参考指标、端到端复现命令以及迁移至新类别的 4 步改造清单**。

---

## 1. 机内 SA07 AI 对焦架构与宿主槽位选型

Sony ILCE-7M4 的实时被摄体/眼部识别对焦运行在 **CP 调度的专用视觉神经网络引擎 `SA07`** 上，动态加载 `/usr/sabin/*.bin` 定点权重量化字典，并在 LiveView 亮度金字塔上执行全画幅多尺度滑窗推理：

```mermaid
flowchart LR
    LV["ISP LiveView<br/>5 级 YUV422 金字塔 (抽取 8-bit 亮度 Y)"] --> AED2["主力自定义槽: SA_AED2_SA07<br/>双字典并行 (dicA 3 核 / dicB 2 核)<br/>OV1..OV8 HardSwish + T3 SE + 9 头<br/>ARM s2f 查表 + OV9 Q7 Stage-2"]
    LV --> BED["轻量自定义槽: SA_BED__SA07<br/>单字典 40 尺度滑窗<br/>OV1..OV7 LReLU + 5 头直通<br/>OV8 Q11 Stage-2"]
    AED2 --> GATE["CP 门控与追踪<br/>起锁 >= 0.98 · 保持 >= 0.60<br/>眼/锚点 >= 0.80 · 对称比约束"]
    BED --> GATE
    GATE --> AFC["AF-C 实时追焦与取景器框渲染"]
```

### 1.1 `AED2`（主力首选）vs `BED`（轻量快验）选型对比

> **澄清**：鸟类（`BED`）与动物（`AED2`）两条管线底层均运行**全画幅多尺度滑窗 CNN**，不依赖外部固化粗检器；二者均可通过 [libaf.so](custom-af-model-sa07.md) 独立共存热重载，选型核心在于模型容量、双视角分工与阈值可调性：

| 对比维度 | `SA_AED2_SA07`（Animal 宿主 — **主力推荐**） | `SA_BED__SA07`（Bird 宿主 — **轻量单字典**） |
| :--- | :--- | :--- |
| 有效载荷 | `1,029,192 B`（4 文件：双字典 `2×84` 张量 + `OV9` + 双 `s2f`） | `538,860 B`（2 文件：单字典 `76` 张量 + `OV8`） |
| 多视角表达力 | **双字典并行特化**（`dicA` 主攻紧凑/正后/3/4，`dicB` 主攻细长/侧面/3/4） | 单字典覆盖 360° 全视角 |
| 激活与注意力 | 硬件 **`HardSwish`** + **逐通道 `T3` SE 移位** + 9 输出头 | `LeakyReLU(0.01 / 0.30)` + 层级 SE + 5 输出头 |
| Stage-2 标度 | `OV9` 输出 `FA` 为 **`Q7`（`128 = 1.0`）** | `OV8` 输出 `FA` 为 **`Q11`（`2048 = 1.0`）** |
| 阈值标定灵活性 | **独立双 `s2f` LUT**：可根据白天/夜间实拍免重训重标定起锁/保持点 | 无 `s2f`，原始 Sigmoid 概率直通 CP 门控 |
| 打包槽位参数 | `pack_afm.py --slot aed2`（`host_slot = 4`） | `pack_afm.py --slot bed`（`host_slot = 1`） |

### 1.2 必须满足的 CP 运行时硬门限

- **零容忍钳位错误（`clampErr`）**：机内运行态对中间层钳位溢出采用零容忍策略——**任意一层发生 `int16`/表钳位饱和都会触发 `clampErr` 并直接把该候选框分数清零**。这是离线 AUC 很高但真机不出框的首要根因。
- **典型门控阈值**：
  - 首次起锁阈值：`face_score >= 0.98`（直通 Sigmoid 时对应 logit `>= +3.89`）；
  - 持续跟踪保持阈值：`face_score >= 0.60`；
  - 左右锚点（眼/车灯/机头关键点）得分阈值：`l_score / r_score >= 0.80`（对应 logit `>= +1.39`）；
  - 对称比检查：`min(dist(el, nose), dist(er, nose)) / max(dist(el, nose), dist(er, nose))` 决定主跟踪框稳定性。

---

## 2. SA07 定点算术与权重布局规范

### 2.1 定点算子与零饱和铁律
- **数据类型**：输入特征图、权重、偏置与中间激活全部为有符号 **`int16`（`[-32768, 32767]`）**，MAC 累加器为有符号 **`int32`**。训练与导出必须保证：
  1. 零 `int32` 累加溢出；
  2. 零中间层 `int16` / `T2` 钳位饱和（要求纯 `int64` 逐层仿真饱和率为 **`0.000000%`**）。
- **卷积 / 全连接定点核**：
  $$\text{acc} = \sum (x \cdot w) + (b \ll b_{\text{sh}}), \quad y = \left\lfloor \frac{\text{acc} + 2^{o_{\text{sh}}-1}}{2^{o_{\text{sh}}}} \right\rfloor, \quad \text{out} = \operatorname{clamp}(\operatorname{act}(y), \text{cl}_{\text{lo}}, \text{cl}_{\text{hi}})$$
- **定点激活函数**：
  - `LeakyReLU(0.01)`（`BED` 骨干与 `BED/AED2` Stage-2）：`(y * 41943 + 2^21) >> 22`；
  - `LeakyReLU(0.30)`（`BED OV7` 5 分支）：`(y * 39322 + 2^16) >> 17`；
  - **`HardSwish`（`AED2 OV1..OV8` 专属）**：$y_{\text{hs}} = (y \cdot \operatorname{clamp}(y + a,\ 0,\ b_2)) \gg s$。
    > **关键 PyTorch 陷阱**：`torch.clamp(y + a, 0, b2)` 本身已可微（区间内导数为 1、区间外为 0），**严禁**对 `clamp` 套 STE，否则 `y < -a` 死区会反向回传巨大且符号相反的梯度直接毁掉训练（详见 [aed2_stage1.py](../../src/sa07_af/sa07/aed2_stage1.py)）。
- **内存对齐补零硬约束（`pack_afm.py --check-invariants` 强制校验）**：
  - `3×3` 卷积权重按 `PAD4` 存储（`[OC, IC, 3, 4]`），第 4 列必须恒为 `0`；
  - `5×5` 卷积权重按 `PAD8` 存储（`[OC, IC, 5, 8]`），第 5..7 列必须恒为 `0`；
  - 非 4/8 对齐通道的偏置与 `1×1`/FC 冗余填充列（如 `6/8`、`18/20`、`30/32`、`42/44`、`60/64`、`150/152`、`1350/1352`）必须恒为 `0`。

---

## 3. `AED2` 与 `BED` 字典结构与输出头极性对照

### 3.1 `SA_AED2_SA07` 双字典布局（`1,028,032 B` + 双 `580 B` `s2f`）

```text
0x000000 ┌──────────────────────────────────────────────────────────────┐
         │ dicA Stage-1: 84 个权重/偏置张量 (mode=2, 占 3 核)            │  482,840 B
0x075E18 ├──────────────────────────────────────────────────────────────┤
         │ dicA 元数据表: T2(clamp) + T3(逐通道shift) + T4(层shift)      │    4,422 B
0x076F5E ├──────────────────────────────────────────────────────────────┤
         │ dicB Stage-1: 84 个权重/偏置张量 (mode=3, 占 2 核)            │  482,840 B
0x0ECD76 ├──────────────────────────────────────────────────────────────┤
         │ dicB 元数据表: T2 + T3 + T4 (可合法复用 dicA 干净 Q12 表)     │    4,422 B
0x0EDEBC ├──────────────────────────────────────────────────────────────┤
         │ Stage-2 (OV9): 15 张量 (L0..L4, ID_k, FA[Q7], FB) + 696 B 表 │   53,432 B
0x0FAF74 ├──────────────────────────────────────────────────────────────┤
         │ 尾填充 (76 B, 严禁修改)                                       │       76 B
0x0FAFC0 └──────────────────────────────────────────────────────────────┘
```

- **`dicB` 合法复用 `dicA` Q12 表**：原厂 `dicB` 在 `OV8 FC1` 使用了更紧的移位/钳位表，微调新目标时负样本易触发饱和。因 `dicA` 与 `dicB` 执行完全相同的推理微码，导出时将 `dicA` 干净的 Q12 `T2/T3/T4` 表同步复制给 `dicB` 完全合法，可彻底根治 `dicB OV8 FC1` 饱和。
- **`OV9`（Q7）与 `BED OV8`（Q11）标度差异**：`AED2 OV9` 输出 `FA` 标度为 **`Q7`（`128 = 1.0`）**，比 `BED OV8`（`Q11 = 2048`）小 `16×`，训练 `OV9` 时必须锁定 `fa_q_out = 7`，严禁套用 `BED` 的 `+2000..+4000` 锚点。
- **双 `s2f` 置信度查表（各 `580 B`）**：由 `8 × (float32 thr, uint16 start, uint16 n_steps)`（`64 B`）+ `129 × float32 lut`（`516 B`）构成，将 `H0` 原始 Q16 分数单调映射到 `[0, 1]` CP 置信度；通过 [aed2_stage1.py](../../src/sa07_af/sa07/aed2_stage1.py) 的 `fit_s2f_table()` 与 `eval_s2f_exact()` 强制通过全 `65,537` 点单调非降验证。

### 3.2 `AED2` vs `BED` 输出头极性对照（极易出错！）

| 语义 | `SA_AED2_SA07`（主力） | `SA_BED__SA07`（轻量） |
| :--- | :--- | :--- |
| 目标整体置信度 `face_score` | **`H0`**（经 `s2f` 查表） | **`Head4`**（直通 Sigmoid） |
| 画面左侧锚点分数 `l_score` | **`H1`** | **`Head1[1]`**（在后） |
| 画面右侧锚点分数 `r_score` | **`H2`** | **`Head1[0]`**（在前） |
| 左右锚点坐标 | **`H3 = [elx, ely, erx, ery]`**（**左在前、右在后**） | **`Head0 = [erx, ery, elx, ely]`**（**右在前、左在后**） |
| 中心 / 鼻尖锚点 | **`H5 = [nx, ny]`** | **`Head2 = [nx, ny]`** + `Head3 = [n_score]` |
| 姿态角 / 冗余头 | `H6..H8`（roll/yaw/pitch）；`H4` 压零防饱和 | 无 |

---

## 4. `SA_AED2_SA07 v1` 核心训练方法论（8 条铁律）

以下规范已在 **`Car 2026`** 与 **`Airplane 2026`** 两套正式发布模型上完整验证，可直接复用至任意新主体：

1. **Viewer-Space 几何三锚点 + 双字典视角重叠**：
   - 以目标中心构造对称三锚点：`el`（左锚点）、`er`（右锚点）、`nose`（中心锚点），始终保证 `elx < erx` 且 `dist(el, nose) / dist(er, nose) ≈ 1.0`，满足 CP 眼距与对称比门控；
   - `dicA`（3 核）主攻紧凑/正面/背面/3/4 视角，`dicB`（2 核）主攻细长/纯侧面/3/4 视角，两者在 3/4 过渡长宽比区间保留约 **35%–38% 重叠**，防止目标转向时掉锁。
2. **三路零泄漏数据集 + 跨类生物洗权**：
   - 严格按原始图像 ID 切分 `tr / va / locked_test`，并在裁剪级做 **MD5 跨集去重（0 字节重叠）**；
   - 必须包含 4 类负样本：① 同场景背景（`IoU < 0.05`）；② 错位/局部裁切（逼出全图单峰定位）；③ 确认 0 目标纯负场景；④ **跨类生物洗权样本**（动物 / 鸟 / 人脸），彻底洗净官方预训练权重残留的旧目标响应。
3. **极性防呆三门禁**：
   - 训练启动自动运行官方权重校验 `_verify_official_polarity()`，确认 `mean(elx) < mean(erx)`；
   - 水平翻转 `hflip` 必须成对变换 `x' = 1 - x` **并同步互换 `(el, H1) ↔ (er, H2)`**，持续断言 `lr_order_ok ≈ 1.0`；
   - 对 15% 正样本施加单侧半图遮挡并对 `H1/H2` 解耦独立监督（被遮侧监督 `0`、可见侧监督 `1`），防止左右锚点退化为同步输出。
4. **反捷径暗光与双亮点对抗**：
   - 若仅给夜间正样本加亮车灯/航行灯光晕，模型会退化为“双亮点检测器”并狂锁路灯或亮窗；
   - 标准配方：**35% 夜间负样本**主动注入 1–3 个合成路灯/双亮窗/光斑并强制惩罚，同时用独立的 **500 张暗双点对抗测试集**门禁要求 `s2f >= 0.98` 误锁率为 **`0.0%`**。
5. **3 轮持久化纯无目标滑窗难负样本挖掘**：
   - `R1 (12 ep)` → `Mine1 (20,000 难负)` → `R2 (10 ep)` → `Mine2 (20,000 难负)` → `R3 (8 ep)`；
   - **铁律**：难负挖掘**只允许扫描确认 0 目标的纯负样本图**（含全尺度滑窗、跨边界与暗光图），严禁从含目标街景/天空图挖掘（避免漏标远景目标毒化负样本），且最终轮绝不丢弃难负样本。
6. **精确 QAT 与分层学习率**：
   - 禁用 TF32（`allow_tf32 = False`），`AdamW(weight_decay=0.0)` 按张量初始幅值分层缩放学习率；
   - 每 5 步穿插全黑/全白/棋盘/条纹/强双灯/高噪等极端合成图施加逐层饱和余量惩罚，提前压制任何尖峰激活。
7. **`OV9` Q7 Stage-2 联合精修 + Split-Pool `s2f` 标定**：
   - 从 Stage-1 提取约 28,000 个真实难负锚点 patch 联合日/夜正负样本训练 `OV9`（锁定 `fa_q_out = 7`）；
   - 使用独立的日间 + 夜间路灯全图滑窗验证池拟合双 `s2f` 表，并通过 65,537 点 Q16 单调非降检查。
8. **纯 `int64` 位精确与物理退化盲测门禁**：
   - 导出前必须通过 [verify_2026_exports.py](../../src/sa07_af/verify_2026_exports.py) 与 `pack_afm.py verify --check-invariants --strict-filename`，确认全层纯 `int64` 零溢出、`0.000000%` 饱和以及噪声/散焦/JPEG/暗角正交退化盲测达标。

---

## 5. 实战避坑速查表

| 常见翻车现象 | 真实根因 | 标准解决与防呆手段 |
| :--- | :--- | :--- |
| 左右对焦点颠倒 / 迁移不收敛 | `AED2 H3` 左在前、`BED Head0` 右在前，或 `hflip` 漏换 `H1/H2` | `_verify_official_polarity()` 启动断言 + 监控 `lr_order_ok == 1.0` |
| 训练前几轮梯度爆炸 / 权重跑反 | 对 `HardSwish` 的 `torch.clamp` 误套 STE，负死区回传错号梯度 | 直接使用原生可微 `torch.clamp`（严禁 STE） |
| 离线 AUC 很高但真机完全不出框 | 某中间层偶发越过 `±32768` 或 T2 钳位触发 `clampErr` 清零 | 5 套件纯 `int64` 零溢出 + `0.000000%` 饱和硬门禁 + `dicB` 复用 `dicA` Q12 表 |
| 夜间/黄昏疯狂误锁路灯或亮窗 | 仅给暗光正样本加双光晕，模型学成“双亮点捷径” | 35% 暗光负样本注入合成双光斑 + 500 暗双点 `s2f` `0%` 门禁 |
| 难负挖掘后 AUC 反而暴跌 | 从含目标原图挖滑窗，把未标远景目标或宽窗误当负样本 | **仅从确认 0 目标的纯负样本图挖掘** |
| 实拍难越 `0.98` 起锁门槛 | 对难负样本用二次方惩罚压扁输出头幅值 | 使用线性折页边界损失 + Split-Pool `s2f` 标定 |
| `AED2` Stage-2 夜间疯狂误确认 | 误按 `BED` Q11 (`2048`) 标度训 `OV9` 或缺 Stage-1 难负 patch | 锁定 `fa_q_out = 7` (`128`) + 28,000 Stage-1 难负 patch |

---

## 6. 已发布官方参考模型实测指标（盲测隔离集）

| 指标 | **`Car 2026 · AED2 v1`**（`car_aed2_2026.afm`） | **`Airplane 2026 · AED2 v1`**（`airplane_aed2_2026.afm`） |
| :--- | :--- | :--- |
| 盲测清洁 AUC（`dicA / dicB`） | `0.9533 / 0.9455` | `0.9685 / 0.9770` |
| 暗光 / 黄昏 + 虚焦压力测试 AUC | `0.8830 / 0.8856` | `0.9000 / 0.9413` |
| 关键点定位误差（MAE） | `3.10 px / 2.95 px` | `2.78 px / 2.76 px` |
| 整帧跟踪率（日间 / 暗光或黄昏） | `96% / 94%` | `96.3% / 96.3%` |
| 500 组暗双点误锁率（`s2f >= 0.98`） | **`0.0%`**（0/500） | **`0.0%`**（0/500） |
| 全层纯 `int64` 溢出 / 饱和率 | **`0 / 0.000000%`** | **`0 / 0.000000%`** |
| 成品体积 / SHA-256 前缀 | `1,029,916 B` / `5555e8b3042a...` | `1,029,928 B` / `81e492cf49b5...` |

---

## 7. 端到端训练与 `.afm` 打包复现 SOP

> **前置条件**：Windows / Linux + CUDA GPU（推荐 ≥ 8 GB 显存），并自备从 Sony 官方 Ver. 6.02 提取的只读 `nflasha15/sabin/`（9 份官方字典，放置于 `build/official/extracted/nflasha15/sabin/` 或按 `src/sa07_af/paths.py` 配置）。所有大体积运行态目录默认落盘于 `build/af_trainer/`（可通过 `SA07_AF_WORK_ROOT` 覆写）。

### 第 1 步：初始化训练环境并验证官方 9 字典无损回环
```powershell
.\src\sa07_af\setup_env.ps1
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\sa07\codec.py --verify-all
```

### 第 2 步：准备数据集（以汽车或飞机为例）
```powershell
# 汽车路线：下载 COCO 车辆与纯无车池 + 生成 AED2 双视角零泄漏 NPZ
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\datasets\fetch_bed_car_2026.py download --n-car 3800 --n-truck 700 --n-neg 1500 --workers 32
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\datasets\fetch_aed2_car_2026.py

# 飞机路线：下载 COCO 飞机与纯天空/飞鸟抗干扰池 + 生成 AED2 双视角 NPZ
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\datasets\fetch_aed2_airplane_2026.py
```

### 第 3 步：执行 `SA_AED2_SA07 v1` 端到端 QAT 训练与 `s2f` 标定
```powershell
# 汽车双字典（支持 --stage dicA / dicB / finish 分步断点，或 --recalibrate-s2f 快速重标）
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\train\sa07_aed2_car_2026.py --r1-epochs 12 --r2-epochs 10 --r3-epochs 8 --s2-epochs 36 --batch-size 256 --lr 0.0045

# 飞机双字典
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\train\sa07_aed2_airplane_2026.py --r1-epochs 12 --r2-epochs 10 --r3-epochs 8 --s2-epochs 36 --batch-size 256 --lr 0.0045
```

### 第 4 步：打包为 `AFM1 v1` 插件包并执行硬件不变量验包
```powershell
python -B src/af_plugin/pack_afm.py pack `
  --slot aed2 `
  --aed2-dic1 build/af_trainer/exports/aed2_dic1_car_2026_qat.bin `
  --aed2-dic2 build/af_trainer/exports/aed2_dic2_car_2026_qat.bin `
  --aed2-dica-s2f build/af_trainer/exports/aed2_dica_s2f_car_2026.bin `
  --aed2-dicb-s2f build/af_trainer/exports/aed2_dicb_s2f_car_2026.bin `
  --name "Car" --desc "Detects cars and vehicles (AED2 v1)." `
  --badge "CAR" --author "YourName" --model-ver "1.0" `
  --subject-class car_train --prefer-stock-icon `
  --name-sc "汽车" --desc-sc "检测汽车与车辆目标（AED2 v1 双字典）。" `
  --name-tc "汽車" --desc-tc "偵測汽車與車輛目標（AED2 v1 雙字典）。" `
  --name-ja "車" --desc-ja "自動車・車両を検出します（AED2 v1）。" `
  --out build/af_trainer/exports/car_aed2_2026.afm `
  --manifest build/af_trainer/exports/car_aed2_2026.afm.json

# 强制校验 CRC-32、SA07 补零与表不变量、s2f 范围及存储卡 ASCII 文件名
python -B src/af_plugin/pack_afm.py verify build/af_trainer/exports/car_aed2_2026.afm --check-invariants --strict-filename
```

### 第 5 步：拷入存储卡并机内导入
1. 将通过验包的 `*.afm` 拷入 **SD 卡 `/PRIVATE/SONY/PRO/AF/`** 或 **CFA 卡 `/SONY/PRO/AF/`**；
2. 机内进入 **对焦 → 管理 AF 模型 → 导入**，存入机身持久库 `/cert/af/`（上限 16 套）；
3. 在原厂 **「脸/眼摄体检测」**、Fn 菜单或自定义键中直接选中新模型即可追焦，切回原厂项立即恢复原生识别。

---

## 8. 迁移至任意新主体的 4 步改造清单

以 [fetch_aed2_car_2026.py](../../src/sa07_af/datasets/fetch_aed2_car_2026.py) / [fetch_aed2_airplane_2026.py](../../src/sa07_af/datasets/fetch_aed2_airplane_2026.py) 为模板训练全新目标（如火车、摩托/头盔、昆虫、船只、特定宠物），只需调整 4 处即可直接复用完整训练与打包流水线：

1. **目标类别与纯净负样本过滤**：替换正样本类别 ID，并确保 `role == "neg"` 的纯负样本池严格排除目标类与外观近似类；
2. **三锚点几何与双字典长宽比分工**：保持 Viewer-Space `elx < erx` 与对称比 `≈ 1.0`，按目标典型长宽比为 `dicA`（紧凑/正后）与 `dicB`（细长/侧面）划出约 `35%` 重叠过渡带；
3. **跨类生物洗权 + 领域反捷径**：保留动物/鸟/人脸跨类洗权负样本；针对新主体的典型误触发源（如天空飞鸟/风筝之于飞机、轨道信号灯之于火车、路灯之于车辆），定向补充困难负样本与暗光光斑对抗；
4. **原生图标或自定义图标打包**：`pack_afm.py pack` 对 `car_train`、`airplane`、`insect` 支持 `--prefer-stock-icon` 直接调用索尼原生 `70×60` 图标；其他类别可通过 `--icon <png>` 打包自定义 `AFMI` 图标，或用 `--badge <1..3 ASCII>` 自动合成机内徽章。
