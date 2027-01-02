# Agent 使用说明：基于官方 6.02 本地构建与一步刷入

简体中文 | [English](AGENTS_EN.md)

本仓库面向 **Sony ILCE-7M4（基于官方 6.02）** 发布公开视频扩展补丁与主分支源码。**本仓库不分发任何预构建 `BODYDATA.DAT` 固件包**；用户须自备 Sony 官方 Ver. 6.02 原件，经 `patch/apply.py`（或 `src/` 交叉编译）在本地离线重建三份核心组件，再按本规程封装为基于官方 6.02 的完整 SD 刷机包（一步刷入 CP 与两份 AP 库；默认不含 SSH，用户亦可按需选择加入开放 SSH 功能）。

当用户要求通过智能体协助上机部署（分区备份、离线组件重建、本地封装全量 SD 包、校验器 patch 与上机刷入）时，Agent 须严格按以下顺序推进，并记录每一步的实际命令与哈希结果。

---

## 一、先说明风险，确认硬件条件与用户意愿

1. **明确风险告知**：主动告知用户——写入错误、中途断电或包版本/信任状态异常可能导致循环重启、拍摄中断、校准数据丢失或机身永久无法开机；即使拥有备份也无法保证 100% 救回。确认目标机身是**备用测试机**，而非工作机。
2. **先读本仓库工具箱与上游固定版本文档**：在给出任何实操指令前，Agent 须先阅读本仓库 [Android USB-C OTG 工具箱说明](tools/a7iv_android_tool/README.md) 以及 Erlla 固定提交（`79c3663b1ac4fda98047c2c4f5769b9d60d25920`）中的 README、环境配置、接线、分区备份、全量固件打包及校验器 patch（含公版证书与私有签名证书方案）文档，并核对本地参考工具提交号一致。[参考版本](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) · [环境](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/docs/setup.md) · [接线](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/docs/wiring.md)
3. **询问硬件条件与机身端工具选择**：核实用户具备满电原厂电池与离线备份空间，并确认其机身端准备路径：
   - **有 Multi 硬件（完整硬件级救砖备份，强烈推荐）**：具备 Multi 刷机线 + RP2040-Zero 启动桥与 Fastboot 环境时，优先核实恢复环境并完成完整硬件级备份（后续校验器与版本号调整亦可用 Android USB 工具箱完成）。
   - **无 Multi 硬件（须获用户明确确认后放行）**：不得直接拒绝，但须明确告知缺少硬件救砖条件时的永久变砖与送修风险，**先询问用户是否接受在无 Multi 硬件条件下继续**。获同意后，机身端分区备份、校验器/公钥刷入与版本号修改**优先推荐使用本仓库内置的 [Android USB-C OTG 工具箱](tools/a7iv_android_tool/README.md)**（免手机 Root、免相机进 Fastboot）；若无安卓手机，再改用电脑端 Erlla 流程。
4. **授权边界**：任何设备连接与写入均须获得用户当次授权，并记录当次机身型号与标识；机身按键、插拔卡与电池操作一律由用户手动完成。

---

## 二、先完成本机分区备份与离线双份校验

1. 按用户确认的硬件与工具路径完成本机备份：
   - **有 Multi 硬件**：参照 Erlla 固定版本文档备份完整 eMMC 分区、`boot0`、`boot1`、分区表以及同一机身的完整物理 CP NOR。
   - **无 Multi 硬件（已获用户确认接受风险）**：优先使用 **Android USB-C OTG 工具箱**将 `cnflasha1`、`nflasha2`、`nflasha15` 等关键分区高速备份至相机 SD 卡 `A7IV_BACKUP/`（自动生成 `.sha256`）并转存离线副本（或参照 Erlla 电脑端文档完成可用分区备份），同时向用户明确列出未覆盖区域（如物理 CP NOR、`boot0`、`boot1`）及其恢复边界。
