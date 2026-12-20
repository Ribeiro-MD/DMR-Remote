package pt.danij.dmrremote

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate

class PairingTest {
    private val fp = "739029dd733ae2f1778dab7c88da775c88b6a4726d72c1174b80cc27a0c69a2b"

    // certificado de um PC de teste (só a parte pública); fp é o SHA-256 do DER
    private val cert = javaClass.classLoader!!.getResourceAsStream("cert.pem").use {
        CertificateFactory.getInstance("X.509").generateCertificate(it) as X509Certificate
    }

    @Test fun lerQrValido() {
        val qr = PairingQr.parse("dmr://pair?h=100.64.0.1,192.168.1.5&p=8765&c=abc-_123&fp=$fp")
        assertEquals(PairingQr(listOf("100.64.0.1", "192.168.1.5"), 8765, "abc-_123", fp), qr)
    }

    @Test fun recusarQrsInvalidos() {
        val bons = "h=1.2.3.4&p=8765&c=x&fp=$fp"
        listOf(
            "https://pair?$bons",                              // esquema errado
            "dmr://outro?$bons",                               // não é emparelhamento
            "dmr://pair?p=8765&c=x&fp=$fp",                    // sem IPs
            "dmr://pair?h=&p=8765&c=x&fp=$fp",                 // IPs vazios
            "dmr://pair?h=1.2.3.4&p=0&c=x&fp=$fp",             // porta fora do intervalo
            "dmr://pair?h=1.2.3.4&p=8765&fp=$fp",              // sem código
            "dmr://pair?h=1.2.3.4&p=8765&c=x&fp=${fp.uppercase()}",
            "dmr://pair?h=1.2.3.4&p=8765&c=x&fp=${fp.dropLast(1)}",
            "texto qualquer",
            "",
        ).forEach { assertNull(it, PairingQr.parse(it)) }
    }

    @Test fun pinningAceitaOCertificadoDoQr() {
        PinnedTrustManager(fp).checkServerTrusted(arrayOf(cert), "ECDHE_ECDSA")
        PinnedTrustManager(fp.uppercase()).checkServerTrusted(arrayOf(cert), "ECDHE_ECDSA")
    }

    @Test(expected = CertificateException::class)
    fun pinningRecusaOutroCertificado() {
        PinnedTrustManager("0".repeat(64)).checkServerTrusted(arrayOf(cert), "ECDHE_ECDSA")
    }
}
