package com.a7iv.usbtool.core

import java.nio.ByteBuffer
import java.nio.ByteOrder

data class ElfSymbolLocation(
    val symbol: String,
    val vaddr: Long,
    val fileOffset: Int,
    val size: Int,
)

data class UpdaterLibSpec(
    val fileName: String,
    val expectedOffset: Int,
    val expectedSize: Int,
    val officialFileSha256: String,
    val officialFuncSha256: String,
    val officialEntryHex: String,
)

data class UpdaterLibStatus(
    val fileName: String,
    val fileSha256: String,
    val offset: Int,
    val size: Int,
    val isOfficial: Boolean,
    val isVerifyKeyPatched: Boolean,
    val isSdSignatureBypassed: Boolean = false,
    val isSdVersionBypassed: Boolean = false,
)

/**
 * Pure Kotlin ELF64 Little-Endian AArch64 symbol & updater verifier for ILCE-7M4 6.02 baseline.
 */
object ElfVerifier {
    const val KEY_PATH = "etc/VerificationKey.pem"
    const val VERIFY_KEY_SYMBOL = "_ZN7Updater21SignatureVerification9verifyKeyEPKc"
    const val SD_VERIFY_SIG_SYMBOL = "_ZN7Updater21SignatureVerification15VerifySignatureENS_13verify_info_tEPKc"
    const val SD_VERSION_OK_SYMBOL = "_ZN7Updater21SDUUDConditionChecker11isVersionOKERN10UpdaterAPI22firmware_information_tE"

    // mov w0, #0; ret
    val STUB_RETURN_ZERO: ByteArray = HashUtil.hexToBytes("00008052c0035fd6")
    // mov w0, #1; ret
    val STUB_RETURN_ONE: ByteArray = HashUtil.hexToBytes("20008052c0035fd6")

    // Verified ILCE-7M4 official 6.02 updater library baselines
    val VERIFY_KEY_LIBS: List<UpdaterLibSpec> = listOf(
        UpdaterLibSpec(
            fileName = "libsdfileinputupdaterapi.so",
            expectedOffset = 43432,
            expectedSize = 584,
            officialFileSha256 = "257164d1cdf88757b8c0e2ba08ac47b06c46007410af308b7a8571b442b00cd2",
            officialFuncSha256 = "a927b7070797c5ad895059665422905df175674e557bdbd764ffa653aa6c3bb7",
            officialEntryHex = "fd7bb2a9e00301aa",
        ),
        UpdaterLibSpec(
            fileName = "libseninputupdaterapi.so",
            expectedOffset = 21060,
            expectedSize = 584,
            officialFileSha256 = "3240c3c70aaa645de3af74101cd4fb85263ec478cff830993a5cd4ba0a6bd704",
            officialFuncSha256 = "bd6b29691948841658967af1d8199ad5bb72c1b4e3e40f536bf48389177a9ff1",
            officialEntryHex = "fd7bb2a9e00301aa",
        ),
        UpdaterLibSpec(
            fileName = "libupdaterapi.so",
            expectedOffset = 78628,
            expectedSize = 584,
            officialFileSha256 = "1b334b9fb100601b1f8bc764cd9244bb32c2906101f4b2a8c0bd2e8d684df351",
            officialFuncSha256 = "12ee50c9459b3422eafab96bc83215e0e7cef1e7bc17d3c22bc498ab3d9c3515",
            officialEntryHex = "fd7bb2a9e00301aa",
        ),
        UpdaterLibSpec(
            fileName = "libuudfileinputupdaterapi.so",
            expectedOffset = 38316,
            expectedSize = 584,
            officialFileSha256 = "f8a622fd2b038080cf682b22febe60e379b916f72d8890687b1a6b2109c5182e",
            officialFuncSha256 = "d5b285358774ca5e81a50fbce8feeb2bd5a9494666c9dfef7c0716a98a95b044",
            officialEntryHex = "fd7bb2a9e00301aa",
        ),
    )