2. 对照实际分区表核对备份分区名称、数量与长度，生成备份清单（记录机身标识、时间、字节数与 SHA-256）。将备份复制到另一份离线存储，在副本上重新计算 SHA-256 逐项核对。机身标识与备份仅保留在用户本地。
3. 将覆盖范围、校验结果与当前救砖条件明确告知用户。来源机身不明、哈希不符或未完成对应路径下的可用备份时，立即暂停后续步骤；无 Multi 硬件路径下不再因缺少物理 NOR 强制阻断，但须再次确认用户知晓恢复边界并同意继续。

---

## 三、基于官方 6.02 本地离线重建并封装全量 SD 包

1. **选定本地打包版本变体**：向用户说明打包包头版本号选择：
   - **常规版（`6.04`）**：升级后机身显示 `6.04`；
   - **回官方版（固定 `6.01`）**：功能组件完全相同，因版本号低于官方 `6.02` 且恢复原厂更新校验器，后续可直接经相机菜单安装未修改的 Sony 官方 `6.02` 退回原厂（需机身仍能进入更新菜单）。
2. **主动提醒并确认是否选择加入「开放 SSH」功能（默认关闭）**：
   - 在封装全量包之前，Agent **必须主动向用户说明并询问**是否选择在本地全量包中加入开放 SSH 功能：
     - **加入开放 SSH 后的能力**：机身开机连接局域网/USB 网卡后，可直接运行本仓库提供的 [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) **一键修改固件签名校验器公钥（`/dev/nflasha1`）与机身显示版本号（`/setting/updater/dat4`）**（含一键切换签名公钥、解锁更新校验器、调整版本号或恢复官方 `initrd.img`），后续升级自定义包或退回 Sony 官方 `6.02` 无需再次拆机接线或进入 Fastboot。
     - **安全提醒与前提**：开放 SSH 会暴露机身 root 维护入口，**仅建议在备用测试机开启**；须由用户自行设置独立强密码或 SSH 公钥认证，且勿在不可信网络中启用。**回官方版（`6.01`）不建议叠加开放 SSH**。
   - 仅在用户明确回复“加入开放 SSH”后，方使用本仓库内置的 [tools/build_optional_ssh.py](tools/build_optional_ssh.py) 与 [patch/optional-ssh/](patch/optional-ssh/)（严禁自行搜索或手写未验证的外部 SSH 方案）在本地生成并注入 SSH 组件；若用户未明确同意，默认保持**无 SSH 纯净版**。
3. **核对官方 6.02 提取原件**：从用户自备的官方 Ver. 6.02 提取目录核对三个输入原件的 SHA-256（须与 `README.md` 和 `patch/*.json` 的 `source_sha256` 完整一致）。任一不符即停止。
4. **离线重建三份核心组件**：在仓库根目录执行（`--out` 须为不存在的新目录），并核对全部输出 SHA-256 与 `README.md` 和 `patch/*.json` 的 `target_sha256` 逐字节一致：
   ```sh
   python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
   ```
   （高级用户亦可按 [src/README.md](src/README.md) 使用交叉编译器从 `src/` 源码自行构建 `CPAPP-B.BIN`、`appFw.so` 与 `libmpr.so`。）
