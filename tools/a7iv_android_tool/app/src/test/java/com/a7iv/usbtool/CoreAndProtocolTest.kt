package com.a7iv.usbtool

import com.a7iv.usbtool.core.FatVolume
import com.a7iv.usbtool.core.HashUtil
import com.a7iv.usbtool.core.PublicKeyUtil
import com.a7iv.usbtool.core.VersionBcd
import com.a7iv.usbtool.usb.AuthDigestMode
import com.a7iv.usbtool.usb.JiritsuClient
import com.a7iv.usbtool.usb.SenserAuth
import com.a7iv.usbtool.usb.SenserCrypto
import com.a7iv.usbtool.usb.SenserWire
import com.a7iv.usbtool.usb.UsbTransport
import com.a7iv.usbtool.worker.WorkerClient
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.util.Base64

class CoreAndProtocolTest {

    @Test
    fun versionBcdRoundTrip() {
        assertArrayEquals(byteArrayOf(0x02, 0x06), VersionBcd.encode("6.02"))
        assertArrayEquals(byteArrayOf(0x01, 0x06), VersionBcd.encode("6.01"))
        assertArrayEquals(byteArrayOf(0x00, 0x00), VersionBcd.encode("0.00"))
        assertArrayEquals(byteArrayOf(0x99.toByte(), 0x09), VersionBcd.encode("9.99"))

        assertEquals("6.02", VersionBcd.decode(byteArrayOf(0x02, 0x06)))
        assertEquals("6.01", VersionBcd.decode(byteArrayOf(0x01, 0x06)))
        assertEquals("0.00", VersionBcd.decode(byteArrayOf(0x00, 0x00)))
    }

    @Test(expected = IllegalArgumentException::class)
    fun versionBcdRejectsInvalidHex() {
        VersionBcd.decode(byteArrayOf(0x0A, 0x06))
    }

    @Test
    fun senserSha1MatchesStandardAndFaultyMatchesMaskedLen() {
        val std = MessageDigest.getInstance("SHA-1").digest("abc".toByteArray())
        assertArrayEquals(std, SenserCrypto.sha1("abc".toByteArray()))
        val msg40 = ByteArray(40) { it.toByte() }
        // len=40 -> 40 & 0x1F = 8 != 40, so faulty must differ from standard sha1
        assertTrue(!SenserCrypto.sha1(msg40).contentEquals(SenserCrypto.sha1Faulty(msg40)))
        // len=16 -> 16 & 0x1F = 16, so faulty equals standard sha1
        val msg16 = ByteArray(16) { it.toByte() }
        assertArrayEquals(SenserCrypto.sha1(msg16), SenserCrypto.sha1Faulty(msg16))
    }

    @Test
    fun senserAuthSimulatedBothModesAndHashes() {
        for (mode in listOf(AuthDigestMode.FIRST4, AuthDigestMode.KEYAPPEND)) {
            for (useSha1 in listOf(false, true)) {
                val sim = FakeSenserTransport(mode, useSha1)
                val auth = SenserAuth(sim)
                auth.start()
                auth.authenticate(mode)
                auth.stop()
                assertTrue(sim.authCompleted)
            }
        }
    }

    @Test
    fun jiritsuLazyMountAndFileRoundTrip() {
        val sim = FakeSenserTransport(AuthDigestMode.KEYAPPEND, useSha1 = false, requireLazyMount = true)
        val wire = SenserWire(sim)
        val jiritsu = JiritsuClient(wire)
        val hasp = jiritsu.readProductInfoHasp()
        assertEquals(88, hasp.size)

        val content = jiritsu.readFile("/version.txt")
        assertTrue(jiritsu.mountedBySession)
        assertArrayEquals("6.02\n".toByteArray(), content)

        jiritsu.writeFile("/tmp_wbshd/test.bin", "hello".toByteArray())
        assertArrayEquals("hello".toByteArray(), jiritsu.readFile("/tmp_wbshd/test.bin"))
        jiritsu.unmountIfMounted()
        assertTrue(!jiritsu.mountedBySession)
    }

