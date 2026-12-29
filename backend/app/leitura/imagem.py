from __future__ import annotations

import struct
import time
from collections.abc import Callable
from pathlib import Path

import pymupdf

from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.ocr import MAX_PIXELS_GIRAR, ErroOCR, _dimensoes_png
from app.leitura.pdf import (
    CODIGO_ERRO_NA_PAGINA,
    CODIGO_ERRO_OCR,
    ConfigLeituraPdf,
    EstadoLeitura,
    NaoLida,
    _se_memoria_levanta,
    montar_documento,
    ocr_de_png,
    portao_ocr,
)
from app.leitura.tipo import detectar_tipo

MAX_PIXELS_IMAGEM = MAX_PIXELS_GIRAR
BYTES_CABECALHO = 1_048_576
DPI_SEM_RESOLUCAO = 96
CODIGO_IMAGEM_GRANDE_DEMAIS = "imagem_grande_demais"
TIPOS_IMAGEM = ("png", "jpeg", "gif", "tiff", "bmp", "webp", "heic")
SEM_SUPORTE = {
    "heic": "instale o suporte a HEIC ou converta para JPEG ou PNG",
    "webp": "o leitor instalado não abre WebP; converta para PNG ou JPEG",
}
BLOCO_FIM_JPEG = 1 << 20
_MARCADORES_SOF = frozenset(m for m in range(0xC0, 0xD0) if m not in (0xC4, 0xC8, 0xCC))


def _valida(largura: int, altura: int) -> tuple[int, int] | None:
    return (largura, altura) if largura > 0 and altura > 0 else None


def _png(cabecalho: bytes) -> tuple[int, int] | None:
    try:
        return _dimensoes_png(cabecalho)
    except ErroOCR:
        return None


