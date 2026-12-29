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


def _falso_com_registro(monkeypatch) -> list:
    enviadas: list = []

    def registra(png, config):
        enviadas.append(dimensoes_imagem(png, "png"))
        return ResultadoOCR(texto="TEXTO", confianca_media=90.0, palavras=1, palavras_baixa_confianca=0, estrategia="f")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", registra)
    return enviadas


def _exif(jpg: bytes, orientacao: int) -> bytes:
    exif = (
        b"Exif\x00\x00" + b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", 1)
        + struct.pack(">HHI", 0x0112, 3, 1) + struct.pack(">HH", orientacao, 0) + struct.pack(">I", 0)
    )
    return jpg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpg[2:]


def _jpeg_com_densidade(texto_jpg: bytes, densidade_x: int, densidade_y: int, unidade: int = 1) -> bytes:
    dados = bytearray(texto_jpg)
    pos_jfif = dados.find(b"JFIF\x00")
    assert pos_jfif > 0, "premissa do teste: o JPEG gerado tem o APP0 JFIF"
    pos_unidade = pos_jfif + 5 + 2
    dados[pos_unidade] = unidade
    struct.pack_into(">HH", dados, pos_unidade + 1, densidade_x, densidade_y)
    return bytes(dados)


def _png_com_phys(png: bytes, ppm_x: int, ppm_y: int) -> bytes:
    corpo = struct.pack(">IIB", ppm_x, ppm_y, 1)
    chunk = struct.pack(">I", len(corpo)) + b"pHYs" + corpo
    chunk += struct.pack(">I", _crc(b"pHYs" + corpo))
    return png[:8] + png[8:33] + chunk + png[33:]


def _crc(dados: bytes) -> int:
    import zlib

    return zlib.crc32(dados) & 0xFFFFFFFF


def _tiff_anisotropico(largura: int, altura: int, px: bytes, xres: int, yres: int, orientacao: int) -> bytes:
    dados_px_off = 8
    pos = dados_px_off + len(px) + (len(px) % 2)
    xres_off = pos
    yres_off = pos + 8
    ifd = yres_off + 8
    saida = bytearray(b"II" + struct.pack("<HI", 42, ifd))
    saida += px + (b"\x00" if len(px) % 2 else b"")
    saida += struct.pack("<II", xres, 1) + struct.pack("<II", yres, 1)
    campos = [
        (256, 3, largura), (257, 3, altura), (258, 3, 8), (259, 3, 1), (262, 3, 1), (273, 4, dados_px_off),
        (274, 3, orientacao), (277, 3, 1), (278, 4, altura), (279, 4, len(px)),
        (282, 5, xres_off), (283, 5, yres_off), (296, 3, 2),
    ]
    saida += struct.pack("<H", len(campos))
    saida += b"".join(sint._entrada_tiff(tag, tipo, valor, "<") for tag, tipo, valor in campos)
    saida += struct.pack("<I", 0)
    return bytes(saida)


PX_TEXTO = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
W, H = PX_TEXTO.width, PX_TEXTO.height


def test_densidade_300x100_pixmap_exato_1653_por_2339(tmp_path, monkeypatch):
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "d.jpg", _jpeg_com_densidade(PX_TEXTO.tobytes("jpeg"), 300, 100)), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [(W, H)], (enviadas, (W, H))


@pytest.mark.parametrize("dx, dy", [(300, 100), (100, 300), (72, 600), (600, 72), (200, 50)],
                         ids=["300x100", "100x300", "72x600", "600x72", "200x50"])
def test_densidades_diferentes_varias_razoes_pixmap_exato(tmp_path, monkeypatch, dx, dy):
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "d.jpg", _jpeg_com_densidade(PX_TEXTO.tobytes("jpeg"), dx, dy)), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [(W, H)], (dx, dy, enviadas)


@pytest.mark.parametrize("orientacao", [1, 2, 3, 4, 5, 6, 7, 8], ids=[f"exif_{o}" for o in range(1, 9)])
@pytest.mark.parametrize("dx, dy", [(300, 100), (100, 300)], ids=["300x100", "100x300"])
def test_densidade_anisotropica_com_exif_proporcao_e_texto(tmp_path, monkeypatch, orientacao, dx, dy):
    jpg = _exif(_jpeg_com_densidade(PX_TEXTO.tobytes("jpeg"), dx, dy), orientacao)
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "rot.jpg", jpg), com_ocr())
    assert doc.status == "ok", (orientacao, dx, dy, doc.status, doc.motivo)
    esperado = (W, H) if orientacao <= 4 else (H, W)
    assert enviadas == [esperado], (orientacao, dx, dy, enviadas, esperado)


@pytest.mark.parametrize("orientacao", [1, 6, 8], ids=["exif_1", "exif_6", "exif_8"])
def test_densidade_anisotropica_com_exif_mantem_o_texto_com_ocr_real(tmp_path, orientacao):
    jpg = _exif(_jpeg_com_densidade(PX_TEXTO.tobytes("jpeg"), 300, 100), orientacao)
    doc = ler_imagem(_gravar(tmp_path, "rot_ocr.jpg", jpg), com_ocr())
    assert doc.paginas, (orientacao, doc.status, doc.motivo)
    texto = normalizar(doc.paginas[0].texto)
    assert "REAJUSTE" in texto and "IPCA" in texto, f"exif={orientacao}: texto perdido ({doc.status}): {texto[:60]!r}"


