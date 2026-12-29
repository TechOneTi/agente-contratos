from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app.config import Settings

log = logging.getLogger(__name__)

PERMISSOES = {
    "user:profile": "Ver seu perfil (nome, e-mail e plano)",
    "user:inference": "Usar o Claude em seu nome (gerar as análises)",
    "user:sessions:claude_code": "Abrir sessões do Claude Code",
    "user:mcp_servers": "Usar os conectores (MCP) da sua conta",
    "user:file_upload": "Enviar arquivos para o Claude",
    "user:plugins": "Usar plugins da sua conta",
    "user:privacy_consents:write": "Registrar suas escolhas de privacidade",
    "org:create_api_key": "Criar chave de API na sua organização",
}

_URL_AUTORIZACAO = re.compile(r"https://\S+oauth/authorize\S+")
_CODIGO_VALIDO = re.compile(r"^[A-Za-z0-9_\-#.~+/=]{4,500}$")

TEMPO_ESPERA_URL = 15.0
TEMPO_ESPERA_AUTO = 5.0
TEMPO_CONCLUIR = 30.0
TEMPO_COMANDO = 30.0


class ErroLogin(Exception):
    pass


def pasta_login(settings: Settings) -> Path:
    pasta = settings.claude_config_path
    pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(pasta, 0o700)
    except OSError:
        pass
    return pasta


_VARIAVEIS_PERMITIDAS = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
)


def ambiente(settings: Settings, browser: str = "echo") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in _VARIAVEIS_PERMITIDAS}
    env.setdefault("LANG", "C.UTF-8")
    env["CLAUDE_CONFIG_DIR"] = str(pasta_login(settings))
    env["BROWSER"] = browser
    return env


def extrair_objeto_json(texto: str) -> dict:
    inicio, fim = texto.find("{"), texto.rfind("}")
    if inicio < 0 or fim <= inicio:
        raise ValueError("saída sem JSON")
    obj = json.loads(texto[inicio : fim + 1])
    if not isinstance(obj, dict):
        raise ValueError("JSON não é um objeto")
    return obj


def _permissoes_da_url(url: str) -> list[dict]:
    escopo = parse_qs(urlparse(url).query).get("scope", [""])[0]
    return [{"escopo": s, "descricao": PERMISSOES.get(s, s)} for s in re.split(r"[ +]", escopo) if s]


@dataclass
class _LoginPendente:
    proc: subprocess.Popen
    saida: str = ""
    url: str | None = None
    leitor: threading.Thread | None = field(default=None)


