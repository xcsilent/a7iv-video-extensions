package com.a7iv.usbtool.core

import java.math.BigInteger
import java.security.KeyFactory
import java.security.interfaces.RSAPublicKey
import java.security.spec.RSAPublicKeySpec
import java.security.spec.X509EncodedKeySpec
import java.util.Base64

data class NormalizedRsaPublicKey(
    val normalizedPem: ByteArray,
    val derBytes: ByteArray,
    val derSha256: String,
    val pemSha256: String,
    val bitLength: Int,
) {
    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is NormalizedRsaPublicKey) return false
        return normalizedPem.contentEquals(other.normalizedPem) &&
            derBytes.contentEquals(other.derBytes) &&
            derSha256 == other.derSha256 &&
            pemSha256 == other.pemSha256 &&
            bitLength == other.bitLength
    }

    override fun hashCode(): Int {
        var r = normalizedPem.contentHashCode()
        r = 31 * r + derBytes.contentHashCode()
        r = 31 * r + derSha256.hashCode()
        r = 31 * r + pemSha256.hashCode()
        r = 31 * r + bitLength
        return r
    }
}

/**
 * Parses and normalizes RSA-2048 PEM public keys (supports X.509 SPKI PUBLIC KEY and PKCS#1 RSA PUBLIC KEY).
 */
object PublicKeyUtil {
    const val OFFICIAL_SONY_DER_SHA256 = "be79b3323d7d92dff52175fc6d12825d73cfc68c32e4fcbca5c7d36fc04bdf10"
    const val OFFICIAL_SONY_PEM_SHA256 = "8281413b5607446939613e07d020b2c7d8ee2371349099de56bc8288f7be0a43"

    fun parseRsa2048Pem(pemBytes: ByteArray): NormalizedRsaPublicKey {
        val text = pemBytes.toString(Charsets.UTF_8).trim()
        require(!text.contains("PRIVATE KEY")) {
            "检测到私钥 PEM，严禁导入私钥！请仅提供 RSA-2048 公钥文件"
        }
        val isSpki = text.contains("-----BEGIN PUBLIC KEY-----") && text.contains("-----END PUBLIC KEY-----")
        val isPkcs1 = text.contains("-----BEGIN RSA PUBLIC KEY-----") && text.contains("-----END RSA PUBLIC KEY-----")
        require(isSpki || isPkcs1) {
            "仅支持标准 PEM 格式 RSA 公钥（BEGIN PUBLIC KEY 或 BEGIN RSA PUBLIC KEY）"
        }

        val b64 = text.lines()
            .filter { !it.startsWith("-----") && it.isNotBlank() }
            .joinToString("")
            .replace("\\s+".toRegex(), "")
        val rawDer = Base64.getDecoder().decode(b64)

        val rsaKey: RSAPublicKey = if (isSpki) {
            val kf = KeyFactory.getInstance("RSA")
            val key = kf.generatePublic(X509EncodedKeySpec(rawDer))
            require(key is RSAPublicKey) { "提供的公钥不是 RSA 公钥" }
            key
        } else {
            parsePkcs1RsaPublicKey(rawDer)
        }

        val bitLen = rsaKey.modulus.bitLength()
        require(bitLen == 2048) { "仅支持 RSA-2048 公钥，当前密钥位数: $bitLen" }
        require(rsaKey.publicExponent == BigInteger.valueOf(65537)) {
            "仅支持标准公钥指数 e=65537，当前指数: ${rsaKey.publicExponent}"
        }

        val canonicalDer = rsaKey.encoded
        val b64Out = Base64.getEncoder().encodeToString(canonicalDer)
        val sb = StringBuilder()
        sb.append("-----BEGIN PUBLIC KEY-----\n")
        var idx = 0
        while (idx < b64Out.length) {
            val end = minOf(idx + 64, b64Out.length)
            sb.append(b64Out, idx, end).append('\n')
            idx = end
        }
        sb.append("-----END PUBLIC KEY-----\n")
        val normPem = sb.toString().toByteArray(Charsets.US_ASCII)

        return NormalizedRsaPublicKey(
            normalizedPem = normPem,
            derBytes = canonicalDer,
            derSha256 = HashUtil.sha256Hex(canonicalDer),
            pemSha256 = HashUtil.sha256Hex(normPem),
            bitLength = bitLen,
        )
    }

    private fun parsePkcs1RsaPublicKey(der: ByteArray): RSAPublicKey {
        var pos = 0
        fun readByte(): Int {
            require(pos < der.size) { "PKCS#1 DER 数据意外截断" }
            return der[pos++].toInt() and 0xFF
        }
        fun readLen(): Int {
            val b = readByte()
            if (b < 0x80) return b
            val count = b and 0x7F
            require(count in 1..4 && pos + count <= der.size) { "非法 DER 长度编码" }
            var len = 0
            repeat(count) { len = (len shl 8) or readByte() }
            require(len >= 0 && pos + len <= der.size) { "DER 长度越界" }
            return len
        }
        require(readByte() == 0x30) { "PKCS#1 公钥缺少 SEQUENCE 头" }
        val seqLen = readLen()
        require(pos + seqLen == der.size) { "PKCS#1 公钥长度不匹配" }
        require(readByte() == 0x02) { "PKCS#1 公钥缺少 modulus INTEGER" }
        val modLen = readLen()
        require(modLen > 0 && pos + modLen <= der.size) { "PKCS#1 modulus 长度无效" }
        val modulus = BigInteger(1, der.copyOfRange(pos, pos + modLen))
        pos += modLen
        require(readByte() == 0x02) { "PKCS#1 公钥缺少 exponent INTEGER" }
        val expLen = readLen()
        require(expLen > 0 && pos + expLen <= der.size) { "PKCS#1 exponent 长度无效" }
        val exponent = BigInteger(1, der.copyOfRange(pos, pos + expLen))
        pos += expLen
        require(pos == der.size) { "PKCS#1 公钥尾部多余字节" }
        val kf = KeyFactory.getInstance("RSA")
        return kf.generatePublic(RSAPublicKeySpec(modulus, exponent)) as RSAPublicKey
    }
}
