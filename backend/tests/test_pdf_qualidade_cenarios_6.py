import pymupdf

from app.leitura.pdf_qualidade import MOTIVO_TYPE3, analisar_documento, analisar_pagina
TEXTO_NORMAL = b"BT /F1 10 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
GLIFO = b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"
TYPE3 = (
    b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
    b"/CharProcs << /a 7 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> "
    b"/FirstChar 97 /LastChar 97 /Widths [1000] /Resources << >> >>"
)


def abrir(dados: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=dados, filetype="pdf")


def _stream(conteudo: bytes, extra: bytes = b"") -> bytes:
    cabeca = b"<< " + extra + b" /Length %d >>" % len(conteudo) if extra else b"<< /Length %d >>" % len(conteudo)
    return cabeca + b"\nstream\n" + conteudo + b"\nendstream"


def _form(conteudo: bytes, extra_res: bytes = b"") -> bytes:
    return _stream(
        conteudo,
        b"/Type /XObject /Subtype /Form /BBox [0 0 595 842] /Resources << " + extra_res + b" >>",
    )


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


def _pagina(chave_t3: bytes, conteudo: bytes, t3: bytes, base_t1: bytes = b"Helvetica",
            objetos_extra: list[bytes] | None = None, res_extra: bytes = b"") -> bytes:
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /" + chave_t3 + b" 6 0 R >> " + res_extra + b" >> >>",
        _stream(conteudo),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /" + base_t1 + b" >>",
        t3,
        _stream(GLIFO),
    ] + (objetos_extra or []))


TRECHO_USO = b" BT /{chave} 40 Tf 50 500 Td (aaaaaaaaaaaaaaaaaaaa) Tj ET"


def _uso(chave: bytes) -> bytes:
    return TEXTO_NORMAL + TRECHO_USO.replace(b"{chave}", chave)


def test_nome_latin1_cru_ambiguo_nao_derruba_a_analise():
    chave = b"F\xf3nt"
    dados = _pagina(chave, _uso(chave), _type3_com_nome(chave), base_t1=chave)
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"
    assert MOTIVO_TYPE3 in dec.motivos


def test_nome_latin1_cru_ambiguo_nao_usado_nao_derruba_a_analise():
    chave = b"F\xf3nt"
    dados = _pagina(chave, TEXTO_NORMAL, _type3_com_nome(chave), base_t1=chave)
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_fixture_versionada_type3_continua_ocr():
    with open("tests/fixtures/leitura/type3_sem_tounicode.pdf", "rb") as arquivo:
        dados = arquivo.read()
    with abrir(dados) as doc:
        decisoes = analisar_documento(doc)
    assert [d.decisao for d in decisoes] == ["ocr"]
    assert MOTIVO_TYPE3 in decisoes[0].motivos


def test_prefixo_ambiguo_ft30_nao_conta_com_ft3_nao_usada():
    conteudo = TEXTO_NORMAL + b" BT /FT30 40 Tf 50 500 Td (aaaa) Tj ET"
    dados = _pagina(b"FT3", conteudo, _type3_com_nome(b"FT3"), base_t1=b"FT3")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_prefixo_ambiguo_ft3_usada_conta():
    dados = _pagina(b"FT3", _uso(b"FT3"), _type3_com_nome(b"FT3"), base_t1=b"FT3")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr"


def test_tf_com_tab_e_cr_entre_operandos_conta():
    conteudo = TEXTO_NORMAL + b" BT /Helvetica\t40\r\nTf 50 500 Td (aaaa) Tj ET"
    dados = _pagina(b"Helvetica", conteudo, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_xobject_aninhado_so_com_tf_no_interno_conta():
    interno = _form(b" BT /Helvetica 40 Tf 50 500 Td (aaaa) Tj ET", extra_res=b"/Font << /Helvetica 6 0 R >>")
    externo = _form(b" q /X2 Do Q", extra_res=b"/XObject << /X2 9 0 R >>")
    dados = _pagina(
        b"Helvetica", TEXTO_NORMAL + b" q /X1 Do Q", _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
        objetos_extra=[externo, interno], res_extra=b"/XObject << /X1 8 0 R >>",
    )
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_hash_seguido_de_nao_hex_ambiguo_usado_vai_para_ocr():
    dados = _pagina(b"F#zz", _uso(b"F#zz"), _type3_com_nome(b"F#zz"), base_t1=b"F#zz")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_hash_um_digito_ambiguo_usado_vai_para_ocr():
    dados = _pagina(b"F#2X", _uso(b"F#2X"), _type3_com_nome(b"F#2X"), base_t1=b"F#2X")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_hash_23_ambiguo_usado_vai_para_ocr():
    dados = _pagina(b"F#23X", _uso(b"F#23X"), _type3_com_nome(b"F#23X"), base_t1=b"F#23X")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_hash_2f_ambiguo_usado_vai_para_ocr():
    dados = _pagina(b"F#2FX", _uso(b"F#2FX"), _type3_com_nome(b"F#2FX"), base_t1=b"F#2FX")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_hash_ambiguo_nao_usado_com_outra_chave_fica_nativo():
    conteudo = TEXTO_NORMAL + b" BT /F#20Y 40 Tf 50 500 Td (aaaa) Tj ET"
    dados = _pagina(b"F#20X", conteudo, _type3_com_nome(b"F#20X"), base_t1=b"F#20X")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_contents_em_array_com_tf_na_segunda_stream_conta():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents [4 0 R 7 0 R] "
        b"/Resources << /Font << /F1 5 0 R /Helvetica 6 0 R >> >> >>",
        _stream(TEXTO_NORMAL),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _type3_com_nome(b"Helvetica"),
        _stream(b" BT /Helvetica 40 Tf 50 500 Td (aaaaaaaaaaaaaaaa) Tj ET"),
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_nenhuma_chamada_de_ocr_nos_casos_novos(monkeypatch):
    import os
    import subprocess

    def proibido(*_args, **_kwargs):
        raise AssertionError("a análise de qualidade não pode chamar OCR")

    monkeypatch.setattr(subprocess, "run", proibido)
    monkeypatch.setattr(subprocess, "Popen", proibido)
    monkeypatch.setattr(os, "system", proibido)
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", proibido)
    casos = [
        _pagina(b"F#2X", _uso(b"F#2X"), _type3_com_nome(b"F#2X"), base_t1=b"F#2X"),
        _pagina(b"F#2FX", _uso(b"F#2FX"), _type3_com_nome(b"F#2FX"), base_t1=b"F#2FX"),
    ]
    for dados in casos:
        with abrir(dados) as doc:
            assert analisar_documento(doc)
