import ast
import hashlib
import shutil
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select

from app.db import sessao
from app.jobs import gerenciador
from app.jobs.carga_contratos import executar_carga_contratos
from app.models import Anexo, Job
from mock_oracle import arquivos_ficticios as af
from mock_oracle.app import criar_app
from tests.conftest import cliente_para_app

SEM_TESSERACT = shutil.which("tesseract") is None

PCD_TYPE3 = 500000000071
ESCANEADO = 500000000072
PNG = 500000000074
JPG = 500000000075
DOCX = 500000000077
XLSX = 500000000078
PPTX = 500000000079
SENHA = 500000000080
PNG_DUPLICADO = 500000000092
MISTO = 500000000073
EML = 500000000076

PALAVRAS = ["REAJUSTE", "VIGENCIA", "CONFIDENCIALIDADE", "PENALIDADE", "GARANTIA", "PAGAMENTO", "EMAIL", "RESCISAO",
            "ADITIVO", "PLANILHA", "SLIDE"]


def sha256(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


async def rodar_carga(settings, app, numero: str):
    async def executor(prog, params):
        await executar_carga_contratos(prog, params, settings, cliente_para_app(app, settings))

    job_id = gerenciador.iniciar_job("carga", {"numero": numero, "somente_com_principal": True}, executor)
    await gerenciador.aguardar_job(job_id)
    with sessao() as s:
        job = s.get(Job, job_id)
        return {"status": job.status, "log": job.log or ""}


def anexos_do_banco() -> dict[int, Anexo]:
    with sessao() as s:
        return {a.attached_document_id: a for a in s.scalars(select(Anexo))}


@pytest.fixture
def settings_sem_ocr(settings):
    return settings.model_copy(update={"ocr_ativo": False})


@pytest.fixture
def settings_ocr(settings):
    return settings.model_copy(update={"ocr_ativo": True})


@pytest.mark.anyio
async def test_sem_ocr_carga_segue_e_nao_inventa_texto(settings_sem_ocr, tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=False)
    resultado = await rodar_carga(settings_sem_ocr, app, "MOCK-EC-0006")
    assert resultado["status"] == "concluido", resultado["log"]

    anexos = anexos_do_banco()
    for doc_id in [PCD_TYPE3, ESCANEADO, PNG, JPG, DOCX, XLSX, PPTX, SENHA]:
        assert anexos[doc_id].texto_status is not None, doc_id

    for doc_id, palavra in [(ESCANEADO, "VIGENCIA"), (PNG, "GARANTIA"), (JPG, "PAGAMENTO")]:
        anexo = anexos[doc_id]
        assert anexo.texto_status != "ok", (doc_id, anexo.texto_status)
        assert palavra not in (anexo.texto_extraido or "").upper(), doc_id

    assert "REAJUSTE" not in (anexos[PCD_TYPE3].texto_extraido or "").upper()

    for doc_id, palavra in [(DOCX, "ADITIVO"), (XLSX, "PLANILHA"), (PPTX, "SLIDE")]:
        assert anexos[doc_id].texto_status == "ok", doc_id
        assert palavra in (anexos[doc_id].texto_extraido or "").upper(), doc_id

    for palavra in PALAVRAS:
        assert palavra not in resultado["log"].upper(), palavra


@pytest.mark.skipif(SEM_TESSERACT, reason="Tesseract não instalado: o teste de duplicado usa OCR real")
@pytest.mark.anyio
async def test_duplicado_nao_refaz_ocr(settings_ocr):
    app = criar_app(atraso=0.0, simular_falhas=False)
    await rodar_carga(settings_ocr, app, "MOCK-EC-0006")
    resultado = await rodar_carga(settings_ocr, app, "MOCK-EC-0007")
    assert resultado["status"] == "concluido", resultado["log"]

    anexo = anexos_do_banco()[PNG_DUPLICADO]
    assert anexo.duplicado_de == PNG
    linhas = [ln for ln in resultado["log"].splitlines() if str(PNG_DUPLICADO) in ln]
    assert linhas, "o log do 0007 deveria mencionar o anexo repetido (sem texto)"
    assert not any("(OCR" in ln for ln in linhas), linhas


def test_senha_do_pdf_protegido_so_abre_com_a_senha_de_usuario():
    app = criar_app(atraso=0.0, simular_falhas=False)
    dados = app.state.arquivos_ec[SENHA]
    doc = pymupdf.open(stream=dados, filetype="pdf")
    try:
        assert doc.needs_pass
        assert doc.authenticate("senha-errada-xyz") == 0
        assert doc.authenticate(af.SENHA_USUARIO) != 0
    finally:
        doc.close()


def test_bytes_dos_geradores_novos_iguais_entre_instancias():
    a = criar_app(atraso=0.0, simular_falhas=False).state.arquivos_ec
    b = criar_app(atraso=0.0, simular_falhas=False).state.arquivos_ec
    for doc_id in [PCD_TYPE3, ESCANEADO, MISTO, PNG, JPG, EML, DOCX, XLSX, PPTX, PNG_DUPLICADO]:
        assert sha256(a[doc_id]) == sha256(b[doc_id]), doc_id


def test_mock_nao_importa_tests_por_ast():
    raiz = Path(af.__file__).resolve().parent
    for arquivo in [raiz / "arquivos_ficticios.py", raiz / "app.py"]:
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        for no in ast.walk(arvore):
            if isinstance(no, ast.Import):
                modulos = [alias.name for alias in no.names]
            elif isinstance(no, ast.ImportFrom):
                modulos = [no.module or ""] + [f"{no.module}.{alias.name}" for alias in no.names]
            else:
                continue
            for mod in modulos:
                assert mod.split(".")[0] != "tests", (arquivo.name, mod)
