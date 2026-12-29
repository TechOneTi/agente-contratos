import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

from app import db as app_db
from app.ai.esquema import PROMPT_VERSAO
from app.config import get_settings
from app.db import init_db, sessao
from app.jobs import gerenciador
from app.jobs.analise import (
    ParametrosAnalise, analisar_e_gravar, desatualizados, executar_analise, selecionar_contratos,
    versao_desatualizada, versoes_dos_documentos,
)
from app.leitura.despachante import LEITURA_VERSAO
from app.models import Analise, Anexo, Contrato, Job
from app.routes.jobs import router

TEXTO_CONTRATO = "Os preços serão reajustados anualmente pela variação do IPCA/IBGE. As partes manterão sigilo."
COLUNAS_VERSAO = ("prompt_versao", "leitura_versao", "hash_documentos", "modelo_usado", "analisado_em",
                  "revisado_por_humano")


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


def _contrato(n: int, *, hash_sha256: str = "h1", leitura: int | None = LEITURA_VERSAO) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=n, agreement_number=f"C-{n}", end_date="2026-12-10", has_attachments=True))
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


def _leitura_do_anexo(attached_document_id: int) -> int | None:
    with sessao() as s:
        return s.get(Anexo, attached_document_id).leitura_versao


def _valores(n: int) -> dict | None:
    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == n)).first()
        return None if a is None else {c: getattr(a, c) for c in COLUNAS_VERSAO}


def _app_com_rotas() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


async def _rodar(parametros: dict, settings_job) -> int:
    async def executor(prog, params):
        await executar_analise(prog, params, settings_job)

    jid = gerenciador.iniciar_job("analise", parametros, executor)
    await gerenciador.aguardar_job(jid)
    return jid


def _ler_job(jid: int) -> Job:
    with sessao() as s:
        return s.get(Job, jid)


def _settings_job(settings):
    return settings.model_copy(update={"ai_mode": "mock"})


def test_versoes_dos_documentos():
    docs = [
        {"attached_document_id": 1, "hash_sha256": "aaa", "leitura_versao": 2},
        {"attached_document_id": 2, "hash_sha256": "bbb", "leitura_versao": 1},
    ]
    leitura, hash_ = versoes_dos_documentos(docs)
    assert leitura == 1
    assert hash_ == _hash_esperado("1:aaa", "2:bbb") and len(hash_) == 64
    assert versoes_dos_documentos(list(reversed(docs)))[1] == hash_
    assert versoes_dos_documentos([{**docs[0], "hash_sha256": "ccc"}, docs[1]])[1] != hash_
    assert versoes_dos_documentos(docs[:1])[1] != hash_
    entrou = docs + [{"attached_document_id": 3, "hash_sha256": "ccc", "leitura_versao": 2}]
    assert versoes_dos_documentos(entrou)[1] != hash_
    assert versoes_dos_documentos([docs[0], {**docs[1], "leitura_versao": None}])[0] is None
    assert versoes_dos_documentos([]) == (None, None)


@pytest.mark.anyio
async def test_analise_grava_versoes(settings, ia):
    _analise_atual(1)
    v = _valores(1)
    assert v["prompt_versao"] == PROMPT_VERSAO
    assert v["leitura_versao"] == LEITURA_VERSAO
    assert v["hash_documentos"] == _hash_esperado("1001:h1")
    assert v["modelo_usado"] and v["analisado_em"] is not None


def test_sem_ia_grava_versoes_nulas(settings, ia):
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="C-1", has_attachments=False))
    analisar_e_gravar(1)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=2, agreement_number="C-2", has_attachments=True))
        s.add(Anexo(attached_document_id=2002, agreement_header_id=2, file_name="escaneado.pdf",
                    download_status="baixado", texto_status="vazio_precisa_ocr", texto_extraido="",
                    hash_sha256="h2", leitura_versao=LEITURA_VERSAO))
    analisar_e_gravar(2)
    for n in (1, 2):
        v = _valores(n)
        assert v["prompt_versao"] is None and v["leitura_versao"] is None and v["hash_documentos"] is None
        assert v["analisado_em"] is None
    assert desatualizados()["ids"] == []


