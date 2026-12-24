package com.a7iv.usbtool.worker

import com.a7iv.usbtool.core.HashUtil
import com.a7iv.usbtool.core.P1DiffWindow
import com.a7iv.usbtool.core.VersionBcd
import com.a7iv.usbtool.usb.JiritsuClient
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import java.security.SecureRandom
import kotlin.math.min

data class PartitionInfo(
    val name: String,
    val major: Int,
    val minor: Int,
    val sizeBytes: Long,
    val mountPoint: String?,
    val mountReadWrite: Boolean,
    val description: String,
)

data class KeyBackupResolution(
    val targets: List<String>,
    val missingLabels: List<String>,
)

data class CameraWorkerStatus(
    val euid: Long,
    val workerPid: Long,
    val tmpfsAvailBytes: Long,
    val dat4Version: String?,
    val dat4Hex: String?,
    val p1Mounted: Boolean,
    val p1Bytes: Long,
)

data class DumpToSdResult(
    val partition: String,
    val sdPath: String,
    val totalBytes: Long,
    val sha256: String,
    val mountedTemporarily: Boolean,
)

data class UsbReadbackResult(
    val partition: String,
    val totalBytes: Long,
    val sha256: String,
    val cameraHashMatched: Boolean,
)

data class Dat4WriteResult(
    val oldVersion: String,
    val newVersion: String,
    val noChange: Boolean,
)

data class P1CommitResult(
    val beforeSha256: String,
    val afterSha256: String,
    val writeCalls: Long,
    val writeBytes: Long,
    val rollback: Long,
)

/**
 * Host-side RPC client communicating with the precompiled AArch64 camera worker over Jiritsu.
 * Patches the single A7IVBT01 BootConfig slot in libJit_template.so without any runtime compiler.
 */
