package com.a7iv.usbtool.core

import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.min

data class FatDirEntry(
    val name83: String,
    val attr: Int,
    val firstCluster: Int,
    val fileSize: Int,
    val entryDiskOffset: Int, // exact byte offset of the 32-byte directory entry in the raw partition image
) {
    val isDirectory: Boolean get() = (attr and 0x10) != 0
}

data class DiskSpan(
    val offset: Int,
    val length: Int,
    val purpose: String,
)

/**
 * Pure Kotlin FAT12 / FAT16 / FAT32 reader & strict in-place cluster-chain mapper for ILCE-7M4 p1 (/dev/cnflasha1).
 *
 * Note: Sony ILCE-7M4 /dev/cnflasha1 uses a 19,377,152-byte FAT12 volume (1179 clusters, 16 KB/cluster).
 *
 * Guarantees:
 * - Never allocates or modifies FAT cluster chains.
 * - Maps logical file ranges strictly to their existing disk offsets inside the 19,377,152-byte FAT volume.
 * - Preserves partition tail (bytes 19,377,152 .. 25,100,288) and all untouched files byte-for-byte.
 */
class FatVolume(private val image: ByteArray) {

    enum class FatType { FAT12, FAT16, FAT32 }

    companion object {
        const val P1_PARTITION_BYTES = 25100288
        const val P1_FAT_BYTES = 19377152
    }

    val bytesPerSector: Int
    val sectorsPerCluster: Int
    val clusterSize: Int
    val reservedSectors: Int
    val numFats: Int
    val rootEntryCount: Int
    val totalSectors: Int
    val fatSectors: Int
    val fatStartByte: Int
    val rootDirStartByte: Int
    val rootDirSectors: Int
    val firstDataSector: Int
    val firstDataByte: Int
    val fatType: FatType
    val isFat32: Boolean
    val rootCluster: Int
    val totalDataClusters: Int

    init {
        require(image.size >= 512) { "FAT 镜像过小: ${image.size}" }
        val bb = ByteBuffer.wrap(image).order(ByteOrder.LITTLE_ENDIAN)
        require((image[510].toInt() and 0xFF) == 0x55 && (image[511].toInt() and 0xFF) == 0xAA) {
            "FAT 引导扇区签名 55 AA 缺失"
        }
        bytesPerSector = bb.getShort(11).toInt() and 0xFFFF
        sectorsPerCluster = image[13].toInt() and 0xFF
        reservedSectors = bb.getShort(14).toInt() and 0xFFFF
        numFats = image[16].toInt() and 0xFF
        rootEntryCount = bb.getShort(17).toInt() and 0xFFFF
        val tot16 = bb.getShort(19).toInt() and 0xFFFF
        val fat16 = bb.getShort(22).toInt() and 0xFFFF
        val tot32 = bb.getInt(32)
        totalSectors = if (tot16 != 0) tot16 else tot32
        fatSectors = if (fat16 != 0) fat16 else bb.getInt(36)
        require(
            bytesPerSector in listOf(512, 1024, 2048, 4096) &&
                sectorsPerCluster > 0 &&
                (sectorsPerCluster and (sectorsPerCluster - 1)) == 0 &&
                reservedSectors > 0 &&
                numFats in 1..2 &&
                fatSectors > 0 &&
                totalSectors > 0
        ) {
            "非法 FAT BPB 几何参数"
        }
        clusterSize = bytesPerSector * sectorsPerCluster
        rootDirSectors = ((rootEntryCount * 32) + (bytesPerSector - 1)) / bytesPerSector
        firstDataSector = reservedSectors + numFats * fatSectors + rootDirSectors
        require(totalSectors > firstDataSector) { "FAT 总扇区数小于数据区起始扇区" }
        fatStartByte = reservedSectors * bytesPerSector
        rootDirStartByte = (reservedSectors + numFats * fatSectors) * bytesPerSector
        firstDataByte = firstDataSector * bytesPerSector

        val dataSectors = totalSectors - firstDataSector
        totalDataClusters = dataSectors / sectorsPerCluster
        require(totalDataClusters > 0) { "FAT 数据簇数为 0" }
        fatType = when {
            fat16 == 0 || totalDataClusters >= 65525 -> FatType.FAT32
            totalDataClusters < 4085 -> FatType.FAT12
            else -> FatType.FAT16
        }
        isFat32 = (fatType == FatType.FAT32)
        rootCluster = if (isFat32) bb.getInt(44) else 0
        if (isFat32) {
            require(rootCluster >= 2 && rootCluster < totalDataClusters + 2) {
                "FAT32 根目录起始簇无效: $rootCluster"
            }
        }
        require(bytesPerSector.toLong() * totalSectors.toLong() <= image.size.toLong()) {
            "FAT 卷大小超出镜像边界"
        }
    }

