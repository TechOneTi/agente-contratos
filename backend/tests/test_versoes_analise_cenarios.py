import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai.esquema import PROMPT_VERSAO
from app.config import get_settings
from app.db import sessao
from app.jobs import gerenciador
from app.jobs.analise import (
    ParametrosAnalise, analisar_e_gravar, desatualizados, executar_analise, gravar_erro, versao_desatualizada,
    versoes_dos_documentos,
)
from app.leitura.despachante import LEITURA_VERSAO
from app.models import Analise, Anexo, Contrato, Job
from app.routes.jobs import router

TEXTO_CONTRATO = "Os preços serão reajustados anualmente pela variação do IPCA/IBGE. As partes manterão sigilo."
SUPLEMENTO = "FORNECEDOR-SINTETICO-ZETA"
OBJETO = "Objeto Sintetico Omega"


def _hash_esperado(*pares: str) -> str:
    return hashlib.sha256("\n".join(sorted(pares)).encode("utf-8")).hexdigest()


@pytest.fixture
def ia(settings, monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    monkeypatch.setenv("AI_MOCK_ATRASO", "0")
    monkeypatch.setenv("AI_MOCK_FALHAS", "false")
    monkeypatch.setenv("DB_PATH", settings.db_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(settings.claude_config_path))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _contrato(n: int, *, hash_sha256: str | None = "h1", leitura: int | None = LEITURA_VERSAO) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=n, agreement_number=f"C-{n}", supplier=SUPLEMENTO, description=OBJETO,
                       end_date="2026-12-10", has_attachments=True))
        s.add(Anexo(attached_document_id=1000 + n, agreement_header_id=n, file_name=f"contrato-{n}.pdf",
                    download_status="baixado", texto_status="ok", texto_extraido=TEXTO_CONTRATO,
                    oracle_creation_date="2025-01-01", hash_sha256=hash_sha256, leitura_versao=leitura))


def _analise_atual(n: int) -> None:
    _contrato(n)
    analisar_e_gravar(n)


def _editar_analise(n: int, **campos) -> None:
    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == n)).one()
        for campo, valor in campos.items():
            setattr(a, campo, valor)


def _editar_anexo(attached_document_id: int, **campos) -> None:
    with sessao() as s:
        a = s.get(Anexo, attached_document_id)
        for campo, valor in campos.items():
            setattr(a, campo, valor)


def _analise(n: int) -> Analise | None:
    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == n)).first()
        if a is None:
            return None
        s.expunge(a)
        return a


def _app_com_rotas() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


async def _rodar(parametros: dict, settings) -> Job:
    async def executor(prog, params):
        await executar_analise(prog, params, settings)

    jid = gerenciador.iniciar_job("analise", parametros, executor)
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        job = s.get(Job, jid)
        s.expunge(job)
        return job


def _settings_mock(settings):
    return settings.model_copy(update={"ai_mode": "mock"})


def test_hash_sem_hash_sha256_e_estavel_e_muda_quando_aparece(settings, ia):
    assert versoes_dos_documentos([{"attached_document_id": 1, "hash_sha256": None, "leitura_versao": 2}])[1] \
        == _hash_esperado("1:")
    assert versoes_dos_documentos([{"attached_document_id": 1, "hash_sha256": "", "leitura_versao": 2}])[1] \
        == _hash_esperado("1:")
    _contrato(1, hash_sha256=None)
    analisar_e_gravar(1)
    assert _analise(1).hash_documentos == _hash_esperado("1001:")
    assert desatualizados()["ids"] == []
    _editar_anexo(1001, hash_sha256="agora-tem-hash")
    info = desatualizados()
    assert info["ids"] == [1] and info["por_motivo"]["documentos"] == 1


def test_anexo_que_deixa_de_ser_baixado_conta_como_documento(settings, ia):
    _analise_atual(1)
    with sessao() as s:
        s.add(Anexo(attached_document_id=1002, agreement_header_id=1, file_name="aditivo.pdf",
                    download_status="baixado", texto_status="ok", texto_extraido=TEXTO_CONTRATO,
                    hash_sha256="h2", leitura_versao=LEITURA_VERSAO))
    analisar_e_gravar(1)
    assert desatualizados()["ids"] == []
    _editar_anexo(1002, download_status="erro")
    info = desatualizados()
    assert info["ids"] == [1]
    assert info["por_motivo"] == {"prompt": 0, "leitura": 0, "documentos": 1}


