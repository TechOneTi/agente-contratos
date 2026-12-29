from __future__ import annotations

import struct
import zlib

import pymupdf

TEXTO_CONTRATO = (
    "CONTRATO FICTÍCIO DE PRESTAÇÃO DE SERVIÇOS Nº GERADO-0001. As partes abaixo qualificadas, a Contratante "
    "Fictícia e a Contratada Fictícia Ltda., celebram o presente instrumento, que se regerá pelas cláusulas e "
    "condições a seguir. Este documento é fictício e foi gerado apenas para testes do sistema. "
    "CLÁUSULA PRIMEIRA - DO OBJETO. O presente contrato tem por objeto a prestação de serviços de manutenção "
    "predial, conforme o termo de referência anexo ao processo de contratação. "
    "CLÁUSULA SEGUNDA - DO PRAZO. A vigência deste contrato é de doze meses, contados da data de sua "
    "assinatura, podendo ser prorrogada na forma da lei. "
    "CLÁUSULA TERCEIRA - DO REAJUSTE. Os preços serão reajustados anualmente pela variação acumulada de índice "
    "oficial, a partir da data-base do contrato. "
    "CLÁUSULA QUARTA - DA CONFIDENCIALIDADE. As partes manterão sigilo sobre todas as informações a que "
    "tiverem acesso em razão deste contrato."
)

TEXTO_RODAPE = (
    "Rodapé fictício da página: documento gerado para testes do sistema de análise de contratos, sem dados reais "
    "de nenhuma pessoa ou empresa. Esta página não contém informação verdadeira."
)

_LIXO_PALAVRAS = (
    "qzvrx bnkwt plfdh frtqz hjgxm vkdlw zpnrb tqxwf mgbcy hsdkj wrtpx ldvzn kqmfb xjrtz "
    "pbwgh nvcld dqzxs rkltm zbhfw gjpvq ycdwn sxkrb hlmtj fwqzv bgtkp ndxrl qjvhm tcwzb "
    "lkrfy vpdgx mzhsn wqbtj yfkld rxvgp ozcwb jlnqm hdkrs zxqlb vfwgt pmjrk ghdnw sbtcv "
    "kqzrf lwxmd ynpgj"
).split()
TEXTO_LIXO = "\n".join(
    " ".join(_LIXO_PALAVRAS[i:i + 8]) for i in range(0, len(_LIXO_PALAVRAS), 8)
)

CAMPO_ENVELOPE = ("ID do envelope", "ENV-0000-FICTICIO")
CAMPO_TESTEMUNHA = ("Testemunha 1", "Testemunha Ficticia A")
CAMPO_ACEITE = "Aceite"
ANOTACAO_FICTICIA = "Nota ficticia"


def _pdf_bytes(doc: pymupdf.Document) -> bytes:
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def _png_de_texto(texto: str, dpi: int = 90) -> bytes:
    origem = pymupdf.open()
    pagina = origem.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), texto, fontsize=10, fontname="helv")
    png = pagina.get_pixmap(dpi=dpi).tobytes("png")
    origem.close()
    return png


def _png_cor(rgb: tuple[int, int, int]) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
    pix.set_rect(pix.irect, rgb)
    return pix.tobytes("png")


def _texto(pagina: pymupdf.Page, texto: str, fontsize: float = 10, render_mode: int = 0) -> None:
    pagina.insert_textbox(
        pymupdf.Rect(50, 50, 545, 800), texto, fontsize=fontsize, fontname="helv", render_mode=render_mode
    )


def _imagem_pagina_inteira(pagina: pymupdf.Page, png: bytes) -> None:
    pagina.insert_image(pagina.rect, stream=png, keep_proportion=False)


def pdf_texto(paginas: int = 1) -> bytes:
    doc = pymupdf.open()
    for _ in range(paginas):
        _texto(doc.new_page(), TEXTO_CONTRATO)
    return _pdf_bytes(doc)


def pdf_escaneado(paginas: int = 1) -> bytes:
    png = _png_de_texto(TEXTO_CONTRATO)
    doc = pymupdf.open()
    for _ in range(paginas):
        _imagem_pagina_inteira(doc.new_page(), png)
    return _pdf_bytes(doc)


