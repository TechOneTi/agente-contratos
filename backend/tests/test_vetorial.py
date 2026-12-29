import shutil
from pathlib import Path

import pymupdf
import pytest

from app.leitura import pdf as modulo_pdf
from app.leitura.despachante import LEITURA_VERSAO
from app.leitura.modelo import PaginaLida
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import ALERTA_OCR_NAO_FEITO, ConfigLeituraPdf, ler_pdf, montar_documento
from app.leitura.pdf_qualidade import (
    ALERTA_PAGINA_VAZIA,
    MIN_DESENHOS_VETORIAIS,
    MOTIVO_DESENHO_VETORIAL,
    analisar_pagina,
)
from tests import pdfs_sinteticos as sint

TEM_TESSERACT = shutil.which("tesseract") is not None

TEXTO_CURTO = "CLAUSULA PRIMEIRA - VIGENCIA DO CONTRATO"
RODAPE_FICTICIO = "RODAPE FICTICIO DE TESTE 00001"


def _ocr_falso(texto: str, palavras: int):
    def falso(png, config):
        return ResultadoOCR(texto=texto, confianca_media=90.0, palavras=palavras,
                            palavras_baixa_confianca=0, estrategia="falso")

    return falso

TEXTO_VETORIAL = (
    "CLAUSULA SEGUNDA - VIGENCIA. O presente contrato ficticio tem vigencia de doze meses, contados da data de sua "
    "assinatura, podendo ser prorrogado na forma da lei. Documento gerado apenas para testes do sistema."
)


def _gravar(tmp_path, nome: str, dados: bytes):
    arquivo = tmp_path / nome
    arquivo.write_bytes(dados)
    return arquivo


def _pagina_com_linhas(n: int, texto: str | None = None) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    if texto is not None:
        pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), texto, fontsize=10, fontname="helv")
    for i in range(n):
        y = 100 + i * 5
        pagina.draw_line((50, y), (500, y))
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def _decisao(dados: bytes):
    with pymupdf.open(stream=dados, filetype="pdf") as doc:
        return analisar_pagina(doc, doc[0])


def test_pagina_vetorial_vai_para_ocr():
    dados = sint.pdf_texto_vetorial(TEXTO_VETORIAL)
    dec = _decisao(dados)
    assert dec.caracteres == 0, "o gerador tem de produzir página sem caractere nativo"
    assert dec.decisao == "ocr"
    assert MOTIVO_DESENHO_VETORIAL in dec.motivos
    assert ALERTA_PAGINA_VAZIA not in dec.alertas
    assert dec.desenhos_vetoriais >= MIN_DESENHOS_VETORIAIS


def test_pagina_em_branco_continua_vazia():
    dec = _decisao(sint.pdf_pagina_em_branco())
    assert dec.decisao == "nativo"
    assert dec.motivos == []
    assert ALERTA_PAGINA_VAZIA in dec.alertas
    assert dec.desenhos_vetoriais == 0


def test_poucos_desenhos_sem_texto_continua_vazia():
    dec = _decisao(_pagina_com_linhas(10))
    assert dec.decisao == "nativo", "10 linhas não são texto em contorno: não vão para OCR"
    assert MOTIVO_DESENHO_VETORIAL not in dec.motivos
    assert ALERTA_PAGINA_VAZIA in dec.alertas
    assert 0 < dec.desenhos_vetoriais < MIN_DESENHOS_VETORIAIS


def test_pagina_com_texto_nao_conta_desenhos():
    dec = _decisao(_pagina_com_linhas(100, texto=sint.TEXTO_CONTRATO))
    assert dec.decisao == "nativo"
    assert dec.caracteres >= 100, "a página tem texto nativo: o portão de desenhos não pode abrir"
    assert dec.desenhos_vetoriais == 0


@pytest.mark.skipif(not TEM_TESSERACT, reason="Tesseract não instalado nesta máquina")
def test_pdf_vetorial_lido_por_ocr(tmp_path):
    arq = _gravar(tmp_path, "vetorial.pdf", sint.pdf_texto_vetorial(TEXTO_VETORIAL))
    doc = ler_pdf(arq, ConfigLeituraPdf(ocr=ConfigOCR(ativo=True)))
    assert doc.status == "ok"
    assert doc.paginas[0].origem == "ocr"
    assert "VIGENCIA" in doc.paginas[0].texto


def test_pdf_so_paginas_vazias_e_nao_lido(tmp_path):
    doc_pymupdf = pymupdf.open()
    doc_pymupdf.new_page()
    doc_pymupdf.new_page()
    arq = _gravar(tmp_path, "branco2.pdf", doc_pymupdf.tobytes())
    doc_pymupdf.close()
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("sem_texto")
    assert doc.paginas == []


