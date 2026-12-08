# 版本说明

简体中文 | [English](CHANGELOG_EN.md)

## 首次安装的两种全量 SD 包选择

公开版本**每次均基于 Sony 官方 Ver. 6.02 交付完整 SD 刷机包（一步刷入 CP 固件与两份 AP 库，不含 SSH）**，并在 Releases / 发布渠道同时准备两份独立全量包供首次安装二选一：

1. **常规版（当前 `6.03`）**：包头与升级后机身显示均为本次发布版本号；沿用原厂启动、认证与更新校验器。
2. **回官方版（固定显示 `6.01`）**：内置与常规版逐字节相同的 CP 固件与两份 AP 库，但版本号固定为 `6.01` 并恢复原厂更新校验器，目标是允许后续直接从相机菜单安装未修改的 Sony 官方 `6.02` 退回原厂（需机身仍能正常进入更新菜单）。

两份包各自拥有独立的 SHA-256 与分离签名（`BODYDATA.DAT.sig`）。每次发布均分别记录**离线验包结果**与**备用机实测结果**——只有在备用机上确认显示版本、扩展功能、原厂验签状态并实际完成官方 6.02 更新及冷启动后，才将回官方变体标为「已实机验证」。

---

## XAVC 6.03-beta2（2026-12-08，预发布 · 开放 SSH 调试版）

基于 **Sony α7 IV（ILCE-7M4）官方固件 Ver. 6.02**，在 `v6.03` 初版基础上合入两项核心稳定性修复，更新三份全分类 `patch/*.json` 差分，并新增中英双语[核心代码实现原理文档](docs/technical/README.md)。

> [!CAUTION]
> **开放 SSH 调试版说明**：本预发布在 GitHub Releases 附带的 `BODYDATA-6.03-beta2-ssh.DAT` 为**开放持久 root SSH / SFTP 的调试全量包**（端口 `22`，用户名 `service`，密码 `123456`，`ssh service@<相机IP>`），仅限开发者在**备用测试机**上调试使用，切勿用于工作机或不可信网络；核对 SHA-256 与分离签名后，刷前须重命名为 `BODYDATA.DAT`。如需无 SSH 版本，请使用下方 `patch/apply.py` 基于官方 6.02 自行离线重建并打包。

### 开放 SSH 调试包校验信息（离线验签与 125 项分区/TAR CRC 已通过）

| 附件文件 | 文件大小 | SHA-256 |
| --- | ---: | --- |
| **`BODYDATA-6.03-beta2-ssh.DAT`**（开放 SSH `6.03`） | `757,480,856` B | `9d559872d5216ed0f86e454948ca8faf1681213e2c6f12734e620157cf0e4d83` |
| **`BODYDATA-6.03-beta2-ssh.DAT.sig`** | `256` B | `9994c4d2cf4da688f8e18ef2d60bbabc65dd58477facc1d8a8e0f13f15fa47b3` |
| **`A7M4_updater_public.pem`** | `451` B | `c39f3d878e129bbac87ad346182df754d7dd99d80c35c38bbb6517e37ca8e449` |

### 本次修复内容

1. **呼吸效应补偿 / 电子变焦矩形重配修复（CP `SplitEE`）**：在 `0x5002` SplitEE 管线的 L2 主描述符构建路径完整填充几何矩形参数，解决开启「呼吸效应补偿」或变焦矩形变化触发运行期重配时的画面异常。
2. **照片模式 / 直接录像（Direct Rec）隔离与 S-Log3 尾帧排空修复（AP + CP）**：
   - 在照片模式及照片模式下按 REC 触发的直接录像（Direct Rec）链路中，显式禁用扩展格式与 Log 拍摄，避免扩展态泄漏到原厂拍照或直接录像。
   - 在 Movie→Still 的 `pre-0x3003` 过渡期保留 `0x4000` 扩展标记，并在返回电影模式时于 `0x4063/0x40A2` 与 `0x40A3` 下发前延迟恢复扩展配置，消除模式切换时的瞬态 APS-C 裁切闪屏。
   - CP 侧通过逐帧 `a9` 状态在 S-Log3 停录/切离的尾帧排空阶段保持 VFX MLUT 硬件路由，消除尾帧提前退出 LUT 导致的闪灰或色偏。

### 核心组件校验信息（已全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `a9431ae69b98137afbb41ef093c16783433edaba8b0b884ca3c1a9c74a75c437` | `1018` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `e7565081344ea1dfe4928bbda8d13f26114363b99c68e54a54fa3a50ca87dca2` | `814` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