def test_erro_depois_nao_apaga_analise_valida(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0")
    antes = _analise(1)
    gravar_erro(1, "Falha na tentativa nova.")
    depois = _analise(1)
    assert depois.ultimo_erro == "Falha na tentativa nova."
    assert depois.analisado_em == antes.analisado_em and depois.prompt_versao == "1.0"
    assert depois.hash_documentos == antes.hash_documentos
    assert desatualizados()["ids"] == [1]


def test_erro_sem_analise_anterior_nao_entra(settings, ia):
    _contrato(1)
    gravar_erro(1, "Falha na primeira tentativa.")
    assert _analise(1).analisado_em is None
    assert desatualizados() == {"ids": [], "por_motivo": {"prompt": 0, "leitura": 0, "documentos": 0},
                                "revisados_fora": 0}


def test_leitura_salva_nula_com_anexo_em_leitura_antiga_nao_e_motivo(settings, ia):
    _contrato(1, leitura=LEITURA_VERSAO - 1)
    analisar_e_gravar(1)
    _editar_analise(1, leitura_versao=None)
    assert desatualizados() == {"ids": [], "por_motivo": {"prompt": 0, "leitura": 0, "documentos": 0},
                                "revisados_fora": 0}


def test_leitura_nula_com_anexo_atual_e_motivo(settings, ia):
    _analise_atual(1)
    _editar_analise(1, leitura_versao=None)
    assert desatualizados()["por_motivo"]["leitura"] == 1


def test_leitura_salva_antiga_com_anexo_atual_e_motivo_e_depois_sai(settings, ia):
    _contrato(1, leitura=LEITURA_VERSAO - 1)
    analisar_e_gravar(1)
    _editar_anexo(1001, leitura_versao=LEITURA_VERSAO)
    assert desatualizados()["por_motivo"]["leitura"] == 1
    analisar_e_gravar(1)
    assert _analise(1).leitura_versao == LEITURA_VERSAO
    assert desatualizados()["ids"] == []


@pytest.mark.parametrize("valor,desatualizada", [
    ("2.1", False), (" 2.1", False), ("2.1 ", False), ("2.1\n", False), ("2.1.0", False),
    ("2.1.0.0.0.0", False), ("2.2", False), ("999999.0", False),
    ("2.0", True), (" 2.0", True), ("2", True), ("2.0.0", True), ("2.0.0.0.0.0", True),
    ("1.9", True), ("1.0", True), ("v2", True), ("2.x", True), ("", True), ("   ", True), ("1e3", True),
    ("9999999999", True), ("2.0.0.0.0.0.0", True), ("٢.٠", True), ("-1", True), ("2,0", True),
    ("2.0.", True), (".2", True), ("0x2", True),
])
def test_versao_de_prompt_estranha(valor, desatualizada):
    assert versao_desatualizada(valor, PROMPT_VERSAO) is desatualizada


def test_versao_de_prompt_enorme_nao_derruba(settings, ia):
    assert versao_desatualizada("9" * 100_000, PROMPT_VERSAO) is True
    _analise_atual(1)
    _editar_analise(1, prompt_versao="v2")
    _analise_atual(2)
    _editar_analise(2, prompt_versao="99999999999999999999999999")
    info = desatualizados()
    assert info["ids"] == [1, 2] and info["por_motivo"]["prompt"] == 2


def test_ids_inexistentes_com_somente_desatualizados_dao_400(settings, ia, monkeypatch):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0")
    cliente = TestClient(_app_com_rotas())
    r = cliente.post("/api/jobs/analise", json={"somente_nao_analisados": False, "somente_desatualizados": True,
                                                "ids": [999]})
    assert r.status_code == 400
    assert "Contrato não encontrado" in r.json()["detail"]


def test_parametros_422_casos_extras(settings):
    cliente = TestClient(_app_com_rotas())
    r = cliente.post("/api/jobs/analise", json={"somente_desatualizados": True})
    assert r.status_code == 422
    r = cliente.post("/api/jobs/analise", json={"somente_nao_analisados": False, "somente_desatualizados": True,
                                                "limite": 0})
    assert r.status_code == 422
    r = cliente.post("/api/jobs/analise", json={"somente_nao_analisados": False, "somente_desatualizados": "talvez"})
    assert r.status_code == 422


@pytest.mark.anyio
async def test_job_com_ids_inexistentes_nao_quebra(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0")
    job = await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True, "ids": [999]},
                       _settings_mock(settings))
    assert job.status == "concluido" and job.total == 0
    assert "999" in job.log and "não está desatualizado" in job.log
    assert _analise(1).prompt_versao == "1.0"