def pdf_camada_invisivel_lixo() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    _imagem_pagina_inteira(pagina, _png_de_texto(TEXTO_CONTRATO))
    _texto(pagina, TEXTO_LIXO, render_mode=3)
    return _pdf_bytes(doc)


def pdf_camada_invisivel_legivel() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    _imagem_pagina_inteira(pagina, _png_de_texto(TEXTO_CONTRATO))
    _texto(pagina, TEXTO_CONTRATO, render_mode=3)
    return _pdf_bytes(doc)


def pdf_misto() -> bytes:
    doc = pymupdf.open()
    _texto(doc.new_page(), TEXTO_CONTRATO)
    _imagem_pagina_inteira(doc.new_page(), _png_de_texto(TEXTO_CONTRATO))
    return _pdf_bytes(doc)


def adicionar_campo(pagina: pymupdf.Page, nome: str, tipo: int, valor, retangulo) -> None:
    campo = pymupdf.Widget()
    campo.field_name = nome
    campo.field_type = tipo
    campo.rect = pymupdf.Rect(retangulo)
    campo.field_value = valor
    if tipo == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
        campo.on_state = lambda: "Yes"
    pagina.add_widget(campo)


def adicionar_anotacao(pagina: pymupdf.Page, texto: str, retangulo=(50, 320, 400, 350)) -> None:
    pagina.add_freetext_annot(pymupdf.Rect(retangulo), texto, fontsize=10)


def _sem_aparencia_desenhada(pagina: pymupdf.Page) -> None:
    doc = pagina.parent
    alvos = [*(pagina.widgets() or []), *(pagina.annots() or [])]
    for alvo in alvos:
        novo = doc.get_new_xref()
        doc.update_object(novo, "<< /Type /XObject /Subtype /Form /BBox [0 0 1 1] >>")
        doc.update_stream(novo, b"")
        doc.xref_set_key(alvo.xref, "AP", f"<< /N {novo} 0 R >>")


def pdf_formulario(com_texto: bool = True) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    if com_texto:
        _texto(pagina, TEXTO_CONTRATO)
    adicionar_campo(pagina, CAMPO_ENVELOPE[0], pymupdf.PDF_WIDGET_TYPE_TEXT, CAMPO_ENVELOPE[1], (50, 90, 300, 110))
    adicionar_campo(pagina, CAMPO_TESTEMUNHA[0], pymupdf.PDF_WIDGET_TYPE_TEXT, CAMPO_TESTEMUNHA[1], (50, 120, 300, 140))
    adicionar_campo(pagina, CAMPO_ACEITE, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "Yes", (50, 150, 62, 162))
    adicionar_anotacao(pagina, ANOTACAO_FICTICIA)
    _sem_aparencia_desenhada(pagina)
    return _pdf_bytes(doc)


def _pdf_com_senha(senha_dono: str, senha_usuario: str) -> bytes:
    doc = pymupdf.open()
    _texto(doc.new_page(), TEXTO_CONTRATO)
    dados = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw=senha_dono, user_pw=senha_usuario)
    doc.close()
    return dados


def pdf_senha_dono() -> bytes:
    return _pdf_com_senha("dono-ficticio", "")


def pdf_senha_usuario() -> bytes:
    return _pdf_com_senha("dono-ficticio", "usuario-ficticio")


def pdf_pagina_em_branco() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    return _pdf_bytes(doc)


def pdf_controle() -> bytes:
    return pdf_texto(1)


def pdf_imagem_domina_com_rodape() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    altura = pagina.rect.height * 0.8
    pagina.insert_image(
        pymupdf.Rect(0, 0, pagina.rect.width, altura), stream=_png_de_texto(TEXTO_CONTRATO), keep_proportion=False
    )
    _texto(pagina, TEXTO_RODAPE)
    return _pdf_bytes(doc)


def pdf_fundo_imagem_com_texto() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    _imagem_pagina_inteira(pagina, _png_cor((236, 240, 244)))
    _texto(pagina, TEXTO_CONTRATO * 2 + TEXTO_CONTRATO[:400])
    return _pdf_bytes(doc)


