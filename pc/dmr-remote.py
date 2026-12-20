#!/usr/bin/env python3
# DMR Remote - app no PC para controlar o Arch pelo telemovel.
# So partilha enquanto a janela estiver aberta.
import asyncio
import base64
import codecs
import datetime
import fcntl
import hashlib
import json
import os
import pty
import pwd
import queue
import re
import secrets
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import termios
import threading
import time
import tkinter as tk
from collections import deque
from pathlib import Path

from aiohttp import web, WSMsgType
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

CONFIG_DIR = Path.home() / ".config" / "dmr-remote"
DEVICES_FILE = CONFIG_DIR / "devices.json"
CONFIG_FILE = CONFIG_DIR / "config.json"
CLAUDE_TOKEN = CONFIG_DIR / "claude-token"
CERT_FILE = CONFIG_DIR / "cert.pem"
KEY_FILE = CONFIG_DIR / "key.pem"
RUN_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "dmr-remote"
CLAUDE_SOCK = RUN_DIR / "claude.sock"
SCROLLBACK = 200_000
LINES = 2000

ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[P^_][^\x1b]*\x1b\\|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[ -/]*[0-~]")
CONTROL = re.compile(r"[\x00-\x07\x0b-\x1f\x7f]")

ACTIONS = {
    "vol_up": ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"],
    "vol_down": ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"],
    "mute": ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"],
    "play_pause": ["playerctl", "play-pause"],
    "next": ["playerctl", "next"],
    "prev": ["playerctl", "previous"],
    "suspend": ["systemctl", "suspend"],
    "reboot": ["systemctl", "reboot"],
    "poweroff": ["systemctl", "poweroff"],
    "tailscale_up": ["tailscale", "up"],
    "tailscale_down": ["tailscale", "down"],
}


def read_lang():
    try:
        return json.loads(CONFIG_FILE.read_text()).get("lang", "en")
    except (OSError, ValueError, AttributeError):
        return "en"


LANG = read_lang()


def tr(en, pt):
    return pt if LANG == "pt" else en


ACTION_NAMES = {
    "vol_up": "Volume +", "vol_down": "Volume -", "mute": tr("Mute", "Mudo"), "play_pause": tr("Play/Pause",
                                                                                               "Play/Pausa"),
    "next": tr("Next track", "Faixa seguinte"), "prev": tr("Previous track", "Faixa anterior"), "lock": tr("Lock screen",
                                                                                                           "Bloquear ecrã"),
    "suspend": tr("Suspend", "Suspender"), "reboot": tr("Restart", "Reiniciar"), "poweroff": tr("Shut down",
                                                                                                "Desligar"),
    "tailscale_up": tr("Turn on Tailscale", "Ligar Tailscale"), "tailscale_down": tr("Turn off Tailscale",
                                                                                     "Desligar Tailscale"),
}

KEYS = {
    "esc": "\x1b", "tab": "\t", "enter": "\r", "backspace": "\x7f",
    "cima": "\x1b[A", "baixo": "\x1b[B", "direita": "\x1b[C", "esquerda": "\x1b[D",
    "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C", "left": "\x1b[D",
}

# o que o Claude escrever e bater nisto fica a espera da minha aprovacao
DANGER = [re.compile(p) for p in (
    r"\brm\s+(.*\s)?(-\w*[rRf]|--recursive|--force)", r"\bdd\b", r"\bmkfs", r"\b(wipefs|fdisk|sfdisk|parted|sgdisk|shred)\b",
    r"\b(shutdown|reboot|poweroff|halt)\b", r"\bsystemctl\s+(reboot|poweroff|halt|suspend|hibernate|kexec)",
    r"\bpacman\s+(.*\s)?-R", r"\b(chmod|chown|chgrp)\s+(.*\s)?(-\w*R|--recursive)", r"\b(sudo|doas|su|pkexec|run0)\b",
    r">\s*/dev/(sd|nvme|mmcblk|disk)", r":\(\)\s*\{", r"\bmv\s+(.*\s)?/\s*$",
)]
ASK_TIMEOUT = 120
PAIR_TIMEOUT = 120

events = queue.Queue()


def log(text):
    events.put(("log", time.strftime("%H:%M"), text))


def claude_log(text):
    events.put(("claude", time.strftime("%H:%M:%S"), text))


class ClaudeError(Exception):
    pass


# ---------- configuracao ----------

def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def load_devices():
    try:
        return json.loads(DEVICES_FILE.read_text())
    except (OSError, ValueError):
        return []


def save_devices(devices):
    # so guarda o hash de cada token: quem ler o ficheiro nao consegue ligar-se
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DEVICES_FILE.touch(0o600)
    DEVICES_FILE.write_text(json.dumps(devices, indent=2))


def load_cert():
    # certificado autoassinado feito na 1.a vez; o telemovel confia nele pela impressao digital que vem no QR
    if not (CERT_FILE.exists() and KEY_FILE.exists()):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"DMR Remote {socket.gethostname()}")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=3650))
                .sign(key, hashes.SHA256()))
        KEY_FILE.touch(0o600)
        KEY_FILE.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        CERT_FILE.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    cert = x509.load_pem_x509_certificate(CERT_FILE.read_bytes())
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(CERT_FILE, KEY_FILE)
    return ctx, cert.fingerprint(hashes.SHA256()).hex()


def load_config():
    try:
        return {"port": 8765, "autostart": True, **json.loads(CONFIG_FILE.read_text())}
    except (OSError, ValueError):
        return {"port": 8765, "autostart": True}


def save_config(cfg):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def clean_line(raw):
    # o \r reescreve a linha (barras de progresso, prompt do zsh): fica a ultima versao
    parts = [p for p in ANSI.sub("", raw).split("\r") if p]
    out = []
    for ch in parts[-1] if parts else "":
        if ch == "\b":
            if out:
                out.pop()
        else:
            out.append(ch)
    return CONTROL.sub("", "".join(out)).rstrip()


def clean(text):
    return "\n".join(clean_line(l) for l in text.split("\n"))


def tailscale_ip():
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=2).stdout
        return out.split()[0] if out.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def local_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            return s.getsockname()[0]
    except OSError:
        return None


# ---------- terminal ----------

class Client:
    def __init__(self, ws, cols, rows, device):
        self.ws = ws
        self.device = device
        self.shell = None
        self.cols = cols
        self.rows = rows

    def send(self, msg):
        asyncio.ensure_future(self._send(json.dumps(msg)))

    async def _send(self, text):
        try:
            await self.ws.send_str(text)
        except (ConnectionError, RuntimeError):
            pass