def test_png_phys_anisotropico_proporcao_e_texto(tmp_path, monkeypatch):
    png = _png_com_phys(PX_TEXTO.tobytes("png"), 11811, 3937)
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "aniso.png", png), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [(W, H)], enviadas


def test_png_phys_anisotropico_com_ocr_real(tmp_path):
    png = _png_com_phys(PX_TEXTO.tobytes("png"), 11811, 3937)
    doc = ler_imagem(_gravar(tmp_path, "aniso_ocr.png", png), com_ocr())
    assert doc.paginas, (doc.status, doc.motivo)
    texto = normalizar(doc.paginas[0].texto)
    assert "REAJUSTE" in texto and "IPCA" in texto, f"texto perdido ({doc.status}): {texto[:60]!r}"


@pytest.mark.parametrize("orientacao", [1, 6], ids=["exif_1", "tiff_274_6"])
def test_tiff_anisotropico_com_orientacao_area_e_texto(tmp_path, monkeypatch, orientacao):
    px = bytes(PX_TEXTO.samples)
    dados = _tiff_anisotropico(W, H, px, xres=300, yres=100, orientacao=orientacao)
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "aniso.tif", dados), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert len(enviadas) == 1 and enviadas[0][0] * enviadas[0][1] == W * H, enviadas


def test_tiff_anisotropico_com_ocr_real(tmp_path):
    px = bytes(PX_TEXTO.samples)
    dados = _tiff_anisotropico(W, H, px, xres=300, yres=100, orientacao=1)
    doc = ler_imagem(_gravar(tmp_path, "aniso_ocr.tif", dados), com_ocr())
    assert doc.paginas, (doc.status, doc.motivo)
    texto = normalizar(doc.paginas[0].texto)
    assert "REAJUSTE" in texto and "IPCA" in texto, f"texto perdido ({doc.status}): {texto[:60]!r}"


@pytest.mark.parametrize(
    "dx, dy, unidade",
    [(1, 65535, 1), (65535, 1, 1), (0, 0, 1), (0, 300, 1), (300, 0, 1), (300, 100, 0), (300, 100, 2), (1, 1, 1)],
    ids=["1x65535", "65535x1", "0x0", "0x300", "300x0", "aspecto_sem_unidade", "dpcm", "1x1"],
)
def test_densidades_extremas_nao_levantam(tmp_path, monkeypatch, dx, dy, unidade):
    jpg = _jpeg_com_densidade(PX_TEXTO.tobytes("jpeg"), dx, dy, unidade)
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "ext.jpg", jpg), com_ocr())
    assert doc.status in {"ok", "parcial", "nao_lido"}, (dx, dy, unidade, doc.status)
    assert "REAJUSTE" not in (doc.motivo or "").upper(), "motivo não pode trazer texto da imagem"
    if doc.status == "ok":
        assert enviadas and all(a > 0 and b > 0 for a, b in enviadas), enviadas


def test_densidade_extrema_com_ocr_real_nao_levanta(tmp_path):
    jpg = _jpeg_com_densidade(PX_TEXTO.tobytes("jpeg"), 1, 65535)
    doc = ler_imagem(_gravar(tmp_path, "ext_ocr.jpg", jpg), com_ocr())
    assert doc.status in {"ok", "parcial", "nao_lido"}, doc.status
    assert "REAJUSTE" not in (doc.motivo or "").upper()


def test_teto_com_rotacao_e_densidade_anisotropica_recusa_por_cabecalho(tmp_path, monkeypatch):
    jpg = _exif(_jpeg_cinza_com_densidade(9000, 7000, 300, 100), 6)
    chamadas = []

    def proibido(*_a, **_k):
        chamadas.append(1)
        raise AssertionError("não devia decodificar imagem acima do teto")

    monkeypatch.setattr(pymupdf, "open", proibido)
    doc = ler_imagem(_gravar(tmp_path, "teto.jpg", jpg), com_ocr())
    assert doc.status == "nao_lido", doc.status
    assert doc.motivo and doc.motivo.startswith("imagem_grande_demais"), doc.motivo
    assert not chamadas


def test_logo_abaixo_do_teto_com_rotacao_e_densidade_e_lido(tmp_path, monkeypatch):
    jpg = _exif(_jpeg_cinza_com_densidade(7000, 8000, 300, 100), 6)
    enviadas = _falso_com_registro(monkeypatch)
    doc = ler_imagem(_gravar(tmp_path, "quase.jpg", jpg), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [(8000, 7000)], enviadas


def _jpeg_cinza_com_densidade(largura: int, altura: int, dx: int, dy: int) -> bytes:
    cinza = pymupdf.Pixmap(pymupdf.csGRAY, largura, altura, b"\xff" * (largura * altura), False)
    return _jpeg_com_densidade(cinza.tobytes("jpeg"), dx, dy)
