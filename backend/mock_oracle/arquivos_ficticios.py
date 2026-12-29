from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from xml.sax.saxutils import escape

import openpyxl
import pymupdf

AMOSTRAS = Path(__file__).resolve().parent / "amostras"

PALAVRA_ESCANEADO = "VIGENCIA"
PALAVRA_MISTO_NATIVO = "CONFIDENCIALIDADE"
PALAVRA_MISTO_OCR = "PENALIDADE"
PALAVRA_PNG = "GARANTIA"
PALAVRA_JPG = "PAGAMENTO"
PALAVRA_EML_CORPO = "EMAIL"
PALAVRA_EML_PDF = "RESCISAO"
PALAVRA_DOCX = "ADITIVO"
PALAVRA_XLSX = "PLANILHA"
PALAVRA_PPTX = "SLIDE"

DATA_FIXA = datetime(2026, 12, 3, 10, 0, 0)
SENHA_DONO = "dono-ficticio"
SENHA_USUARIO = "usuario-ficticio"


def _texto_do_documento(palavra: str) -> str:
    return (
        f"CLAUSULA DE {palavra}. Este texto e FICTICIO, gerado apenas para testes do sistema de analise de contratos. "
        "Nenhum dado real de pessoa ou empresa."
    )


def _salvar_pdf(doc: pymupdf.Document) -> bytes:
    datas = "D:20261203100000+00'00'"
    doc.set_metadata({"creationDate": datas, "modDate": datas, "producer": "MOCK", "creator": "MOCK"})
    dados = doc.tobytes(garbage=3, deflate=True, no_new_id=True)
    doc.close()
    return dados


def _pdf_de_paginas(paginas: list[str]) -> bytes:
    doc = pymupdf.open()
    for texto in paginas:
        pagina = doc.new_page()
        pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), texto, fontsize=12, fontname="helv")
    return _salvar_pdf(doc)


def _png_do_texto(texto: str, dpi: int) -> bytes:
    origem = pymupdf.open()
    pagina = origem.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), texto, fontsize=14, fontname="helv")
    pix = pagina.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    origem.close()
    return pix.tobytes("png")


def _pdf_de_imagens(imagens: list[bytes]) -> bytes:
    doc = pymupdf.open()
    for png in imagens:
        pagina = doc.new_page()
        pagina.insert_image(pagina.rect, stream=png, keep_proportion=False)
    return _salvar_pdf(doc)


def _zip_fixo(entradas: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nome, dados in entradas:
            zf.writestr(zipfile.ZipInfo(nome, date_time=DATA_FIXA.timetuple()[:6]), dados)
    return buf.getvalue()


_DATA_ISO_FIXA = b"2026-12-03T10:00:00Z"


def _regravar_zip_fixo(dados: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(dados)) as origem:
        entradas = []
        for info in origem.infolist():
            conteudo = origem.read(info.filename)
            if info.filename == "docProps/core.xml":
                conteudo = re.sub(
                    rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)",
                    rb"\g<1>" + _DATA_ISO_FIXA + rb"\g<2>", conteudo,
                )
            entradas.append((info.filename, conteudo))
    return _zip_fixo(entradas)


def pdf_type3() -> bytes:
    return (AMOSTRAS / "type3_sem_tounicode.pdf").read_bytes()


def pdf_escaneado_boa_resolucao() -> bytes:
    return _pdf_de_imagens([_png_do_texto(_texto_do_documento(PALAVRA_ESCANEADO), dpi=300)])


def pdf_misto() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_textbox(
        pymupdf.Rect(50, 50, 545, 800), _texto_do_documento(PALAVRA_MISTO_NATIVO), fontsize=12, fontname="helv"
    )
    pagina_imagem = doc.new_page()
    pagina_imagem.insert_image(
        pagina_imagem.rect, stream=_png_do_texto(_texto_do_documento(PALAVRA_MISTO_OCR), dpi=300),
        keep_proportion=False,
    )
    return _salvar_pdf(doc)


def pdf_com_senha_usuario() -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(50, 50, 545, 800), _texto_do_documento("SENHA"), fontsize=12,
                                  fontname="helv")
    dados = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw=SENHA_DONO, user_pw=SENHA_USUARIO)
    doc.close()
    return dados


def pdf_corrompido() -> bytes:
    lixo = bytes((i * 131 + 7) % 251 for i in range(3000))
    return b"%PDF-1.7\n" + lixo