def test_atual_nao_e_desatualizado(settings, ia):
    _analise_atual(1)
    assert desatualizados() == {"ids": [], "por_motivo": {"prompt": 0, "leitura": 0, "documentos": 0},
                                "revisados_fora": 0}


def test_prompt_antigo(settings, ia):
    assert versao_desatualizada("1.0", "2.0")
    assert versao_desatualizada(None, "2.0")
    assert versao_desatualizada("texto que nao e versao", "2.0")
    assert versao_desatualizada("2.0", "2.1")
    assert not versao_desatualizada("2.0", "2.0")
    assert not versao_desatualizada("10.0", "2.0")

    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0")
    _analise_atual(2)
    _editar_analise(2, prompt_versao=None)
    _analise_atual(3)
    _editar_analise(3, prompt_versao="10.0")
    info = desatualizados()
    assert info["ids"] == [1, 2]
    assert info["por_motivo"] == {"prompt": 2, "leitura": 0, "documentos": 0}


def test_leitura_antiga(settings, ia):
    _analise_atual(1)
    _editar_analise(1, leitura_versao=LEITURA_VERSAO - 1)
    _analise_atual(2)
    _editar_analise(2, leitura_versao=None)
    _analise_atual(3)
    assert _leitura_do_anexo(1001) == LEITURA_VERSAO
    info = desatualizados()
    assert info["ids"] == [1, 2]
    assert info["por_motivo"] == {"prompt": 0, "leitura": 2, "documentos": 0}


def test_reanalisar_nao_resolve_leitura_antiga_entao_nao_e_motivo(settings, ia):
    _contrato(1, leitura=LEITURA_VERSAO - 1)
    analisar_e_gravar(1)
    assert _valores(1)["leitura_versao"] == LEITURA_VERSAO - 1
    assert desatualizados()["ids"] == []
    analisar_e_gravar(1)
    assert desatualizados()["ids"] == []
    _editar_anexo(1001, leitura_versao=LEITURA_VERSAO)
    info = desatualizados()
    assert info["ids"] == [1]
    assert info["por_motivo"] == {"prompt": 0, "leitura": 1, "documentos": 0}


@pytest.mark.parametrize("motivo", ["prompt", "leitura", "documentos"])
def test_depois_de_reanalisar_sai_da_lista(settings, ia, motivo):
    _analise_atual(1)
    if motivo == "prompt":
        _editar_analise(1, prompt_versao="1.0")
    elif motivo == "leitura":
        _editar_analise(1, leitura_versao=LEITURA_VERSAO - 1)
    else:
        _editar_anexo(1001, hash_sha256="h-novo")
    assert desatualizados()["ids"] == [1]
    analisar_e_gravar(1)
    assert desatualizados()["ids"] == []


def test_documento_mudou(settings, ia):
    _analise_atual(1)
    _editar_anexo(1001, hash_sha256="h-novo")
    _analise_atual(2)
    with sessao() as s:
        s.add(Anexo(attached_document_id=2002, agreement_header_id=2, file_name="aditivo.pdf",
                    download_status="baixado", texto_status="ok", texto_extraido=TEXTO_CONTRATO,
                    hash_sha256="h-aditivo", leitura_versao=LEITURA_VERSAO))
    _analise_atual(3)
    with sessao() as s:
        s.add(Anexo(attached_document_id=3003, agreement_header_id=3, file_name="pendente.pdf",
                    download_status="pendente", hash_sha256=None))
    info = desatualizados()
    assert info["ids"] == [1, 2]
    assert info["por_motivo"] == {"prompt": 0, "leitura": 0, "documentos": 2}


