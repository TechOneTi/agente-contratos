import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pymupdf

from app.leitura.modelo import PaginaLida
from app.leitura.pdf_qualidade import (
    ALERTA_CAMADA_OCR,
    ALERTA_FORMULARIO,
    ALERTA_PAGINA_VAZIA,
    AREA_IMAGEM_DOMINANTE,
    MAX_CARACTERES_FORMULARIO,
    MAX_PROPORCAO_CONTROLE,
    MOTIVO_CAMADA_INVISIVEL,
    MOTIVO_CARACTERES_INVALIDOS,
    MOTIVO_ESCANEADA,
    MOTIVO_IMAGEM_DOMINA,
    MOTIVO_TYPE3,
    MARCADOR_FORMULARIO_CORTADO,
    _limpo,
    _strings_do_array_pdf,
    _valor_do_pdf,
    analisar_documento,
    analisar_pagina,
    bloco_formulario,
)
from app.pdf_text import MIN_CARACTERES_POR_PAGINA, normalizar_espacos
from tests import pdfs_sinteticos as sint

FIXTURE_TYPE3 = Path(__file__).parent / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"


def abrir(dados: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=dados, filetype="pdf")


def decisoes(dados: bytes):
    with abrir(dados) as doc:
        return analisar_documento(doc)


def decisao_unica(dados: bytes):
    lista = decisoes(dados)
    assert len(lista) == 1, f"esperava 1 página, veio {len(lista)}"
    return lista[0]


def test_geradores_tem_o_tamanho_prometido():
    with abrir(sint.pdf_texto(2)) as doc:
        for pagina in doc:
            assert len(normalizar_espacos(pagina.get_text("text"))) >= 600
    assert len(sint.TEXTO_RODAPE) >= 150
    assert len(sint.TEXTO_CONTRATO * 2 + sint.TEXTO_CONTRATO[:400]) >= 1500
    assert len(sint.TEXTO_LIXO.split()) >= 40
    assert len(sint.TEXTO_CONTRATO) > MIN_CARACTERES_POR_PAGINA


def test_texto_normal_todas_nativo():
    dec = decisoes(sint.pdf_texto(3))
    assert len(dec) == 3
    for d in dec:
        assert d.decisao == "nativo"
        assert d.motivos == []
        assert "contrato" in d.texto_nativo.lower()


def test_type3_vira_ocr():
    dec = decisao_unica(FIXTURE_TYPE3.read_bytes())
    assert dec.decisao == "ocr"
    assert MOTIVO_TYPE3 in dec.motivos
    assert dec.fontes_type3_sem_unicode >= 1
    assert dec.texto_nativo == ""


def test_escaneado_vira_ocr():
    dec = decisoes(sint.pdf_escaneado(2))
    assert len(dec) == 2
    for d in dec:
        assert d.decisao == "ocr"
        assert MOTIVO_ESCANEADA in d.motivos
        assert d.area_imagem >= 0.9
        assert d.texto_nativo == ""


def test_camada_invisivel_com_lixo_vira_ocr():
    dec = decisao_unica(sint.pdf_camada_invisivel_lixo())
    assert dec.decisao == "ocr"
    assert MOTIVO_CAMADA_INVISIVEL in dec.motivos
    assert dec.prop_texto_invisivel >= 0.5


def test_camada_invisivel_legivel_fica_nativo():
    dec = decisao_unica(sint.pdf_camada_invisivel_legivel())
    assert dec.decisao == "nativo"
    assert dec.motivos == []
    assert ALERTA_CAMADA_OCR in dec.alertas
    assert dec.prop_texto_invisivel >= 0.5


def test_misto():
    assert [d.decisao for d in decisoes(sint.pdf_misto())] == ["nativo", "ocr"]


def test_formulario_com_texto():
    dec = decisao_unica(sint.pdf_formulario(com_texto=True))
    assert dec.decisao == "nativo"
    bloco = dec.bloco_formulario
    assert bloco.startswith("[Campos do formulário]")
    assert "ID do envelope: ENV-0000-FICTICIO" in bloco
    assert "Testemunha 1: Testemunha Ficticia A" in bloco
    assert "Aceite: marcado" in bloco
    assert "Anotação (FreeText): Nota ficticia" in bloco
    assert ALERTA_FORMULARIO in dec.alertas
    pagina = dec.para_pagina_lida()
    assert pagina.origem == "nativo"
    assert bloco in pagina.texto
    assert dec.texto_nativo in pagina.texto
    assert ALERTA_FORMULARIO in pagina.alertas