- **离线验证**：CP Unicorn 全量回归（含呼吸效应补偿 L2 矩形重配与 VFX MLUT 尾帧排空用例）、AP Unicorn / QEMU 双 ASLR 回归（含照片模式与直接录像禁用扩展格式与 Log 拍摄用例）、Hook VA 与段容量审计及 `patch/apply.py` 逐字节重建全部通过。

---

## XAVC 6.03（2026-12-05，公开初版）

适用于 **Sony α7 IV（ILCE-7M4）官方固件 Ver. 6.02**。包含三档扩展录制格式（XAVC HS 4K Full / XAVC HS 3.5K OG / XAVC S 3.5K HD）、扩展格式坏点校正与原生自定义 3D-LUT。

### 发布包校验信息（离线验签与分区 CRC 已通过，全量包机身安装待验收）

| 发布变体 | 文件大小 | `BODYDATA.DAT` SHA-256 | `BODYDATA.DAT.sig` SHA-256 |
| --- | ---: | --- | --- |
| **常规版 `6.03`** | `757,480,856` B | `c6e66ff4feb84244cbce186eed3384cfa4a93f06adedbe314ec93180ea348ada` | `f485d5bf89ac97457a911eab564b9fa0789071966acf72fbab2290d3cb9b0f63` |
| **回官方版 `6.01`** | `757,480,856` B | `0dfd1867e381675e7da92b9423db3612054c03550c3bf68a1ea731212157543b` | `13cb611743168ca33996f2172fca1b610e80932b55f236cb14a789b79ba852a7` |

- **签名算法**：`RSA-2048 / PKCS#1 v1.5 / SHA-256`（DAT 内嵌签名与分离签名 `.sig` 均已离线验证）。
- **项目公开验证公钥 `A7M4_updater_public.pem`**：
  - PEM SHA-256：`c39f3d878e129bbac87ad346182df754d7dd99d80c35c38bbb6517e37ca8e449`
  - DER SPKI SHA-256：`eed3fd52e3adc60ef13b584bc0b50345ee96639be81efa02e0031a6eccc65e76`
- **内置核心组件（两份包完全一致，与 `patch/apply.py` 重建结果逐字节相同）**：
  - `CPAPP-B.BIN`：`10bdecdd989b7ff0aa0f8f43c538ac2b23d73668f9742257814fe25e94c63476`
  - `lib/appFw.so`：`7c7a85ba94e6a59ffd7f72c09dcab0bff8b1625a525e21040e78cb0dabb5e6cc`
  - `lib/libmpr.so`：`9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

### 验证状态总表

| 项目 | 已核实（开发版实测 / 离线验证） | 待验证 |
| --- | --- | --- |
| **离线重建与全量封包** | 官方 6.02 重建三组件逐字节一致；两份全量 SD 包内嵌签名、分离签名与 125 项分区/TAR CRC 均已离线通过 | 两份全量 SD 包在备用机上的实机安装、冷启动拍录及 `6.01 → 官方 6.02` 回退链路 |
| **XAVC HS 4K Full** | 可解码 UHD HEVC 原片（含暗场 270 帧）；双屏取景、半按合焦、S-Log3 双色域及 LUT 监看 | 独立 59.94p/50p 曝光帧率、相对原厂全画幅 4K30 的水平视角量化、长录稳定性 |
| **XAVC HS 3.5K OG** | 3456×2304 主录制、机内 3:2 满屏回放、XML `<VideoLayout>` 同步、65×31 全高焦点图、目镜 3:2 比例与后屏触摸跟踪框 | 代理文件实际画面比例复核、停录后自动切回后屏、长录稳定性 |
| **XAVC S 3.5K HD** | 50M 4:2:2 10-bit / 50M 4:2:0 8-bit / 25M 4:2:0 8-bit 三档录制与机内回放 | 长录稳定性 |
| **扩展格式坏点校正** | 4K Full 与 3.5K HD 暗场 ISO 3200 270 帧 0 超阈固定亮点 | 3.5K OG 专项暗场统计、机内「像素映射」后的实时刷新流程 |
| **原生自定义 3D-LUT** | `.cube` 导入、S-Log3 Base ISO 800、录制/监看分流、MP4 `SONYBCUB` 内嵌、用户 LUT 直出亮度（恒等斜率 `0.996`，ASTIA MAE `0.43%`）、关机重启自动恢复 PPLUT 与 Log 显示 LUT；PPLUT `S-Gamut3` 用户槽色域映射已离线验证 | PPLUT `S-Gamut3` 用户槽实拍色块对照 |

各功能的拍摄说明、测试条件与补丁位置详见功能页：[扩展格式](features/extended-format.md) · [4K Full](features/4k-full.md) · [Open Gate](features/open-gate.md) · [3.5K HD](features/3k5-hd.md) · [坏点校正](features/bad-pixels.md) · [自定义 LUT](features/custom-lut.md)。