def test_varios_motivos_contam_em_cada_um(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0", leitura_versao=None)
    info = desatualizados()
    assert info["ids"] == [1]
    assert info["por_motivo"] == {"prompt": 1, "leitura": 1, "documentos": 0}


def test_revisado_por_humano_fica_fora(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0", revisado_por_humano=True)
    _analise_atual(2)
    _editar_analise(2, prompt_versao="1.0")
    info = desatualizados()
    assert info["ids"] == [2]
    assert info["revisados_fora"] == 1
    assert info["por_motivo"] == {"prompt": 1, "leitura": 0, "documentos": 0}


@pytest.mark.anyio
async def test_job_somente_desatualizados(settings, ia):
    for n in (1, 2, 3):
        _analise_atual(n)
    _editar_analise(2, prompt_versao="1.0")
    _editar_anexo(1003, hash_sha256="h-mudou")
    jid = await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True},
                       _settings_job(settings))
    job = _ler_job(jid)
    assert job.status == "concluido", job.log
    assert job.total == 2 and job.sucesso == 2 and job.erros == 0
    assert "Contrato 1 (C-1)" not in job.log
    assert "prompt: 1" in job.log and "documentos: 1" in job.log
    assert desatualizados()["ids"] == []


def test_parametros_conflitantes_422(settings):
    cliente = TestClient(_app_com_rotas())
    r = cliente.post("/api/jobs/analise", json={"somente_nao_analisados": True, "somente_desatualizados": True})
    assert r.status_code == 422
    assert "desmarque" in r.json()["detail"][0]["msg"]
    assert ParametrosAnalise(somente_nao_analisados=False, somente_desatualizados=True).somente_desatualizados
    assert ParametrosAnalise().somente_desatualizados is False


def test_ids_e_limite_com_desatualizados(settings, ia):
    for n in (1, 2, 3, 4):
        _analise_atual(n)
        _editar_analise(n, prompt_versao="1.0")
    base = {"somente_nao_analisados": False, "somente_desatualizados": True}
    assert selecionar_contratos(ParametrosAnalise(**base, ids=[1, 3])) == [1, 3]
    assert selecionar_contratos(ParametrosAnalise(**base, limite=2)) == [1, 2]
    assert selecionar_contratos(ParametrosAnalise(**base, ids=[2, 4], limite=1)) == [2]
    _editar_analise(3, prompt_versao=PROMPT_VERSAO)
    assert selecionar_contratos(ParametrosAnalise(**base, ids=[1, 3])) == [1]


@pytest.mark.anyio
async def test_vazio_explica(settings, ia):
    _analise_atual(1)
    jid = await _rodar({"somente_nao_analisados": False, "somente_desatualizados": True},
                       _settings_job(settings))
    job = _ler_job(jid)
    assert job.status == "concluido" and job.total == 0
    assert "Nada a reanalisar: nenhuma análise desatualizada." in job.etapa_atual
    assert "Nada a reanalisar" in job.log


def test_rota_contagem(settings, ia):
    _analise_atual(1)
    _editar_analise(1, prompt_versao="1.0")
    _analise_atual(2)
    cliente = TestClient(_app_com_rotas())
    r = cliente.get("/api/jobs/analise/desatualizados")
    assert r.status_code == 200
    assert r.json() == {"total": 1, "por_motivo": {"prompt": 1, "leitura": 0, "documentos": 0}, "revisados_fora": 0}


def test_banco_antigo_ganha_colunas_e_vira_desatualizado(settings, ia):
    _analise_atual(1)
    assert _leitura_do_anexo(1001) == LEITURA_VERSAO
    with sessao() as s:
        s.execute(text("ALTER TABLE analises DROP COLUMN leitura_versao"))
        s.execute(text("ALTER TABLE analises DROP COLUMN hash_documentos"))
    init_db(settings.db_file_path)
    colunas = {c["name"] for c in inspect(app_db._engine).get_columns("analises")}
    assert {"leitura_versao", "hash_documentos"} <= colunas
    v = _valores(1)
    assert v["leitura_versao"] is None and v["hash_documentos"] is None
    info = desatualizados()
    assert info["ids"] == [1]
    assert info["por_motivo"] == {"prompt": 0, "leitura": 1, "documentos": 1}
