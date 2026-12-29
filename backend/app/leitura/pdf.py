from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pymupdf

from app.config import Settings
from app.leitura.modelo import ALERTA_BAIXA_CONFIANCA, DocumentoLido, PaginaLida
from app.leitura.ocr import (
    MAX_PIXELS_GIRAR,
    ConfigOCR,
    ErroOCR,
    OCRDesligado,
    OCRIndisponivel,
    ResultadoOCR,
    config_ocr,
    ocr_imagem,
)
from app.leitura.pdf_qualidade import ALERTA_FORMULARIO, DecisaoPagina, analisar_pagina
from app.pdf_text import MAX_PAGINAS, _SINAIS_MEMORIA

MOTIVO_PROTEGIDO = "protegido_por_senha"
MOTIVO_SEM_PAGINAS = "sem_paginas"
MOTIVO_SEM_TEXTO = "sem_texto"

CODIGO_ERRO_NA_PAGINA = "erro_na_pagina"
CODIGO_OCR_DESLIGADO = "ocr_desligado"
CODIGO_OCR_INDISPONIVEL = "ocr_indisponivel"
CODIGO_ERRO_OCR = "erro_ocr"
CODIGO_LIMITE_OCR = "limite_ocr"
CODIGO_TEMPO_ESGOTADO = "tempo_esgotado"

ALERTA_DPI_REDUZIDO = "dpi_reduzido"
ALERTA_OCR_SEM_TEXTO = "ocr_sem_texto"
ALERTA_OCR_NAO_FEITO = "ocr_nao_feito"

MARGEM_TEMPO_OCR_SEGUNDOS = 10.0
DPI_MINIMO = 72
MIN_CARACTERES_VALOR_DEDUP = 4


@dataclass(frozen=True)
class ConfigLeituraPdf:
    ocr: ConfigOCR = ConfigOCR(ativo=False)
    max_paginas: int = MAX_PAGINAS
    max_paginas_ocr: int = 200
    prazo_segundos: float = 1800.0
    memoria_mb: int = 1536
    email_max_profundidade: int = 3
    imagem_min_bytes: int = 20000
    zip_max_mb: int = 200
    planilha_max_celulas: int = 200_000
    soffice_bin: str = "soffice"
    zip_profundidade: int = 0
    zip_bytes_restantes: int | None = None


def config_leitura_pdf(settings: Settings) -> ConfigLeituraPdf:
    return ConfigLeituraPdf(
        ocr=config_ocr(settings),
        max_paginas_ocr=settings.ocr_max_paginas_por_documento,
        prazo_segundos=float(settings.leitura_timeout_max_segundos),
        memoria_mb=settings.extracao_memoria_mb,
        email_max_profundidade=settings.leitura_email_max_profundidade,
        imagem_min_bytes=settings.leitura_imagem_min_bytes,
        zip_max_mb=settings.leitura_zip_max_mb,
        planilha_max_celulas=settings.leitura_planilha_max_celulas,
        soffice_bin=settings.soffice_bin,
    )


@dataclass
class NaoLida:
    numero: int
    codigo: str
    motivos: list[str]


@dataclass
class EstadoLeitura:
    config: ConfigLeituraPdf
    relogio: Callable[[], float]
    inicio: float
    ocr_tentativas: int = 0
    ocr_indisponivel: bool = False

    def restante(self) -> float:
        return self.config.prazo_segundos - (self.relogio() - self.inicio)


def _se_memoria_levanta(erro: BaseException) -> None:
    if isinstance(erro, MemoryError) or any(sinal in str(erro).lower() for sinal in _SINAIS_MEMORIA):
        raise MemoryError() from None


def _nao_lido(motivo: str, metadados: dict[str, Any] | None = None) -> DocumentoLido:
    return DocumentoLido(tipo_real="pdf", status="nao_lido", motivo=motivo, metadados=metadados or {})


def ler_pdf(caminho, config: ConfigLeituraPdf, relogio: Callable[[], float] = time.monotonic) -> DocumentoLido:
    inicio = relogio()
    try:
        doc = pymupdf.open(str(caminho))
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        return _nao_lido(f"erro_ao_abrir ({type(erro).__name__})")
    try:
        return _ler_aberto(doc, EstadoLeitura(config=config, relogio=relogio, inicio=inicio))
    finally:
        doc.close()


