from __future__ import annotations

import csv
import functools
import io
import math
import os
import subprocess
from dataclasses import dataclass

import pymupdf

from app.config import Settings

TIMEOUT_LISTA_IDIOMAS_SEGUNDOS = 15.0
CABECALHO_TSV = [
    "level", "page_num", "block_num", "par_num", "line_num", "word_num",
    "left", "top", "width", "height", "conf", "text",
]
_SINAIS_MEMORIA = (b"bad_alloc", b"MemoryError")
MAX_PIXELS_GIRAR = 60_000_000
_ASSINATURA_PNG = b"\x89PNG\r\n\x1a\n"

MENSAGEM_BINARIO = (
    "Tesseract não encontrado ou sem permissão de execução em '{bin}'. Instale com: "
    "sudo apt install tesseract-ocr tesseract-ocr-por (ou aponte TESSERACT_BIN para o binário)."
)
MENSAGEM_IDIOMA = "Idioma do OCR não instalado: {idiomas}. Instale com: {comando}."
MENSAGEM_LISTA_IDIOMAS = (
    "O Tesseract não respondeu à listagem de idiomas (código {codigo}). Confira a instalação: "
    "sudo apt install tesseract-ocr tesseract-ocr-por."
)
MENSAGEM_LISTA_IDIOMAS_TEMPO = (
    "O Tesseract não respondeu em {segundos:g} s à listagem de idiomas. Confira a instalação: "
    "sudo apt install tesseract-ocr tesseract-ocr-por."
)
MENSAGEM_DESLIGADO = "OCR desligado (OCR_ATIVO=false)."
MENSAGEM_TIMEOUT = "OCR passou de {segundos:g} s numa página e foi interrompido."
MENSAGEM_LIMITE_MEMORIA = "Não foi possível aplicar o limite de memória do OCR ({mb} MB)."
MENSAGEM_MEMORIA = "OCR sem memória (limite de {mb} MB)."
MENSAGEM_FALHA = "Tesseract falhou (código {codigo})."
MENSAGEM_SAIDA_INVALIDA = "Tesseract devolveu uma saída inválida."
MENSAGEM_NAO_PNG = "A imagem não é um PNG válido, então não pode ser girada."
MENSAGEM_IMAGEM_GRANDE = "Imagem grande demais para girar ({mp:.1f} MP; limite de {limite} MP)."


class OCRIndisponivel(Exception):
    pass


class OCRDesligado(OCRIndisponivel):
    pass


class ErroOCR(Exception):
    pass


class _ErroTempo(ErroOCR):
    pass


@dataclass(frozen=True)
class ConfigOCR:
    ativo: bool = True
    idiomas: str = "por+eng"
    dpi: int = 300
    timeout_pagina: float = 90.0
    confianca_minima: float = 70.0
    tesseract_bin: str = "tesseract"
    memoria_mb: int = 1536


def config_ocr(settings: Settings) -> ConfigOCR:
    return ConfigOCR(
        ativo=settings.ocr_ativo,
        idiomas=settings.ocr_idiomas,
        dpi=settings.ocr_dpi,
        timeout_pagina=settings.ocr_timeout_pagina_segundos,
        confianca_minima=settings.ocr_confianca_minima,
        tesseract_bin=settings.tesseract_bin,
        memoria_mb=settings.extracao_memoria_mb,
    )


@dataclass(frozen=True)
class ResultadoOCR:
    texto: str
    confianca_media: float
    palavras: int
    palavras_baixa_confianca: int
    estrategia: str


def _ambiente_minimo() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"}
    if "TESSDATA_PREFIX" in os.environ:
        env["TESSDATA_PREFIX"] = os.environ["TESSDATA_PREFIX"]
    return env


def _limitador_de_memoria(memoria_mb: int):
    pedido = memoria_mb * 1024 * 1024

    def limitar():
        import resource

        _, rigido = resource.getrlimit(resource.RLIMIT_AS)
        limite = pedido if rigido == resource.RLIM_INFINITY else min(pedido, rigido)
        resource.setrlimit(resource.RLIMIT_AS, (limite, limite))

    return limitar