    const val SD_VERIFY_SIG_OFFSET = 44016
    const val SD_VERSION_OK_OFFSET = 40916
    const val CHKFIRM_LIB = "libupdatercorecommon.so"
    const val CHKFIRM_ORIG_SHA256 = "b2b066b963a42d96556f811a773579eb16a0358de1b3a9206a1845c0df99bb74"
    const val CHKFIRM_PATCHED_SHA256 = "cfe23b709f1a4feba16642729f39c9bb5f4516caa188fa67a6d31d3c1d833425"
    const val CHKFIRM_SITE1_OFFSET = 53768 // 13008012 -> 13008052
    const val CHKFIRM_SITE2_OFFSET = 53884 // f3c39f5a -> 13008052
    val CHKFIRM_SITE1_ORIG = HashUtil.hexToBytes("13008012")
    val CHKFIRM_SITE2_ORIG = HashUtil.hexToBytes("f3c39f5a")
    val CHKFIRM_SITE_PATCH = HashUtil.hexToBytes("13008052")

    fun findDynsymFunction(elfBytes: ByteArray, symbolName: String): ElfSymbolLocation {
        require(elfBytes.size >= 64) { "ELF 文件过小" }
        require(
            elfBytes[0] == 0x7F.toByte() &&
                elfBytes[1] == 'E'.code.toByte() &&
                elfBytes[2] == 'L'.code.toByte() &&
                elfBytes[3] == 'F'.code.toByte()
        ) { "无效 ELF 魔数" }
        require(elfBytes[4].toInt() == 2 && elfBytes[5].toInt() == 1) { "需要 64 位小端 ELF" }

        val bb = ByteBuffer.wrap(elfBytes).order(ByteOrder.LITTLE_ENDIAN)
        val eMachine = bb.getShort(18).toInt() and 0xFFFF
        require(eMachine == 183) { "需要 EM_AARCH64 (183)，实际为 $eMachine" }

        val ePhoffLong = bb.getLong(32)
        val eShoffLong = bb.getLong(40)
        val ePhentsize = bb.getShort(54).toInt() and 0xFFFF
        val ePhnum = bb.getShort(56).toInt() and 0xFFFF
        val eShentsize = bb.getShort(58).toInt() and 0xFFFF
        val eShnum = bb.getShort(60).toInt() and 0xFFFF
        require(
            ePhoffLong >= 0 && eShoffLong >= 0 &&
                ePhentsize >= 56 && eShentsize >= 64 &&
                ePhoffLong + ePhnum.toLong() * ePhentsize <= elfBytes.size &&
                eShoffLong + eShnum.toLong() * eShentsize <= elfBytes.size
        ) { "ELF 节头或程序头表越界" }
        val ePhoff = ePhoffLong.toInt()
        val eShoff = eShoffLong.toInt()

        // Locate SHT_DYNSYM (11)
        var dynsymOff = -1; var dynsymSize = 0; var dynsymEntSize = 0; var dynstrIdx = -1
        for (i in 0 until eShnum) {
            val sh = eShoff + i * eShentsize
            val shType = bb.getInt(sh + 4)
            if (shType == 11) {
                val offLong = bb.getLong(sh + 24)
                val sizeLong = bb.getLong(sh + 32)
                val entLong = bb.getLong(sh + 56)
                require(offLong >= 0 && sizeLong >= 0 && offLong + sizeLong <= elfBytes.size && entLong in 24..4096) {
                    "ELF .dynsym 节边界异常"
                }
                dynsymOff = offLong.toInt()
                dynsymSize = sizeLong.toInt()
                dynstrIdx = bb.getInt(sh + 40)
                dynsymEntSize = entLong.toInt()
                break
            }
        }
        require(dynsymOff >= 0 && dynstrIdx in 0 until eShnum && dynsymEntSize >= 24) {
            "ELF 缺少有效 .dynsym 节"
        }

        val strSh = eShoff + dynstrIdx * eShentsize
        val dynstrOffLong = bb.getLong(strSh + 24)
        val dynstrSizeLong = bb.getLong(strSh + 32)
        require(dynstrOffLong >= 0 && dynstrSizeLong >= 0 && dynstrOffLong + dynstrSizeLong <= elfBytes.size) {
            "ELF .dynstr 节边界异常"
        }
        val dynstrOff = dynstrOffLong.toInt()
        val dynstrSize = dynstrSizeLong.toInt()

        fun readCString(strOffset: Int): String {
            val start = dynstrOff + strOffset
            if (start < dynstrOff || start >= dynstrOff + dynstrSize) return ""
            var end = start
            while (end < dynstrOff + dynstrSize && elfBytes[end] != 0.toByte()) end++
            return String(elfBytes, start, end - start, Charsets.US_ASCII)
        }

        val matches = mutableListOf<Triple<Long, Int, Int>>()
        var cur = dynsymOff
        while (cur + dynsymEntSize <= dynsymOff + dynsymSize) {
            val stName = bb.getInt(cur)
            val stShndx = bb.getShort(cur + 6).toInt() and 0xFFFF
            val stValue = bb.getLong(cur + 8)
            val stSize = bb.getLong(cur + 16).toInt()
            if (stShndx != 0 && readCString(stName) == symbolName) {
                matches.add(Triple(stValue, stSize, stShndx))
            }
            cur += dynsymEntSize
        }
        require(matches.size == 1) { "符号 $symbolName 期望唯一定义，实际找到 ${matches.size} 个" }
        val (va, symSize, _) = matches[0]
        require(symSize >= 8) { "符号 $symbolName 大小异常: $symSize" }

        // Map VA -> file offset via executable PT_LOAD (p_type == 1, PF_X == 1)
        var mappedOffset = -1
        var hitCount = 0
        for (i in 0 until ePhnum) {
            val ph = ePhoff + i * ePhentsize
            val pType = bb.getInt(ph)
            val pFlags = bb.getInt(ph + 4)
            val pOffset = bb.getLong(ph + 8)
            val pVaddr = bb.getLong(ph + 16)
            val pFilesz = bb.getLong(ph + 32)
            if (pType == 1 && va >= pVaddr && va + symSize <= pVaddr + pFilesz) {
                require((pFlags and 1) != 0) { "符号 $symbolName 不在可执行段内" }
                mappedOffset = (pOffset + (va - pVaddr)).toInt()
                hitCount++
            }
        }
        require(hitCount == 1 && mappedOffset >= 0 && mappedOffset + symSize <= elfBytes.size) {
            "符号 $symbolName 无法唯一映射到可执行 PT_LOAD 段"
        }
        return ElfSymbolLocation(symbolName, va, mappedOffset, symSize)
    }