5. **本地封装全量 `BODYDATA.DAT`（含 `nflasha15` LUT 软链强制注入与校验）**：参照 Erlla 固定版本仓库的全量固件构建说明，以官方 6.02 明文镜像为底包：
   - 替换 `dev/nflasha8` 内的 `CPAPP-B.BIN`，以及 `dev/nflasha15` 内的 `lib/appFw.so` 与 `lib/libmpr.so`（保持为普通文件）；
   - **推荐一并注入全部 4 份原生开源插件与 2 份 UASP 内核模块（`liba7iv_loader.so` + `librawrec.so` + `libclk.so` + `libaf.so` + `uas.ko` + `usb-storage.ko`）**：全部组件均为 100% 原创/GPLv2 开源代码（不含任何 Sony 专有二进制），已直接内置于 [patch/plugins/](patch/plugins/)，运行 `python patch/apply.py` 会自动校验 SHA-256 并一并输出至 `--out` 目录（亦可分别按 `src/{plugin_loader,raw_rec,clk,af_plugin}/` 本地交叉编译）。封装时将四份 `.so` 与 `appFw.so` 同目录放入 `dev/nflasha15/lib/`（即相机只读 `/usr/lib/`，**切勿放 `/log`**），将两份 `.ko`（`uas.ko` 与 `usb-storage.ko`，权限 `0644`）放入 `dev/nflasha15/kmod/`（即 `/usr/kmod/`，用于免手动加载开启 32-stream UASP 外置 SSD 满速 `RAW Rec`），无 SSH 机身刷完完整 SD 包即可开箱使用 `RAW Rec`（UASP + SRAW v3.1）、创意外观+（`.clk`）与自定义对焦模型（`.afm`）；若按需省略其中业务插件，不影响正常开机、7 档扩展格式、Cine EI 与自定义 3D-LUT；
   - **可选开放 SSH 注入与校验（仅当用户明确选择加入时执行）**：使用本仓库内置脚本与 `patch/optional-ssh/{bootin.elf.json,libnss_ssh.so.2.json}` 完成本地生成、注入与 `e2fsck -fn` + 5 文件 SHA-256 全量回读校验（由用户交互输入密码，绝不硬编码凭据）：
     ```sh
     python tools/build_optional_ssh.py prepare --base "official-6.02" --out "xavc-optional-ssh"
     python tools/build_optional_ssh.py inject --nflasha15 "<path/to/nflasha15>" --ssh-dir "xavc-optional-ssh"
     ```
   - **强制写入并校验 `dev/nflasha15` 的 LUT 符号链接**：本版 `appFw.so` 采用 `cert-link` 方案（原厂 `/usr/data/lut` 字符串保持不动以守护共享 `AAA` 图层 ID），必须在 `dev/nflasha15`（ext2）内创建符号链接 **`data/lut -> /cert/lut`**（例如在 Linux/WSL 中执行 `debugfs -w -R "symlink data/lut /cert/lut" <nflasha15>`，若已存在旧节点须先清理再重建），随后运行 `e2fsck -fn <nflasha15>` 与 `debugfs -R "stat data/lut" <nflasha15>`，确认文件系统无错、节点类型为 `symlink` 且目标精确为 `/cert/lut`。**严禁修改、打包或覆盖 `dev/nflasha12`（`/cert` 单机校准分区）**，`appFw.so` 会在开机时自动在机身原 `/cert` 下创建 `/cert/lut` 与 `/cert/lut/AAA`；
   - 更新 `dev/nflasha5` 暖启动标记（`WBI2 → WBI3`）与 `part_image.sum` 校验和，按所选变体写入包头版本（`6.04` 或 `6.01`）并重算头 CRC，最后重新封装加密并签名生成完整的 `BODYDATA.DAT`（须为 `757,480,856` 字节），并对最终 DAT 做离线解包、分区 CRC 及 `dev/nflasha15` 内 `data/lut -> /cert/lut` 符号链接复检。**严禁将 BIN 或 SO 改名为 DAT，也不采用 CP 单刷分步方案。**

---

## 四、选定签名证书、完成校验器 patch 并一步刷入

