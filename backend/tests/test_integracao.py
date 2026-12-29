from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import re
import sqlite3
import stat
import tempfile
from email.message import EmailMessage
from pathlib import Path

import pytest
from sqlalchemy import select

import app.db as banco_db
import app.reextrair as modulo_reextrair
from app.config import Settings
from app.db import init_db, sessao
from app.dados import criar_trava
from app.jobs import carga as modulo_carga
from app.jobs import gerenciador
from app.jobs import leitura_anexo as modulo_leitura
from app.jobs.analise import dados_para_analise
from app.jobs.carga import Extracao, _baixar_se_preciso, _extrair_se_preciso, _upsert_anexo, executar_carga
from app.jobs.leitura_anexo import LeituraAnexo, calcular_hash, ler_anexo, registrar_leitura
from app.leitura import despachante as modulo_despachante
from app.leitura import pdf as modulo_pdf
from app.leitura.conversor import TIPOS_LEGADOS
from app.leitura.despachante import LEITURA_VERSAO, ler_documento
from app.leitura.local import LEITORES_LOCAIS
from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import ConfigLeituraPdf
from app.models import Anexo, Contrato, PaginaAnexo
from app.pdf_text import ResultadoTexto, resultado_de_leitura
from app.reextrair import main as reextrair_main
from app.reextrair import reextrair
from tests import office_sinteticos as off
from tests import pdfs_sinteticos as sint
from tests.conftest import cliente_para_app

pytestmark = pytest.mark.anyio

FIXTURE_TYPE3 = Path(__file__).parent / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"
DATA = "Tue, 01 Dec 2026 10:00:00 +0000"
OCR_LIGADO = ConfigLeituraPdf(ocr=ConfigOCR(ativo=True))
SEM_OCR = ConfigLeituraPdf()


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _contrato(agreement_id: int = 1) -> None:
    with sessao() as s:
        if s.get(Contrato, agreement_id) is None:
            s.add(Contrato(agreement_header_id=agreement_id, agreement_number=f"FIC-{agreement_id}",
                           has_attachments=True))


def _anexo(doc_id: int, arquivo: Path | None, nome: str = "doc.pdf", contrato: int = 1, **campos) -> None:
    _contrato(contrato)
    base = {
        "download_status": "baixado" if arquivo else "pendente",
        "file_length": arquivo.stat().st_size if arquivo else None,
        "local_path": str(arquivo) if arquivo else None,
    }
    base.update(campos)
    with sessao() as s:
        s.add(Anexo(attached_document_id=doc_id, agreement_header_id=contrato, file_name=nome,
                    datatype_code="FILE", **base))


def _linha(doc_id: int) -> Anexo:
    with sessao() as s:
        return s.get(Anexo, doc_id)


def _paginas(doc_id: int) -> list[PaginaAnexo]:
    with sessao() as s:
        return list(s.scalars(select(PaginaAnexo).where(PaginaAnexo.attached_document_id == doc_id)
                              .order_by(PaginaAnexo.numero)))


class Prog:
    def __init__(self):
        self.linhas: list[str] = []
        self.cancelado = False

    def log(self, mensagem: str) -> None:
        self.linhas.append(mensagem)


def _eml(texto_corpo: str, com_pdf: bool = True) -> bytes:
    msg = EmailMessage()
    msg["From"] = "remetente@exemplo.com"
    msg["To"] = "destino@exemplo.com"
    msg["Subject"] = "Contrato fictício"
    msg["Date"] = DATA
    msg["MIME-Version"] = "1.0"
    msg.set_content(texto_corpo)
    if com_pdf:
        msg.add_attachment(sint.pdf_texto(1), maintype="application", subtype="pdf", filename="anexo.pdf")
    return msg.as_bytes()


def _xlsx(texto: str) -> bytes:
    import openpyxl

    planilha = openpyxl.Workbook()
    planilha.active["A1"] = texto
    saida = io.BytesIO()
    planilha.save(saida)
    return saida.getvalue()


@pytest.fixture
def banco(tmp_path):
    init_db(tmp_path / "leitura.db")
    return tmp_path


@pytest.fixture
def leitura_local(monkeypatch):
    contagem = {"ocr": 0}

    def ler_no_processo(caminho, config, tipo="pdf", timeout=None):
        assert tipo not in TIPOS_LEGADOS, "legados não entram nestes testes"
        return LEITORES_LOCAIS[tipo](Path(caminho), config)

    def ocr_falso(png, config):
        contagem["ocr"] += 1
        return ResultadoOCR(texto="TEXTO LIDO", confianca_media=90.0, palavras=3,
                            palavras_baixa_confianca=0, estrategia="falso")

    monkeypatch.setattr(modulo_despachante, "ler_isolado", ler_no_processo)
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso)
    return contagem


def _contador_de_leituras(monkeypatch) -> list[str]:
    chamadas: list[str] = []

    def contar(caminho, nome, content_type, config):
        chamadas.append(nome)
        return ler_documento(caminho, nome, content_type, config)

    monkeypatch.setattr(modulo_leitura, "ler_documento", contar)
    return chamadas


