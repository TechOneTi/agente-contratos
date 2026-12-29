from __future__ import annotations

import struct
import unicodedata
import zlib

import pytest

from app.leitura import pdf as modulo_pdf
from app.leitura.imagem import ler_imagem
from app.leitura.modelo import DocumentoLido
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import ler_isolado
from tests import pdfs_sinteticos as sint


def com_ocr(**kwargs) -> ConfigLeituraPdf:
    return ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), **kwargs)


def normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


def _gravar(tmp_path, nome, dados):
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _tiff_com_resolucao(paginas):
    saida = bytearray(b"II" + struct.pack("<HI", 42, 0))
    proximo_ponteiro = 4
    for largura, altura, pixels, dpi in paginas:
        off_pixels = len(saida)
        saida += pixels + (b"\x00" if len(pixels) % 2 else b"")
        off_racional = None
        if dpi is not None:
            off_racional = len(saida)
            saida += struct.pack("<II", dpi, 1) + struct.pack("<II", dpi, 1)
        campos = [
            (256, 3, largura), (257, 3, altura), (258, 3, 8), (259, 3, 1), (262, 3, 1),
            (273, 4, off_pixels), (277, 3, 1), (278, 4, altura), (279, 4, len(pixels)),
        ]
        if dpi is not None:
            campos += [(282, 5, off_racional), (283, 5, off_racional + 8), (296, 3, 2)]
        ifd = len(saida)
        entradas = b""
        for tag, tipo, valor in campos:
            campo = struct.pack("<HH", valor, 0) if tipo == 3 else struct.pack("<I", valor)
            entradas += struct.pack("<HHI", tag, tipo, 1) + campo
        saida += struct.pack("<H", len(campos)) + entradas + struct.pack("<I", 0)
        struct.pack_into("<I", saida, proximo_ponteiro, ifd)
        proximo_ponteiro = ifd + 2 + 12 * len(campos)
    return bytes(saida)


def test_tiff_pagina_em_outra_resolucao_nao_perde_texto(tmp_path):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    px = (pix.width, pix.height, bytes(pix.samples))
    arq = _gravar(tmp_path, "misto.tif", _tiff_com_resolucao([(*px, 72), (*px, 600)]))
    doc = ler_imagem(arq, com_ocr())
    assert [p.numero for p in doc.paginas] == [1, 2], doc.motivo
    for pagina in doc.paginas:
        assert "IPCA" in normalizar(pagina.texto), f"pagina {pagina.numero} sem o texto (status={doc.status})"


def test_tiff_duas_paginas_mesma_resolucao_declarada_ok(tmp_path):
    pix = sint._texto_em_pixmap(sint.TEXTO_IMAGEM)
    px = (pix.width, pix.height, bytes(pix.samples))
    arq = _gravar(tmp_path, "mesmo_dpi.tif", _tiff_com_resolucao([(*px, 300), (*px, 300)]))
    doc = ler_imagem(arq, com_ocr())
    assert doc.status == "ok", doc.motivo
    assert all("IPCA" in normalizar(p.texto) for p in doc.paginas)


def test_png_com_phys_extremo_nao_muda_a_leitura(tmp_path):
    base = sint.png_texto()
    fim_ihdr = 8 + 4 + 4 + 13 + 4
    for ppm in (1, 1_000_000):
        chunk = sint._chunk_png(b"pHYs", struct.pack(">IIB", ppm, ppm, 1))
        arq = _gravar(tmp_path, f"phys_{ppm}.png", base[:fim_ihdr] + chunk + base[fim_ihdr:])
        doc = ler_imagem(arq, com_ocr())
        assert doc.status == "ok", (ppm, doc.motivo)
        assert "IPCA" in normalizar(doc.paginas[0].texto), ppm


def test_tiff_truncado_nao_e_ok_no_processo_isolado(tmp_path):
    dados = sint.tiff_multipagina(2)
    arq = _gravar(tmp_path, "cortado.tif", dados[: int(len(dados) * 0.9)])
    doc = ler_isolado(arq, com_ocr(), tipo="tiff")
    assert doc.status == "nao_lido", (doc.status, doc.motivo)
    assert doc.paginas == []


def test_tiff_ifd_em_laco_nao_trava_e_vira_nao_lido(tmp_path):
    base = bytearray(sint.tiff_multipagina(1))
    ifd = struct.unpack_from("<I", base, 4)[0]
    total = struct.unpack_from("<H", base, ifd)[0]
    struct.pack_into("<I", base, ifd + 2 + 12 * total, ifd)
    arq = _gravar(tmp_path, "laco.tif", bytes(base))
    doc = ler_isolado(arq, com_ocr(), tipo="tiff", timeout=60)
    assert doc.status == "nao_lido"
    assert "tempo_esgotado" not in (doc.motivo or "")


def test_tiff_500_paginas_respeita_o_limite_de_ocr(tmp_path, monkeypatch):
    chamadas = []

    def conta(png, config):
        chamadas.append(1)
        return ResultadoOCR(texto="PAGINA", confianca_media=90.0, palavras=1, palavras_baixa_confianca=0,
                            estrategia="falso")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", conta)
    arq = _gravar(tmp_path, "t500.tif", sint._tiff([(2, 2, b"\x00\xff\x00\xff")] * 500))
    doc = ler_imagem(arq, ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), max_paginas_ocr=3))
    assert len(chamadas) == 3
    assert doc.metadados["paginas_total"] == 500
    assert doc.status == "parcial"
    assert "limite_ocr" in doc.motivo


