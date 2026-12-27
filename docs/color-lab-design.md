# A7 IV Color Lab 设计文档与架构思路

> 本文档完整记录 **A7 IV Color Lab**（在线滤镜库、浏览器端纯本地格式转换器、离线目录构建脚本及色彩准确度验证体系）的设计目标、架构选型、色彩管线、关键排障记录与后续复核清单，供本地使用 Antigravity 复核与迭代。

## 1. 项目定位与核心设计原则

**A7 IV Color Lab** 是 `a7iv-video-extensions` 的配套纯静态 Web 应用与离线色彩工具链，服务于 **Sony α7 IV（ILCE-7M4）** 机内 **创意外观+（`.clk`）** 与 **视频 3D-LUT（17³ `S-Log3 / S-Gamut3.Cine` `.cube`）** 生态。

核心设计原则如下：

1. **纯静态、零后端、隐私本地化**：全站部署于 GitHub Pages（`site/`），不依赖任何服务端 API；格式转换通过 **Pyodide（WebAssembly + NumPy + Pillow）** 完全在用户浏览器本地执行，照片与预设文件绝不上传服务器。
2. **中性无色偏（Achromatic）视觉系统**：调色与滤镜对比场景对界面底色极度敏感，因此提供三态中性外观切换（`auto` 跟随系统 / `dark` 纯黑 OLED `#000000` / `light` 中性浅灰 `#f4f4f5`），杜绝高饱和装饰色干扰色彩判断。
3. **统一基准、量化透明**：全站所有滤镜使用同一张索尼 **ST（标准）** 实拍参考图（`assets/reference_st.jpg`）离线渲染前后对比 WebP，并在卡片与详情弹窗中透明标注原始来源、CIEDE2000 平均色差（ΔE00）、P95 极值色差与 24 色 ColorChecker 双排对比。
4. **“拍照 `.clk` + 视频 `.cube`”双轨同源**：每款收录的滤镜均同步产出机内拍照直出 `.clk`（拷入 `/PRIVATE/SONY/PRO/CLK/`）与配套的 17×17×17 视频 `.cube`（拷入 `/PRIVATE/SONY/PRO/LUT/`），覆盖 Log 监看、PPLUT1–4 机内直出与达芬奇 / Premiere / FCPX 后期调色。

---

## 2. 系统架构与目录映射

```mermaid
flowchart TB
    subgraph SRC["上游数据源（离线工作区，不直接对外暴露）"]
        FLOG["富士官方 65³ F-Log2.zip<br/>tmp/F-Log2.zip (10 款胶片模拟)"]
        HA["Hearts-Ace (#m4)<br/>third_party/sony-a7r5-custom-firmware/m4-filters (166 款)"]
        ERLLA["Erlla (M4 Color Lab)<br/>third_party/sony-a7m4-custom-firmware origin/gh-pages:filters (32 款)"]
        REF["统一参考图<br/>site/assets/reference_st.jpg"]
    end

    subgraph TOOLS["离线色彩工具链 (tools/clk/)"]
        CONV_F["convert_flog2_cube.py<br/>65³ F-Log2 -> .clk + 17³ S-Log3 .cube"]
        CONV_E["clk_convert.py / clk_fit.py<br/>Erlla JSON / DCP / XMP / CUBE 拟合"]
        SIM["camdev_sim.py / rom_tables.py<br/>α7 IV 机内 DevGma+DevLmx+DevLut 仿真"]
        VERIFY["verify_color_accuracy.py<br/>全色域 / 24色卡 / 实拍 ΔE00 校验"]
    end

    subgraph BUILD["静态目录构建器"]
        BUILDER["site/scripts/build_catalog.py"]
    end

    subgraph SITE["GitHub Pages 静态站点 (a7iv-video-extensions/site/)"]
        MANIFEST["manifest.json (schema v3 · 208 款)"]
        DL["downloads/clk/* & downloads/cube/*"]
        PREV["assets/previews/*.webp"]
        PY["py/clk/*.py (供 Pyodide 加载)"]
        UI["index.html + app.js + converter.js + styles.css"]
    end

    FLOG --> CONV_F --> BUILDER
    HA --> CONV_E --> BUILDER
    ERLLA --> CONV_E --> BUILDER
    REF --> SIM --> BUILDER
    BUILDER --> MANIFEST
    BUILDER --> DL
    BUILDER --> PREV
    BUILDER --> PY
    MANIFEST --> UI
    DL --> UI
    PREV --> UI
    PY --> UI
    CONV_F -. 离线精度抽检 .-> VERIFY
```