def test_despachante_por_tipo_real(tmp_path):
    doc = ler_documento(_gravar(tmp_path, "foto.png", sint.pdf_texto(1)), "foto.png", "image/png", SEM_OCR)
    assert doc.tipo_real == "pdf" and doc.status == "ok"
    divergencias = doc.metadados["divergencias"]
    assert any("extensão '.png' indica png, mas o conteúdo é pdf" in d for d in divergencias)
    assert any("content-type 'image/png' indica png, mas o conteúdo é pdf" in d for d in divergencias)

    eml = ler_documento(_gravar(tmp_path, "mensagem.eml", _eml("Corpo fictício do e-mail.")), "mensagem.eml",
                        "message/rfc822", SEM_OCR)
    assert eml.tipo_real == "eml" and eml.status == "ok"

    docx = ler_documento(_gravar(tmp_path, "proposta.docx", off.docx_bytes(off.par("Texto fictício do Word."))),
                         "proposta.docx", None, SEM_OCR)
    assert docx.tipo_real == "docx" and docx.status == "ok"

    txt = ler_documento(_gravar(tmp_path, "nota.txt", "Texto simples fictício.\n".encode("utf-8")), "nota.txt", "text/plain", SEM_OCR)
    assert txt.tipo_real == "texto" and txt.status == "ok"
    assert "divergencias" not in txt.metadados

    vazio = ler_documento(_gravar(tmp_path, "vazio.pdf", b""), "vazio.pdf", "application/pdf", SEM_OCR)
    assert vazio.tipo_real == "vazio" and vazio.status == "nao_lido" and vazio.motivo == "arquivo_vazio"
    assert "divergencias" not in vazio.metadados

    desconhecido = ler_documento(_gravar(tmp_path, "estranho.pdf", b"\x00\x01\x02" * 50), "estranho.pdf", None, SEM_OCR)
    assert desconhecido.tipo_real == "desconhecido" and desconhecido.status == "nao_lido"
    assert desconhecido.motivo == "formato_nao_suportado (desconhecido)"
    assert any("extensão '.pdf' indica pdf" in d for d in desconhecido.metadados["divergencias"])

    ausente = ler_documento(tmp_path / "nao_existe.pdf", "nao_existe.pdf", None, SEM_OCR)
    assert ausente.tipo_real == "desconhecido" and ausente.status == "nao_lido"
    assert ausente.motivo.startswith("arquivo_inacessivel (")


def test_resultado_de_leitura_mapeamento():
    from app.leitura.pdf import MOTIVO_PROTEGIDO, MOTIVO_SEM_PAGINAS

    pagina = PaginaLida(numero=1, origem="office", texto="Cláusula fictícia.")
    ok = resultado_de_leitura(DocumentoLido(tipo_real="docx", status="ok", paginas=[pagina]))
    assert ok.status == "ok" and ok.paginas == 1
    assert "--- Página 1 (documento Office) ---" in ok.texto and "Cláusula fictícia." in ok.texto

    pdf_ok = resultado_de_leitura(DocumentoLido(tipo_real="pdf", status="ok", paginas=[pagina],
                                                metadados={"paginas_total": 5}))
    assert pdf_ok.paginas == 5

    parcial = resultado_de_leitura(DocumentoLido(
        tipo_real="pdf", status="parcial", paginas=[pagina], motivo="1 de 2 páginas não lidas (ocr_desligado: 1)",
        metadados={"paginas_total": 2}))
    assert parcial.status == "parcial" and parcial.paginas == 2

    protegido = resultado_de_leitura(DocumentoLido(tipo_real="pdf", status="nao_lido", motivo=MOTIVO_PROTEGIDO))
    assert protegido.status == "erro" and protegido.erro == "PDF protegido por senha."

    sem_paginas = resultado_de_leitura(DocumentoLido(tipo_real="pdf", status="nao_lido", motivo=MOTIVO_SEM_PAGINAS))
    assert sem_paginas.status == "vazio_precisa_ocr" and sem_paginas.paginas == 0

    escaneado = resultado_de_leitura(DocumentoLido(
        tipo_real="pdf", status="nao_lido", motivo="2 de 2 páginas não lidas (ocr_desligado: 2)",
        metadados={"paginas_total": 2, "paginas_nao_lidas": [
            {"numero": 1, "codigo": "ocr_desligado", "motivos_decisao": []},
            {"numero": 2, "codigo": "ocr_desligado", "motivos_decisao": []}]}))
    assert escaneado.status == "vazio_precisa_ocr"

    for codigo in ("ocr_desligado", "ocr_indisponivel", "limite_ocr", "tempo_esgotado"):
        imagem = resultado_de_leitura(DocumentoLido(
            tipo_real="png", status="nao_lido", motivo=f"1 de 1 páginas não lidas ({codigo}: 1)",
            metadados={"paginas_nao_lidas": [{"numero": 1, "codigo": codigo, "motivos_decisao": []}]}))
        assert imagem.status == "imagem_precisa_ocr", codigo

    imagem_erro = resultado_de_leitura(DocumentoLido(
        tipo_real="png", status="nao_lido", motivo="1 de 1 páginas não lidas (erro_na_pagina: 1)",
        metadados={"paginas_nao_lidas": [{"numero": 1, "codigo": "erro_na_pagina", "motivos_decisao": []}]}))
    assert imagem_erro.status == "erro"

    formato = resultado_de_leitura(DocumentoLido(tipo_real="docx", status="nao_lido",
                                                 motivo="formato_nao_suportado (docx)"))
    assert formato.status == "nao_suportado"

    conversor = resultado_de_leitura(DocumentoLido(
        tipo_real="doc", status="nao_lido", motivo="conversor_indisponivel (instale o LibreOffice)"))
    assert conversor.status == "nao_suportado"

    vazio = resultado_de_leitura(DocumentoLido(tipo_real="vazio", status="nao_lido", motivo="arquivo_vazio"))
    assert vazio.status == "vazio_precisa_ocr" and vazio.paginas == 0

    inacessivel = resultado_de_leitura(DocumentoLido(
        tipo_real="desconhecido", status="nao_lido", motivo="arquivo_inacessivel (FileNotFoundError)"))
    assert inacessivel.status == "erro" and inacessivel.erro == "arquivo_inacessivel (FileNotFoundError)"


