from __future__ import annotations

import random
import struct
import unicodedata
from pathlib import Path

import pymupdf
import pytest

from app.leitura import imagem as modulo_imagem
from app.leitura import pdf as modulo_pdf
from app.leitura import processo
from app.leitura.imagem import (
    BYTES_CABECALHO,
    CODIGO_IMAGEM_GRANDE_DEMAIS,
    _pagina_da_imagem,
    _zoom,
    dimensoes_imagem,
    ler_imagem,
)
from app.leitura.modelo import ALERTA_BAIXA_CONFIANCA, DocumentoLido, PaginaLida
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import CODIGO_ERRO_OCR, ConfigLeituraPdf, EstadoLeitura, montar_documento, ocr_de_png
from app.leitura.processo import ler_isolado
from tests import pdfs_sinteticos as sint


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def com_ocr(**kwargs) -> ConfigLeituraPdf:
    return ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), **kwargs)


def resultado_falso(texto: str = "TEXTO LIDO", confianca: float = 90.0, palavras: int = 3) -> ResultadoOCR:
    return ResultadoOCR(
        texto=texto, confianca_media=confianca, palavras=palavras, palavras_baixa_confianca=0, estrategia="falso"
    )


def ocr_falso(texto: str = "TEXTO LIDO", confianca: float = 90.0, palavras: int = 3):
    def falso(png, config):
        return resultado_falso(texto, confianca, palavras)

    return falso


def normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


def _proibido(*_args, **_kwargs):
    raise AssertionError("a imagem foi aberta ou decodificada antes da conferência do teto")


def test_png_com_texto_ok(tmp_path):
    arq = _gravar(tmp_path, "contrato.png", sint.png_texto())
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "png"
    assert [p.origem for p in doc.paginas] == ["ocr"]
    assert doc.paginas[0].confianca_ocr is not None and doc.paginas[0].confianca_ocr > 0
    texto = normalizar(doc.paginas[0].texto)
    assert "REAJUSTE" in texto and "IPCA" in texto


def test_jpeg_com_texto_ok(tmp_path):
    arq = _gravar(tmp_path, "contrato.jpg", sint.jpeg_texto())
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "jpeg"
    assert [p.origem for p in doc.paginas] == ["ocr"]
    texto = normalizar(doc.paginas[0].texto)
    assert "REAJUSTE" in texto and "IPCA" in texto


def test_tiff_duas_paginas(tmp_path):
    arq = _gravar(tmp_path, "digitalizado.tif", sint.tiff_multipagina(2))
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "tiff"
    assert [p.numero for p in doc.paginas] == [1, 2]
    assert [p.origem for p in doc.paginas] == ["ocr", "ocr"]
    assert "PAGINA 1" in normalizar(doc.paginas[0].texto)
    assert "PAGINA 2" in normalizar(doc.paginas[1].texto)


@pytest.mark.parametrize(
    "cabecalho, extensao",
    [
        (sint.png_cabecalho_gigante(20000, 20000), "png"),
        (sint.cabecalho_gif(20000, 20000), "gif"),
        (sint.cabecalho_bmp(20000, 20000), "bmp"),
        (sint.cabecalho_jpeg(20000, 20000), "jpg"),
        (sint.cabecalho_tiff(20000, 20000), "tif"),
    ],
    ids=["png", "gif", "bmp", "jpeg", "tiff"],
)
def test_imagem_acima_do_teto_recusada_sem_decodificar(tmp_path, monkeypatch, cabecalho, extensao):
    monkeypatch.setattr(pymupdf, "open", _proibido)
    monkeypatch.setattr(pymupdf, "Pixmap", _proibido)
    arq = _gravar(tmp_path, f"gigante.{extensao}", cabecalho)
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "nao_lido"
    assert doc.paginas == []
    assert doc.motivo.startswith("imagem_grande_demais") and "limite de 60 MP" in doc.motivo


def test_imagem_no_teto_passa_da_conferencia(tmp_path, monkeypatch):
    def abre_e_falha(*_args, **_kwargs):
        raise RuntimeError("chegou ao PyMuPDF (teste)")

    monkeypatch.setattr(pymupdf, "open", abre_e_falha)
    arq = _gravar(tmp_path, "no_teto.png", sint.png_cabecalho_gigante(7745, 7745))
    doc = ler_imagem(arq, com_ocr())
    assert doc.motivo == "erro_ao_abrir (RuntimeError)"


