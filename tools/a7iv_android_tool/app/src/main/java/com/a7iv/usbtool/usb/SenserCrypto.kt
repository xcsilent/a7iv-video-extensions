package com.a7iv.usbtool.usb

import com.a7iv.usbtool.core.HashUtil

/**
 * Sony Senser authentication cryptography (constants & sha1Faulty from MIT-licensed Sony-PMCA-RE).
 */
object SenserCrypto {
    val SENSER_KEYS_SHA1: Array<ByteArray> = arrayOf(
        hexToBytes(
            "7d02841e0eeddb2f7fc3d7df88b5d99ae38eb1b0b9e989a44402cb8c11568dec" +
            "5d9dbc6d47e1a0662726582f7ecb6ea7bc2ee7fb12c9738aca4564cb94c0a79e" +
            "573d39749616513fd1d3e95aabf1b3596d3c4f81e7125f927c1327d504d0e044" +
            "886b15665d831798f4c3f1c93e63f90f876ed7be61da2f921e3e88a7085cbd3c" +
            "20d309ab47dc24344f1c3aa5f18f17bdd5586351401a979b189e15c604db7b07" +
            "93315c3d9a8bff63debf1b40b53f6cf31f3dd75117c6b8b843f3048c145be789" +
            "5a4de76f44410f53527f41395963337df5f053aadc1e7cfaa289c7eb5674a161" +
            "9ca44113e0fb3b9412f48df0855eef8ed8ce92626d6c4b9e4ca80eff100400a9" +
            "9dc643646b94392cd42ab5e83c8de52fd28bd7578eae8a1cd7d0289d27dbebab" +
            "ff0440b9a5ef2ba4292d933f9d8b00a957b230d605c409e5d577dd18be4bd633" +
            "3ad7be7e204d4397a47fde037719d832df639d3705f6dfb8f7911ce049fbeb51" +
            "b3c98bc10287c2de6f821d1495424b16fcf5c4395c0afac87b77c5f31229154e" +
            "131ff4af8b7f00109591258f88677fa6106e63133e6fc9983055cf830af7e4ce" +
            "cddc81913c7397fe2561ed1d4152b79cd54e08fc429abbbb016948ee75a9fd4f" +
            "6298ef0679d63eb604257dfb78e6c63ceb7884449c62abfa22d6eacd7a28d08b" +
            "29ed3f6b20d38a4435f82a011576fd39870970a56d215e59c1d30a962fc3eed5"
        ),
        hexToBytes(
            "d6fdf3746cbaa9470b714222c3b12d535af2aa4701fc6c26436e128cbc3fd088" +
            "852f89688f6e3e8399eec3316735d8b98722b224fcf93cf4632dc972919ee2d6" +
            "106cb59ed94032fc81ef38f99c29c118529071615f9606bb1ed38bb54f701c89" +
            "04dd0b44c3e748cfd34e881fd59a79390c8a20827ee88729ab41c86b60f16ad0" +
            "2c121846046d82b4f7a0d3a00d5dfaa5964ca0dfa501fcec495b2593299a1760" +
            "8f43a7dedbf6d67519193c64844e79d975bb992e10bfa0ccdc7ac6af292c5d2c" +
            "ea0fbf1b9fb3b70e8942198781746bddfb970eba5c41dc6387847d6ca45d7c1b" +
            "a8bc050b8631b31589e90b5dee6ad634bed3a0a1647c161c5fc6c90c47ee35b0" +
            "10ee8bf28077cedb5790cee8c3eef7d5363197f60f4a076c8cb683e37d0aa963" +
            "c0681d98fbb7cc5e8e168338810525deb43a9d17d4c18206209a3a41168f61d2" +
            "681933e40c7c1bb2e652bc703a6df1be3a595c3eeeb39ac700e5aee3e29b4458" +
            "dac4f82c0e2546fe8e4077ffab5c8e19fedecacc642f8ed25f450a178c0539cd" +
            "79d8ebe4379da0c026d9dfeb715481cc49983a6323f336c7ab72338214160cfa" +
            "28a7dbeef6a847f6fe921928d288cae751c729152e5af44ad124ad58fd44a42a" +
            "69d26572dc58af07592365f83b75065c89cc4f688a310334e067c209dee091a0" +
            "ef173ac0e9a1c7e3721bd87f2cbeb7a6966a1ffcde11bda3a07dbfd533d9e42b"
        ),
        hexToBytes(
            "58dc5df6e5c3b0035295a8af5783a666ae587a7880af4e6807c48c4cd0144aa8" +
            "18577525fe97551adad809df2d791b5367d890a3b96f182e6de7056b335e443a" +
            "553a356f900f4936c7c8dd4d9de2a3485b293b6cd1fb477962f80bb8e6b1c023" +
            "6648f141375cef6fca98c59c1034c9de553ba3892ba3f759e4034c6aca1d7dfb" +
            "de90c5660195dceb05d1ee58a340c76c83050ffceac33f42be43b969a67c1ba6" +
            "31cef83b9787fa5dd7b71236aa335fe5102dc63f04b2a3a22cdbeb72f93fca6b" +
            "3b2dc64d211dea2d2b57180f2e37064fc6c02278a9ea47c46b518eb11b386423" +
            "5d6400d19db7f64ecbac44a63a12a240897e41101a18f648f550b5a5b5a8a34b" +
            "3e66e20208303729d025afe13484db24c67ec9487e9d7809c3bb12860fc2d190" +
            "e3e7229a85ce098105086d187562d67e2b8502a7d593d7b2a142a7e186129cf8" +
            "fe9a803fe00c0154603a98bc2fd08ee793164fe8b5a58d65a33cc689f1a291f6" +
            "576c2d62a226607b0b801a10903c440ef3ebb92d4ffcebb86a65b2dffd13fe36" +
            "fa05d9936e61e1f0746f026b6341587ee74438e711419a68ff239c4fd5c1ad96" +
            "94a24655ff3558bee41faad9fc0c70548c04bdb0f54c6c6bb017f59a2053a6f7" +
            "093e94aa1c78df56a3c31a9776e3c237e5717c3b92579fed14c7dabc6815bc76" +
            "13d6275206b86e2717d90ae0f353d91461e2487c43f6322c93a4da65fd90baa0"
        ),
    )