def test_tiff_acima_do_max_paginas_registra_limite(tmp_path):
    arq = _gravar(tmp_path, "vinte.tif", sint._tiff([(2, 2, b"\x00\xff\x00\xff")] * 20))
    doc = ler_imagem(arq, ConfigLeituraPdf(max_paginas=10))
    assert doc.metadados["paginas_total"] == 20
    assert doc.metadados["limite_paginas_atingido"] is True
    assert "além do limite de 10" in doc.motivo


def test_tiff_500_paginas_no_processo_isolado_sem_ocr(tmp_path):
    arq = _gravar(tmp_path, "t500_off.tif", sint._tiff([(2, 2, b"\x00\xff\x00\xff")] * 500))
    doc = ler_isolado(arq, ConfigLeituraPdf(), tipo="tiff")
    assert doc.status == "nao_lido"
    assert doc.metadados["paginas_total"] == 500
    assert doc.metadados["paginas_lidas"] == 0


def _gif_quadro_maior_que_a_tela() -> bytes:
    cabecalho = b"GIF89a" + struct.pack("<HH", 1, 1) + b"\x80\x00\x00" + b"\x00\x00\x00\xff\xff\xff"
    descritor = b"\x2c" + struct.pack("<HHHH", 0, 0, 20000, 20000) + b"\x00"
    codigos = [256, 0, 257]
    acumulado, bits, saida = 0, 0, bytearray()
    for codigo in codigos:
        acumulado |= codigo << bits
        bits += 9
        while bits >= 8:
            saida.append(acumulado & 0xFF)
            acumulado >>= 8
            bits -= 8
    if bits:
        saida.append(acumulado & 0xFF)
    return cabecalho + descritor + b"\x08" + bytes([len(saida)]) + bytes(saida) + b"\x00\x3b"


def test_gif_quadro_maior_que_a_tela_responde_sem_estourar(tmp_path):
    arq = _gravar(tmp_path, "quadro_grande.gif", _gif_quadro_maior_que_a_tela())
    doc = ler_isolado(arq, com_ocr(), tipo="gif", timeout=120)
    assert isinstance(doc, DocumentoLido)
    assert doc.tipo_real == "gif"
    assert doc.status in {"ok", "parcial", "nao_lido"}


def test_png_16_bits_rgba_60_mp_com_memoria_baixa_nao_lido(tmp_path):
    largura, altura = 7000, 8500
    bruto = (b"\x00" + b"\x00" * (largura * 8)) * altura
    dados = (
        b"\x89PNG\r\n\x1a\n"
        + sint._chunk_png(b"IHDR", struct.pack(">IIBBBBB", largura, altura, 16, 6, 0, 0, 0))
        + sint._chunk_png(b"IDAT", zlib.compress(bruto, 9))
        + sint._chunk_png(b"IEND", b"")
    )
    arq = _gravar(tmp_path, "rgba16.png", dados)
    doc = ler_isolado(arq, com_ocr(memoria_mb=300, prazo_segundos=600), tipo="png")
    assert doc.status == "nao_lido"
    assert "memória" in doc.motivo


def test_png_16_bits_rgba_60_mp_com_memoria_padrao_responde(tmp_path):
    largura, altura = 7000, 8500
    bruto = (b"\x00" + b"\x00" * (largura * 8)) * altura
    dados = (
        b"\x89PNG\r\n\x1a\n"
        + sint._chunk_png(b"IHDR", struct.pack(">IIBBBBB", largura, altura, 16, 6, 0, 0, 0))
        + sint._chunk_png(b"IDAT", zlib.compress(bruto, 9))
        + sint._chunk_png(b"IEND", b"")
    )
    arq = _gravar(tmp_path, "rgba16_padrao.png", dados)
    doc = ler_isolado(arq, com_ocr(prazo_segundos=600), tipo="png", timeout=300)
    assert doc.status in {"ok", "parcial"} or doc.motivo.startswith("sem_texto"), doc.motivo


def test_extensao_errada_vale_o_conteudo(tmp_path):
    doc_png_em_pdf = ler_imagem(_gravar(tmp_path, "png_com_nome_pdf.pdf", sint.png_texto()), com_ocr())
    assert doc_png_em_pdf.tipo_real == "png" and doc_png_em_pdf.status == "ok", doc_png_em_pdf.motivo
    doc_pdf_em_png = ler_imagem(_gravar(tmp_path, "pdf_com_nome_png.png", sint.pdf_fundo_imagem_com_texto()), com_ocr())
    assert doc_pdf_em_png.status == "nao_lido"
    assert doc_pdf_em_png.motivo.startswith("formato_nao_suportado (pdf)")


def test_png_1x1_com_ocr_nao_quebra(tmp_path):
    raw = b"\x00\x00\x00\x00"
    dados = (
        b"\x89PNG\r\n\x1a\n"
        + sint._chunk_png(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        + sint._chunk_png(b"IDAT", zlib.compress(raw))
        + sint._chunk_png(b"IEND", b"")
    )
    doc = ler_imagem(_gravar(tmp_path, "um.png", dados), com_ocr())
    assert doc.tipo_real == "png"
    assert doc.status in {"ok", "parcial", "nao_lido"}
    assert doc.motivo is None or "Traceback" not in doc.motivo