### 关键文件职责清单

| 路径 | 所属位置 | 核心职责 |
| :--- | :--- | :--- |
| `site/index.html` | 公开仓库 | 三大主标签页（`创意外观+ .clk`、`视频 LUT .cube`、`格式转换`）、分区/子分页容器、前后对比弹窗与格式说明卡片 |
| `site/app.js` | 公开仓库 | 加载 `manifest.json`，驱动一级分区（全部/作者转换/第三方社区）、二级社区仓库子分页（Hearts-Ace/Erlla）、动态品牌胶囊、排序搜索、滑块对比与 JSZip 批量打包 |
| `site/converter.js` | 公开仓库 | 懒加载 Pyodide `v0.26.4` 与 `site/py/clk/*.py`，处理浏览器本地双向格式转换与用户自选照片实时预览 |
| `site/styles.css` | 公开仓库 | 中性无色偏三态主题变量、响应式卡片网格、分组/子分页栏与对比滑块样式 |
| `site/scripts/build_catalog.py` | 公开仓库 | 一键同步 `tools/clk/*.py`、批量转换作者/Hearts-Ace/Erlla 三路滤镜、渲染 WebP 预览并输出 `manifest.json` |
| `site/manifest.json` | 公开仓库 | 全站元数据索引（`schema_version: 3`），当前收录 **208** 款滤镜 |
| `.github/workflows/deploy-pages.yml` | 公开仓库 | 推送 `site/` 变更至 `main` 后自动构建并部署 GitHub Pages |
| `tools/clk/convert_flog2_cube.py` | 主工作区 | 富士官方 65³ F-Log2 / F-Gamut LUT 到 α7 IV `.clk` 与 17³ `S-Log3 / S-Gamut3.Cine` `.cube` 的离线转换器 |
| `tools/clk/verify_color_accuracy.py` | 主工作区 | 一键色彩准确度验证脚本，输出 21³ 全色域、18% 中灰、6 大摄影分区、24 色卡与实拍图 ΔE00 报告及热力对比图 |

---

## 3. 滤镜库信息架构与分组设计思路

### 3.1 为什么采用“一级来源分区 + 二级社区仓库子分页 + 动态品牌胶囊”

随着滤镜来源从单一社区扩展为“作者自转 + 多开源社区”，扁平的品牌列表会混淆来源可信度与版权归属，而把具体机型/技术名（如“富士官方 F-Log2”）写死在一级分区标题又会限制后续扩展其他品牌或风格。因此采用三层解耦结构：

1. **一级分区（`group`）**：
   - `全部滤镜`（208）
   - `作者转换`（`group: "author"`，当前 10 款）：保持中性标题，不绑定“富士 F-Log2”字样，便于后续继续增加其他品牌或作者自调滤镜。
   - `第三方社区`（`group: "community"`，当前 198 款）：聚合外部开源社区贡献。
2. **二级子分页（`source_id`，仅在选中「第三方社区」时展开）**：
   - `全部社区仓库`（198）
   - `Hearts-Ace (#m4)`（`source_id: "hearts-ace-m4"`，166 款）
   - `Erlla (M4 Color Lab)`（`source_id: "erlla-m4"`，32 款）
   - 设计意图：既保留两家社区同款滤镜供用户交叉对比，又避免在全库视图下重复刷屏；切离「第三方社区」时自动重置 `source = "all"` 并隐藏子分页栏。
3. **三级动态品牌胶囊（`brand`）**：
   - 品牌计数根据当前选中的 `group` 与 `source` 实时过滤统计（例如切到 `作者转换` 仅显示 `富士数码 · 官方 F-Log2 (10)`；切到 `Erlla` 仅显示其实际涵盖的富士 `12`、理光 `9`、柯达 `8`、徕卡 `3`）。
   - 若切换分区或仓库后当前选中品牌数量归零，自动回退至 `全部品牌`，避免出现空白误导。
   - 顶部的「打包下载当前筛选 (`.zip`)」与上述所有筛选条件联动，按相机 SD 卡真实路径（`PRIVATE/SONY/PRO/CLK/` 或 `PRIVATE/SONY/PRO/LUT/`）生成可直接解压拷卡的压缩包。

### 3.2 `manifest.json`（`schema_version: 3`）核心数据契约