    val SENSER_KEYS_SHA256: Array<ByteArray> = arrayOf(
        hexToBytes(
            "e606abc65e0d92c1171a3abb07e205150aefa37024f84893b9e7f458e7177458" +
            "23d45fe03ff6d679bbfa00ed0cb521d6ffb370c6d0c1dd9327226308330c88a5" +
            "dca5a30f895882d4231033c8005993bdb9a1e4eb58c8bbaf691e08f0cfa3ed17" +
            "aa571990c5ed5a49d7b56c1534fc0aab73da259db8c9acca08bfa7cf04b3c940" +
            "138866ef7f53fa393550066a7bd22abfd46a505715151c17051688b58431347b" +
            "ca624b4ba6aa375d13f3b54577f2e300d0a4e187d746dbb5adf4e00274f1575f" +
            "386616986bf0fcf006bd30a266729a49c2e09bc3868915b9a925e34e8caf3649" +
            "1fc87612e62bcf4502abec6592a3613517d18033d76efff159ead246273cc6b7" +
            "6ca274676cab3a2cd798f1a6458b5429f26bcf31aa44bfdca151697f339982d1" +
            "91de654df7b6a0f594a813e32ddc406ec05744c1e24a00ccf0ed4b5dde2d534f" +
            "01f1e486af1fa2082f11d559551df3ec969bcf1e460b813bf9d1a4794afd52a1" +
            "681a96fb1edc19a8b95532b0a5b85974d0664002544789f99cc1bf2b8f0f8ae5" +
            "a2ba9281161e8910dc7c7cf49d8c0b0b4e4f6b18b3277ab6a8a2a72fa77cedab" +
            "61507cca3d64c92a8f58db7c4825e1f2a0827c331f10f5c9f8568ab539616672" +
            "b0807f4d346f2bad1e714cefca51f6f8e08a5983d35299773ce4d95e6d000383" +
            "86943de1b17f604885085c1610c33356ea78bd530e1534f114b4a1f7e065b039"
        ),
        hexToBytes(
            "37c4b11c7ea10da159552a861857f4e2e5f1fd8f4149dc13881a75ca93f22c4e" +
            "701b732bc5567099ab90178e897b81e397aa8a5d48554708490261c247be9cac" +
            "a5af91aca149f98e0a2cafd69b64135d2d05408aff94af30edfb853abe7589e5" +
            "1c10f601a2973f6d3091068123905d4f774991a1495f864d6fff7720c16bcc38" +
            "405e37ae2614d337ebab75dcac0881687260e0056db50767a60327f18b1969b1" +
            "dd73c5829dee47a3ebe76f4513b8f1d2c6a90e8d2972012ce6890a4a2e2b7b09" +
            "d742fb4c062bdb55a2807f488aadedaf0eee513be80369371e8250698ecfd73f" +
            "6339e10ec3c80ae8543eb240dd2a328cd8913af9fdc7578dc99309139547635b" +
            "f0d0150d2b821300a27e1c59a7fbf4549ae6fbea8b3798a0891b26df15fffc1b" +
            "af594a315e7dc4deac1eaab240e5cc43e531d72d91233680bff550a8c5b347ab" +
            "e252555b01d60a4c05771360bc6102f5ad63d11d0f1088fd3492094f2f0769df" +
            "31686101f1095f598a267da8b444c07b1ebe45e67db358e824648b2dcadb4b97" +
            "424cc4f0376e9bdecee7dcb96265cef7403c5d2f473cd8e929f5d14827e4de8f" +
            "658a64c1a42b27d0ffe97c72473fd5d8243d3b8f4ed6ccce8c23d3b97ab1c3bf" +
            "7e420df27946ee676b7ef399700b78b1c8c410a70206a1c84bb075d3e3551212" +
            "77c5ec9785675661cfed5a47a428717282b8c023194b4176621eb579aac8583b"
        ),
        hexToBytes(
            "36849b20b87d309cb67b50897a6cf786eae948f7d51d44129f155203456077b3" +
            "c3f30e7aef71feb297f41914563536262912b559e705d5d1f98f479370278113" +
            "f53b13a3e284ddb4441cc2da972b19b717e97246fae67e90134ff4461dd75d22" +
            "3a7b6c7987442ddea72983b0e8e519ec427568c0e290c56fccf01d5d0bdd4769" +
            "c1dd2879c8d178d86273f771a61d4819e76ba3ce2d22931640025ce605be110d" +
            "7c644549f3c98e77787ecb990f9cd7f259257f9a975e7024760454e3456da00e" +
            "a951327528d030fb168db2ee00987b6878adf75b7f25247729af53fff4da6955" +
            "ac5532475c937a9ef1ced6d41a532c2356f592b06724329a413ee84f7cdd7484" +
            "c6887292b1c40bd80730f8a847af4d21cd3f353d8527aaf7a7b26ae4bf5db8d6" +
            "f4f813463a26153713710eb972da2add674b835151eb73f6a8c2df75e1331f72" +
            "822ae636ac01444c41afc5aaf382ce44a42c03c36fd5c712d8151474995930c0" +
            "f586151fa1adf312345c015602c738c529e3dbc9b9ad0a615b33148fd6570ec4" +
            "3877f169a1dd01f572f83ddd35b231909ecbfe64a9c01d13aaf8a088420848c2" +
            "c901a3066abdb53ee0361397942167c8ad1380089a6208c0085bd12b99b875a8" +
            "320152d89aaa9b9b48e628651b92b52e7b11a31272fbdc97abaef2aed82f01bb" +
            "cbdcbd432bef90576607b4663854555852aabb98f68dac4bf5de87866be3833e"
        ),
    )