    @Test
    fun publicKeyParserValidatesGeneratedRsa2048Keys() {
        // Generate a fresh RSA-2048 key and verify parsing & normalization
        val kp = KeyPairGenerator.getInstance("RSA").apply { initialize(2048) }.generateKeyPair()
        val pem = "-----BEGIN PUBLIC KEY-----\n" +
            Base64.getMimeEncoder(64, "\n".toByteArray()).encodeToString(kp.public.encoded) +
            "\n-----END PUBLIC KEY-----\n"
        val custom = PublicKeyUtil.parseRsa2048Pem(pem.toByteArray())
        assertEquals(2048, custom.bitLength)
        assertEquals(HashUtil.sha256Hex(kp.public.encoded), custom.derSha256)
    }

    @Test(expected = IllegalArgumentException::class)
    fun publicKeyParserRejectsPrivateKeyPem() {
        val kp = KeyPairGenerator.getInstance("RSA").apply { initialize(2048) }.generateKeyPair()
        val privPem = "-----BEGIN PRIVATE KEY-----\n" +
            Base64.getMimeEncoder(64, "\n".toByteArray()).encodeToString(kp.private.encoded) +
            "\n-----END PRIVATE KEY-----\n"
        PublicKeyUtil.parseRsa2048Pem(privPem.toByteArray())
    }

    @Test(expected = IllegalArgumentException::class)
    fun fatVolumeRejectsBadClusterInChain() {
        val bps = 512
        val img = ByteArray(32 * bps)
        val bb = ByteBuffer.wrap(img).order(ByteOrder.LITTLE_ENDIAN)
        bb.putShort(11, bps.toShort())
        img[13] = 2
        bb.putShort(14, 1)
        img[16] = 2
        bb.putShort(17, 16)
        bb.putShort(19, 32)
        bb.putShort(22, 2)
        img[510] = 0x55
        img[511] = 0xAA.toByte()
        // Mark cluster 2 -> 0xFF7 (FAT12 bad cluster)
        val fatBase = 1 * bps
        val off = fatBase + 2 + 1
        img[off] = 0xF7.toByte()
        img[off + 1] = 0x0F.toByte()
        FatVolume(img).clusterChain(2)
    }

    @Test
    fun senserAuthHandlesHighSaltWraparound() {
        val sim = FakeSenserTransport(AuthDigestMode.KEYAPPEND, useSha1 = false, salt = 0xFFFF)
        val auth = SenserAuth(sim)
        auth.start()
        auth.authenticate(AuthDigestMode.KEYAPPEND)
        auth.stop()
        assertTrue(sim.authCompleted)
    }

