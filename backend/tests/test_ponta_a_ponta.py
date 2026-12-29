import hashlib
import shutil
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select

from app.db import sessao
from app.jobs import gerenciador
from app.jobs.carga_contratos import executar_carga_contratos
from app.models import Anexo, Contrato, Job, PaginaAnexo
from app.oracle_client import OracleClient
from mock_oracle import arquivos_ficticios as af
from tests.conftest import cliente_para_app

SEM_TESSERACT = shutil.which("tesseract") is None

PCD_TYPE3 = 500000000071
ESCANEADO = 500000000072
MISTO = 500000000073
PNG = 500000000074
JPG = 500000000075
EML = 500000000076
DOCX = 500000000077
XLSX = 500000000078
PPTX = 500000000079
SENHA = 500000000080
CORROMPIDO = 500000000081
PCD_0007 = 500000000091
PNG_DUPLICADO = 500000000092

CONTENT_TYPES = {
    PCD_TYPE3: "application/pdf", ESCANEADO: "application/pdf", MISTO: "application/pdf",
    PNG: "image/png", JPG: "image/jpeg", EML: "message/rfc822",
    DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    PPTX: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    SENHA: "application/pdf", CORROMPIDO: "application/pdf",
    PCD_0007: "application/pdf", PNG_DUPLICADO: "image/png",
}

ESPERADO_0006 = {
    PCD_TYPE3: ("ok", "ocr", ["REAJUSTE"], 1),
    ESCANEADO: ("ok", "ocr", ["VIGENCIA"], 1),
    MISTO: ("ok", "misto", ["CONFIDENCIALIDADE", "PENALIDADE"], 2),
    PNG: ("ok", "ocr", ["GARANTIA"], 1),
    JPG: ("ok", "ocr", ["PAGAMENTO"], 1),
    EML: ("ok", "misto", ["EMAIL", "RESCISAO"], 2),
    DOCX: ("ok", "office", ["ADITIVO"], 1),
    XLSX: ("ok", "office", ["PLANILHA"], 1),
    PPTX: ("ok", "office", ["SLIDE"], 1),
    SENHA: ("erro", None, [], 0),
    CORROMPIDO: ("erro", None, [], 0),
}

PALAVRAS_DO_TEXTO = [
    "REAJUSTE", "VIGENCIA", "CONFIDENCIALIDADE", "PENALIDADE", "GARANTIA", "PAGAMENTO", "EMAIL", "RESCISAO",
    "ADITIVO", "PLANILHA", "SLIDE",
]

GERADORES = {
    PCD_TYPE3: af.pdf_type3, ESCANEADO: af.pdf_escaneado_boa_resolucao, MISTO: af.pdf_misto,
    PNG: af.png_texto, JPG: af.jpeg_texto, EML: af.eml_com_pdf, DOCX: af.docx_texto, XLSX: af.xlsx_texto,
    PPTX: af.pptx_texto, CORROMPIDO: af.pdf_corrompido,
}


