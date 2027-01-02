# Agent Runbook: Local Official-6.02 Rebuild & One-Step Flashing

[简体中文](AGENTS.md) | English

This repository publishes open-source code and classified patches for **Sony ILCE-7M4 (based on official firmware Ver. 6.02)**. **No prebuilt `BODYDATA.DAT` firmware packages are hosted here.** Users extract their own official Sony Ver. 6.02 binaries, rebuild the three patched components locally via `patch/apply.py` (or cross-compile from `src/`), and package a complete stock-6.02-based full SD update locally (one-step install of CP + both AP libraries; SSH is disabled by default, with an opt-in SSH option).

When asked to assist with deployment (partition backup, offline component rebuild, local full SD packaging, verifier patching, and flashing), the Agent MUST proceed strictly in the order below and log exact commands and SHA-256 digests at every step.

---

## 1. Disclose Risks, Check Hardware & Confirm Consent

1. **Explicit Risk Disclosure**: Inform the user that write errors, power loss, or version/verifier mismatches can cause boot loops, recording failures, calibration loss, or permanent bricking—even with backups. Confirm the target body is a **spare test camera**, never a production camera.
2. **Read Local Toolbox & Pinned Upstream Docs First**: Before issuing any hardware instructions, read this repository's [Android USB-C OTG Toolbox guide](tools/a7iv_android_tool/README_EN.md) and the pinned Erlla commit (`79c3663b1ac4fda98047c2c4f5769b9d60d25920`) covering setup, wiring, backup, full firmware packaging, and verifier patching (public vs. private signing certificates), and verify commit hash consistency. [Pinned Commit](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) · [Setup](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/docs/setup.md) · [Wiring](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/docs/wiring.md)
3. **Check Hardware & On-Camera Tool Path**: Verify the user has a fully charged genuine battery and offline backup space, and confirm their on-camera preparation path:
   - **With Multi hardware (full hardware-level recovery backup, strongly recommended)**: Verify recovery access with the Multi cable + RP2040-Zero boot bridge and proceed with full hardware-level backup (subsequent verifier/version edits can also use the Android USB Toolbox).
   - **Without Multi hardware (requires explicit user consent)**: Do not refuse outright, but clearly state the permanent-brick and service-center risks without hardware recovery, and **wait for explicit consent**. Once consented, **prefer the repository's [Android USB-C OTG Toolbox](tools/a7iv_android_tool/README_EN.md)** for on-camera partition backup, verifier/public-key flashing, and report version editing (no phone root, no camera Fastboot); fall back to the PC Erlla workflow if no Android phone is available.
4. **Authorization Boundary**: Every device connection and write requires per-action user confirmation. All physical button presses, card swaps, and battery cycles are performed manually by the user.

---

## 2. Complete Local Partition Backup & Dual-Copy Verification

1. Complete the backup according to the user's confirmed hardware and tool path:
   - **With Multi hardware**: Follow the pinned Erlla docs to back up full eMMC partitions, `boot0`, `boot1`, partition table, and physical CP NOR from the exact target body.
   - **Without Multi hardware (consented)**: Prefer the **Android USB-C OTG Toolbox** to dump `cnflasha1`, `nflasha2`, `nflasha15`, etc. to the camera's SD card under `A7IV_BACKUP/` (with `.sha256` files) and archive an offline copy (or follow the PC Erlla docs), and explicitly list uncovered areas (such as physical CP NOR, `boot0`, `boot1`) and recovery boundaries.
2. Verify partition names, counts, and byte lengths against the partition table, generate a backup manifest (body ID, timestamp, sizes, SHA-256), duplicate to secondary offline storage, and recompute SHA-256 on the copy. Keep backups strictly local.
3. Stop immediately if the source body is uncertain, any hash mismatches, or available backups are incomplete.

---

## 3. Rebuild Components Offline & Package Full SD Locally from Official 6.02

1. **Choose Package Header Variant**: Explain the two local build options:
   - **Standard (`6.04`)**: Camera displays version `6.04` after update.
   - **Official-Return (fixed `6.01`)**: Contains byte-identical feature components, but displays `6.01` with the stock Sony verifier restored so the user can later install unmodified Sony Ver. `6.02` via the normal SD update menu.
