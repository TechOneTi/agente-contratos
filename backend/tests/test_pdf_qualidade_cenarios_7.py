import pymupdf
import pytest

from app.leitura.pdf_qualidade import MOTIVO_TYPE3, analisar_documento, analisar_pagina

TEXTO_NORMAL = b"BT /F1 10 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
GLIFO = b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"
TYPE3 = (
    b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
    b"/CharProcs << /a 7 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> "
    b"/FirstChar 97 /LastChar 97 /Widths [1000] /Resources << >> >>"
)
TRECHO_USO = b" BT /{chave} 40 Tf 50 500 Td (aaaaaaaaaaaaaaaaaaaa) Tj ET"

FORMAS = {
    "bytes_altos_ff_fe": b"\xff\xfe",
    "byte_isolado_80": b"#80",
    "utf8_truncado_c3": b"F#C3",
    "utf8_valido_c3a7": b"F#C3#A7",
    "cesu_surrogate_ed_a0_80": b"F#ED#A0#80",
    "emoji_utf8_f09f9880": b"F#F0#9F#98#80",
    "nul_escapado": b"F#00X",
    "bom_utf16_fe_ff": b"#FE#FF",
    "mistura_latin1_e_ascii": b"Fo\xe7a#20x",
    "cesu_cru_ed_a0_80": b"F\xed\xa0\x80",
    "utf8_cru_f09f9880": b"F\xf0\x9f\x98\x80",
    "utf8_cru_c3a7": b"Fo\xc3\xa7a",
}


def abrir(dados: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=dados, filetype="pdf")


def _stream(conteudo: bytes) -> bytes:
    return b"<< /Length %d >>" % len(conteudo) + b"\nstream\n" + conteudo + b"\nendstream"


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


def _type3_com_nome(nome: bytes) -> bytes:
    return TYPE3.replace(b"/Subtype /Type3", b"/Subtype /Type3 /Name /" + nome)


def _pagina(chave_t3: bytes, conteudo: bytes, t3: bytes, base_t1: bytes) -> bytes:
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /" + chave_t3 + b" 6 0 R >> >> >>",
        _stream(conteudo),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /" + base_t1 + b" >>",
        t3,
        _stream(GLIFO),
    ])


def _uso(chave: bytes) -> bytes:
    return TEXTO_NORMAL + TRECHO_USO.replace(b"{chave}", chave)


@pytest.mark.parametrize("nome", list(FORMAS.values()), ids=list(FORMAS.keys()))
def test_forma_de_nome_ambigua_usada_nao_levanta_e_vai_para_ocr(nome):
    dados = _pagina(nome, _uso(nome), _type3_com_nome(nome), base_t1=nome)
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert MOTIVO_TYPE3 in dec.motivos, f"motivos={dec.motivos} contou={dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr"


@pytest.mark.parametrize("nome", list(FORMAS.values()), ids=list(FORMAS.keys()))
def test_forma_de_nome_ambigua_nao_usada_nao_levanta_e_fica_nativo(nome):
    dados = _pagina(nome, TEXTO_NORMAL, _type3_com_nome(nome), base_t1=nome)
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


@pytest.mark.parametrize("nome", list(FORMAS.values()), ids=list(FORMAS.keys()))
def test_forma_de_nome_so_no_name_da_type3_nao_levanta(nome):
    dados = _pagina(b"Outra", _uso(b"Outra"), _type3_com_nome(nome), base_t1=nome)
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao in ("nativo", "ocr")


def test_chave_vazia_nao_levanta():
    dados = _pagina(b"", TEXTO_NORMAL, _type3_com_nome(b"X"), base_t1=b"")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao in ("nativo", "ocr")


def test_chave_vazia_ambigua_usada_nao_levanta():
    dados = _pagina(b"", TEXTO_NORMAL + b" BT / 40 Tf 50 500 Td (aaaa) Tj ET", _type3_com_nome(b"X"), base_t1=b"X")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao in ("nativo", "ocr")


def test_documento_com_varias_formas_nao_levanta():
    paginas = [
        _pagina(nome, _uso(nome), _type3_com_nome(nome), base_t1=nome) for nome in FORMAS.values()
    ]
    for dados in paginas:
        with abrir(dados) as doc:
            decisoes = analisar_documento(doc)
            assert len(decisoes) == 1
            assert decisoes[0].decisao == "ocr"