    @Test
    fun workerTemplatePatchAndPartitionManifestParsing() {
        val tpl = File("src/main/assets/libJit_template.so")
        assertTrue("Precompiled libJit_template.so must exist", tpl.isFile)
        val raw = tpl.readBytes()
        assertTrue(
            "libJit_template.so must fit in single Android 16KB USB bulk write (${raw.size} + 19 <= 16384)",
            raw.size + 19 <= 16384
        )

        val nonce = ByteArray(16) { (0xA0 + it).toByte() }
        val patched = WorkerClient.patchBootstrapTemplate(raw, nonce, "/tmp_wbshd/a7t_testnonce", 300L)
        assertEquals(raw.size, patched.size)
        val ascii = patched.toString(Charsets.ISO_8859_1)
        assertTrue(ascii.contains("/tmp_wbshd/a7t_testnonce"))
        assertTrue(ascii.contains("a0a1a2a3a4a5a6a7a8a9aaabacadaeaf"))
        assertTrue(ascii.contains("300\u0000"))
        assertTrue(WorkerClient.isOwnStaleLibrary(patched))
        assertTrue(!WorkerClient.isOwnStaleLibrary("some other third-party lib".toByteArray()))

        // Verify exact C ABI byte offsets of struct rpc_req (256 B)
        val shaA = ByteArray(32) { (0x10 + it).toByte() }
        val shaB = ByteArray(32) { (0x40 + it).toByte() }
        val shaC = ByteArray(32) { (0x70 + it).toByte() }
        val req = WorkerClient.encodeRpcReq(
            nonce = nonce,
            seq = 7,
            op = 6,
            offset = 0x1122334455667788L,
            length = 0x0102030405060708L,
            target = "cnflasha1",
            shaA = shaA,
            shaB = shaB,
            shaC = shaC,
            flags = 0xAABBCCDDEEFF0011UL.toLong(),
        )
        assertEquals(256, req.size)
        val rbb = ByteBuffer.wrap(req).order(ByteOrder.LITTLE_ENDIAN)
        assertArrayEquals("A7IVRQ01".toByteArray(), req.copyOfRange(0, 8))
        assertArrayEquals(nonce, req.copyOfRange(8, 24))
        assertEquals(7, rbb.getInt(24))
        assertEquals(6, rbb.getInt(28))
        assertEquals(0x1122334455667788L, rbb.getLong(32))
        assertEquals(0x0102030405060708L, rbb.getLong(40))
        assertArrayEquals("cnflasha1".toByteArray(), req.copyOfRange(48, 57))
        assertArrayEquals(shaA, req.copyOfRange(112, 144))
        assertArrayEquals(shaB, req.copyOfRange(144, 176))
        assertArrayEquals(shaC, req.copyOfRange(176, 208))
        assertEquals(0xAABBCCDDEEFF0011UL.toLong(), rbb.getLong(208))
        assertArrayEquals("A7IVEND1".toByteArray(), req.copyOfRange(248, 256))

        val manifest = """
            ===PARTITIONS===
            major minor  #blocks  name

             252      129      24512 cnflasha1
             252        2      32768 nflasha2
             252       15     524288 nflasha15

            ===MOUNTINFO===
            15 1 252:2 / /setting rw,noatime - vfat /dev/nflasha2 rw,sync
            20 1 252:15 / /usr ro,noatime - ext2 /dev/nflasha15 ro,sync
        """.trimIndent()
        val parts = WorkerClient.parsePartitionManifest(manifest)
        assertEquals(3, parts.size)
        assertEquals("cnflasha1", parts[0].name)
        assertEquals(25100288L, parts[0].sizeBytes)
        assertEquals(null, parts[0].mountPoint)
        assertEquals("/setting", parts[1].mountPoint)
        assertTrue(parts[1].mountReadWrite)
        assertEquals("/usr", parts[2].mountPoint)
        assertTrue(!parts[2].mountReadWrite)
    }

