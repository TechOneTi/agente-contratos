from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pymupdf

from app.leitura.modelo import DocumentoLido, texto_com_marcadores

if TYPE_CHECKING:
    from app.leitura.pdf import ConfigLeituraPdf

MAX_PAGINAS = 2_000
MAX_CARACTERES = 3_000_000
TIMEOUT_EXTRACAO_SEGUNDOS = 120.0
MEMORIA_EXTRACAO_MB = 1536
MENSAGEM_MEMORIA = (
    "O PDF exige memória demais para ser lido (limite de {mb} MB; possível bomba de descompressão). "
    "Não foi lido: confira o arquivo manualmente."
)
_SINAIS_MEMORIA = ("malloc", "realloc", "calloc", "out of memory", "memory", "compression bomb")

MIN_CARACTERES_POR_PAGINA = 100
MIN_PROPORCAO_LEGIVEL = 0.85
MIN_PROPORCAO_PALAVRAS_COMUNS = 0.03
MIN_PALAVRAS_PARA_CHECAR = 30

STATUS_PRECISA_OCR = frozenset({"vazio_precisa_ocr", "ilegivel_precisa_ocr", "imagem_precisa_ocr"})
STATUS_NAO_LIDOS = STATUS_PRECISA_OCR | {"nao_suportado", "erro"}
STATUS_PARCIAL = "parcial"
STATUS_COM_TEXTO = frozenset({"ok", STATUS_PARCIAL})
STATUS_COBERTURA_INCOMPLETA = STATUS_NAO_LIDOS | {STATUS_PARCIAL}

EXTENSOES_IMAGEM = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".heic")

_CONTROLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ufffd]")
_PALAVRA = re.compile(r"[^\W\d_]{2,}", re.UNICODE)
_PONTUACAO_COMUM = set(" \n\t.,;:!?()[]{}-–—/\\%$#@&*+=<>\"'“”‘’ºª°§|_~^`´")
PALAVRAS_COMUNS = frozenset(
    "de da do das dos a o as os e é em no na nos nas que para por pela pelo com se um uma ao aos "
    "à às ou como mais não sua seu suas seus este esta neste nesta deste desta será serão ser "
    "contrato contratada contratante cláusula prazo valor "
    "the of and to in for on with by this that is be shall la el los las y del en por con".split()
)

_ESPACOS = re.compile(r"[ \t \f\v]+")
_MUITAS_QUEBRAS = re.compile(r"\n{3,}")


@dataclass
class ResultadoTexto:
    texto: str
    paginas: int | None
    status: str
    erro: str | None = None


def remover_controle(texto: str) -> str:
    return _CONTROLE.sub("", texto)


def medir_legibilidade(texto_bruto: str) -> tuple[float, float, int]:
    if not texto_bruto:
        return 1.0, 1.0, 0
    legiveis = sum(1 for c in texto_bruto if c.isalnum() or c in _PONTUACAO_COMUM)
    palavras = _PALAVRA.findall(texto_bruto)
    comuns = sum(1 for p in palavras if p.lower() in PALAVRAS_COMUNS)
    return legiveis / len(texto_bruto), (comuns / len(palavras) if palavras else 1.0), len(palavras)


def texto_ilegivel(texto_bruto: str) -> bool:
    prop_legivel, prop_comuns, n_palavras = medir_legibilidade(texto_bruto)
    if prop_legivel < MIN_PROPORCAO_LEGIVEL:
        return True
    return n_palavras >= MIN_PALAVRAS_PARA_CHECAR and prop_comuns < MIN_PROPORCAO_PALAVRAS_COMUNS


def eh_imagem(file_name: str | None, content_type: str | None) -> bool:
    if content_type and content_type.lower().startswith("image/"):
        return True
    return bool(file_name and file_name.lower().endswith(EXTENSOES_IMAGEM))


def classificar_nao_pdf(file_name: str | None, content_type: str | None) -> ResultadoTexto:
    if eh_imagem(file_name, content_type):
        return ResultadoTexto("", None, "imagem_precisa_ocr")
    return ResultadoTexto("", None, "nao_suportado")


def normalizar_espacos(texto: str) -> str:
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    linhas = [_ESPACOS.sub(" ", linha).strip() for linha in texto.split("\n")]
    texto = "\n".join(linhas)
    return _MUITAS_QUEBRAS.sub("\n\n", texto).strip()


def eh_pdf(file_name: str | None, content_type: str | None) -> bool:
    if content_type and "pdf" in content_type.lower():
        return True
    return bool(file_name and file_name.lower().endswith(".pdf"))


def extrair_texto(
    caminho: Path | str, max_paginas: int = MAX_PAGINAS, max_caracteres: int = MAX_CARACTERES
) -> ResultadoTexto:
    try:
        with pymupdf.open(str(caminho)) as doc:
            if doc.needs_pass:
                return ResultadoTexto("", doc.page_count, "erro", "PDF protegido por senha.")
            partes = []
            brutos = []
            caracteres = 0
            for numero, pagina in enumerate(doc, start=1):
                if numero > max_paginas or caracteres >= max_caracteres:
                    partes.append(f"[... texto cortado: limite de {max_paginas} páginas / {max_caracteres} caracteres ...]")
                    break
                bruto = pagina.get_text("text")
                brutos.append(bruto)
                texto_pagina = normalizar_espacos(remover_controle(bruto))
                caracteres += len(texto_pagina)
                partes.append(f"--- Página {numero} ---\n{texto_pagina}")
            paginas = doc.page_count
    except MemoryError:
        return ResultadoTexto("", 0, "erro", "memoria")
    except Exception as e:
        if any(sinal in str(e).lower() for sinal in _SINAIS_MEMORIA):
            return ResultadoTexto("", 0, "erro", "memoria")
        return ResultadoTexto("", 0, "erro", f"Não foi possível ler o PDF ({type(e).__name__}).")

    if paginas == 0:
        return ResultadoTexto("", 0, "vazio_precisa_ocr")

    media = caracteres / paginas
    if media < MIN_CARACTERES_POR_PAGINA:
        status = "vazio_precisa_ocr"
    elif texto_ilegivel("".join(brutos)):
        status = "ilegivel_precisa_ocr"
    else:
        status = "ok"
    return ResultadoTexto("\n\n".join(partes)[: max_caracteres + 200], paginas, status)


