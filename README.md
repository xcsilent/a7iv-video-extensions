# A7 IV Video Extensions

## 免责声明

> [!WARNING]
> **禁止在工作机上刷入本固件。** 凡承担商业拍摄、客户交付、直播或其他不可中断任务的机身，请勿安装。仅在能够接受永久损坏的备用测试机上考虑使用。
>
> 本项目提供第三方实验性固件补丁。刷写可能导致循环重启、永久无法开机（变砖），已有备份也无法保证救回。即使安装成功，相机仍可能在使用中死机、录像中断、生成损坏文件或丢失素材。
>
> **开发者免责声明。** 本项目为非营利的独立研究项目，补丁、工具和文档均按现状提供。开发者不保证稳定性、拍摄可靠性或恢复成功。请自行权衡是否使用。在适用法律允许的范围内，刷写和使用所致的设备损坏、维修费用、素材丢失、误工及其他后果由使用者自行承担，开发者不承担相应责任。使用者依法享有的权利仍受保护。

### 如果考虑刷入相机

**先确认这台机身能怎样恢复。** 只在自己的相机或经所有者明确同意的设备上操作。把重要素材另存一份，保存本机的恢复备份和必要设置，并确认在机身无法正常启动时，仍能使用与这台机器匹配的恢复流程。其他机身的备份可能带有不同的校准数据。如果手头只有三个重建文件，请停在离线核验这一步。

**写入中断可能留下无法启动的机身。** 两份 AP 库与 CP 固件需要配套。混用版本可能造成取景异常、录制中断或循环重启。开发版 CP 的更新还涉及 NOR 与 eMMC 两处存储，中途失电可能使两处内容不一致，严重时需要送修。写入期间保持供电稳定。进度停滞或连接中断时，先保留屏幕提示和错误信息，避免反复尝试写入或贸然拔电、拔卡。[Sony 官方 6.02 更新注意事项](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)

**首次测试。** 使用备用存储卡，在预定的格式、帧率和代理设置下录一段短片。依次检查取景、停录、机内回放、电脑解码和重新开机。通过短片测试后，机身仍应仅作实验用途。

### 项目与第三方服务

A7 IV Video Extensions 是独立的社区研究项目。Sony、α 和 XAVC 等名称用于说明适配设备和录制格式。请从 Sony 官方渠道核实原厂更新、维修和保修条件。

如果有人以项目名义提供收费代刷、远程恢复或保修承诺，请在付款或交付设备前向维护者核实其身份与授权。本仓库公开补丁和文档，并不代表项目为第三方服务提供担保。

## 项目简介

面向 Sony α7 IV (ILCE-7M4) 的视频功能扩展补丁，涵盖 XAVC 录制、3:2 Open Gate 和自定义 3D-LUT。

仓库提供三份 JSON 差分和一个离线重建脚本，用官方 **6.02** 原件生成 `appFw.so`、`libmpr.so` 两份应用处理器 (AP) 库和 `CPAPP-B.BIN` 相机处理器 (CP) 固件。上机时需另行为 CP 制作适配的 SD 更新包，并按部署方案安装两份配套 AP 库。

## 首次使用

