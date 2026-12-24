package com.a7iv.usbtool.usb

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.min

class SenserProtocolException(message: String, cause: Throwable? = null) : IOException(message, cause)

class JiritsuStatusException(val status: Int, message: String) :
    IOException(String.format("%s (status=0x%08X)", message, status))

enum class AuthDigestMode { FIRST4, KEYAPPEND }

/**
 * Sony Senser USB authentication handshake (MSC -> Service switch & Service session auth).
 */
class SenserAuth(private val transport: UsbTransport) {

    companion object {
        const val AUTH_PACKET_SIZE = 516
        const val AUTH_CMD_CHALLENGE = 1
        const val AUTH_CMD_RESPONSE = 3
        const val AUTH_CMD_COMPLETE = 5

        // START_SENSER: req=1, val=0x37FF, idx=0xD7AA
        const val START_REQ = 1
        const val START_VAL = 0x37FF
        const val START_IDX = 0xD7AA

        // STOP_SENSER: req=1, val=0xC800, idx=0x2855
        const val STOP_REQ = 1
        const val STOP_VAL = 0xC800
        const val STOP_IDX = 0x2855
    }

    fun start() {
        try {
            transport.vendorControlOut(START_REQ, START_VAL, START_IDX)
        } catch (_: UsbTransferException) {
            // Stalled START_SENSER is tolerated on Sony cameras per PMCA-RE evidence
        }
    }

    fun stop() {
        try {
            transport.vendorControlOut(STOP_REQ, STOP_VAL, STOP_IDX)
        } catch (_: UsbTransferException) {
            // Tolerated on disconnect / teardown
        }
    }

    fun authenticateWithFallback(primary: AuthDigestMode): AuthDigestMode {
        val alternate = if (primary == AuthDigestMode.FIRST4) AuthDigestMode.KEYAPPEND else AuthDigestMode.FIRST4
        var lastError: Throwable? = null
        for ((idx, mode) in listOf(primary, alternate).withIndex()) {
            try {
                start()
                authenticate(mode)
                return mode
            } catch (e: UsbTransferException) {
                // Do NOT send STOP_SENSER on raw USB stall/rc=-1 (on an already-open 054C:0336
                // service session, STOP_SENSER triggers an unintended camera reboot).
                throw SenserProtocolException(
                    "Senser USB 传输失败 (${e.message})；若相机停留在上次未关闭的服务模式，请拔线手动重启相机回 MSC 模式后再连",
                    e
                )
            } catch (e: Throwable) {
                lastError = e
                if (idx == 0) stop()
            }
        }
        throw SenserProtocolException("Senser 认证失败 (${lastError?.message})", lastError)
    }

    fun authenticate(mode: AuthDigestMode) {
        for (round in 0 until 3) {
            val (ret, challenge) = sendAuthPacket(AUTH_CMD_CHALLENGE)
            if (ret != 2 && ret != 8) {
                throw SenserProtocolException("认证第 ${round + 1} 轮挑战响应异常: ret=$ret")
            }
            val useSha1 = (ret == 2)
            val digestInput = when (mode) {
                AuthDigestMode.KEYAPPEND -> {
                    val key = if (useSha1) SenserCrypto.SENSER_KEYS_SHA1[round] else SenserCrypto.SENSER_KEYS_SHA256[round]
                    challenge + key
                }
                AuthDigestMode.FIRST4 -> challenge.copyOfRange(0, 4)
            }
            val digest = if (useSha1) SenserCrypto.sha1Faulty(digestInput) else SenserCrypto.sha256(digestInput)
            val respBody = ByteArray(1 + digest.size)
            respBody[0] = 1
            System.arraycopy(digest, 0, respBody, 1, digest.size)
            val (ret2, _) = sendAuthPacket(AUTH_CMD_RESPONSE, respBody)
            if (ret2 != 4) {
                throw SenserProtocolException("认证第 ${round + 1} 轮摘要被拒: ret=$ret2")
            }
        }
        val (ret3, completeData) = sendAuthPacket(AUTH_CMD_COMPLETE)
        if (ret3 != 6) {
            throw SenserProtocolException("认证完成帧异常: ret=$ret3")
        }
        if (completeData.isEmpty() || completeData[0] != 1.toByte()) {
            val code = if (completeData.isEmpty()) -1 else (completeData[0].toInt() and 0xFF)
            throw SenserProtocolException(String.format("Senser 认证返回错误码 0x%02X", code))
        }
    }

