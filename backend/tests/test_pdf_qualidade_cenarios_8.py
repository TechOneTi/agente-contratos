import pymupdf

from app.leitura.pdf_qualidade import MOTIVO_TYPE3, analisar_documento, analisar_pagina

TEXTO_NORMAL = b"BT /F1 12 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
USO_TYPE3 = b"BT /F3 40 Tf 50 500 Td (aaaaaaaaaaaaaaaaaaaaaa) Tj ET"
GLIFO = b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"
TYPE3_DIRETA = (
    b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
    b"/CharProcs << /a 7 0 R >> /Encoding << /Differences [97 /a] >> /FirstChar 97 /LastChar 97 "
    b"/Widths [1000] /Resources << >> >>"
)


def abrir(dados: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=dados, filetype="pdf")


def _stream(conteudo: bytes, extra: bytes = b"") -> bytes:
    return b"<< /Length %d %s >>\nstream\n" % (len(conteudo), extra) + conteudo + b"\nendstream"


def _pdf(objetos: list[bytes]) -> bytes:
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


CATALOGO = b"<< /Type /Catalog /Pages 2 0 R >>"
PAGINAS = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"


def _pagina_com_recurso_direto(uso: bytes) -> bytes:
    return _pdf([
        CATALOGO,
        PAGINAS,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F3 " + TYPE3_DIRETA + b" >> >> >>",
        _stream(uso),
        b"null",
        b"null",
        _stream(GLIFO),
    ])


def test_type3_direta_usada_nao_levanta_e_vai_para_ocr():
    with abrir(_pagina_com_recurso_direto(USO_TYPE3)) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert MOTIVO_TYPE3 in dec.motivos
    assert dec.decisao == "ocr"


def test_type3_direta_nao_usada_nao_levanta_e_fica_nativo():
    with abrir(_pagina_com_recurso_direto(TEXTO_NORMAL)) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo"


def test_documento_com_type3_direta_nao_derruba_as_outras_paginas():
    dados = _pdf([
        CATALOGO,
        b"<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << >> >>",
        _stream(TEXTO_NORMAL),
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 6 0 R "
        b"/Resources << /Font << /F3 " + TYPE3_DIRETA + b" >> >> >>",
        _stream(USO_TYPE3),
        _stream(GLIFO),
    ])
    with abrir(dados) as doc:
        decisoes = analisar_documento(doc)
    assert [d.decisao for d in decisoes] == ["nativo", "ocr"]


def test_type3_direta_dentro_de_xobject_usada_nao_levanta():
    xobjeto = (
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 595 842] /Resources << /Font << /F3 " + TYPE3_DIRETA +
        b" >> >> /Length %d >>\nstream\n" % len(USO_TYPE3) + USO_TYPE3 + b"\nendstream"
    )
    dados = _pdf([
        CATALOGO,
        PAGINAS,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /XObject << /X1 6 0 R >> >> >>",
        _stream(b"q /X1 Do Q"),
        b"null",
        xobjeto,
        _stream(GLIFO),
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr"
    assert MOTIVO_TYPE3 in dec.motivos


def test_widget_direto_com_valor_array_nao_levanta():
    dados = _pdf([
        CATALOGO,
        PAGINAS,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << >> /Annots ["
        b"<< /Type /Annot /Subtype /Widget /FT /Ch /Ff 2097152 /T (Lista) /V [(Item um) (Item dois)] "
        b"/Rect [10 10 100 40] >>] >> >>",
        _stream(TEXTO_NORMAL),
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "nativo"


def test_widget_direto_com_pai_nao_levanta():
    dados = _pdf([
        CATALOGO,
        PAGINAS,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << >> /Annots ["
        b"<< /Type /Annot /Subtype /Widget /Parent 5 0 R /Rect [10 10 100 40] >>] >> >>",
        _stream(TEXTO_NORMAL),
        b"<< /FT /Ch /Ff 2097152 /T (Lista) /V [(Pai um)] >>",
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "nativo"
