package pt.danij.dmrremote

import android.annotation.SuppressLint
import android.os.Build
import android.os.Bundle
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlinx.coroutines.launch
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

private val White = Color(0xFFF2F4F8)
private val Blue = Color(0xFF6C9BFF)
private val Ink = Color(0xFF101217)
private val Panel = Color(0xFF1C2028)
private val Soft = Color(0xFFE9ECF2)
private val Muted = Color(0xFF9BA3B2)

// azul no que está ativo, branco nos botões principais, o resto em cinzentos azulados
private val Colors = darkColorScheme(
    primary = Blue, onPrimary = Ink,
    secondaryContainer = Panel, onSecondaryContainer = Soft,
    background = Ink, onBackground = Soft,
    surface = Ink, onSurface = Soft,
    surfaceVariant = Panel, onSurfaceVariant = Muted,
    surfaceContainer = Color(0xFF15181F),
    surfaceContainerHigh = Color(0xFF15181F),
    surfaceContainerHighest = Panel,
    outline = Color(0xFF5B6373), outlineVariant = Color(0xFF2A303B)
)

class MainActivity : ComponentActivity() {

    private lateinit var webView: WebView
    private var pageReady = false
    private var server by mutableStateOf<Server?>(null)

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        Lang.load(this)
        server = Server.load(this)

        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.allowFileAccess = true
            addJavascriptInterface(TerminalBridge(), "Android")
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    pageReady = true
                    server?.let { startTerminal(it) }
                }
            }
            loadUrl("file:///android_asset/terminal.html")
        }

        setContent {
            MaterialTheme(colorScheme = Colors) {
                val current = server
                if (current == null) {
                    Scaffold { padding ->
                        SettingsScreen(null, Modifier.padding(padding), ::onSaved)
                    }
                } else {
                    MainScreen(current)
                }
            }
        }
    }

    private fun onSaved(newServer: Server) {
        Server.save(this, newServer)
        server = newServer
        startTerminal(newServer)
    }

    private fun startTerminal(server: Server) {
        if (pageReady) webView.evaluateJavascript("setLang('${Lang.code}'); start()", null)
    }

    /** WebSocket do terminal feito com OkHttp (wss:// com pinning); o terminal.html fala com isto por "Android". */
    private inner class TerminalBridge {
        private val sockets = ConcurrentHashMap<Int, WebSocket>()
        private val nextId = AtomicInteger(1)

        private fun emit(id: Int, type: String, data: String = "") {
            webView.post {
                webView.evaluateJavascript("wsEvent($id, ${JSONObject.quote(type)}, ${JSONObject.quote(data)})", null)
            }
        }

        @JavascriptInterface
        fun wsOpen(query: String): Int {
            val id = nextId.getAndIncrement()
            val current = server ?: run { emit(id, "close"); return id }
            sockets[id] = current.terminal(query, object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) = emit(id, "open")
                override fun onMessage(webSocket: WebSocket, text: String) = emit(id, "message", text)
                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = closed()
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = closed()
                fun closed() {
                    sockets.remove(id)
                    emit(id, "close")
                }
            })
            return id
        }

        @JavascriptInterface
        fun wsSend(id: Int, text: String) {
            sockets[id]?.send(text)
        }

        @JavascriptInterface
        fun wsClose(id: Int) {
            sockets.remove(id)?.close(1000, null)
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun MainScreen(server: Server) {
        var tab by rememberSaveable { mutableIntStateOf(0) }

        Scaffold(
            bottomBar = {
                val colors = NavigationBarItemDefaults.colors(selectedIconColor = Blue, selectedTextColor = Blue)
                NavigationBar {
                    NavigationBarItem(tab == 0, { tab = 0 }, { Icon(Icons.Filled.Terminal, null) }, label = { Text("Terminal") }, colors = colors)
                    NavigationBarItem(tab == 1, { tab = 1 }, { Icon(Icons.Filled.Computer, null) }, label = { Text(tr("System", "Sistema")) }, colors = colors)
                    NavigationBarItem(tab == 2, { tab = 2 }, { Icon(Icons.Filled.Settings, null) }, label = { Text(tr("Settings", "Definições")) }, colors = colors)
                }
            }
        ) { padding ->
            Box(
                Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .consumeWindowInsets(padding)
                    .imePadding()
            ) {
                // o terminal fica sempre montado para nao perder a ligacao ao mudar de separador
                AndroidView(
                    factory = {
                        (webView.parent as? ViewGroup)?.removeView(webView)
                        webView
                    },
                    modifier = Modifier.fillMaxSize()
                )
                val overlay = Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)
                when (tab) {
                    1 -> SystemScreen(server, overlay) { tab = 0 }
                    2 -> SettingsScreen(server, overlay) { onSaved(it); tab = 0 }
                }
            }
        }
    }

    @Composable
    private fun SystemScreen(server: Server, modifier: Modifier, onConsole: () -> Unit) {
        val scope = rememberCoroutineScope()
        var host by remember { mutableStateOf(tr("Connecting…", "A ligar…")) }
        var volume by remember { mutableStateOf("") }
        var confirm by remember { mutableStateOf<Pair<String, String>?>(null) }
        var tailscale by remember { mutableStateOf<Boolean?>(null) }
        var choosing by remember { mutableStateOf(false) }

        suspend fun refreshTailscale() {
            runCatching { server.get("/api/tailscale") }.onSuccess {
                tailscale = if (it.getBoolean("installed")) it.getBoolean("running") else null
            }
        }

        suspend fun refreshVolume() {
            runCatching { server.get("/api/volume") }.onSuccess {
                volume = when {
                    it.isNull("volume") -> ""
                    it.getBoolean("muted") -> tr("Muted", "Sem som")
                    else -> "Volume ${it.getInt("volume")}%"
                }
            }
        }

        LaunchedEffect(server) {
            host = runCatching { server.get("/api/ping") }
                .map { "${it.getString("user")}@${it.getString("host")}" }
                .getOrElse { it.message ?: tr("No connection", "Sem ligação") }
            refreshVolume()
            refreshTailscale()
        }

        fun doAction(action: String) {
            scope.launch {
                runCatching { server.action(action) }
                    .onSuccess { if (!it.getBoolean("ok")) toast(it.optString("error", tr("Failed", "Falhou"))) }
                    .onFailure { toast(it.message ?: tr("No connection", "Sem ligação")) }
                refreshVolume()
                refreshTailscale()
            }
        }

        Column(
            modifier.verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Text(host, style = MaterialTheme.typography.titleLarge)
            if (volume.isNotEmpty()) Text(volume, color = MaterialTheme.colorScheme.onSurfaceVariant)

            Section(tr("Media", "Multimédia")) {
                ActionButton(Icons.Filled.SkipPrevious, tr("Previous", "Anterior")) { doAction("prev") }
                ActionButton(Icons.Filled.PlayArrow, tr("Play/Pause", "Play/Pausa")) { doAction("play_pause") }
                ActionButton(Icons.Filled.SkipNext, tr("Next", "Seguinte")) { doAction("next") }
            }
            Section("Volume") {
                ActionButton(Icons.Filled.VolumeDown, "-5%") { doAction("vol_down") }
                ActionButton(Icons.Filled.VolumeOff, tr("Mute", "Mudo")) { doAction("mute") }
                ActionButton(Icons.Filled.VolumeUp, "+5%") { doAction("vol_up") }
            }
            Section(tr("System", "Sistema")) {
                ActionButton(Icons.Filled.Lock, tr("Lock", "Bloquear")) { doAction("lock") }
                ActionButton(Icons.Filled.Bedtime, tr("Suspend", "Suspender")) { confirm = "suspend" to tr("Suspend the PC?", "Suspender o PC?") }
            }
            Section("") {
                ActionButton(Icons.Filled.RestartAlt, tr("Restart", "Reiniciar")) { confirm = "reboot" to tr("Restart the PC?", "Reiniciar o PC?") }
                ActionButton(Icons.Filled.PowerSettingsNew, tr("Shut down", "Desligar")) { confirm = "poweroff" to tr("Shut down the PC?", "Desligar o PC?") }
            }
            tailscale?.let { on ->
                Section(tr("Network", "Rede")) {
                    Surface(
                        Modifier.weight(1f),
                        shape = MaterialTheme.shapes.medium,
                        color = MaterialTheme.colorScheme.secondaryContainer
                    ) {
                        Row(
                            Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Icon(Icons.Filled.VpnLock, null)
                            Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
                                Text("Tailscale")
                                Text(
                                    if (on) tr("On", "Ligado") else tr("Off", "Desligado"),
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Switch(on, { want ->
                                when {
                                    want -> doAction("tailscale_up")
                                    server.host.startsWith("100.") ->
                                        confirm = "tailscale_down" to tr("Turn off Tailscale?", "Desligar o Tailscale?")
                                    else -> doAction("tailscale_down")
                                }
                            })
                        }
                    }
                }
            }
            Section("Terminal") {
                ActionButton(Icons.Filled.AddBox, tr("New console", "Nova consola")) { choosing = true }
            }
        }

        if (choosing) ConsoleDialog(onDismiss = { choosing = false }) { kind ->
            choosing = false
            webView.evaluateJavascript("openConsole('$kind')", null)
            onConsole()
        }

        confirm?.let { (action, question) ->
            AlertDialog(
                onDismissRequest = { confirm = null },
                title = { Text(question) },
                text = { Text(tr("You will lose the connection to the PC.", "Vais perder a ligação ao PC.")) },
                confirmButton = { TextButton({ confirm = null; doAction(action) }) { Text(tr("Yes", "Sim")) } },
                dismissButton = { TextButton({ confirm = null }) { Text(tr("Cancel", "Cancelar")) } }
            )
        }
    }

    @Composable
    private fun ConsoleDialog(onDismiss: () -> Unit, onPick: (String) -> Unit) {
        AlertDialog(
            onDismissRequest = onDismiss,
            title = { Text(tr("Console type", "Tipo de consola")) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf("Konsole", "Kitty", "Herdr").forEach { name ->
                        FilledTonalButton(
                            onClick = { onPick(name.lowercase()) },
                            modifier = Modifier.fillMaxWidth().height(56.dp),
                            shape = MaterialTheme.shapes.medium
                        ) { Text(name) }
                    }
                }
            },
            confirmButton = { TextButton(onDismiss) { Text(tr("Cancel", "Cancelar")) } }
        )
    }

    @Composable
    private fun Section(title: String, content: @Composable RowScope.() -> Unit) {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (title.isNotEmpty()) Text(title, color = MaterialTheme.colorScheme.primary)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), content = content)
        }
    }

    @Composable
    private fun RowScope.ActionButton(icon: ImageVector, label: String, onClick: () -> Unit) {
        FilledTonalButton(
            onClick = onClick,
            modifier = Modifier.weight(1f).height(72.dp),
            shape = MaterialTheme.shapes.medium,
            contentPadding = PaddingValues(4.dp)
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Icon(icon, null)
                Text(label, style = MaterialTheme.typography.labelMedium, maxLines = 1)
            }
        }
    }

    @Composable
    private fun SettingsScreen(server: Server?, modifier: Modifier, onSave: (Server) -> Unit) {
        val scope = rememberCoroutineScope()
        var host by remember(server) { mutableStateOf(server?.host ?: "") }
        var port by remember(server) { mutableStateOf(server?.port?.toString() ?: "") }
        var error by remember { mutableStateOf<String?>(null) }
        var busy by remember { mutableStateOf(false) }

        val scanner = rememberLauncherForActivityResult(ScanContract()) { result ->
            val text = result.contents ?: return@rememberLauncherForActivityResult
            val qr = PairingQr.parse(text)
            if (qr == null) {
                error = tr("This QR code is not from DMR Remote", "Este QR não é do DMR Remote")
                return@rememberLauncherForActivityResult
            }
            busy = true
            error = null
            scope.launch {
                runCatching { Server.pair(qr, Build.MODEL) }
                    .onSuccess { onSave(it) }
                    .onFailure { error = it.message ?: tr("Could not pair", "Não consegui emparelhar") }
                busy = false
            }
        }

        Column(
            modifier.verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Text("DMR Remote", style = MaterialTheme.typography.headlineMedium)
            Text(
                if (server == null) tr(
                    "In the PC app press Pair phone, then scan the QR code here. " +
                        "The connection is encrypted and only accepts that PC's certificate.",
                    "Na app do PC carrega em Emparelhar telemóvel e lê aqui o QR. " +
                        "A ligação fica encriptada e só aceita o certificado desse PC."
                )
                else tr(
                    "To switch PC, or if you revoked this phone, scan a new QR code.",
                    "Para mudar de PC, ou se revogaste este telemóvel, lê um QR novo."
                ),
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
            Button(
                enabled = !busy,
                colors = ButtonDefaults.buttonColors(White, Ink),
                modifier = Modifier.fillMaxWidth(),
                onClick = {
                    scanner.launch(
                        ScanOptions().setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                            .setPrompt(tr("Point at the QR code in the PC app", "Aponta para o QR na app do PC"))
                            .setBeepEnabled(false)
                            .setOrientationLocked(false)
                    )
                }
            ) {
                Icon(Icons.Filled.QrCodeScanner, null)
                Spacer(Modifier.width(8.dp))
                Text(if (busy) tr("Pairing…", "A emparelhar…") else tr("Scan QR", "Ler QR"))
            }

            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }

            HorizontalDivider()
            Text(tr("Language", "Idioma"), color = MaterialTheme.colorScheme.primary)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("en" to "English", "pt" to "Português").forEach { (code, name) ->
                    FilterChip(Lang.code == code, {
                        Lang.set(this@MainActivity, code)
                        webView.evaluateJavascript("setLang('$code')", null)
                    }, label = { Text(name) })
                }
            }

            if (server != null) {
                HorizontalDivider()
                Text(tr("Connection", "Ligação"), color = MaterialTheme.colorScheme.primary)
                OutlinedTextField(host, { host = it.trim() }, label = { Text(tr("PC IP or name", "IP ou nome do PC")) },
                    singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(port, { port = it.filter(Char::isDigit) }, label = { Text(tr("Port", "Porta")) },
                    singleLine = true, modifier = Modifier.fillMaxWidth(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
                Text(
                    tr("PC certificate: ", "Certificado do PC: ") + server.fingerprint.take(32).chunked(4).joinToString(" ") + " …",
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = FontFamily.Monospace,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Button(
                    enabled = host.isNotEmpty() && port.isNotEmpty() && !busy,
                    colors = ButtonDefaults.buttonColors(White, Ink),
                    modifier = Modifier.fillMaxWidth(),
                    onClick = {
                        val candidate = server.copy(host = host, port = port.toInt())
                        busy = true
                        error = null
                        scope.launch {
                            runCatching { candidate.get("/api/ping") }
                                .onSuccess { onSave(candidate) }
                                .onFailure { error = it.message ?: tr("Could not connect", "Não consegui ligar") }
                            busy = false
                        }
                    }
                ) { Text(if (busy) tr("Testing…", "A testar…") else tr("Save and connect", "Guardar e ligar")) }
            }
        }
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
}
