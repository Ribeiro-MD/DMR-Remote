#!/usr/bin/env python3
# Servidor MCP (stdio) para o Claude Code controlar as consolas da app DMR Remote.
# Fala com a app pelo socket unix que ela abre quando "Permitir controlo por Claude" esta ligado.
import json
import os
import socket
import sys
import threading
from pathlib import Path

SOCK = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "dmr-remote" / "claude.sock"
TOKEN = Path.home() / ".config" / "dmr-remote" / "claude-token"

CLOSED = ("Não dá para falar com a app DMR Remote. Ela tem de estar aberta no PC, com a partilha "
          "iniciada e \"Permitir controlo por Claude\" ligado.")

INSTRUCTIONS = """Controla as consolas (terminais reais) da app DMR Remote no PC do utilizador.
As consolas são partilhadas: o utilizador vê tudo em tempo real no telemóvel e pode escrever ao mesmo tempo.
Comandos perigosos (rm -rf, dd, mkfs, sudo, pacman -R, reboot…) ficam à espera de aprovação do utilizador;
se forem recusados, não insistas, explica o que querias fazer.
Fluxo típico: criar_consola -> enviar_texto -> esperar_saida (com regex do fim do comando) -> ler_saida."""


def tool(name, description, props=None, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": props or {}, "required": list(required)}}


ID = {"type": "string", "description": "id da consola, ex.: c1"}

TOOLS = [
    tool("listar_consolas", "Lista as consolas abertas: id, nome, estado (livre ou o que está a correr), cwd e última atividade."),
    tool("criar_consola", "Abre uma consola nova e devolve o id.",
         {"nome": {"type": "string"}, "cwd": {"type": "string", "description": "pasta inicial (por defeito a home)"}}),
    tool("enviar_texto", "Escreve texto na consola, como se fosse teclado. Com enter=true carrega Enter no fim.",
         {"id": ID, "texto": {"type": "string"}, "enter": {"type": "boolean", "default": True}}, ["id", "texto"]),
    tool("enviar_tecla", "Carrega numa tecla: ctrl+c, ctrl+d, ctrl+z (ou outra ctrl+<letra>), esc, tab, enter, "
                         "backspace, cima, baixo, esquerda, direita.",
         {"id": ID, "tecla": {"type": "string"}}, ["id", "tecla"]),
    tool("ler_saida", "Lê as últimas linhas da consola, sem códigos ANSI. Com desde_ultima_leitura=true só vem o que é novo.",
         {"id": ID, "linhas": {"type": "integer", "default": 100},
          "desde_ultima_leitura": {"type": "boolean", "default": False}}, ["id"]),
    tool("esperar_saida", "Espera por saída nova. Com regex, devolve quando o padrão aparecer; sem regex, quando a saída "
                          "parar 2s. Devolve sempre ao fim do timeout.",
         {"id": ID, "regex": {"type": "string"}, "timeout_s": {"type": "number", "default": 30}}, ["id"]),
    tool("fechar_consola", "Fecha a consola (manda SIGHUP ao shell).", {"id": ID}, ["id"]),
]

OPS = {"listar_consolas": "listar", "criar_consola": "criar", "enviar_texto": "texto", "enviar_tecla": "tecla",
       "ler_saida": "ler", "esperar_saida": "esperar", "fechar_consola": "fechar"}

out_lock = threading.Lock()


class AppError(Exception):
    pass


def send(msg):
    with out_lock:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def call_app(op, args):
    try:
        token = TOKEN.read_text().strip()
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(900)
            s.connect(str(SOCK))
            s.sendall((json.dumps({"token": token, "op": op, "args": args}) + "\n").encode())
            line = s.makefile(encoding="utf-8").readline()
    except (FileNotFoundError, ConnectionRefusedError):
        raise AppError(CLOSED)
    except OSError as e:
        raise AppError(f"falhou a ligação à app: {e}")
    if not line:
        raise AppError("a app fechou a ligação a meio (foi fechada ou cortou o acesso)")
    reply = json.loads(line)
    if "erro" in reply:
        raise AppError(reply["erro"])
    return reply["ok"]


def run_tool(mid, name, args):
    try:
        if name not in OPS:
            raise AppError(f"ferramenta desconhecida {name!r}")
        res = call_app(OPS[name], args)
        text, error = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, indent=1), False
    except AppError as e:
        text, error = str(e), True
    send({"jsonrpc": "2.0", "id": mid,
          "result": {"content": [{"type": "text", "text": text}], "isError": error}})


def main():
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        method, mid = m.get("method"), m.get("id")
        params = m.get("params") or {}
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "dmr-consolas", "version": "1.0"},
                "instructions": INSTRUCTIONS}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            # em thread para o esperar_saida nao prender os outros pedidos
            threading.Thread(target=run_tool, args=(mid, params.get("name"), params.get("arguments") or {}),
                             daemon=True).start()
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {method}"}})


if __name__ == "__main__":
    main()
