from __future__ import annotations

import io
import struct
import zipfile
from datetime import date
from xml.sax.saxutils import escape

import openpyxl

NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
NS_WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
CABECALHO_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
TIPO_NOTA_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"


def par(texto: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{escape(texto)}</w:t></w:r></w:p>'


def celula(texto: str) -> str:
    return f"<w:tc>{par(texto)}</w:tc>"


def linha(*textos: str) -> str:
    return "<w:tr>" + "".join(celula(t) for t in textos) + "</w:tr>"


def tabela(*linhas_xml: str) -> str:
    return "<w:tbl>" + "".join(linhas_xml) + "</w:tbl>"


def _raiz_word(tag: str, corpo: str) -> str:
    return (
        f'{CABECALHO_XML}<w:{tag} xmlns:w="{NS_W}" xmlns:mc="{NS_MC}" xmlns:wps="{NS_WPS}">{corpo}</w:{tag}>'
    )


def documento_xml(corpo: str) -> str:
    return _raiz_word("document", f"<w:body>{corpo}</w:body>")


def cabecalho_xml(texto: str) -> str:
    return _raiz_word("hdr", par(texto))


def rodape_xml(texto: str) -> str:
    return _raiz_word("ftr", par(texto))


def notas_xml(texto: str) -> str:
    separadora = (
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p>'
        "</w:footnote>"
    )
    nota = f'<w:footnote w:id="1">{par(texto)}</w:footnote>'
    return _raiz_word("footnotes", separadora + nota)


def _content_types(extra: str = "") -> str:
    return (
        f'{CABECALHO_XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f"{extra}</Types>"
    )


def zip_bytes(entradas: dict[str, bytes | str], ordem: list[str] | None = None) -> bytes:
    buf = io.BytesIO()
    nomes = ordem or list(entradas)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nome in nomes:
            conteudo = entradas[nome]
            zf.writestr(nome, conteudo.encode("utf-8") if isinstance(conteudo, str) else conteudo)
    return buf.getvalue()


def docx_bytes(corpo: str, extras: dict[str, bytes | str] | None = None) -> bytes:
    entradas: dict[str, bytes | str] = {
        "[Content_Types].xml": _content_types(),
        "_rels/.rels": f'{CABECALHO_XML}<Relationships xmlns="{NS_PKG}"/>',
        "word/document.xml": documento_xml(corpo),
    }
    entradas.update(extras or {})
    return zip_bytes(entradas)


def docx_zip_bomba(tamanho_mb: int) -> bytes:
    return zip_bytes({
        "[Content_Types].xml": _content_types(),
        "word/document.xml": b"\x00" * (tamanho_mb * 1024 * 1024),
    })


def _sp_texto(texto: str, ph: str | None = None) -> str:
    nv = f'<p:nvPr><p:ph type="{ph}"/></p:nvPr>' if ph else "<p:nvPr/>"
    return (
        f"<p:sp><p:nvSpPr><p:cNvPr id=\"2\" name=\"Texto\"/><p:cNvSpPr/>{nv}</p:nvSpPr><p:spPr/>"
        f"<p:txBody><a:bodyPr/><a:p><a:r><a:t>{escape(texto)}</a:t></a:r></a:p></p:txBody></p:sp>"
    )


def _tabela_pptx(linhas: list[list[str]]) -> str:
    trs = "".join(
        "<a:tr>" + "".join(
            f"<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>{escape(t)}</a:t></a:r></a:p></a:txBody></a:tc>" for t in linha_
        ) + "</a:tr>"
        for linha_ in linhas
    )
    return (
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="3" name="Tabela"/><p:cNvGraphicFramePr/><p:nvPr/>'
        '</p:nvGraphicFramePr><p:xfrm/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/'
        f'drawingml/2006/table"><a:tbl><a:tblPr/>{trs}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
    )


def slide_xml(formas: str, oculto: bool = False) -> str:
    atributos = ' show="0"' if oculto else ""
    return (
        f'{CABECALHO_XML}<p:sld xmlns:a="{NS_A}" xmlns:p="{NS_P}" xmlns:r="{NS_R}"{atributos}><p:cSld><p:spTree>'
        f"<p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>"
        f"{formas}</p:spTree></p:cSld></p:sld>"
    )


def notas_slide_xml(texto: str, numero_do_slide: str = "7") -> str:
    return (
        f'{CABECALHO_XML}<p:notes xmlns:a="{NS_A}" xmlns:p="{NS_P}" xmlns:r="{NS_R}"><p:cSld><p:spTree>'
        f"{_sp_texto(texto)}{_sp_texto(numero_do_slide, ph='sldNum')}"
        "</p:spTree></p:cSld></p:notes>"
    )


def _rels(itens: list[tuple[str, str, str]]) -> str:
    corpo = "".join(
        f'<Relationship Id="{i}" Type="{t}" Target="{alvo}"/>' for i, t, alvo in itens
    )
    return f'{CABECALHO_XML}<Relationships xmlns="{NS_PKG}">{corpo}</Relationships>'


def pptx_bytes(
    slides: list[dict], ordem_na_apresentacao: list[int] | None = None, com_apresentacao: bool = True
) -> bytes:
    ordem = ordem_na_apresentacao if ordem_na_apresentacao is not None else list(range(len(slides)))
    entradas: dict[str, bytes | str] = {}
    extra_ct = ""
    for i, slide in enumerate(slides, start=1):
        entradas[f"ppt/slides/slide{i}.xml"] = slide_xml(slide["formas"], slide.get("oculto", False))
        extra_ct += f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/xml"/>'
        rels_slide = []
        if slide.get("notas") is not None:
            entradas[f"ppt/notesSlides/notesSlide{i}.xml"] = notas_slide_xml(slide["notas"])
            rels_slide.append(("rId9", TIPO_NOTA_SLIDE, f"../notesSlides/notesSlide{i}.xml"))
        entradas[f"ppt/slides/_rels/slide{i}.xml.rels"] = _rels(rels_slide)
    if com_apresentacao:
        ids = "".join(
            f'<p:sldId id="{256 + posicao}" r:id="rIdS{indice + 1}"/>' for posicao, indice in enumerate(ordem)
        )
        entradas["ppt/presentation.xml"] = (
            f'{CABECALHO_XML}<p:presentation xmlns:a="{NS_A}" xmlns:p="{NS_P}" xmlns:r="{NS_R}">'
            f"<p:sldIdLst>{ids}</p:sldIdLst></p:presentation>"
        )
        entradas["ppt/_rels/presentation.xml.rels"] = _rels([
            (f"rIdS{i}", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide",
             f"slides/slide{i}.xml")
            for i in range(1, len(slides) + 1)
        ])
    entradas["[Content_Types].xml"] = _content_types(extra_ct)
    return zip_bytes(entradas)


def xlsx_bytes(planilhas: list[tuple[str, list[list]]], ocultas: set[str] | None = None) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for nome, linhas in planilhas:
        ws = wb.create_sheet(nome)
        for linha_ in linhas:
            ws.append(linha_)
        if ocultas and nome in ocultas:
            ws.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def xlsx_com_entradas(base: bytes, substituicoes: dict[str, bytes]) -> bytes:
    saida = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base)) as origem, zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as destino:
        for nome in origem.namelist():
            destino.writestr(nome, substituicoes.get(nome, origem.read(nome)))
        for nome, dados in substituicoes.items():
            if nome not in origem.namelist():
                destino.writestr(nome, dados)
    return saida.getvalue()


