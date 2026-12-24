package com.a7iv.usbtool.core

import java.security.MessageDigest

/**
 * Shared cryptographic hash and hex encoding utilities for core, USB, and worker layers.
 */
object HashUtil {
    fun sha256(data: ByteArray): ByteArray =
        MessageDigest.getInstance("SHA-256").digest(data)

    fun sha256Hex(data: ByteArray): String =
        toHex(sha256(data))

    fun md5Hex(data: ByteArray): String =
        toHex(MessageDigest.getInstance("MD5").digest(data))

    fun toHex(data: ByteArray): String =
        data.joinToString("") { String.format("%02x", it.toInt() and 0xFF) }

    fun hexToBytes(hex: String): ByteArray {
        val clean = hex.trim()
        require(clean.length % 2 == 0) { "十六进制长度必须为偶数" }
        val out = ByteArray(clean.length / 2)
        for (i in out.indices) {
            out[i] = clean.substring(i * 2, i * 2 + 2).toInt(16).toByte()
        }
        return out
    }
}