def test_pdf_vetorial_sem_ocr_nao_e_ok(tmp_path):
    arq = _gravar(tmp_path, "vetorial_sem_ocr.pdf", sint.pdf_texto_vetorial(TEXTO_VETORIAL))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status != "ok"
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "ocr_desligado"


def test_montar_documento_sem_texto_vale_para_imagem():
    pagina = PaginaLida(numero=1, origem="ocr", texto="", confianca_ocr=0.0, alertas=["ocr_sem_texto"])
    doc = montar_documento("png", [pagina], [], 1, False, 10)
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("sem_texto")
    assert doc.paginas == []


def test_campos_de_formulario_contam_como_texto():
    bloco = PaginaLida(numero=1, origem="formulario", texto="[Campos do formulário]\nAceite: marcado")
    doc = montar_documento("pdf", [bloco], [], 1, False, 10)
    assert doc.status == "ok"


def test_leitura_versao_2():
    assert LEITURA_VERSAO == 2


def test_texto_nativo_curto_com_grade_sem_ocr_fica_parcial(tmp_path):
    assert len(TEXTO_CURTO) == 40
    arq = _gravar(tmp_path, "curto_grade_sem_ocr.pdf", _pagina_com_linhas(80, texto=TEXTO_CURTO))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "parcial", doc.status
    pagina = doc.paginas[0]
    assert pagina.origem == "nativo"
    assert TEXTO_CURTO in pagina.texto
    assert ALERTA_OCR_NAO_FEITO in pagina.alertas
    assert "ocr_desligado" in doc.motivo


def test_escaneada_com_rodape_sem_ocr_guarda_rodape(tmp_path):
    assert len(RODAPE_FICTICIO) == 30
    doc_origem = pymupdf.open()
    pagina = doc_origem.new_page()
    pagina.insert_image(pagina.rect, stream=sint.png_texto(), keep_proportion=False)
    pagina.insert_text((50, 780), RODAPE_FICTICIO, fontsize=8, fontname="helv")
    arq = _gravar(tmp_path, "escaneada_com_rodape.pdf", doc_origem.tobytes())
    doc_origem.close()
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "parcial", doc.status
    pagina_lida = doc.paginas[0]
    assert pagina_lida.origem == "nativo"
    assert RODAPE_FICTICIO in pagina_lida.texto
    assert ALERTA_OCR_NAO_FEITO in pagina_lida.alertas


@pytest.mark.skipif(not TEM_TESSERACT, reason="Tesseract não instalado nesta máquina")
def test_texto_nativo_curto_com_grade_com_ocr_usa_ocr(tmp_path):
    arq = _gravar(tmp_path, "curto_grade_com_ocr.pdf", _pagina_com_linhas(80, texto=TEXTO_CURTO))
    doc = ler_pdf(arq, ConfigLeituraPdf(ocr=ConfigOCR(ativo=True)))
    assert doc.paginas, doc.motivo
    assert doc.paginas[0].origem == "ocr"
    assert ALERTA_OCR_NAO_FEITO not in doc.paginas[0].alertas


def test_limite_de_paginas_ocr_guarda_nativo(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso("CLAUSULA PRIMEIRA", palavras=2))
    doc_origem = pymupdf.open()
    for _ in range(2):
        pagina = doc_origem.new_page()
        pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 80), TEXTO_CURTO, fontsize=10, fontname="helv")
        for i in range(80):
            pagina.draw_line((50, 100 + i * 5), (500, 100 + i * 5))
    arq = _gravar(tmp_path, "limite_ocr.pdf", doc_origem.tobytes(garbage=3, deflate=True))
    doc_origem.close()
    doc = ler_pdf(arq, ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), max_paginas_ocr=1))
    assert [p.origem for p in doc.paginas] == ["ocr", "nativo"]
    assert ALERTA_OCR_NAO_FEITO in doc.paginas[1].alertas
    assert TEXTO_CURTO in doc.paginas[1].texto
    assert doc.status == "parcial", doc.status
    assert [item["codigo"] for item in doc.metadados["paginas_nao_lidas"]] == ["limite_ocr"]


