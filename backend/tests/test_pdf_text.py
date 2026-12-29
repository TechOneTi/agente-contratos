from mock_oracle.app import PARAGRAFO_PADRAO, _pdf_escaneado, _pdf_texto
from app.pdf_text import eh_pdf, extrair_texto, normalizar_espacos


def test_pdf_com_texto_fica_ok(tmp_path):
    arq = tmp_path / "texto.pdf"
    arq.write_bytes(_pdf_texto("TÍTULO", [[PARAGRAFO_PADRAO, "Reajuste pelo IPCA."], [PARAGRAFO_PADRAO]]))
    r = extrair_texto(arq)
    assert r.status == "ok"
    assert r.paginas == 2
    assert "IPCA" in r.texto
    assert "--- Página 2 ---" in r.texto


def test_pdf_escaneado_precisa_ocr(tmp_path):
    arq = tmp_path / "escaneado.pdf"
    arq.write_bytes(_pdf_escaneado("ESCANEADO"))
    r = extrair_texto(arq)
    assert r.status == "vazio_precisa_ocr"
    assert r.paginas == 2


def test_pouco_texto_por_pagina_precisa_ocr(tmp_path):
    arq = tmp_path / "carimbo.pdf"
    arq.write_bytes(_pdf_texto("Assinado", [["ok"]]))
    assert extrair_texto(arq).status == "vazio_precisa_ocr"


def test_arquivo_invalido_vira_erro(tmp_path):
    arq = tmp_path / "quebrado.pdf"
    arq.write_bytes(b"isto nao e um pdf")
    r = extrair_texto(arq)
    assert r.status == "erro" and r.erro


def test_normalizar_espacos():
    assert normalizar_espacos("a   b\t\tc  \r\n\n\n\n d ") == "a b c\n\nd"


def test_eh_pdf():
    assert eh_pdf("x.PDF", None)
    assert eh_pdf("sem_extensao", "application/pdf")
    assert not eh_pdf("planilha.xlsx", "application/vnd.ms-excel")


import pymupdf  # noqa: E402

from app.pdf_text import (  # noqa: E402
    STATUS_NAO_LIDOS, classificar_nao_pdf, medir_legibilidade, remover_controle, texto_ilegivel,
)


def _pdf_com_texto_cru(texto: str, paginas: int = 2) -> bytes:
    doc = pymupdf.open()
    for _ in range(paginas):
        doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), texto, fontsize=9, fontname="helv")
    dados = doc.tobytes()
    doc.close()
    return dados


def test_glifos_sem_sentido_ficam_ilegiveis(tmp_path):
    import random

    rnd = random.Random(7)
    lixo = " ".join("".join(rnd.choice("bcdfghjklmnpqrstvwxzBCDFGHJ") for _ in range(rnd.randint(3, 8)))
                    for _ in range(400))
    arq = tmp_path / "lixo.pdf"
    arq.write_bytes(_pdf_com_texto_cru(lixo))
    r = extrair_texto(arq)
    assert r.status == "ilegivel_precisa_ocr"
    assert r.paginas == 2


def test_texto_com_caracteres_de_controle_e_ilegivel():
    bruto = ("\x01\x02\x03ab\x04 " * 300)
    legivel, _, _ = medir_legibilidade(bruto)
    assert legivel < 0.85
    assert texto_ilegivel(bruto)


def test_controle_removido_antes_de_gravar():
    assert remover_controle("a\x00b\x1fc\nd\te�") == "abc\nd\te"


def test_texto_normal_continua_ok(tmp_path):
    arq = tmp_path / "normal.pdf"
    arq.write_bytes(_pdf_texto("CONTRATO", [[PARAGRAFO_PADRAO] * 3]))
    r = extrair_texto(arq)
    assert r.status == "ok"
    assert "\x00" not in r.texto
    assert not texto_ilegivel(r.texto)


def test_contrato_em_ingles_nao_e_ilegivel():
    texto = ("This agreement shall be governed by the laws of the State and the parties agree to the "
             "terms of payment set forth in this document. ") * 10
    assert not texto_ilegivel(texto)


def test_imagem_e_outros_tipos():
    assert classificar_nao_pdf("Reajuste 12-2021.PNG", "image/png").status == "imagem_precisa_ocr"
    assert classificar_nao_pdf("foto.jpg", None).status == "imagem_precisa_ocr"
    assert classificar_nao_pdf("planilha.xlsx", "application/vnd.ms-excel").status == "nao_suportado"
    assert {"imagem_precisa_ocr", "ilegivel_precisa_ocr", "nao_suportado"} <= STATUS_NAO_LIDOS
