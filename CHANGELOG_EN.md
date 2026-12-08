# Release Notes

[简体中文](CHANGELOG.md) | English

## Two Full SD Package Options for First-Time Installation

Every public release is delivered as a **complete SD update package built from official Sony Ver. 6.02 (one-step flashing of CP firmware + both AP libraries, without SSH)**. Releases and distribution channels provide two standalone full SD packages for first-time installation:

1. **Standard (`6.03`)**: Package header and installed camera version display the release version (`6.03`), with stock boot, authentication, and verifier components.
2. **Official-Return (fixed `6.01`)**: Contains byte-identical CP and AP feature components as the Standard build, but displays version `6.01` and restores the stock Sony update verifier so the camera can later install unmodified official Sony `6.02` via the normal SD update menu (requires a camera that still enters the update menu).

Both packages carry independent SHA-256 digests and detached signatures (`BODYDATA.DAT.sig`). Offline verification and spare-camera testing are tracked separately; an Official-Return variant is marked verified only after a spare body confirms the displayed version, extensions, stock verifier, and a complete return update to official Sony `6.02` with cold boot.

---

## XAVC 6.03-beta2 (2026-12-08, Pre-release · Open-SSH Debug Variant)

Targets **Sony α7 IV (ILCE-7M4) official firmware Ver. 6.02**. Merges two stability fix sets on top of `v6.03`, updates the classified `patch/*.json` manifests, and adds the bilingual [Technical Architecture & Implementation Roadmap](TECHNICAL_ROADMAP_EN.md).

> [!CAUTION]
> **Open-SSH Debug Variant Notice**: The full SD package attached to the `v6.03-beta2` GitHub Pre-release (`BODYDATA-6.03-beta2-ssh.DAT`) is an **Open-SSH debug build with persistent root SSH / SFTP enabled** (port `22`, username `service`, password `123456`, e.g. `ssh service@<camera-ip>`), strictly intended for developer testing on **spare test cameras**. Do NOT use on production cameras or untrusted networks. Verify SHA-256 and the detached signature, then rename to `BODYDATA.DAT` before flashing. For a non-SSH build, reconstruct the three components from official 6.02 via `patch/apply.py` and repackage offline.

### Open-SSH Debug Package Checksums (Offline Signature & 125 Partition/TAR CRCs Passed)

| Release Asset | Size | SHA-256 |
| --- | ---: | --- |
| **`BODYDATA-6.03-beta2-ssh.DAT`** (Open-SSH `6.03`) | `757,480,856` B | `9d559872d5216ed0f86e454948ca8faf1681213e2c6f12734e620157cf0e4d83` |
| **`BODYDATA-6.03-beta2-ssh.DAT.sig`** | `256` B | `9994c4d2cf4da688f8e18ef2d60bbabc65dd58477facc1d8a8e0f13f15fa47b3` |
| **`A7M4_updater_public.pem`** | `451` B | `c39f3d878e129bbac87ad346182df754d7dd99d80c35c38bbb6517e37ca8e449` |

### Key Fixes

1. **Breathing Compensation / Zoom Rect Reconfiguration Fix (CP `SplitEE`)**: Populates SplitEE L2 main descriptors during runtime geometry reconfiguration so Focus Breathing Compensation and zoom rect changes work cleanly in `0x5002` extended formats.
2. **Photo Mode / Direct-Rec Isolation & S-Log3 Tail-Frame Drain Fix (AP + CP)**:
   - Explicitly disables Extended Format and Log Shooting in Photo mode and Direct Rec (pressing REC from Photo mode), preventing Movie extensions from leaking into still-mode paths.
   - Preserves the `0x4000` extended tag across the Movie-to-Still `pre-0x3003` transition and lazily restores the extended profile before `0x4063/0x40A2` and `0x40A3` are sent, eliminating transient APS-C crop glitches during mode switches.
   - Holds VFX MLUT routing via per-frame `a9` state across draining S-Log3 tail frames so final frames never flash flat/ungraded when stopping or exiting S-Log3.

### Core Component Checksums (Fully Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `a9431ae69b98137afbb41ef093c16783433edaba8b0b884ca3c1a9c74a75c437` | `1018` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `e7565081344ea1dfe4928bbda8d13f26114363b99c68e54a54fa3a50ca87dca2` | `814` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

- **Offline Verification**: Passed CP Unicorn regression (including Breathing Compensation L2 rect reconfig and VFX MLUT tail-frame drain), AP Unicorn & dual-ASLR QEMU regression (including Photo mode and Direct-Rec isolation), Hook VA/section budget audit, and byte-for-byte `patch/apply.py` rebuild.