def sha256(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


async def baixar_documentos(client: OracleClient, numero: str, pasta: Path) -> dict[int, dict]:
    itens = (await client.listar_contratos_ec(filtros={"ContractNumber": numero}))["items"]
    assert len(itens) == 1, f"{numero}: esperava 1 versão no mock, veio {len(itens)}"
    documentos = await client.listar_documentos_ec(itens[0])
    saida = {}
    for doc in documentos:
        destino = pasta / f"{doc['attached_document_id']}.bin"
        await client.baixar_arquivo(doc["url_download"], destino, doc.get("tamanho"))
        saida[doc["attached_document_id"]] = {"dados": destino.read_bytes(), "doc": doc}
    return saida


@pytest.mark.anyio
async def test_mock_cenarios_novos(settings, mock_app, tmp_path):
    client = cliente_para_app(mock_app, settings)
    baixados_0006 = await baixar_documentos(client, "MOCK-EC-0006", tmp_path / "0006")
    baixados_0007 = await baixar_documentos(client, "MOCK-EC-0007", tmp_path / "0007")

    assert set(baixados_0006) == set(ESPERADO_0006)
    assert len(baixados_0006) == 11
    assert set(baixados_0007) == {PCD_0007, PNG_DUPLICADO}

    for doc_id, info in {**baixados_0006, **baixados_0007}.items():
        assert info["doc"]["content_type"] == CONTENT_TYPES[doc_id], doc_id
        assert info["dados"] == mock_app.state.arquivos_ec[doc_id], doc_id

    for doc_id, gerador in GERADORES.items():
        dados = baixados_0006[doc_id]["dados"]
        assert sha256(dados) == sha256(gerador()), f"bytes do anexo {doc_id} diferem do gerador"

    senha = pymupdf.open(stream=baixados_0006[SENHA]["dados"], filetype="pdf")
    assert senha.needs_pass
    senha.close()

    assert baixados_0006[CORROMPIDO]["dados"].startswith(b"%PDF")

    jpg = baixados_0006[JPG]["dados"]
    imagem = pymupdf.Pixmap(jpg)
    assert len(jpg) >= 20_000 and imagem.width >= 200 and imagem.height >= 200

    assert sha256(baixados_0007[PNG_DUPLICADO]["dados"]) == sha256(baixados_0006[PNG]["dados"])
    assert baixados_0007[PNG_DUPLICADO]["doc"]["nome"] != baixados_0006[PNG]["doc"]["nome"]

    fixture = Path(af.__file__).resolve().parent.parent / "tests" / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"
    assert sha256(baixados_0006[PCD_TYPE3]["dados"]) == sha256(fixture.read_bytes())
    await client.fechar()


def test_mock_nao_importa_de_tests():
    codigo = Path(af.__file__).read_text(encoding="utf-8")
    assert "from tests" not in codigo and "import tests" not in codigo


@pytest.fixture
def settings_ocr(settings):
    return settings.model_copy(update={"ocr_ativo": True})


async def rodar_carga_numero(settings, app, numero: str) -> Job:
    async def executor(prog, params):
        await executar_carga_contratos(prog, params, settings, cliente_para_app(app, settings))

    job_id = gerenciador.iniciar_job("carga", {"numero": numero, "somente_com_principal": True}, executor)
    await gerenciador.aguardar_job(job_id)
    with sessao() as s:
        return s.get(Job, job_id)


def anexos_do_banco() -> dict[int, Anexo]:
    with sessao() as s:
        return {a.attached_document_id: a for a in s.scalars(select(Anexo))}


def paginas_por_anexo() -> dict[int, list[PaginaAnexo]]:
    with sessao() as s:
        saida: dict[int, list[PaginaAnexo]] = {}
        for pagina in s.scalars(select(PaginaAnexo).order_by(PaginaAnexo.attached_document_id, PaginaAnexo.numero)):
            saida.setdefault(pagina.attached_document_id, []).append(pagina)
        return saida


@pytest.mark.skipif(SEM_TESSERACT, reason="Tesseract não instalado: o OCR real não roda")
@pytest.mark.anyio
async def test_carga_mock_todos_os_tipos(settings_ocr, mock_app):
    job_0006 = await rodar_carga_numero(settings_ocr, mock_app, "MOCK-EC-0006")
    assert job_0006.status == "concluido", job_0006.log
    job_0007 = await rodar_carga_numero(settings_ocr, mock_app, "MOCK-EC-0007")
    assert job_0007.status == "concluido", job_0007.log

    with sessao() as s:
        contratos = set(s.scalars(select(Contrato.agreement_number)))
    assert {"MOCK-EC-0006", "MOCK-EC-0007"} <= contratos

    anexos = anexos_do_banco()
    paginas = paginas_por_anexo()

    for doc_id, (status, origem, palavras, n_paginas) in ESPERADO_0006.items():
        anexo = anexos[doc_id]
        assert anexo.texto_status == status, (doc_id, anexo.texto_status, anexo.leitura_motivo)
        assert anexo.leitura_origem == origem, (doc_id, anexo.leitura_origem)
        texto = (anexo.texto_extraido or "").upper()
        for palavra in palavras:
            assert palavra in texto, (doc_id, palavra)
        assert len(paginas.get(doc_id, [])) == n_paginas, (doc_id, n_paginas)

    assert anexos[SENHA].leitura_motivo == "protegido_por_senha"
    assert (anexos[CORROMPIDO].leitura_motivo or "").startswith("erro_ao_abrir")

    assert [p.origem for p in paginas[MISTO]] == ["nativo", "ocr"]
    assert [p.origem for p in paginas[EML]] == ["email", "nativo"]

    assert anexos[PCD_0007].texto_status == "ok" and anexos[PCD_0007].leitura_origem == "nativo"
    duplicado = anexos[PNG_DUPLICADO]
    assert duplicado.texto_status == "ok" and duplicado.leitura_origem == "ocr"
    assert duplicado.duplicado_de == PNG
    assert "GARANTIA" in (duplicado.texto_extraido or "").upper()
    assert len(paginas[PNG_DUPLICADO]) == 1

    log = (job_0006.log or "") + (job_0007.log or "")
    for palavra in PALAVRAS_DO_TEXTO:
        assert palavra not in log.upper(), palavra
    assert "CLAUSULA" not in log.upper()
    assert "OCR" in (job_0006.log or ""), "o log deveria mostrar a origem OCR, sem o texto"
