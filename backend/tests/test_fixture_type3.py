import unicodedata
from pathlib import Path

import pymupdf

from app.leitura.ocr import ConfigOCR
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import ler_isolado
from app.pdf_text import extrair_texto, extrair_texto_isolado

FIXTURE = Path(__file__).parent / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"

PALAVRAS_DO_CONTRATO = ("REAJUSTE", "VIGENCIA", "CONFIDENCIALIDADE", "IPCA")
PALAVRAS_OCR = ("REAJUSTE", "VIGENCIA", "CONFIDENCIALIDADE")


def _normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return "".join(sem_acento.upper().split())


DPI_FIXTURE_TYPE3 = 400


def test_fixture_type3_tem_fonte_type3_sem_tounicode():
    assert FIXTURE.is_file(), "a fixture Type 3 precisa estar versionada em backend/tests/fixtures/leitura/"
    with pymupdf.open(FIXTURE) as doc:
        assert doc.page_count == 1
        fontes = [
            (xref, tipo, doc.xref_get_key(xref, "ToUnicode")[0])
            for pagina in doc
            for xref, _ext, tipo, *_ in pagina.get_fonts(full=True)
        ]
    tipos_type3 = [(xref, mapa) for xref, tipo, mapa in fontes if tipo == "Type3"]
    assert tipos_type3, "a fixture precisa ter ao menos uma fonte Type3"
    for xref, mapa in tipos_type3:
        assert mapa == "null", f"fonte Type3 (xref {xref}) deveria estar sem ToUnicode, veio {mapa!r}"


def test_fixture_type3_leitor_antigo_continua_ilegivel():
    r = extrair_texto(FIXTURE)
    assert r.status == "ilegivel_precisa_ocr"
    assert r.paginas == 1
    maiusculas = r.texto.upper()
    for palavra in PALAVRAS_DO_CONTRATO:
        assert palavra not in maiusculas, f"o leitor antigo não lê a fonte Type3 ({palavra})"


def test_fixture_type3_sem_ocr_continua_ilegivel_no_processo_isolado():
    assert extrair_texto_isolado(FIXTURE).status == "ilegivel_precisa_ocr"


def test_fixture_type3_com_ocr_vira_ok():
    r = extrair_texto_isolado(FIXTURE, config=ConfigLeituraPdf(ocr=ConfigOCR(ativo=True, dpi=DPI_FIXTURE_TYPE3)))
    assert r.status == "ok", r.erro
    assert r.paginas == 1
    texto = _normalizar(r.texto)
    for palavra in PALAVRAS_OCR:
        assert palavra in texto, f"o OCR deveria ler {palavra} na fixture Type3"


def test_fixture_type3_ler_isolado_tem_origem_ocr_e_confianca():
    doc = ler_isolado(FIXTURE, ConfigLeituraPdf(ocr=ConfigOCR(ativo=True, dpi=DPI_FIXTURE_TYPE3)))
    assert doc.status == "ok", doc.motivo
    assert len(doc.paginas) == 1
    pagina = doc.paginas[0]
    assert pagina.origem == "ocr"
    assert pagina.confianca_ocr is not None and pagina.confianca_ocr > 0
    texto = _normalizar(pagina.texto)
    for palavra in PALAVRAS_OCR:
        assert palavra in texto