    private fun sendAuthPacket(cmd: Int, data: ByteArray = ByteArray(0)): Pair<Int, ByteArray> {
        val pkt = ByteArray(AUTH_PACKET_SIZE)
        val invCmd = cmd.inv() and 0xFFFF
        pkt[0] = (invCmd ushr 8).toByte()
        pkt[1] = (invCmd and 0xFF).toByte()
        pkt[2] = 0
        pkt[3] = 0
        System.arraycopy(data, 0, pkt, 4, min(data.size, 512))
        transport.bulkWrite(pkt)

        val resp = readExact(AUTH_PACKET_SIZE)
        val rcmd = ((resp[0].toInt() and 0xFF) shl 8) or (resp[1].toInt() and 0xFF)
        val salt = ((resp[2].toInt() and 0xFF) shl 8) or (resp[3].toInt() and 0xFF)
        val ret = ((rcmd.inv() and 0xFFFF) - salt) and 0xFFFF
        return Pair(ret, resp.copyOfRange(4, AUTH_PACKET_SIZE))
    }

    private fun readExact(size: Int): ByteArray {
        val out = ByteArray(size)
        var got = 0
        var emptyReads = 0
        while (got < size) {
            val chunk = transport.bulkRead(size - got)
            if (chunk.isEmpty()) {
                if (++emptyReads > 4) throw SenserProtocolException("认证响应超时/空读 ($got/$size)")
                continue
            }
            emptyReads = 0
            if (got + chunk.size > size) {
                throw SenserProtocolException("认证响应溢出 (${got + chunk.size} > $size)")
            }
            System.arraycopy(chunk, 0, out, got, chunk.size)
            got += chunk.size
        }
        return out
    }
}

/**
 * Framed Sony Senser command channel (12-byte little-endian header + payload).
 * Handles multi-part 1 MB frames and Android ZLP-safe 512B-aligned reads.
 */
class SenserWire(private val transport: UsbTransport) {

    companion object {
        const val HEADER_SIZE = 12
        const val MAX_PART = 1048576 // 1 MiB per Senser continuation part
        const val READ_CHUNK = 16384 // 16 KiB Android-friendly USB bulk IN chunk
        const val USB_PACKET = 512

        const val PFUNC_PRODUCT_INFO = 0x10
        const val PFUNC_ADJUST = 0x40
    }

    private var sequence: Int = 1
    var healthy: Boolean = true
        private set

    fun send(
        pfunc: Int,
        payload: ByteArray,
        maxResponseBytes: Int = 4 * 1024 * 1024,
        timeoutMs: Int = 15000,
    ): Pair<Int, ByteArray> {
        if (!healthy) {
            throw SenserProtocolException("USB 传输状态异常，已中止后续命令")
        }
        require(payload.isNotEmpty() && payload.size <= 65536) {
            "Senser 请求载荷超出范围: ${payload.size}"
        }
        try {
            val packet = ByteArray(HEADER_SIZE + payload.size)
            ByteBuffer.wrap(packet).order(ByteOrder.LITTLE_ENDIAN).apply {
                putInt(payload.size)
                putShort(pfunc.toShort())
                putShort(sequence.toShort())
                put(0) // version
                put(0) // micon
                put(0) // offset
                put(0) // status
            }
            System.arraycopy(payload, 0, packet, HEADER_SIZE, payload.size)
            val sent = transport.bulkWrite(packet, timeoutMs)
            if (sent != packet.size) {
                throw SenserProtocolException("命令写入不完整 ($sent/${packet.size})")
            }

            val out = ByteArrayOutputStream()
            var totalExpected = -1
            var statusCode = 0

            while (true) {
                val hdrBytes = readHeader(timeoutMs)
                val bb = ByteBuffer.wrap(hdrBytes).order(ByteOrder.LITTLE_ENDIAN)
                val size = bb.int
                val rFunc = bb.short.toInt() and 0xFFFF
                val rSeq = bb.short.toInt() and 0xFFFF
                val version = bb.get().toInt() and 0xFF
                val micon = bb.get().toInt() and 0xFF
                val offset = bb.get().toInt() and 0xFF
                val response = bb.get().toInt() and 0xFF

                if (rFunc != pfunc || rSeq != sequence || micon != 0 || offset != 0) {
                    throw SenserProtocolException(
                        String.format(
                            "Senser 响应头不匹配: func=0x%X(want 0x%X) seq=%d(want %d)",
                            rFunc, pfunc, rSeq, sequence
                        )
                    )
                }
                if (version != 0 && version != 3) {
                    throw SenserProtocolException("未知 Senser 响应版本: $version")
                }
                if (totalExpected < 0) {
                    if (size < 0 || size > maxResponseBytes) {
                        throw SenserProtocolException("Senser 响应长度越界: $size (max=$maxResponseBytes)")
                    }
                    totalExpected = size
                    statusCode = response
                } else {
                    if (size != totalExpected - out.size() || response != statusCode) {
                        throw SenserProtocolException("Senser 续传帧长度或状态突变")
                    }
                }

                val partLen = min(size, MAX_PART)
                var partGot = 0
                var emptyReads = 0
                while (partGot < partLen) {
                    val want = min(partLen - partGot, READ_CHUNK)
                    val aligned = ((want + USB_PACKET - 1) / USB_PACKET) * USB_PACKET
                    val chunk = transport.bulkRead(aligned, timeoutMs)
                    if (chunk.isEmpty()) {
                        if (++emptyReads > 6) {
                            throw SenserProtocolException("Senser 读数据停滞 (${out.size() + partGot}/$totalExpected)")
                        }
                        continue
                    }
                    if (chunk.size > want) {
                        throw SenserProtocolException("Senser 读数据溢出 (${chunk.size} > $want)")
                    }
                    emptyReads = 0
                    out.write(chunk)
                    partGot += chunk.size
                }
                if (out.size() >= totalExpected) {
                    break
                }
            }

            sequence = if (sequence >= 0xFFFF) 1 else (sequence + 1)
            return Pair(statusCode, out.toByteArray())
        } catch (e: Throwable) {
            healthy = false
            throw e
        }
    }