class WorkerClient private constructor(
    private val jiritsu: JiritsuClient,
    private val nonce: ByteArray,
    val jobDir: String,
    val initialStatus: CameraWorkerStatus,
) : Closeable {

    companion object {
        private val BOOT_CFG_MAGIC = "A7IVBT01".toByteArray(Charsets.US_ASCII)
        private val LAUNCH_MAGIC = "A7IVLN01".toByteArray(Charsets.US_ASCII)
        private val READY_MAGIC = "A7IVRD01".toByteArray(Charsets.US_ASCII)
        private val REQ_MAGIC = "A7IVRQ01".toByteArray(Charsets.US_ASCII)
        private val REQ_END_MAGIC = "A7IVEND1".toByteArray(Charsets.US_ASCII)
        private val RESP_MAGIC = "A7IVRS01".toByteArray(Charsets.US_ASCII)
        private val PROG_MAGIC = "A7IVPR01".toByteArray(Charsets.US_ASCII)

        private const val LIB_PATH = "/tmp/jiritsu/libJit.so"
        private const val LAUNCH_SIZE = 104
        private const val READY_SIZE = 96
        private const val REQ_SIZE = 256
        private const val RESP_SIZE = 192
        private const val PROG_SIZE = 48
        private const val READ_CHUNK = 256 * 1024

        private const val OP_PING = 1
        private const val OP_LIST_PARTITIONS = 2
        private const val OP_READ_BLOCK = 3
        private const val OP_HASH_BLOCK = 4
        private const val OP_WRITE_DAT4 = 6
        private const val OP_P1_COMMIT = 7
        private const val OP_DUMP_TO_SD = 8
        private const val OP_EXIT = 99

        fun patchBootstrapTemplate(
            templateBytes: ByteArray,
            nonce: ByteArray,
            jobDir: String,
            idleTimeoutSec: Long = 600L,
        ): ByteArray {
            require(nonce.size == 16)
            require(jobDir.startsWith("/tmp_wbshd/") && jobDir.length < 56)
            require(idleTimeoutSec in 1L..3600L)
            val nonceHex = HashUtil.toHex(nonce)
            val timeoutStr = idleTimeoutSec.toString()
            val slotOffset = findSingleMagic(templateBytes, BOOT_CFG_MAGIC)
            val patched = templateBytes.copyOf()
            val bb = ByteBuffer.wrap(patched, slotOffset, 128).order(ByteOrder.LITTLE_ENDIAN)
            bb.put(BOOT_CFG_MAGIC)
            bb.put(nonce)
            val dirBytes = jobDir.toByteArray(Charsets.US_ASCII)
            bb.put(dirBytes)
            repeat(56 - dirBytes.size) { bb.put(0) }
            val hexBytes = nonceHex.toByteArray(Charsets.US_ASCII)
            bb.put(hexBytes)
            repeat(36 - hexBytes.size) { bb.put(0) }
            val toutBytes = timeoutStr.toByteArray(Charsets.US_ASCII)
            bb.put(toutBytes)
            repeat(12 - toutBytes.size) { bb.put(0) }
            return patched
        }

        internal fun encodeRpcReq(
            nonce: ByteArray,
            seq: Int,
            op: Int,
            offset: Long = 0L,
            length: Long = 0L,
            target: String = "",
            shaA: ByteArray = ByteArray(32),
            shaB: ByteArray = ByteArray(32),
            shaC: ByteArray = ByteArray(32),
            flags: Long = 0L,
        ): ByteArray {
            require(nonce.size == 16)
            val reqBuf = ByteArray(REQ_SIZE)
            val bb = ByteBuffer.wrap(reqBuf).order(ByteOrder.LITTLE_ENDIAN)
            bb.put(REQ_MAGIC)           // 0..8
            bb.put(nonce)               // 8..24
            bb.putInt(seq)              // 24..28
            bb.putInt(op)               // 28..32
            bb.putLong(offset)          // 32..40
            bb.putLong(length)          // 40..48
            val tgt = target.toByteArray(Charsets.US_ASCII)
            require(tgt.size < 64)
            bb.put(tgt)                 // 48..112
            bb.position(48 + 64)        // 112: sha_a[32]
            bb.put(shaA, 0, min(shaA.size, 32))
            bb.position(48 + 64 + 32)   // 144: sha_b[32]
            bb.put(shaB, 0, min(shaB.size, 32))
            bb.position(48 + 64 + 64)   // 176: sha_c[32]
            bb.put(shaC, 0, min(shaC.size, 32))
            bb.position(48 + 64 + 96)   // 208: flags (u64)
            bb.putLong(flags)
            bb.position(248)            // 248..256: end_magic trailer
            bb.put(REQ_END_MAGIC)
            return reqBuf
        }

        internal fun isOwnStaleLibrary(bytes: ByteArray): Boolean {
            if (bytes.size < 128 || bytes.size > JiritsuClient.MAX_UPLOAD_BYTES) return false
            if (bytes[0] != 0x7F.toByte() || bytes[1] != 'E'.code.toByte() ||
                bytes[2] != 'L'.code.toByte() || bytes[3] != 'F'.code.toByte()
            ) return false
            return try {
                findSingleMagic(bytes, BOOT_CFG_MAGIC) >= 0
            } catch (_: Throwable) {
                false
            }
        }

        private fun findSingleMagic(haystack: ByteArray, needle: ByteArray): Int {
            var found = -1
            outer@ for (i in 0..(haystack.size - needle.size)) {
                for (j in needle.indices) {
                    if (haystack[i + j] != needle[j]) continue@outer
                }
                require(found < 0) { "模板 libJit.so 存在多个 BootConfig 槽位" }
                found = i
            }
            require(found >= 0) { "模板 libJit.so 缺少 A7IVBT01 BootConfig 槽位" }
            return found
        }

        fun bootstrap(
            jiritsu: JiritsuClient,
            templateBytes: ByteArray,
            onLog: (String) -> Unit = {},
        ): WorkerClient {
            // Check /tmp/jbusy before touching /tmp/jiritsu/libJit.so
            if (jiritsu.readFile("/tmp/jbusy", maxBytes = 64) != null) {
                throw IllegalStateException("检测到 /tmp/jbusy 存在，相机当前繁忙，拒绝加载工作器")
            }
            val existingLib = jiritsu.readFile(LIB_PATH, maxBytes = 65536)
            if (existingLib != null) {
                if (isOwnStaleLibrary(existingLib)) {
                    onLog("检测到本工具上次残留的 libJit.so (${existingLib.size} B)，正在安全清理...")
                    jiritsu.deleteFile(LIB_PATH)
                    check(jiritsu.readFile(LIB_PATH, maxBytes = 64) == null) {
                        "清理残留 /tmp/jiritsu/libJit.so 失败，请拔电池冷重启后重试"
                    }
                } else {
                    onLog("检测到非本工具的残留 /tmp/jiritsu/libJit.so (${existingLib.size} B)，拒绝覆盖")
                    throw IllegalStateException("服务分区已有第三方残留 /tmp/jiritsu/libJit.so，请拔电池冷重启后重试")
                }
            }

            val nonce = ByteArray(16).also { SecureRandom().nextBytes(it) }
            val nonceHex = HashUtil.toHex(nonce)
            val jobDir = "/tmp_wbshd/a7t_$nonceHex"
            val libBytes = patchBootstrapTemplate(templateBytes, nonce, jobDir, 600L)
            require(libBytes.size <= JiritsuClient.MAX_UPLOAD_BYTES)

            onLog("正在上传相机侧工作器 (${libBytes.size} B)...")
            jiritsu.writeFile(LIB_PATH, libBytes)

            val launchRaw = pollFile(jiritsu, "$jobDir/launch", LAUNCH_SIZE, 15_000L)
            val lbb = ByteBuffer.wrap(launchRaw).order(ByteOrder.LITTLE_ENDIAN)
            val lMagic = ByteArray(8).also { lbb.get(it) }
            val lNonce = ByteArray(16).also { lbb.get(it) }
            val lVer = lbb.long
            val lPhase = lbb.long
            val lErr = lbb.long
            val lEuid = lbb.long
            val lLoaderPid = lbb.long
            val lCleanup = lbb.long
            require(lMagic.contentEquals(LAUNCH_MAGIC) && lNonce.contentEquals(nonce)) {
                "launch 记录身份不匹配"
            }
            require(lVer == 1L && lPhase == 3L && lErr == 0L && lEuid == 0L && lCleanup == 0L) {
                "工作器引导失败 (phase=$lPhase, err=$lErr, euid=$lEuid, cleanup=$lCleanup)"
            }

            val readyRaw = pollFile(jiritsu, "$jobDir/ready", READY_SIZE, 15_000L)
            val rbb = ByteBuffer.wrap(readyRaw).order(ByteOrder.LITTLE_ENDIAN)
            val rMagic = ByteArray(8).also { rbb.get(it) }
            val rNonce = ByteArray(16).also { rbb.get(it) }
            val rVer = rbb.long
            val rErr = rbb.long
            val rEuid = rbb.long
            val rPid = rbb.long
            val rPpid = rbb.long
            val rLoaderPid = rbb.long
            val rFsAvail = rbb.long
            val dat4 = ByteArray(2).also { rbb.get(it) }
            val dat4Ok = rbb.get().toInt() != 0
            val p1Mounted = rbb.get().toInt() != 0
            rbb.position(rbb.position() + 4)
            val p1Bytes = rbb.long
            require(rMagic.contentEquals(READY_MAGIC) && rNonce.contentEquals(nonce)) {
                "ready 记录身份不匹配"
            }
            require(rVer == 1L && rErr == 0L && rEuid == 0L && rPpid == 1L && rLoaderPid == lLoaderPid) {
                "工作器就绪校验失败 (err=$rErr, euid=$rEuid, ppid=$rPpid)"
            }

            val status = CameraWorkerStatus(
                euid = rEuid,
                workerPid = rPid,
                tmpfsAvailBytes = rFsAvail,
                dat4Version = if (dat4Ok) VersionBcd.decode(dat4) else null,
                dat4Hex = if (dat4Ok) VersionBcd.toHex(dat4) else null,
                p1Mounted = p1Mounted,
                p1Bytes = p1Bytes,
            )
            onLog("工作器就绪 (PID=$rPid, EUID=$rEuid, 版本=${status.dat4Version ?: "未知"}, tmpfs=${rFsAvail / 1048576} MiB)")
            return WorkerClient(jiritsu, nonce, jobDir, status)
        }

        private fun pollFile(jiritsu: JiritsuClient, path: String, expectedSize: Int, timeoutMs: Long): ByteArray {
            val deadline = System.currentTimeMillis() + timeoutMs
            while (System.currentTimeMillis() < deadline) {
                val data = jiritsu.readFile(path, maxBytes = expectedSize + 64)
                if (data != null) {
                    require(data.size == expectedSize) { "轮询文件 $path 长度不符 (${data.size} != $expectedSize)" }
                    return data
                }
                Thread.sleep(60)
            }
            throw IllegalStateException("等待相机文件超时: $path")
        }

        fun describePartition(name: String, mountPoint: String?): String {
            if (name == "nflasha" || name == "cnflasha") return "整片 eMMC 用户区（约 1.82 GiB）"
            if (name == "nflashaB0") return "eMMC 硬件引导分区 Boot0"
            if (name == "nflashaB1") return "eMMC 硬件引导分区 Boot1"
            val suffix = when {
                name.startsWith("cnflasha") -> name.removePrefix("cnflasha")
                name.startsWith("nflasha") -> name.removePrefix("nflasha")
                else -> null
            }
            return when (suffix) {
                "1" -> "p1 更新器引导分区 (initrd / 校验器)"
                "2" -> "p2 机身设置与版本号 (/setting/updater/dat4)"
                "3" -> "p3 AP 内核与系统镜像 (/system)"
                "7" -> "p7 初始根文件系统"
                "8" -> "p8 CP 协处理器固件 (/cp)"
                "10" -> "p10 临时/配置区 (/tmp, /etc, /var)"
                "11" -> "p11 运行日志分区 (/log)"
                "12" -> "p12 证书与 LUT 分区 (/cert)"
                "15" -> "p15 主根文件系统 (/usr, appFw.so)"
                "18" -> "p18 镜头数据分区 (/lens)"
                else -> mountPoint?.let { "挂载点 $it" } ?: "eMMC 分区"
            }
        }

        fun resolveKeyBackupTargets(partitions: List<PartitionInfo>): KeyBackupResolution {
            val available = partitions.map { it.name }.toSet()
            val requiredSpecs = listOf(
                "p1" to listOf("cnflasha1", "nflasha1"),
                "p2" to listOf("cnflasha2", "nflasha2"),
                "p8" to listOf("cnflasha8", "nflasha8"),
            )
            val targets = mutableListOf<String>()
            val missing = mutableListOf<String>()
            for ((label, candidates) in requiredSpecs) {
                val matched = candidates.firstOrNull { it in available }
                if (matched != null) {
                    targets += matched
                } else {
                    missing += "$label (${candidates.joinToString("/")})"
                }
            }
            return KeyBackupResolution(targets = targets, missingLabels = missing)
        }

        fun parsePartitionManifest(text: String): List<PartitionInfo> {
            val parts = text.split("===MOUNTINFO===")
            val partLines = parts.getOrNull(0).orEmpty().lines()
            val mountLines = parts.getOrNull(1).orEmpty().lines()

            // Map major:minor -> (mountPoint, isRw)
            val mountMap = mutableMapOf<String, Pair<String, Boolean>>()
            for (line in mountLines) {
                val cols = line.trim().split(Regex("\\s+"))
                if (cols.size >= 6) {
                    val devNo = cols[2]
                    val mp = cols[4]
                    val opts = cols[5].split(",")
                    val rw = "rw" in opts
                    mountMap[devNo] = Pair(mp, rw)
                }
            }

            val list = mutableListOf<PartitionInfo>()
            for (line in partLines) {
                val cols = line.trim().split(Regex("\\s+"))
                if (cols.size == 4 && cols[0].all { it.isDigit() }) {
                    val major = cols[0].toInt()
                    val minor = cols[1].toInt()
                    val blocksKb = cols[2].toLong()
                    val name = cols[3]
                    if (name.startsWith("nflasha") || name.startsWith("cnflasha")) {
                        val mount = mountMap["$major:$minor"]
                        list.add(
                            PartitionInfo(
                                name = name,
                                major = major,
                                minor = minor,
                                sizeBytes = blocksKb * 1024L,
                                mountPoint = mount?.first,
                                mountReadWrite = mount?.second ?: false,
                                description = describePartition(name, mount?.first),
                            )
                        )
                    }
                }
            }
            return list
        }
    }

    private var nextSeq: Int = 1
    private var closed: Boolean = false

    private data class RpcResponse(
        val seq: Int,
        val op: Int,
        val error: Long,
        val dataLen: Long,
        val totalSize: Long,
        val extra1: Long,
        val extra2: Long,
        val rollback: Long,
        val flags: Long,
        val shaA: ByteArray,
        val shaB: ByteArray,
    )

    private fun callRpc(
        op: Int,
        offset: Long = 0L,
        length: Long = 0L,
        target: String = "",
        shaA: ByteArray = ByteArray(0),
        shaB: ByteArray = ByteArray(0),
        shaC: ByteArray = ByteArray(0),
        flags: Long = 0L,
        timeoutMs: Long = 60_000L,
        onProgressPoll: ((Long, Long, Int) -> Unit)? = null,
    ): RpcResponse {
        check(!closed) { "WorkerClient 已关闭" }
        val seq = nextSeq
        val reqBuf = encodeRpcReq(nonce, seq, op, offset, length, target, shaA, shaB, shaC, flags)

        // Clear any stale response (e.g. a previous seq=0 rejection) before submitting the new request
        try {
            jiritsu.deleteFile("$jobDir/resp")
        } catch (_: Throwable) {
        }
        jiritsu.writeFile("$jobDir/req", reqBuf)
        nextSeq = seq + 1

        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val raw = jiritsu.readFile("$jobDir/resp", maxBytes = RESP_SIZE + 16)
            if (raw != null && raw.size == RESP_SIZE) {
                val rbb = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN)
                val magic = ByteArray(8).also { rbb.get(it) }
                val rNonce = ByteArray(16).also { rbb.get(it) }
                val rSeq = rbb.int
                val rOp = rbb.int
                if (magic.contentEquals(RESP_MAGIC) && rNonce.contentEquals(nonce)) {
                    if (rSeq == seq) {
                        val err = rbb.long
                        val dataLen = rbb.long
                        val totalSize = rbb.long
                        val extra1 = rbb.long
                        val extra2 = rbb.long
                        val rollback = rbb.long
                        val rFlags = rbb.long
                        val rShaA = ByteArray(32).also { rbb.get(it) }
                        val rShaB = ByteArray(32).also { rbb.get(it) }
                        return RpcResponse(rSeq, rOp, err, dataLen, totalSize, extra1, extra2, rollback, rFlags, rShaA, rShaB)
                    } else if (rSeq == 0) {
                        val err = rbb.long
                        throw IllegalStateException("相机工作器拒绝了不完整的 RPC 请求 (op=$op, seq=$seq, errno=$err)")
                    }
                }
            }
            if (onProgressPoll != null) {
                val prRaw = try {
                    jiritsu.readFile("$jobDir/progress", maxBytes = PROG_SIZE + 16)
                } catch (_: Throwable) {
                    null
                }
                if (prRaw != null && prRaw.size == PROG_SIZE) {
                    val pbb = ByteBuffer.wrap(prRaw).order(ByteOrder.LITTLE_ENDIAN)
                    val pm = ByteArray(8).also { pbb.get(it) }
                    val pSeq = pbb.int
                    val pStage = pbb.int
                    val pDone = pbb.long
                    val pTotal = pbb.long
                    if (pm.contentEquals(PROG_MAGIC) && pSeq == seq) {
                        onProgressPoll(pDone, pTotal, pStage)
                    }
                }
                Thread.sleep(250)
            } else {
                Thread.sleep(30)
            }
        }
        throw IllegalStateException("RPC 命令超时 (op=$op, seq=$seq)")
    }

    fun ping(): CameraWorkerStatus {
        val r = callRpc(OP_PING)
        require(r.error == 0L) { "OP_PING 失败 (errno=${r.error})" }
        val dat4Ok = (r.flags and 1L) != 0L
        val d4 = r.shaA.copyOfRange(0, 2)
        return CameraWorkerStatus(
            euid = r.extra2,
            workerPid = initialStatus.workerPid,
            tmpfsAvailBytes = r.extra1,
            dat4Version = if (dat4Ok) VersionBcd.decode(d4) else null,
            dat4Hex = if (dat4Ok) VersionBcd.toHex(d4) else null,
            p1Mounted = (r.flags and 2L) == 0L,
            p1Bytes = r.totalSize,
        )
    }

    fun listPartitions(): List<PartitionInfo> {
        val r = callRpc(OP_LIST_PARTITIONS)
        require(r.error == 0L) { "读取分区列表失败 (errno=${r.error})" }
        val data = jiritsu.readFile("$jobDir/out.bin", maxBytes = r.dataLen.toInt() + 64)
            ?: throw IllegalStateException("未能读取分区列表输出文件")
        require(HashUtil.sha256(data).contentEquals(r.shaA)) { "分区列表输出校验失败" }
        return parsePartitionManifest(data.toString(Charsets.UTF_8))
    }

    /**
     * Fast direct Flash -> Camera SD card partition backup (USB only dispatches RPC & polls progress).
     */
    fun dumpPartitionToSd(
        partitionName: String,
        onProgress: (doneBytes: Long, totalBytes: Long, stage: Int) -> Unit = { _, _, _ -> },
    ): DumpToSdResult {
        val r = callRpc(
            op = OP_DUMP_TO_SD,
            target = partitionName,
            timeoutMs = 15 * 60 * 1000L, // up to 15 min for full 1.8 GiB eMMC
            onProgressPoll = onProgress,
        )
        if (r.error != 0L) {
            val diag = if (r.dataLen in 1L..2048L) {
                try {
                    jiritsu.readFile("$jobDir/out.bin", maxBytes = r.dataLen.toInt() + 32)
                        ?.toString(Charsets.UTF_8)?.trim()?.takeIf { it.isNotEmpty() }
                } catch (_: Throwable) {
                    null
                }
            } else {
                null
            }
            val detail = diag?.let { " [探测详情: $it]" } ?: ""
            if ((r.flags and 0x10L) != 0L) {
                throw IllegalStateException(
                    "检测到 exFAT 格式存储卡，但 A7IV Linux 内核仅原生支持挂载 FAT32 (vfat)，请换用 FAT32 卡或改用 USB 读回手机$detail"
                )
            }
            if (r.error == -19L) {
                throw IllegalStateException("相机未检测到可写 SD/CFexpress 卡（请确认卡槽已插卡且未写保护）$detail")
            }
            if (r.error == -28L) {
                throw IllegalStateException("SD 卡剩余空间不足，无法保存 $partitionName 备份$detail")
            }
            if (r.error == -30L) {
                throw IllegalStateException("SD 卡处于只读状态（请检查卡侧写保护开关）$detail")
            }
            throw IllegalStateException("SD 卡直写备份 $partitionName 失败 (errno=${r.error})$detail")
        }
        val sdPath = if (r.dataLen > 0) {
            jiritsu.readFile("$jobDir/out.bin", maxBytes = r.dataLen.toInt() + 32)
                ?.toString(Charsets.UTF_8) ?: "SD:/A7IV_BACKUP/$partitionName.bin"
        } else {
            "SD:/A7IV_BACKUP/$partitionName.bin"
        }
        val shaHex = HashUtil.toHex(r.shaA)
        return DumpToSdResult(
            partition = partitionName,
            sdPath = sdPath,
            totalBytes = r.totalSize,
            sha256 = shaHex,
            mountedTemporarily = (r.flags == 2L),
        )
    }

    /**
     * Streams a partition directly to phone storage over USB in 256 KB chunks with per-chunk SHA-256
     * plus a final full on-camera SHA-256 cross-check.
     */
    fun readPartitionToStream(
        partitionName: String,
        output: OutputStream,
        onProgress: (doneBytes: Long, totalBytes: Long) -> Unit = { _, _ -> },
    ): UsbReadbackResult {
        val md = MessageDigest.getInstance("SHA-256")
        var offset = 0L
        var total = -1L
        while (total < 0L || offset < total) {
            val r = callRpc(
                op = OP_READ_BLOCK,
                offset = offset,
                length = READ_CHUNK.toLong(),
                target = partitionName,
            )
            require(r.error == 0L) { "读取分区 $partitionName @ $offset 失败 (errno=${r.error})" }
            if (total < 0L) total = r.totalSize
            val chunk = jiritsu.readFile("$jobDir/out.bin", maxBytes = r.dataLen.toInt() + 64)
                ?: throw IllegalStateException("未能读取数据块 @ $offset")
            require(chunk.size.toLong() == r.dataLen) { "数据块长度不符 (${chunk.size} != ${r.dataLen})" }
            require(HashUtil.sha256(chunk).contentEquals(r.shaA)) { "数据块 SHA-256 校验失败 @ $offset" }
            output.write(chunk)
            md.update(chunk)
            offset += chunk.size
            onProgress(offset, total)
        }
        output.flush()
        val hostDigest = md.digest()
        val hashResp = callRpc(op = OP_HASH_BLOCK, target = partitionName, timeoutMs = 120_000L)
        require(hashResp.error == 0L) { "相机侧整分区校验失败 (errno=${hashResp.error})" }
        val matched = hostDigest.contentEquals(hashResp.shaA)
        require(matched) { "手机读回 SHA-256 与相机实时哈希不一致，已拒绝使用该镜像" }
        return UsbReadbackResult(
            partition = partitionName,
            totalBytes = total,
            sha256 = HashUtil.toHex(hostDigest),
            cameraHashMatched = true,
        )
    }

    fun readPartitionBytes(
        partitionName: String,
        onProgress: (doneBytes: Long, totalBytes: Long) -> Unit = { _, _ -> },
    ): Pair<ByteArray, UsbReadbackResult> {
        val baos = ByteArrayOutputStream()
        val res = readPartitionToStream(partitionName, baos, onProgress)
        return Pair(baos.toByteArray(), res)
    }

    fun writeDat4Version(expectedCurrentVersion: String, targetVersion: String): Dat4WriteResult {
        val oldBytes = VersionBcd.encode(expectedCurrentVersion)
        val newBytes = VersionBcd.encode(targetVersion)
        val payload = byteArrayOf(oldBytes[0], oldBytes[1], newBytes[0], newBytes[1])
        val r = callRpc(op = OP_WRITE_DAT4, shaA = payload)
        if (r.error == -84L) {
            throw IllegalStateException("相机当前 dat4 版本与预期($expectedCurrentVersion)不一致，已拒绝写入")
        }
        require(r.error == 0L) { "修改 /setting/updater/dat4 失败 (errno=${r.error})" }
        val rbVersion = VersionBcd.decode(r.shaA.copyOfRange(2, 4))
        require(rbVersion == targetVersion) { "写后回读版本($rbVersion)与目标($targetVersion)不符" }
        return Dat4WriteResult(
            oldVersion = expectedCurrentVersion,
            newVersion = rbVersion,
            noChange = (r.flags == 1L),
        )
    }

    fun commitP1Windows(
        originalP1: ByteArray,
        candidateP1: ByteArray,
        windows: List<P1DiffWindow>,
        onProgress: (step: String, done: Int, total: Int) -> Unit = { _, _, _ -> },
    ): P1CommitResult {
        require(windows.isNotEmpty()) { "无差异窗口需要提交" }
        val tableBuf = ByteArray(windows.size * 80)
        val tbb = ByteBuffer.wrap(tableBuf).order(ByteOrder.LITTLE_ENDIAN)
        var stageBytes = 0L

        for ((idx, w) in windows.withIndex()) {
            tbb.putLong(w.offset.toLong())
            tbb.putLong(w.length.toLong())
            tbb.put(w.beforeSha256)
            tbb.put(w.afterSha256)
            val pkt = ByteArray(w.length * 2)
            System.arraycopy(w.beforeBytes, 0, pkt, 0, w.length)
            System.arraycopy(w.afterBytes, 0, pkt, w.length, w.length)
            stageBytes += pkt.size
            val wPath = String.format("%s/w%04d", jobDir, idx)
            jiritsu.writeFile(wPath, pkt)
            val rb = jiritsu.readFile(wPath, maxBytes = pkt.size + 16)
            require(rb != null && rb.contentEquals(pkt)) { "暂存窗口 w%04d 回读校验失败".format(idx) }
            onProgress("暂存差异窗口", idx + 1, windows.size)
        }

        val tablePath = "$jobDir/p1_table"
        jiritsu.writeFile(tablePath, tableBuf)
        val tableRb = jiritsu.readFile(tablePath, maxBytes = tableBuf.size + 16)
        require(tableRb != null && tableRb.contentEquals(tableBuf)) { "p1_table 回读校验失败" }

        onProgress("原子提交并全盘校验 /dev/cnflasha1", windows.size, windows.size)
        val tableSha = HashUtil.sha256(tableBuf)
        val beforeSha = HashUtil.sha256(originalP1)
        val afterSha = HashUtil.sha256(candidateP1)

        val r = callRpc(
            op = OP_P1_COMMIT,
            offset = windows.size.toLong(),
            length = stageBytes,
            shaA = tableSha,
            shaB = beforeSha,
            shaC = afterSha,
            timeoutMs = 180_000L,
        )
        if (r.error != 0L) {
            val rbMsg = when (r.rollback) {
                1L -> "已自动回滚并核对回原分区哈希"
                2L -> "警告：自动回滚未完全确认，请勿断电并立即核查"
                else -> "未执行物理写入"
            }
            throw IllegalStateException("p1 提交失败 (errno=${r.error}，$rbMsg)")
        }
        require(r.shaB.contentEquals(afterSha)) { "相机写后全分区哈希与目标不符" }
        return P1CommitResult(
            beforeSha256 = HashUtil.toHex(r.shaA),
            afterSha256 = HashUtil.toHex(r.shaB),
            writeCalls = r.extra1,
            writeBytes = r.extra2,
            rollback = r.rollback,
        )
    }

    override fun close() {
        if (closed) return
        try {
            callRpc(OP_EXIT, timeoutMs = 5_000L)
        } catch (_: Throwable) {
        } finally {
            closed = true
            jiritsu.unmountIfMounted()
        }
    }
}
