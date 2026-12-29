import os
from pathlib import Path

import httpx
import pytest

from app.jobs import gerenciador
from app.jobs.carga_contratos import executar_carga_contratos
from app.db import sessao
from app.models import Anexo, Contrato, Job
from app.oracle_client import OracleClient, OracleErro
from mock_oracle.app import _pdf_texto, criar_app, nova_versao_ec
from tests.conftest import cliente_para_app
from tests.test_carga_contratos_carga import (
    ID_0001,
    ID_0003,
    ID_0004,
    NUMERO_0001,
    PCD_0001_V1,
    anexos_por_id,
    contratos_no_banco,
    rodar_carga_ec,
    zerar_banco,
)

PCD_0002 = 500000000021


def _linha_mock(app, numero: str, versao: int | None = None) -> dict:
    for linha in app.state.contratos_ec:
        if linha["item"]["ContractNumber"] == numero and (
            versao is None or linha["item"]["MajorVersion"] == versao
        ):
            return linha
    raise AssertionError(f"linha simulada não encontrada: {numero} v{versao}")


@pytest.mark.anyio
async def test_mesmo_id_com_arquivo_novo_baixa_de_novo_e_relê(settings, mock_app):
    await rodar_carga_ec(settings, mock_app)
    linha = _linha_mock(mock_app, NUMERO_0001)
    doc = next(d for d in linha["filhos"]["ContractDocuments"] if d["AttachedDocumentId"] == PCD_0001_V1)
    novo_pdf = _pdf_texto("CONTRATO MOCK-EC-0001 (FICTÍCIO, REVISADO)", [[
        "CLÁUSULA QUINTA - DO REAJUSTE. Reajuste pela variação do IPCA revisado na mesma posição."
    ]])
    mock_app.state.arquivos_ec[PCD_0001_V1] = novo_pdf
    doc["UploadedFileLength"] = len(novo_pdf)
    doc["LastUpdateDate"] = "2026-03-01T00:00:00+00:00"

    baixados = mock_app.state.chamadas["download_ec"]
    job = await rodar_carga_ec(settings, mock_app)
    assert job.status == "concluido" and job.erros == 0
    assert mock_app.state.chamadas["download_ec"] == baixados + 1
    a = anexos_por_id()[PCD_0001_V1]
    assert a.download_status == "baixado" and a.texto_status == "ok"
    assert "revisado" in a.texto_extraido
    assert Path(a.local_path).read_bytes() == novo_pdf
    assert sum(1 for x in anexos_por_id().values() if x.attached_document_id == PCD_0001_V1) == 1


def _inserir_anexo_antigo(local: Path, doc_id: int = 500000000998) -> None:
    with sessao() as s:
        s.add(Anexo(
            attached_document_id=doc_id, agreement_header_id=ID_0001, file_name="antigo.pdf",
            datatype_code="FILE", download_status="baixado", local_path=str(local), categoria="suporte",
            versao_contrato=1, file_length=5,
        ))


@pytest.mark.anyio
async def test_documento_removido_com_arquivo_fora_do_pdf_dir_nao_e_apagado(settings, mock_app, tmp_path):
    await rodar_carga_ec(settings, mock_app)
    fora = tmp_path / "fora_da_pasta" / "antigo.pdf"
    fora.parent.mkdir()
    fora.write_bytes(b"%PDF-1.4 ficticio")
    _inserir_anexo_antigo(fora)

    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0
    assert 500000000998 not in anexos_por_id()
    assert fora.exists(), "arquivo fora de PDF_DIR foi apagado"


@pytest.mark.anyio
async def test_documento_removido_com_link_simbolico_dentro_do_pdf_dir_nao_segue_o_link(settings, mock_app, tmp_path):
    await rodar_carga_ec(settings, mock_app)
    alvo = tmp_path / "alvo_externo.pdf"
    alvo.write_bytes(b"%PDF-1.4 ficticio")
    pdf_dir = Path(settings.pdf_dir_path)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    link = pdf_dir / "link_antigo.pdf"
    os.symlink(alvo, link)
    _inserir_anexo_antigo(link)

    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0
    assert alvo.exists(), "o alvo do link simbólico (fora de PDF_DIR) foi apagado"