async def test_ler_anexo_grava_paginas_e_colunas(banco):
    arq = _gravar(banco, "contrato.pdf", sint.pdf_texto(2))
    _anexo(1, arq, "contrato.pdf", content_type="application/pdf")

    leitura = ler_anexo(1, SEM_OCR)

    assert leitura.resultado.status == "ok" and leitura.duplicado_de is None
    paginas = _paginas(1)
    assert [p.numero for p in paginas] == [1, 2]
    assert {p.origem for p in paginas} == {"nativo"}
    assert all(p.caracteres == len(p.texto) and p.confianca_ocr is None for p in paginas)
    anexo = _linha(1)
    assert anexo.texto_status == "ok" and anexo.paginas == 2
    assert anexo.leitura_origem == "nativo" and anexo.paginas_ocr == 0
    assert anexo.leitura_versao == LEITURA_VERSAO == 2
    assert anexo.tipo_real == "pdf" and anexo.duplicado_de is None
    assert "--- Página 1 (texto nativo) ---" in anexo.texto_extraido
    assert anexo.hash_sha256 == calcular_hash(arq)


async def test_ler_anexo_substitui_paginas_antigas(banco):
    arq = _gravar(banco, "contrato.pdf", sint.pdf_texto(2))
    _anexo(1, arq, "contrato.pdf")
    ler_anexo(1, SEM_OCR)
    ler_anexo(1, SEM_OCR)

    paginas = _paginas(1)
    assert [p.numero for p in paginas] == [1, 2]
    assert _linha(1).texto_status == "ok"


async def test_ler_anexo_sem_arquivo_local(banco):
    _anexo(1, None, "sumiu.pdf", download_status="baixado", local_path=str(banco / "nao_existe.pdf"))

    leitura = ler_anexo(1, SEM_OCR)

    assert leitura.doc is None and leitura.resultado.status == "erro"
    assert leitura.resultado.erro == "arquivo local não encontrado"
    assert _paginas(1) == []
    anexo = _linha(1)
    assert anexo.texto_status == "erro" and anexo.leitura_versao is None


async def test_ler_anexo_gravar_false_nao_grava(banco):
    arq = _gravar(banco, "contrato.pdf", sint.pdf_texto(1))
    _anexo(1, arq, "contrato.pdf")

    leitura = ler_anexo(1, SEM_OCR, gravar=False)

    assert leitura.resultado.status == "ok"
    anexo = _linha(1)
    assert anexo.texto_status is None and anexo.hash_sha256 is None and anexo.leitura_versao is None
    assert _paginas(1) == []


def _cliente_com_arquivos_extras(app, settings, arquivos_por_url: dict[str, bytes], nomes: dict[int, tuple[str, str]]):
    cliente = cliente_para_app(app, settings)
    listar_original = cliente.listar_anexos
    baixar_original = cliente.baixar_arquivo

    async def listar(agreement_id):
        anexos = await listar_original(agreement_id)
        if agreement_id != 300000000003:
            return anexos
        base = next(a for a in anexos if a["datatype_code"] == "FILE")
        extras = []
        for doc_id, (nome, url) in nomes.items():
            extras.append({**base, "attached_document_id": doc_id, "file_name": nome, "file_contents_url": url,
                           "file_length": len(arquivos_por_url[url]), "category": "Contrato"})
        return anexos + extras

    async def baixar(url, destino, tamanho_esperado=None):
        if url in arquivos_por_url:
            destino.write_bytes(arquivos_por_url[url])
            return len(arquivos_por_url[url])
        return await baixar_original(url, destino, tamanho_esperado)

    cliente.listar_anexos = listar
    cliente.baixar_arquivo = baixar
    return cliente