    val fatVolumeBytes: Int get() = bytesPerSector * totalSectors

    private fun nextCluster(cluster: Int): Int {
        val bb = ByteBuffer.wrap(image).order(ByteOrder.LITTLE_ENDIAN)
        val fatEndByte = fatStartByte + fatSectors * bytesPerSector
        return when (fatType) {
            FatType.FAT12 -> {
                val off = fatStartByte + cluster + (cluster ushr 1)
                require(off >= fatStartByte && off + 2 <= fatEndByte) { "FAT12 表项越界: cluster=$cluster" }
                val raw = bb.getShort(off).toInt() and 0xFFFF
                val v = if ((cluster and 1) != 0) (raw ushr 4) else (raw and 0x0FFF)
                require(v != 0xFF7 && v !in 0..1) { "FAT12 簇链包含坏簇或空闲/保留簇: cluster=$cluster -> $v" }
                if (v >= 0xFF8) -1 else v
            }
            FatType.FAT16 -> {
                val off = fatStartByte + cluster * 2
                require(off >= fatStartByte && off + 2 <= fatEndByte) { "FAT16 表项越界: cluster=$cluster" }
                val v = bb.getShort(off).toInt() and 0xFFFF
                require(v != 0xFFF7 && v !in 0..1) { "FAT16 簇链包含坏簇或空闲/保留簇: cluster=$cluster -> $v" }
                if (v >= 0xFFF8) -1 else v
            }
            FatType.FAT32 -> {
                val off = fatStartByte + cluster * 4
                require(off >= fatStartByte && off + 4 <= fatEndByte) { "FAT32 表项越界: cluster=$cluster" }
                val v = bb.getInt(off) and 0x0FFFFFFF
                require(v != 0x0FFFFFF7 && v !in 0..1) { "FAT32 簇链包含坏簇或空闲/保留簇: cluster=$cluster -> $v" }
                if (v >= 0x0FFFFFF8) -1 else v
            }
        }
    }

    fun clusterChain(startCluster: Int): List<Int> {
        if (startCluster < 2) return emptyList()
        val chain = mutableListOf<Int>()
        val seen = HashSet<Int>()
        var cur = startCluster
        while (cur >= 2) {
            require(cur < totalDataClusters + 2 && seen.add(cur)) {
                "FAT 簇链异常或循环: cluster=$cur"
            }
            chain.add(cur)
            cur = nextCluster(cur)
        }
        return chain
    }

    private fun clusterDiskOffset(cluster: Int): Int =
        firstDataByte + (cluster - 2) * clusterSize

    fun listRoot(): List<FatDirEntry> {
        return if (isFat32) {
            parseDirClusters(clusterChain(rootCluster))
        } else {
            val out = mutableListOf<FatDirEntry>()
            parseDirRange(rootDirStartByte, rootDirSectors * bytesPerSector, out)
            out
        }
    }

    fun listDir(dirEntry: FatDirEntry): List<FatDirEntry> {
        require(dirEntry.isDirectory) { "${dirEntry.name83} 不是目录" }
        return parseDirClusters(clusterChain(dirEntry.firstCluster))
    }

    private fun parseDirClusters(clusters: List<Int>): List<FatDirEntry> {
        val out = mutableListOf<FatDirEntry>()
        for (c in clusters) {
            val hitEod = parseDirRange(clusterDiskOffset(c), clusterSize, out)
            if (hitEod) break
        }
        return out
    }

    private fun parseDirRange(startOffset: Int, length: Int, out: MutableList<FatDirEntry>): Boolean {
        val bb = ByteBuffer.wrap(image).order(ByteOrder.LITTLE_ENDIAN)
        var off = startOffset
        val end = startOffset + length
        while (off + 32 <= end) {
            val firstByte = image[off].toInt() and 0xFF
            if (firstByte == 0x00) return true // End of directory
            if (firstByte == 0xE5) { off += 32; continue } // Deleted
            val attr = image[off + 11].toInt() and 0xFF
            if (attr == 0x0F || (attr and 0x08) != 0) { off += 32; continue } // LFN or volume label
            val rawName = String(image, off, 8, Charsets.US_ASCII).trimEnd(' ')
            val rawExt = String(image, off + 8, 3, Charsets.US_ASCII).trimEnd(' ')
            val name = if (rawExt.isEmpty()) rawName else "$rawName.$rawExt"
            val hi = if (isFat32) (bb.getShort(off + 20).toInt() and 0xFFFF) else 0
            val lo = bb.getShort(off + 26).toInt() and 0xFFFF
            val cluster = (hi shl 16) or lo
            val size = bb.getInt(off + 28)
            out.add(FatDirEntry(name, attr, cluster, size, off))
            off += 32
        }
        return false
    }