@pytest.mark.anyio
async def test_link_simbolico_de_fora_apontando_para_dentro_nao_apaga_o_link(settings, mock_app, tmp_path):
    await rodar_carga_ec(settings, mock_app)
    pdf_dir = Path(settings.pdf_dir_path)
    dentro = pdf_dir / "arquivo_real.pdf"
    dentro.write_bytes(b"%PDF-1.4 ficticio")
    fora_dir = tmp_path / "fora_da_pasta"
    fora_dir.mkdir()
    link_fora = fora_dir / "link.pdf"
    os.symlink(dentro, link_fora)
    _inserir_anexo_antigo(link_fora)

    await rodar_carga_ec(settings, mock_app)
    assert os.path.lexists(link_fora), "o link fora de PDF_DIR foi apagado (local_path não está dentro de PDF_DIR)"


@pytest.mark.anyio
async def test_contrato_com_dois_principais_grava_todos_e_registra_no_log(settings, mock_app):
    linha = _linha_mock(mock_app, "MOCK-EC-0002")
    segundo = _pdf_texto("SEGUNDO PCD MOCK-EC-0002 (FICTÍCIO)", [["CLÁUSULA PRIMEIRA. Objeto fictício."]])
    mock_app.state.arquivos_ec[500000000029] = segundo
    linha["filhos"]["ContractDocuments"].append({
        "AttachedDocumentId": 500000000029, "FileName": "Segundo PCD MOCK-EC-0002.pdf", "DatatypeCode": "FILE",
        "UploadedFileContentType": "application/pdf", "UploadedFileLength": len(segundo),
        "CategoryName": "OKC_DOCUMENTS_PCD", "CreationDate": "2026-01-02T10:00:00+00:00",
        "LastUpdateDate": "2026-01-02T10:00:00+00:00",
    })
    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 1
    do_0002 = [a for a in anexos_por_id().values() if a.agreement_header_id == ID_POR_0002]
    assert sorted(a.attached_document_id for a in do_0002) == sorted([PCD_0002, 500000000029])
    assert all(a.categoria == "principal" and a.download_status == "baixado" for a in do_0002)
    assert "2 documentos principais (todos gravados)" in job.log


ID_POR_0002 = 300100002


@pytest.mark.anyio
async def test_sem_principal_nao_e_erro_e_aparece_no_log(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"somente_com_principal": False})
    assert job.erros == 1 and job.sucesso == 6
    assert "Contrato 300100003 (MOCK-EC-0003): sem documento principal" in job.log


@pytest.mark.anyio
async def test_pcd_file_name_vazio_fica_fora_do_filtro_de_principal(settings, mock_app):
    _linha_mock(mock_app, NUMERO_0001)["item"]["PCDFileName"] = ""
    job = await rodar_carga_ec(settings, mock_app)
    assert job.total == 5 and "MOCK-EC-0001" not in {c for c in contratos_no_banco()}


@pytest.mark.anyio
async def test_pcd_file_name_so_com_espacos_nao_conta_como_preenchido(settings, mock_app):
    _linha_mock(mock_app, NUMERO_0001)["item"]["PCDFileName"] = "   "
    job = await rodar_carga_ec(settings, mock_app)
    assert "MOCK-EC-0001" not in contratos_no_banco(), job.log


@pytest.mark.anyio
async def test_filtro_de_status_pelo_campo_status_sem_maiusculas(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"status": ["ativo (fictício)"]})
    assert job.total == 6 and set(contratos_no_banco()) == {"MOCK-EC-0001", "MOCK-EC-0002", "MOCK-EC-0004",
                                                            "MOCK-EC-0005", "MOCK-EC-0006", "MOCK-EC-0007"}
    zerar_banco()

    job = await rodar_carga_ec(settings, mock_app, {"status": ["vencido (fictício)"], "somente_com_principal": False})
    assert job.total == 1 and set(contratos_no_banco()) == {"MOCK-EC-0003"}


@pytest.mark.anyio
async def test_numero_com_apostrofo_vai_escapado_e_nao_casa(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"numero": "O'BRIEN"})
    assert job.status == "concluido" and job.erros == 0 and job.total == 0
    assert mock_app.state.ultimo_q_ec == "BuyOrSell='B';ContractNumber='O''BRIEN'"


@pytest.mark.anyio
async def test_numero_com_injecao_de_q_nao_ganha_filtro_extra(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"numero": "MOCK-EC-0001';BuyOrSell='S"})
    assert job.status == "concluido" and job.erros == 0
    assert "BuyOrSell=''S" in mock_app.state.ultimo_q_ec
    assert job.total == 0 and contratos_no_banco() == {}


