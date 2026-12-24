package com.a7iv.usbtool.core

import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.min

enum class UpdaterTrustState(val label: String) {
    OFFICIAL("官方原厂校验器"),
    CUSTOM_KEY("自定义公钥信任（已解锁 4 库 verifyKey）"),
    FULL_BYPASS("免签+跨版本全放行（4 点校验补丁）"),
    CUSTOM_KEY_AND_BYPASS("自定义公钥 + 签名版本全放行"),
    UNKNOWN("未知/混合状态（拒绝自动修改）"),
}

data class P1InspectionReport(
    val p1Bytes: Int,
    val p1Sha256: String,
    val fatBytes: Int,
    val modelIdHex: String?,
    val initrdBytes: Int,
    val initrdSha256: String,
    val initrdMd5: String,
    val p1chksumValid: Boolean,
    val keyDerSha256: String,
    val keyPemSha256: String,
    val isOfficialKey: Boolean,
    val trustState: UpdaterTrustState,
    val libraries: List<UpdaterLibStatus>,
    val chkFirmPatched: Boolean,
)

data class P1DiffWindow(
    val offset: Int,
    val length: Int,
    val beforeBytes: ByteArray,
    val afterBytes: ByteArray,
    val beforeSha256: ByteArray,
    val afterSha256: ByteArray,
) {
    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is P1DiffWindow) return false
        return offset == other.offset &&
            length == other.length &&
            beforeBytes.contentEquals(other.beforeBytes) &&
            afterBytes.contentEquals(other.afterBytes) &&
            beforeSha256.contentEquals(other.beforeSha256) &&
            afterSha256.contentEquals(other.afterSha256)
    }

    override fun hashCode(): Int {
        var result = offset
        result = 31 * result + length
        result = 31 * result + beforeBytes.contentHashCode()
        result = 31 * result + afterBytes.contentHashCode()
        result = 31 * result + beforeSha256.contentHashCode()
        result = 31 * result + afterSha256.contentHashCode()
        return result
    }
}

data class P1PatchPlan(
    val modeLabel: String,
    val beforeReport: P1InspectionReport,
    val afterReport: P1InspectionReport,
    val originalP1: ByteArray,
    val candidateP1: ByteArray,
    val windows: List<P1DiffWindow>,
    val changedBytes: Int,
    val noChange: Boolean,
) {
    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is P1PatchPlan) return false
        return modeLabel == other.modeLabel &&
            beforeReport == other.beforeReport &&
            afterReport == other.afterReport &&
            originalP1.contentEquals(other.originalP1) &&
            candidateP1.contentEquals(other.candidateP1) &&
            windows == other.windows &&
            changedBytes == other.changedBytes &&
            noChange == other.noChange
    }

    override fun hashCode(): Int {
        var result = modeLabel.hashCode()
        result = 31 * result + beforeReport.hashCode()
        result = 31 * result + afterReport.hashCode()
        result = 31 * result + originalP1.contentHashCode()
        result = 31 * result + candidateP1.contentHashCode()
        result = 31 * result + windows.hashCode()
        result = 31 * result + changedBytes
        result = 31 * result + noChange.hashCode()
        return result
    }
}

/**
 * High-level ILCE-7M4 p1 (/dev/cnflasha1) updater verifier inspector & patch planner.
 */