async def test_carga_mock_grava_tudo_por_tipo(settings, mock_app, leitura_local):
    ocr_settings = settings.model_copy(update={"ocr_ativo": True})
    arquivos = {
        "https://oracle.test/tipo/png": sint.png_texto(),
        "https://oracle.test/tipo/eml": _eml("Corpo fictício do e-mail, sem anexo."),
        "https://oracle.test/tipo/docx": off.docx_bytes(off.par("Texto fictício do Word.")),
        "https://oracle.test/tipo/xlsx": _xlsx("Planilha fictícia"),
        "https://oracle.test/tipo/type3": FIXTURE_TYPE3.read_bytes(),
    }
    nomes = {
        900000000001: ("Logo.png", "https://oracle.test/tipo/png"),
        900000000002: ("Mensagem.eml", "https://oracle.test/tipo/eml"),
        900000000003: ("Proposta.docx", "https://oracle.test/tipo/docx"),
        900000000004: ("Planilha.xlsx", "https://oracle.test/tipo/xlsx"),
        900000000005: ("Type3.pdf", "https://oracle.test/tipo/type3"),
    }
    cliente = _cliente_com_arquivos_extras(mock_app, ocr_settings, arquivos, nomes)

    async def executor(prog, params):
        await executar_carga(prog, params, ocr_settings, cliente)

    job_id = gerenciador.iniciar_job("carga", {}, executor)
    await gerenciador.aguardar_job(job_id)

    texto = _linha(400000000011)
    assert texto.texto_status == "ok" and texto.leitura_origem == "nativo"
    assert {p.origem for p in _paginas(400000000011)} == {"nativo"}

    escaneado = _linha(400000000021)
    assert escaneado.texto_status == "ok" and escaneado.leitura_origem == "ocr"
    assert escaneado.paginas == 2 and escaneado.paginas_ocr == 2
    assert escaneado.confianca_ocr_media == 90.0
    assert {p.origem for p in _paginas(400000000021)} == {"ocr"}
    assert all(p.confianca_ocr == 90.0 for p in _paginas(400000000021))

    for doc_id in (900000000005, 900000000001):
        anexo = _linha(doc_id)
        assert anexo.texto_status == "ok", doc_id
        assert anexo.leitura_origem == "ocr" and anexo.confianca_ocr_media == 90.0
        assert {p.origem for p in _paginas(doc_id)} == {"ocr"}

    eml = _linha(900000000002)
    assert eml.texto_status == "ok" and eml.tipo_real == "eml"
    origens_eml = {p.origem for p in _paginas(900000000002)}
    assert "email" in origens_eml
    assert any(p.subdocumento == "anexo.pdf" for p in _paginas(900000000002))

    docx = _linha(900000000003)
    assert docx.texto_status == "ok" and docx.leitura_origem == "office" and docx.tipo_real == "docx"
    assert {p.origem for p in _paginas(900000000003)} == {"office"}

    xlsx = _linha(900000000004)
    assert xlsx.texto_status == "ok" and xlsx.leitura_origem == "office" and xlsx.tipo_real == "xlsx"
    assert {p.origem for p in _paginas(900000000004)} == {"office"}

    assert leitura_local["ocr"] >= 3
    assert "Texto fictício do Word." in _linha(900000000003).texto_extraido


async def test_duplicado_ocr_uma_vez(banco, leitura_local, monkeypatch):
    dados = sint.pdf_escaneado(1)
    _anexo(1, _gravar(banco, "a.pdf", dados), "a.pdf")
    _anexo(2, _gravar(banco, "b.pdf", dados), "b.pdf")
    chamadas = _contador_de_leituras(monkeypatch)

    primeira = ler_anexo(1, OCR_LIGADO)
    segunda = ler_anexo(2, OCR_LIGADO)

    assert chamadas == ["a.pdf"], "o segundo anexo não pode ser lido de novo"
    assert leitura_local["ocr"] == 1
    assert primeira.duplicado_de is None and segunda.duplicado_de == 1
    assert segunda.doc is None
    anexo = _linha(2)
    assert anexo.duplicado_de == 1 and anexo.texto_status == "ok" and anexo.leitura_origem == "ocr"
    copia = [(p.numero, p.origem, p.texto, p.confianca_ocr) for p in _paginas(2)]
    original = [(p.numero, p.origem, p.texto, p.confianca_ocr) for p in _paginas(1)]
    assert copia == original and copia


async def test_duplicado_de_duplicado_aponta_original(banco, monkeypatch):
    dados = sint.pdf_texto(1)
    for doc_id in (1, 2, 3):
        _anexo(doc_id, _gravar(banco, f"{doc_id}.pdf", dados), f"{doc_id}.pdf")
    chamadas = _contador_de_leituras(monkeypatch)

    for doc_id in (1, 2, 3):
        ler_anexo(doc_id, SEM_OCR)

    assert chamadas == ["1.pdf"]
    assert _linha(2).duplicado_de == 1
    assert _linha(3).duplicado_de == 1


async def test_versao_antiga_relida_na_carga(banco, monkeypatch):
    _anexo(1, _gravar(banco, "antigo.pdf", sint.pdf_texto(1)), "antigo.pdf", texto_status="ok", leitura_versao=None)
    _anexo(2, _gravar(banco, "novo.pdf", sint.pdf_texto(1)), "novo.pdf", texto_status="ok",
           leitura_versao=LEITURA_VERSAO)
    chamadas = _contador_de_leituras(monkeypatch)
    prog = Prog()

    assert await _extrair_se_preciso(prog, 1, 1)
    assert chamadas == ["antigo.pdf"]
    assert _linha(1).leitura_versao == LEITURA_VERSAO and _paginas(1)

    assert await _extrair_se_preciso(prog, 1, 1)
    assert await _extrair_se_preciso(prog, 2, 1)
    assert chamadas == ["antigo.pdf"]