@pytest.mark.anyio
async def test_numero_com_ponto_e_virgula_nao_quebra_o_filtro(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"numero": "MOCK-EC-0001;MOCK-EC-0002"})
    assert job.status == "concluido" and job.total == 0


@pytest.mark.anyio
async def test_numero_filtra_e_pega_a_versao_atual(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"numero": "MOCK-EC-0004"})
    assert job.total == 1 and contratos_no_banco()["MOCK-EC-0004"].revision_number == 2


@pytest.mark.anyio
async def test_segunda_carga_rebaixa_arquivo_que_sumiu_do_disco(settings, mock_app):
    await rodar_carga_ec(settings, mock_app)
    caminho = Path(anexos_por_id()[PCD_0001_V1].local_path)
    caminho.unlink()
    baixados = mock_app.state.chamadas["download_ec"]

    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0
    assert mock_app.state.chamadas["download_ec"] == baixados + 1
    assert caminho.is_file() and anexos_por_id()[PCD_0001_V1].texto_status == "ok"


@pytest.mark.anyio
async def test_cancelamento_no_meio_da_carga_termina_limpo(settings, mock_app, monkeypatch):
    holder: dict[str, int] = {}
    original = OracleClient.baixar_arquivo
    contagem = {"n": 0}

    async def cancela_no_primeiro_download(self, *args, **kwargs):
        contagem["n"] += 1
        if contagem["n"] == 1:
            gerenciador.cancelar_job(holder["id"])
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(OracleClient, "baixar_arquivo", cancela_no_primeiro_download)

    async def executor(prog, params):
        await executar_carga_contratos(prog, params, settings, cliente_para_app(mock_app, settings))

    jid = gerenciador.iniciar_job("carga", {"somente_com_principal": False}, executor)
    holder["id"] = jid
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        job = s.get(Job, jid)
    assert job.status == "cancelado", job.log
    assert "erro inesperado" not in job.log
    assert job.erros == 0


@pytest.mark.anyio
async def test_falha_na_listagem_no_meio_nao_grava_contratos(settings, mock_app, monkeypatch):
    original = OracleClient.listar_contratos_ec

    async def falha_na_segunda_pagina(self, offset=0, limit=100, filtros=None, atualizado_desde=None):
        if offset > 0:
            raise OracleErro("falha simulada na listagem")
        return await original(self, offset=offset, limit=limit, filtros=filtros, atualizado_desde=atualizado_desde)

    monkeypatch.setattr(OracleClient, "listar_contratos_ec", falha_na_segunda_pagina)
    job = await rodar_carga_ec(settings.model_copy(update={"oracle_tamanho_pagina": 2}), mock_app,
                               {"somente_com_principal": False})
    assert job.status == "erro"
    assert contratos_no_banco() == {}


@pytest.mark.anyio
async def test_log_nao_vaza_valores_de_linha_invalida_nem_nomes(settings, mock_app, monkeypatch):
    linha_ruim = {
        "ContractNumber": "NUM-SEGREDO-42", "Id": 300100777, "MajorVersion": "VERSAO-SEGREDO",
        "Supplier": "FORNECEDOR SEGREDO LTDA", "PCDFileName": "ARQUIVO-SEGREDO.pdf", "StsCode": "ACTIVE",
        "OrgName": "BU Fictícia Sul",
    }
    linha_valor_ruim = {
        "ContractNumber": "NUM-SEGREDO-43", "Id": 300100778, "MajorVersion": 1, "AgreedAmount": "VALOR-SEGREDO",
        "Supplier": "FORNECEDOR SEGREDO DOIS", "PCDFileName": "ARQUIVO-SEGREDO-2.pdf", "StsCode": "ACTIVE",
        "OrgName": "BU Fictícia Sul",
    }
    original = OracleClient.listar_contratos_ec

    async def com_linhas_ruins(self, offset=0, limit=100, filtros=None, atualizado_desde=None):
        pagina = await original(self, offset=offset, limit=limit, filtros=filtros, atualizado_desde=atualizado_desde)
        if offset == 0:
            pagina = {**pagina, "items": [*pagina["items"], linha_ruim, linha_valor_ruim]}
        return pagina

    monkeypatch.setattr(OracleClient, "listar_contratos_ec", com_linhas_ruins)
    job = await rodar_carga_ec(settings, mock_app, {"somente_com_principal": False})
    assert job.status == "concluido"
    assert "2 linhas ignoradas" in job.log
    for trecho in ("SEGREDO", "FORNECEDOR", "ARQUIVO", "VALOR", "VERSAO"):
        assert trecho not in job.log, f"log vazou {trecho}"
    assert "NUM-SEGREDO" not in job.log