2. **Proactively Ask Whether to Opt In to SSH Access (Off by Default)**:
   - Before packaging, the Agent **MUST explicitly ask the user** whether to include optional SSH access in their local full SD package:
     - **What Opt-In SSH Enables**: Once the camera boots on your local network / USB-Ethernet, you can run [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) to **modify the updater signing public key (`/dev/nflasha1`) and camera report version (`/setting/updater/dat4`) in one command** (unlocking the verifier, switching RSA-2048 signing keys, adjusting the version, or restoring a verified official `initrd.img`)—allowing future updates or reverting to official Sony Ver. `6.02` without re-wiring hardware or entering Fastboot.
     - **Security Notice**: Enabling SSH exposes root maintenance access on the camera. Recommend it **only on a spare test body**, require the user to set a strong unique password or SSH public-key auth, never enable it on untrusted networks, and **do not combine it with the Official-Return (`6.01`) variant**.
   - Only if the user explicitly opts in, generate and inject SSH using this repository's built-in [tools/build_optional_ssh.py](tools/build_optional_ssh.py) and [patch/optional-ssh/](patch/optional-ssh/) (**never search for or improvise unverified third-party SSH recipes**); otherwise keep the build strictly SSH-free.
3. **Verify Official Ver. 6.02 Inputs**: Verify all three stock Ver. 6.02 extracted files against `source_sha256` in `README_EN.md` and `patch/*.json`. Stop on any mismatch.
4. **Rebuild the Three Core Components Offline**: Run from the repository root (`--out` must be a new directory) and confirm every output SHA-256 matches `target_sha256` in `README_EN.md` and `patch/*.json`:
   ```sh
   python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
   ```
   (Advanced users may also cross-compile `CPAPP-B.BIN`, `appFw.so`, and `libmpr.so` from [src/README_EN.md](src/README_EN.md).)
5. **Package Full `BODYDATA.DAT` Locally (Including Mandatory `nflasha15` LUT Symlink & Verification)**: Following the pinned Erlla full-firmware build docs, start from the decoded official Ver. 6.02 plaintext image:
   - Replace `dev/nflasha8/CPAPP-B.BIN`, `dev/nflasha15/lib/appFw.so`, and `dev/nflasha15/lib/libmpr.so` (regular files);
   - **Recommended: Bundle All 4 Original Open-Source Plugins & 2 UASP Kernel Modules (`liba7iv_loader.so` + `librawrec.so` + `libclk.so` + `libaf.so` + `uas.ko` + `usb-storage.ko`)**: All files are 100% original/GPLv2 open-source code (zero proprietary Sony binaries) built directly into [patch/plugins/](patch/plugins/)—`python patch/apply.py` automatically verifies their SHA-256 and copies them into `--out` (or cross-compile locally from `src/{plugin_loader,raw_rec,clk,af_plugin}/`). Place all four `.so` files alongside `appFw.so` in `dev/nflasha15/lib/` (`/usr/lib/` on camera, **NOT `/log`**), and place `uas.ko` + `usb-storage.ko` (`0644`) in `dev/nflasha15/kmod/` (`/usr/kmod/` on camera, enabling automatic 32-stream UASP external SSD `RAW Rec`) for out-of-the-box SSH-free `RAW Rec` (UASP + SRAW v3.1), Creative Look+ (`.clk`), and Custom AF Model (`.afm`) support. Omitting optional business plugins does not affect booting, all 7 extended formats, Cine EI, or Custom 3D-LUTs;
   - **Optional SSH Injection & Verification (ONLY if the user explicitly opted in)**: Use the built-in script and `patch/optional-ssh/{bootin.elf.json,libnss_ssh.so.2.json}` (user enters password interactively; zero hardcoded credentials) to patch, inject, and verify with `e2fsck -fn` plus 5-file SHA-256 readback:
     ```sh
     python tools/build_optional_ssh.py prepare --base "official-6.02" --out "xavc-optional-ssh"
     python tools/build_optional_ssh.py inject --nflasha15 "<path/to/nflasha15>" --ssh-dir "xavc-optional-ssh"
     ```
   - **Mandatory `dev/nflasha15` LUT Symlink Injection & Verification**: This `appFw.so` uses the `cert-link` storage design (preserving stock `/usr/data/lut` strings so the shared `AAA` UX layer ID remains intact). You MUST create the symlink **`data/lut -> /cert/lut`** inside `dev/nflasha15` (ext2)—for example under Linux/WSL via `debugfs -w -R "symlink data/lut /cert/lut" <nflasha15>` (removing any stale node first)—then run `e2fsck -fn <nflasha15>` and `debugfs -R "stat data/lut" <nflasha15>` to confirm a clean filesystem, inode type `symlink`, and exact target `/cert/lut`. **NEVER modify, bundle, or overwrite `dev/nflasha12` (the per-body `/cert` calibration partition)**; `appFw.so` creates `/cert/lut` and `/cert/lut/AAA` automatically on the camera's existing `/cert` partition at boot;
   - Update `dev/nflasha5` warm-boot marker (`WBI2 → WBI3`) and `part_image.sum`, write the chosen header version (`6.04` or `6.01`), recompute header CRC, encrypt/sign into a complete `757,480,856`-byte `BODYDATA.DAT`, and verify offline decoding, partition CRCs, and the `dev/nflasha15` `data/lut -> /cert/lut` symlink inside the final package. **Never rename a BIN/SO to DAT, and do not use separate CP-only flashing.**