    fun inspectVerifyKeyLibrary(elfBytes: ByteArray, spec: UpdaterLibSpec): UpdaterLibStatus {
        val loc = findDynsymFunction(elfBytes, VERIFY_KEY_SYMBOL)
        require(loc.fileOffset == spec.expectedOffset && loc.size == spec.expectedSize) {
            "${spec.fileName} 符号偏移/大小与官方 6.02 不符 (got off=${loc.fileOffset}, size=${loc.size})"
        }
        val fnSha = HashUtil.sha256Hex(elfBytes.copyOfRange(loc.fileOffset, loc.fileOffset + loc.size))
        val entry = elfBytes.copyOfRange(loc.fileOffset, loc.fileOffset + 8)
        val isOfficial = fnSha == spec.officialFuncSha256 &&
            entry.contentEquals(HashUtil.hexToBytes(spec.officialEntryHex))
        val isPatched = entry.contentEquals(STUB_RETURN_ZERO)

        var sdSigBypass = false
        var sdVerBypass = false
        if (spec.fileName == "libsdfileinputupdaterapi.so") {
            val sigLoc = findDynsymFunction(elfBytes, SD_VERIFY_SIG_SYMBOL)
            val verLoc = findDynsymFunction(elfBytes, SD_VERSION_OK_SYMBOL)
            require(sigLoc.fileOffset == SD_VERIFY_SIG_OFFSET && verLoc.fileOffset == SD_VERSION_OK_OFFSET) {
                "libsdfileinputupdaterapi.so 门控函数偏移与 6.02 不符"
            }
            sdSigBypass = elfBytes.copyOfRange(SD_VERIFY_SIG_OFFSET, SD_VERIFY_SIG_OFFSET + 8)
                .contentEquals(STUB_RETURN_ZERO)
            sdVerBypass = elfBytes.copyOfRange(SD_VERSION_OK_OFFSET, SD_VERSION_OK_OFFSET + 8)
                .contentEquals(STUB_RETURN_ONE)
        }

        return UpdaterLibStatus(
            fileName = spec.fileName,
            fileSha256 = HashUtil.sha256Hex(elfBytes),
            offset = loc.fileOffset,
            size = loc.size,
            isOfficial = isOfficial,
            isVerifyKeyPatched = isPatched,
            isSdSignatureBypassed = sdSigBypass,
            isSdVersionBypassed = sdVerBypass,
        )
    }