def _ler_aberto(doc: pymupdf.Document, estado: EstadoLeitura) -> DocumentoLido:
    if doc.needs_pass:
        doc.authenticate("")
        if doc.needs_pass:
            return _nao_lido(MOTIVO_PROTEGIDO)
    total = doc.page_count
    if total == 0:
        return _nao_lido(MOTIVO_SEM_PAGINAS, _metadados(0, [], [], limite_atingido=False))

    paginas: list[PaginaLida] = []
    nao_lidas: list[NaoLida] = []
    for indice in range(min(total, estado.config.max_paginas)):
        try:
            pagina = doc[indice]
            decisao = analisar_pagina(doc, pagina)
        except MemoryError:
            raise
        except Exception as erro:
            _se_memoria_levanta(erro)
            nao_lidas.append(NaoLida(numero=indice + 1, codigo=CODIGO_ERRO_NA_PAGINA, motivos=[]))
            continue
        if decisao.decisao == "nativo":
            paginas.append(_pagina_nativa(decisao))
            continue
        resultado = _pagina_com_ocr(pagina, decisao, estado)
        if isinstance(resultado, PaginaLida):
            if ALERTA_OCR_SEM_TEXTO in resultado.alertas and decisao.texto_nativo:
                paginas.append(_pagina_nativa(decisao, alertas_extra=(ALERTA_OCR_SEM_TEXTO,)))
            else:
                paginas.append(resultado)
            continue
        nao_lidas.append(NaoLida(numero=decisao.numero, codigo=resultado, motivos=list(decisao.motivos)))
        if decisao.texto_nativo:
            paginas.append(_pagina_nativa(decisao, alertas_extra=(ALERTA_OCR_NAO_FEITO,)))

    limite_atingido = total > estado.config.max_paginas
    return montar_documento("pdf", paginas, nao_lidas, total, limite_atingido, estado.config.max_paginas)


def _chave_de_comparacao(texto: str) -> str:
    return " ".join(texto.split()).lower()


def _bloco_sem_repeticao(bloco: str, texto_nativo: str) -> str | None:
    if not texto_nativo:
        return bloco
    referencia = _chave_de_comparacao(texto_nativo)
    cabecalho, *linhas = bloco.split("\n")
    mantidas = []
    for linha in linhas:
        _rotulo, separador, valor = linha.partition(": ")
        chave_valor = _chave_de_comparacao(valor)
        longo = len(chave_valor.replace(" ", "")) >= MIN_CARACTERES_VALOR_DEDUP
        ja_no_texto = bool(
            separador and longo and chave_valor != "marcado" and chave_valor in referencia
        )
        if not ja_no_texto:
            mantidas.append(linha)
    if not mantidas:
        return None
    return "\n".join([cabecalho, *mantidas])


def _pagina_nativa(decisao: DecisaoPagina, alertas_extra: tuple[str, ...] = ()) -> PaginaLida:
    alertas = [*decisao.alertas, *alertas_extra]
    if decisao.bloco_formulario is None:
        return PaginaLida(numero=decisao.numero, origem="nativo", texto=decisao.texto_nativo, alertas=alertas)
    bloco = _bloco_sem_repeticao(decisao.bloco_formulario, decisao.texto_nativo)
    if bloco is None:
        alertas = [alerta for alerta in alertas if alerta != ALERTA_FORMULARIO]
        return PaginaLida(numero=decisao.numero, origem="nativo", texto=decisao.texto_nativo, alertas=alertas)
    if decisao.texto_nativo:
        return PaginaLida(
            numero=decisao.numero, origem="nativo", texto=f"{decisao.texto_nativo}\n\n{bloco}", alertas=alertas
        )
    return PaginaLida(numero=decisao.numero, origem="formulario", texto=bloco, alertas=alertas)


def _pixels(largura_pt: float, altura_pt: float, dpi: int) -> int:
    return math.ceil(largura_pt * dpi / 72) * math.ceil(altura_pt * dpi / 72)


def _renderizar(pagina: pymupdf.Page, dpi: int) -> tuple[bytes, bool]:
    largura, altura = pagina.rect.width, pagina.rect.height
    escolhido = dpi
    while _pixels(largura, altura, escolhido) > MAX_PIXELS_GIRAR:
        escolhido -= 1
        if escolhido < DPI_MINIMO:
            raise ErroOCR("página grande demais para o OCR, mesmo na resolução mínima")
    pix = pagina.get_pixmap(dpi=escolhido, colorspace=pymupdf.csGRAY, alpha=False)
    return pix.tobytes("png"), escolhido < dpi


def portao_ocr(estado: EstadoLeitura) -> str | None:
    ocr = estado.config.ocr
    if not ocr.ativo:
        return CODIGO_OCR_DESLIGADO
    if estado.ocr_indisponivel:
        return CODIGO_OCR_INDISPONIVEL
    if estado.ocr_tentativas >= estado.config.max_paginas_ocr:
        return CODIGO_LIMITE_OCR
    if estado.restante() < 2 * ocr.timeout_pagina + MARGEM_TEMPO_OCR_SEGUNDOS:
        return CODIGO_TEMPO_ESGOTADO
    return None


