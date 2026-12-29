import pymupdf

from app.leitura.pdf_qualidade import (
    ALERTA_PAGINA_VAZIA,
    MAX_PROPORCAO_CONTROLE,
    MOTIVO_CARACTERES_INVALIDOS,
    MOTIVO_ESCANEADA,
    MOTIVO_IMAGEM_DOMINA,
    MOTIVO_TYPE3,
    analisar_documento,
    analisar_pagina,
    bloco_formulario,
)
from tests import pdfs_sinteticos as sint

LARGURA_A4 = 595
ALTURA_A4 = 842
PNG_CINZA = sint._png_cor((200, 200, 200))
CONTEUDO_TEXTO = (
    b"BT /F1 10 Tf 50 700 Td (Contrato ficticio de teste para verificar a leitura da pagina com texto normal. "
    b"Clausula primeira do objeto ficticio e as demais clausulas de teste do sistema.) Tj ET"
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


def _pagina_com_imagem_e_texto(altura_imagem: float, linhas: list[str], fontsize: float = 8) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    if altura_imagem:
        pagina.insert_image(pymupdf.Rect(0, 0, LARGURA_A4, altura_imagem), stream=PNG_CINZA, keep_proportion=False)
    y = 300
    for linha in linhas:
        pagina.insert_text((20, y), linha, fontsize=fontsize, fontname="helv")
        y += 12
    return doc.tobytes()


def test_pagina_girada_com_imagem_cheia_tem_area_um():
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.set_rotation(90)
    pagina.insert_image(pagina.rect, stream=PNG_CINZA, keep_proportion=False)
    with abrir(doc.tobytes()) as reaberto:
        dec = analisar_pagina(reaberto, reaberto[0])
    assert dec.area_imagem == 1.0
    assert dec.decisao == "ocr"
    assert MOTIVO_ESCANEADA in dec.motivos


def test_texto_normal_em_pagina_girada_fica_nativo():
    for graus in (90, 270):
        doc = pymupdf.open()
        pagina = doc.new_page()
        pagina.set_rotation(graus)
        sint._texto(pagina, sint.TEXTO_CONTRATO)
        with abrir(doc.tobytes()) as reaberto:
            dec = analisar_pagina(reaberto, reaberto[0])
        assert dec.decisao == "nativo", graus
        assert dec.motivos == [], graus


def test_imagem_parcialmente_fora_conta_so_a_parte_de_dentro():
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_image(pymupdf.Rect(-100, -100, 300, 300), stream=PNG_CINZA, keep_proportion=False)
    sint._texto(pagina, sint.TEXTO_CONTRATO)
    with abrir(doc.tobytes()) as reaberto:
        dec = analisar_pagina(reaberto, reaberto[0])
    esperado = (300 * 300) / (LARGURA_A4 * ALTURA_A4)
    assert abs(dec.area_imagem - esperado) < 0.001
    assert dec.decisao == "nativo"


def test_imagem_inteiramente_fora_da_pagina_nao_conta():
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_image(pymupdf.Rect(700, 900, 800, 1000), stream=PNG_CINZA, keep_proportion=False)
    with abrir(doc.tobytes()) as reaberto:
        dec = analisar_pagina(reaberto, reaberto[0])
    assert dec.area_imagem == 0.0
    assert dec.decisao == "nativo"
    assert ALERTA_PAGINA_VAZIA in dec.alertas


def test_logo_pequeno_com_pouco_texto_fica_nativo():
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_image(pymupdf.Rect(50, 50, 110, 110), stream=PNG_CINZA, keep_proportion=False)
    sint._texto(pagina, "Contrato ficticio de teste apenas.")
    with abrir(doc.tobytes()) as reaberto:
        dec = analisar_pagina(reaberto, reaberto[0])
    assert dec.area_imagem < 0.10
    assert dec.decisao == "nativo"
    assert dec.motivos == []


def test_escaneada_limite_exato_de_caracteres_e_area():
    with abrir(_pagina_com_imagem_e_texto(84.2, ["a" * 99])) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.area_imagem == 0.1
    assert dec.caracteres == 99
    assert dec.decisao == "ocr"
    assert MOTIVO_ESCANEADA in dec.motivos
    with abrir(_pagina_com_imagem_e_texto(84.2, ["a" * 100])) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.caracteres == 100
    assert dec.decisao == "nativo"
    assert dec.motivos == []


def test_imagem_domina_limite_exato_de_caracteres():
    linhas_399 = ["a" * 99, "a" * 99, "a" * 99, "a" * 99]
    with abrir(_pagina_com_imagem_e_texto(505.2, linhas_399)) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.caracteres == 399
    assert dec.area_imagem == 0.6
    assert MOTIVO_IMAGEM_DOMINA in dec.motivos
    linhas_400 = ["a" * 99, "a" * 99, "a" * 99, "a" * 100]
    with abrir(_pagina_com_imagem_e_texto(505.2, linhas_400)) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.caracteres == 400
    assert dec.decisao == "nativo"


def test_caracteres_invalidos_limite_de_dez_por_cento(monkeypatch):
    original = pymupdf.Page.get_text

    def trocar_texto(n_privados: int):
        texto = "" * n_privados + "a" * (100 - n_privados)

        def get_text(self, *args, **kwargs):
            if args and args[0] == "text":
                return texto
            return original(self, *args, **kwargs)

        return get_text

    monkeypatch.setattr(pymupdf.Page, "get_text", trocar_texto(9))
    with abrir(sint.pdf_controle()) as doc:
        dec_9 = analisar_pagina(doc, doc[0])
    monkeypatch.setattr(pymupdf.Page, "get_text", trocar_texto(10))
    with abrir(sint.pdf_controle()) as doc:
        dec_10 = analisar_pagina(doc, doc[0])
    assert dec_9.prop_controle == 0.09
    assert dec_9.decisao == "nativo"
    assert dec_10.prop_controle == MAX_PROPORCAO_CONTROLE
    assert dec_10.decisao == "ocr"
    assert MOTIVO_CARACTERES_INVALIDOS in dec_10.motivos


def test_documento_sem_paginas_nao_quebra():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [] /Count 0 >>",
    ])
    with abrir(dados) as doc:
        assert doc.page_count == 0
        assert analisar_documento(doc) == []


