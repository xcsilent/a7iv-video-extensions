# A7 IV Color & AF Lab（在线滤镜库、格式转换与自定义对焦模型）

> **在线访问**：**[https://xcsilent.github.io/a7iv-video-extensions/](https://xcsilent.github.io/a7iv-video-extensions/)**（GitHub Pages 静态托管，格式转换全程在浏览器本地运行）

面向 **Sony α7 IV (ILCE-7M4)** 的纯静态在线滤镜库、浏览器本地格式转换工具与自定义对焦模型展示站。

> **设计文档与架构思路**：完整架构、色彩管线、分组逻辑、实测精度基线与复核清单见 [docs/color-lab-design.md](../docs/color-lab-design.md)。

## 包含模块

1. **创意外观+ (`.clk`)**：拷贝至 **SD 卡 `/PRIVATE/SONY/PRO/CLK/`** 或 **CFA 卡（CFexpress Type A）`/SONY/PRO/CLK/`**（插件双卡槽均自动扫描这两条路径）即可在相机内直接调用拍照/视频直出，分为两大专区：
   - **作者转换**：由本项目作者亲自转换并校验色差的滤镜（目前已收录 10 款「富士数码 · 官方 F-Log2」胶片模拟，后续持续扩展）。
   - **第三方社区**：按仓库作者提供子分页切换，收录 **Hearts-Ace (`#m4`)**（166 款）与 **Erlla (M4 Color Lab)**（32 款）开源社区滤镜，涵盖富士、理光、柯达、徕卡、佳能、尼康等品牌。
2. **视频 LUT (`.cube`)**：与每款 `.clk` 一一对应的 17×17×17 索尼原生规格视频 `.cube`（输入 `S-Log3 / S-Gamut3.Cine`，输出 `Rec.709`，拷贝至 **SD 卡 `/PRIVATE/SONY/PRO/LUT/`** 或 **CFA 卡 `/SONY/PRO/LUT/`**），支持机内 Log 拍摄监看与 `PPLUT1–4` 直出，也适用于达芬奇 / Premiere / FCPX。
3. **纯本地双向格式转换（`.clk ⇄ 后期预设`）**：基于 Pyodide (WebAssembly + NumPy + Pillow) 在浏览器本地运行，文件不上传服务器：
   - **做成相机滤镜（`→ .clk`）**：支持 Lightroom / ACR `.xmp`、Adobe `.dcp`、dcpTool `.xml`、通用 sRGB `.cube`、Erlla / Hearts-Ace `.json` 以及 R5CUST4 多槽位 `.bin`。
   - **导出给后期软件（`.clk →`）**：支持一键导出 `.xmp`（33³）、`.dcp`、`.xml`、33³ sRGB `.cube` 与 17³ S-Log3 `.cube`，并支持上传本地照片实时拖动滑块试看效果。
4. **自定义对焦识别模型库（`.afm` / `AFM1 v1`）**：展示 `AED2`（四文件双字典）与 `BED`（双文件轻量）双宿主共存的自定义对焦识别模型及机内 Fn 融合菜单交互预览，覆盖汽车/火车、飞机等方向；拷入 **SD 卡 `/PRIVATE/SONY/PRO/AF/`** 或 **CFA 卡 `/SONY/PRO/AF/`** 导入机身持久库（上限 16 套）即可融入原厂「脸/眼摄体检测」列表。

## 本地重建与更换参考样张

在主工作区根目录执行：

```bash
python -B a7iv-video-extensions/site/scripts/build_catalog.py
```

如需将全站对比样张替换为自己的 α7 IV **ST（标准）** 直出照片，覆盖 `a7iv-video-extensions/site/assets/reference_st.jpg` 后重新执行上述命令，或直接指定路径：

```bash
python -B a7iv-video-extensions/site/scripts/build_catalog.py --ref-photo path/to/your_st_photo.jpg
```

本地预览：

```bash
python -m http.server 8080 -d a7iv-video-extensions/site
```

随后在浏览器打开 `http://localhost:8080/`。

## 上游色彩来源与致谢

> **说明**：本项目的 `.clk` 插件与转换器与 Hearts-Ace、Erlla 仓库采用不同的架构与实现，转换器结合公开仓库的色彩配方格式提供兼容转换。感谢两位作者公开分享色彩格式资料与社区滤镜。

- **作者转换**：富士官方 GFX ETERNA 55 F-Log2 65³ LUT（经 `tools/clk/convert_flog2_cube.py` 精确转换至索尼 α7 IV `.clk` 与 `S-Log3 / S-Gamut3.Cine` 17³ `.cube`）
- **第三方社区 · Hearts-Ace (`#m4`)**：[`Hearts-Ace/sony-a7r5-custom-firmware`](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware) · [在线库](https://hearts-ace.github.io/sony-a7r5-custom-firmware/#m4)
- **第三方社区 · Erlla (M4 Color Lab)**：[`Erlla/sony-a7m4-custom-firmware`](https://github.com/Erlla/sony-a7m4-custom-firmware) · [在线库](https://erlla.github.io/sony-a7m4-custom-firmware/)