- `groups[]`：`id`、`label`、`short_label`、`description`、`count`
- `sources[]`：`id`、`group`、`name`、`short_name`、`site_url`、`repo_url`、`description`、`count`
- `brands[]`：`id`、`label`、`count`（按 `BRAND_META` 固定展示顺序排列，`fuji-flog2` 置顶）
- `counts`：`total`、`by_group`、`by_brand`、`by_source`
- `filters[]` 单条记录核心字段：
  - 身份与分类：`id`、`name`、`short_name`、`group`、`group_label`、`brand`、`brand_label`、`brand_short`、`sub_series`
  - 溯源信息：`source_id`、`source_label`、`source_url`、`source_repo_url`、`source_note`、`updated_at`
  - 精度与文件：`delta_e_mean`、`delta_e_p95`、`clk_path`、`clk_bytes`、`clk_flags`、`cube_path`、`cube_size`、`cube_bytes`
  - 视觉预览：`swatches`（24 色卡 hex）、`thumb`、`previews[]`（统一 `role: "camera"` 原图与 `role: "reference"` 效果图）

---

## 4. 色彩管线与格式转换设计

### 4.1 Sony α7 IV 机内 `.clk` 硬件色彩模型

α7 IV 的 `.clk` 文件封装了机身 ISP 色彩管线的关键可调模块：

- **`DevGma`（129 点色调曲线）**：控制全局反差、暗部抬升与高光滚降。
- **`DevLmx`（3×16×6 三光源色彩矩阵，Q10 定点）**：在不同色温/光源区间调整基色与色相。
- **`DevLut`（5×9×9 3D 色彩查找表）**：负责局部色相偏移、饱和度非线性塑造与胶片感分离。
- **关键机制（ST 基准叠加）**：机内实际运行时，`.clk` 中的相对矩阵参数与机身默认 `ST` 基准表（`DEVLMX_ST_STILL_3X16X6`）存在固定耦合关系，仿真与评估时必须通过 `relative_devlmx_16x6` 正确剥离基准，否则会出现矩阵双重叠加（详见第 5.3 节排障记录）。

### 4.2 富士官方 65³ F-Log2 离线转换链路（为什么不放在浏览器端）

1. **为什么从在线转换器撤下 F-Log2 入口**：
   - F-Log2 / F-Gamut 与普通 sRGB `.cube` 的输入定义完全不同，普通用户误传非标准 Log LUT 或色域不匹配的 `.cube` 时，浏览器端缺乏完整的色域校验与多阶段重采样，容易产出观感发灰或偏色的结果。
   - 因此决策为：**在线转换器专注做好标准 sRGB `.cube`、`.xmp`、`.dcp`、`.xml`、`.json`、`.bin` 的可靠互转**；富士官方 F-Log2 65³ LUT 由作者在离线工作区使用 `tools/clk/convert_flog2_cube.py` 精确转换、逐一校验色差后再上架到「作者转换」专区。
2. **为什么移除 `WDR-709` 与 `FLog2-709`**：
   - 富士官方压缩包内置 12 个 `.cube`，其中 `WDR-709`（宽动态技术还原）与 `FLog2-709`（标准 Rec.709 还原）属于技术还原 LUT 而非胶片模拟风格，在面向创意外观与视频调色的滤镜库中价值较低，故在 `AUTHOR_FLOG2_EXCLUDE` 中显式排除，保留 **10 款纯胶片模拟**。
3. **双路无损/高精度产出**：
   - **`.clk` 路径**：在线性 Rec.709 / sRGB 空间构造精确 D65 映射（`Linear sRGB -> F-Gamut -> F-Log2 -> 官方 65³ LUT -> Rec.709`），再拟合为 α7 IV 的 `DevGma + DevLmx + DevLut`（保留三光源矩阵与高光滚降）。
   - **`17³ S-Log3 .cube` 路径**：不经过 `.clk` 二次中转，而是直接构建 `S-Log3 / S-Gamut3.Cine -> Linear XYZ -> F-Gamut -> F-Log2 -> 官方 65³ LUT -> Rec.709`，在 17³ 网格上一步重采样，最大限度保留官方 65³ 色彩精度。

### 4.3 浏览器端纯本地双向转换（`converter.js` + `site/py/clk/`）

- **运行时**：按需加载 Pyodide `v0.26.4`（首次约 15 MB，浏览器自动缓存），动态拉取 `site/py/clk/` 下 8 个纯 Python 模块（`__init__.py`、`clk_icon.py`、`clk_format.py`、`rom_tables.py`、`camdev_sim.py`、`clk_fit.py`、`clk_convert.py`、`clk_profile_import.py`）。
- **正向转换（做成相机滤镜 `→ .clk`）**：
  - 支持 `.xmp`、`.dcp`、`.xml`、通用 sRGB `.cube`、Erlla / Hearts-Ace `.json`、R5CUST4 多槽位 `.bin`（多槽位自动拆解打包为 ZIP）。
  - 支持勾选顺带生成配套 `17³ S-Log3 .cube`，以及提供 `.dcp` 一键无损转 `.xml`。