def _gif(cabecalho: bytes) -> tuple[int, int] | None:
    if len(cabecalho) < 10 or cabecalho[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    largura, altura = struct.unpack_from("<HH", cabecalho, 6)
    return _valida(largura, altura)


def _bmp(cabecalho: bytes) -> tuple[int, int] | None:
    if len(cabecalho) < 26 or cabecalho[:2] != b"BM":
        return None
    largura, altura = struct.unpack_from("<ii", cabecalho, 18)
    return _valida(abs(largura), abs(altura))


def _jpeg(cabecalho: bytes) -> tuple[int, int] | None:
    if cabecalho[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos + 4 <= len(cabecalho):
        if cabecalho[pos] != 0xFF:
            return None
        marcador = cabecalho[pos + 1]
        if marcador == 0xFF:
            pos += 1
            continue
        if marcador in (0x01, 0xD8) or 0xD0 <= marcador <= 0xD7:
            pos += 2
            continue
        if marcador in (0xD9, 0xDA):
            return None
        tamanho = struct.unpack_from(">H", cabecalho, pos + 2)[0]
        if tamanho < 2:
            return None
        if marcador in _MARCADORES_SOF:
            if pos + 9 > len(cabecalho):
                return None
            altura, largura = struct.unpack_from(">HH", cabecalho, pos + 5)
            return _valida(largura, altura)
        pos += 2 + tamanho
    return None


def _webp(cabecalho: bytes) -> tuple[int, int] | None:
    if len(cabecalho) < 25 or cabecalho[:4] != b"RIFF" or cabecalho[8:12] != b"WEBP":
        return None
    chunk = cabecalho[12:16]
    if chunk == b"VP8X" and len(cabecalho) >= 30:
        largura = 1 + int.from_bytes(cabecalho[24:27], "little")
        altura = 1 + int.from_bytes(cabecalho[27:30], "little")
        return _valida(largura, altura)
    if chunk == b"VP8 " and len(cabecalho) >= 30:
        largura, altura = struct.unpack_from("<HH", cabecalho, 26)
        return _valida(largura & 0x3FFF, altura & 0x3FFF)
    if chunk == b"VP8L" and cabecalho[20] == 0x2F:
        bits = int.from_bytes(cabecalho[21:25], "little")
        return _valida((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    return None


def _tiff(cabecalho: bytes) -> tuple[int, int] | None:
    if cabecalho[:4] == b"II*\x00":
        ordem = "<"
    elif cabecalho[:4] == b"MM\x00*":
        ordem = ">"
    else:
        return None
    ifd = struct.unpack_from(ordem + "I", cabecalho, 4)[0]
    if ifd + 2 > len(cabecalho):
        return None
    total_entradas = struct.unpack_from(ordem + "H", cabecalho, ifd)[0]
    largura = altura = None
    for indice in range(total_entradas):
        entrada = ifd + 2 + 12 * indice
        if entrada + 12 > len(cabecalho):
            return None
        tag, tipo, contagem = struct.unpack_from(ordem + "HHI", cabecalho, entrada)
        if tag not in (256, 257):
            continue
        valor = _valor_tiff(cabecalho, ordem, entrada, tipo, contagem)
        if valor is None:
            return None
        if tag == 256:
            largura = valor
        else:
            altura = valor
    if largura is None or altura is None:
        return None
    return _valida(largura, altura)


def _valor_tiff(cabecalho: bytes, ordem: str, entrada: int, tipo: int, contagem: int) -> int | None:
    if contagem < 1 or tipo not in (3, 4):
        return None
    tamanho = 2 if tipo == 3 else 4
    posicao = entrada + 8 if tamanho * contagem <= 4 else struct.unpack_from(ordem + "I", cabecalho, entrada + 8)[0]
    if posicao + tamanho > len(cabecalho):
        return None
    return struct.unpack_from(ordem + ("H" if tipo == 3 else "I"), cabecalho, posicao)[0]


_LEITORES_DIMENSAO = {"png": _png, "jpeg": _jpeg, "gif": _gif, "tiff": _tiff, "bmp": _bmp, "webp": _webp}


def dimensoes_imagem(cabecalho: bytes, tipo: str) -> tuple[int, int] | None:
    leitor = _LEITORES_DIMENSAO.get(tipo)
    if leitor is None:
        return None
    try:
        return leitor(cabecalho)
    except (struct.error, IndexError):
        return None


def _jpeg_tem_fim(caminho: Path) -> bool:
    ultimo = b""
    with open(caminho, "rb") as arquivo:
        while bloco := arquivo.read(BLOCO_FIM_JPEG):
            if b"\xff\xd9" in ultimo + bloco:
                return True
            ultimo = bloco[-1:]
    return False


def _nao_lido(tipo: str, motivo: str) -> DocumentoLido:
    return DocumentoLido(tipo_real=tipo, status="nao_lido", motivo=motivo)


def _tamanho_da_pagina(
    pagina: pymupdf.Page, numero: int, dimensoes_cabecalho: tuple[int, int] | None
) -> tuple[int, int] | None:
    infos = pagina.get_image_info()
    if infos:
        maior = max(infos, key=lambda info: info["width"] * info["height"])
        return _valida(maior["width"], maior["height"])
    return dimensoes_cabecalho if numero == 1 else None


def _zoom(pagina: pymupdf.Page, tamanho: tuple[int, int] | None) -> tuple[float, float]:
    largura_pt, altura_pt = pagina.rect.width, pagina.rect.height
    if tamanho is None or largura_pt <= 0 or altura_pt <= 0:
        padrao = DPI_SEM_RESOLUCAO / 72
        return padrao, padrao
    largura_px, altura_px = tamanho
    girada = None
    try:
        infos = pagina.get_image_info()
    except (ValueError, RuntimeError):
        infos = []
    transform = infos[0].get("transform") if infos else None
    if transform:
        girada = abs(transform[1]) > abs(transform[0])
    if girada is None:
        proporcao = largura_pt / altura_pt
        girada = abs(altura_px / largura_px - proporcao) < abs(largura_px / altura_px - proporcao)
    if girada:
        return altura_px / largura_pt, largura_px / altura_pt
    return largura_px / largura_pt, altura_px / altura_pt


def _pagina_da_imagem(
    pagina: pymupdf.Page, numero: int, dimensoes_cabecalho: tuple[int, int] | None, estado: EstadoLeitura
) -> PaginaLida | str:
    falha = portao_ocr(estado)
    if falha is not None:
        return falha
    tamanho = _tamanho_da_pagina(pagina, numero, dimensoes_cabecalho)
    if tamanho is not None and tamanho[0] * tamanho[1] > MAX_PIXELS_IMAGEM:
        return CODIGO_IMAGEM_GRANDE_DEMAIS
    zoom = _zoom(pagina, tamanho)
    pix = pagina.get_pixmap(matrix=pymupdf.Matrix(*zoom), colorspace=pymupdf.csGRAY, alpha=False)
    if pix.width * pix.height > MAX_PIXELS_IMAGEM:
        return CODIGO_ERRO_OCR
    return ocr_de_png(pix.tobytes("png"), numero, estado, alertas=[])


def ler_imagem(
    caminho: str | Path, config: ConfigLeituraPdf, relogio: Callable[[], float] = time.monotonic
) -> DocumentoLido:
    inicio = relogio()
    caminho = Path(caminho)
    tipo = detectar_tipo(caminho)
    if tipo not in TIPOS_IMAGEM:
        return _nao_lido(tipo, f"formato_nao_suportado ({tipo})")

    with open(caminho, "rb") as arquivo:
        cabecalho = arquivo.read(BYTES_CABECALHO)
    dimensoes = dimensoes_imagem(cabecalho, tipo)
    if dimensoes is not None and dimensoes[0] * dimensoes[1] > MAX_PIXELS_IMAGEM:
        mp = dimensoes[0] * dimensoes[1] / 1_000_000
        return _nao_lido(
            tipo,
            f"imagem_grande_demais ({mp:.1f} MP; limite de {MAX_PIXELS_IMAGEM // 1_000_000} MP)",
        )
    if tipo == "jpeg" and not _jpeg_tem_fim(caminho):
        return _nao_lido(tipo, "arquivo_truncado (jpeg): sem o fim da imagem (FF D9); baixe o arquivo de novo")

    try:
        doc = pymupdf.open(str(caminho))
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        if tipo in SEM_SUPORTE:
            return _nao_lido(tipo, f"formato_nao_suportado ({tipo}): {SEM_SUPORTE[tipo]}")
        return _nao_lido(tipo, f"erro_ao_abrir ({type(erro).__name__})")
    try:
        return _ler_paginas(doc, tipo, dimensoes, EstadoLeitura(config=config, relogio=relogio, inicio=inicio))
    finally:
        doc.close()


def _ler_paginas(
    doc: pymupdf.Document, tipo: str, dimensoes: tuple[int, int] | None, estado: EstadoLeitura
) -> DocumentoLido:
    total = doc.page_count
    paginas: list[PaginaLida] = []
    nao_lidas: list[NaoLida] = []
    try:
        if total:
            doc[0].get_image_info()
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        return _nao_lido(tipo, f"erro_ao_abrir ({type(erro).__name__})")
    for indice in range(min(total, estado.config.max_paginas)):
        try:
            resultado = _pagina_da_imagem(doc[indice], indice + 1, dimensoes, estado)
        except MemoryError:
            raise
        except Exception as erro:
            _se_memoria_levanta(erro)
            nao_lidas.append(NaoLida(numero=indice + 1, codigo=CODIGO_ERRO_NA_PAGINA, motivos=[]))
            continue
        if isinstance(resultado, PaginaLida):
            paginas.append(resultado)
        else:
            nao_lidas.append(NaoLida(numero=indice + 1, codigo=resultado, motivos=[]))
    return montar_documento(
        tipo, paginas, nao_lidas, total, total > estado.config.max_paginas, estado.config.max_paginas
    )