    private fun readHeader(timeoutMs: Int): ByteArray {
        val buf = ByteArray(HEADER_SIZE)
        var got = 0
        var emptyReads = 0
        while (got < HEADER_SIZE) {
            val chunk = transport.bulkRead(HEADER_SIZE - got, timeoutMs)
            if (chunk.isEmpty()) {
                if (++emptyReads > 6) {
                    throw SenserProtocolException("等待 Senser 响应头空读超时")
                }
                continue
            }
            emptyReads = 0
            if (got + chunk.size > HEADER_SIZE) {
                throw SenserProtocolException("Senser 响应头过长: ${got + chunk.size}")
            }
            System.arraycopy(chunk, 0, buf, got, chunk.size)
            got += chunk.size
        }
        return buf
    }
}

/**
 * High-level Sony Jiritsu (category 0x1001) file channel with lazy JIRITSU_MOUNT support.
 */
class JiritsuClient(private val wire: SenserWire) {

    companion object {
        const val CATEGORY_JIRITSU = 0x1001
        const val CMD_MOUNT = 0x4002
        const val CMD_SET_FILE_PATH = 0x400F
        const val CMD_SET_FILE2 = 0x4010
        const val CMD_GET_FILE2 = 0x4011
        const val CMD_FILE_DELETE2 = 0x4012

        const val ST_OK = 0x00000000
        const val ST_NO_MOUNT = 0x10000004
        const val ST_NO_FILE = 0x10000006
        const val ST_BUSY = 0x10000011

        const val MAX_UPLOAD_BYTES = 65520
    }

    var mountedBySession: Boolean = false
        private set

    fun readProductInfoHasp(): ByteArray {
        val req = ByteBuffer.allocate(5).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(0)
            .putShort(31)
            .put(0)
            .array()
        val (resp, data) = wire.send(SenserWire.PFUNC_PRODUCT_INFO, req, maxResponseBytes = 256)
        if (resp != 1 || data.size != 88) {
            throw SenserProtocolException("ProductInfo HASP 响应非预期 A7IV 88 字节 (resp=$resp, len=${data.size})")
        }
        return data
    }

    fun adjust(category: Int, command: Int, body: ByteArray = ByteArray(0), maxResponseBytes: Int = 65536): ByteArray {
        val req = ByteArray(4 + body.size)
        req[0] = (category and 0xFF).toByte()
        req[1] = ((category ushr 8) and 0xFF).toByte()
        req[2] = (command and 0xFF).toByte()
        req[3] = ((command ushr 8) and 0xFF).toByte()
        System.arraycopy(body, 0, req, 4, body.size)
        val (resp, data) = wire.send(SenserWire.PFUNC_ADJUST, req, maxResponseBytes = maxResponseBytes)
        if (resp != 0) {
            throw SenserProtocolException("Adjust 命令外层响应失败 (cat=0x${category.toString(16)}, cmd=0x${command.toString(16)}, resp=$resp)")
        }
        return data
    }

