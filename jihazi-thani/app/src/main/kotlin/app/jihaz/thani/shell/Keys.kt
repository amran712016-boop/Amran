package app.jihaz.thani.shell

import android.content.Context
import java.io.ByteArrayInputStream
import java.io.File
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.PrivateKey
import java.security.PublicKey
import java.security.Signature
import java.security.cert.Certificate
import java.security.cert.CertificateFactory
import java.security.spec.PKCS8EncodedKeySpec

/** The key this app shows to the phone's own debugging service. It is made once and never leaves the app. */
class Keys(val key: PrivateKey, val cert: Certificate) {
    companion object {
        @Synchronized
        fun load(c: Context): Keys {
            val k = File(c.filesDir, "adb.key")
            val x = File(c.filesDir, "adb.crt")
            if (k.exists() && x.exists()) runCatching {
                return Keys(KeyFactory.getInstance("RSA").generatePrivate(PKCS8EncodedKeySpec(k.readBytes())), read(x.readBytes()))
            }
            val pair = KeyPairGenerator.getInstance("RSA").apply { initialize(2048) }.generateKeyPair()
            val der = certificate(pair.private, pair.public)
            k.writeBytes(pair.private.encoded)
            x.writeBytes(der)
            return Keys(pair.private, read(der))
        }

        private fun read(der: ByteArray): Certificate = CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(der))

        /** A plain self-signed certificate, written out by hand so that no extra library is needed for it. */
        fun certificate(key: PrivateKey, public: PublicKey): ByteArray {
            val alg = tlv(0x30, hex("06092a864886f70d01010b"), hex("0500"))
            val name = tlv(0x30, tlv(0x31, tlv(0x30, hex("0603550403"), tlv(0x0c, "Jihazi Althani".toByteArray()))))
            val time = tlv(0x30, tlv(0x17, "250101000000Z".toByteArray()), tlv(0x17, "491231235959Z".toByteArray()))
            val body = tlv(0x30, tlv(0xa0, tlv(0x02, byteArrayOf(2))), tlv(0x02, byteArrayOf(1)), alg, name, time, name, public.encoded)
            val sign = Signature.getInstance("SHA256withRSA").run {
                initSign(key)
                update(body)
                sign()
            }
            return tlv(0x30, body, alg, tlv(0x03, byteArrayOf(0) + sign))
        }

        private fun hex(s: String) = ByteArray(s.length / 2) { s.substring(2 * it, 2 * it + 2).toInt(16).toByte() }

        private fun tlv(tag: Int, vararg parts: ByteArray): ByteArray {
            val body = parts.fold(ByteArray(0)) { a, b -> a + b }
            val n = body.size
            val size = when {
                n < 128 -> byteArrayOf(n.toByte())
                n < 256 -> byteArrayOf(0x81.toByte(), n.toByte())
                else -> byteArrayOf(0x82.toByte(), (n shr 8).toByte(), n.toByte())
            }
            return byteArrayOf(tag.toByte()) + size + body
        }
    }
}