---

## XAVC 6.03 (2026-12-05, Initial Public Release)

Targets **Sony α7 IV (ILCE-7M4) official firmware Ver. 6.02**. Includes the three extended recording formats (XAVC HS 4K Full / XAVC HS 3.5K OG / XAVC S 3.5K HD), extended-format bad-pixel mapping, and native custom 3D-LUT support.

### Release Package Verification (Offline Signature & Partition CRCs Passed; Full-Package Device Install Pending)

| Variant | Size | `BODYDATA.DAT` SHA-256 | `BODYDATA.DAT.sig` SHA-256 |
| --- | ---: | --- | --- |
| **Standard `6.03`** | `757,480,856` B | `c6e66ff4feb84244cbce186eed3384cfa4a93f06adedbe314ec93180ea348ada` | `f485d5bf89ac97457a911eab564b9fa0789071966acf72fbab2290d3cb9b0f63` |
| **Official-Return `6.01`** | `757,480,856` B | `0dfd1867e381675e7da92b9423db3612054c03550c3bf68a1ea731212157543b` | `13cb611743168ca33996f2172fca1b610e80932b55f236cb14a789b79ba852a7` |

- **Signature Algorithm**: `RSA-2048 / PKCS#1 v1.5 / SHA-256` (both embedded DAT signature and detached `.sig` verified offline).
- **Public Verification Key (`A7M4_updater_public.pem`)**:
  - PEM SHA-256: `c39f3d878e129bbac87ad346182df754d7dd99d80c35c38bbb6517e37ca8e449`
  - DER SPKI SHA-256: `eed3fd52e3adc60ef13b584bc0b50345ee96639be81efa02e0031a6eccc65e76`
- **Inner Core Components (identical in both packages and byte-equal to `patch/apply.py` outputs)**:
  - `CPAPP-B.BIN`: `10bdecdd989b7ff0aa0f8f43c538ac2b23d73668f9742257814fe25e94c63476`
  - `lib/appFw.so`: `7c7a85ba94e6a59ffd7f72c09dcab0bff8b1625a525e21040e78cb0dabb5e6cc`
  - `lib/libmpr.so`: `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

### Verification Status

| Area | Verified (Dev Hardware / Offline) | Pending Verification |
| --- | --- | --- |
| **Offline Rebuild & Full Packaging** | All three components rebuild byte-for-byte from official 6.02; both full SD packages pass embedded/detached signature checks and all 125 partition/TAR CRCs offline | Spare-body full SD installation, cold-boot recording checks, and `6.01 → official 6.02` return test |
| **XAVC HS 4K Full** | Decodable UHD HEVC clips (including 270-frame dark sample); dual-screen live view, half-press AF, S-Log3 dual-gamut, and LUT monitoring | Independent 59.94p/50p exposure cadence, quantified horizontal FOV vs. stock FF 4K30, long-recording stability |
| **XAVC HS 3.5K OG** | `3456×2304` recording, native 3:2 in-camera playback, `<VideoLayout>` XML sync, 65×31 full-height Focus Map, 3:2 EVF framing, and rear LCD touch-tracking frame | Updated proxy aspect ratio check, auto-return to rear LCD after stop, long-recording stability |
| **XAVC S 3.5K HD** | All three recording settings (50M 4:2:2 10-bit / 50M 4:2:0 8-bit / 25M 4:2:0 8-bit) recording & playback | Long-recording stability |
| **Extended Bad-Pixel Mapping** | Zero over-threshold fixed hot pixels across 270 dark frames at ISO 3200 in 4K Full and 3.5K HD | Dedicated 3.5K OG dark-frame stats; live refresh after in-camera Pixel Mapping |
| **Native Custom 3D-LUT** | `.cube` import, S-Log3 Base ISO 800, recording/monitoring split, MP4 `SONYBCUB` embedding, direct-output user LUT luminance (identity slope `0.996`, ASTIA MAE `0.43%`), cold-boot auto-restore for PPLUT & Log Display LUT; PPLUT `S-Gamut3` user-slot gamut mapping verified offline | Live color-chart comparison for the PPLUT `S-Gamut3` user slot |

See feature guides for shooting instructions, test conditions, and patch locations: [Extended Format](features/en/extended-format.md) · [4K Full](features/en/4k-full.md) · [Open Gate](features/en/open-gate.md) · [3.5K HD](features/en/3k5-hd.md) · [Bad Pixels](features/en/bad-pixels.md) · [Custom LUT](features/en/custom-lut.md).