def test_pagina_de_tiff_acima_do_teto_nao_vai_ao_ocr(tmp_path, monkeypatch):
    chamadas = []

    def conta(png, config):
        chamadas.append(png)
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", conta)
    arq = _gravar(tmp_path, "pagina_gigante.tif", sint.tiff_com_pagina_gigante())
    doc = ler_imagem(arq, com_ocr())
    assert [p.numero for p in doc.paginas] == [1]
    assert doc.status == "parcial"
    assert len(chamadas) == 1
    assert doc.metadados["paginas_nao_lidas"][0]["numero"] == 2
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "imagem_grande_demais"


def test_pagina_de_tiff_acima_do_teto_via_image_info_sem_get_pixmap(tmp_path, monkeypatch):
    dados = sint.tiff_com_pagina_gigante()
    renderizadas = []
    original = pymupdf.Page.get_pixmap

    def registra(self, *args, **kwargs):
        renderizadas.append(self.number)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_pixmap", registra)
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso())
    arq = _gravar(tmp_path, "pagina_gigante.tif", dados)
    doc = ler_imagem(arq, com_ocr())
    assert renderizadas == [0]
    assert doc.status == "parcial"
    assert [p.numero for p in doc.paginas] == [1]
    nao_lida = doc.metadados["paginas_nao_lidas"][0]
    assert (nao_lida["numero"], nao_lida["codigo"]) == (2, "imagem_grande_demais")


def test_tiff_ifd_depois_de_1_mb_recusado_por_pagina(tmp_path, monkeypatch):
    dados = sint.tiff_com_pagina_gigante()
    ifd1 = struct.unpack_from("<I", dados, 4)[0]
    ifd2 = struct.unpack_from("<I", dados, ifd1 + 2 + 12 * 9)[0]
    assert min(ifd1, ifd2) > BYTES_CABECALHO, "premissa do teste: as IFDs precisam ficar depois de 1 MB"
    assert dimensoes_imagem(dados[:BYTES_CABECALHO], "tiff") is None
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso())
    doc = ler_imagem(_gravar(tmp_path, "ifd_longe.tif", dados), com_ocr())
    assert doc.status == "parcial", doc.motivo
    assert [p.numero for p in doc.paginas] == [1]
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "imagem_grande_demais"


def test_tiff_paginas_em_resolucoes_diferentes_na_resolucao_nativa(tmp_path, monkeypatch):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    pixels = bytes(pix.samples)
    tamanho = (pix.width, pix.height)
    enviadas = []

    def registra(png, config):
        enviadas.append(dimensoes_imagem(png, "png"))
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", registra)
    dados = sint.tiff_com_resolucoes([(*tamanho, pixels, 72), (*tamanho, pixels, 600)])
    doc = ler_imagem(_gravar(tmp_path, "resolucoes.tif", dados), com_ocr())
    assert doc.status == "ok", doc.motivo
    assert [p.numero for p in doc.paginas] == [1, 2]
    assert enviadas == [tamanho, tamanho], enviadas


def test_tiff_resolucoes_diferentes_com_ocr_real(tmp_path):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    pixels = bytes(pix.samples)
    dados = sint.tiff_com_resolucoes([(pix.width, pix.height, pixels, 72), (pix.width, pix.height, pixels, 600)])
    doc = ler_imagem(_gravar(tmp_path, "resolucoes_ocr.tif", dados), com_ocr())
    assert [p.numero for p in doc.paginas] == [1, 2], doc.motivo
    for pagina in doc.paginas:
        assert "IPCA" in normalizar(pagina.texto), f"página {pagina.numero} sem o texto (status={doc.status})"