    fun jiritsuRaw(command: Int, body: ByteArray, maxResponseBytes: Int = 65536): Pair<Int, ByteArray> {
        val data = adjust(CATEGORY_JIRITSU, command, body, maxResponseBytes = maxResponseBytes + 4)
        if (data.size < 4) {
            throw SenserProtocolException("Jiritsu 响应缺少 4 字节状态码")
        }
        val status = ByteBuffer.wrap(data, 0, 4).order(ByteOrder.LITTLE_ENDIAN).int
        return Pair(status, if (data.size > 4) data.copyOfRange(4, data.size) else ByteArray(0))
    }

    fun ensureMountedIfNeeded(firstStatus: Int): Boolean {
        if (firstStatus != ST_NO_MOUNT || mountedBySession) return false
        val (st, _) = jiritsuRaw(CMD_MOUNT, byteArrayOf(0x00, 0x00))
        if (st != ST_OK) {
            throw JiritsuStatusException(st, "JIRITSU_MOUNT 挂载服务分区失败")
        }
        mountedBySession = true
        return true
    }

    fun unmountIfMounted() {
        if (!mountedBySession) return
        try {
            jiritsuRaw(CMD_MOUNT, byteArrayOf(0x00, 0x01))
        } catch (_: Throwable) {
            // Best-effort cleanup
        } finally {
            mountedBySession = false
        }
    }

    fun selectPath(path: String) {
        require(path.startsWith("/tmp/jiritsu/") && !path.contains('\u0000')) {
            "非法 Jiritsu 路径: $path"
        }
        val ascii = path.toByteArray(Charsets.US_ASCII)
        require(ascii.size <= 510) { "Jiritsu 路径过长: ${ascii.size}" }
        val body = ByteArray(ascii.size + 2)
        body[0] = 0
        System.arraycopy(ascii, 0, body, 1, ascii.size)
        body[body.size - 1] = 0
        val (st, _) = jiritsuRaw(CMD_SET_FILE_PATH, body)
        if (st != ST_OK) {
            throw JiritsuStatusException(st, "SET_FILE_PATH 失败: $path")
        }
    }

    /**
     * Reads a file via Jiritsu GET_FILE2; returns null if file does not exist (0x10000006).
     * Automatically performs lazy JIRITSU_MOUNT once if 0x10000004 is encountered.
     */
    fun readFile(absPath: String, maxBytes: Int = 512 * 1024): ByteArray? {
        val jPath = toJiritsuPath(absPath)
        selectPath(jPath)
        var (st, payload) = jiritsuRaw(CMD_GET_FILE2, byteArrayOf(0x00, 0xFF.toByte(), 0x00), maxResponseBytes = maxBytes)
        if (st == ST_NO_MOUNT && ensureMountedIfNeeded(st)) {
            selectPath(jPath)
            val retry = jiritsuRaw(CMD_GET_FILE2, byteArrayOf(0x00, 0xFF.toByte(), 0x00), maxResponseBytes = maxBytes)
            st = retry.first
            payload = retry.second
        }
        return when (st) {
            ST_OK -> payload
            ST_NO_FILE -> null
            else -> throw JiritsuStatusException(st, "GET_FILE2 读取失败: $absPath")
        }
    }

    fun writeFile(absPath: String, data: ByteArray) {
        require(data.isNotEmpty() && data.size <= MAX_UPLOAD_BYTES) {
            "Jiritsu 单文件写入超出限制 (${data.size} / $MAX_UPLOAD_BYTES)"
        }
        val jPath = toJiritsuPath(absPath)
        selectPath(jPath)
        val body = ByteArray(3 + data.size)
        body[0] = 0x00
        body[1] = 0xFF.toByte()
        body[2] = 0x00
        System.arraycopy(data, 0, body, 3, data.size)
        var (st, _) = jiritsuRaw(CMD_SET_FILE2, body)
        if (st == ST_NO_MOUNT && ensureMountedIfNeeded(st)) {
            selectPath(jPath)
            st = jiritsuRaw(CMD_SET_FILE2, body).first
        }
        if (st != ST_OK) {
            throw JiritsuStatusException(st, "SET_FILE2 写入失败: $absPath")
        }
    }

    fun deleteFile(absPath: String): Int {
        selectPath(toJiritsuPath(absPath))
        val (st, _) = jiritsuRaw(CMD_FILE_DELETE2, byteArrayOf(0x00, 0xFF.toByte()))
        return st
    }

    private fun toJiritsuPath(absPath: String): String {
        return if (absPath.startsWith("/tmp/jiritsu/")) {
            absPath
        } else {
            "/tmp/jiritsu/../..$absPath"
        }
    }
}