class P1Patcher(
    private val sqfs: SquashFsBridge,
    private val workDir: File,
) {
    companion object {
        const val MAX_WINDOW_BYTES = 16384
        const val MAX_WINDOWS = 768
        const val MAX_STAGE_BYTES = 24 * 1024 * 1024
        const val EXPECTED_MODEL_ID_LE = 0x01030081 // ILCE-7M4

        private val REQUIRED_INITRD_FILES = listOf(
            ElfVerifier.KEY_PATH,
            "usr/lib/libsdfileinputupdaterapi.so",
            "usr/lib/libseninputupdaterapi.so",
            "usr/lib/libupdaterapi.so",
            "usr/lib/libuudfileinputupdaterapi.so",
            "usr/lib/libupdatercorecommon.so",
        )
    }

    fun inspect(p1Bytes: ByteArray): P1InspectionReport {
        require(p1Bytes.size == FatVolume.P1_PARTITION_BYTES || p1Bytes.size == FatVolume.P1_FAT_BYTES) {
            "不支持的 p1 镜像长度: ${p1Bytes.size}（期望 ${FatVolume.P1_PARTITION_BYTES} 或 ${FatVolume.P1_FAT_BYTES}）"
        }
        val fat = FatVolume(p1Bytes)
        require(fat.fatVolumeBytes == FatVolume.P1_FAT_BYTES) {
            "FAT 卷大小与 A7IV p1 不符: ${fat.fatVolumeBytes}"
        }

        val dat2 = fat.findEntryOrNull("dat2")?.let { fat.readFile("dat2") }
        val modelHex = if (dat2 != null && dat2.size == 4) {
            val id = ByteBuffer.wrap(dat2).order(ByteOrder.LITTLE_ENDIAN).int
            require(id == EXPECTED_MODEL_ID_LE) {
                String.format("机型标识 dat2 不匹配: 0x%08X（仅支持 ILCE-7M4 0x01030081）", id)
            }
            String.format("%08x", id)
        } else {
            null
        }

        val vmlinux = fat.readFile("boot/vmlinux.bin")
        val initrd = fat.readFile("boot/initrd.img")
        val p1chksum = fat.readFile("p1chksum")
        val expectedChecksum = (
            HashUtil.md5Hex(vmlinux) + "  ./boot/vmlinux.bin\n" +
                HashUtil.md5Hex(initrd) + "  ./boot/initrd.img\n"
            ).toByteArray(Charsets.US_ASCII)
        val checksumOk = p1chksum.contentEquals(expectedChecksum)

        val tmpInitrd = File(workDir, "inspect_initrd_${System.nanoTime()}.img")
        workDir.mkdirs()
        try {
            tmpInitrd.writeBytes(initrd)
            val members = sqfs.readFiles(tmpInitrd, REQUIRED_INITRD_FILES)
            val keyInfo = PublicKeyUtil.parseRsa2048Pem(members.getValue(ElfVerifier.KEY_PATH))
            val libStatuses = ElfVerifier.VERIFY_KEY_LIBS.map { spec ->
                ElfVerifier.inspectVerifyKeyLibrary(members.getValue("usr/lib/${spec.fileName}"), spec)
            }
            val chkPatched = ElfVerifier.isChkFirmPatched(members.getValue("usr/lib/${ElfVerifier.CHKFIRM_LIB}"))

            val allOfficialLibs = libStatuses.all { it.isOfficial }
            val allVerifyKeyPatched = libStatuses.all { it.isVerifyKeyPatched }
            val sd = libStatuses.first { it.fileName == "libsdfileinputupdaterapi.so" }
            val fullBypass = sd.isSdSignatureBypassed && sd.isSdVersionBypassed && chkPatched
            val isOfficialKey = keyInfo.derSha256 == PublicKeyUtil.OFFICIAL_SONY_DER_SHA256

            val state = when {
                isOfficialKey && allOfficialLibs && !sd.isSdSignatureBypassed && !sd.isSdVersionBypassed && !chkPatched ->
                    UpdaterTrustState.OFFICIAL
                !isOfficialKey && allVerifyKeyPatched && !sd.isSdSignatureBypassed && !sd.isSdVersionBypassed && !chkPatched ->
                    UpdaterTrustState.CUSTOM_KEY
                isOfficialKey && allOfficialLibs && fullBypass ->
                    UpdaterTrustState.FULL_BYPASS
                !isOfficialKey && allVerifyKeyPatched && fullBypass ->
                    UpdaterTrustState.CUSTOM_KEY_AND_BYPASS
                else -> UpdaterTrustState.UNKNOWN
            }

            return P1InspectionReport(
                p1Bytes = p1Bytes.size,
                p1Sha256 = HashUtil.sha256Hex(p1Bytes),
                fatBytes = fat.fatVolumeBytes,
                modelIdHex = modelHex,
                initrdBytes = initrd.size,
                initrdSha256 = HashUtil.sha256Hex(initrd),
                initrdMd5 = HashUtil.md5Hex(initrd),
                p1chksumValid = checksumOk,
                keyDerSha256 = keyInfo.derSha256,
                keyPemSha256 = keyInfo.pemSha256,
                isOfficialKey = isOfficialKey,
                trustState = state,
                libraries = libStatuses,
                chkFirmPatched = chkPatched,
            )
        } finally {
            tmpInitrd.delete()
        }
    }

    /**
     * Patches p1 to trust a user-specified RSA-2048 PEM public key (patches 4 verifyKey stubs + replaces VerificationKey.pem).
     */
    fun prepareCustomPublicKey(originalP1: ByteArray, publicPemBytes: ByteArray): P1PatchPlan {
        require(originalP1.size == FatVolume.P1_PARTITION_BYTES) {
            "写入目标必须为完整 25,100,288 字节 /dev/cnflasha1 分区"
        }
        val keyInfo = PublicKeyUtil.parseRsa2048Pem(publicPemBytes)
        require(keyInfo.derSha256 != PublicKeyUtil.OFFICIAL_SONY_DER_SHA256) {
            "请勿使用官方索尼公钥执行自定义解锁，如需回官方请使用“还原官方备份”功能"
        }

        val before = inspect(originalP1)
        require(before.p1chksumValid) { "当前 p1 的 p1chksum 校验失败，拒绝修改" }
        require(
            before.trustState == UpdaterTrustState.OFFICIAL ||
                before.trustState == UpdaterTrustState.CUSTOM_KEY ||
                before.trustState == UpdaterTrustState.FULL_BYPASS ||
                before.trustState == UpdaterTrustState.CUSTOM_KEY_AND_BYPASS
        ) {
            "当前更新器处于未审核状态 (${before.trustState.label})，拒绝修改"
        }

        if (before.keyDerSha256 == keyInfo.derSha256 && before.libraries.all { it.isVerifyKeyPatched }) {
            return P1PatchPlan("自定义公钥信任（无需变更）", before, before, originalP1, originalP1.copyOf(), emptyList(), 0, true)
        }

        val fat = FatVolume(originalP1)
        val oldInitrd = fat.readFile("boot/initrd.img")
        val srcFile = File(workDir, "src_initrd_${System.nanoTime()}.img")
        val dstFile = File(workDir, "dst_initrd_${System.nanoTime()}.img")
        workDir.mkdirs()
        try {
            srcFile.writeBytes(oldInitrd)
            val members = sqfs.readFiles(srcFile, REQUIRED_INITRD_FILES)
            val replacements = linkedMapOf<String, ByteArray>()
            replacements[ElfVerifier.KEY_PATH] = keyInfo.normalizedPem
            for (spec in ElfVerifier.VERIFY_KEY_LIBS) {
                val path = "usr/lib/${spec.fileName}"
                replacements[path] = ElfVerifier.patchVerifyKeyLibrary(members.getValue(path), spec)
            }
            sqfs.patchInitrd(srcFile, dstFile, replacements)
            val newInitrd = dstFile.readBytes()
            return buildInPlacePlan("自定义公钥信任 (${keyInfo.derSha256.take(12)})", originalP1, before, newInitrd)
        } finally {
            srcFile.delete()
            dstFile.delete()
        }
    }

    /**
     * Patches p1 with 4-site signature & version bypass (preserves existing public key and verifyKey state).
     */
    fun prepareFullBypass(originalP1: ByteArray): P1PatchPlan {
        require(originalP1.size == FatVolume.P1_PARTITION_BYTES) {
            "写入目标必须为完整 25,100,288 字节 /dev/cnflasha1 分区"
        }
        val before = inspect(originalP1)
        require(before.p1chksumValid) { "当前 p1 的 p1chksum 校验失败，拒绝修改" }
        require(before.trustState != UpdaterTrustState.UNKNOWN) { "当前更新器状态未审核，拒绝修改" }

        if (before.trustState == UpdaterTrustState.FULL_BYPASS ||
            before.trustState == UpdaterTrustState.CUSTOM_KEY_AND_BYPASS
        ) {
            return P1PatchPlan("签名+版本全放行（无需变更）", before, before, originalP1, originalP1.copyOf(), emptyList(), 0, true)
        }

        val fat = FatVolume(originalP1)
        val oldInitrd = fat.readFile("boot/initrd.img")
        val srcFile = File(workDir, "src_bypass_${System.nanoTime()}.img")
        val dstFile = File(workDir, "dst_bypass_${System.nanoTime()}.img")
        workDir.mkdirs()
        try {
            srcFile.writeBytes(oldInitrd)
            val members = sqfs.readFiles(srcFile, REQUIRED_INITRD_FILES)
            val sdPath = "usr/lib/libsdfileinputupdaterapi.so"
            val ccPath = "usr/lib/${ElfVerifier.CHKFIRM_LIB}"
            val replacements = linkedMapOf(
                sdPath to ElfVerifier.patchSdBypass(members.getValue(sdPath)),
                ccPath to ElfVerifier.patchChkFirm(members.getValue(ccPath)),
            )
            sqfs.patchInitrd(srcFile, dstFile, replacements)
            val newInitrd = dstFile.readBytes()
            return buildInPlacePlan("免签+跨版本全放行", originalP1, before, newInitrd)
        } finally {
            srcFile.delete()
            dstFile.delete()
        }
    }

    /**
     * Restores p1 from either a full 25,100,288 B p1 backup image or a standalone initrd.img backup.
     */
    fun prepareRestore(currentP1: ByteArray, backupBytes: ByteArray): P1PatchPlan {
        require(currentP1.size == FatVolume.P1_PARTITION_BYTES) {
            "当前 p1 镜像长度异常: ${currentP1.size}"
        }
        val before = inspect(currentP1)
        return when {
            backupBytes.size == FatVolume.P1_PARTITION_BYTES || backupBytes.size == FatVolume.P1_FAT_BYTES -> {
                val backupReport = inspect(backupBytes)
                require(backupReport.p1chksumValid && backupReport.trustState != UpdaterTrustState.UNKNOWN) {
                    "备份 p1 镜像校验未通过 (${backupReport.trustState.label})"
                }
                val currentFat = FatVolume(currentP1)
                val backupFat = FatVolume(backupBytes)
                val currentOther = currentFat.listAllFileHashes(HashUtil::sha256Hex)
                    .filterKeys { it != "boot/initrd.img" && it != "p1chksum" }
                val backupOther = backupFat.listAllFileHashes(HashUtil::sha256Hex)
                    .filterKeys { it != "boot/initrd.img" && it != "p1chksum" }
                require(currentOther == backupOther) {
                    "备份 p1 中非 initrd 文件（如 vmlinux.bin）与当前相机不一致，拒绝原地替换"
                }
                val backupInitrd = backupFat.readFile("boot/initrd.img")
                buildInPlacePlan(
                    "从 p1 备份还原 (${backupReport.trustState.label})",
                    currentP1,
                    before,
                    backupInitrd,
                    allowRebuildChecksum = true,
                )
            }
            backupBytes.size >= 96 && backupBytes.copyOfRange(0, 4).contentEquals("hsqs".toByteArray()) -> {
                buildInPlacePlan(
                    "从 initrd.img 备份还原",
                    currentP1,
                    before,
                    backupBytes,
                    allowRebuildChecksum = true,
                )
            }
            else -> throw IllegalArgumentException("无法识别备份文件格式（支持完整 p1.bin 或 SquashFS initrd.img）")
        }
    }

    private fun buildInPlacePlan(
        label: String,
        originalP1: ByteArray,
        before: P1InspectionReport,
        newInitrd: ByteArray,
        allowRebuildChecksum: Boolean = false,
    ): P1PatchPlan {
        val fat = FatVolume(originalP1)
        val oldInitrd = fat.readFile("boot/initrd.img")
        val oldChksum = fat.readFile("p1chksum")
        if (oldInitrd.contentEquals(newInitrd) && before.p1chksumValid) {
            return P1PatchPlan("$label（无需变更）", before, before, originalP1, originalP1.copyOf(), emptyList(), 0, true)
        }

        val newChksum: ByteArray = if (allowRebuildChecksum && !before.p1chksumValid) {
            val vmlinux = fat.readFile("boot/vmlinux.bin")
            (
                HashUtil.md5Hex(vmlinux) + "  ./boot/vmlinux.bin\n" +
                    HashUtil.md5Hex(newInitrd) + "  ./boot/initrd.img\n"
                ).toByteArray(Charsets.US_ASCII)
        } else {
            val oldMd5Str = HashUtil.md5Hex(oldInitrd)
            val newMd5Str = HashUtil.md5Hex(newInitrd)
            val oldSumStr = oldChksum.toString(Charsets.US_ASCII)
            require(oldSumStr.windowed(oldMd5Str.length).count { it == oldMd5Str } == 1) {
                "p1chksum 中旧 initrd MD5 出现次数非 1"
            }
            val rebuilt = oldSumStr.replace(oldMd5Str, newMd5Str).toByteArray(Charsets.US_ASCII)
            require(rebuilt.size == oldChksum.size)
            rebuilt
        }

        val candidate = originalP1.copyOf()
        val spans = mutableListOf<DiskSpan>()
        spans += fat.replaceFileInPlace(candidate, "boot/initrd.img", newInitrd, "initrd")
        spans += fat.replaceFileInPlace(candidate, "p1chksum", newChksum, "p1chksum")
        val sortedSpans = mergeAndVerifySpans(originalP1, candidate, spans)

        val after = inspect(candidate)
        require(after.p1chksumValid) { "重建后 p1chksum 校验失败" }
        require(after.trustState != UpdaterTrustState.UNKNOWN) {
            "目标 initrd 处于未审核状态 (${after.trustState.label})，拒绝写入"
        }

        // Verify all other FAT files & partition tail are strictly unchanged
        val beforeFiles = fat.listAllFileHashes(HashUtil::sha256Hex)
            .filterKeys { it != "boot/initrd.img" && it != "p1chksum" }
        val afterFiles = FatVolume(candidate).listAllFileHashes(HashUtil::sha256Hex)
            .filterKeys { it != "boot/initrd.img" && it != "p1chksum" }
        require(beforeFiles == afterFiles) { "检测到 initrd/p1chksum 之外的 FAT 文件被修改" }
        require(
            originalP1.copyOfRange(FatVolume.P1_FAT_BYTES, originalP1.size)
                .contentEquals(candidate.copyOfRange(FatVolume.P1_FAT_BYTES, candidate.size))
        ) { "检测到 p1 分区尾部数据被修改" }

        val windows = buildDiffWindows(originalP1, candidate, sortedSpans)
        var changed = 0
        for (i in originalP1.indices) if (originalP1[i] != candidate[i]) changed++

        return P1PatchPlan(
            modeLabel = label,
            beforeReport = before,
            afterReport = after,
            originalP1 = originalP1,
            candidateP1 = candidate,
            windows = windows,
            changedBytes = changed,
            noChange = windows.isEmpty(),
        )
    }

    private fun mergeAndVerifySpans(
        original: ByteArray,
        candidate: ByteArray,
        spans: List<DiskSpan>,
    ): List<DiskSpan> {
        val sorted = spans.sortedBy { it.offset }
        val merged = mutableListOf<DiskSpan>()
        for (s in sorted) {
            if (merged.isNotEmpty() && merged.last().offset + merged.last().length == s.offset) {
                val prev = merged.removeAt(merged.lastIndex)
                merged.add(DiskSpan(prev.offset, prev.length + s.length, "${prev.purpose}+${s.purpose}"))
            } else {
                merged.add(s)
            }
        }
        var cursor = 0
        for (s in merged) {
            require(s.offset >= cursor && s.offset + s.length <= FatVolume.P1_FAT_BYTES) {
                "FAT 修改区间重叠或越界"
            }
            for (i in cursor until s.offset) {
                require(original[i] == candidate[i]) { "允许区间之外存在未登记修改 @ $i" }
            }
            cursor = s.offset + s.length
        }
        for (i in cursor until original.size) {
            require(original[i] == candidate[i]) { "允许区间尾部之外存在未登记修改 @ $i" }
        }
        return merged
    }

    private fun buildDiffWindows(
        original: ByteArray,
        candidate: ByteArray,
        spans: List<DiskSpan>,
    ): List<P1DiffWindow> {
        val out = mutableListOf<P1DiffWindow>()
        var stageBytes = 0
        for (s in spans) {
            var off = s.offset
            val end = s.offset + s.length
            while (off < end) {
                val len = min(MAX_WINDOW_BYTES, end - off)
                val bef = original.copyOfRange(off, off + len)
                val aft = candidate.copyOfRange(off, off + len)
                if (!bef.contentEquals(aft)) {
                    stageBytes += len * 2
                    require(out.size < MAX_WINDOWS && stageBytes <= MAX_STAGE_BYTES) {
                        "差异窗口超出相机写入器安全上限 (windows=${out.size + 1}, stage=$stageBytes)"
                    }
                    out.add(
                        P1DiffWindow(
                            offset = off,
                            length = len,
                            beforeBytes = bef,
                            afterBytes = aft,
                            beforeSha256 = HashUtil.sha256(bef),
                            afterSha256 = HashUtil.sha256(aft),
                        )
                    )
                }
                off += len
            }
        }
        return out
    }
}