1. 想确认适合哪种拍摄需求，先看[功能对照](#功能)和[版本说明](CHANGELOG.md)。
2. 想重建或核验补丁，在电脑上完成[组件生成](#在电脑上生成组件)，核对三个输出哈希即可结束，全程无需连接相机。
3. 准备在备用测试机上安装时，再阅读[部署流程](#在备用测试机上部署)，由智能体协助核实硬件条件与风险，并依次指导完成分区备份、固件构建、校验器 patch 与刷入。

## 功能

| 功能 | 拍摄时的变化 | 说明与补丁位置 |
| --- | --- | --- |
| 扩展格式菜单 | 电影模式增加三个档位，可在原厂文件格式菜单切回 | [选择、切换与开机恢复](features/extended-format.md) |
| XAVC HS 4K Full | 以 HEVC 录制 3840×2160，提供 50p / 59.94p 档位 | [4K 录制与验证范围](features/4k-full.md) |
| XAVC HS 3.5K OG | 以 3:2 录制 3456×2304，支持机内回放、3:2 取景和全高焦点图 | [Open Gate 录制、显示与回放](features/open-gate.md) |
| XAVC S 3.5K HD | 从 3.5K 路径缩放生成 1920×1080 H.264 文件，支持机内回放 | [HD 录制](features/3k5-hd.md) |
| 扩展格式坏点校正 | 三档均使用本机校准数据校正固定亮点 | [左右窗口的坏点映射](features/bad-pixels.md) |
| 自定义 3D-LUT | 导入用户 .cube，支持 Log 监看、文件内嵌和 PPLUT 烘焙直出 | [LUT 导入、监看与录制](features/custom-lut.md) |

## 在电脑上生成组件

准备 Python 3。已有三个官方原件的读者可直接对照下表。手头只有更新包时，按以下顺序准备输入：

1. 从 Sony 支持页将 ILCE-7M4 **Ver. 6.02** 的 `BODYDATA.DAT` 保存到电脑。官方标注大小为 757,480,856 字节。[Sony 官方下载页](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)
2. 参照 Erlla 固定版本说明中的 `decode` 和 `extract-target` 两条离线命令。前者解出明文镜像，后者从中导出 `appFw.so` 和 `CPAPP-B.BIN`。这一步只需使用文档中的提取部分。[Erlla 6.02 原件提取说明](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/methods/03-fl2-fl3/README.md)
3. 第三个原件 `libmpr.so` 需单独提取。从同一明文镜像取出 `0700_part_image/dev/nflasha15`，用支持 ext 文件系统的工具以只读方式打开该分区，导出 `lib/libmpr.so`。将三个原件放入同一文件夹，或保留下表的目录结构，再核对各自的 SHA-256。

| 官方提取路径 | 输入 SHA-256 |
| --- | --- |
| `nflasha15/lib/appFw.so` | `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2` |
| `nflasha15/lib/libmpr.so` | `1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532` |
| `nflasha8/CPAPP-B.BIN` | `7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b` |

在仓库根目录运行，将 `official-6.02` 换成自己的输入目录。`--out` 指定一个新的目录名。

```sh
python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
```

脚本校验每个原件，按文件偏移应用差分，再校验三个成品。全部通过后，输出目录中会出现下表的同名文件。遇到哈希错误时，按报错的文件名核对机型、版本和提取文件。

| 组件差分 | 输出 SHA-256 |
| --- | --- |
| [appFw.so.json](patch/appFw.so.json) | `7c7a85ba94e6a59ffd7f72c09dcab0bff8b1625a525e21040e78cb0dabb5e6cc` |
| [libmpr.so.json](patch/libmpr.so.json) | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` |
| [CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `10bdecdd989b7ff0aa0f8f43c538ac2b23d73668f9742257814fe25e94c63476` |

请配套使用同一提交中的三个组件。功能变化、实测范围及已知限制见[版本说明](CHANGELOG.md)。

## 在备用测试机上部署

用 **Codex、WorkBuddy 或 Antigravity** 打开本仓库，将下面这段话发给智能体。用户负责确认机身身份、接受风险条件并执行机身操作。

> 请先读完 README.md 和 AGENTS.md，再阅读 Erlla 固定版本的备份、固件构建与校验器 patch 文档。先向我说明风险、确认这是备用测试机，并询问我是否具备 Multi 刷机硬件（若无硬件，说明风险并征得我同意后再继续）。按本页的 SHA-256 核对原件和重建结果，先让我选择公版证书或私有签名证书，再指导我完成分区备份、固件构建、校验器 patch、验包与刷入。执行任何设备写入前，先列出将修改的组件，等我确认。

1. **备份在制包之前。** 强烈推荐自备可用的 Fastboot 主机工具、Multi 接口刷机线、RP2040-Zero 启动桥及原厂电池，按维护流程备份本机完整 eMMC、boot0、boot1、分区表和独立 CP NOR 并逐项校验离线副本。若没有 Multi 刷机硬件，可在智能体告知风险并经用户明确同意后，参照 Erlla 仓库文档先完成无硬件条件下可执行的分区备份与校验。[本仓库 Agent 使用说明](AGENTS.md)
2. **生成并验证 DAT。** 由智能体参照 Erlla 固定版本的固件构建文档，先确认打包器支持本机布局及本次 CP 更新方式，再用已校验的组件指导生成适用的 `BODYDATA.DAT`。独立验签，重新提取 CP 并比对目标哈希，同时核对两份 AP 库的配套部署方式。请勿把 BIN 或 SO 改名为 DAT。[Erlla 固定版本](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920)
3. **选择签名证书并完成校验器 patch。** 自签 DAT 要求机身更新器信任与包签名对应的公钥。由智能体参照 Erlla 仓库文档，先向用户说明**公版证书**与**私有签名证书**的差异并由用户选定，再将机身固件校验器 patch 作为单独步骤，在备份已核实并经用户确认后指导完成。升级前再次比对最终 DAT 的 SHA-256、机身身份及签名配置。上游公开测试密钥可由任何人使用，验签通过本身无法确认发布者身份。
4. **刷入与复查。** 在完成前述确认后，由智能体按经核实的本机方案分步指导安装 CP 更新包和配套 AP 双库。写入中保持供电稳定，异常时保留错误信息，停止后续写入。更新完成并按方案冷启动后，用备用卡检查取景、录制、停录、回放及电脑解码。

## 如何对照补丁位置

JSON 的每一项记录一段连续变化的字节。`offset` 是相对对应原文件开头的十六进制偏移，`hex` 是从该位置起写入的新字节，`feature` 标出用途。三档录制共用菜单、图像管线和尺寸选择，所以 `recording-profiles` 同时服务多个档位。`shared-runtime` 包括新增代码所需的文件段和 CP 启动装载。其余标签为 `open-gate`、`bad-pixels` 和 `lut`。本次新增且尚未单独归类的差分标记为 `unclassified`。这些标签供查阅，重建时应用完整差分。

功能页使用 **VA** 表示补丁指令或数据项的起始地址。CP 镜像中的入口按 `文件偏移 = VA - 0x108000` 换算。两份 AP 库按各自 ELF 的 `PT_LOAD` 换算，代码与数据可以有不同的偏移。指令中只有部分字节变化时，JSON 的偏移会落在指令内部。Open Gate 页另标出 AV 编解码模块运行时修改的位置。

## 录制规格参数

下图按传感器有效行数和行时计算各录制模式的理论读出时间。以 59.94p 为例，原生 S35 4K 约为 12.99 ms，本项目的 4K Full、3.5K OG 和 3.5K HD 均约为 11.55 ms。这些数值尚未经独立实测。图中下半部分列出的 4K / 5.7K Open Gate 数据来自 ArcaneLantern 项目，供对照。

![Sony α7 IV 原生与扩展录制模式的理论读出时间对照表](./a7iv-recording-mode-readout-times.jpg)

## 鸣谢

感谢以下项目的作者与贡献者公开研究成果，为本项目提供参考。

| 项目 | 参考内容 |
| --- | --- |
| [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) | 使用了 A7M4 Fastboot Toolkit 贡献者开发的固件解包、FAT 文件处理和开发版更新包封装工具，并参考了官方 6.02 组件的校验资料。[上游许可](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/LICENSE) |
| [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820) | 参考 α7 IV 的 23.98p / 25p Open Gate 实验，核对非标准画幅的缓冲与封装，并借鉴运行时补丁的检查与回退方法。[上游许可](https://github.com/ArcaneLantern/a7iv-open-gate-test/blob/2f2a02190808797a01b31a27d5eb17cfea3d4820/LICENSE) |
| [YuuLuo/a7c2-camera-tools](https://github.com/YuuLuo/a7c2-camera-tools) | 免 Fastboot 安装方案的研究与实现思路。 |
| [DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE) | 串行启动、RP2040 桥、Fastboot payload 与 eMMC 访问。 |
| [DavidBuchanan314/fwtool.py](https://github.com/DavidBuchanan314/fwtool.py) 与 [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) | 固件容器格式与解包方法。 |
| [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) | 索尼相机协议与固件研究。 |
| [q19032/Sony-firmware-unpacker](https://github.com/q19032/Sony-firmware-unpacker) | 固件解密与密钥推导研究。 |
| [DavidBuchanan314/Sony-ILCE-7M4-Linux](https://github.com/DavidBuchanan314/Sony-ILCE-7M4-Linux) | 平台 Linux 参考源码。 |
| [Sony ILCE-7M4 开源代码与 Linux 内核贡献者](https://oss.sony.net/Products/Linux/DI/ILCE-7M4_Ver600.html) | 查阅 Sony 发布的 ILCE-7M4 Ver.6.00 内核源码，参考处理器通信、DMA 与内存映射。 |