def test_type3_sem_ocr_nao_guarda_lixo(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"
    doc = ler_pdf(fixture, ConfigLeituraPdf())
    assert doc.status == "nao_lido", doc.status
    assert doc.paginas == []
    assert all(p.origem != "nativo" for p in doc.paginas)
    assert all(ALERTA_OCR_NAO_FEITO not in p.alertas for p in doc.paginas)
    assert "ocr_desligado" in doc.motivo


class _PaginaQueFalhaEmDesenhos:
    def __init__(self, pagina: pymupdf.Page):
        self._pagina = pagina

    def get_cdrawings(self, *args, **kwargs):
        raise RuntimeError("falha simulada em get_cdrawings")

    def __getattr__(self, nome):
        return getattr(self._pagina, nome)


def _pdf_de_linhas_retas(n: int) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    for i in range(n):
        pagina.draw_line((50, 100 + i * 5), (500, 100 + i * 5))
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def _pdf_moldura_e_logo() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.draw_rect(pymupdf.Rect(40, 40, 560, 800))
    pagina.draw_circle((100, 100), 20)
    pagina.draw_circle((200, 100), 20)
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def test_titulo_curto_vetorial_vai_para_ocr():
    dec = _decisao(sint.pdf_texto_vetorial("CONTRATO 123/2024"))
    assert dec.caracteres == 0
    assert dec.decisao == "ocr", dec.motivos
    assert MOTIVO_DESENHO_VETORIAL in dec.motivos
    assert ALERTA_PAGINA_VAZIA not in dec.alertas
    assert dec.desenhos_com_curva >= 8
    assert dec.desenhos_vetoriais < MIN_DESENHOS_VETORIAIS, "o caso é o da regra das curvas, não o do total"


def test_grade_sem_curva_continua_vazia():
    dec = _decisao(_pdf_de_linhas_retas(26))
    assert dec.decisao == "nativo", dec.motivos
    assert MOTIVO_DESENHO_VETORIAL not in dec.motivos
    assert ALERTA_PAGINA_VAZIA in dec.alertas
    assert dec.desenhos_vetoriais == 26
    assert dec.desenhos_com_curva == 0


def test_logo_poucas_curvas_continua_vazia():
    dec = _decisao(_pdf_moldura_e_logo())
    assert dec.decisao == "nativo", dec.motivos
    assert MOTIVO_DESENHO_VETORIAL not in dec.motivos
    assert ALERTA_PAGINA_VAZIA in dec.alertas
    assert (dec.desenhos_vetoriais, dec.desenhos_com_curva) == (3, 2)


def test_ocr_sem_palavra_guarda_nativo(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso("", palavras=0))
    arq = _gravar(tmp_path, "ocr_sem_palavra_com_reserva.pdf", _pagina_com_linhas(80, texto=TEXTO_CURTO))
    doc = ler_pdf(arq, ConfigLeituraPdf(ocr=ConfigOCR(ativo=True)))
    assert len(doc.paginas) == 1, doc.motivo
    pagina = doc.paginas[0]
    assert pagina.origem == "nativo"
    assert TEXTO_CURTO in pagina.texto
    assert "ocr_sem_texto" in pagina.alertas
    assert ALERTA_OCR_NAO_FEITO not in pagina.alertas


def test_erro_em_get_cdrawings_nao_derruba_pagina(tmp_path, caplog):
    with pymupdf.open(stream=_pagina_com_linhas(80, texto=TEXTO_CURTO), filetype="pdf") as doc:
        dec = analisar_pagina(doc, _PaginaQueFalhaEmDesenhos(doc[0]))
    assert dec.decisao == "nativo", dec.motivos
    assert dec.caracteres == 40
    assert dec.texto_nativo == TEXTO_CURTO
    assert (dec.desenhos_vetoriais, dec.desenhos_com_curva) == (0, 0)
    registros = [r for r in caplog.records if "get_cdrawings" in r.getMessage() or "desenhos" in r.getMessage()]
    assert registros, "o motivo da falha tem de ir para o log"
    assert all(TEXTO_CURTO not in r.getMessage() for r in caplog.records)


def test_erro_em_get_cdrawings_pela_leitura_do_pdf_nao_vira_erro_na_pagina(tmp_path, monkeypatch):
    original = pymupdf.Page.get_cdrawings

    def falha(self, *args, **kwargs):
        raise RuntimeError("falha simulada em get_cdrawings")

    monkeypatch.setattr(pymupdf.Page, "get_cdrawings", falha)
    try:
        arq = _gravar(tmp_path, "erro_desenhos.pdf", _pagina_com_linhas(80, texto=TEXTO_CURTO))
        doc = ler_pdf(arq, ConfigLeituraPdf())
    finally:
        monkeypatch.setattr(pymupdf.Page, "get_cdrawings", original)
    codigos = [item["codigo"] for item in doc.metadados["paginas_nao_lidas"]]
    assert "erro_na_pagina" not in codigos
    assert doc.paginas and doc.paginas[0].origem == "nativo"