def pdf_texto_vetorial(texto: str) -> bytes:
    origem = pymupdf.open()
    pagina = origem.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), texto, fontsize=12, fontname="helv")
    svg = pagina.get_svg_image(text_as_path=True)
    origem.close()
    convertido = pymupdf.open("svg", svg.encode("utf-8"))
    dados = convertido.convert_to_pdf()
    convertido.close()
    return dados


TEXTO_IMAGEM = (
    "CLÁUSULA DO REAJUSTE. Os preços serão reajustados pela variação do IPCA acumulada no período, a partir da "
    "data-base deste contrato fictício."
)
DPI_IMAGEM = 200


def _texto_em_pixmap(texto: str) -> pymupdf.Pixmap:
    origem = pymupdf.open()
    pagina = origem.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), texto, fontsize=14, fontname="helv")
    pix = pagina.get_pixmap(dpi=DPI_IMAGEM, colorspace=pymupdf.csGRAY, alpha=False)
    origem.close()
    return pix


def png_texto() -> bytes:
    return _texto_em_pixmap(TEXTO_IMAGEM).tobytes("png")


def jpeg_texto() -> bytes:
    return _texto_em_pixmap(TEXTO_IMAGEM).tobytes("jpeg")


def _chunk_png(tipo: bytes, dados: bytes) -> bytes:
    return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados) & 0xFFFFFFFF)


def png_cabecalho_gigante(largura: int, altura: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", largura, altura, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk_png(b"IHDR", ihdr)
        + _chunk_png(b"IDAT", zlib.compress(b"\x00"))
        + _chunk_png(b"IEND", b"")
    )


def _tiff(paginas: list[tuple[int, int, bytes]], ordem: str = "<", tipo_campo: int = 4) -> bytes:
    ident = b"II" if ordem == "<" else b"MM"
    posicoes = []
    pos = 8
    for _largura, _altura, pixels in paginas:
        dados_off = pos
        pos += len(pixels) + (len(pixels) % 2)
        posicoes.append((dados_off, pos))
        pos += 2 + 12 * 9 + 4
    primeira_ifd = posicoes[0][1] if posicoes else 0
    saida = bytearray(ident + struct.pack(ordem + "HI", 42, primeira_ifd))
    for indice, (largura, altura, pixels) in enumerate(paginas):
        dados_off, ifd_off = posicoes[indice]
        saida += pixels + (b"\x00" if len(pixels) % 2 else b"")
        assert len(saida) == ifd_off, "layout do TIFF de teste inconsistente"
        proxima = posicoes[indice + 1][1] if indice + 1 < len(paginas) else 0
        campos = [
            (256, tipo_campo, largura),
            (257, tipo_campo, altura),
            (258, 3, 8),
            (259, 3, 1),
            (262, 3, 1),
            (273, 4, dados_off),
            (277, 3, 1),
            (278, 4, altura),
            (279, 4, len(pixels)),
        ]
        entradas = b"".join(_entrada_tiff(tag, tipo, valor, ordem) for tag, tipo, valor in campos)
        saida += struct.pack(ordem + "H", len(campos)) + entradas + struct.pack(ordem + "I", proxima)
    return bytes(saida)


def _entrada_tiff(tag: int, tipo: int, valor: int, ordem: str) -> bytes:
    campo = struct.pack(ordem + "HH", valor, 0) if tipo == 3 else struct.pack(ordem + "I", valor)
    return struct.pack(ordem + "HHI", tag, tipo, 1) + campo


def tiff_multipagina(n: int = 2) -> bytes:
    paginas = []
    for numero in range(1, n + 1):
        pix = _texto_em_pixmap(f"PÁGINA {numero}. {TEXTO_IMAGEM}")
        assert pix.n == 1 and pix.alpha == 0 and pix.stride == pix.width, "pixmap fora do formato do TIFF de teste"
        paginas.append((pix.width, pix.height, bytes(pix.samples)))
    return _tiff(paginas)