def ocr_de_png(
    png: bytes, numero: int, estado: EstadoLeitura, alertas: list[str], bloco_formulario: str | None = None
) -> PaginaLida | str:
    falha = portao_ocr(estado)
    if falha is not None:
        return falha
    ocr = estado.config.ocr
    estado.ocr_tentativas += 1
    try:
        resultado = ocr_imagem(png, ocr)
    except OCRDesligado:
        return CODIGO_OCR_DESLIGADO
    except OCRIndisponivel:
        estado.ocr_indisponivel = True
        return CODIGO_OCR_INDISPONIVEL
    except ErroOCR:
        return CODIGO_ERRO_OCR
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        return CODIGO_ERRO_OCR
    return _pagina_do_ocr(numero, resultado, bloco_formulario, ocr, alertas)


def _pagina_com_ocr(pagina: pymupdf.Page, decisao: DecisaoPagina, estado: EstadoLeitura) -> PaginaLida | str:
    falha = portao_ocr(estado)
    if falha is not None:
        return falha
    alertas = list(decisao.alertas)
    try:
        png, reduzido = _renderizar(pagina, estado.config.ocr.dpi)
    except ErroOCR:
        return CODIGO_ERRO_OCR
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        return CODIGO_ERRO_NA_PAGINA
    if reduzido:
        alertas.append(ALERTA_DPI_REDUZIDO)
    return ocr_de_png(png, decisao.numero, estado, alertas, decisao.bloco_formulario)


def _pagina_do_ocr(
    numero: int, resultado: ResultadoOCR, bloco_formulario: str | None, ocr: ConfigOCR, alertas: list[str]
) -> PaginaLida:
    texto = resultado.texto
    if bloco_formulario is not None:
        texto = f"{texto}\n\n{bloco_formulario}" if texto else bloco_formulario
    if resultado.confianca_media < ocr.confianca_minima:
        alertas.append(ALERTA_BAIXA_CONFIANCA)
    if resultado.palavras == 0:
        alertas.append(ALERTA_OCR_SEM_TEXTO)
    return PaginaLida(
        numero=numero, origem="ocr", texto=texto, confianca_ocr=resultado.confianca_media, alertas=alertas
    )


def _metadados(total: int, paginas: list[PaginaLida], nao_lidas: list[NaoLida], limite_atingido: bool) -> dict:
    return {
        "paginas_total": total,
        "paginas_lidas": len(paginas),
        "paginas_ocr": sum(1 for pagina in paginas if pagina.origem == "ocr"),
        "paginas_nao_lidas": [
            {"numero": item.numero, "codigo": item.codigo, "motivos_decisao": item.motivos} for item in nao_lidas
        ],
        "limite_paginas_atingido": limite_atingido,
    }


def _frase_nao_lidas(nao_lidas: list[NaoLida], total: int) -> str:
    return f"{len(nao_lidas)} de {total} páginas não lidas ({_resumo_codigos(nao_lidas)})"


def _resumo_codigos(nao_lidas: list[NaoLida]) -> str:
    contagem: dict[str, int] = {}
    for item in nao_lidas:
        contagem[item.codigo] = contagem.get(item.codigo, 0) + 1
    return ", ".join(f"{codigo}: {quantidade}" for codigo, quantidade in contagem.items())


def montar_documento(
    tipo_real: str,
    paginas: list[PaginaLida],
    nao_lidas: list[NaoLida],
    total: int,
    limite_atingido: bool,
    max_paginas: int,
) -> DocumentoLido:
    partes = []
    if nao_lidas:
        partes.append(_frase_nao_lidas(nao_lidas, total))
    baixa = sum(1 for pagina in paginas if ALERTA_BAIXA_CONFIANCA in pagina.alertas)
    if baixa:
        partes.append(f"{baixa} páginas com baixa confiança")
    if reserva := sum(1 for p in paginas if p.origem == "nativo" and ALERTA_OCR_SEM_TEXTO in p.alertas):
        partes.append(f"{reserva} páginas com OCR sem palavra (ficou o texto nativo)")
    if limite_atingido:
        partes.append(f"páginas além do limite de {max_paginas} não avaliadas")
    metadados = _metadados(total, paginas, nao_lidas, limite_atingido)
    motivo = "; ".join(partes) or (None if paginas else MOTIVO_SEM_PAGINAS)
    if not paginas:
        return DocumentoLido(tipo_real=tipo_real, status="nao_lido", motivo=motivo, metadados=metadados)
    if all(not "".join(pagina.texto.split()) for pagina in paginas):
        motivo_sem_texto = f"{MOTIVO_SEM_TEXTO} ({len(paginas)} páginas sem texto)"
        if nao_lidas:
            motivo_sem_texto += f"; {_frase_nao_lidas(nao_lidas, total)}"
        return DocumentoLido(tipo_real=tipo_real, status="nao_lido", motivo=motivo_sem_texto, metadados=metadados)
    if partes:
        return DocumentoLido(tipo_real=tipo_real, status="parcial", motivo=motivo, paginas=paginas, metadados=metadados)
    return DocumentoLido(tipo_real=tipo_real, status="ok", paginas=paginas, metadados=metadados)
