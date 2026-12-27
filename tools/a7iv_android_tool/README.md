# A7IV USB 工具箱（Android 原生版）

简体中文 | [English](README_EN.md) | [返回首页](../../README.md)

面向 Sony **ILCE-7M4（6.02 官方基线）** 的原生 Android USB-C OTG 工具箱（Kotlin + Jetpack Compose + Android NDK `squashfs-tools-ng` + 预编译无依赖 AArch64 相机端 Worker）。无需手机 Root、无需相机进入 Fastboot，通过 Sony USB Mass Storage → Service/Senser/Jiritsu 通道完成通信。

> **参考与致谢**：本工具箱的 USB OTG 通信协议、Senser/Jiritsu 握手、更新器校验器补丁与签名逻辑参考了 [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) 与 [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test) 仓库的公开代码构建。

## 核心功能

1. **分区读回备份**
   - **高速写相机 SD 卡（默认推荐）**：USB 仅负责下发单条 RPC 指令并轮询进度，由相机端 Worker 在板端直接将 `/dev/cnflasha1`、`nflasha2`、`nflasha15` 等分区高速拷贝至相机 SD 卡 `A7IV_BACKUP/<分区>.bin`，同时流式计算并写出 `<分区>.bin.sha256`（若切入 Service 模式后 SD 卡未挂载，Worker 会自动扫描并临时挂载外置卡分区，完成后 `fsync` 并安全卸载；`v0.2` 起新增 SD 卡热插拔 A→B→C 滚动挂载检测与详细诊断，`v0.21` 新增 `cnflasha*` 关键分区备份与说明、`/setting` 挂载预检及多项安全加固）。
   - **USB 流式读回手机**：支持通过 Android SAF（文档选择器）将任意分区经 USB 分块读回手机本地并附带 SHA-256 校验。
2. **固件版本号修改（`/setting/updater/dat4`）**
   - 读取当前 2 字节 BCD 版本号（如 `6.02` → `02 06`），自动保存首次 `dat4.orig` 备份至手机私有目录。
   - 支持快捷预设（`6.01` / `6.02` / `0.00`）与自定义 `X.YY`，在相机端挂载的 VFAT 文件系统上执行「写临时文件 → `fsync` → 原子 `rename` → 独立读回校验」（绝不裸写已挂载的 `/dev/nflasha2` 块设备，亦不依赖易失的 RAM 补丁），重启相机后生效。
3. **更新器校验器 / 签名公钥修改（`/dev/cnflasha1`）**
   - 自动读取完整 25,100,288 B `/dev/cnflasha1`（FAT12 卷 19,377,152 B）并先保存本地不可覆盖的原始备份 `p1_orig_*.bin`。
   - **支持自定义 RSA-2048 `.pem` 公钥文件**（通过系统文件选择器指定）。
   - 在手机端通过 NDK C 库（`liba7iv_sqfs.so`，基于 `squashfs-tools-ng` 1.3.2 + `zlib`）校验 4 个 `verifyKey` 更新器库、替换 `etc/VerificationKey.pem` 并全树回环验证重建 `boot/initrd.img`；在 FAT12 原有簇链内原地替换 `boot/initrd.img` 与 `p1chksum`（不改动 FAT 表与其他文件/分区尾部）。
   - 支持可选的 **免签+跨版本全放行（4 点校验补丁）** 模式，以及从 `p1.bin` 或 `initrd.img` 备份一键还原。
   - 写入采用差异窗口分片提交（每窗口校验旧数据 SHA-256 → 写入 → 读回校验新数据 SHA-256），遇错自动逆序回滚，提交后再次独立全分区 SHA-256 核验。

## 目录结构

- `worker/`：相机端无 libc 静态 AArch64 Worker 源码、构建脚本与 QEMU-AArch64 功能回归测试（`build_worker.sh`、`test_worker_qemu.py`）
- `app/src/main/cpp/`：Android NDK SquashFS JNI 模块（`sqfs_core.c`、`sqfs_jni.c`、`CMakeLists.txt`）
- `app/src/main/java/com/a7iv/usbtool/`：
  - `usb/`：Android USB OTG 传输（16 KB 分片）、Senser 认证（PMCA-RE 密钥 + `sha1Faulty`）、Jiritsu 懒挂载会话管理
  - `worker/`：相机端 `libJit_template.so` 注入与二进制 RPC 客户端
  - `core/`：`VersionBcd`、`PublicKeyUtil`、`ElfVerifier`、`FatVolume`（FAT12/16/32）、`SquashFsBridge`、`P1Patcher`
  - `service/`：USB 事务前台保活服务与 WakeLock
  - `ui/` & `MainActivity.kt`：Jetpack Compose Material 3 四页签界面
- `scripts/`：WSL 环境初始化（`setup_wsl_env.sh`）、主机 SquashFS 测试（`test_sqfs_host.sh`）、一键编译与测试脚本（`build_apk_wsl.sh`）

## 编译与测试（WSL Ubuntu）

```bash
# 首次准备 JDK 21 / Android SDK 35 / NDK r27c / Gradle 8.11.1 / squashfs-tools-ng 1.3.2
bash tools/a7iv_android_tool/scripts/setup_wsl_env.sh

# 构建 Debug 版（含相机端 Worker + QEMU 回归 + NDK 双 ABI + JVM 单测）
bash tools/a7iv_android_tool/scripts/build_apk_wsl.sh

# 构建已签名 R8 精简发行版 (v0.21)
bash tools/a7iv_android_tool/scripts/build_apk_wsl.sh --release
```

输出产物：
- Release 发行版：`tools/a7iv_android_tool/build/outputs/apk/release/A7IV-USB-Tool-v0.21-release.apk`
- Debug 调试版：`tools/a7iv_android_tool/build/outputs/apk/debug/A7IV-USB-Tool-debug.apk`

## 真机使用与安全提示

1. **连接前准备**：相机电池电量 ≥ 50%，USB 连接模式设为 **大容量存储（Mass Storage）**，使用可靠 USB-C 数据线直连手机（不经无源 Hub）。
2. **二次授权说明**：点击“连接相机”后，若相机处于 MSC 模式（`054C:0DA5`），工具会先下发切模式命令，相机重新枚举为服务模式（`054C:0336`）后 Android 会再次弹出 USB 权限框，点击允许并再点一次“连接相机”完成握手。
3. **操作顺序**：修改版本号或校验器前，建议先在「分区备份」页将 `cnflasha1` 与 `nflasha2` 备份至 SD 卡并妥善留存。
4. **恢复方式**：
   - 仅改坏 `dat4` / `p1` 校验器：在相机开机后重新连接本工具，使用「还原」功能恢复 `dat4.orig` 或 `p1_orig_*.bin`；
   - 极端异常无法开机：沿用常规 Fastboot 刷回原厂 `nflasha1.bin` / `nflasha2.bin` 备份。
