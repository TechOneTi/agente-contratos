import subprocess
import os

import pymupdf
import pytest

from app.leitura.pdf_qualidade import (
    ALERTA_PAGINA_VAZIA,
    MOTIVO_TYPE3,
    analisar_documento,
    analisar_pagina,
)

TEXTO_NORMAL = b"BT /F1 10 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
GLIFO = b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"
TYPE3 = (
    b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
    b"/CharProcs << /a 7 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> "
    b"/FirstChar 97 /LastChar 97 /Widths [1000] /Resources << >> >>"
)
XOBJECT_QUEBRADO = (
    b"<< /Type /XObject /Subtype /Form /BBox [0 0 595 842] /Filter /FlateDecode /Length 12 >>\n"
    b"stream\nXXXXXXXXXXXX\nendstream"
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


def _pagina(
    chave_t3: bytes,
    conteudo: bytes,
    t3: bytes,
    base_t1: bytes = b"Helvetica",
    objetos_extra: list[bytes] | None = None,
    res_extra: bytes = b"",
    pagina_chama_xobject: bool = False,
) -> bytes:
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


def test_a_type3_usada_com_nome_igual_a_type1_usada_vai_para_ocr():
    conteudo = TEXTO_NORMAL + b" BT /FT3 40 Tf 50 500 Td (aaaaaaaaaaaaaaaa) Tj ET"
    dados = _pagina(b"FT3", conteudo, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"
    assert dec.motivos == [MOTIVO_TYPE3]
    assert dec.texto_nativo == ""


def test_type3_ambigua_usada_so_em_xobject_vai_para_ocr():
    form = _form(b" BT /FT3 40 Tf 50 500 Td (aaaa) Tj ET", extra_res=b"/Font << /FT3 6 0 R >>")
    dados = _pagina(
        b"FT3", TEXTO_NORMAL + b" q /X1 Do Q", _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
        objetos_extra=[form], res_extra=b"/XObject << /X1 8 0 R >>",
    )
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_type3_ambigua_usada_em_xobject_aninhado_vai_para_ocr():
    interno = _form(b" BT /Helvetica 40 Tf 50 500 Td (aaaa) Tj ET", extra_res=b"/Font << /Helvetica 6 0 R >>")
    externo = _form(b" q /X2 Do Q", extra_res=b"/XObject << /X2 9 0 R >>")
    dados = _pagina(
        b"Helvetica", TEXTO_NORMAL + b" q /X1 Do Q", _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
        objetos_extra=[externo, interno], res_extra=b"/XObject << /X1 8 0 R >>",
    )
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr"


@pytest.mark.xfail(
    strict=True,
    reason="Limitação aceita: XObject não chamado conta; erro só no sentido de OCR a mais",
)
def test_xobject_nao_chamado_com_tf_da_type3_nao_manda_para_ocr():
    nao_chamado = _form(b" BT /Helvetica 40 Tf 50 500 Td (aaaa) Tj ET")
    dados = _pagina(
        b"Helvetica", TEXTO_NORMAL, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
        objetos_extra=[nao_chamado], res_extra=b"/XObject << /X1 8 0 R >>",
    )
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0, f"contou {dec.fontes_type3_sem_unicode} Type3 não usada"
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_chave_com_hash20_nao_ambigua_usada_vai_para_ocr():
    conteudo = TEXTO_NORMAL + b" BT /F#20X 40 Tf 50 500 Td (aaaa) Tj ET"
    dados = _pagina(b"F#20X", conteudo, _type3_com_nome(b"F#20X"), base_t1=b"Helvetica")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode}"
    assert dec.decisao == "ocr"


def test_chave_com_hash20_ambigua_usada_vai_para_ocr():
    conteudo = TEXTO_NORMAL + b" BT /F#20X 40 Tf 50 500 Td (aaaaaaaaaaaaaaaa) Tj ET"
    dados = _pagina(b"F#20X", conteudo, _type3_com_nome(b"Sp#20X"), base_t1=b"Sp#20X")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode} Type3 usada"
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_chave_com_acento_ambigua_usada_vai_para_ocr():
    chave = "Fónt".encode("utf-8")
    conteudo = TEXTO_NORMAL + " BT /Fónt 40 Tf 50 500 Td (aaaaaaaaaaaaaaaa) Tj ET".encode("utf-8")
    dados = _pagina(chave, conteudo, _type3_com_nome(chave), base_t1=chave)
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1, f"contou {dec.fontes_type3_sem_unicode} Type3 usada"
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_chave_com_ponto_ambigua_usada_vai_para_ocr():
    conteudo = TEXTO_NORMAL + b" BT /F.1 40 Tf 50 500 Td (aaaa) Tj ET"
    dados = _pagina(b"F.1", conteudo, _type3_com_nome(b"Sp.X"), base_t1=b"Sp.X")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr"


