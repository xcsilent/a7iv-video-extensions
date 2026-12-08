# A7 IV Video Extensions

[简体中文](README.md) | English

> [!WARNING]
> **Do NOT flash this firmware onto a production camera.** Never install it on any body used for client shoots, commercial delivery, live streaming, or mission-critical work. Use only on a spare test camera whose permanent loss you can accept. Flashing experimental firmware carries risks of boot loops, permanent bricking, recording failure, or footage loss. Read the full [Safety Notice & Disclaimer](#safety-notice--disclaimer) below.

Video feature extensions for the **Sony α7 IV (ILCE-7M4, based on official firmware Ver. 6.02)**, adding three extended recording formats, 3:2 Open Gate, extended-format bad-pixel mapping, and native custom 3D-LUT support.

**Every public release is delivered as a complete, stock-6.02-based full SD update package (one-step install of patched CP + AP libraries, with no SSH and no separate CP-only/SSH deployment).** Releases and distribution channels provide two complete `BODYDATA.DAT` packages (**Standard 6.03** and **Official-Return 6.01**) along with detached signatures (`.sig`) and the public key. This repository also publishes byte-level JSON diffs, a zero-dependency Python rebuild script, and [Core Code Implementation Principles](docs/technical/en/README.md) for independent offline verification, review, or self-building.

---

## Feature Overview

| Feature | Shooting Experience & Output | Shooter Guide & Patch Details |
| --- | --- | --- |
| **Extended Format Menu** | Adds a dedicated **Extended Format** submenu in Movie mode with cold-boot persistence; selecting any stock format exits automatically; hidden in Photo / S&Q modes | [Selection, Switching & Boot Restore](features/en/extended-format.md) |
| **XAVC HS 4K Full** | Records **3840×2160 (16:9, HEVC)** via the `0x5002` path in PAL 50p / NTSC 59.94p; works concurrently with S-Log3 and custom 3D-LUTs | [4K Recording & Validation Scope](features/en/4k-full.md) |
| **XAVC HS 3.5K OG** | **3456×2304 (3:2, HEVC)** Open Gate recording with 3:2 LCD/EVF live view, native 3:2 in-camera playback, synced XML metadata, 65×31 full-height Focus Map, and rear LCD touch-tracking frame | [Open Gate Shooting, Framing & Playback](features/en/open-gate.md) |
| **XAVC S 3.5K HD** | Downscales the 3.5K readout path to **1920×1080 (16:9, H.264)** in 50p / 59.94p with three standard recording settings | [HD Direct Delivery](features/en/3k5-hd.md) |
| **Extended Bad-Pixel Mapping** | Automatically projects the camera's own factory and user defect tables onto the split-window frontend to suppress fixed hot pixels (no manual setup required) | [Dark-Frame Results & Mapping](features/en/bad-pixels.md) |
| **Native Custom 3D-LUT** | Imports `.cube` files (`User1–User16`) plus built-in `s709` / `709(800%)`, with S-Log3 monitoring split, MP4 embedded LUTs, baked PPLUT direct output, Base ISO 800 alignment, and cold-boot auto-restore | [LUT Import, Monitoring & Direct Output](features/en/custom-lut.md) |

> For code-level deep dives into AP/CP protocol & zero-UXC menu injection, the `0x5002` SplitEE pipeline (including Breathing Comp L2 rect reconfig), end-to-end 3:2 Open Gate, bad-pixel re-projection, hardware 17³ VFX MLUT (124-byte grid DMA & S-Log3 `a9` tail drain), and Photo/Direct-Rec isolation, see **[Core Code Implementation Principles (docs/technical/en/)](docs/technical/en/README.md)**:
> [AP/CP Protocol & Mode Isolation](docs/technical/en/ap-cp-protocol-and-menu.md) · [CP SplitEE & Bad-Pixel Mapping](docs/technical/en/cp-splitee-pipeline.md) · [3.5K Open Gate Pipeline](docs/technical/en/open-gate-3k5.md) · [VFX MLUT 3D-LUT](docs/technical/en/vfx-mlut-3d-lut.md)

### Theoretical Sensor Readout Times

The chart below compares theoretical sensor readout times derived from active row counts and line periods (not independently measured on hardware). At 59.94p, stock S35 4K is ~12.99 ms, while 4K Full, 3.5K OG, and 3.5K HD are each ~11.55 ms. The lower 4K / 5.7K Open Gate figures are referenced from ArcaneLantern's project for comparison.

![Theoretical sensor readout times for native and extended recording modes on Sony α7 IV](./assets/a7iv-recording-mode-readout-times.jpg)

### Repository Layout

```text
a7iv-video-extensions/
├── README.md / README_EN.md       # Project overview, offline rebuild & deployment guide
├── AGENTS.md / AGENTS_EN.md       # AI agent safe deployment runbook
├── CHANGELOG.md / CHANGELOG_EN.md # Release notes, checksums & verification status
├── assets/                        # Charts and static media assets
├── features/                      # Shooter-facing feature guides (with en/ translations)
├── docs/technical/                # Developer code-level docs & architecture diagrams (with en/)
├── src/                           # Stable main-branch source code (AP/CP C & ASM, builders, tests)
└── patch/                         # Zero-dependency apply.py & classified JSON diffs
```

---

## Two Full SD Package Options for First-Time Installation (Current: 6.03)

Each public release provides **two complete SD update packages containing byte-identical CP and AP feature payloads** (both retain the stock 6.02 boot, authentication, and updater components, with no SSH). Choose one for first-time installation:

| Release Variant | Displayed Version | File Size | Recommended Use |
| --- | --- | ---: | --- |
| **Standard (`6.03`)** | `6.03` | 757,480,856 B | Long-term testing of current extensions; follow future release notes for subsequent upgrades |
| **Official-Return (`6.01`)** | `6.01` | 757,480,856 B | Identical 6.03 feature set, but reports version `6.01` with the stock Sony verifier restored so you can **return to unmodified Sony Ver. 6.02 via the camera's normal SD update menu** (requires a camera that still boots into the update menu; return path pending spare-body verification) |

> Full `BODYDATA.DAT` SHA-256 digests, detached `.sig` hashes, public key fingerprints, and test status are recorded in [CHANGELOG_EN.md](CHANGELOG_EN.md).

---

## Deploying on a Spare Test Camera (One-Step Full SD Package)

Open this repository in **Codex, WorkBuddy, or Antigravity** and send the prompt below to your AI agent. The agent will follow [AGENTS_EN.md](AGENTS_EN.md) step by step. **All physical camera operations and write confirmations must be performed manually by you.**

> Please read `README_EN.md`, `AGENTS_EN.md`, `CHANGELOG_EN.md`, and the pinned Erlla repository docs for backup, full firmware packaging, and verifier patching. First explain the risks, confirm this is a spare test camera, and ask whether I have Multi flashing hardware (if not, explain the permanent-brick risks clearly and wait for my explicit consent before continuing). Guide me through local partition backup and dual-copy SHA-256 verification, let me choose between the Standard 6.03 and Official-Return 6.01 full SD package (either verifying downloaded release files or rebuilding from official 6.02), explain the difference between the public community certificate and a private signing certificate so I can choose one, then walk me through verifier patching, final `BODYDATA.DAT` signature/hash checks, one-step full SD flashing, and cold-boot testing. Before any device write, list the exact scope and wait for my confirmation.

### Four-Step Deployment Summary

1. **Back up before touching the camera**: Strongly recommended to use a Multi cable + RP2040-Zero boot bridge + Fastboot to back up full eMMC, `boot0`, `boot1`, partition table, and physical CP NOR with verified offline copies. Without Multi hardware, after explicit risk acknowledgment, follow the Erlla docs to capture the available partitions under your environment. See [AGENTS_EN.md](AGENTS_EN.md).
2. **Prepare and verify the full `BODYDATA.DAT`**:
   - **Verify a Release package (recommended)**: Download `BODYDATA.DAT`, `BODYDATA.DAT.sig`, and `A7M4_updater_public.pem`, and verify all SHA-256 hashes and the OpenSSL detached signature against [CHANGELOG_EN.md](CHANGELOG_EN.md).
   - **Or rebuild a full package offline**: Reconstruct the three components from official 6.02 using [Offline Component Verification & Rebuild](#offline-component-verification--rebuild-no-camera-needed), then follow the [pinned Erlla repository](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) to repack and sign a complete `BODYDATA.DAT`.
3. **Choose signing certificate & patch the verifier**: Custom-signed full SD packages require the camera's updater to trust the matching public key. Your agent will explain **public certificate** vs. **private signing certificate** and guide the verifier patch as a separate confirmed step.
4. **One-step SD flash & cold-boot test**: Copy the verified full `BODYDATA.DAT` to the root of a spare SD card and run the camera's normal software update menu (updates both CP firmware and `/usr/lib` AP libraries together). After completion, **power off normally, disconnect all external power/USB, remove and reinsert the battery for a cold boot**, and test live view, short clips, stop-record, playback, and desktop decoding.

---

## Offline Component Verification & Rebuild (No Camera Needed)

Anyone can reproduce the exact three patched components from official **Ver. 6.02** files using only Python 3 (zero third-party dependencies):

1. Download ILCE-7M4 **Ver. 6.02** `BODYDATA.DAT` (`757,480,856` bytes) from the [Sony official support page](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505).
2. Follow the offline `decode` and `extract-target` commands in the [Erlla 6.02 extraction guide](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/methods/03-fl2-fl3/README.md) to extract `appFw.so` and `CPAPP-B.BIN`.
3. Extract `lib/libmpr.so` read-only from `0700_part_image/dev/nflasha15` in the decoded plaintext image (using 7-Zip, Linux `debugfs`, or Python `dissect.extfs`). Place the three files in one folder (or keep the paths below) and verify their SHA-256 digests:

| Official 6.02 Path | Input SHA-256 |
| --- | --- |
| `nflasha15/lib/appFw.so` | `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2` |
| `nflasha15/lib/libmpr.so` | `1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532` |
| `nflasha8/CPAPP-B.BIN` | `7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b` |

Run from the repository root (`--out` must be a new directory):

```sh
python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
```

The script verifies all inputs, applies the diffs, and checks every output SHA-256 (current **`v6.03-beta2`**):

| Diff File | Output Component | Output SHA-256 |
| --- | --- | --- |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `e7565081344ea1dfe4928bbda8d13f26114363b99c68e54a54fa3a50ca87dca2` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `a9431ae69b98137afbb41ef093c16783433edaba8b0b884ca3c1a9c74a75c437` |

### Verifying the Detached Release Signature (OpenSSL)

```sh
openssl dgst -sha256 -verify A7M4_updater_public.pem -signature BODYDATA.DAT.sig BODYDATA.DAT
```

> Expect `Verified OK`. Also compare the SHA-256 digests of `A7M4_updater_public.pem` and `BODYDATA.DAT` against [CHANGELOG_EN.md](CHANGELOG_EN.md).

### Inspecting Patch Locations

Every entry in the three JSON manifests records a contiguous byte replacement (`offset` in hex from file start, replacement `hex`, and `feature` tag). **All entries are classified (`0` unclassified):**

- `recording-profiles`: Extended Format menu, frame-rate/quality rules, AP→CP format tags, and CP pipeline selection.
- `open-gate`: 3.5K OG 3:2 geometry, MP4/XML metadata, native 3:2 playback, 65×31 Focus Map, EVF aspect, and rear LCD touch-tracking frame.
- `bad-pixels`: SplitEE left/right window defect-table projection and calibration cache invalidation.
- `lut`: Native custom 3D-LUT menus, HAITA permissions, `/setting/lut` storage, S-Log3 Base ISO 800 alignment, CP VFX MLUT driver, and 124-byte non-uniform grid DMA.
- `shared-runtime`: Resident code/data regions, CP boot loader copy, and shared runtime framework.

Feature guides reference **VA (virtual addresses)**: for `CPAPP-B.BIN`, `file_offset = VA - 0x108000`; for `appFw.so` and `libmpr.so`, map via each ELF's `PT_LOAD` segments.

---

## Frequently Asked Questions (FAQ)

- **Where is the Extended Format menu, and how do I return to stock formats?**
  Set the mode dial to **Movie**, then go to `Menu → Shooting → Image Quality → Extended Format`. Selecting any stock **File Format** (such as XAVC S 4K or XAVC HS 4K) exits Extended Format immediately. Switching to Photo or S&Q hides the menu automatically and restores your extended selection when you return to Movie mode.
- **Where do I put `.cube` files on the SD card, and what sizes are supported?**
  Place standard **17³ or 33³ `.cube`** files in `/PRIVATE/SONY/PRO/LUT/` on your SD card, then import them via `Shooting → Image Quality → Manage User LUT` into `User1–User16`. Imported LUTs persist inside the camera (`/setting/lut`) across card swaps, reboots, and battery changes.
- **How do I revert to official Sony Ver. 6.02?**
  Both full SD packages restore the stock Sony update verifier. If you installed the **Official-Return 6.01** package, the camera reports version `6.01`, allowing you to place unmodified Sony Ver. 6.02 `BODYDATA.DAT` on an SD card and update normally via the camera menu (subject to spare-body acceptance). If you installed **Standard 6.03**, the version number is higher than `6.02`, so returning to `6.02` requires re-patching the verifier or restoring via Fastboot backup.
- **Do NLEs open 3.5K Open Gate (`3456×2304`) footage natively?**
  Yes. Main clips are standard 10-bit HEVC MP4 files accompanied by `M01.XML` (`<VideoLayout>` synced to `3456×2304 3:2`). DaVinci Resolve, Premiere Pro, and Final Cut Pro recognize the native 3:2 frame for flexible 16:9 horizontal or 9:16 vertical reframing.
- **What are the current known limitations?**
  (1) 4K Full's exact horizontal FOV difference vs. stock FF 4K30, independent 59.94p exposure cadence, and long-recording thermal stability are still being quantified; (2) 3.5K OG proxy aspect ratio and automatic return to rear LCD after stopping a recording still need clip verification; (3) PPLUT `S-Gamut3` user-slot gamut mapping passed offline verification and awaits live color-chart comparison.

---

## Safety Notice & Disclaimer

1. **No production use**: This is a non-profit, independent community research project provided **"AS IS"**. Flashing third-party firmware can cause boot loops, permanent bricking, calibration loss, recording dropouts, or corrupted media—even with backups. To the extent permitted by applicable law, you assume all risks of hardware damage, repair costs, data loss, and downtime.
2. **Verify recovery capability first**: Operate only on your own spare camera or with explicit owner consent. Never share calibration backups between different camera bodies. Full SD flashing updates multiple partitions plus CP NOR/eMMC—**use a fully charged genuine battery and keep power stable**. If progress stalls or errors appear, record the screen state and stop rather than repeatedly forcing flashes or pulling power/cards. [Sony Ver. 6.02 update precautions](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)
3. **No paid services or endorsements**: A7 IV Video Extensions is an independent research project; Sony, α, and XAVC are used solely to identify compatible devices and formats. Publishing patches and docs does **not** endorse or guarantee any paid flashing, remote recovery, or third-party warranty service. Verify anyone claiming affiliation before paying or handing over hardware.

---

## Credits

Thanks to the authors and contributors of the following open projects whose research made this work possible:

| Project | Reference / Contribution |
| --- | --- |
| [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) | Firmware unpacking, FAT handling, custom update packaging tools, verifier patching, and official 6.02 reference checks. [Upstream License](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/LICENSE) |
| [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820) | α7 IV 23.98p / 25p Open Gate research, non-standard frame buffer/muxing reference, and readout comparison figures. [Upstream License](https://github.com/ArcaneLantern/a7iv-open-gate-test/blob/2f2a02190808797a01b31a27d5eb17cfea3d4820/LICENSE) |
| [YuuLuo/a7c2-camera-tools](https://github.com/YuuLuo/a7c2-camera-tools) | Research and ideas for Fastboot-free installation workflows. |
| [DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE) | Serial boot, RP2040 bridge, Fastboot payload, and eMMC access. |
| [DavidBuchanan314/fwtool.py](https://github.com/DavidBuchanan314/fwtool.py) & [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) | Firmware container format and unpacking techniques. |
| [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) | Sony camera protocol and firmware research. |
| [q19032/Sony-firmware-unpacker](https://github.com/q19032/Sony-firmware-unpacker) | Firmware decryption and key derivation research. |
| [DavidBuchanan314/Sony-ILCE-7M4-Linux](https://github.com/DavidBuchanan314/Sony-ILCE-7M4-Linux) | Platform Linux reference source. |
| [Sony ILCE-7M4 OSS & Linux kernel contributors](https://oss.sony.net/Products/Linux/DI/ILCE-7M4_Ver600.html) | Sony ILCE-7M4 Ver. 6.00 open-source kernel release (IPC, DMA, and memory mapping reference). |

---

## License

The rebuild script, JSON patch manifests, and documentation in this repository are licensed under the **[Apache License 2.0](LICENSE)**. This license does not grant permission to use project or contributor names for endorsement, and does not cover original Sony firmware binaries (which remain the property of their respective copyright holders).