@functools.lru_cache(maxsize=None)
def idiomas_instalados(tesseract_bin: str) -> frozenset[str]:
    try:
        r = subprocess.run(
            [tesseract_bin, "--list-langs"],
            capture_output=True,
            timeout=TIMEOUT_LISTA_IDIOMAS_SEGUNDOS,
            env=_ambiente_minimo(),
        )
    except subprocess.TimeoutExpired:
        raise OCRIndisponivel(MENSAGEM_LISTA_IDIOMAS_TEMPO.format(segundos=TIMEOUT_LISTA_IDIOMAS_SEGUNDOS)) from None
    except OSError:
        raise OCRIndisponivel(MENSAGEM_BINARIO.format(bin=tesseract_bin)) from None
    if r.returncode != 0:
        raise OCRIndisponivel(MENSAGEM_LISTA_IDIOMAS.format(codigo=r.returncode))
    linhas = r.stdout.decode("utf-8", errors="replace").splitlines()
    return frozenset(linha.strip() for linha in linhas[1:] if linha.strip())


def limpar_cache_idiomas() -> None:
    idiomas_instalados.cache_clear()


def _dimensoes_png(png: bytes) -> tuple[int, int]:
    if len(png) < 24 or png[:8] != _ASSINATURA_PNG or png[12:16] != b"IHDR":
        raise ErroOCR(MENSAGEM_NAO_PNG)
    largura = int.from_bytes(png[16:20], "big")
    altura = int.from_bytes(png[20:24], "big")
    if largura == 0 or altura == 0:
        raise ErroOCR(MENSAGEM_NAO_PNG)
    return largura, altura