def test_formulario_sem_texto_origem_formulario():
    dec = decisao_unica(sint.pdf_formulario(com_texto=False))
    assert dec.decisao == "nativo"
    assert dec.texto_nativo == ""
    pagina = dec.para_pagina_lida()
    assert pagina.origem == "formulario"
    assert pagina.texto == dec.bloco_formulario
    assert "ID do envelope: ENV-0000-FICTICIO" in pagina.texto
    assert ALERTA_FORMULARIO in pagina.alertas
    assert ALERTA_PAGINA_VAZIA not in pagina.alertas


def _documento_com_campos(campos) -> pymupdf.Document:
    doc = pymupdf.open()
    pagina = doc.new_page()
    for nome, tipo, valor, retangulo in campos:
        sint.adicionar_campo(pagina, nome, tipo, valor, retangulo)
    return abrir(doc.tobytes())


def test_formulario_ignora_vazio_e_botao():
    with _documento_com_campos([
        ("Campo vazio", pymupdf.PDF_WIDGET_TYPE_TEXT, "", (50, 90, 300, 110)),
        ("Botao", pymupdf.PDF_WIDGET_TYPE_BUTTON, "Enviar", (50, 120, 150, 140)),
        ("Checkbox desmarcado", pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "Off", (50, 150, 62, 162)),
        ("ID do envelope", pymupdf.PDF_WIDGET_TYPE_TEXT, "ENV-0000-FICTICIO", (50, 180, 300, 200)),
    ]) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco is not None
    assert bloco.splitlines() == ["[Campos do formulário]", "ID do envelope: ENV-0000-FICTICIO"]


def test_formulario_sem_campos_nao_tem_bloco():
    with abrir(sint.pdf_texto(1)) as doc:
        assert bloco_formulario(doc[0]) is None


def test_formulario_cortado_no_limite():
    with _documento_com_campos([
        ("Campo enorme", pymupdf.PDF_WIDGET_TYPE_TEXT, "x" * 30_000, (50, 90, 500, 110)),
    ]) as doc:
        bloco = bloco_formulario(doc[0])
    assert len(bloco) <= MAX_CARACTERES_FORMULARIO + len(MARCADOR_FORMULARIO_CORTADO)
    assert bloco.endswith("[... campos cortados ...]")
    assert bloco.startswith("[Campos do formulário]")


def test_formulario_quebra_de_linha_vira_espaco():
    with _documento_com_campos([
        ("Observacao", pymupdf.PDF_WIDGET_TYPE_TEXT, "primeira linha\nsegunda linha", (50, 90, 300, 110)),
    ]) as doc:
        bloco = bloco_formulario(doc[0])
    linhas = bloco.splitlines()
    assert linhas == ["[Campos do formulário]", "Observacao: primeira linha segunda linha"]


def test_pagina_em_branco_nativo_com_alerta():
    dec = decisao_unica(sint.pdf_pagina_em_branco())
    assert dec.decisao == "nativo"
    assert dec.motivos == []
    assert ALERTA_PAGINA_VAZIA in dec.alertas


def test_imagem_domina_pagina():
    dec = decisao_unica(sint.pdf_imagem_domina_com_rodape())
    assert dec.decisao == "ocr"
    assert MOTIVO_IMAGEM_DOMINA in dec.motivos
    assert dec.area_imagem >= AREA_IMAGEM_DOMINANTE


def test_fundo_imagem_com_muito_texto_fica_nativo():
    dec = decisao_unica(sint.pdf_fundo_imagem_com_texto())
    assert dec.decisao == "nativo"
    assert dec.motivos == []
    assert dec.caracteres >= 1500
    assert dec.area_imagem == 1.0


def test_caracteres_invalidos(monkeypatch):
    texto_privado = "" * 20 + "contrato ficticio de teste " * 3
    original = pymupdf.Page.get_text

    def get_text_com_uso_privado(self, *args, **kwargs):
        if args and args[0] == "text":
            return texto_privado
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", get_text_com_uso_privado)
    dec = decisao_unica(sint.pdf_controle())
    assert dec.decisao == "ocr"
    assert MOTIVO_CARACTERES_INVALIDOS in dec.motivos
    assert dec.prop_controle >= MAX_PROPORCAO_CONTROLE


def test_area_imagem_limitada_a_um():
    doc = pymupdf.open()
    pagina = doc.new_page()
    png = sint._png_cor((200, 200, 200))
    pagina.insert_image(pagina.rect, stream=png, keep_proportion=False)
    pagina.insert_image(pagina.rect, stream=png, keep_proportion=False)
    with abrir(doc.tobytes()) as reaberto:
        dec = analisar_pagina(reaberto, reaberto[0])
    assert dec.area_imagem == 1.0


