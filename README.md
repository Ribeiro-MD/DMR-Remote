# DMR Remote

Control your Arch PC from your phone: a real terminal (good enough for Claude Code), system buttons and Tailscale.

## PC (Arch)

```bash
cd pc
./install.sh
```
It will work on:
- Arch Linux with KDE (confirmed)
- EndeavourOS
- CachyOS
- Manjaro KDE
- Garuda Linux (KDE editions)
- ArcoLinux
- BigLinux

It will probably work on any Arch-based distro with KDE Plasma 6.

**Want it on your system?** Help is welcome:

- [Port it to the Linux you use](https://github.com/Ribeiro-MD/DMR-Remote/issues/6)
- [Challenge: bring it to Windows](https://github.com/Ribeiro-MD/DMR-Remote/issues/1)



Open **DMR Remote** from the KDE menu or the desktop shortcut. It only shares while the app is open.

## Android

**[Download the APK](https://github.com/Ribeiro-MD/DMR-Remote/releases/download/v1.3.2/DMR-Remote-1.3.2.apk)** (version 1.3.2, 16 MB, Android 8 or newer)

SHA-256, to check the file:

```
86a4b467e2c36011ae01a5122785407c80df7aa5aeaccf7b7211aef1e26c5846
```


To pair: in the PC app, start sharing and press **Pair phone**; on the phone, go to **Settings → Scan QR** and point at the
QR code. Everything is filled in for you, and the connection is encrypted (HTTPS/WSS) and tied to that PC's certificate.
Paired phones are listed in the PC app, each with its own token, and **Revoke** cuts off one of them right away.

To type in Konsole tabs from the phone, Konsole needs *Enable the security sensitive parts of the DBus API* turned on
(`install.sh` does it). It only applies to Konsole windows opened after that.

### Consoles

**System - Terminal - New console** opens a window on the PC and shows it on the phone. There are three types:

- **Konsole**: windows you already had open on the PC show up too.
- **Kitty**: only windows opened by the app show up, because only those have remote control turned on.
- **Herdr**: opens Kitty (or Konsole, if Kitty is not installed) with the `herdr` command already running.

The **+** in the terminal tabs opens a console that only exists on the phone.

### Language

Both apps are in English by default. For Portuguese: on the phone, **Settings -> Language**; on the PC, the **Português**
option in the window (it changes when you reopen the app).

### Specs used

| App | RAM | |
|---|---|---|
| PC | 65 to 76 MB | Measured with one phone connected |
| Phone | about 180 MB (150 to 250 MB) |

On the PC, each console adds the memory of whatever runs in it. On the phone, most of it should be the WebView that runs the
terminal.

## Tailscale

The **System - Network** section has a switch to turn the PC's Tailscale on and off. For it to work without root, your user
must be a Tailscale operator (`install.sh` does this):

```bash
sudo tailscale set --operator=$USER
```

If you are connected to the PC through its Tailscale IP (`100.x`), turning it off drops the connection and you can't turn it
back on from the app, so the app asks for confirmation.

## Control by Claude

Claude Code can use the app's consoles (the same ones you see on the phone) through an MCP server.

Register the MCP server (`install.sh` already does it if you have `claude` installed):

```bash
claude mcp add -s user dmr-consolas -- ~/.local/bin/dmr-mcp.py
```

To use it:

1. Open the app on the PC, start sharing and turn on **Allow control by Claude** (it is always off at first).
2. While it is on, a blue bar shows the last thing Claude did. **Stop Claude** cuts its access right away.
3. In Claude Code, ask for something like:

   > open a console, run pacman -Syu and tell me what failed

   It calls `criar_consola`, then `enviar_texto` with `sudo pacman -Syu`. Because of the `sudo`, an approval request shows up
   on the PC and on the phone. If you approve, it waits with `esperar_saida` and reads the result with `ler_saida`.

The tools have Portuguese names:

| Tool | What it does |
|---|---|
| `listar_consolas` | Lists the consoles |
| `criar_consola` | Opens a console |
| `enviar_texto` | Types text |
| `enviar_tecla` | Sends a key (ctrl+c, ctrl+d, ctrl+z, esc, tab, arrows) |
| `ler_saida` | Reads the output (no ANSI codes, last 2000 lines) |
| `esperar_saida` | Waits for a regex, or until the output stops, with a timeout |
| `fechar_consola` | Closes a console |

Security:

- The MCP server talks to the app over a unix socket at `$XDG_RUNTIME_DIR/dmr-remote/claude.sock` (permissions 600), with a
  new token every time you turn control on. The socket is only reachable from the PC itself.
- Dangerous commands (`rm -rf`, `dd`, `mkfs`, `sudo`, `pacman -R`, `chmod -R`, `reboot`…) wait for your approval; with no
  answer within 2 minutes they count as denied.
- Everything Claude types is logged in the **Claude** tab of the PC app.
- On the phone, the consoles it is using have a **Claude** badge and a **Take control** button for that console only.

## Security: pairing and encryption

### Protocol

1. On first run the PC generates an EC P-256 key and a self-signed certificate (10 years). The server only speaks TLS 1.2+.
2. **Pair phone** creates a random 128-bit code, single use, valid for 2 minutes and only while the QR window is open (the
   5th wrong attempt cancels it). The QR code carries
   `dmr://pair?h=<IPs>&p=<port>&c=<code>&fp=<SHA-256 of the certificate>`.
3. The phone connects over HTTPS to each IP in the QR code and only accepts the certificate whose SHA-256 is `fp` (pinning;
   there is no CA or hostname check, because the IP changes with the network).
4. `POST /api/pair` exchanges the code for a 256-bit token for that phone only. The PC stores just the token's hash.
5. From then on every request (HTTPS and the terminal's `wss://` WebSocket) carries `Authorization: Bearer <token>`.

```mermaid
sequenceDiagram
    actor U as User
    participant PC as PC app
    participant T as Phone
    U->>PC: Pair phone
    PC->>PC: single-use code (2 min)
    PC-->>U: QR with IPs, port, code and certificate fp
    U->>T: Scan QR
    T->>PC: TLS handshake
    PC-->>T: self-signed certificate
    T->>T: SHA-256(certificate) == fp? otherwise abort
    T->>PC: POST /api/pair {code, name}
    PC->>PC: checks and spends the code, stores the token hash
    PC-->>T: {token}
    PC-->>U: closes the QR, phone shows in the list
    T->>PC: wss /ws/term with Authorization Bearer token
    U->>PC: Revoke
    PC--xT: closes the WebSocket, token no longer valid
```

### Threat model

- **Someone on the same network listening or impersonating the PC (MITM):** everything goes over TLS and the phone only
  accepts the certificate it saw in the QR code, so they can't read or change the traffic, and the token is never sent to them.
- **Someone who photographs the QR code:** the code works once, lasts 2 minutes and only while the window is open; if it is
  used before your phone does, an extra device shows up in the list and you revoke it.
- **Lost or stolen phone:** revoke it on the PC; open connections drop right away.
- **Someone who reads the files in `~/.config/dmr-remote`:** they only see token hashes; the private key (600) would let
  them impersonate the PC, but whoever can read it already has access to your account.
- **Out of scope:** malware on the PC or the phone, and anyone who already has your PC session. If you delete
  `cert.pem`/`key.pem`, the PC generates new ones and every phone has to pair again.

### Tests

```bash
python -m unittest -v pc/test_pairing.py                                   # server: TLS, code, tokens, revoking
(cd Android && JAVA_HOME=/usr/lib/jvm/java-21-openjdk ./gradlew testDebugUnitTest)   # Android: QR parsing and pinning
```

The PC tests use a temporary HOME and don't touch the real configuration. CI runs both on every push.

## How it works inside

Notes for whoever picks this up later (a person or Claude). Code comments and commits are in Portuguese.

### Where things are

| Path | What |
|---|---|
| `pc/dmr-remote.py` | Server and PC window in a single file: aiohttp in a thread with its own event loop, tkinter window in the main thread. They talk through the `events` `queue`. |
| `pc/dmr-mcp.py` | MCP server (stdio) started by Claude Code. It has no state: each call opens the app's unix socket, sends `{token, op, args}` and returns the answer. |
| `pc/install.sh` | Installs dependencies, copies both `.py` files to `~/.local/bin`, the `.desktop` file to the menu and the desktop, the icon to `~/.local/share/icons`, turns on Konsole's D-Bus option, makes the user a Tailscale operator and registers the MCP server. |
| `pc/dmr-remote.svg` | PC icon (same drawing as the Android icon). |
| `Android/app/.../MainActivity.kt` | Compose app with 3 tabs: **Terminal** (WebView), **System** (buttons) and **Settings** (Scan QR, IP, port, language). It also has the `TerminalBridge` that opens the terminal's WebSocket in Kotlin. |
| `Android/app/.../Server.kt` | OkHttp client with pinning (`PinnedTrustManager`), QR `pair()` (`PairingQr`), the terminal's WebSocket, and the connection details saved in `SharedPreferences`. |
| `Android/app/.../Lang.kt` | The chosen language and `tr(en, pt)`, which returns the right text. The PC and `terminal.html` have their own `tr`. |
| `Android/app/src/main/assets/terminal.html` | xterm.js terminal running inside the WebView. It talks to the PC through an object that mimics a WebSocket (`nativeSocket`) and calls the Kotlin bridge, because the WebView does not accept self-signed certificates on `wss://`. |
| `Android/app/src/main/res/` | Adaptive icon (background, foreground and monochrome layer). |

**Important:** the PC runs the copy in `~/.local/bin`, not the one in the repo. After changing `pc/`, run `install.sh` again
(or copy the files by hand) and restart the PC app.

### Configuration on the PC

In `~/.config/dmr-remote/`:

| File | What |
|---|---|
| `cert.pem`, `key.pem` | TLS certificate and key (600) |
| `devices.json` | Paired phones: id, name, SHA-256 hash of the token, created and last seen (600) |
| `config.json` | `port` (8765 by default), `autostart` (starts sharing when the window opens) and `lang` (`en` or `pt`) |
| `claude-token` | Only exists while control by Claude is on |

### HTTPS API (port 8765)

Every request except pairing carries the phone's token in `Authorization: Bearer <token>` (`auth` middleware). There is no
plain HTTP and no `?token=`.

- `POST /api/pair` with `{code, name}` → `{token, id, host}` (no token; only with the code of the open QR window)
- `GET /api/ping` → `{host, user}`
- `GET /api/volume` → `{volume, muted}` (through `wpctl`)
- `GET /api/tailscale` → `{installed, running}`
- `POST /api/action` with `{"action": ...}` → `{ok, error}`. Actions: `vol_up`, `vol_down`, `mute`, `play_pause`, `next`,
  `prev`, `lock`, `suspend`, `reboot`, `poweroff`, `tailscale_up`, `tailscale_down` (the `ACTIONS` dictionary).
- `GET /ws/term?cols=&rows=&id=` → the terminal's WebSocket (`wss://`).

### WebSocket protocol (JSON messages with a `t` field)

From the phone to the PC:

| `t` | What |
|---|---|
| `i` | Typed keys |
| `r` | Resize (`c` and `r`) |
| `new` | New console that only exists on the phone |
| `open` | Opens a window on the PC; `kind` is `konsole`, `kitty` or `herdr` |
| `konsole` | Same as `open` with Konsole, kept for APK 1.0 |
| `attach` | Switches console |
| `close` | Closes a console |
| `answer` | Approves or denies a request from Claude |
| `block` | Takes control of a console from Claude, or gives it back |

From the PC to the phone:

| `t` | What |
|---|---|
| `o` | Terminal output |
| `attach` | Current console and its history |
| `list` | Open consoles |
| `screen` | Full screen of a Konsole or Kitty window |
| `err` | Error |
| `ask` | Approval request |
| `answered` | The request was answered |

The app's own consoles (`c1`, `c2`…) are PTYs created by the server. Konsole tabs are read and written over D-Bus (`qdbus`)
and Kitty windows through remote control (`kitten @`, one socket per window), with the screen sent every 0.4 s.

### Building the APK locally

Use `./gradlew` inside `Android/` (Gradle 8.11.1, the same as GitHub Actions), not the system `gradle` (9.x). `JAVA_HOME` must be a JDK 17 or
21: with JDK 25 the build fails right away with an error that only shows the version (`25.0.x`). The SDK path goes in
`local.properties` (`sdk.dir=/home/<user>/Android/Sdk`, outside git).

```bash
cd Android
JAVA_HOME=/usr/lib/jvm/java-21-openjdk ./gradlew assembleDebug
# APK in Android/app/build/outputs/apk/debug/app-debug.apk
```