@pytest.mark.parametrize(
    "dados, inicio_do_motivo",
    [
        (sint.png_texto()[: len(sint.png_texto()) // 2], "erro_ao_abrir"),
        (b"\x89PNG\r\n\x1a\n" + random.Random(7).randbytes(4000), "erro_ao_abrir"),
        (sint.jpeg_texto()[:300], "arquivo_truncado (jpeg)"),
        (sint.jpeg_texto()[:2000], "arquivo_truncado (jpeg)"),
        (sint.jpeg_texto()[:5000], "arquivo_truncado (jpeg)"),
    ],
    ids=["png_cortado", "lixo_com_assinatura_png", "jpeg_cortado_300", "jpeg_cortado_2000", "jpeg_cortado_5000"],
)
def test_corrompida_nao_lido(tmp_path, dados, inicio_do_motivo):
    doc = ler_imagem(_gravar(tmp_path, "arquivo.img", dados), com_ocr())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith(inicio_do_motivo), doc.motivo
    assert doc.paginas == []


def test_jpeg_com_bytes_depois_do_fim_e_lido(tmp_path):
    arq = _gravar(tmp_path, "com_sobra.jpg", sint.jpeg_texto() + b"\x00" * 5000)
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "ok", doc.motivo


def test_ocr_desligado_nao_lido(tmp_path):
    arq = _gravar(tmp_path, "contrato.png", sint.png_texto())
    doc = ler_imagem(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert "ocr_desligado" in doc.motivo
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "ocr_desligado"


def test_baixa_confianca_parcial(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso(confianca=40.0))
    arq = _gravar(tmp_path, "contrato.png", sint.png_texto())
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "parcial"
    assert ALERTA_BAIXA_CONFIANCA in doc.paginas[0].alertas
    assert "páginas com baixa confiança" in doc.motivo


def test_heic_sem_suporte(tmp_path):
    arq = _gravar(tmp_path, "foto.heic", sint.heic_falso())
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "nao_lido"
    assert doc.tipo_real == "heic"
    assert doc.motivo.startswith("formato_nao_suportado (heic)") and "HEIC" in doc.motivo


def test_webp_sem_leitor_nao_lido(tmp_path):
    arq = _gravar(tmp_path, "logo.webp", sint.cabecalho_webp(64, 64, "VP8X"))
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("formato_nao_suportado (webp)")


def test_bmp_pequeno_e_contado_como_pagina(tmp_path):
    arq = _gravar(tmp_path, "pequeno.bmp", sint.bmp_pequeno())
    doc = ler_imagem(arq, ConfigLeituraPdf())
    assert doc.tipo_real == "bmp"
    assert doc.metadados["paginas_total"] == 1
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "ocr_desligado"


def test_nao_imagem_passada_para_o_leitor_de_imagem(tmp_path):
    arq = _gravar(tmp_path, "texto.txt", b"isto e so um texto qualquer, sem assinatura de imagem")
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "nao_lido"
    assert doc.motivo == "formato_nao_suportado (texto)"


@pytest.mark.parametrize(
    "cabecalho, tipo, esperado",
    [
        (sint.png_cabecalho_gigante(1234, 567), "png", (1234, 567)),
        (sint.cabecalho_gif(640, 480), "gif", (640, 480)),
        (sint.cabecalho_bmp(800, -600), "bmp", (800, 600)),
        (sint.cabecalho_jpeg(1000, 700, sof=0xC0, app=0xE0), "jpeg", (1000, 700)),
        (sint.cabecalho_jpeg(300, 200, sof=0xC2, app=0xE1), "jpeg", (300, 200)),
        (sint.cabecalho_webp(4000, 3000, "VP8X"), "webp", (4000, 3000)),
        (sint.cabecalho_webp(1024, 768, "VP8 "), "webp", (1024, 768)),
        (sint.cabecalho_webp(2048, 1536, "VP8L"), "webp", (2048, 1536)),
        (sint.cabecalho_tiff(640, 480, "<", 3), "tiff", (640, 480)),
        (sint.cabecalho_tiff(640, 480, "<", 4), "tiff", (640, 480)),
        (sint.cabecalho_tiff(641, 481, ">", 3), "tiff", (641, 481)),
        (sint.cabecalho_tiff(641, 481, ">", 4), "tiff", (641, 481)),
    ],
    ids=[
        "png", "gif", "bmp_altura_negativa", "jpeg_sof0_app0", "jpeg_sof2_app1", "webp_vp8x", "webp_vp8",
        "webp_vp8l", "tiff_ii_short", "tiff_ii_long", "tiff_mm_short", "tiff_mm_long",
    ],
)
def test_dimensoes_por_formato(cabecalho, tipo, esperado):
    assert dimensoes_imagem(cabecalho, tipo) == esperado


@pytest.mark.parametrize(
    "cabecalho, tipo",
    [
        (b"", "png"),
        (b"nada de imagem aqui, so texto", "jpeg"),
        (sint.png_cabecalho_gigante(10, 10)[:20], "png"),
        (b"\xff\xd8\xff\xe0", "jpeg"),
        (b"\xff\xd8\xff\xc0\x00", "jpeg"),
        (sint.cabecalho_gif(0, 10), "gif"),
        (b"BM" + b"\x00" * 10, "bmp"),
        (sint.cabecalho_webp(10, 10, "VP8 ")[:25], "webp"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8L", "webp"),
        (sint.cabecalho_tiff(10, 10)[:6], "tiff"),
        (b"II*\x00" + struct.pack("<I", 10**6), "tiff"),
        (random.Random(3).randbytes(200), "tiff"),
        (b"\x00" * 100, "heic"),
    ],
    ids=[
        "vazio", "texto", "png_ihdr_cortado", "jpeg_soi_marcador", "jpeg_sof_cortado", "gif_zero", "bmp_cortado",
        "webp_vp8_cortado", "webp_vp8l_cortado", "tiff_sem_ifd", "tiff_ifd_alem_do_fim", "tiff_lixo", "heic",
    ],
)
def test_dimensoes_lixo_e_truncado_devolvem_none(cabecalho, tipo):
    assert dimensoes_imagem(cabecalho, tipo) is None


def test_ler_isolado_imagem(tmp_path):
    arq = _gravar(tmp_path, "contrato.png", sint.png_texto())
    config = com_ocr()
    assert ler_isolado(arq, config, tipo="png") == ler_imagem(arq, config)
    assert {"png", "jpeg", "gif", "tiff", "bmp", "webp", "heic"} <= set(processo.LEITORES)


def test_refatoracao_pdf_sem_mudanca():
    vazio = montar_documento("tiff", [], [], 0, False, 10)
    assert isinstance(vazio, DocumentoLido)
    assert vazio.status == "nao_lido" and vazio.motivo == "sem_paginas" and vazio.tipo_real == "tiff"
    desligado = ocr_de_png(b"", 1, modulo_pdf.EstadoLeitura(
        config=ConfigLeituraPdf(), relogio=lambda: 0.0, inicio=0.0), alertas=[])
    assert desligado == "ocr_desligado"


def _jpeg_18_mp() -> bytes:
    return pymupdf.Pixmap(pymupdf.csGRAY, 6000, 3000, b"\xff" * (6000 * 3000), False).tobytes("jpeg")


def _com_orientacao_exif(jpg: bytes, orientacao: int) -> bytes:
    exif = (
        b"Exif\x00\x00" + b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", 1)
        + struct.pack(">HHI", 0x0112, 3, 1) + struct.pack(">HH", orientacao, 0) + struct.pack(">I", 0)
    )
    return jpg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpg[2:]


def _tiff_com_orientacao(largura: int, altura: int, pixels: bytes, orientacao: int) -> bytes:
    ifd = 8 + len(pixels) + (len(pixels) % 2)
    campos = [
        (256, 3, largura), (257, 3, altura), (258, 3, 8), (259, 3, 1), (262, 3, 1), (273, 4, 8),
        (274, 3, orientacao), (277, 3, 1), (278, 4, altura), (279, 4, len(pixels)),
    ]
    entradas = b"".join(sint._entrada_tiff(tag, tipo, valor, "<") for tag, tipo, valor in campos)
    return (
        b"II" + struct.pack("<HI", 42, ifd) + pixels + (b"\x00" if len(pixels) % 2 else b"")
        + struct.pack("<H", len(campos)) + entradas + struct.pack("<I", 0)
    )


class _PixmapFalso:
    def __init__(self, largura: int, altura: int):
        self.width = largura
        self.height = altura

    def tobytes(self, formato: str) -> bytes:
        return b"\x89PNG falso"


class _PaginaFalsa:
    def __init__(self, rect: pymupdf.Rect, infos: list[dict], pix: _PixmapFalso | None = None):
        self.rect = rect
        self._infos = infos
        self._pix = pix

    def get_image_info(self):
        return self._infos

    def get_pixmap(self, **kwargs):
        if self._pix is None:
            raise AssertionError("a página foi renderizada, mas a conferência do teto deveria tê-la recusado antes")
        return self._pix


def _estado_com_ocr() -> EstadoLeitura:
    return EstadoLeitura(config=com_ocr(), relogio=lambda: 0.0, inicio=0.0)


@pytest.mark.parametrize("orientacao", [6, 8], ids=["exif_6", "exif_8"])
def test_jpeg_girado_por_exif_com_18_mp_ok(tmp_path, monkeypatch, orientacao):
    enviadas = []

    def registra(png, config):
        enviadas.append(dimensoes_imagem(png, "png"))
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", registra)
    arq = _gravar(tmp_path, "girada.jpg", _com_orientacao_exif(_jpeg_18_mp(), orientacao))
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert [p.numero for p in doc.paginas] == [1]
    assert enviadas == [(3000, 6000)], enviadas


def test_jpeg_sem_orientacao_com_18_mp_vai_ao_ocr_na_resolucao_original(tmp_path, monkeypatch):
    enviadas = []

    def registra(png, config):
        enviadas.append(dimensoes_imagem(png, "png"))
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", registra)
    doc = ler_imagem(_gravar(tmp_path, "reta.jpg", _jpeg_18_mp()), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert enviadas == [(6000, 3000)], enviadas


def test_tiff_com_orientacao_6_e_lido(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso("PAGINA GIRADA"))
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    assert pix.n == 1 and pix.alpha == 0 and pix.stride == pix.width
    dados = _tiff_com_orientacao(pix.width, pix.height, bytes(pix.samples), orientacao=6)
    doc = ler_imagem(_gravar(tmp_path, "girado.tif", dados), com_ocr())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert [p.numero for p in doc.paginas] == [1]
    assert doc.paginas[0].texto == "PAGINA GIRADA"


def test_zoom_e_o_mesmo_com_a_pagina_girada_ou_reta():
    tamanho = (6000, 3000)
    reta = _PaginaFalsa(pymupdf.Rect(0, 0, 4500, 2250), infos=[])
    girada = _PaginaFalsa(pymupdf.Rect(0, 0, 2250, 4500), infos=[])
    assert _zoom(reta, tamanho) == pytest.approx((6000 / 4500, 3000 / 2250))
    assert _zoom(girada, tamanho) == pytest.approx(_zoom(reta, tamanho))


def test_zoom_sem_tamanho_ou_com_lado_zero_segue_96_dpi():
    padrao = modulo_imagem.DPI_SEM_RESOLUCAO / 72
    assert _zoom(_PaginaFalsa(pymupdf.Rect(0, 0, 4500, 2250), infos=[]), None) == (padrao, padrao)
    assert _zoom(_PaginaFalsa(pymupdf.Rect(0, 0, 100, 0), infos=[]), (300, 200)) == (padrao, padrao)
    assert _zoom(_PaginaFalsa(pymupdf.Rect(0, 0, 0, 100), infos=[]), (300, 200)) == (padrao, padrao)


def test_teto_da_pagina_pelos_pixels_da_imagem_nao_pelo_rect():
    pagina = _PaginaFalsa(pymupdf.Rect(0, 0, 100, 100), infos=[{"width": 8000, "height": 8000}])
    assert _pagina_da_imagem(pagina, 1, None, _estado_com_ocr()) == CODIGO_IMAGEM_GRANDE_DEMAIS


def test_pagina_girada_de_18_mp_nao_e_recusada_pelo_rect(monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso("GIRADA"))
    pagina = _PaginaFalsa(
        pymupdf.Rect(0, 0, 2250, 4500), infos=[{"width": 6000, "height": 3000}], pix=_PixmapFalso(3000, 6000)
    )
    resultado = _pagina_da_imagem(pagina, 1, None, _estado_com_ocr())
    assert isinstance(resultado, PaginaLida), resultado
    assert resultado.texto == "GIRADA"


def test_pixmap_acima_do_teto_continua_recusado_depois_de_renderizar(monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso())
    pagina = _PaginaFalsa(
        pymupdf.Rect(0, 0, 100, 100), infos=[{"width": 100, "height": 100}], pix=_PixmapFalso(20000, 20000)
    )
    assert _pagina_da_imagem(pagina, 1, None, _estado_com_ocr()) == CODIGO_ERRO_OCR