DATA_FICTICIA = date(2026, 12, 1)


def odt_bytes(texto: str) -> bytes:
    conteudo = (
        f'{CABECALHO_XML}<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.2">'
        f"<office:body><office:text><text:p>{escape(texto)}</text:p></office:text></office:body>"
        "</office:document-content>"
    )
    manifesto = (
        f'{CABECALHO_XML}<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
        '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), b"application/vnd.oasis.opendocument.text",
                    compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/manifest.xml", manifesto)
        zf.writestr("content.xml", conteudo)
    return buf.getvalue()


def zip_com_tamanho_declarado(nome: str, dados: bytes, tamanho_declarado: int, extras: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for extra, conteudo in (extras or {}).items():
            zf.writestr(extra, conteudo)
        zf.writestr(nome, dados)
    bruto = bytearray(buf.getvalue())
    with zipfile.ZipFile(io.BytesIO(bytes(bruto))) as zf:
        cabecalho_local = zf.getinfo(nome).header_offset
    posicao = bruto.find(b"PK\x01\x02")
    while posicao >= 0:
        tamanho_nome = struct.unpack_from("<H", bruto, posicao + 28)[0]
        if bytes(bruto[posicao + 46:posicao + 46 + tamanho_nome]) == nome.encode("utf-8"):
            struct.pack_into("<I", bruto, posicao + 24, tamanho_declarado)
            break
        posicao = bruto.find(b"PK\x01\x02", posicao + 1)
    struct.pack_into("<I", bruto, cabecalho_local + 22, tamanho_declarado)
    return bytes(bruto)