class Shell:
    def __init__(self, sid, on_end, name=""):
        self.id = sid
        self.name = name
        self.on_end = on_end
        self.pid = None
        self.fd = None
        self.buffer = ""
        self.clients = set()
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        # saida limpa, por linhas, para o Claude
        self.lines = deque(maxlen=LINES)
        self.total = 0
        self.pending = ""
        self.listeners = set()
        self.last = time.time()
        self.claude_at = 0
        self.claude_read = 0
        self.claude_line = ""
        self.blocked = False

    @property
    def title(self):
        return self.name or f"Terminal {self.id[1:]}"

    def start(self, cols, rows, cwd=None):
        shell = pwd.getpwuid(os.getuid()).pw_shell or "/bin/bash"
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(cwd or Path.home())
            os.environ["TERM"] = "xterm-256color"
            os.environ["COLORTERM"] = "truecolor"
            os.execvp(shell, [shell, "-l"])
        self.pid, self.fd = pid, fd
        self.resize(cols, rows)
        asyncio.get_running_loop().add_reader(fd, self._read)

    def _read(self):
        try:
            data = os.read(self.fd, 65536)
        except OSError:
            data = b""
        if not data:
            self._close()
            self.on_end(self)
            return
        text = self.decoder.decode(data)
        self.buffer = (self.buffer + text)[-SCROLLBACK:]
        self.last = time.time()
        *done, self.pending = (self.pending + text).split("\n")
        self.lines.extend(clean_line(l) for l in done)
        self.total += len(done)
        self.pending = self.pending[-20000:]
        for c in list(self.clients):
            c.send({"t": "o", "d": text})
        for f in list(self.listeners):
            f(text)

    def tail(self, n, since=None):
        if since is not None:
            n = min(n, self.total - since)
        lines = list(self.lines)[-n:] if n > 0 else []
        last = clean_line(self.pending)
        return lines + [last] if last else lines

    def state(self):
        try:
            pgid = os.tcgetpgrp(self.fd)
            if pgid == self.pid:
                return "livre"
            return "a correr " + Path(f"/proc/{pgid}/comm").read_text().strip()
        except (OSError, TypeError):
            return "?"

    def cwd(self):
        try:
            return os.readlink(f"/proc/{self.pid}/cwd")
        except OSError:
            return "?"

    def _close(self):
        if self.fd is None:
            return
        asyncio.get_running_loop().remove_reader(self.fd)
        os.close(self.fd)
        # apanha o processo sem bloquear o loop
        threading.Thread(target=self._reap, args=(self.pid,), daemon=True).start()
        self.fd = None

    @staticmethod
    def _reap(pid):
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass

    def write(self, text):
        if self.fd is not None:
            os.write(self.fd, text.encode())

    def resize(self, cols, rows):
        if self.fd is not None:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def signal(self, sig):
        try:
            os.killpg(os.getpgid(self.pid), sig)
        except (ProcessLookupError, PermissionError):
            pass

    def kill(self):
        # SIGHUP primeiro; se alguma coisa o ignorar, SIGKILL passado 2s
        self.signal(signal.SIGHUP)
        asyncio.get_running_loop().call_later(
            2, lambda: self.fd is not None and self.signal(signal.SIGKILL))


class KonsoleTab:
    """Uma aba do Konsole aberta no PC, lida e escrita por D-Bus."""
    kind = "Konsole"

    def __init__(self, service, path, name):
        self.id = "k" + service.rsplit("-", 1)[1] + "-" + path.rsplit("/", 1)[1]
        self.service = service
        self.path = path
        self.name = name
        self.clients = set()
        self.screen = None
        self.lock = asyncio.Lock()

    async def read(self):
        return await qdbus(self.service, self.path, "getAllDisplayedText", "false")

    async def send(self, text):
        try:
            await qdbus(self.service, self.path, "sendText", text)
        except KonsoleError as e:
            if "AccessDenied" in str(e) or "disabled" in str(e):
                raise KonsoleError(tr(
                    "Konsole does not allow typing. In that window turn on Configure Konsole → General → "
                    "\"Enable the security sensitive parts of the DBus API\" (windows opened before you "
                    "turn it on do not pick it up by themselves)",
                    "O Konsole não deixa escrever. Nessa janela ativa Configurar o Konsole → Geral → "
                    "\"Enable the security sensitive parts of the DBus API\" (as janelas abertas "
                    "antes de a ligares não a apanham sozinhas)"))
            raise

    async def close(self):
        pid = int(await qdbus(self.service, self.path, "processId"))
        if pid > 0:  # 0 = o shell ja morreu; um kill(0) apanhava esta app
            os.kill(pid, signal.SIGHUP)
            await asyncio.sleep(0.3)
        # para o Konsole um shell morto por sinal "estoirou" e a aba fica aberta: se for a unica, fecha a janela
        paths = [p for p in (await qdbus(self.service)).splitlines() if p.startswith("/Sessions/")]
        if paths == [self.path]:
            await qdbus(self.service, "/MainApplication", "org.qtproject.Qt.QCoreApplication.quit")

    def write(self, text):
        asyncio.ensure_future(self._write(text))

    async def _write(self, text):
        # o lock do asyncio e FIFO, por isso as teclas chegam por ordem
        async with self.lock:
            try:
                await self.send(text)
            except KonsoleError as e:
                for c in list(self.clients):
                    c.send({"t": "err", "d": str(e)})

    def resize(self, cols, rows):
        pass

    def kill(self):
        asyncio.ensure_future(self._kill())

    async def _kill(self):
        try:
            await self.close()
        except (KonsoleError, ValueError, ProcessLookupError):
            pass


class KittyTab(KonsoleTab):
    """Uma janela do Kitty aberta por esta app, lida e escrita pelo socket de controlo remoto."""
    kind = "Kitty"

    def __init__(self, sock, window, name):
        super().__init__(f"kitty-{sock.name}", f"/{window}", name)
        self.id = f"{sock.name}-{window}"
        self.sock = sock
        self.window = window

    async def read(self):
        return (await self.kitten("get-text")).rstrip("\n")

    async def send(self, text):
        await self.kitten("send-text", "--stdin", stdin=text)

    async def close(self):
        await self.kitten("close-window")

    def kitten(self, cmd, *args, stdin=None):
        return run("kitten", "@", "--to", f"unix:{self.sock}", cmd, "--match", f"id:{self.window}", *args, stdin=stdin)


class KonsoleError(Exception):
    pass


async def run(*args, stdin=None):
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError:
        raise KonsoleError(tr(f"{args[0]} is missing", f"falta o {args[0]}"))
    out, err = await proc.communicate(stdin.encode() if stdin is not None else None)
    if proc.returncode:
        raise KonsoleError((err or out).decode().strip())
    return out.decode().rstrip("\n")


def qdbus(*args):
    return run("qdbus6", *args)


