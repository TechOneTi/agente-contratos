import asyncio

import httpx
import pytest
from sqlalchemy import select

from app.db import sessao
from app.jobs import gerenciador
from app.jobs.carga import caminho_destino, executar_carga, nome_arquivo_seguro
from app.models import Anexo, Contrato, Job
from mock_oracle.app import criar_app
from tests.conftest import cliente_para_app

pytestmark = pytest.mark.anyio


async def rodar_carga(settings, app, parametros=None, **kw_cliente) -> Job:
    async def executor(prog, params):
        await executar_carga(prog, params, settings, cliente_para_app(app, settings, **kw_cliente))

    job_id = gerenciador.iniciar_job("carga", parametros or {}, executor)
    await gerenciador.aguardar_job(job_id)
    with sessao() as s:
        return s.get(Job, job_id)


def anexos_por_id() -> dict[int, Anexo]:
    with sessao() as s:
        return {a.attached_document_id: a for a in s.scalars(select(Anexo))}


async def test_carga_completa(settings, mock_app):
    job = await rodar_carga(settings, mock_app)

    assert job.status == "concluido"
    assert job.total == 4 and job.processados == 4 and job.sucesso == 4 and job.erros == 0

    with sessao() as s:
        ids = {c.agreement_header_id for c in s.scalars(select(Contrato))}
    assert 300000000004 not in ids

    anexos = anexos_por_id()
    pdf = settings.pdf_dir_path / "300000000001" / "400000000011_Contrato MOCK-0001.pdf"
    assert pdf.is_file() and pdf.stat().st_size == anexos[400000000011].file_length
    assert anexos[400000000011].download_status == "baixado"
    assert anexos[400000000011].texto_status == "ok"
    assert anexos[400000000011].paginas == 2
    assert "IPCA" in anexos[400000000011].texto_extraido
    assert anexos[400000000021].texto_status == "vazio_precisa_ocr"
    assert anexos[400000000032].download_status == "ignorado"
    assert anexos[400000000032].local_path is None
    assert "IPCA" not in (job.log or "")


async def test_segunda_carga_nao_rebaixa(settings, mock_app):
    await rodar_carga(settings, mock_app)
    downloads_1 = mock_app.state.chamadas["download"]
    assert downloads_1 == 5

    job2 = await rodar_carga(settings, mock_app)
    assert job2.status == "concluido" and job2.sucesso == 4
    assert mock_app.state.chamadas["download"] == downloads_1
    assert "já baixado" in job2.log


async def test_arquivo_com_tamanho_errado_e_baixado_de_novo(settings, mock_app):
    await rodar_carga(settings, mock_app)
    pdf = settings.pdf_dir_path / "300000000005" / "400000000051_Contrato MOCK-0005.pdf"
    pdf.write_bytes(b"corrompido")

    await rodar_carga(settings, mock_app)
    assert mock_app.state.chamadas["download_400000000051"] == 2
    assert mock_app.state.chamadas["download"] == 6
    assert pdf.stat().st_size == anexos_por_id()[400000000051].file_length


async def test_retoma_arquivo_no_disco_sem_status(settings, mock_app):
    await rodar_carga(settings, mock_app)
    with sessao() as s:
        s.get(Anexo, 400000000011).download_status = "pendente"
    await rodar_carga(settings, mock_app)
    assert mock_app.state.chamadas["download_400000000011"] == 1
    assert anexos_por_id()[400000000011].download_status == "baixado"


async def test_filtros_e_limite(settings, mock_app):
    job = await rodar_carga(settings, mock_app, {"limite_contratos": 2})
    assert job.total == 2

    job = await rodar_carga(settings, mock_app, {"status": ["CLOSED"]})
    assert job.total == 1

    job = await rodar_carga(settings, mock_app, {"procurement_bu": "bu fictícia norte", "somente_com_anexo": False})
    assert job.total == 2
    assert job.sucesso == 2


async def test_falhas_429_e_503_sao_superadas(settings):
    app = criar_app(atraso=0.0, simular_falhas=True)
    job = await rodar_carga(settings, app)
    assert job.status == "concluido" and job.erros == 0
    assert app.state.chamadas["download_400000000051"] == 2
    assert "HTTP 429" in job.log and "HTTP 503" in job.log


