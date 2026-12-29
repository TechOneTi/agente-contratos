import logging
import stat
import sys
import textwrap

import pytest
from fastapi.testclient import TestClient

from tests.conftest import cliente_http
from app.config import get_settings

ORIGEM = "http://localhost:5173"
CODIGO_BOM = "CODIGO-SECRETO-123#estado"

SCRIPT = textwrap.dedent(
    f"""\
    #!{sys.executable}
    import json, os, subprocess, sys
    pasta = os.environ["CLAUDE_CONFIG_DIR"]
    estado = os.path.join(pasta, "fake-logado")
    args = sys.argv[1:]
    url_auto = "https://claude.ai/oauth/authorize?code=true&client_id=x&scope=user%3Aprofile+user%3Ainference&redirect_uri=http%3A%2F%2Flocalhost%3A5555%2Fcallback"
    url_manual = "https://claude.ai/oauth/authorize?code=true&client_id=x&scope=user%3Aprofile+user%3Ainference&redirect_uri=https%3A%2F%2Fconsole.anthropic.com%2Foauth%2Fcode%2Fcallback"
    if args[:2] == ["auth", "status"]:
        print("Aviso: nova versão disponível")
        if os.path.exists(estado):
            print(json.dumps({{"loggedIn": True, "authMethod": "claude.ai", "email": "usuario@exemplo.com", "subscriptionType": "max"}}))
        else:
            print(json.dumps({{"loggedIn": False}}))
    elif args[:2] == ["auth", "login"]:
        print("Opening browser to sign in...", flush=True)
        subprocess.run([os.environ["BROWSER"], url_auto])
        print("If the browser didn't open, visit: " + url_manual, flush=True)
        print("Paste code here if prompted > ", flush=True)
        codigo = sys.stdin.readline().strip()
        if codigo == "{CODIGO_BOM}":
            open(estado, "w").close()
            print("Login successful.")
            sys.exit(0)
        print("Invalid code")
        sys.exit(1)
    elif args[:2] == ["auth", "logout"]:
        if os.path.exists(estado):
            os.remove(estado)
        print("Successfully logged out")
    else:
        print("comando desconhecido", file=sys.stderr)
        sys.exit(2)
    """
)


@pytest.fixture
def api(tmp_path, monkeypatch):
    fake = tmp_path / "claude-falso"
    fake.write_text(SCRIPT)
    fake.chmod(0o755)
    monkeypatch.setenv("ORACLE_MOCK", "true")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("AI_MODE", "cli")
    monkeypatch.setenv("CLAUDE_BIN", str(fake))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-login"))
    get_settings.cache_clear()
    from app.config import BACKEND_DIR, Settings

    monkeypatch.setattr(Settings, "db_file_path", property(lambda self: tmp_path / "api.db"))
    monkeypatch.setattr(Settings, "pdf_dir_path", property(lambda self: tmp_path / "pdfs"))
    assert BACKEND_DIR
    from app.main import app

    with cliente_http(app) as client:
        yield client
    get_settings.cache_clear()


def test_pasta_de_login_com_permissao_0700(api):
    pasta = get_settings().claude_config_path
    assert pasta.is_dir()
    assert stat.S_IMODE(pasta.stat().st_mode) == 0o700


def test_status_tolera_aviso_antes_do_json(api):
    r = api.get("/api/claude/status")
    assert r.status_code == 200
    assert r.json()["conectado"] is False and r.json()["ai_mode"] == "cli"


@pytest.mark.parametrize("origem", [None, "https://site-malicioso.com"])
def test_posts_do_claude_exigem_mesma_origem(api, origem):
    from app.main import app

    sem_origem = cliente_http(app, com_origem=False)
    cabecalhos = {"Origin": origem} if origem else {}
    for caminho, corpo in [("/api/claude/login/iniciar", None), ("/api/claude/login/codigo", {"codigo": "x" * 10}),
                           ("/api/claude/logout", None)]:
        r = sem_origem.post(caminho, json=corpo, headers=cabecalhos)
        assert r.status_code == 403, caminho


def test_outros_posts_recusam_origem_estranha(api):
    r = api.post("/api/jobs/analise", json={}, headers={"Origin": "https://site-malicioso.com"})
    assert r.status_code == 403


def test_fluxo_de_login_completo(api, caplog):
    h = {"Origin": ORIGEM}
    with caplog.at_level(logging.DEBUG):
        r = api.post("/api/claude/login/iniciar", headers=h)
        assert r.status_code == 200, r.text
        dados = r.json()
        assert dados["automatico"] is True
        assert "localhost%3A5555" in dados["url"]
        assert "console.anthropic.com" in dados["url_com_codigo"]
        assert {p["escopo"] for p in dados["permissoes"]} == {"user:profile", "user:inference"}
        assert api.get("/api/claude/status").json()["aguardando_codigo"] is True

        r = api.post("/api/claude/login/codigo", json={"codigo": CODIGO_BOM}, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["conectado"] is True and r.json()["email"] == "usuario@exemplo.com" and r.json()["plano"] == "max"
    assert CODIGO_BOM not in caplog.text

    r = api.post("/api/claude/logout", headers=h)
    assert r.status_code == 200 and r.json()["conectado"] is False


def test_codigo_errado(api):
    h = {"Origin": ORIGEM}
    api.post("/api/claude/login/iniciar", headers=h)
    r = api.post("/api/claude/login/codigo", json={"codigo": "CODIGO-ERRADO"}, headers=h)
    assert r.status_code == 400 and "não foi aceito" in r.json()["detail"]


def test_codigo_sem_login_iniciado(api):
    r = api.post("/api/claude/login/codigo", json={"codigo": CODIGO_BOM}, headers={"Origin": ORIGEM})
    assert r.status_code == 400 and "Conectar ao Claude" in r.json()["detail"]


def test_codigo_com_espaco_e_recusado(api):
    r = api.post("/api/claude/login/codigo", json={"codigo": "abc def; rm -rf"}, headers={"Origin": ORIGEM})
    assert r.status_code == 400


def test_analise_cli_exige_conexao(api):
    r = api.post("/api/jobs/analise", json={}, headers={"Origin": ORIGEM})
    assert r.status_code == 400
    assert "Conecte o Claude em Configurações" in r.json()["detail"]
    r = api.post("/api/analise/teste/1", headers={"Origin": ORIGEM})
    assert r.status_code == 400


def test_claude_nao_instalado(api, monkeypatch):
    monkeypatch.setenv("CLAUDE_BIN", "/caminho/que/nao/existe/claude")
    get_settings.cache_clear()
    r = api.get("/api/claude/status")
    assert r.json()["conectado"] is False and "não encontrado" in r.json()["erro"]


def test_cancelar_login_encerra_o_processo(api):
    from app.ai import claude_login

    h = {"Origin": ORIGEM}
    assert api.post("/api/claude/login/iniciar", headers=h).status_code == 200
    proc = claude_login.conexao(get_settings())._pendente.proc
    r = api.post("/api/claude/login/cancelar", headers=h)
    assert r.status_code == 200 and r.json()["aguardando_codigo"] is False
    assert proc.poll() is not None
