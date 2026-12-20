#!/usr/bin/env python3
# Testes do emparelhamento e do TLS do servidor do PC. Correr: python -m unittest pc/test_pairing.py
# Usam um HOME temporario, por isso nao tocam na configuracao real.
import hashlib
import importlib.util
import json
import os
import socket
import ssl
import stat
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="dmr-test-")
os.environ["HOME"] = HOME
os.environ["XDG_RUNTIME_DIR"] = HOME

spec = importlib.util.spec_from_file_location("dmr", Path(__file__).with_name("dmr-remote.py"))
dmr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dmr)

# o cliente de teste nao valida a CA (o certificado e autoassinado); a impressao digital e verificada a parte
INSECURE = ssl.create_default_context()
INSECURE.check_hostname = False
INSECURE.verify_mode = ssl.CERT_NONE


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PairingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.server = dmr.Server()
        cls.server.start(cls.port)
        cls.url = f"https://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def request(self, path, body=None, token=None):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, context=INSECURE, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def pair(self, name="Teste"):
        code = self.server.start_pairing()
        status, body = self.request("/api/pair", {"code": code, "name": name})
        self.assertEqual(status, 200, body)
        return code, body

    def test_impressao_digital_e_a_do_certificado_servido(self):
        with socket.create_connection(("127.0.0.1", self.port)) as raw:
            with INSECURE.wrap_socket(raw) as tls:
                der = tls.getpeercert(binary_form=True)
        self.assertEqual(hashlib.sha256(der).hexdigest(), self.server.fingerprint)

    def test_http_simples_nao_responde(self):
        with self.assertRaises((urllib.error.URLError, ConnectionError, OSError)):
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/ping", timeout=3).read()

    def test_tls_antigo_e_recusado(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_1
        except (ValueError, ssl.SSLError):
            self.skipTest("o OpenSSL local já nem deixa pedir TLS 1.1")
        with socket.create_connection(("127.0.0.1", self.port)) as raw:
            with self.assertRaises(ssl.SSLError):
                ctx.wrap_socket(raw)

    def test_emparelhar_da_um_token_que_funciona(self):
        _, body = self.pair()
        status, ping = self.request("/api/ping", token=body["token"])
        self.assertEqual(status, 200)
        self.assertIn("host", ping)

    def test_codigo_so_serve_uma_vez(self):
        code, _ = self.pair()
        status, _ = self.request("/api/pair", {"code": code})
        self.assertEqual(status, 403)

    def test_codigo_errado_e_recusado(self):
        self.server.start_pairing()
        status, _ = self.request("/api/pair", {"code": "errado"})
        self.assertEqual(status, 403)

    def test_cinco_erros_anulam_o_codigo(self):
        code = self.server.start_pairing()
        for _ in range(5):
            self.request("/api/pair", {"code": "errado"})
        status, _ = self.request("/api/pair", {"code": code})
        self.assertEqual(status, 403)

    def test_codigo_expirado_e_recusado(self):
        code = self.server.start_pairing()
        self.server.pairing[1] = time.time() - 1
        status, _ = self.request("/api/pair", {"code": code})
        self.assertEqual(status, 403)

    def test_sem_qr_aberto_nao_emparelha(self):
        self.server.stop_pairing()
        status, _ = self.request("/api/pair", {"code": "qualquer"})
        self.assertEqual(status, 403)

    def test_pedido_invalido(self):
        self.server.start_pairing()
        status, _ = self.request("/api/pair", {"nome": "sem código"})
        self.assertEqual(status, 400)

    def test_sem_token_ou_token_na_query_e_recusado(self):
        _, body = self.pair()
        self.assertEqual(self.request("/api/ping")[0], 401)
        self.assertEqual(self.request("/api/ping?token=" + body["token"])[0], 401)
        self.assertEqual(self.request("/api/ping", token="inventado")[0], 401)

    def test_revogar_corta_so_esse_telemovel(self):
        _, a = self.pair("A")
        _, b = self.pair("B")
        self.server.loop.call_soon_threadsafe(self.server.revoke, a["id"])
        time.sleep(0.3)
        self.assertEqual(self.request("/api/ping", token=a["token"])[0], 401)
        self.assertEqual(self.request("/api/ping", token=b["token"])[0], 200)

    def test_ficheiros_secretos(self):
        _, body = self.pair()
        devices = dmr.DEVICES_FILE.read_text()
        self.assertNotIn(body["token"], devices)
        self.assertIn(hashlib.sha256(body["token"].encode()).hexdigest(), devices)
        for f in (dmr.DEVICES_FILE, dmr.KEY_FILE):
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f)


if __name__ == "__main__":
    unittest.main()
