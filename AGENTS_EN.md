# Agent Deployment Guide: Backup to One-Step Full SD Flash

[简体中文](AGENTS.md) | English

This repository publishes public video extension patches for the **Sony ILCE-7M4 (based on official firmware Ver. 6.02)**. Public releases **always use a complete, stock-6.02-based full SD update package (one-step flashing of CP + both AP libraries, with no SSH and no CP-only / AP-SSH split deployment)**.

Users can run `patch/apply.py` offline on a computer at any time. When a user asks an AI agent to assist with camera deployment (partition backup, verifying/building the full SD package, verifier patching, and flashing), the agent MUST follow the exact order below and record actual commands and hashes at every step.

---

## 1. Explain Risks, Confirm Hardware Setup & User Consent

1. **State risks upfront**: Inform the user that write errors, power loss, or mismatched package/trust states can cause boot loops, recording failures, calibration loss, or permanent bricking—even with backups. Confirm the target body is a **spare test camera**, not a production camera.
2. **Read pinned upstream docs first**: Before giving device instructions, read the pinned Erlla commit (`79c3663b1ac4fda98047c2c4f5769b9d60d25920`) documentation covering README, setup, wiring, partition backup, full firmware packaging, and verifier patching (both public and private signing certificates), and verify the local tool checkout matches that exact commit. [Pinned Commit](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) · [Setup](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/docs/setup.md) · [Wiring](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/docs/wiring.md)
3. **Check recovery hardware**: Ask whether the user has a compatible Multi flashing cable, RP2040-Zero boot bridge, working Fastboot host tools/drivers, a fully charged genuine battery, and sufficient offline backup storage:
   - **With Multi hardware (strongly recommended)**: Verify the user can enter the recovery environment on this exact camera, then follow the full hardware-level backup workflow.
   - **Without Multi hardware (proceed only with explicit user confirmation)**: Do NOT refuse outright; clearly explain the permanent-brick and repair risks of lacking hardware recovery, and **ask whether the user explicitly accepts proceeding without Multi hardware**. Continue only after explicit confirmation.
4. **Authorization boundary**: Every device connection and write requires per-session user authorization. Record the camera model/identifier locally only; all physical camera operations are performed manually by the user.

---

## 2. Complete Local Partition Backups & Dual-Copy Verification First

1. Follow the Erlla pinned-commit backup workflow matching the confirmed hardware path:
   - **With Multi hardware**: Back up all eMMC partitions, `boot0`, `boot1`, partition table, and the camera's physical CP NOR.
   - **Without Multi hardware (after explicit risk consent)**: Follow the Erlla workflow for available backups without Multi hardware, and explicitly list uncovered regions (such as physical CP NOR, `boot0`, `boot1`) and recovery limits.
2. Verify backed-up partition names, counts, and byte lengths against the live partition table. Write a local manifest with camera ID, timestamp, sizes, and SHA-256 hashes. Copy the backup to a second offline medium and re-hash every file on the copy. Keep camera identifiers and backups strictly local.
3. Report coverage, verification results, and recovery boundaries to the user. Pause immediately if camera identity is unclear, any hash mismatches, or available backups are incomplete. Under the no-Multi path, do not block solely on missing physical NOR, but reconfirm that the user accepts the recovery limits before proceeding.

---

## 3. Select & Verify the Full SD Package (Choose Source A or B)

Explain the two full SD variants (**Standard `6.03`** vs. **Official-Return `6.01`**, see [CHANGELOG_EN.md](CHANGELOG_EN.md)) and let the user choose both the variant and source:

### Source A: Pre-Built Full SD Release Package (Recommended)

1. Verify the downloaded `BODYDATA.DAT` (must be `757,480,856` bytes), `BODYDATA.DAT.sig`, and `A7M4_updater_public.pem`.
2. Compare all SHA-256 digests against [CHANGELOG_EN.md](CHANGELOG_EN.md) from the same commit, and verify the detached signature with OpenSSL:
   ```sh
   openssl dgst -sha256 -verify A7M4_updater_public.pem -signature BODYDATA.DAT.sig BODYDATA.DAT
   ```
3. Optionally decode and cross-check the inner `nflasha8/CPAPP-B.BIN`, `nflasha15/lib/appFw.so`, and `nflasha15/lib/libmpr.so` SHA-256 digests against `README_EN.md`. Stop on any mismatch—never skip verification.

### Source B: Rebuild & Pack a Full SD Package Offline from Official 6.02

1. Verify the SHA-256 digests of the user's three official 6.02 input files against `README_EN.md` and `patch/*.json` (`source_sha256`). Stop on any mismatch.
2. Rebuild from the repository root and verify all three output SHA-256 digests against `target_sha256`:
   ```sh
   python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
   ```
3. Following the pinned Erlla full-package build documentation, start from the decoded official 6.02 plaintext image, replace `CPAPP-B.BIN` in `dev/nflasha8` and `lib/appFw.so` + `lib/libmpr.so` (as regular files) in `dev/nflasha15`, update the `dev/nflasha5` warm-boot marker (`WBI2 → WBI3`) and `part_image.sum`, set the header version (`6.03` or `6.01`) with recalculated CRC, then re-encrypt and sign the complete `BODYDATA.DAT`. **Never rename raw BIN/SO files to DAT, and do not use split CP-only/SSH deployment.**

---

## 4. Choose Signing Certificate, Patch Verifier & Flash in One Step

1. **Verifier patch (certificate choice first)**: Before guiding the verifier patch, explain **public certificate** vs. **private signing certificate** and wait for the user's explicit choice:
   - **Public certificate**: Uses the shared project/community test key so Releases packages install directly without managing a private key. Because the key is public, a valid signature alone does not prove publisher identity—always cross-check published SHA-256 digests.
   - **Private signing certificate**: User generates their own RSA key pair and signs the full `BODYDATA.DAT` themselves (Source B or re-signing). Higher trust isolation, but the user must safeguard the private key and re-sign future updates.
   After confirmation, follow the pinned Erlla docs to apply the verifier patch.
2. **Pre-flash summary & confirmation**: Present the final full `BODYDATA.DAT` version, size, SHA-256, signature check result, inner three-component hashes, backup manifest, and recovery boundaries. Confirm current firmware version requirements (e.g., `< 6.03` for Standard 6.03), genuine battery charge, and explicit user approval to write.
3. **One-step SD flash & cold-boot verification**:
   - Have the user copy the verified `BODYDATA.DAT` to the root of a freshly formatted spare SD card in Slot 1 and trigger the camera's Software Update menu. Do not interrupt power or remove the card.
   - If any error, hang, or reboot occurs, preserve on-screen details and halt further writes.
   - Once complete, instruct the user to **power off normally → unplug all external power/USB → remove and reinsert the battery for a cold boot**. Check the displayed firmware version, then test with a spare SD card: Extended Format switching, short recording & stop, 3.5K OG playback, custom LUT toggle, and desktop decoding.
   - Remind the user that this full package restores the stock Sony verifier; if **Official-Return `6.01`** was installed, reverting to official Sony `6.02` is done via the normal SD update menu followed by a cold boot.
