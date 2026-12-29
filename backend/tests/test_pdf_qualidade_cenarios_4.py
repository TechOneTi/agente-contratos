from pathlib import Path

import pymupdf

from app.leitura.pdf_qualidade import (
    ALERTA_PAGINA_VAZIA,
    MOTIVO_TYPE3,
    _valor_do_pdf,
    analisar_documento,
    analisar_pagina,
    bloco_formulario,
)

FIXTURES = Path(__file__).parent / "fixtures" / "leitura"

TEXTO_T1 = b"BT /F1 10 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
GLIFO = b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"
CONTEUDO_LIXO = b"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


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


def _type3(nome: bytes | None = None, base: bytes | None = None) -> bytes:
    cabeca = b"<< /Type /Font /Subtype /Type3"
    if nome is not None:
        cabeca += b" /Name /" + nome
    if base is not None:
        cabeca += b" /BaseFont /" + base
    return cabeca + (
        b" /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] /CharProcs << /a 7 0 R >> "
        b"/Encoding << /Type /Encoding /Differences [97 /a] >> /FirstChar 97 /LastChar 97 /Widths [1000] "
        b"/Resources << >> >>"
    )


def _pagina_t1_e_t3(
    chave_t3: bytes,
    t3: bytes,
    base_t1: bytes = b"Helvetica",
    usa_t3: bool = True,
    chave_t1: bytes = b"F1",
) -> bytes:
    conteudo = TEXTO_T1
    if usa_t3:
        conteudo += b" BT /" + chave_t3 + b" 40 Tf 50 500 Td (" + CONTEUDO_LIXO + b") Tj ET"
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /" + chave_t1 + b" 5 0 R /" + chave_t3 + b" 6 0 R >> >> >>",
        _stream(conteudo),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /" + base_t1 + b" >>",
        t3,
        _stream(GLIFO),
    ])


def test_type3_usada_com_nome_igual_a_type1_usada_vai_para_ocr():
    dados = _pagina_t1_e_t3(b"Helvetica", _type3(nome=b"Helvetica"), base_t1=b"Helvetica", chave_t1=b"F1")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode} Type3 usada"
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"
    assert MOTIVO_TYPE3 in dec.motivos


def test_type3_usada_com_chave_igual_a_type1_usada_sem_nome_vai_para_ocr():
    dados = _pagina_t1_e_t3(b"Helvetica", _type3(), base_t1=b"Helvetica", chave_t1=b"F1")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"
    assert MOTIVO_TYPE3 in dec.motivos


def test_type3_usada_com_name_sem_colisao_vai_para_ocr():
    dados = _pagina_t1_e_t3(b"FT3", _type3(nome=b"FT3", base=b"MinhaT3"), base_t1=b"Times-Roman")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_type3_com_name_e_basefont_igual_a_type1_usada_vai_para_ocr():
    dados = _pagina_t1_e_t3(b"FT3", _type3(nome=b"FT3", base=b"Helvetica"), base_t1=b"Helvetica", chave_t1=b"F1")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr"


def test_type3_nao_usada_com_name_igual_a_type1_usada_continua_nativo():
    dados = _pagina_t1_e_t3(b"Helvetica", _type3(nome=b"Helvetica"), base_t1=b"Helvetica", usa_t3=False)
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_fixture_versionada_type3_vira_ocr():
    with pymupdf.open(FIXTURES / "type3_sem_tounicode.pdf") as doc:
        decisoes = analisar_documento(doc)
    assert [d.decisao for d in decisoes] == ["ocr"]
    assert MOTIVO_TYPE3 in decisoes[0].motivos
    assert decisoes[0].texto_nativo == ""


def _pagina_com_listbox(parent: bytes) -> bytes:
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
        _stream(TEXTO_T1),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /FT /Ch /Ff 2097152 /T (Lista) /Parent " + parent
        + b" /Opt [(a)] /Type /Annot /Subtype /Widget /Rect [50 600 300 620] /P 3 0 R /F 4 >>",
        b"<< /Type /Font >>",
    ])


def test_parent_fora_da_faixa_nao_levanta_e_vira_sem_valor():
    for parent in (b"99999 0 R", b"0 0 R", b"-3 0 R", b"42", b"(x)"):
        with abrir(_pagina_com_listbox(parent)) as doc:
            decisoes = analisar_documento(doc)
            bloco = bloco_formulario(doc[0])
        assert [d.decisao for d in decisoes] == ["nativo"], parent
        assert bloco is None, (parent, bloco)


def test_valor_do_pdf_com_parent_que_aponta_para_si_nao_trava():
    dados = _pagina_com_listbox(b"6 0 R")
    with abrir(dados) as doc:
        class _Widget:
            xref = 6

        assert _valor_do_pdf(doc[0], _Widget()) == []