def test_max_paginas():
    with abrir(sint.pdf_texto(5)) as doc:
        dec = analisar_documento(doc, max_paginas=2)
    assert [d.numero for d in dec] == [1, 2]


def test_ocr_pagina_lida_none():
    dec_ocr = decisao_unica(FIXTURE_TYPE3.read_bytes())
    assert dec_ocr.para_pagina_lida() is None
    dec_nativo = decisoes(sint.pdf_texto(2))[1]
    pagina = dec_nativo.para_pagina_lida()
    assert isinstance(pagina, PaginaLida)
    assert pagina.numero == dec_nativo.numero == 2


def test_nenhuma_chamada_de_ocr(monkeypatch):
    def proibido(*_args, **_kwargs):
        raise AssertionError("a análise de qualidade não pode chamar OCR")

    monkeypatch.setattr(subprocess, "run", proibido)
    monkeypatch.setattr(subprocess, "Popen", proibido)
    monkeypatch.setattr(os, "system", proibido)
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", proibido)

    pdfs = [
        FIXTURE_TYPE3.read_bytes(),
        sint.pdf_texto(3),
        sint.pdf_escaneado(2),
        sint.pdf_camada_invisivel_lixo(),
        sint.pdf_camada_invisivel_legivel(),
        sint.pdf_misto(),
        sint.pdf_formulario(com_texto=True),
        sint.pdf_formulario(com_texto=False),
        sint.pdf_pagina_em_branco(),
        sint.pdf_controle(),
        sint.pdf_imagem_domina_com_rodape(),
        sint.pdf_fundo_imagem_com_texto(),
    ]
    for dados in pdfs:
        with abrir(dados) as doc:
            assert analisar_documento(doc)


def test_proporcoes_arredondadas_e_no_intervalo():
    pdfs = [
        FIXTURE_TYPE3.read_bytes(),
        sint.pdf_texto(2),
        sint.pdf_escaneado(1),
        sint.pdf_camada_invisivel_lixo(),
        sint.pdf_misto(),
        sint.pdf_formulario(com_texto=True),
        sint.pdf_pagina_em_branco(),
        sint.pdf_imagem_domina_com_rodape(),
        sint.pdf_fundo_imagem_com_texto(),
    ]
    campos = ("prop_legivel", "prop_palavras_comuns", "prop_controle", "area_imagem", "prop_texto_invisivel")
    for dados in pdfs:
        for dec in decisoes(dados):
            for campo in campos:
                valor = getattr(dec, campo)
                assert 0.0 <= valor <= 1.0, (campo, valor)
                assert round(valor, 4) == valor, (campo, valor)


def _stream(conteudo: bytes) -> bytes:
    return b"<< /Length %d >>\nstream\n" % len(conteudo) + conteudo + b"\nendstream"


def _pdf_com_objetos(objetos: list[bytes]) -> bytes:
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


_CONTEUDO_PAGINA_TEXTO = (
    b"BT /F1 10 Tf 50 700 Td (Contrato ficticio com texto normal para a leitura da pagina de teste.) Tj ET"
)
_TYPE3_SEM_TOUNICODE = (
    b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
    b"/CharProcs << /a 7 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> "
    b"/FirstChar 97 /LastChar 97 /Widths [1000] /Resources << >> >>"
)
_GLIFO_TYPE3 = _stream(b"1000 0 0 0 1000 1000 d1 0 0 1000 1000 re f")


def test_limpo_quebra_vertical_e_de_pagina_viram_espaco():
    assert _limpo("valor\x0bB") == "valor B"
    assert _limpo("a\x0cb") == "a b"
    assert _limpo("a\r\nb") == "a b"
    assert _limpo("a\x01b") == "ab"
    assert _limpo(" \x0b \n ") == ""


def test_anotacao_com_tabulacao_vertical_vira_palavras_separadas():
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.add_freetext_annot(pymupdf.Rect(50, 320, 400, 350), "valor\x0bB", fontsize=10)
    with abrir(doc.tobytes()) as reaberto:
        bloco = bloco_formulario(reaberto[0])
    assert bloco is not None
    assert "Anotação (FreeText): valor B" in bloco.splitlines()


def test_fixture_type3_versionada_continua_ocr():
    dados = (FIXTURE_TYPE3).read_bytes()
    with abrir(dados) as doc:
        pagina = doc[0]
        trace = pagina.get_texttrace()
        assert any("Type3" in span["font"] for span in trace), "a fixture deixou de usar a Type3"
        dec = analisar_pagina(doc, pagina)
    assert dec.decisao == "ocr"
    assert MOTIVO_TYPE3 in dec.motivos
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.texto_nativo == ""