async def test_arquivo_mudou_zera_leitura(banco):
    arq = _gravar(banco, "mudou.pdf", sint.pdf_texto(2))
    _anexo(1, arq, "mudou.pdf", texto_status="ok", leitura_versao=LEITURA_VERSAO, paginas=2,
           download_status="baixado", file_length=10, oracle_last_update="2026-01-01")
    ler_anexo(1, SEM_OCR)
    assert _linha(1).hash_sha256 and len(_paginas(1)) == 2

    _upsert_anexo({"attached_document_id": 1, "agreement_header_id": 1, "datatype_code": "FILE",
                   "file_length": 999, "oracle_last_update": "2026-02-01", "file_name": "mudou.pdf"})

    anexo = _linha(1)
    assert anexo.download_status == "pendente"
    assert anexo.hash_sha256 is None and anexo.leitura_versao is None
    assert anexo.texto_status is None and anexo.texto_extraido is None and anexo.paginas is None
    assert anexo.tipo_real is None and anexo.leitura_origem is None
    assert _paginas(1) == []


@pytest.mark.anyio
async def test_hash_no_download(banco, tmp_path):
    conteudo = sint.pdf_texto(1)

    class ClienteFalso:
        async def baixar_arquivo(self, url, destino, tamanho_esperado=None):
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(conteudo)
            return len(conteudo)

    _anexo(1, None, "baixado.pdf", download_status="pendente", file_length=len(conteudo),
           file_contents_url="https://oracle.test/arquivo/1")
    with sessao() as s:
        anexo = s.get(Anexo, 1)
    prog = Prog()

    resultado = await _baixar_se_preciso(ClienteFalso(), prog, anexo, tmp_path / "pdfs", asyncio.Semaphore(1))

    assert resultado == "baixado"
    esperado = hashlib.sha256(conteudo).hexdigest()
    assert _linha(1).hash_sha256 == esperado


def test_log_sem_texto(tmp_path):
    segredo = "SEGREDO FICTÍCIO DO CONTRATO"
    pagina_ocr = PaginaLida(numero=1, origem="ocr", texto=segredo, confianca_ocr=91.4)
    doc_ok = DocumentoLido(tipo_real="pdf", status="ok", paginas=[pagina_ocr], metadados={"paginas_total": 1})
    doc_parcial = DocumentoLido(
        tipo_real="pdf", status="parcial", paginas=[pagina_ocr], motivo="1 de 2 páginas não lidas (ocr_desligado: 1)",
        metadados={"paginas_total": 2})
    doc_nao_lido = DocumentoLido(tipo_real="png", status="nao_lido", motivo="1 de 1 páginas não lidas (ocr_desligado: 1)",
                                 metadados={"paginas_nao_lidas": [{"numero": 1, "codigo": "ocr_desligado",
                                                                    "motivos_decisao": []}]})
    casos = [
        (LeituraAnexo(doc_ok, resultado_de_leitura(doc_ok), None), None),
        (LeituraAnexo(doc_parcial, resultado_de_leitura(doc_parcial), None), None),
        (LeituraAnexo(doc_nao_lido, resultado_de_leitura(doc_nao_lido), None), "image/png"),
        (LeituraAnexo(None, ResultadoTexto(segredo, 1, "ok"), 7), None),
        (LeituraAnexo(None, ResultadoTexto("", None, "erro", "arquivo local não encontrado"), None), None),
    ]
    linhas: list[str] = []
    resultados = [registrar_leitura(linhas.append, "anexo 1 (contrato 1)", leitura, ct) for leitura, ct in casos]

    assert resultados == [True, True, True, True, False]
    assert any(": lido (OCR, 1 página, confiança 91%)" in l for l in linhas)
    assert any("leitura parcial (OCR, 2 páginas): 1 de 2 páginas não lidas" in l and "entra na revisão" in l for l in linhas)
    assert any("imagem (image/png)" in l and "precisa OCR" in l for l in linhas)
    assert any("leitura reaproveitada do anexo 7 (mesmo arquivo)" in l for l in linhas)
    assert any("erro na extração - arquivo local não encontrado" in l for l in linhas)
    assert not any(segredo in l for l in linhas)


def _banco_reextracao(tmp_path: Path) -> Path:
    db = tmp_path / "reext.db"
    init_db(db)
    pasta = tmp_path / "arquivos"
    pasta.mkdir()
    casos = [
        (1, sint.pdf_texto(1), "contrato.pdf", "vazio_precisa_ocr", None),
        (2, b"\x00\x01\x02" * 40, "planilha.xlsx", "erro", None),
        (3, sint.png_texto(), "foto.png", "imagem_precisa_ocr", None),
        (4, sint.pdf_texto(1), "outro.pdf", "ok", None),
    ]
    for doc_id, dados, nome, status, versao in casos:
        arq = pasta / f"{doc_id}_{nome}"
        arq.write_bytes(dados)
        _anexo(doc_id, arq, nome, texto_status=status, leitura_versao=versao, file_length=len(dados))
    return db


def _checkpoint(db: Path) -> None:
    con = sqlite3.connect(db)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()


def _hash_do_arquivo(db: Path) -> str:
    _checkpoint(db)
    return hashlib.sha256(db.read_bytes()).hexdigest()


def test_reextrair_simular_nao_grava(tmp_path, capsys):
    db = _banco_reextracao(tmp_path)
    antes = _hash_do_arquivo(db)

    codigo = reextrair_main(["--db", str(db), "--simular", "--sem-ocr", "--porta", "0"])

    assert codigo == 0
    assert _hash_do_arquivo(db) == antes, "a simulação não pode mudar o banco, nem uma página nem um hash"
    saida = capsys.readouterr().out
    assert "vazio_precisa_ocr -> ok" in saida
    assert "erro -> nao_suportado" in saida
    assert "imagem_precisa_ocr -> imagem_precisa_ocr" in saida
    assert "(simulação: nada gravado)" in saida
    assert "anexo 1 | contrato 1 |" in saida
    assert "Página" not in saida