1. **校验器 patch 与版本号调整（先由用户选定签名证书）**：在指导签名与执行固件校验器 patch 之前，Agent 须先向用户说明**公版证书**与**私有签名证书**的差异，并等待用户明确选择：
   - **公版证书**：沿用社区公开测试密钥对，配置简单；但公开密钥可由任何人使用，仅适合本地核验自建包。
   - **私有签名证书（推荐自建包使用）**：用户自建 RSA-2048 密钥对并在本地对自建 `BODYDATA.DAT` 签名，机身仅信任自己签发的固件包，安全性更高；但须自行妥善保管私钥，且后续更新需自行重签。
   待用户确认选择并完成本地签名后，**将配对的 RSA-2048 `.pem` 公钥文件路径明确交予用户**：优先指导用户通过 **Android USB-C OTG 工具箱**将公钥刷入 `/dev/cnflasha1`（或按需选择免签放行）并将机身版本号调整为低于待刷包版本后重启；若用户未使用安卓工具箱，再参照 Erlla 文档在电脑端完成。
2. **刷前终检**：向用户列出本地最终全量 `BODYDATA.DAT` 的版本、大小、SHA-256、离线解包与验签结论、内置三组件哈希、**`dev/nflasha15` 内 `data/lut -> /cert/lut` 符号链接校验结果（与 `e2fsck -fn` 通过记录）**、本机备份清单与恢复边界；若 `data/lut -> /cert/lut` 缺失或指向不符，立即停止并重新封装。确认当前机身版本低于待刷包版本（或已按流程满足刷入条件）、原厂电池电量充足且用户当次确认写入。
3. **一步刷入与冷启动验收**：
   - 指导用户将最终 `BODYDATA.DAT` 拷入格式化后的备用 SD 卡根目录，插入卡槽 1，通过相机菜单执行软件更新，全程切勿断电或拔卡。
   - 出现报错、进度长时间停滞或异常重启时，保留屏幕提示与现场信息，立即暂停重试。
   - 更新完整结束后，指导用户**正常关机 → 断开所有外接电源与 USB → 拆装电池冷启动**。开机后先核对「版本」显示，再用备用卡依次验证：7 档扩展格式菜单（含 PAL 下 5.8K>4K / 5.8K>HD / S35 4K 3:2 / 3.2K 100p、4K Full、3.5K OG、3.5K HD）、短片录制与停录、3.5K OG / S35 4K 3:2 机内回放、自定义 LUT 与 Cine EI 开关、创意外观+（`.clk`）、自定义对焦模型（`.afm`）、外接 USB-C SSD 视频 sRAW（如已打包 `patch/plugins/*.so`）及电脑解码。
   - 提醒用户：本全量包会写回原厂更新校验器；若打包安装了「回官方 `6.01`」，后续如需退回原厂，可用 Sony 官方 6.02 `BODYDATA.DAT` 经相机菜单更新并冷启动验证。

---

## 五、可选：开放 SSH 后一键修改固件签名与版本号

若用户在本地打包时选择了**加入开放 SSH 功能**，后续无需硬件接线即可在机身开机连网状态下，使用仓库内置脚本 [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) **一键修改固件签名校验器公钥（`/dev/nflasha1`）与机身显示版本号（`/setting/updater/dat4`）**（依赖上游 Erlla 固定提交仓库，通过环境变量 `A7M4_ERLLA_REPO` 指定路径）：

```sh
# 1. 只读检查当前机身版本号、校验器解锁状态与公钥指纹
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> inspect

# 2. 预演（不写入）：一键修改版本号为 6.01 并切换/解锁为指定 RSA-2048 公钥
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> apply --version 6.01 --public-key <YOUR_PUBLIC_PEM> --dry-run

# 3. 正式执行一键修改（自动本地备份至 state/ssh-maintain/、SquashFS 往返校验 + SFTP 全量回读校验）
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> apply --version 6.01 --public-key <YOUR_PUBLIC_PEM>

# 4. 仅修改版本号或恢复已备份的官方 initrd.img
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> set-version --version 6.01
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> set-sig --restore-initrd <OFFICIAL_INITRD_IMG>
```

> **操作要求**：任何写入前须先跑 `inspect` 与 `--dry-run` 并获得用户当次确认；写入且回读校验通过后，必须**正常关机 → 断开外接电源 → 拆装电池冷重启**使新版本号与签名信任生效。