async def test_erro_em_um_contrato_nao_derruba_o_job(settings, mock_app):
    asgi = httpx.ASGITransport(app=mock_app)

    class TransporteComFalha(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if "/purchaseAgreements/300000000002/" in request.url.path:
                return httpx.Response(500)
            return await asgi.handle_async_request(request)

    from app.oracle_client import OracleClient

    async def executor(prog, params):
        u, p = settings.oracle_credenciais
        c = OracleClient(settings.oracle_url_efetiva, u, p, backoff_base=0.001, transport=TransporteComFalha())
        await executar_carga(prog, params, settings, c)

    job_id = gerenciador.iniciar_job("carga", {}, executor)
    await gerenciador.aguardar_job(job_id)
    with sessao() as s:
        job = s.get(Job, job_id)
    assert job.status == "concluido"
    assert job.erros == 1 and job.sucesso == 3
    assert "Contrato 300000000002: erro" in job.log


async def test_cancelamento(settings):
    app = criar_app(atraso=0.3, simular_falhas=False)
    settings.oracle_concorrencia = 1

    async def executor(prog, params):
        await executar_carga(prog, params, settings, cliente_para_app(app, settings))

    job_id = gerenciador.iniciar_job("carga", {}, executor)
    for _ in range(100):
        await asyncio.sleep(0.05)
        with sessao() as s:
            if s.get(Job, job_id).processados >= 1:
                break
    assert gerenciador.cancelar_job(job_id)
    await gerenciador.aguardar_job(job_id)

    with sessao() as s:
        job = s.get(Job, job_id)
    assert job.status == "cancelado"
    assert job.processados < job.total
    assert job.finalizado_em is not None
    assert not list(settings.pdf_dir_path.rglob("*.part"))


async def test_um_job_de_cada_tipo_por_vez(settings):
    liberar = asyncio.Event()

    async def executor_lento(prog, params):
        await liberar.wait()

    job_id = gerenciador.iniciar_job("carga", {}, executor_lento)
    with pytest.raises(gerenciador.JobJaRodando):
        gerenciador.iniciar_job("carga", {}, executor_lento)
    outro = gerenciador.iniciar_job("analise", {}, executor_lento)
    liberar.set()
    await gerenciador.aguardar_job(job_id)
    await gerenciador.aguardar_job(outro)
    novo = gerenciador.iniciar_job("carga", {}, executor_lento)
    await gerenciador.aguardar_job(novo)


def test_nome_arquivo_seguro_nao_sai_da_pasta(tmp_path):
    assert nome_arquivo_seguro("../../etc/passwd") == "passwd"
    assert nome_arquivo_seguro("..\\..\\win.ini") == "win.ini"
    assert nome_arquivo_seguro(None) == "arquivo"
    assert nome_arquivo_seguro("Contrato nº 1/2025.pdf") == "2025.pdf"
    destino = caminho_destino(tmp_path, 1, 2, "../../fora.pdf")
    assert destino.parent == (tmp_path / "1").resolve()


async def test_anexo_imagem_e_sinalizado_e_logado(settings, tmp_path):
    from app.jobs.carga import _extrair_se_preciso
    from tests.pdfs_sinteticos import png_texto

    png = tmp_path / "Reajuste 12-2021.PNG"
    png.write_bytes(png_texto())
    planilha = tmp_path / "planilha.xlsx"
    planilha.write_bytes(b"\x00\xff" * 50)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="X-1", has_attachments=True))
        s.add(Anexo(attached_document_id=11, agreement_header_id=1, file_name=png.name,
                    datatype_code="FILE", content_type="image/png", download_status="baixado",
                    local_path=str(png)))
        s.add(Anexo(attached_document_id=12, agreement_header_id=1, file_name="planilha.xlsx",
                    datatype_code="FILE", content_type="application/vnd.ms-excel", download_status="baixado",
                    local_path=str(planilha)))

    class Prog:
        linhas: list[str] = []

        def log(self, m):
            self.linhas.append(m)

    prog = Prog()
    assert await _extrair_se_preciso(prog, 11, 1)
    assert await _extrair_se_preciso(prog, 12, 1)
    anexos = anexos_por_id()
    assert anexos[11].texto_status == "imagem_precisa_ocr"
    assert anexos[12].texto_status == "nao_suportado"
    assert any("imagem" in l and "anexo 11" in l for l in prog.linhas)
    assert any("não suportado" in l and "anexo 12" in l for l in prog.linhas)


async def test_reextrair_sem_download(settings, mock_app, tmp_path):
    from app.reextrair import reextrair

    await rodar_carga(settings, mock_app)
    downloads = mock_app.state.chamadas["download"]
    with sessao() as s:
        s.get(Anexo, 400000000011).texto_status = "erro"
    resultado = reextrair(forcar=True, sem_ocr=True)
    assert mock_app.state.chamadas["download"] == downloads
    por_id = {r["anexo"]: r for r in resultado}
    assert por_id[400000000011]["antes"] == "erro" and por_id[400000000011]["depois"] == "ok"
    assert por_id[400000000021]["depois"] == "vazio_precisa_ocr"
    assert anexos_por_id()[400000000011].texto_status == "ok"


async def test_cancelado_com_tudo_concluido_vira_concluido(settings):
    async def executor(prog, params):
        prog.definir_total(2)
        prog.cancelar_evento.set()
        prog.item_ok()
        prog.item_ok()

    jid = gerenciador.iniciar_job("analise", {}, executor)
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        job = s.get(Job, jid)
    assert job.status == "concluido" and "todos os itens já tinham terminado" in job.log


async def test_cancelamento_conta_o_que_terminou(settings):
    app = criar_app(atraso=0.25, simular_falhas=False)

    async def executor(prog, params):
        await executar_carga(prog, params, settings, cliente_para_app(app, settings))

    jid = gerenciador.iniciar_job("carga", {}, executor)
    await asyncio.sleep(0.45)
    gerenciador.cancelar_job(jid)
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        job = s.get(Job, jid)
        completos = 0
        for c in s.scalars(select(Contrato)):
            arquivos = [a for a in s.scalars(select(Anexo).where(Anexo.agreement_header_id == c.agreement_header_id))
                        if a.datatype_code == "FILE"]
            if arquivos and all(a.texto_status is not None for a in arquivos):
                completos += 1
    assert job.processados == job.sucesso + job.erros
    assert job.processados == completos
    assert "1 anexos" not in job.log and "1 arquivos" not in job.log