    @Test
    fun cnflashaPartitionDescriptionsAndKeyBackupResolution() {
        val manifest = """
            ===PARTITIONS===
            major minor  #blocks  name

             252      129      24512 cnflasha1
             252      130      20480 cnflasha2
             252      131      76800 cnflasha3
             252      136      65536 cnflasha8
             252      143     524288 cnflasha15
             252      192       4096 nflashaB0
             252      193       4096 nflashaB1

            ===MOUNTINFO===
            15 1 252:130 / /setting rw,noatime - vfat /dev/nflasha2 rw,sync
            16 1 252:136 / /cp rw,noatime - vfat /dev/nflasha8 rw,sync
        """.trimIndent()
        val parts = WorkerClient.parsePartitionManifest(manifest)
        assertEquals(7, parts.size)

        val byName = parts.associateBy { it.name }
        assertTrue(byName.getValue("cnflasha1").description.contains("p1"))
        assertTrue(byName.getValue("cnflasha2").description.contains("p2"))
        assertEquals("/setting", byName.getValue("cnflasha2").mountPoint)
        assertTrue(byName.getValue("cnflasha3").description.contains("p3"))
        assertTrue(byName.getValue("cnflasha8").description.contains("p8"))
        assertEquals("/cp", byName.getValue("cnflasha8").mountPoint)
        assertTrue(byName.getValue("cnflasha15").description.contains("p15"))
        assertTrue(byName.getValue("nflashaB0").description.contains("Boot0"))

        val resolvedCn = WorkerClient.resolveKeyBackupTargets(parts)
        assertEquals(listOf("cnflasha1", "cnflasha2", "cnflasha8"), resolvedCn.targets)
        assertTrue(resolvedCn.missingLabels.isEmpty())

        val legacyManifest = """
            ===PARTITIONS===
            major minor  #blocks  name

             252      129      24512 cnflasha1
             252        2      20480 nflasha2
             252        8      65536 nflasha8

            ===MOUNTINFO===
        """.trimIndent()
        val resolvedLegacy = WorkerClient.resolveKeyBackupTargets(WorkerClient.parsePartitionManifest(legacyManifest))
        assertEquals(listOf("cnflasha1", "nflasha2", "nflasha8"), resolvedLegacy.targets)
        assertTrue(resolvedLegacy.missingLabels.isEmpty())

        val partialParts = parts.filter { it.name == "cnflasha1" }
        val resolvedPartial = WorkerClient.resolveKeyBackupTargets(partialParts)
        assertEquals(listOf("cnflasha1"), resolvedPartial.targets)
        assertEquals(2, resolvedPartial.missingLabels.size)
        assertTrue(resolvedPartial.missingLabels[0].startsWith("p2"))
        assertTrue(resolvedPartial.missingLabels[1].startsWith("p8"))
    }

    @Test
    fun fat12ClusterChainAndInPlaceReplace() {
        // Construct a minimal authentic FAT12 image matching A7IV p1 structure (512 B/sec, 2 sec/cluster = 1024 B)
        val bps = 512
        val spc = 2
        val res = 1
        val nf = 2
        val fatSec = 2
        val rootEnt = 16 // 1 sector
        val totalSec = 32
        val img = ByteArray(totalSec * bps + 64)
        // Tail marker outside FAT volume (must remain untouched)
        for (i in totalSec * bps until img.size) img[i] = 0x5A.toByte()

        val bb = ByteBuffer.wrap(img).order(ByteOrder.LITTLE_ENDIAN)
        bb.putShort(11, bps.toShort())
        img[13] = spc.toByte()
        bb.putShort(14, res.toShort())
        img[16] = nf.toByte()
        bb.putShort(17, rootEnt.toShort())
        bb.putShort(19, totalSec.toShort())
        bb.putShort(22, fatSec.toShort())
        img[510] = 0x55
        img[511] = 0xAA.toByte()

        fun setFat12(cluster: Int, value: Int) {
            for (f in 0 until nf) {
                val fatBase = (res + f * fatSec) * bps
                val off = fatBase + cluster + (cluster ushr 1)
                val cur = ((img[off].toInt() and 0xFF) or ((img[off + 1].toInt() and 0xFF) shl 8))
                val next = if ((cluster and 1) != 0) {
                    (cur and 0x000F) or ((value and 0x0FFF) shl 4)
                } else {
                    (cur and 0xF000) or (value and 0x0FFF)
                }
                img[off] = (next and 0xFF).toByte()
                img[off + 1] = ((next ushr 8) and 0xFF).toByte()
            }
        }

        // BOOT dir at cluster 2 -> EOC; INITRD.IMG at clusters 3 -> 4 -> 5 -> EOC (tests both odd & even FAT12 slots!)
        setFat12(0, 0xFF8)
        setFat12(1, 0xFFF)
        setFat12(2, 0xFFF)
        setFat12(3, 4)
        setFat12(4, 5)
        setFat12(5, 0xFFF)

        val rootOff = (res + nf * fatSec) * bps
        val dataOff = rootOff + ((rootEnt * 32) / bps) * bps
        val cs = bps * spc

        // Root dir entry: BOOT (attr 0x10, cluster 2)
        System.arraycopy("BOOT       ".toByteArray(), 0, img, rootOff, 11)
        img[rootOff + 11] = 0x10
        bb.putShort(rootOff + 26, 2)

        // Subdir entry inside cluster 2: INITRD.IMG (cluster 3, size 2500)
        val bootOff = dataOff
        System.arraycopy("INITRD  IMG".toByteArray(), 0, img, bootOff, 11)
        img[bootOff + 11] = 0x20
        bb.putShort(bootOff + 26, 3)
        bb.putInt(bootOff + 28, 2500)

        val origPayload = ByteArray(2500) { ((it * 13 + 7) and 0xFF).toByte() }
        System.arraycopy(origPayload, 0, img, dataOff + 1 * cs, 2500)

        val fat = FatVolume(img)
        assertEquals(FatVolume.FatType.FAT12, fat.fatType)
        assertEquals(listOf(3, 4, 5), fat.clusterChain(3))
        assertArrayEquals(origPayload, fat.readFile("boot/initrd.img"))

        val candidate = img.copyOf()
        val newPayload = ByteArray(2600) { ((it * 5 + 3) and 0xFF).toByte() }
        val spans = fat.replaceFileInPlace(candidate, "boot/initrd.img", newPayload, "initrd")
        assertTrue(spans.isNotEmpty())
        val fatAfter = FatVolume(candidate)
        assertArrayEquals(newPayload, fatAfter.readFile("boot/initrd.img"))
        // Tail bytes beyond FAT volume must remain untouched
        assertArrayEquals(
            img.copyOfRange(totalSec * bps, img.size),
            candidate.copyOfRange(totalSec * bps, candidate.size)
        )
    }

