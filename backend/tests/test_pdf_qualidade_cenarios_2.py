import subprocess
import os

import pymupdf

from app.leitura.pdf_qualidade import (
    ALERTA_PAGINA_VAZIA,
    MOTIVO_TYPE3,
    analisar_documento,
    analisar_pagina,
    bloco_formulario,
)
from tests import pdfs_sinteticos as sint

TEXTO_NORMAL = (
    b"BT /F1 10 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
)
TYPE3_SEM_TOUNICODE = (
    b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
    b"/CharProcs << /a 7 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> "
    b"/FirstChar 97 /LastChar 97 /Widths [1000] /Resources << >> >>"
)
TYPE3_COM_NOME = TYPE3_SEM_TOUNICODE.replace(b"/Subtype /Type3", b"/Subtype /Type3 /Name /FT3 /BaseFont /MinhaT3")
GLIFO = b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"


def abrir(dados: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=dados, filetype="pdf")


def _stream(conteudo: bytes) -> bytes:
    return b"<< /Length %d >>\nstream\n" % len(conteudo) + conteudo + b"\nendstream"


def _pdf_cru(objetos: list[bytes]) -> bytes:
    corpo = b"%PDF-1.7\n"
    deslocamentos = []
    for numero, objeto in enumerate(objetos, start=1):
        deslocamentos.append(len(corpo))
        corpo += f"{numero} 0 obj\n".encode() + objeto + b"\nendobj\n"
    posicao_xref = len(corpo)
    corpo += f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode()
    for deslocamento in deslocamentos:
        corpo += f"{deslocamento:010d} 00000 n \n".encode()
    corpo += f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{posicao_xref}\n%%EOF\n".encode()
    return corpo


def _pagina_com_type3(conteudo: bytes, extra_fontes: bytes = b"", fonte_t3: bytes = TYPE3_SEM_TOUNICODE) -> bytes:
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /FT3 6 0 R " + extra_fontes + b" >> >> >>",
        _stream(conteudo),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        fonte_t3,
        _stream(GLIFO),
    ])


TEXTO_TYPE3 = b" BT /FT3 40 Tf 50 500 Td (a) Tj ET"


def test_type3_usada_so_em_parte_da_pagina_vira_ocr():
    with abrir(_pagina_com_type3(TEXTO_NORMAL + TEXTO_TYPE3)) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr"
    assert dec.motivos == [MOTIVO_TYPE3]


def test_type3_so_listada_com_tf_sem_mostrar_texto_nao_conta():
    with abrir(_pagina_com_type3(TEXTO_NORMAL + b" BT /FT3 40 Tf ET")) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo"
    assert dec.motivos == []


def test_type3_usada_sem_nenhum_texto_nativo_vira_ocr_sem_alerta_de_vazia():
    with abrir(_pagina_com_type3(b"BT /FT3 40 Tf 50 500 Td (a) Tj ET")) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr"
    assert dec.motivos == [MOTIVO_TYPE3]
    assert ALERTA_PAGINA_VAZIA not in dec.alertas


def test_type3_usada_dentro_de_form_xobject_conta():
    form = _stream(b" BT /FT3 40 Tf 50 500 Td (a) Tj ET").replace(
        b"<< /Length",
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 595 842] /Resources << /Font << /FT3 6 0 R >> >> /Length",
        1,
    )
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /FT3 6 0 R >> /XObject << /X1 8 0 R >> >> >>",
        _stream(TEXTO_NORMAL + b" q /X1 Do Q"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        TYPE3_SEM_TOUNICODE,
        _stream(GLIFO),
        form,
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr"


def test_duas_paginas_compartilham_type3_so_a_que_usa_vai_para_ocr():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 8 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /FT3 6 0 R >> >> >>",
        _stream(TEXTO_NORMAL + TEXTO_TYPE3),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        TYPE3_SEM_TOUNICODE,
        _stream(GLIFO),
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 9 0 R "
        b"/Resources << /Font << /F1 5 0 R /FT3 6 0 R >> >> >>",
        _stream(TEXTO_NORMAL),
    ])
    with abrir(dados) as doc:
        dec = analisar_documento(doc)
    assert [(d.numero, d.decisao) for d in dec] == [(1, "ocr"), (2, "nativo")]
    assert dec[1].motivos == []


def test_type3_com_nome_usada_vira_ocr():
    with abrir(_pagina_com_type3(TEXTO_NORMAL + TEXTO_TYPE3, fonte_t3=TYPE3_COM_NOME)) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"fontes contadas={dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr"
    assert MOTIVO_TYPE3 in dec.motivos


def test_texttrace_em_pagina_so_imagem_e_em_branco_nao_quebra():
    doc = pymupdf.open()
    doc.new_page()
    pagina = doc.new_page()
    pagina.insert_image(pagina.rect, stream=sint._png_cor((200, 200, 200)), keep_proportion=False)
    with abrir(doc.tobytes()) as reaberto:
        assert reaberto[0].get_texttrace() == []
        decisoes = analisar_documento(reaberto)
    assert [d.decisao for d in decisoes] == ["nativo", "ocr"]
    assert ALERTA_PAGINA_VAZIA in decisoes[0].alertas
    assert MOTIVO_TYPE3 not in decisoes[1].motivos


def _listbox(valor: bytes, ff: int = 2097152) -> bytes:
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
        _stream(TEXTO_NORMAL),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Ch /Ff %d /T (Lista) /V " % ff + valor +
        b" /Opt [(Item um) (Item dois)] /Rect [50 600 300 620] /P 3 0 R /F 4 /DA (/Helv 10 Tf 0 g) >>",
    ])


def test_listbox_escapes_de_parenteses_e_barra_preservados():
    with abrir(_listbox(b"[(Item \\(um\\)) (Caminho\\\\final)]")) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Item (um), Caminho\\final"


def test_listbox_multi_com_um_so_item_nao_vira_virgula():
    with abrir(_listbox(b"[(Unico)]")) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Unico"


def test_listbox_item_tem_espacos_das_bordas_removidos():
    with abrir(_listbox(b"[(  Item  com   espacos  )]")) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Item  com   espacos"


def test_listbox_escape_octal_com_acento_nao_vira_digitos():
    with abrir(_listbox(b"[(Presta\\347\\343o) (Item)]")) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Prestação, Item"


def test_listbox_utf16_com_acento_nao_some():
    valor_hex = "<FEFF00D3" + "0072" + "0067" + "00E3" + "006F>"
    with abrir(_listbox(f"[{valor_hex} (Item)]".encode("ascii"))) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Órgão, Item"


def test_listbox_utf16_sem_item_ascii_nao_some():
    valor_hex = "<FEFF00D3" + "0072" + "0067" + "00E3" + "006F>"
    with abrir(_listbox(f"[{valor_hex}]".encode("ascii"))) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Órgão"


def test_nenhuma_chamada_de_ocr_nos_casos_novos(monkeypatch):
    def proibido(*_args, **_kwargs):
        raise AssertionError("a análise de qualidade não pode chamar OCR")

    monkeypatch.setattr(subprocess, "run", proibido)
    monkeypatch.setattr(subprocess, "Popen", proibido)
    monkeypatch.setattr(os, "system", proibido)
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", proibido)
    casos = [
        _pagina_com_type3(TEXTO_NORMAL + TEXTO_TYPE3),
        _pagina_com_type3(TEXTO_NORMAL + TEXTO_TYPE3, fonte_t3=TYPE3_COM_NOME),
        _listbox(b"[(Presta\\351\\343o) (Item)]"),
    ]
    for dados in casos:
        with abrir(dados) as doc:
            assert analisar_documento(doc)
