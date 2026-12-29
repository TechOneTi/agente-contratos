from __future__ import annotations

import struct
import unicodedata

import pymupdf
import pytest

from app.leitura import pdf as modulo_pdf
from app.leitura.imagem import dimensoes_imagem, ler_imagem
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import ConfigLeituraPdf
from tests import pdfs_sinteticos as sint


def com_ocr() -> ConfigLeituraPdf:
    return ConfigLeituraPdf(ocr=ConfigOCR(ativo=True))


def normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


def _gravar(tmp_path, nome, dados):
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _exif(jpg: bytes, orientacao: int) -> bytes:
    exif = (
        b"Exif\x00\x00" + b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", 1)
        + struct.pack(">HHI", 0x0112, 3, 1) + struct.pack(">HH", orientacao, 0) + struct.pack(">I", 0)
    )
    return jpg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpg[2:]


def _jpeg_cinza(largura: int, altura: int) -> bytes:
    return pymupdf.Pixmap(pymupdf.csGRAY, largura, altura, b"\xff" * (largura * altura), False).tobytes("jpeg")


def _falso_com_registro(monkeypatch) -> list:
    enviadas: list = []

    def registra(png, config):
        enviadas.append(dimensoes_imagem(png, "png"))
        return ResultadoOCR(texto="TEXTO", confianca_media=90.0, palavras=1, palavras_baixa_confianca=0, estrategia="f")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", registra)
    return enviadas


@pytest.mark.parametrize(
    "orientacao, esperado",
    [
        (1, (6000, 3000)), (2, (6000, 3000)), (3, (6000, 3000)), (4, (6000, 3000)),
        (5, (3000, 6000)), (6, (3000, 6000)), (7, (3000, 6000)), (8, (3000, 6000)),
    ],
    ids=[f"exif_{o}" for o in range(1, 9)],
)
def test_jpeg_18_mp_todas_as_orientacoes_ok(tmp_path, monkeypatch, orientacao, esperado):
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "g.jpg", _exif(_jpeg_cinza(6000, 3000), orientacao)), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [esperado], enviadas


@pytest.mark.parametrize("orientacao", [1, 3, 6, 8], ids=["exif_1", "exif_3", "exif_6", "exif_8"])
def test_quadrada_girada_ok(tmp_path, monkeypatch, orientacao):
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "q.jpg", _exif(_jpeg_cinza(6000, 6000), orientacao)), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [(6000, 6000)], enviadas


@pytest.mark.parametrize("orientacao, esperado", [(None, (100, 20000)), (6, (20000, 100)), (8, (20000, 100)),
                                                  (5, (20000, 100)), (7, (20000, 100))],
                         ids=["reta", "exif_6", "exif_8", "exif_5", "exif_7"])
def test_estreita_100_por_20000_girada_ok(tmp_path, monkeypatch, orientacao, esperado):
    enviadas = _falso_com_registro(monkeypatch)
    jpg = _jpeg_cinza(100, 20000)
    dados = jpg if orientacao is None else _exif(jpg, orientacao)
    doc = ler_imagem(_gravar(tmp_path, "e.jpg", dados), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [esperado], enviadas


def _tiff_paginas_com_orientacao(paginas: list[tuple[int, int, bytes, int]]) -> bytes:
    posicoes = []
    pos = 8
    for _w, _h, px, _o in paginas:
        dados_off = pos
        pos += len(px) + (len(px) % 2)
        posicoes.append((dados_off, pos))
        pos += 2 + 12 * 10 + 4
    saida = bytearray(b"II" + struct.pack("<HI", 42, posicoes[0][1]))
    for indice, (largura, altura, px, orientacao) in enumerate(paginas):
        dados_off, ifd = posicoes[indice]
        saida += px + (b"\x00" if len(px) % 2 else b"")
        assert len(saida) == ifd
        proxima = posicoes[indice + 1][1] if indice + 1 < len(paginas) else 0
        campos = [
            (256, 3, largura), (257, 3, altura), (258, 3, 8), (259, 3, 1), (262, 3, 1), (273, 4, dados_off),
            (274, 3, orientacao), (277, 3, 1), (278, 4, altura), (279, 4, len(px)),
        ]
        saida += struct.pack("<H", len(campos))
        saida += b"".join(sint._entrada_tiff(tag, tipo, valor, "<") for tag, tipo, valor in campos)
        saida += struct.pack("<I", proxima)
    return bytes(saida)


def test_tiff_paginas_com_orientacoes_diferentes_todas_lidas(tmp_path, monkeypatch):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    px = bytes(pix.samples)
    w, h = pix.width, pix.height
    dados = _tiff_paginas_com_orientacao([(w, h, px, 6), (w, h, px, 1), (w, h, px, 8), (w, h, px, 3)])
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "orient.tif", dados), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert [p.numero for p in doc.paginas] == [1, 2, 3, 4]
    assert len(enviadas) == 4 and all(a * b == w * h for a, b in enviadas), enviadas


def _jpeg_com_densidade(texto_jpg: bytes, densidade_x: int, densidade_y: int) -> bytes:
    dados = bytearray(texto_jpg)
    pos_jfif = dados.find(b"JFIF\x00")
    assert pos_jfif > 0, "premissa do teste: o JPEG gerado tem o APP0 JFIF"
    pos_unidade = pos_jfif + 5 + 2
    dados[pos_unidade] = 1
    struct.pack_into(">HH", dados, pos_unidade + 1, densidade_x, densidade_y)
    return bytes(dados)


def test_jpeg_densidade_x_diferente_de_y_proporcao_preservada(tmp_path, monkeypatch):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    dados = _jpeg_com_densidade(pix.tobytes("jpeg"), 300, 100)
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "aniso.jpg", dados), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    largura, altura = enviadas[0]
    assert abs(largura / altura - pix.width / pix.height) < 0.02, (
        f"pixmap enviado ao OCR {largura}×{altura} não tem a proporção da imagem {pix.width}×{pix.height}"
    )


def test_jpeg_densidade_x_diferente_de_y_nao_perde_texto(tmp_path):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    dados = _jpeg_com_densidade(pix.tobytes("jpeg"), 300, 100)
    doc = ler_imagem(_gravar(tmp_path, "aniso_ocr.jpg", dados), com_ocr())
    assert doc.paginas, (doc.status, doc.motivo)
    texto = normalizar(doc.paginas[0].texto)
    assert "REAJUSTE" in texto and "IPCA" in texto, f"texto perdido (status={doc.status}): {texto[:60]!r}..."


def test_jpeg_densidade_igual_nos_dois_eixos_controle(tmp_path):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    dados = _jpeg_com_densidade(pix.tobytes("jpeg"), 200, 200)
    doc = ler_imagem(_gravar(tmp_path, "iso_ocr.jpg", dados), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    texto = normalizar(doc.paginas[0].texto)
    assert "REAJUSTE" in texto and "IPCA" in texto