def test_max_paginas_zero_nao_le_nada():
    with abrir(sint.pdf_texto(3)) as doc:
        assert analisar_documento(doc, max_paginas=0) == []


def test_fonte_type3_com_tounicode_em_uso_fica_nativo():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /FT3 6 0 R >> >> >>",
        _stream(CONTEUDO_TEXTO + b" BT /FT3 40 Tf 50 600 Td (a) Tj ET"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
        b"/CharProcs << /a 7 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> "
        b"/FirstChar 97 /LastChar 97 /Widths [1000] /Resources << >> /ToUnicode 8 0 R >>",
        _stream(b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f"),
        _stream(b""),
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 0
    assert dec.decisao == "nativo"
    assert MOTIVO_TYPE3 not in dec.motivos


def test_fonte_type3_so_listada_e_nao_usada_nao_manda_para_ocr():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /FUnused 6 0 R >> >> >>",
        _stream(CONTEUDO_TEXTO),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1 1] /FontMatrix [0.001 0 0 0.001 0 0] "
        b"/CharProcs << >> /Encoding << /Differences [] >> /FirstChar 0 /LastChar 0 /Widths [0] >>",
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.decisao == "nativo", f"motivos={dec.motivos}"
    assert dec.motivos == []


def test_listbox_com_valor_de_selecao_simples_entra_no_bloco():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
        _stream(CONTEUDO_TEXTO),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Ch /T (Lista) /V (Item um) /Opt [(Item um) (Item dois)] "
        b"/Rect [50 600 300 620] /P 3 0 R /F 4 /DA (/Helv 10 Tf 0 g) >>",
    ])
    with abrir(dados) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Item um"


def test_formulario_ignora_assinatura_radio_desmarcado_e_campo_com_espacos():
    with abrir(_documento_com_campos_bytes()) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco is not None
    assert "Assinatura" not in bloco
    assert "Opcao desmarcada" not in bloco
    assert "Campo com espacos" not in bloco
    assert "Opcao: marcado" in bloco
    assert "Aceite2: marcado" in bloco


def _documento_com_campos_bytes() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    sint._texto(pagina, sint.TEXTO_CONTRATO)
    campos = [
        ("Assinatura", pymupdf.PDF_WIDGET_TYPE_SIGNATURE, "Fulano", (50, 90, 200, 110)),
        ("Opcao desmarcada", pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON, "Off", (50, 120, 62, 132)),
        ("Campo com espacos", pymupdf.PDF_WIDGET_TYPE_TEXT, "   ", (50, 140, 300, 160)),
        ("Opcao", pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON, "Yes", (50, 170, 62, 182)),
        ("Aceite2", pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "On", (50, 190, 62, 202)),
    ]
    for nome, tipo, valor, retangulo in campos:
        sint.adicionar_campo(pagina, nome, tipo, valor, retangulo)
    return doc.tobytes()


def test_rotulo_vazio_usa_o_nome_do_campo():
    doc = pymupdf.open()
    pagina = doc.new_page()
    sint.adicionar_campo(pagina, "Nome do campo", pymupdf.PDF_WIDGET_TYPE_TEXT, "valor A", (50, 90, 300, 110))
    with abrir(doc.tobytes()) as reaberto:
        for widget in reaberto[0].widgets():
            widget.field_label = ""
            widget.update()
        bloco = bloco_formulario(reaberto[0])
    assert bloco is not None
    assert "valor A" in bloco


def test_anotacoes_com_quebra_de_linha_e_controle_viram_uma_linha_cada():
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.add_freetext_annot(pymupdf.Rect(50, 320, 400, 350), "Linha um\r\nLinha dois\x01 fim", fontsize=10)
    pagina.add_text_annot(pymupdf.Point(100, 400), "Nota\nem duas linhas")
    pagina.add_highlight_annot(pymupdf.Rect(50, 450, 200, 470))
    with abrir(doc.tobytes()) as reaberto:
        bloco = bloco_formulario(reaberto[0])
    assert bloco.splitlines() == [
        "[Campos do formulário]",
        "Anotação (FreeText): Linha um Linha dois fim",
        "Anotação (Text): Nota em duas linhas",
    ]


def test_acento_e_cedilha_preservados_no_bloco():
    doc = pymupdf.open()
    pagina = doc.new_page()
    sint.adicionar_campo(pagina, "Órgão", pymupdf.PDF_WIDGET_TYPE_TEXT, "Ação Ç ã", (50, 90, 300, 110))
    with abrir(doc.tobytes()) as reaberto:
        bloco = bloco_formulario(reaberto[0])
    assert bloco.splitlines() == ["[Campos do formulário]", "Órgão: Ação Ç ã"]


def test_listbox_com_varias_selecoes_entra_no_bloco_com_virgula():
    dados = _pdf_cru([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
        _stream(CONTEUDO_TEXTO),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Ch /Ff 2097152 /T (Lista) /V [(Item um) (Item dois)] "
        b"/Opt [(Item um) (Item dois)] /Rect [50 600 300 620] /P 3 0 R /F 4 /DA (/Helv 10 Tf 0 g) >>",
    ])
    with abrir(dados) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Item um, Item dois"