@pytest.mark.anyio
async def test_log_nao_vaza_nome_de_documento_sem_id(settings, mock_app):
    linha = _linha_mock(mock_app, "MOCK-EC-0003")
    linha["filhos"]["SupportingDocuments"] = [{
        "FileName": "DOC-SEGREDO-NOME.pdf", "DatatypeCode": "FILE", "CategoryName": "OKC_DOCUMENTS_SUPPORTING_DOC",
        "UploadedFileContentType": "application/pdf", "UploadedFileLength": 10,
    }]
    job = await rodar_carga_ec(settings, mock_app, {"somente_com_principal": False})
    assert job.erros == 1
    assert "documento ignorado" in job.log
    assert "DOC-SEGREDO" not in job.log


@pytest.mark.anyio
async def test_log_nao_leva_texto_de_documento_nem_do_pdf(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app)
    for trecho in ("IPCA", "REAJUSTE", "CLÁUSULA", "FICTÍCIO"):
        assert trecho not in job.log


@pytest.mark.anyio
async def test_parametros_aceitam_numero_com_espacos_e_rejeitam_tamanho(settings):
    from pydantic import ValidationError

    from app.jobs.carga import ParametrosCarga

    assert ParametrosCarga(numero=None).numero is None
    assert ParametrosCarga(numero=" \t ").numero is None
    assert len(ParametrosCarga(numero=" " + "9" * 100 + " ").numero) == 100
    with pytest.raises(ValidationError):
        ParametrosCarga(numero=123)
    with pytest.raises(ValidationError):
        ParametrosCarga(limite_contratos=0)


@pytest.mark.anyio
async def test_mesmo_id_e_mesmo_tamanho_com_data_nova_rebaixa(settings, mock_app):
    await rodar_carga_ec(settings, mock_app)
    linha = _linha_mock(mock_app, NUMERO_0001)
    doc = next(d for d in linha["filhos"]["ContractDocuments"] if d["AttachedDocumentId"] == PCD_0001_V1)
    antigo = mock_app.state.arquivos_ec[PCD_0001_V1]
    novo = _pdf_texto("CONTRATO MOCK-EC-0001 (FICTÍCIO, TROCADO)", [[
        "CLÁUSULA QUINTA - DO REAJUSTE. Reajuste pela variação do IPCA trocado."
    ]])
    if len(novo) != len(antigo):
        novo = novo + b"\n" * (len(antigo) - len(novo)) if len(novo) < len(antigo) else novo[: len(antigo)]
    mock_app.state.arquivos_ec[PCD_0001_V1] = novo
    doc["LastUpdateDate"] = "2026-04-01T00:00:00+00:00"
    baixados = mock_app.state.chamadas["download_ec"]

    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0
    assert mock_app.state.chamadas["download_ec"] == baixados + 1, "não rebaixou o PCD com data nova"
    assert Path(anexos_por_id()[PCD_0001_V1].local_path).read_bytes() == novo


from app.jobs import carga_contratos as _carga_contratos  # noqa: E402
from app.jobs.carga import _upsert_anexo  # noqa: E402


def _alterar_pcd_0001(mock_app, conteudo: bytes, nome: str | None = None,
                      data: str = "2026-05-01T00:00:00+00:00") -> None:
    linha = _linha_mock(mock_app, NUMERO_0001)
    doc = next(d for d in linha["filhos"]["ContractDocuments"] if d["AttachedDocumentId"] == PCD_0001_V1)
    mock_app.state.arquivos_ec[PCD_0001_V1] = conteudo
    doc["UploadedFileLength"] = len(conteudo)
    doc["LastUpdateDate"] = data
    if nome is not None:
        doc["FileName"] = nome


def _texto_r2(marca: str) -> bytes:
    return _pdf_texto(f"CONTRATO MOCK-EC-0001 (FICTÍCIO, {marca})", [[
        f"CLÁUSULA QUINTA - DO REAJUSTE. Reajuste pelo IPCA, versão {marca}."
    ]])