def test_reextrair_padrao_so_versao_antiga(banco, monkeypatch):
    casos = [
        (1, None, "vazio_precisa_ocr"),
        (2, LEITURA_VERSAO, "ok"),
        (3, 0, "parcial"),
        (4, 0, "ok"),
    ]
    for doc_id, versao, status in casos:
        _anexo(doc_id, _gravar(banco, f"{doc_id}.pdf", sint.pdf_texto(1)), f"{doc_id}.pdf",
               texto_status=status, leitura_versao=versao)

    def ids(**opcoes):
        return sorted(r["anexo"] for r in reextrair(simular=True, sem_ocr=True, **opcoes))

    assert ids() == [1, 3, 4]
    assert ids(forcar=True) == [1, 2, 3, 4]
    assert ids(somente_nao_lidos=True) == [1, 3]
    with pytest.raises(ValueError):
        reextrair(simular=True, forcar=True, somente_nao_lidos=True)
    with pytest.raises(SystemExit) as erro:
        reextrair_main(["--db", str(banco / "leitura.db"), "--forcar", "--somente-nao-lidos", "--porta", "0"])
    assert erro.value.code == 2


def test_reextrair_recusa_backend_no_ar(tmp_path, capsys):
    db = _banco_reextracao(tmp_path)
    criar_trava(db)

    codigo = reextrair_main(["--db", str(db), "--simular", "--porta", "0"])

    assert codigo == 2
    saida = capsys.readouterr()
    assert "Pare o backend antes de reextrair:" in saida.out + saida.err


def test_reextrair_calcula_hash(banco):
    for doc_id in (1, 2):
        _anexo(doc_id, _gravar(banco, f"{doc_id}.pdf", sint.pdf_texto(1)), f"{doc_id}.pdf")
    assert _linha(1).hash_sha256 is None

    reextrair(sem_ocr=True)

    for doc_id in (1, 2):
        anexo = _linha(doc_id)
        assert anexo.hash_sha256 == calcular_hash(anexo.local_path)
        assert anexo.leitura_versao == LEITURA_VERSAO


def test_reextrair_nao_le_env(banco, monkeypatch):
    import app.reextrair as modulo

    chamadas: list[dict] = []

    def fabrica(**kwargs):
        chamadas.append(kwargs)
        return Settings(**kwargs)

    monkeypatch.setattr(modulo, "Settings", fabrica)
    reextrair(simular=True)

    assert chamadas == [{"_env_file": None}]