def test_so_a_type3_usada_conta_entre_duas_sem_unicode():
    dados = _pdf_com_objetos([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /FT3 6 0 R /FOutra 8 0 R >> >> >>",
        _stream(_CONTEUDO_PAGINA_TEXTO + b" BT /FT3 40 Tf 50 600 Td (a) Tj ET"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _TYPE3_SEM_TOUNICODE,
        _GLIFO_TYPE3,
        _TYPE3_SEM_TOUNICODE,
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr"
    assert dec.motivos == [MOTIVO_TYPE3]


def test_texttrace_e_chamado_uma_vez_por_pagina(monkeypatch):
    chamadas = []
    original = pymupdf.Page.get_texttrace

    def contando(self, *args, **kwargs):
        chamadas.append(self.number)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_texttrace", contando)
    with abrir(sint.pdf_misto()) as doc:
        analisar_documento(doc)
    assert chamadas == [0, 1]


def _listbox_multi(valor: bytes) -> bytes:
    return _pdf_com_objetos([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
        _stream(_CONTEUDO_PAGINA_TEXTO),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Ch /Ff 2097152 /T (Lista) /V " + valor +
        b" /Opt [(Item um) (Item dois)] /Rect [50 600 300 620] /P 3 0 R /F 4 /DA (/Helv 10 Tf 0 g) >>",
    ])


def test_listbox_multi_selecao_escapes_de_parenteses_e_quebra():
    dados = _listbox_multi(b"[(Item \\(um\\)) (Linha\\nsegunda)]")
    with abrir(dados) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Item (um), Linha segunda"


def test_listbox_multi_selecao_sem_nenhum_item_nao_gera_linha():
    with abrir(_listbox_multi(b"[]")) as doc:
        assert bloco_formulario(doc[0]) is None


def test_campo_com_valor_nao_array_nao_quebra_a_leitura():
    dados = _pdf_com_objetos([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [6 0 R] >>",
        _stream(_CONTEUDO_PAGINA_TEXTO),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (Vazio) /V () /Rect [50 600 300 620] /P 3 0 R /F 4 "
        b"/DA (/Helv 10 Tf 0 g) >>",
    ])
    with abrir(dados) as doc:
        assert bloco_formulario(doc[0]) is None


def test_strings_array_literais_simples_e_array_vazio():
    assert _strings_do_array_pdf("[(Um) (Dois)]") == ["Um", "Dois"]
    assert _strings_do_array_pdf("(Solto)") == ["Solto"]
    assert _strings_do_array_pdf("[]") == []


def test_strings_array_parenteses_aninhados_ficam_no_texto():
    assert _strings_do_array_pdf("[(a(b)c) (x((y))z)]") == ["a(b)c", "x((y))z"]


def test_strings_array_escapes_simples_viram_o_caractere():
    assert _strings_do_array_pdf(r"[(\(\)\\)]") == ["()\\"]
    assert _strings_do_array_pdf(r"[(a\nb\rc\td)]") == ["a\nb\rc\td"]
    assert _strings_do_array_pdf(r"[(x\by\fz)]") == ["x\x08y\x0cz"]


def test_strings_array_escape_desconhecido_vira_o_proprio_caractere():
    assert _strings_do_array_pdf(r"[(\a\q)]") == ["aq"]


def test_strings_array_octal_de_um_a_tres_digitos():
    assert _strings_do_array_pdf(r"[(\101)]") == ["A"]
    assert _strings_do_array_pdf(r"[(a\12x)]") == ["a\nx"]
    assert _strings_do_array_pdf(r"[(\7)]") == ["\x07"]
    assert _strings_do_array_pdf(r"[(\60\61)]") == ["01"]
    assert _strings_do_array_pdf(r"[(\1011)]") == ["A1"]
    assert _strings_do_array_pdf(r"[(\351\343)]") == ["éã"]


def test_strings_array_hex_com_digito_impar_e_espacos():
    assert _strings_do_array_pdf("[<414>]") == ["A@"]
    assert _strings_do_array_pdf("[<4 1 42>]") == ["AB"]
    assert _strings_do_array_pdf("[<E>]") == ["\u00e0"]


def test_strings_array_utf16be_com_bom_em_literal():
    assert _strings_do_array_pdf(r"[(\376\377\000\323\000r\000g\000\343\000o)]") == ["Órgão"]


def test_strings_array_utf16be_com_bom_em_hex():
    assert _strings_do_array_pdf("[<FEFF00D3 0072 0067 00E3 006F>]") == ["Órgão"]


def test_strings_array_utf16be_com_byte_sobrando_nao_levanta():
    assert _strings_do_array_pdf("[<FEFF0041 00>]") == ["A\ufffd"]


def test_strings_array_utf8_com_bom():
    assert _strings_do_array_pdf(r"[(\357\273\277Ol\303\241)]") == ["Olá"]
    assert _strings_do_array_pdf("[<EFBBBF4F6CC3A1>]") == ["Olá"]


def test_strings_array_latin1_sem_bom():
    assert _strings_do_array_pdf(r"[(\323rg\343o)]") == ["Órgão"]


def test_strings_array_continuacao_de_linha_some():
    assert _strings_do_array_pdf("[(Ab\\\ncd)]") == ["Abcd"]
    assert _strings_do_array_pdf("[(Ab\\\r\ncd)]") == ["Abcd"]
    assert _strings_do_array_pdf("[(Ab\\\rcd)]") == ["Abcd"]


def test_strings_array_ignora_itens_vazios_e_outros_tokens():
    assert _strings_do_array_pdf("[( ) () /Nome 12 null (Ok)]") == ["Ok"]


def test_strings_array_sem_fechamento_nao_levanta():
    assert _strings_do_array_pdf("[(abc") == ["abc"]
    assert _strings_do_array_pdf("[<41") == ["A"]
    assert _strings_do_array_pdf("(abc\\") == ["abc"]


def _listbox_com_pai(valor_pai: bytes, tipo: bytes = b"/Ch /Ff 2097152") -> bytes:
    return _pdf_com_objetos([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [7 0 R] >>",
        _stream(_CONTEUDO_PAGINA_TEXTO),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /FT " + tipo + b" /T (Lista) /V " + valor_pai + b" /Opt [(Item um) (Item dois)] /Kids [7 0 R] >>",
        b"<< /Type /Annot /Subtype /Widget /Parent 6 0 R /Rect [50 600 300 620] /P 3 0 R /F 4 "
        b"/DA (/Helv 10 Tf 0 g) >>",
    ])


def test_listbox_multi_selecao_herdada_do_campo_pai_aparece():
    dados = _listbox_com_pai(b"[(Pai um) <FEFF00D3 0072 0067 00E3 006F>]")
    with abrir(dados) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Pai um, Órgão"


def test_campo_de_texto_com_valor_herdado_do_pai_aparece():
    dados = _listbox_com_pai(b"(Texto herdado)", tipo=b"/Tx")
    with abrir(dados) as doc:
        bloco = bloco_formulario(doc[0])
    assert bloco == "[Campos do formulário]\nLista: Texto herdado"


def test_valor_herdado_em_ciclo_de_pais_nao_trava():
    dados = _pdf_com_objetos([
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [6 0 R] /DA (/Helv 10 Tf 0 g) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> /Annots [7 0 R] >>",
        _stream(_CONTEUDO_PAGINA_TEXTO),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /FT /Tx /T (Ciclo) /Parent 6 0 R /Kids [7 0 R] >>",
        b"<< /Type /Annot /Subtype /Widget /Parent 6 0 R /Rect [50 600 300 620] /P 3 0 R /F 4 "
        b"/DA (/Helv 10 Tf 0 g) >>",
    ])
    with abrir(dados) as doc:
        assert _valor_do_pdf(doc[0], SimpleNamespace(xref=7)) == []


def test_type3_com_nome_do_recurso_vira_ocr():
    dados = _pdf_com_objetos([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /FT3 6 0 R >> >> >>",
        _stream(_CONTEUDO_PAGINA_TEXTO + b" BT /FT3 40 Tf 50 600 Td (a) Tj ET"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type3 /Name /FT3 /BaseFont /MinhaT3 /FontBBox [0 0 1000 1000] "
        b"/FontMatrix [0.001 0 0 0.001 0 0] /CharProcs << /a 7 0 R >> "
        b"/Encoding << /Type /Encoding /Differences [97 /a] >> /FirstChar 97 /LastChar 97 /Widths [1000] "
        b"/Resources << >> >>",
        _GLIFO_TYPE3,
    ])
    with abrir(dados) as doc:
        dec = analisar_pagina(doc, doc[0])
    assert dec.fontes_type3_sem_unicode == 1
    assert dec.decisao == "ocr"
    assert dec.motivos == [MOTIVO_TYPE3]