---

## 4. Choose Signing Certificate, Patch Verifier & Flash in One Step

1. **Choose Signing Certificate, Patch Verifier & Adjust Version**: Before signing and patching the camera's verifier, explain **public certificate** vs. **private signing certificate** and wait for the user's choice:
   - **Public community certificate**: Simple setup using the community test keypair, suitable only when paired with strict local hash verification.
   - **Private signing certificate (recommended for self-built packages)**: Generate your own RSA-2048 keypair and sign your local `BODYDATA.DAT`; the camera trusts only firmware signed by your private key (keep the private key safe for future updates).
   After local signing, **hand the user the exact path to the paired RSA-2048 `.pem` public key**: prefer guiding them to flash it to `/dev/cnflasha1` (or enable bypass as needed) and set the camera report version below the package version via the **Android USB-C OTG Toolbox** before rebooting; if not using the Android toolbox, follow the PC Erlla docs.
2. **Pre-Flash Final Check**: Present the local `BODYDATA.DAT` version, byte size, SHA-256, offline decode/signature verification result, inner 3-component hashes, **`dev/nflasha15` `data/lut -> /cert/lut` symlink verification & `e2fsck -fn` result**, backup manifest, and recovery boundaries. Stop and repackage if the `data/lut -> /cert/lut` symlink is missing or incorrect. Confirm the camera version satisfies the update condition, the genuine battery is fully charged, and the user confirms writing.
3. **One-Step Flash & Cold-Boot Acceptance**:
   - Have the user copy the verified `BODYDATA.DAT` to the root of a formatted spare SD card (Slot 1) and run the camera's software update menu without interrupting power or removing the card.
   - If any error, stall, or abnormal reboot occurs, record screen state and pause immediately.
   - After completion, instruct the user to **power off normally → disconnect all external power/USB → remove and reinsert the battery for a cold boot**. Verify the displayed version, then test on a spare card: 7-profile Extended Format menu (5.8K>4K / 5.8K>HD / S35 4K 3:2 / 3.2K 100p in PAL, 4K Full, 3.5K OG, 3.5K HD), short record/stop, 3.5K OG / S35 4K 3:2 in-camera playback, Custom LUT & Cine EI toggles, Creative Look+ (`.clk`), Custom AF Models (`.afm`), USB-C SSD video sRAW (if `patch/plugins/*.so` was bundled), and desktop decoding.
   - Remind the user that the full package restores the stock Sony verifier; if built as `6.01`, returning to stock later only requires running unmodified official Sony Ver. 6.02 `BODYDATA.DAT` via the camera menu.

---

## 5. Optional: One-Command Signing Key & Version Maintenance Over SSH

If the user opted into **SSH access** during local packaging, they can use [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) over SSH to **modify the updater signing public key (`/dev/nflasha1`) and camera report version (`/setting/updater/dat4`) in one command** without hardware rewiring (requires the pinned upstream Erlla repository via `A7M4_ERLLA_REPO`):

```sh
# 1. Read-only inspection of current report version, verifier state, and public key fingerprint
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> inspect

# 2. Dry-run (no writes): set report version to 6.01 and switch/unlock updater to your RSA-2048 key
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> apply --version 6.01 --public-key <YOUR_PUBLIC_PEM> --dry-run

# 3. Apply in one SSH session (auto-backups under state/ssh-maintain/, SquashFS round-trip + full SFTP readback verification)
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> apply --version 6.01 --public-key <YOUR_PUBLIC_PEM>

# 4. Update version only, or restore a verified official initrd.img
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> set-version --version 6.01
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user <SSH_USER> set-sig --restore-initrd <OFFICIAL_INITRD_IMG>
```

> **Safety Rule**: Always run `inspect` and `--dry-run` first and confirm with the user before any write. After verified readback completes, instruct the user to **power off normally → disconnect external power → remove and reinsert the battery for a cold boot**.