@pytest.fixture
def api_integracao(tmp_path, monkeypatch):
    from app.config import get_settings
    from app.main import app

    monkeypatch.setenv("ORACLE_MOCK", "false")
    monkeypatch.setenv("ORACLE_BASE_URL", "http://oracle.test/fscmRestApi/resources/11.13.18.05")
    monkeypatch.setenv("ORACLE_USER", "usuario")
    monkeypatch.setenv("ORACLE_PASSWORD", "senha")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("PDF_DIR", str(tmp_path / "pdfs"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-login"))
    monkeypatch.setenv("OCR_ATIVO", "false")
    get_settings.cache_clear()
    from tests.conftest import cliente_http

    with cliente_http(app) as client:
        yield client
    get_settings.cache_clear()


def test_api_detalhe_contrato_com_anexo_ocr(api_integracao, tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", lambda png, config: ResultadoOCR(
        texto="TEXTO LIDO", confianca_media=90.0, palavras=3, palavras_baixa_confianca=0, estrategia="falso"))
    arq = _gravar(tmp_path, "escaneado.pdf", sint.pdf_escaneado(1))
    _anexo(500, arq, "escaneado.pdf", content_type="application/pdf")
    ler_anexo(500, OCR_LIGADO, ler=lambda c, n, t, cfg: LEITORES_LOCAIS["pdf"](Path(c), cfg))

    resposta = api_integracao.get("/api/contratos/1")

    assert resposta.status_code == 200
    anexo = next(a for a in resposta.json()["anexos"] if a["attached_document_id"] == 500)
    assert anexo["texto_status"] == "ok"
    assert "--- Página 1 (OCR, confiança 90%) ---" in anexo["texto_extraido"]
    assert "TEXTO LIDO" in anexo["texto_extraido"]


def test_analise_recebe_texto_de_email_e_office(banco, tmp_path):
    _anexo(10, _gravar(tmp_path, "mensagem.eml", _eml("Corpo fictício do e-mail.", com_pdf=False)), "mensagem.eml",
           oracle_creation_date="2026-01-01")
    _anexo(11, _gravar(tmp_path, "proposta.docx", off.docx_bytes(off.par("Texto fictício do Word."))),
           "proposta.docx", oracle_creation_date="2026-01-02")
    ler_anexo(10, SEM_OCR)
    ler_anexo(11, SEM_OCR)

    _contrato_dados, anexos = dados_para_analise(1)

    por_nome = {a["file_name"]: a for a in anexos}
    assert por_nome["mensagem.eml"]["texto_status"] == "ok"
    assert "Corpo fictício do e-mail." in por_nome["mensagem.eml"]["texto"]
    assert por_nome["proposta.docx"]["texto_status"] == "ok"
    assert "Texto fictício do Word." in por_nome["proposta.docx"]["texto"]


def test_config_da_reextracao_tem_ocr_padrao():
    from app.reextrair import config_da_reextracao

    config = config_da_reextracao(sem_ocr=False)
    assert config.ocr.ativo is True and config.ocr.idiomas == "por+eng" and config.ocr.dpi == 300
    desligada = config_da_reextracao(sem_ocr=True)
    assert desligada.ocr.ativo is False
    assert dataclasses.replace(desligada, ocr=config.ocr).ocr.ativo is True


COLUNAS_NOVAS_T03_E2 = (
    "tipo_real", "hash_sha256", "leitura_origem", "leitura_motivo", "leitura_versao",
    "paginas_ocr", "paginas_baixa_confianca", "confianca_ocr_media", "duplicado_de",
)


def _esquema_antigo(db: Path) -> None:
    con = sqlite3.connect(db)
    for coluna in COLUNAS_NOVAS_T03_E2:
        con.execute(f'ALTER TABLE anexos DROP COLUMN "{coluna}"')
    con.execute("DROP TABLE paginas_anexo")
    con.commit()
    con.close()
    _checkpoint(db)


def _banco_antigo(tmp_path: Path) -> Path:
    db = tmp_path / "antigo.db"
    init_db(db)
    arq = _gravar(tmp_path, "contrato.pdf", sint.pdf_texto(1))
    _anexo(1, arq, "contrato.pdf", texto_status="vazio_precisa_ocr", leitura_versao=None)
    _esquema_antigo(db)
    return db


def _bytes_do_banco(db: Path) -> tuple[str, str | None, str | None]:
    def hash_de(caminho: Path) -> str | None:
        return hashlib.sha256(caminho.read_bytes()).hexdigest() if caminho.exists() else None

    return hash_de(db), hash_de(Path(f"{db}-wal")), hash_de(Path(f"{db}-shm"))


def test_simular_com_wal_pendente_nao_muda_banco_nem_wal(tmp_path, capsys, monkeypatch):
    db = tmp_path / "wal.db"
    init_db(db)
    arq = _gravar(tmp_path, "contrato.pdf", sint.pdf_texto(1))
    _anexo(1, arq, "contrato.pdf", texto_status="vazio_precisa_ocr", leitura_versao=None)
    _esquema_antigo(db)
    temporaria = tmp_path / "tmp_da_simulacao"
    temporaria.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporaria))
    con = sqlite3.connect(db)
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("UPDATE anexos SET texto_status='erro' WHERE attached_document_id=1")
    con.commit()
    try:
        assert Path(f"{db}-wal").stat().st_size > 0, "o teste precisa de alteração pendente no -wal"
        antes = _bytes_do_banco(db)

        codigo = reextrair_main(["--db", str(db), "--simular", "--sem-ocr", "--porta", "0"])

        assert codigo == 0
        assert _bytes_do_banco(db) == antes, "--simular não pode mudar o .db nem o -wal"
    finally:
        con.close()
    saida = capsys.readouterr().out
    assert "erro -> ok: 1" in saida, "a cópia precisa enxergar o que estava só no -wal"
    assert list(temporaria.iterdir()) == [], "a cópia da simulação é apagada no fim"


def test_caminho_com_hash_interrogacao_e_percent_abre_o_banco_certo(tmp_path, capsys):
    pasta = tmp_path / "dados #1? %20"
    pasta.mkdir()
    db = pasta / "banco #x?.db"
    init_db(db)
    arq = _gravar(pasta, "contrato.pdf", sint.pdf_texto(1))
    _anexo(1, arq, "contrato.pdf", texto_status="vazio_precisa_ocr", leitura_versao=None)
    _fechar_conexoes_e_checkpoint(db)

    assert reextrair_main(["--db", str(db), "--simular", "--sem-ocr", "--porta", "0"]) == 0
    saida = capsys.readouterr().out
    assert "anexo 1 | contrato 1 |" in saida and "vazio_precisa_ocr -> ok" in saida
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dados #1? %20"], "nenhum arquivo vizinho criado"

    assert reextrair_main(["--db", str(db), "--sem-ocr", "--porta", "0"]) == 0
    capsys.readouterr()
    assert _linha(1).texto_status == "ok", "a gravação foi no banco pedido, não em outro arquivo"
    assert list((pasta / "backups").glob("banco #x?-antes-reextrair-*.db")), "o backup também usa o caminho certo"


def _fechar_conexoes_e_checkpoint(db: Path) -> None:
    if banco_db._engine is not None:
        banco_db._engine.dispose()
    con = sqlite3.connect(db)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()


def test_simular_nao_cria_backup_e_devolve_o_banco_da_sessao(banco, capsys):
    _anexo(1, _gravar(banco, "a.pdf", sint.pdf_texto(1)), "a.pdf", texto_status="vazio_precisa_ocr",
           leitura_versao=None)
    engine_antes = banco_db._engine

    codigo = reextrair_main(["--db", str(banco / "leitura.db"), "--simular", "--sem-ocr", "--porta", "0"])

    assert codigo == 0
    assert not (banco / "backups").exists(), "--simular não faz backup: não grava nada"
    assert banco_db._engine is engine_antes, "ao sair, o banco da sessão volta a ser o original"
    assert _linha(1).texto_status == "vazio_precisa_ocr"
    saida = capsys.readouterr().out
    assert "(simulação: nada gravado)" in saida and "Gravado." not in saida