@pytest.mark.anyio
async def test_local_path_fora_com_arquivo_alterado_nao_apaga_fora_e_rebaixa_dentro(settings, mock_app, tmp_path):
    await rodar_carga_ec(settings, mock_app)
    fora = tmp_path / "copia_externa.pdf"
    fora.write_bytes(b"%PDF-1.4 externo, nao e nosso")
    with sessao() as s:
        s.get(Anexo, PCD_0001_V1).local_path = str(fora)
    _alterar_pcd_0001(mock_app, _texto_r2("R2A"))

    baixados = mock_app.state.chamadas["download_ec"]
    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0, job.log
    assert fora.read_bytes() == b"%PDF-1.4 externo, nao e nosso", "arquivo fora de PDF_DIR foi alterado"
    assert mock_app.state.chamadas["download_ec"] == baixados + 1
    a = anexos_por_id()[PCD_0001_V1]
    assert Path(a.local_path).is_relative_to(Path(settings.pdf_dir_path).resolve())
    assert a.download_status == "baixado" and a.texto_status == "ok" and "R2A" in a.texto_extraido


@pytest.mark.anyio
async def test_arquivo_renomeado_com_acento_apaga_o_antigo_e_baixa_o_novo(settings, mock_app):
    await rodar_carga_ec(settings, mock_app)
    antigo = Path(anexos_por_id()[PCD_0001_V1].local_path)
    assert antigo.is_file()
    _alterar_pcd_0001(mock_app, _texto_r2("R2N"), nome="Contrato Ação Ç (revisado).pdf")

    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0, job.log
    assert not antigo.exists(), "o arquivo com o nome antigo ficou no disco"
    a = anexos_por_id()[PCD_0001_V1]
    assert "Ação" in Path(a.local_path).name and Path(a.local_path).is_file()
    assert a.texto_status == "ok" and "R2N" in a.texto_extraido


@pytest.mark.anyio
async def test_oserror_ao_trocar_arquivo_deixa_so_o_contrato_com_erro_e_a_proxima_carga_corrige(
    settings, mock_app, monkeypatch,
):
    await rodar_carga_ec(settings, mock_app)
    antigo = Path(anexos_por_id()[PCD_0001_V1].local_path)
    _alterar_pcd_0001(mock_app, _texto_r2("R2E"))

    original = _carga_contratos.apagar_arquivo_da_pasta

    def negado(caminho, pdf_dir):
        if Path(caminho) == antigo:
            raise PermissionError(13, "Permissão negada (teste)", caminho)
        return original(caminho, pdf_dir)

    monkeypatch.setattr(_carga_contratos, "apagar_arquivo_da_pasta", negado)
    job = await rodar_carga_ec(settings, mock_app)
    assert job.status == "concluido", job.log
    assert job.erros == 1 and job.sucesso == 5
    assert "Contrato 300100001: erro inesperado (PermissionError)" in job.log
    assert str(antigo) not in job.log and str(antigo.parent) not in job.log
    a = anexos_por_id()[PCD_0001_V1]
    assert a.local_path == str(antigo) and a.texto_status == "ok" and "R2E" not in (a.texto_extraido or "")
    assert antigo.is_file()
    assert set(contratos_no_banco()) >= {"MOCK-EC-0002", "MOCK-EC-0004", "MOCK-EC-0005"}

    monkeypatch.setattr(_carga_contratos, "apagar_arquivo_da_pasta", original)
    job2 = await rodar_carga_ec(settings, mock_app)
    assert job2.erros == 0, job2.log
    a2 = anexos_por_id()[PCD_0001_V1]
    assert a2.texto_status == "ok" and "R2E" in a2.texto_extraido


@pytest.mark.anyio
async def test_oserror_ao_apagar_documento_removido_nao_derruba_e_deixa_registro_no_log(
    settings, mock_app, monkeypatch,
):
    await rodar_carga_ec(settings, mock_app)
    pdf_dir = Path(settings.pdf_dir_path)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    sobra = pdf_dir / "998_sobra_removida.pdf"
    sobra.write_bytes(b"%PDF-1.4 ficticio")
    _inserir_anexo_antigo(sobra)

    original = _carga_contratos.apagar_arquivo_da_pasta

    def negado(caminho, pdf_dir_):
        if Path(caminho) == sobra:
            raise PermissionError(13, "Permissão negada (teste)", caminho)
        return original(caminho, pdf_dir_)

    monkeypatch.setattr(_carga_contratos, "apagar_arquivo_da_pasta", negado)
    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0, job.log
    assert 500000000998 not in anexos_por_id()
    assert "não pôde ser apagado (PermissionError)" in job.log
    assert str(sobra) not in job.log


