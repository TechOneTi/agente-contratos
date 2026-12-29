import pymupdf

from app.leitura.pdf_qualidade import (
    MOTIVO_TYPE3,
    _strings_do_array_pdf,
    _valor_do_pdf,
    analisar_documento,
    analisar_pagina,
    bloco_formulario,
)

TEXTO_NORMAL = (
    b"BT /F1 10 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
)
GLIFO = b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"
TYPE3_SEM_TOUNICODE = (
    b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
    b"/CharProcs << /a 7 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> "
    b"/FirstChar 97 /LastChar 97 /Widths [1000] /Resources << >> >>"
)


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


def _pagina_com_widget(widget: bytes) -> bytes:
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
        _stream(TEXTO_NORMAL),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        widget,
    ])


def test_parent_inexistente_nao_derruba_a_leitura():
    dados = _pagina_com_widget(
        b"<< /FT /Tx /T (Orfao) /Parent 99 0 R /Type /Annot /Subtype /Widget /Rect [50 600 300 620] /P 3 0 R /F 4 >>"
    )
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "nativo"
    assert dec.bloco_formulario is None


def test_listbox_com_parent_inexistente_nao_derruba_o_documento():
    dados = _pagina_com_widget(
        b"<< /FT /Ch /Ff 2097152 /T (Orfao2) /Parent 99 0 R /Opt [(a)] /Type /Annot /Subtype /Widget "
        b"/Rect [50 600 300 620] /P 3 0 R /F 4 >>"
    )
    with abrir(dados) as doc:
        decisoes = analisar_documento(doc)
    assert [d.decisao for d in decisoes] == ["nativo"]


def _pdf_type3_nao_usada(chave_t3: bytes, base_t1: bytes = b"Helvetica", base_t3: bytes | None = None) -> bytes:
    t3 = TYPE3_SEM_TOUNICODE
    if base_t3 is not None:
        t3 = t3.replace(b"/Subtype /Type3", b"/Subtype /Type3 /BaseFont /" + base_t3)
    return _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /" + chave_t3 + b" 6 0 R >> >> >>",
        _stream(TEXTO_NORMAL),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /" + base_t1 + b" >>",
        t3,
        _stream(GLIFO),
    ])


def test_type3_nao_usada_com_chave_igual_a_fonte_usada_nao_vai_para_ocr():
    with abrir(_pdf_type3_nao_usada(b"Arial", base_t1=b"Arial")) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0, f"contou {dec.fontes_type3_sem_unicode} Type3 não usada"
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"
    assert MOTIVO_TYPE3 not in dec.motivos


def test_type3_nao_usada_com_basefont_igual_a_fonte_usada_nao_vai_para_ocr():
    with abrir(_pdf_type3_nao_usada(b"FT3", base_t1=b"Helvetica", base_t3=b"Helvetica")) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0, f"contou {dec.fontes_type3_sem_unicode} Type3 não usada"
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"


def test_type3_nao_usada_sem_colisao_continua_nativo():
    with abrir(_pdf_type3_nao_usada(b"FT3")) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo"


def test_cadeia_de_parent_ate_dez_niveis_encontra_o_valor():
    def cadeia(niveis: int) -> bytes:
        objetos = [
            b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [7 0 R] >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
            _stream(TEXTO_NORMAL),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (W) /Parent 7 0 R /Rect [50 600 300 620] /P 3 0 R /F 4 >>",
        ]
        for i in range(1, niveis + 1):
            if i < niveis:
                objetos.append(b"<< /FT /Tx /T (P%d) /Parent %d 0 R /Kids [6 0 R] >>" % (i, 7 + i))
            else:
                objetos.append(b"<< /FT /Tx /T (P%d) /V (Valor no topo) /Kids [6 0 R] >>" % i)
        return _pdf_cru(objetos)

    with abrir(cadeia(10)) as doc:
        assert _valor_do_pdf(doc[0], type("W", (), {"xref": 6})()) == ["Valor no topo"]
    with abrir(cadeia(11)) as doc:
        assert _valor_do_pdf(doc[0], type("W", (), {"xref": 6})()) == []


def test_combobox_com_valor_em_nome_aparece():
    dados = _pagina_com_widget(
        b"<< /FT /Ch /Ff 131072 /T (Escolha) /V /Item1 /Opt [(Item1) (Item2)] /Type /Annot /Subtype /Widget "
        b"/Rect [50 600 300 620] /P 3 0 R /F 4 >>"
    )
    with abrir(dados) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nEscolha: Item1"


def test_strings_malformadas_nao_levantam():
    casos = [
        "[(a(b)] (c)",
        "[<4G41>]",
        "[<41",
        r"[(\777)]",
        "[(abc",
        "[(",
        "[<",
        "",
        "[) ( > <]",
    ]
    for bruto in casos:
        resultado = _strings_do_array_pdf(bruto)
        assert isinstance(resultado, list), bruto
        assert all(isinstance(item, str) and item == item.strip() and item for item in resultado), (bruto, resultado)


def test_strings_escape_de_barra_seguido_de_digito_nao_octal():
    assert _strings_do_array_pdf(r"[(\8\9)]") == ["89"]