def test_backup_antes_de_gravar_0600_e_do_banco_antigo(tmp_path, capsys):
    db = _banco_antigo(tmp_path)

    codigo = reextrair_main(["--db", str(db), "--sem-ocr", "--porta", "0"])

    assert codigo == 0
    pasta = tmp_path / "backups"
    assert stat.S_IMODE(pasta.stat().st_mode) == 0o700
    backups = list(pasta.glob("antigo-antes-reextrair-*.db"))
    assert len(backups) == 1
    assert re.fullmatch(r"antigo-antes-reextrair-\d{8}-\d{6}\.db", backups[0].name)
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
    con = sqlite3.connect(backups[0])
    tabelas = {linha[0] for linha in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    colunas = {linha[1] for linha in con.execute("PRAGMA table_info(anexos)")}
    status = con.execute("SELECT texto_status FROM anexos WHERE attached_document_id=1").fetchone()[0]
    con.close()
    assert "paginas_anexo" not in tabelas and "leitura_versao" not in colunas, "backup tem de ser do esquema antigo"
    assert status == "vazio_precisa_ocr"
    assert _linha(1).leitura_versao == LEITURA_VERSAO, "o banco original foi gravado depois do backup"
    saida = capsys.readouterr().out
    assert f"Backup antes de gravar: {backups[0]}" in saida and "Gravado." in saida


@pytest.mark.parametrize("simular", [False, True])
def test_falha_na_copia_sai_com_codigo_1_sem_gravar(tmp_path, capsys, monkeypatch, simular):
    db = _banco_antigo(tmp_path)
    antes = _bytes_do_banco(db)

    def falhar(origem, destino):
        raise sqlite3.OperationalError("disco cheio (fictício)")

    monkeypatch.setattr(modulo_reextrair, "_copiar_arquivos_do_banco" if simular else "_copiar_banco", falhar)
    argumentos = ["--db", str(db), "--sem-ocr", "--porta", "0"] + (["--simular"] if simular else [])

    codigo = reextrair_main(argumentos)

    assert codigo == 1
    erro = capsys.readouterr().err
    if simular:
        assert ("Não foi possível copiar o banco para simular (OperationalError); "
                "o banco original não foi tocado.") in erro
    else:
        assert "Não foi possível fazer o backup do banco (OperationalError); nada foi gravado." in erro
        assert list((tmp_path / "backups").iterdir()) == [], "o backup parcial é apagado"
    assert _bytes_do_banco(db) == antes, "falha na cópia: o banco não é tocado"


def test_erro_inesperado_num_anexo_nao_aborta_a_reextracao(tmp_path, capsys, monkeypatch):
    db = _banco_reextracao(tmp_path)
    original = modulo_reextrair.ler_anexo

    def falhar_no_anexo_2(doc_id, config, gravar=True, ler=None):
        if doc_id == 2:
            raise RuntimeError("trecho fictício SEGREDO-NAO-PODE-APARECER")
        return original(doc_id, config, gravar=gravar, ler=ler)

    monkeypatch.setattr(modulo_reextrair, "ler_anexo", falhar_no_anexo_2)

    codigo = reextrair_main(["--db", str(db), "--sem-ocr", "--porta", "0"])

    assert codigo == 0
    saida = capsys.readouterr()
    assert "anexo 2 |" in saida.out and "erro_interno (RuntimeError)" in saida.out
    assert "SEGREDO-NAO-PODE-APARECER" not in saida.out + saida.err, "a mensagem da exceção não sai"
    assert "Gravado." in saida.out
    assert _linha(1).texto_status == "ok" and _linha(4).texto_status == "ok", "os outros anexos seguem"
    assert _linha(2).texto_status == "erro" and _linha(2).leitura_versao is None, "o anexo com erro não grava"


def test_so_erro_interno_nao_diz_gravado(tmp_path, capsys, monkeypatch):
    db = tmp_path / "so_erro.db"
    init_db(db)
    _anexo(1, _gravar(tmp_path, "a.pdf", sint.pdf_texto(1)), "a.pdf", texto_status=None)

    def sempre_falha(doc_id, config, gravar=True, ler=None):
        raise ValueError("fictício")

    monkeypatch.setattr(modulo_reextrair, "ler_anexo", sempre_falha)

    codigo = reextrair_main(["--db", str(db), "--sem-ocr", "--porta", "0"])

    saida = capsys.readouterr().out
    assert codigo == 0
    assert "Gravado." not in saida and "Nada foi gravado" in saida


def test_nada_selecionado_so_diz_que_nenhum_anexo(banco, capsys):
    codigo_simular = reextrair_main(["--db", str(banco / "leitura.db"), "--simular", "--porta", "0"])
    assert codigo_simular == 0
    assert capsys.readouterr().out.strip() == "(nenhum anexo selecionado)"

    codigo = reextrair_main(["--db", str(banco / "leitura.db"), "--porta", "0"])
    saida = capsys.readouterr().out
    assert codigo == 0
    assert saida.strip().splitlines()[-1] == "(nenhum anexo selecionado)"
    assert "Gravado." not in saida