def cabecalho_gif(largura: int, altura: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", largura, altura) + b"\x00\x00\x00"


def cabecalho_bmp(largura: int, altura: int) -> bytes:
    return b"BM" + struct.pack("<III", 54, 0, 54) + struct.pack("<IiiHH", 40, largura, altura, 1, 24)


def cabecalho_jpeg(largura: int, altura: int, sof: int = 0xC0, app: int = 0xE0) -> bytes:
    payload_app = b"JFIF\x00" + b"\x00" * 9 if app == 0xE0 else b"Exif\x00\x00" + b"\x00" * 8
    segmento_app = b"\xff" + bytes([app]) + struct.pack(">H", 2 + len(payload_app)) + payload_app
    componentes = bytes([3, 1, 0x22, 0, 2, 0x11, 0, 3, 0x11, 0])
    tamanho_sof = 2 + 1 + 2 + 2 + len(componentes)
    segmento_sof = b"\xff" + bytes([sof]) + struct.pack(">HBHH", tamanho_sof, 8, altura, largura)
    return b"\xff\xd8" + segmento_app + segmento_sof + componentes


def cabecalho_webp(largura: int, altura: int, chunk: str) -> bytes:
    if chunk == "VP8X":
        corpo = b"\x00" * 4 + (largura - 1).to_bytes(3, "little") + (altura - 1).to_bytes(3, "little")
    elif chunk == "VP8 ":
        corpo = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", largura | 0xC000, altura | 0x4000)
    elif chunk == "VP8L":
        bits = (largura - 1) | ((altura - 1) << 14)
        corpo = b"\x2f" + bits.to_bytes(4, "little")
    else:
        raise ValueError(f"chunk WEBP desconhecido no teste: {chunk!r}")
    chunk_bytes = chunk.encode("ascii") + struct.pack("<I", len(corpo)) + corpo
    return b"RIFF" + struct.pack("<I", 4 + len(chunk_bytes)) + b"WEBP" + chunk_bytes


def heic_falso() -> bytes:
    return b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64


def cabecalho_tiff(largura: int, altura: int, ordem: str = "<", tipo_campo: int = 4) -> bytes:
    return _tiff([(largura, altura, b"")], ordem, tipo_campo)


def tiff_com_pagina_gigante() -> bytes:
    pix = _texto_em_pixmap(TEXTO_IMAGEM)
    return _tiff([(pix.width, pix.height, bytes(pix.samples)), (20000, 20000, b"\x00")])


def tiff_com_resolucoes(paginas: list[tuple[int, int, bytes, int]]) -> bytes:
    saida = bytearray(b"II" + struct.pack("<HI", 42, 0))
    ponteiro = 4
    for largura, altura, pixels, dpi in paginas:
        dados_off = len(saida)
        saida += pixels + (b"\x00" if len(pixels) % 2 else b"")
        racional = len(saida)
        saida += struct.pack("<II", dpi, 1) + struct.pack("<II", dpi, 1)
        campos = [
            (256, 3, largura), (257, 3, altura), (258, 3, 8), (259, 3, 1), (262, 3, 1), (273, 4, dados_off),
            (277, 3, 1), (278, 4, altura), (279, 4, len(pixels)), (282, 5, racional), (283, 5, racional + 8),
            (296, 3, 2),
        ]
        ifd = len(saida)
        saida += struct.pack("<H", len(campos))
        saida += b"".join(_entrada_tiff(tag, tipo, valor, "<") for tag, tipo, valor in campos)
        struct.pack_into("<I", saida, ponteiro, ifd)
        ponteiro = len(saida)
        saida += struct.pack("<I", 0)
    return bytes(saida)


def bmp_pequeno() -> bytes:
    linha = bytes([0, 0, 255, 0, 255, 0]) + b"\x00\x00"
    pixels = linha * 2
    cabecalho = b"BM" + struct.pack("<IHHI", 54 + len(pixels), 0, 0, 54)
    dib = struct.pack("<IiiHHIIiiII", 40, 2, 2, 1, 24, 0, len(pixels), 2835, 2835, 0, 0)
    return cabecalho + dib + pixels