def test_chave_com_ponto_ambigua_nao_usada_fica_nativo():
    dados = _pagina(b"F.1", TEXTO_NORMAL, _type3_com_nome(b"Sp.X"), base_t1=b"Sp.X")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_tamanho_negativo_e_decimal_no_tf_contam():
    for tamanho in (b"-40", b"12.5", b"+.5"):
        conteudo = TEXTO_NORMAL + b" BT /Helvetica " + tamanho + b" Tf 50 500 Td (aaaa) Tj ET"
        dados = _pagina(b"Helvetica", conteudo, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica")
        with abrir(dados) as doc:
            dec = analisar_pagina(doc, doc[0])
        assert dec.decisao == "ocr", (tamanho, dec.motivos)


def test_tf_com_quebra_de_linha_entre_os_operandos_conta():
    conteudo = TEXTO_NORMAL + b" BT /Helvetica\n40\nTf 50 500 Td (aaaa) Tj ET"
    dados = _pagina(b"Helvetica", conteudo, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_chave_prefixo_de_outra_nao_conta():
    conteudo = TEXTO_NORMAL + b" BT /FT30 40 Tf 50 500 Td (aaaa) Tj ET"
    dados = _pagina(b"FT3", conteudo, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica")
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_xobject_quebrado_nao_derruba_e_uso_direto_conta():
    conteudo = TEXTO_NORMAL + b" BT /FT3 40 Tf 50 500 Td (aaaa) Tj ET q /X1 Do Q"
    dados = _pagina(
        b"FT3", conteudo, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
        objetos_extra=[XOBJECT_QUEBRADO], res_extra=b"/XObject << /X1 8 0 R >>",
    )
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "ocr", f"motivos={dec.motivos}"


def test_xobject_inexistente_e_que_nao_e_stream_nao_derrubam():
    casos = (
        ([], b"99 0 R"),
        ([b"42"], b"8 0 R"),
    )
    for objetos_extra, alvo in casos:
        dados = _pagina(
            b"FT3", TEXTO_NORMAL + b" q /X1 Do Q", _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
            objetos_extra=objetos_extra, res_extra=b"/XObject << /X1 " + alvo + b" >>",
        )
        with abrir(dados) as doc:
            dec = analisar_pagina(doc, doc[0])
        assert dec.fontes_type3_sem_unicode == 0, (alvo, dec.motivos)
        assert dec.decisao == "nativo", (alvo, dec.motivos)


def test_pagina_sem_contents_com_type3_nos_recursos_fica_vazia_sem_erro():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R /FT3 6 0 R >> >> >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _type3_com_nome(b"Helvetica"),
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"
    assert dec.fontes_type3_sem_unicode == 0
    assert ALERTA_PAGINA_VAZIA in dec.alertas


def test_ambigua_usada_com_xobject_quebrado_na_mesma_pagina_vai_para_ocr():
    conteudo = TEXTO_NORMAL + b" BT /FT3 40 Tf 50 500 Td (aaaa) Tj ET q /X1 Do Q"
    dados = _pagina(
        b"FT3", conteudo, _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
        objetos_extra=[XOBJECT_QUEBRADO], res_extra=b"/XObject << /X1 8 0 R >>",
    )
    with abrir(dados) as doc:
        decisoes = analisar_documento(doc)
    assert [d.decisao for d in decisoes] == ["ocr"]
    assert MOTIVO_TYPE3 in decisoes[0].motivos


def test_nenhuma_chamada_de_ocr_nos_casos_novos(monkeypatch):
    def proibido(*_args, **_kwargs):
        raise AssertionError("a análise de qualidade não pode chamar OCR")

    monkeypatch.setattr(subprocess, "run", proibido)
    monkeypatch.setattr(subprocess, "Popen", proibido)
    monkeypatch.setattr(os, "system", proibido)
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", proibido)
    casos = [
        _pagina(b"FT3", TEXTO_NORMAL + b" BT /FT3 40 Tf 50 500 Td (aaaa) Tj ET",
                _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica"),
        _pagina(b"F#20X", TEXTO_NORMAL + b" BT /F#20X 40 Tf (aaaa) Tj ET",
                _type3_com_nome(b"Sp#20X"), base_t1=b"Sp#20X"),
        _pagina(b"FT3", TEXTO_NORMAL + b" q /X1 Do Q", _type3_com_nome(b"Helvetica"), base_t1=b"Helvetica",
                objetos_extra=[XOBJECT_QUEBRADO], res_extra=b"/XObject << /X1 8 0 R >>"),
    ]
    for dados in casos:
        with abrir(dados) as doc:
            assert analisar_documento(doc)