@pytest.mark.anyio
async def test_job_nao_apaga_revisao_humana(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0", revisado_por_humano=True)
    antes = _analise(1)
    job = await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True},
                       _settings_mock(settings))
    depois = _analise(1)
    assert job.status == "concluido" and job.total == 0
    assert depois.revisado_por_humano is True
    assert depois.prompt_versao == "1.0"
    assert depois.analisado_em == antes.analisado_em
    assert "revisada por pessoa, não incluída" in job.log
    assert desatualizados()["revisados_fora"] == 1


@pytest.mark.anyio
async def test_job_revisado_com_ids_nao_e_reanalisado_por_este_caminho(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0", revisado_por_humano=True)
    await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True, "ids": [1]},
                 _settings_mock(settings))
    assert _analise(1).revisado_por_humano is True
    assert _analise(1).prompt_versao == "1.0"


@pytest.mark.anyio
async def test_log_do_job_sem_texto_de_contrato(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0")
    _analise_atual(2)
    _editar_analise(2, revisado_por_humano=True, prompt_versao="1.0")
    job = await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True},
                       _settings_mock(settings))
    texto_log = job.log or ""
    for proibido in (SUPLEMENTO, OBJETO, "IPCA", "sigilo", "reajustados", TEXTO_CONTRATO):
        assert proibido not in texto_log, proibido
    assert "Análises desatualizadas: 1 (prompt: 1 · leitura: 0 · documentos: 0)." in texto_log


@pytest.mark.anyio
async def test_vazio_depois_do_job_fica_vazio(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0")
    await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True}, _settings_mock(settings))
    job = await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True}, _settings_mock(settings))
    assert job.total == 0 and "Nada a reanalisar: nenhuma análise desatualizada." in job.log


def test_rota_contagem_sem_banco_vazio(settings, ia):
    cliente = TestClient(_app_com_rotas())
    r = cliente.get("/api/jobs/analise/desatualizados")
    assert r.status_code == 200
    assert r.json() == {"total": 0, "por_motivo": {"prompt": 0, "leitura": 0, "documentos": 0}, "revisados_fora": 0}
    assert set(r.json()) == {"total", "por_motivo", "revisados_fora"}


def test_rota_job_por_id_continua_funcionando(settings, ia):
    with sessao() as s:
        j = Job(tipo="analise", status="concluido", parametros="{}", total=0, processados=0, sucesso=0, erros=0)
        s.add(j)
        s.flush()
        jid = j.id
    cliente = TestClient(_app_com_rotas())
    r = cliente.get(f"/api/jobs/{jid}")
    assert r.status_code == 200 and r.json()["id"] == jid
    assert cliente.get("/api/jobs/999999").status_code == 404
    assert cliente.get("/api/jobs/analise/desatualizados").status_code == 200


def test_rota_contagem_nao_vaza_ids_mesmo_com_desatualizados(settings, ia):
    _analise_atual(7)
    _editar_analise(7, prompt_versao="1.0")
    cliente = TestClient(_app_com_rotas())
    corpo = cliente.get("/api/jobs/analise/desatualizados").json()
    assert corpo["total"] == 1
    assert "ids" not in corpo and set(corpo) == {"total", "por_motivo", "revisados_fora"}
