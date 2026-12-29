import asyncio
import io
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import servicos
from app.ai.analisar import ErroAnalise
from app.config import Settings, get_settings
from app.db import sessao
from app.jobs import analise as job_analise
from app.jobs import gerenciador
from app.jobs.analise import concorrencia, executar_analise
from app.jobs.carga import executar_carga
from app.models import Analise, Job
from app.oracle_client import OracleClient
from mock_oracle.app import criar_app
from tests.conftest import cliente_para_app, cliente_http

ORIGEM = {"Origin": "http://localhost:5173"}


@pytest.fixture
def ia_mock(monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    monkeypatch.setenv("AI_MOCK_ATRASO", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _carga(settings, app):
    async def executor(prog, params):
        await executar_carga(prog, params, settings, cliente_para_app(app, settings))

    jid = gerenciador.iniciar_job("carga", {}, executor)
    await gerenciador.aguardar_job(jid)


async def _analise(settings, parametros=None, trocar_para_mock=True) -> Job:
    if trocar_para_mock and settings.ai_mode == "cli" and get_settings().ai_mode == "mock":
        settings = settings.model_copy(update={"ai_mode": "mock", "oracle_mock": True})

    async def executor(prog, params):
        await executar_analise(prog, params, settings)

    jid = gerenciador.iniciar_job("analise", parametros or {}, executor)
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        return s.get(Job, jid)


def _analises() -> dict[int, Analise]:
    with sessao() as s:
        return {a.agreement_header_id: a for a in s.scalars(select(Analise))}


pytestmark_async = pytest.mark.anyio


@pytest.mark.anyio
async def test_job_analisa_todos_e_grava(settings, mock_app, ia_mock):
    await _carga(settings, mock_app)
    job = await _analise(settings)

    assert job.status == "concluido", job.log
    assert job.total == 4 and job.sucesso == 3 and job.sem_ia == 1 and job.erros == 0
    a = _analises()
    assert a[300000000001].indice_reajuste == "IPCA" and a[300000000001].precisa_revisao is True
    assert a[300000000001].raw_json and a[300000000001].analisado_em
    assert a[300000000003].indice_reajuste == "IGP-M"
    assert a[300000000002].precisa_revisao is True and a[300000000002].analisado_em is None
    assert "sem texto legível" in a[300000000002].motivo_sem_analise
    assert a[300000000002].indice_reajuste is None
    assert a[300000000005].indice_reajuste == "nao_encontrado"
    assert "pedida correção" in job.log
    assert "IA SIMULADA" in job.log
    assert "variação acumulada" not in job.log

    job2 = await _analise(settings)
    assert job2.total == 0 and job2.status == "concluido"

    with sessao() as s:
        s.scalars(select(Analise).where(Analise.agreement_header_id == 300000000001)).one().revisado_por_humano = True
    job3 = await _analise(settings, {"ids": [300000000001], "somente_nao_analisados": False})
    assert job3.total == 1 and job3.sucesso == 1
    assert _analises()[300000000001].revisado_por_humano is False


@pytest.mark.anyio
async def test_erro_em_um_contrato_nao_derruba_o_job(settings, mock_app, ia_mock, monkeypatch):
    await _carga(settings, mock_app)
    original = job_analise.analisar_contrato

    def falha_no_3(contrato, anexos):
        if contrato["agreement_header_id"] == 300000000003:
            raise ErroAnalise("Resposta da IA inválida mesmo após o pedido de correção: teste")
        return original(contrato, anexos)

    monkeypatch.setattr(job_analise, "analisar_contrato", falha_no_3)
    job = await _analise(settings)
    assert job.status == "concluido" and job.sucesso == 2 and job.sem_ia == 1 and job.erros == 1
    a = _analises()[300000000003]
    assert a.analisado_em is None and "inválida" in a.ultimo_erro


@pytest.mark.anyio
async def test_cancelamento_e_um_job_por_tipo(settings, mock_app, ia_mock, monkeypatch):
    await _carga(settings, mock_app)

    def lento(agreement_id):
        time.sleep(0.3)
        return {"avisos": [], "confianca": "alta", "precisa_revisao": False}

    monkeypatch.setattr(job_analise, "analisar_e_gravar", lento)

    async def executor(prog, params):
        await executar_analise(prog, params, settings)

    jid = gerenciador.iniciar_job("analise", {}, executor)
    with pytest.raises(gerenciador.JobJaRodando):
        gerenciador.iniciar_job("analise", {}, executor)
    await asyncio.sleep(0.4)
    assert gerenciador.cancelar_job(jid)
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        job = s.get(Job, jid)
    assert job.status == "cancelado"
    assert 0 < job.processados < job.total


@pytest.mark.anyio
async def test_concorrencia_por_modo(settings, mock_app, ia_mock, monkeypatch):
    assert concorrencia(Settings(_env_file=None, ai_mode="cli", ai_concorrencia=5)) == 1
    assert concorrencia(Settings(_env_file=None, ai_mode="api", ai_concorrencia=3)) == 3

    await _carga(settings, mock_app)
    ativos, maximo = 0, 0

    def medir(agreement_id):
        nonlocal ativos, maximo
        ativos += 1
        maximo = max(maximo, ativos)
        time.sleep(0.15)
        ativos -= 1
        return {"avisos": []}

    monkeypatch.setattr(job_analise, "analisar_e_gravar", medir)
    await _analise(Settings(_env_file=None, ai_mode="cli", db_path=settings.db_path), trocar_para_mock=False)
    assert maximo == 1
    maximo = 0
    await _analise(Settings(_env_file=None, ai_mode="api", ai_concorrencia=3, db_path=settings.db_path))
    assert maximo == 3


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("ORACLE_MOCK", "false")
    monkeypatch.setenv("ORACLE_BASE_URL", "http://oracle.test/fscmRestApi/resources/11.13.18.05")
    monkeypatch.setenv("ORACLE_USER", "u")
    monkeypatch.setenv("ORACLE_PASSWORD", "p")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("PDF_DIR", str(tmp_path / "pdfs"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-login"))
    monkeypatch.setenv("AI_MODE", "api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-teste")
    monkeypatch.setenv("AI_MOCK_ATRASO", "0")
    monkeypatch.setenv("FONTE_CONTRATOS", "acordos")
    monkeypatch.setenv("OCR_ATIVO", "false")
    get_settings.cache_clear()
    mock = criar_app(atraso=0.0, simular_falhas=False)

    def fabrica(settings):
        u, p = settings.oracle_credenciais
        return OracleClient(settings.oracle_url_efetiva, u, p, transport=httpx.ASGITransport(app=mock))

    monkeypatch.setattr(servicos, "criar_cliente_oracle", fabrica)
    from app.ai import analisar as modulo

    monkeypatch.setattr(modulo, "_chamar_api", lambda sis, msgs, s: (modulo._chamar_mock(sis, msgs, s)[0], "api:fake"))
    from app.main import app

    with cliente_http(app) as client:
        yield client
    get_settings.cache_clear()


def _esperar(api, job_id, limite=90):
    fim = time.time() + limite
    while time.time() < fim:
        j = api.get(f"/api/jobs/{job_id}").json()
        if j["status"] not in ("pendente", "rodando"):
            return j
        time.sleep(0.1)
    raise AssertionError("job não terminou")


@pytest.fixture
def com_dados(api):
    jid = api.post("/api/jobs/carga", json={}).json()["id"]
    assert _esperar(api, jid)["status"] == "concluido"
    r = api.post("/api/jobs/analise", json={}, headers=ORIGEM)
    assert r.status_code == 202, r.text
    j = _esperar(api, r.json()["id"])
    assert j["status"] == "concluido" and j["sucesso"] == 3 and j["sem_ia"] == 1, j["ultimas_linhas_log"]
    return api


def test_sse_da_analise(com_dados):
    api = com_dados
    jid = api.get("/api/jobs?tipo=analise").json()[0]["id"]
    with api.stream("GET", f"/api/jobs/{jid}/stream") as r:
        corpo = "".join(r.iter_text())
    assert "event: fim" in corpo
    dados = json.loads(corpo.split("data: ", 1)[1].split("\n", 1)[0])
    assert dados["status"] == "concluido" and dados["processados"] == 4


def test_endpoint_de_teste_analisa_um(com_dados):
    r = com_dados.post("/api/analise/teste/300000000001", headers=ORIGEM)
    assert r.status_code == 200, r.text
    assert r.json()["analise"]["indice_reajuste"] == "IPCA"
    assert com_dados.post("/api/analise/teste/999", headers=ORIGEM).status_code == 404


def test_filtros_da_lista(com_dados):
    api = com_dados

    def ids(**q):
        return {c["agreement_number"] for c in api.get("/api/contratos", params=q).json()["itens"]}

    assert ids() == {"MOCK-0001", "MOCK-0002", "MOCK-0003", "MOCK-0005"}
    assert ids(indice="IPCA") == {"MOCK-0001"}
    assert ids(confidencialidade="nao_encontrado") == {"MOCK-0003", "MOCK-0005"}
    assert ids(lgpd="sim") == {"MOCK-0001"}
    assert ids(q="beta") == {"MOCK-0002"}
    assert ids(bu="BU Fictícia Norte") == {"MOCK-0003"}
    assert ids(status="CLOSED") == {"MOCK-0005"}
    assert "MOCK-0001" in ids(precisa_revisao="true")
    assert ids(analisado="true") == {"MOCK-0001", "MOCK-0003", "MOCK-0005"}
    assert ids(analisado="false") == {"MOCK-0002"}
    assert "MOCK-0002" in ids(precisa_revisao="true")
    item = api.get("/api/contratos", params={"q": "MOCK-0001"}).json()["itens"][0]
    assert item["analise"]["indice_reajuste"] == "IPCA" and item["analise"]["menciona_lgpd"] is True


def test_vence_em_dias(com_dados, monkeypatch):
    from datetime import date

    from app.routes import contratos as rotas

    monkeypatch.setattr(rotas, "hoje", lambda: date(2026, 11, 18))
    r = com_dados.get("/api/contratos", params={"vence_em_dias": 30}).json()
    assert [c["agreement_number"] for c in r["itens"]] == ["MOCK-0001"]
    d = com_dados.get("/api/dashboard").json()
    assert d["cards"]["vencem_30_dias"] == 1 and d["vencem_30_dias"][0]["dias_restantes"] == 22
    assert d["cards"]["total"] == 4 and d["cards"]["analisados"] == 3 and d["cards"]["reajuste_ipca"] == 1
    assert d["cards"]["sem_confidencialidade"] == 2
    assert d["cards"]["precisam_revisao"] == 4
    assert {x["indice"]: x["total"] for x in d["por_indice"]}["IGP-M"] == 1
    assert [m["mes"] for m in d["vencimentos_por_mes"]][:2] == ["2026-11", "2026-12"]
    assert d["vencimentos_por_mes"][1]["total"] == 1


def test_exportar_csv_e_excel(com_dados):
    r = com_dados.get("/api/contratos/exportar", params={"formato": "csv", "indice": "IPCA"})
    assert r.status_code == 200 and r.text.startswith("﻿")
    import csv

    linhas = list(csv.reader(io.StringIO(r.text[1:]), delimiter=";"))
    assert len(linhas) == 2 and linhas[1][0] == "MOCK-0001" and linhas[1][7] == "120000,50"
    r = com_dados.get("/api/contratos/exportar", params={"formato": "xlsx"})
    from openpyxl import load_workbook

    ws = load_workbook(io.BytesIO(r.content)).active
    assert ws.max_row == 5 and ws["A1"].value == "Nº"


def test_detalhe_com_analise_e_revisao(com_dados):
    api = com_dados
    d = api.get("/api/contratos/300000000002").json()
    assert d["analise"]["precisa_revisao"] is True and d["analise"]["analisado"] is False
    assert any(a["tipo"] == "escaneado" for a in d["alertas"])
    assert any(a["tipo"] == "sem_analise" and "IA não chamada" in a["mensagem"] for a in d["alertas"])
    assert not any(a["tipo"] == "baixa_confianca" for a in d["alertas"])
    r = api.post("/api/contratos/300000000002/revisao", json={"revisado": True, "observacao": "Conferido no papel."}, headers=ORIGEM)
    assert r.status_code == 200 and r.json()["revisado_por_humano"] is True
    d = api.get("/api/contratos/300000000002").json()
    assert d["analise"]["observacao_revisao"] == "Conferido no papel."
    assert "MOCK-0002" not in {c["agreement_number"] for c in api.get("/api/contratos", params={"precisa_revisao": "true"}).json()["itens"]}
    r = api.post("/api/contratos/300000000004/revisao", json={"revisado": True}, headers=ORIGEM)
    assert r.status_code in (404, 409)


def test_analise_duplicada_retorna_409(api, monkeypatch):
    jid = api.post("/api/jobs/carga", json={}).json()["id"]
    _esperar(api, jid)

    def lento(agreement_id):
        time.sleep(0.5)
        return {"avisos": []}

    monkeypatch.setattr(job_analise, "analisar_e_gravar", lento)
    r1 = api.post("/api/jobs/analise", json={}, headers=ORIGEM)
    r2 = api.post("/api/jobs/analise", json={}, headers=ORIGEM)
    assert r1.status_code == 202 and r2.status_code == 409
    api.post(f"/api/jobs/{r1.json()['id']}/cancelar", headers=ORIGEM)
    assert _esperar(api, r1.json()["id"])["status"] == "cancelado"


def test_ia_simulada_proibida_com_dados_reais(api, monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    get_settings.cache_clear()
    r = api.post("/api/jobs/analise", json={}, headers=ORIGEM)
    assert r.status_code == 400 and "ORACLE_MOCK" in r.json()["detail"]