    fun sha256(data: ByteArray): ByteArray = HashUtil.sha256(data)

    fun sha256Hex(data: ByteArray): String = HashUtil.sha256Hex(data)

    fun md5Hex(data: ByteArray): String = HashUtil.md5Hex(data)

    /**
     * Replicates Sony Senser component's buggy SHA-1 length encoding (length & 0x1F).
     */
    fun sha1Faulty(message: ByteArray): ByteArray = sha1WithLength(message, message.size and 0x1F)

    fun sha1(message: ByteArray): ByteArray = sha1WithLength(message, message.size)

    private fun sha1WithLength(message: ByteArray, encodedLengthBytes: Int): ByteArray {
        var h0 = 0x67452301
        var h1 = 0xEFCDAB89.toInt()
        var h2 = 0x98BADCFE.toInt()
        var h3 = 0x10325476
        var h4 = 0xC3D2E1F0.toInt()

        val origLen = message.size
        val padZeros = (56 - (origLen + 1) % 64 + 64) % 64
        val padded = ByteArray(origLen + 1 + padZeros + 8)
        System.arraycopy(message, 0, padded, 0, origLen)
        padded[origLen] = 0x80.toByte()
        val bitLen = encodedLengthBytes.toLong() * 8L
        for (i in 0 until 8) {
            padded[padded.size - 8 + i] = ((bitLen ushr ((7 - i) * 8)) and 0xFFL).toByte()
        }

        val w = IntArray(80)
        var off = 0
        while (off < padded.size) {
            for (j in 0 until 16) {
                val p = off + j * 4
                w[j] = ((padded[p].toInt() and 0xFF) shl 24) or
                    ((padded[p + 1].toInt() and 0xFF) shl 16) or
                    ((padded[p + 2].toInt() and 0xFF) shl 8) or
                    (padded[p + 3].toInt() and 0xFF)
            }
            for (j in 16 until 80) {
                w[j] = Integer.rotateLeft(w[j - 3] xor w[j - 8] xor w[j - 14] xor w[j - 16], 1)
            }
            var a = h0; var b = h1; var c = h2; var d = h3; var e = h4
            for (i in 0 until 80) {
                val f: Int
                val k: Int
                when {
                    i < 20 -> { f = d xor (b and (c xor d)); k = 0x5A827999 }
                    i < 40 -> { f = b xor c xor d; k = 0x6ED9EBA1 }
                    i < 60 -> { f = (b and c) or (b and d) or (c and d); k = 0x8F1BBCDC.toInt() }
                    else -> { f = b xor c xor d; k = 0xCA62C1D6.toInt() }
                }
                val temp = Integer.rotateLeft(a, 5) + f + e + k + w[i]
                e = d; d = c; c = Integer.rotateLeft(b, 30); b = a; a = temp
            }
            h0 += a; h1 += b; h2 += c; h3 += d; h4 += e
            off += 64
        }
        val out = ByteArray(20)
        val hs = intArrayOf(h0, h1, h2, h3, h4)
        for (i in 0 until 5) {
            out[i * 4] = (hs[i] ushr 24).toByte()
            out[i * 4 + 1] = (hs[i] ushr 16).toByte()
            out[i * 4 + 2] = (hs[i] ushr 8).toByte()
            out[i * 4 + 3] = hs[i].toByte()
        }
        return out
    }

    fun hexToBytes(hex: String): ByteArray = HashUtil.hexToBytes(hex)
}
