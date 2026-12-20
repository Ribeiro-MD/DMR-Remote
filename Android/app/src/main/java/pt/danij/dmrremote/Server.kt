package pt.danij.dmrremote

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.net.URI
import java.net.URLDecoder
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

private val JSON = "application/json".toMediaType()

data class Server(val host: String, val port: Int, val token: String, val fingerprint: String) {

    val baseUrl get() = "https://$host:$port"

    private val client by lazy { pinnedClient(fingerprint) }

    suspend fun get(path: String) = request(Request.Builder().url(baseUrl + path))

    suspend fun action(name: String) = request(
        Request.Builder().url("$baseUrl/api/action")
            .post(JSONObject().put("action", name).toString().toRequestBody(JSON))
    )

    fun terminal(query: String, listener: WebSocketListener): WebSocket =
        client.newWebSocket(
            Request.Builder().url("wss://$host:$port/ws/term?$query")
                .header("Authorization", "Bearer $token").build(),
            listener
        )

    private suspend fun request(builder: Request.Builder): JSONObject = withContext(Dispatchers.IO) {
        client.newCall(builder.header("Authorization", "Bearer $token").build()).execute().use {
            if (it.code == 401) error(tr("This phone is no longer paired", "Este telemóvel já não está emparelhado"))
            if (!it.isSuccessful) error(tr("Error ${it.code}", "Erro ${it.code}"))
            JSONObject(it.body!!.string())
        }
    }

    companion object {
        fun load(context: Context): Server? {
            val prefs = context.getSharedPreferences("server", Context.MODE_PRIVATE)
            val host = prefs.getString("host", null) ?: return null
            // dados de antes do TLS nao tem impressao digital: obriga a emparelhar de novo
            val fp = prefs.getString("fingerprint", null) ?: return null
            return Server(host, prefs.getInt("port", 8765), prefs.getString("token", "")!!, fp)
        }

        fun save(context: Context, server: Server) {
            context.getSharedPreferences("server", Context.MODE_PRIVATE).edit()
                .putString("host", server.host)
                .putInt("port", server.port)
                .putString("token", server.token)
                .putString("fingerprint", server.fingerprint)
                .apply()
        }

        /** Troca o codigo do QR por um token deste telemovel; tenta cada IP ate um responder. */
        suspend fun pair(qr: PairingQr, name: String): Server = withContext(Dispatchers.IO) {
            val client = pinnedClient(qr.fingerprint)
            val body = JSONObject().put("code", qr.code).put("name", name).toString()
            var last: Exception? = null
            for (host in qr.hosts) {
                try {
                    val req = Request.Builder().url("https://$host:${qr.port}/api/pair")
                        .post(body.toRequestBody(JSON)).build()
                    client.newCall(req).execute().use {
                        if (!it.isSuccessful) error(it.body?.string()?.ifBlank { null } ?: tr("Error ${it.code}", "Erro ${it.code}"))
                        val token = JSONObject(it.body!!.string()).getString("token")
                        return@withContext Server(host, qr.port, token, qr.fingerprint)
                    }
                } catch (e: Exception) {
                    last = e
                    // so passa ao IP seguinte se este nao respondeu; um "nao" do PC e final
                    if (e is IllegalStateException) throw e
                }
            }
            throw last ?: IllegalStateException(tr("The QR code has no IPs", "O QR não traz IPs"))
        }

        private fun pinnedClient(fingerprint: String): OkHttpClient {
            val trust = PinnedTrustManager(fingerprint)
            val ssl = SSLContext.getInstance("TLS").apply { init(null, arrayOf(trust), null) }
            return OkHttpClient.Builder()
                .sslSocketFactory(ssl.socketFactory, trust)
                // o certificado e o do PC (pinning), por isso o nome/IP nao interessa: muda com a rede
                .hostnameVerifier { _, _ -> true }
                .connectTimeout(4, TimeUnit.SECONDS)
                .readTimeout(10, TimeUnit.SECONDS)
                .pingInterval(20, TimeUnit.SECONDS)
                .build()
        }
    }
}

/** Só aceita o certificado cujo SHA-256 veio no QR; não há CA nenhuma envolvida. */
internal class PinnedTrustManager(private val fingerprint: String) : X509TrustManager {
    override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
        val got = MessageDigest.getInstance("SHA-256").digest(chain[0].encoded)
            .joinToString("") { "%02x".format(it) }
        if (!MessageDigest.isEqual(got.toByteArray(), fingerprint.lowercase().toByteArray()))
            throw CertificateException(tr("This is not the paired PC's certificate", "O certificado do PC não é o emparelhado"))
    }

    override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) =
        throw CertificateException("sem certificados de cliente")

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

/** dmr://pair?h=ip1,ip2&p=8765&c=codigo&fp=sha256 */
data class PairingQr(val hosts: List<String>, val port: Int, val code: String, val fingerprint: String) {
    companion object {
        // java.net.URI em vez de android.net.Uri para dar para testar fora do Android
        fun parse(text: String): PairingQr? {
            val uri = runCatching { URI(text.trim()) }.getOrNull() ?: return null
            if (uri.scheme != "dmr" || uri.host != "pair") return null
            val query = uri.rawQuery?.split("&")?.associate {
                val (k, v) = (it.split("=", limit = 2) + "").take(2)
                k to URLDecoder.decode(v, "UTF-8")
            } ?: return null
            val hosts = query["h"]?.split(",")?.filter { it.isNotBlank() }?.takeIf { it.isNotEmpty() } ?: return null
            val port = query["p"]?.toIntOrNull()?.takeIf { it in 1..65535 } ?: return null
            val code = query["c"]?.takeIf { it.isNotBlank() } ?: return null
            val fp = query["fp"]?.takeIf { it.matches(Regex("[0-9a-f]{64}")) } ?: return null
            return PairingQr(hosts, port, code, fp)
        }
    }
}