def girar_png(png: bytes, graus: int) -> bytes:
    if graus not in (90, 180, 270):
        raise ValueError(f"graus deve ser 90, 180 ou 270 (recebido {graus}).")
    largura, altura = _dimensoes_png(png)
    pixels = largura * altura
    if pixels > MAX_PIXELS_GIRAR:
        raise ErroOCR(MENSAGEM_IMAGEM_GRANDE.format(mp=pixels / 1_000_000, limite=MAX_PIXELS_GIRAR // 1_000_000))
    largura_pagina, altura_pagina = (largura, altura) if graus == 180 else (altura, largura)
    doc = pymupdf.open()
    try:
        pagina = doc.new_page(width=largura_pagina, height=altura_pagina)
        pagina.insert_image(pagina.rect, stream=png, rotate=graus)
        return pagina.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False).tobytes("png")
    except pymupdf.mupdf.FzErrorBase:
        raise ErroOCR(MENSAGEM_NAO_PNG) from None
    finally:
        doc.close()


def _reconstruir_tsv(saida: str, confianca_minima: float, estrategia: str = "") -> ResultadoOCR:
    try:
        linhas = list(csv.reader(io.StringIO(saida), delimiter="\t", quoting=csv.QUOTE_NONE))
    except csv.Error:
        raise ErroOCR(MENSAGEM_SAIDA_INVALIDA) from None
    if not linhas or linhas.pop(0) != CABECALHO_TSV:
        raise ErroOCR(MENSAGEM_SAIDA_INVALIDA)
    paragrafos: dict[tuple[str, str], dict[str, list[str]]] = {}
    confs: list[float] = []
    for linha in linhas:
        if not linha:
            continue
        if len(linha) != len(CABECALHO_TSV):
            raise ErroOCR(MENSAGEM_SAIDA_INVALIDA)
        try:
            conf = float(linha[10])
        except ValueError:
            raise ErroOCR(MENSAGEM_SAIDA_INVALIDA) from None
        if not math.isfinite(conf):
            raise ErroOCR(MENSAGEM_SAIDA_INVALIDA)
        texto = linha[11].strip()
        if conf < 0 or not texto:
            continue
        bloco_par = (linha[2], linha[3])
        paragrafos.setdefault(bloco_par, {}).setdefault(linha[4], []).append(texto)
        confs.append(conf)
    texto = "\n\n".join(
        "\n".join(" ".join(palavras) for palavras in linhas_do_paragrafo.values())
        for linhas_do_paragrafo in paragrafos.values()
    )
    media = round(sum(confs) / len(confs), 1) if confs else 0.0
    baixa = sum(1 for conf in confs if conf < confianca_minima)
    return ResultadoOCR(
        texto=texto,
        confianca_media=media,
        palavras=len(confs),
        palavras_baixa_confianca=baixa,
        estrategia=estrategia,
    )


def _passada(png: bytes, config: ConfigOCR, psm: str, estrategia: str) -> ResultadoOCR:
    comando = [config.tesseract_bin, "stdin", "stdout", "-l", config.idiomas, "--psm", psm, "tsv"]
    try:
        r = subprocess.run(
            comando,
            input=png,
            capture_output=True,
            timeout=config.timeout_pagina,
            env=_ambiente_minimo(),
            preexec_fn=_limitador_de_memoria(config.memoria_mb),
        )
    except subprocess.TimeoutExpired:
        raise _ErroTempo(MENSAGEM_TIMEOUT.format(segundos=config.timeout_pagina)) from None
    except subprocess.SubprocessError:
        raise ErroOCR(MENSAGEM_LIMITE_MEMORIA.format(mb=config.memoria_mb)) from None
    except OSError:
        raise OCRIndisponivel(MENSAGEM_BINARIO.format(bin=config.tesseract_bin)) from None
    if r.returncode < 0 or (r.returncode != 0 and any(s in r.stderr for s in _SINAIS_MEMORIA)):
        raise ErroOCR(MENSAGEM_MEMORIA.format(mb=config.memoria_mb))
    if r.returncode != 0:
        raise ErroOCR(MENSAGEM_FALHA.format(codigo=r.returncode))
    return _reconstruir_tsv(
        r.stdout.decode("utf-8", errors="replace"), config.confianca_minima, estrategia=estrategia
    )


def _melhor(atual: ResultadoOCR, candidato: ResultadoOCR) -> ResultadoOCR:
    return candidato if candidato.confianca_media > atual.confianca_media else atual


def _conferir_idiomas(config: ConfigOCR, instalados: frozenset[str]) -> None:
    faltando = [idioma for idioma in config.idiomas.split("+") if idioma not in instalados]
    if faltando:
        comando = " ".join(f"tesseract-ocr-{idioma}" for idioma in faltando)
        raise OCRIndisponivel(
            MENSAGEM_IDIOMA.format(idiomas=", ".join(faltando), comando=f"sudo apt install {comando}")
        )


def ocr_imagem(png: bytes, config: ConfigOCR) -> ResultadoOCR:
    if not config.ativo:
        raise OCRDesligado(MENSAGEM_DESLIGADO)
    instalados = idiomas_instalados(config.tesseract_bin)
    _conferir_idiomas(config, instalados)

    if "osd" in instalados:
        try:
            melhor = _passada(png, config, "1", "psm1_osd")
        except _ErroTempo:
            raise
        except ErroOCR as erro_principal:
            try:
                return _passada(png, config, "3", "psm3")
            except ErroOCR:
                raise erro_principal from None
        if melhor.confianca_media >= config.confianca_minima:
            return melhor
        try:
            candidato = _passada(png, config, "3", "psm3")
        except ErroOCR:
            return melhor
        return _melhor(melhor, candidato)

    melhor = _passada(png, config, "3", "psm3")
    if melhor.confianca_media >= config.confianca_minima:
        return melhor
    for graus in (90, 180, 270):
        try:
            girada = girar_png(png, graus)
            candidato = _passada(girada, config, "3", f"rotacao_{graus}")
        except ErroOCR:
            break
        melhor = _melhor(melhor, candidato)
    return melhor
