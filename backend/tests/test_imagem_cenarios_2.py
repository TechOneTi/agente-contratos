from __future__ import annotations

import struct

import pymupdf

from app.leitura import imagem as modulo_imagem
from app.leitura import pdf as modulo_pdf
from app.leitura.imagem import ler_imagem
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import ConfigLeituraPdf
from tests import pdfs_sinteticos as sint
from tests.test_imagem_cenarios import _tiff_com_resolucao


def com_ocr() -> ConfigLeituraPdf:
    return ConfigLeituraPdf(ocr=ConfigOCR(ativo=True))


def ocr_falso(png, config):
    return ResultadoOCR(texto="IPCA", confianca_media=90.0, palavras=1, palavras_baixa_confianca=0, estrategia="falso")


def _gravar(tmp_path, nome, dados):
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _com_orientacao_exif(jpg: bytes, orientacao: int) -> bytes:
    exif = (
        b"Exif\x00\x00" + b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", 1)
        + struct.pack(">HHI", 0x0112, 3, 1) + struct.pack(">HH", orientacao, 0) + struct.pack(">I", 0)
    )
    return jpg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpg[2:]


def test_jpeg_girado_por_exif_com_18_mp_nao_e_recusado(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso)
    pix = pymupdf.Pixmap(pymupdf.csGRAY, 6000, 3000, b"\xff" * (6000 * 3000), False)
    girada = _com_orientacao_exif(pix.tobytes("jpeg"), 6)
    doc = ler_imagem(_gravar(tmp_path, "girada.jpg", girada), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert [p.numero for p in doc.paginas] == [1]


def test_controle_jpeg_18_mp_sem_orientacao_passa(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso)
    pix = pymupdf.Pixmap(pymupdf.csGRAY, 6000, 3000, b"\xff" * (6000 * 3000), False)
    doc = ler_imagem(_gravar(tmp_path, "reta.jpg", pix.tobytes("jpeg")), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)


def test_tiff_com_dpi_zero_ou_enorme_nao_levanta(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso)
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    px = (pix.width, pix.height, bytes(pix.samples))
    for dpi in (0, 1, 4_294_967_295):
        doc = ler_imagem(_gravar(tmp_path, f"dpi_{dpi}.tif", _tiff_com_resolucao([(*px, dpi)])), com_ocr())
        assert doc.status in {"ok", "parcial", "nao_lido"}, (dpi, doc.motivo)
        assert doc.motivo is None or "Traceback" not in doc.motivo


def test_tiff_duas_paginas_sem_get_image_info_segue_pelo_padrao(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso)
    monkeypatch.setattr(pymupdf.Page, "get_image_info", lambda self, *a, **k: [])
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    px = (pix.width, pix.height, bytes(pix.samples))
    doc = ler_imagem(_gravar(tmp_path, "sem_info.tif", sint.tiff_com_resolucoes([(*px, 72), (*px, 300)])), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert [p.numero for p in doc.paginas] == [1, 2]


def test_tamanho_da_pagina_escolhe_a_maior_e_trata_vazio():
    class Pagina:
        def __init__(self, infos):
            self._infos = infos

        def get_image_info(self):
            return self._infos

    pagina = Pagina([{"width": 10, "height": 10}, {"width": 300, "height": 200}])
    assert modulo_imagem._tamanho_da_pagina(pagina, 1, (5, 5)) == (300, 200)
    vazia = Pagina([])
    assert modulo_imagem._tamanho_da_pagina(vazia, 1, (640, 480)) == (640, 480)
    assert modulo_imagem._tamanho_da_pagina(vazia, 2, (640, 480)) is None
    zerada = Pagina([{"width": 0, "height": 0}])
    assert modulo_imagem._tamanho_da_pagina(zerada, 1, (640, 480)) is None


def test_zoom_com_rect_de_largura_zero_nao_divide_por_zero():
    class Pagina:
        rect = pymupdf.Rect(0, 0, 0, 100)

    padrao = modulo_imagem.DPI_SEM_RESOLUCAO / 72
    assert modulo_imagem._zoom(Pagina(), (300, 200)) == (padrao, padrao)
    assert modulo_imagem._zoom(Pagina(), None) == (padrao, padrao)