def _pixmap_do_texto(palavra: str):
    origem = pymupdf.open()
    pagina = origem.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), _texto_do_documento(palavra), fontsize=14, fontname="helv")
    pix = pagina.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY, alpha=False)
    origem.close()
    return pix


def png_texto() -> bytes:
    return _pixmap_do_texto(PALAVRA_PNG).tobytes("png")


def jpeg_texto() -> bytes:
    pix = _pixmap_do_texto(PALAVRA_JPG)
    return pix.tobytes("jpeg")


def eml_com_pdf() -> bytes:
    msg = EmailMessage()
    msg["From"] = "remetente.ficticio@exemplo.com"
    msg["To"] = "destinatario.ficticio@exemplo.com"
    msg["Subject"] = "Mensagem ficticia com anexo"
    msg["Date"] = "Thu, 03 Dec 2026 10:00:00 +0000"
    msg["MIME-Version"] = "1.0"
    msg.set_content(f"{PALAVRA_EML_CORPO} FICTICIO de teste: corpo em texto puro, sem dados reais.")
    msg.add_attachment(
        _pdf_de_paginas([_texto_do_documento(PALAVRA_EML_PDF)]),
        maintype="application", subtype="pdf", filename="anexo-eml-ficticio.pdf",
    )
    msg.set_boundary("fronteira-ficticia-0001")
    return msg.as_bytes()


_CABECALHO_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"


def _content_types(extra: str = "") -> str:
    return (
        f'{_CABECALHO_XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f"{extra}</Types>"
    )


def docx_texto() -> bytes:
    paragrafo = f'<w:p><w:r><w:t xml:space="preserve">{escape(_texto_do_documento(PALAVRA_DOCX))}</w:t></w:r></w:p>'
    documento = (
        f'{_CABECALHO_XML}<w:document xmlns:w="{_NS_W}"><w:body>{paragrafo}</w:body></w:document>'
    )
    rels = (
        f'{_CABECALHO_XML}<Relationships xmlns="{_NS_PKG}"><Relationship Id="rId1" Type="http://schemas.'
        'openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    extra = (
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.document.main+xml"/>'
    )
    return _zip_fixo([
        ("[Content_Types].xml", _content_types(extra)),
        ("_rels/.rels", rels),
        ("word/document.xml", documento),
    ])


def xlsx_texto() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Planilha"
    ws["A1"] = f"CLAUSULA DE {PALAVRA_XLSX}: valores fictícios para teste."
    ws["A2"] = "Item fictício"
    ws["B2"] = 1500
    wb.properties.created = DATA_FIXA
    wb.properties.modified = DATA_FIXA
    buf = io.BytesIO()
    wb.save(buf)
    return _regravar_zip_fixo(buf.getvalue())


def pptx_texto() -> bytes:
    forma = (
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Texto"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/>'
        f"<p:txBody><a:bodyPr/><a:p><a:r><a:t>{escape(_texto_do_documento(PALAVRA_PPTX))}</a:t></a:r></a:p>"
        "</p:txBody></p:sp>"
    )
    slide = (
        f'{_CABECALHO_XML}<p:sld xmlns:a="{_NS_A}" xmlns:p="{_NS_P}" xmlns:r="{_NS_R}"><p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
        f"{forma}</p:spTree></p:cSld></p:sld>"
    )
    apresentacao = (
        f'{_CABECALHO_XML}<p:presentation xmlns:a="{_NS_A}" xmlns:p="{_NS_P}" xmlns:r="{_NS_R}">'
        '<p:sldIdLst><p:sldId id="256" r:id="rIdS1"/></p:sldIdLst></p:presentation>'
    )
    rels_apresentacao = (
        f'{_CABECALHO_XML}<Relationships xmlns="{_NS_PKG}"><Relationship Id="rIdS1" Type="http://schemas.'
        'openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/></Relationships>'
    )
    extra = '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/xml"/>'
    return _zip_fixo([
        ("[Content_Types].xml", _content_types(extra)),
        ("ppt/slides/slide1.xml", slide),
        ("ppt/slides/_rels/slide1.xml.rels", f'{_CABECALHO_XML}<Relationships xmlns="{_NS_PKG}"/>'),
        ("ppt/presentation.xml", apresentacao),
        ("ppt/_rels/presentation.xml.rels", rels_apresentacao),
    ])