    fun findEntry(path: String): FatDirEntry {
        val parts = path.trim('/').split('/').filter { it.isNotEmpty() }
        require(parts.isNotEmpty()) { "路径为空" }
        var entries = listRoot()
        var current: FatDirEntry? = null
        for ((idx, part) in parts.withIndex()) {
            val want = part.uppercase()
            val hits = entries.filter { it.name83.uppercase() == want }
            require(hits.size == 1) { "FAT 路径 $path 段 '$part' 匹配数=${hits.size}" }
            current = hits[0]
            if (idx < parts.lastIndex) {
                entries = listDir(current)
            }
        }
        return current!!
    }

    fun findEntryOrNull(path: String): FatDirEntry? = try {
        findEntry(path)
    } catch (_: Throwable) {
        null
    }

    fun readFile(path: String): ByteArray {
        val entry = findEntry(path)
        require(!entry.isDirectory) { "$path 是目录而非文件" }
        val chain = clusterChain(entry.firstCluster)
        val allocated = chain.size * clusterSize
        require(entry.fileSize in 0..allocated) {
            "文件 $path 长度(${entry.fileSize})超出簇链分配($allocated)"
        }
        val out = ByteArray(entry.fileSize)
        var written = 0
        for (c in chain) {
            if (written >= entry.fileSize) break
            val take = min(clusterSize, entry.fileSize - written)
            System.arraycopy(image, clusterDiskOffset(c), out, written, take)
            written += take
        }
        return out
    }

    fun listAllFileHashes(hashFn: (ByteArray) -> String): Map<String, String> {
        val result = linkedMapOf<String, String>()
        fun walk(entries: List<FatDirEntry>, prefix: String) {
            for (e in entries) {
                if (e.name83 == "." || e.name83 == "..") continue
                val full = (prefix + e.name83).lowercase()
                if (e.isDirectory) {
                    walk(listDir(e), "$full/")
                } else {
                    require(full !in result) { "重复 FAT 路径: $full" }
                    result[full] = hashFn(readFile(full))
                }
            }
        }
        walk(listRoot(), "")
        return result
    }

    /**
     * Replaces a file's contents strictly inside its existing FAT cluster allocation,
     * zero-padding any unused tail within allocated clusters and updating the 4-byte
     * file size field in its directory entry.
     *
     * Returns exact DiskSpans touched inside `targetImage`.
     */
    fun replaceFileInPlace(
        targetImage: ByteArray,
        path: String,
        newData: ByteArray,
        purpose: String,
    ): List<DiskSpan> {
        require(targetImage.size == image.size)
        val entry = findEntry(path)
        require(!entry.isDirectory) { "$path 是目录" }
        val chain = clusterChain(entry.firstCluster)
        val allocated = chain.size * clusterSize
        require(newData.size <= allocated) {
            "$path 新大小(${newData.size} B)超出原有 FAT 簇链分配($allocated B)，为安全禁止重分配簇"
        }

        // Preserve untouched slack space beyond max(oldFileSize, newData.size) to minimize diffs
        val padded = ByteArray(allocated)
        for ((ci, c) in chain.withIndex()) {
            val diskOff = clusterDiskOffset(c)
            require(diskOff >= 0 && diskOff + clusterSize <= fatVolumeBytes) {
                "FAT 原始簇越出卷边界"
            }
            System.arraycopy(image, diskOff, padded, ci * clusterSize, clusterSize)
        }
        System.arraycopy(newData, 0, padded, 0, newData.size)
        if (entry.fileSize > newData.size) {
            val clearEnd = min(entry.fileSize, allocated)
            padded.fill(0, newData.size, clearEnd)
        }

        val spans = mutableListOf<DiskSpan>()
        // Coalesce contiguous clusters into merged disk spans
        var idx = 0
        while (idx < chain.size) {
            val startCluster = chain[idx]
            var runClusters = 1
            while (idx + runClusters < chain.size && chain[idx + runClusters] == startCluster + runClusters) {
                runClusters++
            }
            val diskOff = clusterDiskOffset(startCluster)
            val byteLen = runClusters * clusterSize
            val srcOff = idx * clusterSize
            require(diskOff >= 0 && diskOff + byteLen <= fatVolumeBytes) {
                "FAT 写入越出卷边界"
            }
            System.arraycopy(padded, srcOff, targetImage, diskOff, byteLen)
            spans.add(DiskSpan(diskOff, byteLen, purpose))
            idx += runClusters
        }

        // Update 4-byte file size field at directory_entry + 28 if changed
        val sizeOff = entry.entryDiskOffset + 28
        val bb = ByteBuffer.wrap(targetImage).order(ByteOrder.LITTLE_ENDIAN)
        if (bb.getInt(sizeOff) != newData.size) {
            bb.putInt(sizeOff, newData.size)
            spans.add(DiskSpan(sizeOff, 4, "$purpose FAT size"))
        }

        return spans.sortedBy { it.offset }
    }
}