@pytest.mark.anyio
async def test_carga_de_acordos_nunca_chama_o_apagar(settings, tmp_path, monkeypatch):
    def proibido(*args, **kwargs):
        raise AssertionError("apagar_arquivo_da_pasta chamado na carga de acordos")

    monkeypatch.setattr(_carga_contratos, "apagar_arquivo_da_pasta", proibido)
    arquivo = tmp_path / "acordo_r2.pdf"
    arquivo.write_bytes(b"x")
    doc_id = 500000000778
    with sessao() as s:
        s.add(Contrato(agreement_header_id=ID_0001, agreement_number="ACORDO-R2", origem=None))
        s.add(Anexo(
            attached_document_id=doc_id, agreement_header_id=ID_0001, file_name="acordo_r2.pdf", datatype_code="FILE",
            download_status="baixado", local_path=str(arquivo), file_length=1, texto_status="ok",
        ))
    _upsert_anexo({"attached_document_id": doc_id, "agreement_header_id": ID_0001, "datatype_code": "FILE",
                   "file_length": 2, "oracle_last_update": "2026-06-01T00:00:00+00:00"})
    with sessao() as s:
        a = s.get(Anexo, doc_id)
        assert a.download_status == "pendente" and a.texto_status is None
        assert a.local_path == str(arquivo)
    assert arquivo.read_bytes() == b"x"


def test_apagar_nao_sai_da_pasta_com_dotdot(settings, tmp_path):
    pdf_dir = Path(settings.pdf_dir_path)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    fora = tmp_path / "fora_dotdot.pdf"
    fora.write_bytes(b"x")
    assert _carga_contratos.apagar_arquivo_da_pasta(str(pdf_dir / ".." / "fora_dotdot.pdf"), pdf_dir) is False
    assert _carga_contratos.apagar_arquivo_da_pasta("../fora_dotdot.pdf", pdf_dir) is False
    assert fora.exists()


@pytest.mark.anyio
@pytest.mark.xfail(strict=True, reason="A troca depende de local_path ser o destino; com caminho relativo (só por edição manual do banco) o texto antigo é reaproveitado")
async def test_local_path_relativo_com_arquivo_alterado_do_mesmo_tamanho_nao_reaproveita_texto_antigo(
    settings, mock_app, tmp_path, monkeypatch,
):
    await rodar_carga_ec(settings, mock_app)
    atual = Path(anexos_por_id()[PCD_0001_V1].local_path)
    antigo_bytes = atual.read_bytes()
    novo = _texto_r2("R2R")
    if len(novo) < len(antigo_bytes):
        novo = novo + b"\n" * (len(antigo_bytes) - len(novo))
    else:
        novo = novo[: len(antigo_bytes)]
    monkeypatch.chdir(tmp_path)
    with sessao() as s:
        s.get(Anexo, PCD_0001_V1).local_path = os.path.relpath(atual, tmp_path)
    _alterar_pcd_0001(mock_app, novo)

    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 0, job.log
    a = anexos_por_id()[PCD_0001_V1]
    assert atual.read_bytes() == novo, "o arquivo com o caminho relativo não foi trocado (texto antigo reaproveitado)"
    assert a.texto_status == "ok" and "R2R" in a.texto_extraido


@pytest.mark.anyio
async def test_c7_429_e_503_de_fato_disparam_a_repeticao(settings, monkeypatch):
    esperas: list[float] = []

    async def conta_espera(self, segundos):
        esperas.append(segundos)

    monkeypatch.setattr(OracleClient, "_esperar", conta_espera)
    app = criar_app(atraso=0.0, simular_falhas=True)
    job = await rodar_carga_ec(settings, app, {"somente_com_principal": False})
    assert job.status == "concluido" and job.erros == 1 and job.sucesso == 6, job.log
    assert "Oracle: HTTP 429" in job.log, "o 429 simulado não foi visto pelo cliente"
    assert len(esperas) >= 2, f"esperas registradas: {len(esperas)}"