def resultado_de_documento(doc: DocumentoLido, max_caracteres: int = MAX_CARACTERES) -> ResultadoTexto:
    from app.leitura.pdf import MOTIVO_PROTEGIDO, MOTIVO_SEM_PAGINAS
    from app.leitura.pdf_qualidade import (
        MOTIVO_CAMADA_INVISIVEL,
        MOTIVO_CARACTERES_INVALIDOS,
        MOTIVO_ILEGIVEL,
        MOTIVO_TYPE3,
    )

    total = doc.metadados.get("paginas_total")
    if doc.status != "nao_lido":
        texto = texto_com_marcadores(doc)
        if len(texto) > max_caracteres:
            texto = texto[:max_caracteres] + "\n[... texto cortado ...]"
        return ResultadoTexto(texto, total, doc.status)
    if doc.motivo == MOTIVO_PROTEGIDO:
        return ResultadoTexto("", None, "erro", "PDF protegido por senha.")
    if doc.motivo == MOTIVO_SEM_PAGINAS:
        return ResultadoTexto("", 0, "vazio_precisa_ocr")
    nao_lidas = doc.metadados.get("paginas_nao_lidas") or []
    if not nao_lidas:
        return ResultadoTexto("", None, "erro", doc.motivo)
    motivos = {motivo for item in nao_lidas for motivo in item.get("motivos_decisao", [])}
    ilegiveis = {MOTIVO_TYPE3, MOTIVO_CARACTERES_INVALIDOS, MOTIVO_CAMADA_INVISIVEL, MOTIVO_ILEGIVEL}
    status = "ilegivel_precisa_ocr" if motivos & ilegiveis else "vazio_precisa_ocr"
    return ResultadoTexto("", total, status)


def resultado_de_leitura(doc: DocumentoLido, max_caracteres: int = MAX_CARACTERES) -> ResultadoTexto:
    from app.leitura.imagem import TIPOS_IMAGEM
    from app.leitura.pdf import (
        CODIGO_LIMITE_OCR,
        CODIGO_OCR_DESLIGADO,
        CODIGO_OCR_INDISPONIVEL,
        CODIGO_TEMPO_ESGOTADO,
    )

    if doc.status in ("ok", "parcial"):
        texto = texto_com_marcadores(doc)
        if len(texto) > max_caracteres:
            texto = texto[:max_caracteres] + "\n[... texto cortado ...]"
        paginas = doc.metadados.get("paginas_total") or len(doc.paginas)
        return ResultadoTexto(texto, paginas, doc.status)

    motivo = doc.motivo or ""
    if doc.tipo_real == "pdf":
        return resultado_de_documento(doc, max_caracteres)
    if doc.tipo_real in TIPOS_IMAGEM:
        codigos_ocr = {CODIGO_OCR_DESLIGADO, CODIGO_OCR_INDISPONIVEL, CODIGO_LIMITE_OCR, CODIGO_TEMPO_ESGOTADO}
        nao_lidas = doc.metadados.get("paginas_nao_lidas") or []
        if any(item.get("codigo") in codigos_ocr for item in nao_lidas):
            return ResultadoTexto("", doc.metadados.get("paginas_total"), "imagem_precisa_ocr")
    if motivo.startswith(("formato_nao_suportado", "conversor_indisponivel")):
        return ResultadoTexto("", None, "nao_suportado")
    if motivo.startswith("arquivo_vazio"):
        return ResultadoTexto("", 0, "vazio_precisa_ocr")
    return ResultadoTexto("", None, "erro", motivo or "leitura sem motivo")


def extrair_texto_isolado(
    caminho: Path | str,
    timeout: float | None = None,
    max_paginas: int = MAX_PAGINAS,
    max_caracteres: int = MAX_CARACTERES,
    memoria_mb: int = MEMORIA_EXTRACAO_MB,
    config: ConfigLeituraPdf | None = None,
) -> ResultadoTexto:
    from app.leitura.pdf import ConfigLeituraPdf
    from app.leitura.processo import MOTIVO_TEMPO, ler_isolado, prazo_do_processo

    base = config if config is not None else ConfigLeituraPdf()
    efetiva = dataclasses.replace(base, max_paginas=max_paginas, memoria_mb=memoria_mb)
    doc = ler_isolado(caminho, efetiva, timeout=timeout)
    if doc.status == "nao_lido" and (doc.motivo or "").startswith(MOTIVO_TEMPO):
        segundos = int(prazo_do_processo(efetiva, timeout))
        return ResultadoTexto("", None, "erro", f"Extração passou de {segundos} s e foi interrompida.")
    return resultado_de_documento(doc, max_caracteres)
