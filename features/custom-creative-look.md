# 创意外观+（Custom Creative Look `.clk` v1）

简体中文 | [English](en/custom-creative-look.md) | [返回首页](../README.md)

> [!NOTE]
> **同步状态**：本功能及单体插件 `libclk.so`（`v1`）已完成真机照片/视频全场景验证，并同步至 `patch/plugins/` 与 [src/clk/](../src/clk/)。

**创意外观+（`.clk` v1）** 为 ILCE-7M4 带来**照片与视频通用**的机内自定义色彩风格体系：可将最多 **47 套** `.clk` 风格直接融入原厂「创意外观」列表（同步出现在主菜单、Main1 瓷贴、Fn 菜单与自定义键，图标 `U+E662`），并保留原厂 8 项微调滑块与拔卡/断电自动记忆。

## 快速获取与导入步骤

1. **获取或制作 `.clk` 文件**：
   - 前往在线滤镜库 **[A7 IV Color & AF Lab ↗](https://xcsilent.github.io/a7iv-video-extensions/)** 直接下载 **208 套**现成 `.clk`（含 10 套官方富士 F-Log2 胶片模拟、166 套 Hearts-Ace `#m4`、32 套 Erlla）及 1:1 配套视频 `.cube` LUT；
   - 或在网页内置转换器中本地离线将 `.xmp / .dcp / .xml / .cube / .json / .bin` 转换为 `.clk` 并用本地样张实时对比预览。
2. **拷入存储卡**（建议使用 ASCII 英文/数字文件名，双卡槽均自动扫描）：
   - **SD 卡**：`/PRIVATE/SONY/PRO/CLK/`
   - **CFA 卡（CFexpress Type A）**：`/SONY/PRO/CLK/`
3. **机内导入与切换**：
   - 在「曝光/颜色 → 颜色/色调 → 管理创意外观」中选择卡槽 1 或卡槽 2 执行单选导入、全部导入或一键同步；
   - 导入完成后直接进入原厂「创意外观」列表（或 Fn 菜单 / Main1 瓷贴）即可像原厂 `ST / FL / IN` 一样即时预览并直出 JPG 与视频。

## 使用说明与注意事项

- **持久保存**：导入后的 `.clk` 持久保存在机身 `/cert/clk/`，拔卡或更换电池冷重启后自动恢复当前生效外观。
- **与 Log / Picture Profile 自动隔离**：当开启 Picture Profile 或 Log 拍摄（含 Cine EI / 自定义 3D-LUT）时，CP 色彩管线自动旁路 `.clk`，确保 Log 录制不受干扰。
- **无损保护原厂槽位**：自定义 `.clk` 借用 `ST` 槽承载原厂 8 项微调参数，切回原厂 `ST` 时自动无损还原原参数；原厂 `FL2 / FL3` 全程不触碰。

## 深入技术原理

关于 `2,560 B` `CLK1` 容器、`1,312 B` `CLKI` 图标块、`'CLK1'` 分片 UIPC 传输与 CP 4 级色彩管线，请参阅：[创意外观+（`.clk` v1）跨核色彩管线、容器格式与离线拟合架构](../docs/technical/custom-creative-look-pipeline.md)。