- **反向导出（导出给后期 `.clk →`）**：
  - 拖入 `.clk` 或在滤镜库详情弹窗点击「导出为 DCP / XMP ↗」会自动切换至导出模式。
  - 支持多选导出：`.xmp`（33³）、`.dcp`、`.xml`、通用 33³ sRGB `.cube`、机内 17³ S-Log3 `.cube`，并自动回显 ΔE00 评估与本地照片滑块试看。

### 4.4 F-Log2 转换版 vs 社区实拍训练版（Hearts-Ace / Erlla）的差异定位

- **F-Log2 作者转换版**：上游为富士原厂连续数学 65³ LUT，过渡极顺滑、无实拍噪点/过拟合断层，且拍照 `.clk` 与视频 17³ `.cube` 高度同源；风格偏富士电影视频直出（高光更柔、反差克制）。
- **社区实拍训练版（Hearts-Ace / Erlla）**：基于相机实拍或 RFCEX RAW 目标拟合，在复杂人造光源（窄光谱 LED / 钨丝灯）下对索尼/富士 CMOS 同色异谱差异有一定补偿，照片直出味更接近 X/GFX 拍照模式。
- 网站同时保留二者并通过子分页清晰标注来源，便于用户按拍摄题材（视频+拍照统一 vs 纯拍照直出味）自由挑选。

---

## 5. 色彩准确度校验体系与关键排障记录

### 5.1 三层校验体系

1. **数学与全色域仿真层（离线脚本）**：使用 `tools/clk/verify_color_accuracy.py` 在 21³ 全色域网格（9,261 色）、18% 中灰（`0.18` 线性）、6 大摄影分区（暗部/中间调/高光/近中性灰/肤色/高饱和色）、24 色 ColorChecker 与实拍参考图上计算 CIEDE2000 ΔE00。
2. **后期软件交叉验证层（DaVinci Resolve）**：用 `S-Log3 / S-Gamut3.Cine` 素材做双节点划像对比——节点 A 走 `CST (S-Log3 -> F-Log2) + 官方 65³ LUT`，节点 B 直接挂 `17³ S-Log3 .cube`，配合矢量示波器与波形图核查肤色线与暗部黑位。
3. **真机实拍层（α7 IV）**：将 `.clk` 与 17³ `.cube` 拷入 SD 卡，在日光与人造光下同场景实拍对比，确认机内高亮滚降与肤色观感。

### 5.2 10 款作者转换富士 F-Log2 滤镜实测精度基线

以下数据由 `tools/clk/verify_color_accuracy.py` 对全部 10 款滤镜实测得出（对比富士官方 65³ F-Log2 LUT，越低越准）：

| 滤镜 | `.clk` 21³ 网格（均值 / P95） | `.clk` 18% 中灰 | `.clk` 24 色卡 / 实拍图 | `17³ .cube` 21³ 网格（均值 / P95） | `17³ .cube` 实拍图 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **ACROS** | `0.64` / `1.96` | `0.23` | `0.78` / `0.27` | `0.50` / `2.44` | `0.11` |
| **CLASSIC-CHROME** | `0.71` / `1.66` | `0.79` | `0.75` / `0.33` | `1.05` / `3.94` | `0.49` |
| **ETERNA** | `0.77` / `1.83` | `0.75` | `0.75` / `0.43` | `0.91` / `3.96` | `0.39` |
| **PRO-Neg.Std** | `0.81` / `1.89` | `0.69` | `0.85` / `0.31` | `0.97` / `4.34` | `0.32` |
| **CLASSIC-Neg.** | `0.84` / `2.00` | `0.22` | `0.92` / `0.71` | `1.34` / `4.95` | `0.84` |
| **ETERNA-BB** | `0.87` / `1.90` | `0.19` | `0.80` / `0.61` | `1.05` / `3.83` | `0.55` |
| **PROVIA** | `0.98` / `2.23` | `0.80` | `1.17` / `0.49` | `1.20` / `4.30` | `0.73` |
| **ASTIA** | `1.03` / `2.29` | `0.42` | `1.32` / `0.54` | `1.21` / `4.20` | `0.66` |
| **REALA-ACE** | `1.07` / `2.32` | `0.82` | `0.97` / `0.68` | `1.34` / `3.12` | `0.81` |
| **Velvia** | `1.22` / `2.67` | `0.45` | `1.46` / `0.76` | `1.52` / `3.84` | `1.12` |