async def kitty_tabs():
    # so as janelas abertas por esta app tem socket aqui; as outras nao aceitam controlo remoto
    tabs = []
    for sock in sorted(RUN_DIR.glob("kitty*")):
        try:
            windows = json.loads(await run("kitten", "@", "--to", f"unix:{sock}", "ls"))
        except (KonsoleError, ValueError):
            continue
        tabs += [KittyTab(sock, w["id"], w["title"]) for o in windows for t in o["tabs"] for w in t["windows"]]
    return tabs


async def konsole_tabs():
    try:
        services = [l.strip() for l in (await qdbus()).splitlines()
                    if l.strip().startswith("org.kde.konsole-")]
    except KonsoleError:
        return []
    tabs = []
    for service in services:
        try:
            paths = [p for p in (await qdbus(service)).splitlines()
                     if p.startswith("/Sessions/")]
        except KonsoleError:
            continue
        for path in sorted(paths, key=lambda p: int(p.rsplit("/", 1)[1])):
            try:
                title = await qdbus(service, path, "title", "1")
            except KonsoleError:
                continue
            tabs.append(KonsoleTab(service, path, title))
    return tabs


# ---------- servidor ----------

class Server:
    def __init__(self):
        self.devices = load_devices()
        self.pairing = None  # (codigo, expira, tentativas falhadas) enquanto o QR esta aberto
        self.ssl, self.fingerprint = load_cert()
        self.shells = {}
        self.konsoles = {}
        self.konsole_task = None
        self.refresh_lock = asyncio.Lock()
        self.claude_task = None
        self.claude = None
        self.claude_token = None
        self.claude_tasks = set()
        self.asks = {}
        self.next_ask = 1
        self.next_id = 1
        self.ws_clients = set()
        self.loop = None
        self.runner = None
        self.thread = None

    @property
    def running(self):
        return self.runner is not None

    def start(self, port):
        ready = threading.Event()
        error = []

        def run():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            try:
                self.loop.run_until_complete(self._start(port))
            except OSError as e:
                error.append(e)
                ready.set()
                return
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        ready.wait(5)
        if error:
            self.runner = None
            raise error[0]

    async def _start(self, port):
        app = web.Application(middlewares=[self.auth])
        app.router.add_get("/api/ping", self.ping)
        app.router.add_post("/api/pair", self.pair)
        app.router.add_get("/api/volume", self.volume)
        app.router.add_get("/api/tailscale", self.tailscale)
        app.router.add_post("/api/action", self.action)
        app.router.add_get("/ws/term", self.terminal)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, port=port, ssl_context=self.ssl)
        try:
            await site.start()
        except OSError:
            await runner.cleanup()
            raise
        self.runner = runner
        self.konsole_task = asyncio.ensure_future(self.watch_konsole())
        self.claude_task = asyncio.ensure_future(self.watch_claude())

    def stop(self):
        if not self.running:
            return
        fut = asyncio.run_coroutine_threadsafe(self._stop(), self.loop)
        try:
            fut.result(5)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.runner = None

    async def _stop(self):
        await self.claude_off()
        self.claude_task.cancel()
        if self.konsole_task:
            self.konsole_task.cancel()
        self.konsoles.clear()
        for shell in list(self.shells.values()):
            shell.signal(signal.SIGHUP)
            shell._close()
        self.shells.clear()
        for c in list(self.ws_clients):
            await c.ws.close()
        await self.runner.cleanup()

    def clients(self):
        return len(self.ws_clients)

    # sessoes

    def terms(self):
        return [*self.shells.values(), *self.konsoles.values()]

    def find(self, tid):
        return self.shells.get(tid) or self.konsoles.get(tid)

    def term_list(self):
        return [{"id": s.id, "name": s.title, "claude": self.claude_active(s), "blocked": s.blocked}
                for s in self.shells.values()] + \
               [{"id": k.id, "name": f"{k.kind}: {k.name}", "konsole": True} for k in self.konsoles.values()]

    async def watch_konsole(self):
        tick = 0
        while True:
            try:
                if tick % 5 == 0:
                    await self.refresh_konsole()
                tick += 1
                for tab in list(self.konsoles.values()):
                    if tab.clients:
                        await self.send_screen(tab)
            except Exception as e:
                log(f"Konsole: {e}")
            await asyncio.sleep(0.4)

    async def refresh_konsole(self):
        # um de cada vez: uma procura antiga nao pode apagar a janela que outra acabou de encontrar
        async with self.refresh_lock:
            self.update_konsole([*await konsole_tabs(), *await kitty_tabs()])

    def update_konsole(self, tabs):
        found = {}
        for tab in tabs:
            old = self.konsoles.get(tab.id)
            if old:
                old.name = tab.name
                tab = old
            found[tab.id] = tab
        before = [(k.id, k.name) for k in self.konsoles.values()]
        gone = [k for tid, k in self.konsoles.items() if tid not in found]
        self.konsoles = found
        for tab in gone:
            self.term_ended(tab)
        if before != [(k.id, k.name) for k in found.values()] and not gone:
            self.send_list()

    async def send_screen(self, tab):
        try:
            text = await tab.read()
        except KonsoleError:
            return
        if text == tab.screen:
            return
        tab.screen = text
        lines = text.split("\n")
        msg = {"t": "screen", "d": lines, "rows": len(lines),
               "cols": max(20, max(len(l) for l in lines))}
        for c in list(tab.clients):
            c.send(msg)

    def new_shell(self, cols, rows, name="", cwd=None):
        shell = Shell(f"c{self.next_id}", self.shell_ended, name)
        self.next_id += 1
        shell.start(cols, rows, cwd)
        self.shells[shell.id] = shell
        log(tr(f"{shell.title} opened", f"{shell.title} aberto"))
        return shell

    async def open_console(self, client, kind):
        program = []
        if kind == "herdr":
            # o Herdr corre dentro de um terminal: abre um ja com ele
            path = shutil.which("herdr") or shutil.which("herdr", path=str(Path.home() / ".local/bin"))
            if not path:
                client.send({"t": "err", "d": tr("Herdr is not installed on the PC",
                                                 "O Herdr não está instalado no PC")})
                return
            program = [path]
            kind = "kitty" if shutil.which("kitty") else "konsole"
        if kind == "kitty":
            RUN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            sock = RUN_DIR / f"kitty{secrets.token_hex(4)}"
            await self.open_window(client, "Kitty", lambda tab, pid: getattr(tab, "sock", None) == sock, [
                "kitty", "-o", "allow_remote_control=socket-only", "--listen-on", f"unix:{sock}", *program])
        elif kind == "konsole":
            # cada janela nova e um processo com o seu servico org.kde.konsole-<pid>
            await self.open_window(client, "Konsole", lambda tab, pid: tab.service.endswith(f"-{pid}"),
                                   ["konsole", *(["-e", *program] if program else [])])

    async def open_window(self, client, name, is_mine, cmd):
        try:
            proc = subprocess.Popen(cmd, start_new_session=True, cwd=Path.home(),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            client.send({"t": "err", "d": tr(f"{name} is not installed on the PC",
                                             f"O {name} não está instalado no PC")})
            return
        threading.Thread(target=proc.wait, daemon=True).start()
        log(tr(f"{name} opened", f"{name} aberto"))
        for _ in range(25):
            await asyncio.sleep(0.2)
            await self.refresh_konsole()
            tab = next((k for k in self.konsoles.values() if is_mine(k, proc.pid)), None)
            if tab:
                self.attach(client, tab)
                self.send_list()
                return
        client.send({"t": "err", "d": tr(f"{name} opened but I could not connect to it",
                                         f"O {name} abriu mas não consegui ligar-me a ele")})

    def attach(self, client, shell):
        if client.shell:
            client.shell.clients.discard(client)
        client.shell = shell
        shell.clients.add(client)
        shell.resize(client.cols, client.rows)
        if isinstance(shell, KonsoleTab):
            shell.screen = None  # forca enviar o ecra no proximo ciclo
            client.send({"t": "attach", "id": shell.id, "konsole": True})
        else:
            client.send({"t": "attach", "id": shell.id, "d": shell.buffer})

    def shell_ended(self, shell):
        self.shells.pop(shell.id, None)
        log(tr(f"{shell.title} closed", f"{shell.title} fechado"))
        self.term_ended(shell)

    def term_ended(self, shell):
        orphans = list(shell.clients)
        shell.clients.clear()
        if orphans:
            target = next(iter(self.terms()), None)
            if target is None:
                target = self.new_shell(orphans[0].cols, orphans[0].rows)
            for c in orphans:
                self.attach(c, target)
        self.send_list()

    def send_list(self):
        self.broadcast({"t": "list", "terms": self.term_list()})

    def broadcast(self, msg):
        for c in list(self.ws_clients):
            c.send(msg)

    # claude

    def set_claude(self, on):
        if not self.running:
            raise ClaudeError("a partilha não está ligada")
        asyncio.run_coroutine_threadsafe(self.claude_on() if on else self.claude_off(), self.loop).result(5)

    async def claude_on(self):
        if self.claude:
            return
        RUN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        CLAUDE_SOCK.unlink(missing_ok=True)
        self.claude_token = secrets.token_urlsafe(24)
        fd = os.open(CLAUDE_TOKEN, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(self.claude_token + "\n")
        CLAUDE_TOKEN.chmod(0o600)
        old = os.umask(0o177)
        try:
            self.claude = await asyncio.start_unix_server(self.claude_call, path=str(CLAUDE_SOCK), limit=1 << 20)
        finally:
            os.umask(old)
        CLAUDE_SOCK.chmod(0o600)
        claude_log(tr("Control by Claude turned on", "Controlo por Claude ligado"))

    async def claude_off(self):
        if not self.claude:
            return
        self.claude.close()
        self.claude = None
        self.claude_token = None
        for t in list(self.claude_tasks):
            t.cancel()
        CLAUDE_SOCK.unlink(missing_ok=True)
        CLAUDE_TOKEN.unlink(missing_ok=True)
        for fut, *_ in self.asks.values():
            if not fut.done():
                fut.set_result((False, "acesso cortado"))
        claude_log(tr("Control by Claude turned off, token revoked", "Controlo por Claude desligado, token revogado"))
        self.send_list()

    def claude_active(self, s):
        return self.claude is not None and not s.blocked and time.time() - s.claude_at < 30

    async def watch_claude(self):
        # o selo no telemovel acende e apaga sozinho
        before = None
        while True:
            now = [self.claude_active(s) for s in self.shells.values()]
            if now != before:
                before = now
                self.send_list()
            await asyncio.sleep(1)

    async def claude_call(self, reader, writer):
        task = asyncio.current_task()
        self.claude_tasks.add(task)
        try:
            req = json.loads(await reader.readline())
            if not self.claude_token or not secrets.compare_digest(str(req.get("token", "")), self.claude_token):
                raise ClaudeError("token inválido: o acesso foi revogado")
            reply = {"ok": await self.claude_op(req.get("op"), req.get("args") or {})}
        except ClaudeError as e:
            reply = {"erro": str(e)}
        except asyncio.CancelledError:
            reply = {"erro": "o acesso do Claude foi cortado na app do PC"}
        except Exception as e:
            # um pedido estranho nao pode deitar a app abaixo
            log(f"Claude: {e!r}")
            reply = {"erro": f"erro na app do PC: {e}"}
        finally:
            self.claude_tasks.discard(task)
        try:
            writer.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
            await writer.drain()
            writer.close()
        except (ConnectionError, RuntimeError):
            pass

    async def ask(self, s, text):
        aid = self.next_ask
        self.next_ask += 1
        fut = asyncio.get_running_loop().create_future()
        self.asks[aid] = (fut, s.id, text)
        claude_log(f"{s.id}  {tr('asks for approval', 'pede aprovação')}: {text}")
        events.put(("ask", aid, s.id, text))
        self.broadcast({"t": "ask", "id": aid, "term": s.id, "d": text})
        try:
            ok, where = await asyncio.wait_for(fut, ASK_TIMEOUT)
        except asyncio.TimeoutError:
            ok, where = False, "sem resposta em 2 min"
        finally:
            del self.asks[aid]
            events.put(("answered", aid))
            self.broadcast({"t": "answered", "id": aid})
        verdict = tr("approved", "aprovado") if ok else tr("denied", "recusado")
        claude_log(f"{s.id}  {verdict} ({where})")
        return ok

    def answer(self, aid, ok, where):
        entry = self.asks.get(aid)
        if entry and not entry[0].done():
            entry[0].set_result((ok, where))

    def claude_shell(self, sid):
        s = self.shells.get(sid)
        if not s:
            raise ClaudeError(f"não há nenhuma consola {sid!r} (fechou ou nunca existiu), vê com listar_consolas")
        if s.blocked:
            raise ClaudeError(f"o controlo da consola {sid} foi-te retirado no telemóvel")
        s.claude_at = time.time()
        return s

    async def claude_op(self, op, a):
        if op == "listar":
            now = time.time()
            return [{"id": s.id, "nome": s.title, "estado": s.state(), "cwd": s.cwd(),
                     "ultima_atividade": f"há {int(now - s.last)}s", "bloqueada": s.blocked}
                    for s in self.shells.values()]

        if op == "criar":
            cwd = os.path.expanduser(a.get("cwd") or "~")
            if not os.path.isdir(cwd):
                raise ClaudeError(f"a pasta {cwd} não existe")
            s = self.new_shell(120, 40, a.get("nome") or "", cwd)
            s.claude_at = time.time()
            claude_log(f"{s.id}  {tr('opened the console in', 'criou a consola em')} {cwd}")
            self.send_list()
            return s.id

        s = self.claude_shell(a.get("id"))

        if op == "texto":
            text = str(a.get("texto", ""))
            enter = a.get("enter", True)
            # junta ao que ja escreveu nesta linha, para nao dar para partir o comando aos bocados
            line = s.claude_line + text
            if any(rx.search(l) for l in line.split("\n") for rx in DANGER):
                if not await self.ask(s, line.strip()):
                    if s.claude_line:
                        s.write("\x15")
                        s.claude_line = ""
                    raise ClaudeError("comando recusado: precisava de aprovação e não foi aprovado")
            s.write(text + ("\r" if enter else ""))
            s.claude_line = "" if enter else line.rsplit("\n", 1)[-1]
            claude_log(f"{s.id}  {text}" + ("  ⏎" if enter else ""))
            return "ok"

        if op == "tecla":
            name = str(a.get("tecla", "")).lower().replace(" ", "").replace("-", "+")
            if re.fullmatch(r"ctrl\+[a-z]", name):
                key = chr(ord(name[-1]) - 96)
            elif name in KEYS:
                key = KEYS[name]
            else:
                raise ClaudeError(f"tecla desconhecida {name!r}: usa ctrl+<letra>, esc, tab, enter, backspace ou as setas")
            s.write(key)
            if key in ("\r", "\x03", "\x15"):
                s.claude_line = ""
            claude_log(f"{s.id}  [{name}]")
            return "ok"

        if op == "ler":
            n = max(1, min(int(a.get("linhas", 100)), LINES))
            lines = s.tail(n, s.claude_read if a.get("desde_ultima_leitura") else None)
            s.claude_read = s.total
            return "\n".join(lines) or "(sem saída nova)"

        if op == "esperar":
            try:
                rx = re.compile(a["regex"], re.M) if a.get("regex") else None
            except re.error as e:
                raise ClaudeError(f"regex inválida: {e}")
            timeout = max(1.0, min(float(a.get("timeout_s", 30)), 600))
            out = []
            listen = out.append
            s.listeners.add(listen)
            end = time.time() + timeout
            verdict = f"timeout ao fim de {timeout:g}s"
            try:
                while time.time() < end:
                    await asyncio.sleep(0.2)
                    if rx and rx.search(clean("".join(out))):
                        verdict = "padrão encontrado"
                        break
                    if s.fd is None:
                        verdict = "a consola terminou"
                        break
                    # sem regex: espera que a saida pare 2s
                    if not rx and out and time.time() - s.last > 2:
                        verdict = "a saída parou"
                        break
            finally:
                s.listeners.discard(listen)
            text = "\n".join(clean("".join(out)).split("\n")[-200:]).strip("\n")
            return f"[{verdict}]\n{text or '(sem saída)'}"

        if op == "fechar":
            s.kill()
            claude_log(f"{s.id}  {tr('closed the console', 'fechou a consola')}")
            return "ok"

        raise ClaudeError(f"operação desconhecida {op!r}")

    # rotas

    @web.middleware
    async def auth(self, request, handler):
        if request.path == "/api/pair":
            return await handler(request)
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        h = token_hash(token)
        device = next((d for d in self.devices if secrets.compare_digest(d["hash"], h)), None)
        if not token or device is None:
            log(tr(f"Wrong token from {request.remote}", f"Token errado de {request.remote}"))
            raise web.HTTPUnauthorized(text="token errado")
        now = int(time.time())
        if now - device.get("seen", 0) > 60:
            device["seen"] = now
            save_devices(self.devices)
            events.put(("devices",))
        request["device"] = device
        return await handler(request)

    # emparelhamento: o QR leva um codigo de uso unico que se troca por um token so deste telemovel

    def start_pairing(self):
        code = secrets.token_urlsafe(16)
        self.pairing = [code, time.time() + PAIR_TIMEOUT, 0]
        return code

    def stop_pairing(self):
        self.pairing = None

    async def pair(self, request):
        try:
            body = await request.json()
            code, name = str(body["code"]), str(body.get("name") or "Telemóvel")[:40]
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text=tr("invalid request", "pedido inválido"))
        p = self.pairing
        if p is None or time.time() > p[1]:
            raise web.HTTPForbidden(text="emparelhamento fechado: abre o QR no PC")
        if not secrets.compare_digest(code, p[0]):
            p[2] += 1
            if p[2] >= 5:
                self.pairing = None
            log(tr(f"Wrong pairing code from {request.remote}", f"Código de emparelhamento errado de {request.remote}"))
            raise web.HTTPForbidden(text=tr("wrong code", "código errado"))
        self.pairing = None
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        device = {"id": secrets.token_hex(4), "name": name, "hash": token_hash(token), "created": now, "seen": now}
        self.devices.append(device)
        save_devices(self.devices)
        log(tr(f"Paired: {name} ({request.remote})", f"Emparelhado: {name} ({request.remote})"))
        events.put(("paired", name))
        return web.json_response({"token": token, "id": device["id"], "host": socket.gethostname()})

    def revoke(self, device_id):
        # corre no loop do servidor: apaga o token e fecha ja as ligacoes desse telemovel
        self.devices = [d for d in self.devices if d["id"] != device_id]
        save_devices(self.devices)
        for c in list(self.ws_clients):
            if c.device == device_id:
                asyncio.ensure_future(c.ws.close())
        events.put(("devices",))

    async def ping(self, request):
        return web.json_response({"host": socket.gethostname(), "user": os.environ.get("USER", "")})

    async def terminal(self, request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        client = Client(ws, int(request.query.get("cols", 80)), int(request.query.get("rows", 24)), request["device"]["id"])

        shell = self.find(request.query.get("id", "")) or next(iter(self.terms()), None)
        created = shell is None
        if created:
            shell = self.new_shell(client.cols, client.rows)

        self.ws_clients.add(client)
        self.attach(client, shell)
        if created:
            self.send_list()
        else:
            client.send({"t": "list", "terms": self.term_list()})
        for aid, (_, sid, text) in self.asks.items():
            client.send({"t": "ask", "id": aid, "term": sid, "d": text})
        log(tr(f"Phone connected ({request.remote})", f"Telemóvel ligado ({request.remote})"))
        events.put(("clients",))
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                m = json.loads(msg.data)
                t = m.get("t")
                if t == "i":
                    client.shell.write(m["d"])
                elif t == "r":
                    client.cols, client.rows = m["c"], m["r"]
                    client.shell.resize(client.cols, client.rows)
                elif t == "new":
                    self.attach(client, self.new_shell(client.cols, client.rows))
                    self.send_list()
                elif t == "open":
                    asyncio.ensure_future(self.open_console(client, m.get("kind")))
                elif t == "konsole":  # APK antiga
                    asyncio.ensure_future(self.open_console(client, "konsole"))
                elif t == "attach" and self.find(m.get("id")):
                    self.attach(client, self.find(m["id"]))
                elif t == "close" and self.find(m.get("id")):
                    self.find(m["id"]).kill()
                elif t == "answer":
                    self.answer(m.get("id"), bool(m.get("ok")), tr("on the phone", "no telemóvel"))
                elif t == "block" and m.get("id") in self.shells:
                    s = self.shells[m["id"]]
                    s.blocked = bool(m.get("on"))
                    what = (tr("control taken back on the phone", "controlo retirado no telemóvel") if s.blocked
                            else tr("control given back on the phone", "controlo devolvido no telemóvel"))
                    claude_log(f"{s.id}  {what}")
                    self.send_list()
        finally:
            self.ws_clients.discard(client)
            if client.shell:
                client.shell.clients.discard(client)
            log(tr("Phone disconnected", "Telemóvel desligado"))
            events.put(("clients",))
        return ws

    async def action(self, request):
        name = (await request.json()).get("action")
        if name == "lock":
            ok, err = self.lock_screen(), ""
        elif name in ACTIONS:
            cmd = ACTIONS[name]
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            except FileNotFoundError:
                log(tr(f"{ACTION_NAMES[name]} ({cmd[0]} is not installed)",
                       f"{ACTION_NAMES[name]} (falta instalar {cmd[0]})"))
                return web.json_response({"ok": False, "error": f"falta instalar {cmd[0]}"})
            _, err = await proc.communicate()
            ok, err = proc.returncode == 0, err.decode().strip()
        else:
            raise web.HTTPBadRequest(text=tr("unknown action", "ação desconhecida"))
        log(ACTION_NAMES.get(name, name) + ("" if ok else tr(" (failed)", " (falhou)")))
        return web.json_response({"ok": ok, "error": err})

    def lock_screen(self):
        user = os.environ.get("USER", "")
        out = subprocess.run(["loginctl", "list-sessions", "--no-legend"], capture_output=True, text=True).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2] == user:
                subprocess.run(["loginctl", "lock-session", parts[0]])
        return True

    async def volume(self, request):
        try:
            out = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
                                 capture_output=True, text=True).stdout
        except FileNotFoundError:
            out = ""
        parts = out.split()
        level = round(float(parts[1]) * 100) if len(parts) > 1 else None
        return web.json_response({"volume": level, "muted": "MUTED" in out})

    async def tailscale(self, request):
        try:
            out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True).stdout
            running = json.loads(out).get("BackendState") == "Running"
        except (FileNotFoundError, ValueError):
            return web.json_response({"installed": False, "running": False})
        return web.json_response({"installed": True, "running": running})