    fun patchVerifyKeyLibrary(elfBytes: ByteArray, spec: UpdaterLibSpec): ByteArray {
        val status = inspectVerifyKeyLibrary(elfBytes, spec)
        if (status.isVerifyKeyPatched) return elfBytes.copyOf()
        require(status.isOfficial) {
            "${spec.fileName} 既非已验证官方 6.02 也非已解锁桩，拒绝修改"
        }
        val patched = elfBytes.copyOf()
        System.arraycopy(STUB_RETURN_ZERO, 0, patched, spec.expectedOffset, 8)
        return patched
    }

    fun patchSdBypass(sdBytes: ByteArray): ByteArray {
        val sdSpec = VERIFY_KEY_LIBS.first { it.fileName == "libsdfileinputupdaterapi.so" }
        val status = inspectVerifyKeyLibrary(sdBytes, sdSpec)
        require(status.isOfficial || status.isVerifyKeyPatched) {
            "libsdfileinputupdaterapi.so 既非官方 6.02 也非已解锁基线，拒绝应用 SD 全放行补丁"
        }
        if (status.isSdSignatureBypassed && status.isSdVersionBypassed) {
            return sdBytes.copyOf()
        }
        val out = sdBytes.copyOf()
        System.arraycopy(STUB_RETURN_ZERO, 0, out, SD_VERIFY_SIG_OFFSET, 8)
        System.arraycopy(STUB_RETURN_ONE, 0, out, SD_VERSION_OK_OFFSET, 8)
        return out
    }

    fun isChkFirmPatched(ccBytes: ByteArray): Boolean {
        val sha = HashUtil.sha256Hex(ccBytes)
        require(sha == CHKFIRM_ORIG_SHA256 || sha == CHKFIRM_PATCHED_SHA256) {
            "libupdatercorecommon.so 哈希与已核官方/补丁基线不符: $sha"
        }
        return sha == CHKFIRM_PATCHED_SHA256
    }

    fun patchChkFirm(ccBytes: ByteArray): ByteArray {
        if (isChkFirmPatched(ccBytes)) return ccBytes.copyOf()
        require(ccBytes.copyOfRange(CHKFIRM_SITE1_OFFSET, CHKFIRM_SITE1_OFFSET + 4).contentEquals(CHKFIRM_SITE1_ORIG))
        require(ccBytes.copyOfRange(CHKFIRM_SITE2_OFFSET, CHKFIRM_SITE2_OFFSET + 4).contentEquals(CHKFIRM_SITE2_ORIG))
        val out = ccBytes.copyOf()
        System.arraycopy(CHKFIRM_SITE_PATCH, 0, out, CHKFIRM_SITE1_OFFSET, 4)
        System.arraycopy(CHKFIRM_SITE_PATCH, 0, out, CHKFIRM_SITE2_OFFSET, 4)
        require(HashUtil.sha256Hex(out) == CHKFIRM_PATCHED_SHA256) { "libupdatercorecommon.so 补丁后哈希校验失败" }
        return out
    }
}
