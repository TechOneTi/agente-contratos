import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import sessao
from app.jobs.analise import analisar_e_gravar, desatualizados, executar_analise, ParametrosAnalise
from app.jobs import gerenciador
from app.leitura.despachante import LEITURA_VERSAO
from app.models import Analise, Anexo, Contrato, Job

TEXTO = "Os preços serão reajustados anualmente pela variação do IPCA/IBGE. As partes manterão sigilo."
SEM_MOTIVO = {"ids": [], "por_motivo": {"prompt": 0, "leitura": 0, "documentos": 0}, "revisados_fora": 0}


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


def _contrato_com_anexos(n: int, versoes: list[int | None]) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=n, agreement_number=f"C-{n}", has_attachments=True))
        for i, v in enumerate(versoes):
            s.add(Anexo(attached_document_id=100 * n + i, agreement_header_id=n, file_name=f"doc-{n}-{i}.pdf",
                        download_status="baixado", texto_status="ok", texto_extraido=TEXTO,
                        oracle_creation_date=f"2025-01-0{i + 1}", hash_sha256=f"h{n}{i}", leitura_versao=v))


def _editar_anexo(attached_document_id: int, **campos) -> None:
    with sessao() as s:
        a = s.get(Anexo, attached_document_id)
        for campo, valor in campos.items():
            setattr(a, campo, valor)


def _editar_analise(n: int, **campos) -> None:
    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == n)).one()
        for campo, valor in campos.items():
            setattr(a, campo, valor)


def _analise(n: int) -> Analise:
    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == n)).one()
        s.expunge(a)
        return a


def test_versoes_mistas_com_analise_antiga_nao_entram_como_leitura(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO, LEITURA_VERSAO - 1])
    analisar_e_gravar(1)
    assert _analise(1).leitura_versao == LEITURA_VERSAO - 1
    assert desatualizados() == SEM_MOTIVO
    _editar_analise(1, leitura_versao=None)
    assert desatualizados() == SEM_MOTIVO


def test_versoes_mistas_com_anexo_sem_versao_nao_e_motivo(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO, None])
    analisar_e_gravar(1)
    assert _analise(1).leitura_versao is None
    _editar_analise(1, leitura_versao=None)
    assert desatualizados()["por_motivo"]["leitura"] == 0


def test_mistas_viram_motivo_so_quando_o_antigo_for_relido(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO, LEITURA_VERSAO - 1])
    analisar_e_gravar(1)
    assert desatualizados()["ids"] == []
    _editar_anexo(101, leitura_versao=LEITURA_VERSAO)
    info = desatualizados()
    assert info["ids"] == [1] and info["por_motivo"]["leitura"] == 1
    analisar_e_gravar(1)
    assert _analise(1).leitura_versao == LEITURA_VERSAO
    assert desatualizados() == SEM_MOTIVO


def test_sem_loop_com_leitura_salva_nula_e_anexos_atuais(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO, LEITURA_VERSAO])
    analisar_e_gravar(1)
    _editar_analise(1, leitura_versao=None)
    assert desatualizados()["ids"] == [1]
    analisar_e_gravar(1)
    assert desatualizados() == SEM_MOTIVO


def test_analise_salva_em_versao_maior_que_a_atual_nao_e_motivo(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO])
    analisar_e_gravar(1)
    _editar_analise(1, leitura_versao=LEITURA_VERSAO + 1)
    assert desatualizados()["por_motivo"]["leitura"] == 0
    assert desatualizados()["ids"] == []


def test_anexo_em_versao_futura_com_analise_antiga(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO])
    analisar_e_gravar(1)
    _editar_anexo(100, leitura_versao=LEITURA_VERSAO + 1)
    assert desatualizados()["por_motivo"]["leitura"] == 0


def test_documento_muda_com_versoes_mistas_conta_so_documentos(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO, LEITURA_VERSAO - 1])
    analisar_e_gravar(1)
    _editar_anexo(100, hash_sha256="novo")
    info = desatualizados()
    assert info["ids"] == [1]
    assert info["por_motivo"] == {"prompt": 0, "leitura": 0, "documentos": 1}


@pytest.mark.anyio
async def test_job_nao_seleciona_mistas_sem_leitura_nova(settings, ia):
    _contrato_com_anexos(1, [LEITURA_VERSAO, LEITURA_VERSAO - 1])
    analisar_e_gravar(1)
    _editar_analise(1, leitura_versao=None)
    _contrato_com_anexos(2, [LEITURA_VERSAO])
    analisar_e_gravar(2)
    _editar_analise(2, leitura_versao=None)
    assert desatualizados()["ids"] == [2]
    assert ParametrosAnalise(somente_nao_analisados=False, somente_desatualizados=True).somente_desatualizados
    async def executor(prog, params):
        await executar_analise(prog, params, settings.model_copy(update={"ai_mode": "mock"}))

    jid = gerenciador.iniciar_job("analise", {"somente_nao_analisados": False, "somente_desatualizados": True},
                                  executor)
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        job = s.get(Job, jid)
        assert job.status == "concluido" and job.total == 1 and job.sucesso == 1
    assert _analise(1).leitura_versao is None