class ConexaoClaude:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._pendente: _LoginPendente | None = None
        self._trava = threading.Lock()

    def _rodar(self, args: list[str]) -> str:
        try:
            r = subprocess.run(
                [self.settings.claude_bin, *args],
                env=ambiente(self.settings),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=TEMPO_COMANDO,
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            raise ErroLogin("Claude Code não encontrado nesta máquina (comando `claude`).")
        except subprocess.TimeoutExpired:
            raise ErroLogin("O Claude Code demorou demais para responder.")
        return (r.stdout or "") + (r.stderr or "")

    def status(self) -> dict:
        vazio = {"conectado": False, "metodo": None, "plano": None, "email": None, "valido_ate": None}
        try:
            saida = self._rodar(["auth", "status", "--json"])
        except ErroLogin as e:
            return {**vazio, "erro": str(e), "aguardando_codigo": self.aguardando}
        try:
            s = extrair_objeto_json(saida)
        except ValueError:
            return {**vazio, "erro": "Não foi possível ler o status do Claude Code.", "aguardando_codigo": self.aguardando}

        def texto(v):
            return v if isinstance(v, str) and v else None

        return {
            "conectado": bool(s.get("loggedIn")),
            "metodo": texto(s.get("authMethod")),
            "plano": texto(s.get("planTier")) or texto(s.get("subscriptionType")),
            "email": texto(s.get("email")),
            "valido_ate": texto(s.get("loginExpiresAt")),
            "aguardando_codigo": self.aguardando,
        }

    def conectado(self) -> bool:
        return self.status()["conectado"]

    @property
    def aguardando(self) -> bool:
        p = self._pendente
        return p is not None and p.proc.poll() is None

    def iniciar_login(self) -> dict:
        with self._trava:
            self._cancelar()
            pasta = pasta_login(self.settings)
            arquivo_url = pasta / ".login-url"
            navegador = pasta / ".abrir-navegador.sh"
            arquivo_url.unlink(missing_ok=True)
            navegador.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$1\" >> '{arquivo_url}'\n", encoding="utf-8")
            os.chmod(navegador, 0o700)

            try:
                proc = subprocess.Popen(
                    [self.settings.claude_bin, "auth", "login", "--claudeai"],
                    env=ambiente(self.settings, browser=str(navegador)),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    bufsize=1,
                )
            except FileNotFoundError:
                raise ErroLogin("Claude Code não encontrado nesta máquina (comando `claude`).")

            pendente = _LoginPendente(proc=proc)

            def ler():
                for linha in proc.stdout:  # type: ignore[union-attr]
                    pendente.saida += linha

            pendente.leitor = threading.Thread(target=ler, daemon=True)
            pendente.leitor.start()
            self._pendente = pendente

            inicio = time.monotonic()
            while True:
                manual = _URL_AUTORIZACAO.search(pendente.saida)
                auto = None
                try:
                    auto = _URL_AUTORIZACAO.search(arquivo_url.read_text(encoding="utf-8"))
                except OSError:
                    pass
                decorrido = time.monotonic() - inicio
                if auto or (manual and decorrido > TEMPO_ESPERA_AUTO):
                    url = (auto or manual).group(0)
                    pendente.url = url
                    return {
                        "url": url,
                        "url_com_codigo": manual.group(0) if manual else None,
                        "automatico": bool(auto),
                        "permissoes": _permissoes_da_url(url),
                    }
                if proc.poll() is not None or decorrido > TEMPO_ESPERA_URL:
                    self._cancelar()
                    raise ErroLogin("O Claude Code não mostrou o endereço de login. Tente de novo.")
                time.sleep(0.2)

    def concluir_login(self, codigo: str) -> dict:
        codigo = (codigo or "").strip()
        if not _CODIGO_VALIDO.match(codigo):
            raise ErroLogin("Cole o código mostrado pela Anthropic (sem espaços).")
        with self._trava:
            pendente = self._pendente
            if pendente is None or pendente.proc.poll() is not None:
                self._pendente = None
                raise ErroLogin('Clique em "Conectar ao Claude" primeiro.')
            try:
                pendente.proc.stdin.write(codigo + "\n")  # type: ignore[union-attr]
                pendente.proc.stdin.flush()  # type: ignore[union-attr]
            except (BrokenPipeError, OSError):
                pass
            try:
                pendente.proc.wait(timeout=TEMPO_CONCLUIR)
            except subprocess.TimeoutExpired:
                pendente.proc.kill()
            self._pendente = None
        status = self.status()
        if not status["conectado"]:
            raise ErroLogin('O código não foi aceito. Clique em "Conectar ao Claude" de novo.')
        log.info("Claude conectado à aplicação")
        return status

    def logout(self) -> dict:
        with self._trava:
            self._cancelar()
        self._rodar(["auth", "logout"])
        log.info("Claude desconectado da aplicação")
        return self.status()

    def cancelar(self) -> None:
        with self._trava:
            self._cancelar()

    def _cancelar(self) -> None:
        p = self._pendente
        self._pendente = None
        if p and p.proc.poll() is None:
            p.proc.kill()
            try:
                p.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        pasta = self.settings.claude_config_path
        (pasta / ".login-url").unlink(missing_ok=True)


_instancia: ConexaoClaude | None = None


def conexao(settings: Settings) -> ConexaoClaude:
    global _instancia
    if _instancia is None or _instancia.settings is not settings:
        if _instancia is not None:
            _instancia.cancelar()
        _instancia = ConexaoClaude(settings)
    return _instancia