### 5.3 关键历史排障记录：`st_base=False` 导致 ΔE00 虚高

- **现象**：早期 `convert_flog2_cube.py` 报告的富士 F-Log2 转换 ΔE00 高达 `3.8–4.4`，明显异常。
- **根因**：`evaluate_fit(..., st_base=False)` 评估路径中重复叠加了一次 `DEVLMX_ST_STILL_3X16X6` 基准矩阵，导致评估输出与真实机内链路错位；实际生成的 `.clk` 二进制本身精度良好。
- **修复**：修正 `convert_flog2_cube.py` 与 `verify_color_accuracy.py` 的基准剥离逻辑，并重建 `manifest.json` 刷新真实 ΔE00 / P95（修正后降至 `0.64–1.22`）。

---

## 6. 常用构建、校验与本地预览命令

在主工作区根目录 `D:\CodeBuddy\A7IV_CMOS_REV` 执行：

```powershell
# 1. 重建全站滤镜目录（同步 py/clk、转换全部 208 款滤镜、渲染 WebP 预览与 manifest.json）
python -B a7iv-video-extensions\site\scripts\build_catalog.py

# 2. 替换全站对比参考样张后重建
python -B a7iv-video-extensions\site\scripts\build_catalog.py --ref-photo path\to\your_st_photo.jpg

# 3. 校验单款滤镜的色彩准确度（输出 PNG 对比热力图 + JSON 分区报告）
python -B tools\clk\verify_color_accuracy.py `
  --ref-lut "tmp/F-Log2.zip:F-Log2/FLog2_to_CLASSIC-Neg._65grid_V.1.00.cube" `
  --clk a7iv-video-extensions\site\downloads\clk\author\fuji\fuji_classic-neg.clk `
  --cube17 a7iv-video-extensions\site\downloads\cube\author\fuji\slog3_sg3c_to_classic-neg_17.cube `
  --photo a7iv-video-extensions\site\assets\reference_st.jpg

# 4. 前端脚本语法校验
node --check a7iv-video-extensions\site\app.js
node --check a7iv-video-extensions\site\converter.js

# 5. 启动本地静态服务器预览
python -m http.server 8080 -d a7iv-video-extensions\site
```

---

## 7. Antigravity 本地复核与后续迭代清单

在本地用 Antigravity 复核调整时，建议优先检查以下条目：

1. **视觉与交互走查**：
   - 本地启动 `http.server` 逐一测试「全部滤镜 / 作者转换 / 第三方社区」及第三方社区下的「全部社区仓库 / Hearts-Ace / Erlla」子分页切换。
   - 核查浅色 / 纯黑 OLED / 跟随系统三种主题下，子分页栏（`.sub-group-bar`）、徽章对比度与弹窗滑块在桌面端与移动端的排版表现。
   - 核查「创意外观+」与「视频 LUT」两个页面筛选后的批量 `.zip` 打包路径与文件数量是否与筛选结果严格一致。
2. **格式转换器回归测试**：
   - 在浏览器端实测正向导入（`.xmp` / `.dcp` / `.xml` / sRGB `.cube` / Erlla `.json` / R5CUST4 `.bin`）与反向导出（`.clk → .xmp/.dcp/.xml/.cube`），确认 Pyodide 加载、日志提示、24 色卡与本地照片滑块预览均正常。
   - 核对“支持的格式与用途说明”卡片文案是否与实际能力完全一致（确认不含已撤回的 F-Log2 在线入口）。
3. **数据与仓库卫生**：
   - 确认 `tmp/` 目录下的原始 `F-Log2.zip` 与 `tmp/color_verify/` 校验报告保持在 `a7iv-video-extensions/` 仓库外部，不误提交至 GitHub。
   - 若后续向「作者转换」新增其他品牌或自调滤镜，在 `build_catalog.py` 的 `BRAND_META` 中新增分类并添加对应构建函数即可自动接入现有分页与统计体系。
4. **可扩展方向（按需评估）**：
   - 社区滤镜去重或“同款多版本横评”（如把作者版、Erlla 版、Hearts-Ace 版的 `CLASSIC CHROME` 并排展示）。
   - 为 `manifest.json` 增加更多实拍样张（如人像肤色 / 夜景人造光 / 风景）的多场景切换。
   - 接入 `docs/color-lab-design.md` 的链接到主 `README.md`（若希望对外公开展示站点设计文档）。