    /**
     * In-memory simulated Sony A7IV Senser + Jiritsu device for offline protocol verification.
     */
    private class FakeSenserTransport(
        private val mode: AuthDigestMode,
        private val useSha1: Boolean,
        private val requireLazyMount: Boolean = false,
        private val salt: Int = 0,
    ) : UsbTransport {
        override val vendorId = 0x054C
        override val productId = 0x0336
        override val serialNumber = "SIM-A7IV"

        var authCompleted = false
        private var round = 0
        private var mounted = !requireLazyMount
        private var selectedPath = ""
        private val files = mutableMapOf("/tmp/jiritsu/../../version.txt" to "6.02\n".toByteArray())
        private val outQueue = ArrayDeque<ByteArray>()

        override fun vendorControlOut(request: Int, value: Int, index: Int, data: ByteArray, timeoutMs: Int) {
            // accept START_SENSER / STOP_SENSER
        }

        override fun bulkWrite(data: ByteArray, timeoutMs: Int): Int {
            if (data.size == SenserAuth.AUTH_PACKET_SIZE) {
                handleAuth(data)
            } else {
                handleSenser(data)
            }
            return data.size
        }

        override fun bulkRead(length: Int, timeoutMs: Int): ByteArray {
            val front = outQueue.removeFirstOrNull() ?: return ByteArray(0)
            if (front.size <= length) return front
            val head = front.copyOfRange(0, length)
            outQueue.addFirst(front.copyOfRange(length, front.size))
            return head
        }

        private fun challengeFor(r: Int) = ByteArray(512) { ((it * 7 + r) and 0xFF).toByte() }

        private fun handleAuth(pkt: ByteArray) {
            val cmd = (((pkt[0].toInt() and 0xFF) shl 8) or (pkt[1].toInt() and 0xFF)).inv() and 0xFFFF
            val resp = ByteArray(516)
            when (cmd) {
                SenserAuth.AUTH_CMD_CHALLENGE -> {
                    round++
                    val rcmd = ((if (useSha1) 2 else 8) + salt).inv() and 0xFFFF
                    resp[0] = (rcmd ushr 8).toByte(); resp[1] = (rcmd and 0xFF).toByte()
                    resp[2] = (salt ushr 8).toByte(); resp[3] = (salt and 0xFF).toByte()
                    System.arraycopy(challengeFor(round), 0, resp, 4, 512)
                }
                SenserAuth.AUTH_CMD_RESPONSE -> {
                    val ch = challengeFor(round)
                    val input = if (mode == AuthDigestMode.KEYAPPEND) {
                        val key = if (useSha1) SenserCrypto.SENSER_KEYS_SHA1[round - 1] else SenserCrypto.SENSER_KEYS_SHA256[round - 1]
                        ch + key
                    } else {
                        ch.copyOfRange(0, 4)
                    }
                    val expected = if (useSha1) SenserCrypto.sha1Faulty(input) else SenserCrypto.sha256(input)
                    assertEquals(1.toByte(), pkt[4])
                    assertArrayEquals(expected, pkt.copyOfRange(5, 5 + expected.size))
                    val rcmd = (4 + salt).inv() and 0xFFFF
                    resp[0] = (rcmd ushr 8).toByte(); resp[1] = (rcmd and 0xFF).toByte()
                    resp[2] = (salt ushr 8).toByte(); resp[3] = (salt and 0xFF).toByte()
                }
                SenserAuth.AUTH_CMD_COMPLETE -> {
                    authCompleted = true
                    val rcmd = (6 + salt).inv() and 0xFFFF
                    resp[0] = (rcmd ushr 8).toByte(); resp[1] = (rcmd and 0xFF).toByte()
                    resp[2] = (salt ushr 8).toByte(); resp[3] = (salt and 0xFF).toByte()
                    resp[4] = 1
                }
            }
            outQueue.addLast(resp)
        }

        private fun handleSenser(pkt: ByteArray) {
            val bb = ByteBuffer.wrap(pkt).order(ByteOrder.LITTLE_ENDIAN)
            val size = bb.int
            val pfunc = bb.short.toInt() and 0xFFFF
            val seq = bb.short.toInt() and 0xFFFF
            val body = pkt.copyOfRange(12, 12 + size)

            var status = 0
            val payload: ByteArray
            if (pfunc == SenserWire.PFUNC_PRODUCT_INFO) {
                status = 1
                payload = ByteArray(88) { 0x42 }
            } else {
                val b2 = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN)
                val cat = b2.short.toInt() and 0xFFFF
                val cmd = b2.short.toInt() and 0xFFFF
                val arg = body.copyOfRange(4, body.size)
                assertEquals(JiritsuClient.CATEGORY_JIRITSU, cat)
                payload = when (cmd) {
                    JiritsuClient.CMD_MOUNT -> {
                        mounted = arg.contentEquals(byteArrayOf(0, 0))
                        leInt(JiritsuClient.ST_OK)
                    }
                    JiritsuClient.CMD_SET_FILE_PATH -> {
                        selectedPath = String(arg, 1, arg.size - 2, Charsets.US_ASCII)
                        leInt(JiritsuClient.ST_OK)
                    }
                    JiritsuClient.CMD_GET_FILE2 -> {
                        if (!mounted) {
                            leInt(JiritsuClient.ST_NO_MOUNT)
                        } else {
                            val f = files[selectedPath]
                            if (f == null) leInt(JiritsuClient.ST_NO_FILE) else leInt(JiritsuClient.ST_OK) + f
                        }
                    }
                    JiritsuClient.CMD_SET_FILE2 -> {
                        files[selectedPath] = arg.copyOfRange(3, arg.size)
                        leInt(JiritsuClient.ST_OK)
                    }
                    else -> leInt(JiritsuClient.ST_OK)
                }
            }

            val hdr = ByteArray(12)
            ByteBuffer.wrap(hdr).order(ByteOrder.LITTLE_ENDIAN).apply {
                putInt(payload.size)
                putShort(pfunc.toShort())
                putShort(seq.toShort())
                put(0); put(0); put(0); put(status.toByte())
            }
            outQueue.addLast(hdr)
            // Also inject a ZLP before payload to verify ZLP tolerance
            outQueue.addLast(ByteArray(0))
            outQueue.addLast(payload)
        }

        private fun leInt(v: Int): ByteArray = ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN).putInt(v).array()

        override fun close() {}
    }
}