# ---------- janela ----------

BG = "#101217"
SURFACE = "#1c2028"
SURFACE_2 = "#2a303b"
TEXT = "#e9ecf2"
MUTED = "#9ba3b2"
WHITE = "#f2f4f8"
BLUE = "#6c9bff"
RED = "#f2b8b5"


class App:
    def __init__(self, root):
        self.root = root
        self.server = Server()
        self.cfg = load_config()
        self.ask_windows = {}
        self.pair_window = None

        root.title("DMR Remote")
        root.configure(bg=BG)
        root.geometry("420x680")
        root.minsize(380, 560)
        root.protocol("WM_DELETE_WINDOW", self.quit)

        self.font = ("Noto Sans", 10)
        self.font_small = ("Noto Sans", 9)
        self.font_big = ("Noto Sans", 16)
        self.mono = ("JetBrains Mono", 10)

        self.build()
        self.refresh_ips()
        self.root.after(200, self.poll)
        if self.cfg["autostart"]:
            self.root.after(100, self.start)

    # ui

    def label(self, parent, text="", fg=TEXT, font=None, **kw):
        return tk.Label(parent, text=text, bg=parent["bg"], fg=fg, font=font or self.font, anchor="w", **kw)

    def button_colors(self, primary):
        if primary:
            return dict(bg=WHITE, fg=BG, activebackground="#ffffff", activeforeground=BG)
        return dict(bg=SURFACE_2, fg=TEXT, activebackground="#394150", activeforeground="#ffffff")

    def button(self, parent, text, command, primary=False, **kw):
        return tk.Button(parent, text=text, command=command, **self.button_colors(primary), relief="flat", bd=0, highlightthickness=0,
                         font=self.font, cursor="hand2", padx=12, pady=6, **kw)

    def card(self, parent):
        f = tk.Frame(parent, bg=SURFACE, padx=14, pady=12)
        f.pack(fill="x", pady=(0, 10))
        return f

    def row(self, parent, name):
        r = tk.Frame(parent, bg=parent["bg"])
        r.pack(fill="x", pady=3)
        self.label(r, name, fg=MUTED, width=11).pack(side="left")
        return r

    def build(self):
        main = tk.Frame(self.root, bg=BG, padx=16, pady=14)
        main.pack(fill="both", expand=True)

        head = tk.Frame(main, bg=BG)
        head.pack(fill="x", pady=(0, 12))
        self.label(head, "DMR Remote", font=self.font_big).pack(side="left")
        self.status = self.label(head, tr("● Stopped", "● Parado"), fg=MUTED)
        self.status.pack(side="right")

        self.banner = tk.Frame(main, bg=BLUE, padx=12, pady=8)
        left = tk.Frame(self.banner, bg=BLUE)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text=tr("● Claude can control the consoles",
                               "● Claude pode controlar as consolas"), bg=BLUE, fg=BG,
                 font=(self.font[0], 10, "bold"), anchor="w").pack(fill="x")
        self.banner_last = tk.Label(left, text="", bg=BLUE, fg=BG, font=self.font_small, anchor="w")
        self.banner_last.pack(fill="x")
        tk.Button(self.banner, text=tr("Stop Claude", "Parar Claude"), command=self.stop_claude, bg=BG, fg="#fff",
                  activebackground=SURFACE_2, activeforeground="#fff", relief="flat", bd=0,
                  highlightthickness=0, font=self.font, cursor="hand2", padx=12, pady=6).pack(side="right")

        self.toggle = self.button(main, tr("Start sharing", "Iniciar partilha"), self.toggle_server, primary=True)
        self.toggle.configure(pady=10)
        self.toggle.pack(fill="x", pady=(0, 12))

        conn = self.card(main)
        r = self.row(conn, "Tailscale")
        self.ts_label = self.label(r, "", font=self.mono)
        self.ts_label.pack(side="left")
        r = self.row(conn, tr("Local network", "Rede local"))
        self.lan_label = self.label(r, "", font=self.mono)
        self.lan_label.pack(side="left")
        r = self.row(conn, tr("Port", "Porta"))
        self.port_var = tk.StringVar(value=str(self.cfg["port"]))
        self.port_entry = tk.Entry(r, textvariable=self.port_var, width=7, bg=SURFACE_2, fg=TEXT,
                                   insertbackground=TEXT, relief="flat", font=self.mono,
                                   disabledbackground=SURFACE_2, disabledforeground=MUTED)
        self.port_entry.pack(side="left", ipady=3)
        r = self.row(conn, tr("Connected", "Ligados"))
        self.clients_label = self.label(r, tr("0 phones", "0 telemóveis"))
        self.clients_label.pack(side="left")

        dev = self.card(main)
        self.label(dev, tr("Paired phones", "Telemóveis emparelhados"), fg=MUTED).pack(fill="x")
        self.devices_box = tk.Listbox(dev, bg=SURFACE_2, fg=TEXT, relief="flat", highlightthickness=0,
                                      font=self.font_small, height=3, selectbackground=BLUE, selectforeground=BG,
                                      activestyle="none")
        self.devices_box.pack(fill="x", pady=(4, 8))
        btns = tk.Frame(dev, bg=SURFACE)
        btns.pack(fill="x")
        self.button(btns, tr("Pair phone", "Emparelhar telemóvel"), self.open_pairing, primary=True).pack(side="left")
        self.button(btns, tr("Revoke", "Revogar"), self.revoke_device).pack(side="right")
        self.update_devices()

        opts = tk.Frame(main, bg=BG)
        opts.pack(fill="x", pady=(0, 8))
        self.auto_var = tk.BooleanVar(value=self.cfg["autostart"])
        tk.Checkbutton(opts, text=tr("Start sharing when the app opens",
                                     "Iniciar a partilha quando abro a app"), variable=self.auto_var,
                       command=self.save_auto, bg=BG, fg=TEXT, selectcolor=SURFACE_2,
                       activebackground=BG, activeforeground=TEXT, highlightthickness=0,
                       font=self.font_small, bd=0).pack(anchor="w")
        self.claude_var = tk.BooleanVar(value=False)
        tk.Checkbutton(opts, text=tr("Allow control by Claude",
                                     "Permitir controlo por Claude"), variable=self.claude_var,
                       command=self.toggle_claude, bg=BG, fg=TEXT, selectcolor=SURFACE_2,
                       activebackground=BG, activeforeground=TEXT, highlightthickness=0,
                       font=self.font_small, bd=0).pack(anchor="w")

        self.pt_var = tk.BooleanVar(value=LANG == "pt")
        tk.Checkbutton(opts, text="Português (muda ao reabrir a app)", variable=self.pt_var,
                       command=self.save_lang, bg=BG, fg=TEXT, selectcolor=SURFACE_2,
                       activebackground=BG, activeforeground=TEXT, highlightthickness=0,
                       font=self.font_small, bd=0).pack(anchor="w")

        tabs = tk.Frame(main, bg=BG)
        tabs.pack(fill="x")
        self.log_tabs = {}
        for name in ("Atividade", "Claude"):
            b = tk.Button(tabs, text=tr("Activity", name) if name == "Atividade" else name,
                          command=lambda n=name: self.show_log(n), bg=BG, fg=MUTED,
                          activebackground=BG, activeforeground=TEXT, relief="flat", bd=0,
                          highlightthickness=0, font=self.font_small, cursor="hand2", padx=8, pady=2)
            b.pack(side="left")
            box = tk.Listbox(main, bg=SURFACE, fg=TEXT, relief="flat", highlightthickness=0,
                             font=self.font_small if name == "Atividade" else (self.mono[0], 9),
                             selectbackground=SURFACE_2, activestyle="none")
            self.log_tabs[name] = (b, box)
        self.log_box = self.log_tabs["Atividade"][1]
        self.claude_box = self.log_tabs["Claude"][1]
        self.show_log("Atividade")

    # acoes

    def toggle_server(self):
        if self.server.running:
            self.stop()
        else:
            self.start()

    def start(self):
        try:
            port = int(self.port_var.get())
        except ValueError:
            return self.add_log(time.strftime("%H:%M"), tr("Invalid port", "Porta inválida"))
        try:
            self.server.start(port)
        except OSError as e:
            return self.add_log(time.strftime("%H:%M"), tr(f"Could not open port {port}: {e.strerror}",
                                                           f"Não deu para abrir a porta {port}: {e.strerror}"))
        self.cfg["port"] = port
        save_config(self.cfg)
        self.refresh_ips()
        self.add_log(time.strftime("%H:%M"), tr(f"Sharing started on port {port}",
                                                f"Partilha iniciada na porta {port}"))
        self.update_state()

    def stop(self):
        self.server.stop()
        self.add_log(time.strftime("%H:%M"), tr("Sharing stopped", "Partilha parada"))
        self.update_state()

    def show_log(self, name):
        for n, (b, box) in self.log_tabs.items():
            b.configure(fg=TEXT if n == name else MUTED)
            box.pack_forget()
        self.log_tabs[name][1].pack(fill="both", expand=True, pady=(4, 0))

    def toggle_claude(self):
        try:
            self.server.set_claude(self.claude_var.get())
        except (ClaudeError, OSError) as e:
            self.claude_var.set(False)
            self.add_log(time.strftime("%H:%M"), tr(f"Control by Claude: {e}", f"Controlo por Claude: {e}"))
        self.update_claude()

    def stop_claude(self):
        self.claude_var.set(False)
        self.toggle_claude()

    def update_claude(self):
        on = self.server.claude is not None
        self.claude_var.set(on)
        if on:
            self.banner.pack(fill="x", pady=(0, 12), before=self.toggle)
        else:
            self.banner.pack_forget()
            self.banner_last.configure(text="")

    def ask(self, aid, sid, text):
        w = tk.Toplevel(self.root, bg=SURFACE, padx=18, pady=16)
        w.title(tr("Claude asks for approval", "O Claude pede aprovação"))
        w.attributes("-topmost", True)
        self.label(w, tr(f"Claude wants to run in console {sid}:",
                         f"O Claude quer correr na consola {sid}:"), fg=MUTED).pack(fill="x")
        tk.Label(w, text=text, bg=SURFACE_2, fg=TEXT, font=self.mono, wraplength=380, justify="left",
                 anchor="w", padx=10, pady=8).pack(fill="x", pady=10)
        btns = tk.Frame(w, bg=SURFACE)
        btns.pack(fill="x")
        answer = lambda ok: self.server.loop.call_soon_threadsafe(self.server.answer, aid, ok, tr("on the PC", "no PC"))
        self.button(btns, tr("Deny", "Recusar"), lambda: answer(False)).pack(side="left")
        self.button(btns, tr("Approve", "Aprovar"), lambda: answer(True), primary=True).pack(side="right")
        w.protocol("WM_DELETE_WINDOW", lambda: answer(False))
        self.ask_windows[aid] = w
        self.root.bell()

    def update_state(self):
        on = self.server.running
        self.status.configure(text=tr("● Sharing", "● A partilhar") if on else tr("● Stopped",
                                                                                  "● Parado"), fg=BLUE if on else MUTED)
        self.toggle.configure(text=tr("Stop sharing", "Parar partilha") if on else tr("Start sharing",
                                                                                      "Iniciar partilha"),
                              **self.button_colors(not on))
        self.port_entry.configure(state="disabled" if on else "normal")
        self.update_clients()
        self.update_claude()

    def update_clients(self):
        n = self.server.clients() if self.server.running else 0
        self.clients_label.configure(text=tr(f"{n} phone{'' if n == 1 else 's'}",
                                             f"{n} telemóve{'l' if n == 1 else 'is'}"),
                                     fg=BLUE if n else TEXT)

    def refresh_ips(self):
        ts = tailscale_ip()
        self.ts_label.configure(text=ts or tr("not connected", "não ligado"), fg=TEXT if ts else MUTED)
        self.lan_label.configure(text=local_ip() or tr("no network", "sem rede"))

    def update_devices(self):
        self.devices_box.delete(0, "end")
        for d in self.server.devices:
            seen = time.strftime("%d/%m %H:%M", time.localtime(d.get("seen", d["created"])))
            self.devices_box.insert("end", tr(f"{d['name']}  ·  seen {seen}", f"{d['name']}  ·  visto {seen}"))
        if not self.server.devices:
            self.devices_box.insert("end", tr("None yet, press Pair phone", "Nenhum — carrega em Emparelhar telemóvel"))

    def revoke_device(self):
        sel = self.devices_box.curselection()
        if not sel or sel[0] >= len(self.server.devices):
            return self.add_log(time.strftime("%H:%M"), tr("First choose the phone to revoke",
                                                           "Escolhe primeiro o telemóvel a revogar"))
        d = self.server.devices[sel[0]]
        if self.server.running:
            self.server.loop.call_soon_threadsafe(self.server.revoke, d["id"])
        else:
            self.server.revoke(d["id"])
        self.add_log(time.strftime("%H:%M"), tr(f"Access revoked: {d['name']}", f"Acesso revogado: {d['name']}"))

    def open_pairing(self):
        if not self.server.running:
            return self.add_log(time.strftime("%H:%M"), tr("Start sharing before pairing",
                                                           "Inicia a partilha antes de emparelhar"))
        if self.pair_window:
            self.pair_window.lift()
            return
        hosts = [ip for ip in (tailscale_ip(), local_ip()) if ip]
        if not hosts:
            return self.add_log(time.strftime("%H:%M"), tr("No network: there is no IP for the QR code",
                                                           "Sem rede: não há IP para pôr no QR"))
        code = self.server.start_pairing()
        uri = f"dmr://pair?h={','.join(hosts)}&p={self.cfg['port']}&c={code}&fp={self.server.fingerprint}"
        try:
            png = subprocess.run(["qrencode", "-t", "PNG", "-s", "6", "-m", "2", "-o", "-", uri],
                                 capture_output=True, check=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            self.server.stop_pairing()
            return self.add_log(time.strftime("%H:%M"), tr("qrencode is missing (sudo pacman -S qrencode)",
                                                           "Falta o qrencode (sudo pacman -S qrencode)"))

        w = tk.Toplevel(self.root, bg=SURFACE, padx=18, pady=16)
        w.title(tr("Pair phone", "Emparelhar telemóvel"))
        w.resizable(False, False)
        self.label(w, tr("In the phone app: Settings → Scan QR",
                         "Na app do telemóvel: Definições → Ler QR"), fg=MUTED).pack(fill="x")
        img = tk.PhotoImage(data=base64.b64encode(png))
        qr = tk.Label(w, image=img, bg="#fff")
        qr.image = img
        qr.pack(pady=12)
        fp = self.server.fingerprint
        self.label(w, tr("PC fingerprint", "Impressão digital do PC"), fg=MUTED, font=self.font_small).pack(fill="x")
        self.label(w, " ".join(fp[i:i + 4] for i in range(0, 32, 4)) + " …", font=self.mono).pack(fill="x")
        left = self.label(w, "", fg=MUTED, font=self.font_small)
        left.pack(fill="x", pady=(8, 0))
        self.pair_window = w

        def close():
            self.server.stop_pairing()
            self.pair_window = None
            w.destroy()

        def tick():
            if self.pair_window is not w:
                return
            secs = int(self.server.pairing[1] - time.time()) if self.server.pairing else 0
            if secs <= 0:
                return close()
            left.configure(text=tr(f"The code expires in {secs} s and works only once",
                                   f"O código expira em {secs} s e só serve uma vez"))
            w.after(1000, tick)

        w.protocol("WM_DELETE_WINDOW", close)
        tick()

    def save_auto(self):
        self.cfg["autostart"] = self.auto_var.get()
        save_config(self.cfg)

    def save_lang(self):
        self.cfg["lang"] = "pt" if self.pt_var.get() else "en"
        save_config(self.cfg)

    def add_log(self, when, text, box=None):
        box = box or self.log_box
        box.insert(0, f"{when}  {text}")
        if box.size() > 500:
            box.delete(500, "end")

    def poll(self):
        while True:
            try:
                ev = events.get_nowait()
            except queue.Empty:
                break
            if ev[0] == "log":
                self.add_log(ev[1], ev[2])
            elif ev[0] == "devices":
                self.update_devices()
            elif ev[0] == "paired":
                self.update_devices()
                if self.pair_window:
                    self.pair_window.destroy()
                    self.pair_window = None
            elif ev[0] == "clients":
                self.update_clients()
            elif ev[0] == "claude":
                self.add_log(ev[1], ev[2], self.claude_box)
                self.banner_last.configure(text=f"{ev[1]}  {ev[2]}"[:60])
            elif ev[0] == "ask":
                self.ask(*ev[1:])
            elif ev[0] == "answered" and ev[1] in self.ask_windows:
                self.ask_windows.pop(ev[1]).destroy()
        self.root.after(300, self.poll)

    def quit(self):
        self.server.stop()
        self.root.destroy()


def main():
    root = tk.Tk(className="dmr-remote")
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
