import json

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import cliente_http
from app import servicos
from app.config import get_settings
from app.oracle_client import OracleClient
from mock_oracle.app import criar_app

SENHA = "SenhaQueNaoPodeVazar#1"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("ORACLE_MOCK", "false")
    monkeypatch.setenv("ORACLE_BASE_URL", "http://oracle.test/fscmRestApi/resources/11.13.18.05")
    monkeypatch.setenv("ORACLE_USER", "usuario")
    monkeypatch.setenv("ORACLE_PASSWORD", SENHA)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-chave-secreta")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("PDF_DIR", str(tmp_path / "pdfs"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-login"))
    monkeypatch.setenv("FONTE_CONTRATOS", "acordos")
    monkeypatch.setenv("OCR_ATIVO", "false")
    get_settings.cache_clear()

    mock = criar_app(atraso=0.0)

    def fabrica(settings):
        u, p = settings.oracle_credenciais
        return OracleClient(settings.oracle_url_efetiva, u, p, transport=httpx.ASGITransport(app=mock))

    monkeypatch.setattr(servicos, "criar_cliente_oracle", fabrica)
    from app.main import app

    with cliente_http(app) as client:
        yield client
    get_settings.cache_clear()


def test_health(api):
    r = api.get("/api/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_config_nao_expoe_segredos(api):
    r = api.get("/api/config")
    assert r.status_code == 200
    assert SENHA not in r.text and "sk-chave-secreta" not in r.text
    assert r.json()["oracle_senha_configurada"] is True


def test_teste_conexao_ok(api):
    r = api.post("/api/oracle/teste-conexao").json()
    assert r["ok"] is True and r["total_contratos"] == 5


def test_teste_conexao_sem_credenciais(api, monkeypatch):
    monkeypatch.setenv("ORACLE_PASSWORD", "")
    get_settings.cache_clear()
    r = api.post("/api/oracle/teste-conexao").json()
    assert r["ok"] is False and "não configurada" in r["mensagem"]


def test_parametros_invalidos_sao_recusados(api):
    assert api.post("/api/jobs/carga", json={"limite_contratos": 0}).status_code == 422
    assert api.post("/api/jobs/carga", json={"status": "OPEN"}).status_code == 422


def test_carga_via_api_com_sse(api):
    r = api.post("/api/jobs/carga", json={"limite_contratos": 3})
    assert r.status_code == 202
    job_id = r.json()["id"]

    eventos = []
    with api.stream("GET", f"/api/jobs/{job_id}/stream") as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        for linha in resp.iter_lines():
            if linha.startswith("data: ") and linha != "data: {}":
                eventos.append(json.loads(linha[6:]))
    assert eventos, "SSE não emitiu eventos"
    ultimo = eventos[-1]
    assert set(ultimo) >= {"status", "etapa_atual", "total", "processados", "sucesso", "erros", "ultimas_linhas_log"}
    assert ultimo["status"] == "concluido" and ultimo["processados"] == 3

    historico = api.get("/api/jobs").json()
    assert historico[0]["id"] == job_id

    detalhe = api.get("/api/contratos/300000000002").json()
    assert detalhe["anexos"][0]["texto_status"] == "vazio_precisa_ocr"
    pdf = api.get("/api/anexos/400000000011/arquivo")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    assert api.post(f"/api/jobs/{job_id}/cancelar").status_code == 409
