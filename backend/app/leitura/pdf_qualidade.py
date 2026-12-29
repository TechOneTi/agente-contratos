from __future__ import annotations

import logging
import re
import string
import unicodedata
from dataclasses import dataclass
from typing import Literal

import pymupdf

from app.leitura.modelo import PaginaLida
from app.pdf_text import (
    _SINAIS_MEMORIA,
    MAX_PAGINAS,
    MIN_CARACTERES_POR_PAGINA,
    medir_legibilidade,
    normalizar_espacos,
    remover_controle,
    texto_ilegivel,
)

log = logging.getLogger(__name__)

AREA_IMAGEM_ESCANEADA = 0.10
AREA_IMAGEM_DOMINANTE = 0.60
MAX_CARACTERES_IMAGEM_DOMINANTE = 400
MAX_PROPORCAO_CONTROLE = 0.10
MIN_PROPORCAO_INVISIVEL = 0.5
MAX_CARACTERES_FORMULARIO = 20_000
MAX_NIVEIS_HERANCA = 10
MIN_DESENHOS_VETORIAIS = 50
MIN_DESENHOS_COM_CURVA = 8

MOTIVO_TYPE3 = "fonte_type3_sem_unicode"
MOTIVO_ESCANEADA = "pagina_escaneada"
MOTIVO_IMAGEM_DOMINA = "imagem_domina_pagina"
MOTIVO_DESENHO_VETORIAL = "desenho_vetorial_sem_texto"
MOTIVO_CARACTERES_INVALIDOS = "caracteres_invalidos"
MOTIVO_CAMADA_INVISIVEL = "camada_invisivel_ilegivel"
MOTIVO_ILEGIVEL = "texto_ilegivel"
MOTIVOS_LIXO = frozenset({MOTIVO_TYPE3, MOTIVO_CARACTERES_INVALIDOS, MOTIVO_CAMADA_INVISIVEL, MOTIVO_ILEGIVEL})
ALERTA_PAGINA_VAZIA = "pagina_vazia"
ALERTA_CAMADA_OCR = "camada_ocr_existente"
ALERTA_FORMULARIO = "campos_formulario"

CABECALHO_FORMULARIO = "[Campos do formulário]"
MARCADOR_FORMULARIO_CORTADO = "\n[... campos cortados ...]"

_TIPOS_COM_VALOR = frozenset({
    pymupdf.PDF_WIDGET_TYPE_TEXT,
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX,
    pymupdf.PDF_WIDGET_TYPE_LISTBOX,
})
_TIPOS_MARCAVEIS = frozenset({pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON})
_TIPOS_ANOTACAO_COM_TEXTO = ("FreeText", "Text", "Stamp")
_QUEBRA_DE_LINHA = re.compile(r"[\r\n\x0b\x0c]")
_ESCAPES_LITERAIS = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
_DIGITOS_OCTAIS = frozenset("01234567")
_DIGITOS_HEXA = frozenset(string.hexdigits)
BOM_UTF16BE = b"\xfe\xff"
BOM_UTF8 = b"\xef\xbb\xbf"


@dataclass
class DecisaoPagina:
    numero: int
    decisao: Literal["nativo", "ocr"]
    motivos: list[str]
    alertas: list[str]
    caracteres: int
    prop_legivel: float
    prop_palavras_comuns: float
    n_palavras: int
    prop_controle: float
    fontes_type3_sem_unicode: int
    area_imagem: float
    prop_texto_invisivel: float
    texto_nativo: str
    bloco_formulario: str | None
    desenhos_vetoriais: int = 0
    desenhos_com_curva: int = 0

    def para_pagina_lida(self) -> PaginaLida | None:
        if self.decisao == "ocr":
            return None
        alertas = list(self.alertas)
        if self.bloco_formulario is None:
            return PaginaLida(numero=self.numero, origem="nativo", texto=self.texto_nativo, alertas=alertas)
        if self.texto_nativo:
            texto = f"{self.texto_nativo}\n\n{self.bloco_formulario}"
            return PaginaLida(numero=self.numero, origem="nativo", texto=texto, alertas=alertas)
        return PaginaLida(numero=self.numero, origem="formulario", texto=self.bloco_formulario, alertas=alertas)


def _proporcao_controle(bruto: str) -> float:
    if not bruto:
        return 0.0
    controle = len(bruto) - len(remover_controle(bruto))
    uso_privado = sum(1 for caractere in bruto if unicodedata.category(caractere) == "Co")
    return round((controle + uso_privado) / len(bruto), 4)


def _fontes_type3_sem_unicode(doc: pymupdf.Document, pagina: pymupdf.Page, trace: list[dict]) -> int:
    fontes = pagina.get_fonts(full=True)
    spans = {span["font"] for span in trace}
    ambiguos = {n for _x, _e, t, b, r, *_ in fontes if t != "Type3" for n in (b, r) if n}
    conteudo = None
    usadas = set()
    for xref, _ext, tipo, base, nome_recurso, *_ in fontes:
        if tipo != "Type3" or _chave_pdf(doc, xref, "ToUnicode")[0] != "null":
            continue
        for nome in spans:
            if f"({xref} 0 R)" in nome:
                usadas.add(xref)
                break
            if not nome or nome not in (base, nome_recurso):
                continue
            if nome not in ambiguos:
                usadas.add(xref)
                break
            if conteudo is None:
                conteudo = _nomes_com_tf(_conteudo_da_pagina(doc, pagina))
            if nome_recurso and {nome_recurso.encode("utf-8", "surrogateescape"), nome_recurso.encode("latin-1", "replace")} & conteudo:
                usadas.add(xref)
                break
    return len(usadas)


_TF = re.compile(rb"/([^\s/\[\]()<>{}%]+)\s+[-+\d.]+\s+Tf")
_ESCAPE_NOME = re.compile(rb"#([0-9A-Fa-f]{2})")


def _nomes_com_tf(conteudo: bytes) -> set[bytes]:
    nomes = _TF.findall(conteudo)
    return set(nomes) | {_ESCAPE_NOME.sub(lambda m: bytes([int(m.group(1), 16)]), nome) for nome in nomes}


def _conteudo_da_pagina(doc: pymupdf.Document, pagina: pymupdf.Page) -> bytes:
    partes = [pagina.read_contents() or b""]
    for xref, *_ in pagina.get_xobjects():
        try:
            partes.append(doc.xref_stream(xref) or b"")
        except (ValueError, RuntimeError):
            continue
    return b"\n".join(partes)


def _chave_pdf(doc: pymupdf.Document, xref: int, chave: str) -> tuple[str, str]:
    if not 0 < xref < doc.xref_length():
        return "null", "null"
    try:
        return doc.xref_get_key(xref, chave)
    except (ValueError, RuntimeError):
        return "null", "null"


def _area_imagem(pagina: pymupdf.Page) -> float:
    area_pagina = pagina.rect.get_area()
    if area_pagina <= 0:
        return 0.0
    coberta = sum((pymupdf.Rect(info["bbox"]) & pagina.rect).get_area() for info in pagina.get_image_info())
    return round(min(1.0, coberta / area_pagina), 4)


def _proporcao_invisivel(trace: list[dict]) -> float:
    total = 0
    invisiveis = 0
    for span in trace:
        n = len(span["chars"])
        total += n
        if span["type"] == 3:
            invisiveis += n
    return round(invisiveis / total, 4) if total else 0.0


def _limpo(texto: str) -> str:
    partes = (remover_controle(parte).strip() for parte in _QUEBRA_DE_LINHA.split(texto))
    return " ".join(parte for parte in partes if parte)


def _codificar(texto: str) -> bytes:
    return texto.encode("latin-1", errors="replace")


def _decodificar(dados: bytes) -> str:
    if dados.startswith(BOM_UTF16BE):
        return dados[len(BOM_UTF16BE):].decode("utf-16-be", errors="replace")
    if dados.startswith(BOM_UTF8):
        return dados[len(BOM_UTF8):].decode("utf-8", errors="replace")
    return dados.decode("latin-1")


def _bytes_de_literal(texto: str, inicio: int) -> tuple[bytes, int]:
    saida = bytearray()
    profundidade = 1
    i = inicio + 1
    n = len(texto)
    while i < n:
        c = texto[i]
        if c == "\\":
            i += 1
            if i >= n:
                break
            proximo = texto[i]
            if proximo in _DIGITOS_OCTAIS:
                fim = i
                while fim < n and fim - i < 3 and texto[fim] in _DIGITOS_OCTAIS:
                    fim += 1
                saida.append(int(texto[i:fim], 8) & 0xFF)
                i = fim
                continue
            if proximo == "\r":
                i += 2 if texto[i + 1:i + 2] == "\n" else 1
                continue
            if proximo == "\n":
                i += 1
                continue
            saida += _codificar(_ESCAPES_LITERAIS.get(proximo, proximo))
            i += 1
            continue
        if c == "(":
            profundidade += 1
        elif c == ")":
            profundidade -= 1
            if profundidade == 0:
                return bytes(saida), i + 1
        saida += _codificar(c)
        i += 1
    return bytes(saida), n


def _bytes_de_hex(texto: str, inicio: int) -> tuple[bytes, int]:
    fim = texto.find(">", inicio + 1)
    if fim == -1:
        fim = len(texto)
    digitos = [c for c in texto[inicio + 1:fim] if c in _DIGITOS_HEXA]
    if len(digitos) % 2:
        digitos.append("0")
    return bytes.fromhex("".join(digitos)), min(fim + 1, len(texto))


def _strings_do_array_pdf(bruto: str) -> list[str]:
    itens = []
    i = 0
    n = len(bruto)
    while i < n:
        c = bruto[i]
        if c == "(":
            dados, i = _bytes_de_literal(bruto, i)
        elif c == "<":
            dados, i = _bytes_de_hex(bruto, i)
        else:
            i += 1
            continue
        texto = _decodificar(dados).strip()
        if texto:
            itens.append(texto)
    return itens


def _valor_do_pdf(pagina: pymupdf.Page, widget) -> list[str]:
    documento = pagina.parent
    atual = widget.xref
    for _ in range(1 + MAX_NIVEIS_HERANCA):
        tipo, bruto = _chave_pdf(documento, atual, "V")
        if tipo == "array":
            return _strings_do_array_pdf(bruto)
        if tipo == "string":
            return [bruto] if bruto.strip() else []
        if tipo != "null":
            return []
        tipo_pai, bruto_pai = _chave_pdf(documento, atual, "Parent")
        if tipo_pai != "xref":
            return []
        atual = int(bruto_pai.split()[0])
        if not 0 < atual < documento.xref_length():
            return []
    return []


def _nome_do_campo(widget) -> str:
    rotulo = _limpo(getattr(widget, "field_label", "") or "")
    return rotulo or _limpo(widget.field_name or "") or "campo sem nome"


def _linhas_do_formulario(pagina: pymupdf.Page) -> list[str]:
    linhas = []
    for widget in pagina.widgets() or []:
        nome = _nome_do_campo(widget)
        valor = widget.field_value
        if widget.field_type in _TIPOS_COM_VALOR:
            if not valor:
                valor = _valor_do_pdf(pagina, widget)
            if isinstance(valor, (list, tuple)):
                itens = (_limpo(str(item)) for item in valor)
                texto = ", ".join(item for item in itens if item)
            else:
                texto = _limpo(valor or "")
            if texto:
                linhas.append(f"{nome}: {texto}")
        elif widget.field_type in _TIPOS_MARCAVEIS:
            if valor and valor != "Off":
                linhas.append(f"{nome}: marcado")
    for anotacao in pagina.annots() or []:
        tipo = anotacao.type[1]
        if tipo not in _TIPOS_ANOTACAO_COM_TEXTO:
            continue
        conteudo = _limpo(anotacao.info.get("content") or "")
        if conteudo:
            linhas.append(f"Anotação ({tipo}): {conteudo}")
    return linhas


def bloco_formulario(pagina: pymupdf.Page) -> str | None:
    linhas = _linhas_do_formulario(pagina)
    if not linhas:
        return None
    bloco = f"{CABECALHO_FORMULARIO}\n" + "\n".join(linhas)
    if len(bloco) > MAX_CARACTERES_FORMULARIO:
        bloco = bloco[:MAX_CARACTERES_FORMULARIO] + MARCADOR_FORMULARIO_CORTADO
    return bloco


def _contar_desenhos(pagina: pymupdf.Page) -> tuple[int, int]:
    try:
        desenhos = pagina.get_cdrawings()
    except MemoryError:
        raise
    except Exception as erro:
        if any(sinal in str(erro).lower() for sinal in _SINAIS_MEMORIA):
            raise MemoryError() from None
        log.warning(
            "página %d: desenhos não contados (%s); a página é decidida só pelo texto",
            pagina.number + 1, type(erro).__name__,
        )
        return 0, 0
    curvas = sum(1 for desenho in desenhos if any(item[0] == "c" for item in desenho["items"]))
    return len(desenhos), curvas


def analisar_pagina(doc: pymupdf.Document, pagina: pymupdf.Page) -> DecisaoPagina:
    bruto = pagina.get_text("text")
    texto_normal = normalizar_espacos(remover_controle(bruto))
    caracteres = len(texto_normal)
    prop_legivel, prop_comuns, n_palavras = medir_legibilidade(bruto)
    controle = _proporcao_controle(bruto)
    trace = pagina.get_texttrace()
    type3 = _fontes_type3_sem_unicode(doc, pagina, trace)
    area = _area_imagem(pagina)
    invisivel = _proporcao_invisivel(trace)
    formulario = bloco_formulario(pagina)
    desenhos, curvas = _contar_desenhos(pagina) if caracteres < MIN_CARACTERES_POR_PAGINA else (0, 0)

    motivos = []
    if type3 >= 1:
        motivos.append(MOTIVO_TYPE3)
    if caracteres < MIN_CARACTERES_POR_PAGINA and area >= AREA_IMAGEM_ESCANEADA:
        motivos.append(MOTIVO_ESCANEADA)
    if area >= AREA_IMAGEM_DOMINANTE and caracteres < MAX_CARACTERES_IMAGEM_DOMINANTE:
        motivos.append(MOTIVO_IMAGEM_DOMINA)
    if desenhos >= MIN_DESENHOS_VETORIAIS or (caracteres == 0 and curvas >= MIN_DESENHOS_COM_CURVA):
        motivos.append(MOTIVO_DESENHO_VETORIAL)
    if controle >= MAX_PROPORCAO_CONTROLE:
        motivos.append(MOTIVO_CARACTERES_INVALIDOS)
    if texto_ilegivel(bruto):
        motivos.append(MOTIVO_CAMADA_INVISIVEL if invisivel >= MIN_PROPORCAO_INVISIVEL else MOTIVO_ILEGIVEL)

    decisao = "ocr" if motivos else "nativo"
    alertas = []
    if (
        not motivos and caracteres == 0 and area < AREA_IMAGEM_ESCANEADA and formulario is None
        and desenhos < MIN_DESENHOS_VETORIAIS and curvas < MIN_DESENHOS_COM_CURVA
    ):
        alertas.append(ALERTA_PAGINA_VAZIA)
    if not motivos and invisivel >= MIN_PROPORCAO_INVISIVEL:
        alertas.append(ALERTA_CAMADA_OCR)
    if formulario is not None:
        alertas.append(ALERTA_FORMULARIO)

    return DecisaoPagina(
        numero=pagina.number + 1,
        decisao=decisao,
        motivos=motivos,
        alertas=alertas,
        caracteres=caracteres,
        prop_legivel=round(prop_legivel, 4),
        prop_palavras_comuns=round(prop_comuns, 4),
        n_palavras=n_palavras,
        prop_controle=controle,
        fontes_type3_sem_unicode=type3,
        area_imagem=area,
        prop_texto_invisivel=invisivel,
        texto_nativo="" if MOTIVOS_LIXO.intersection(motivos) else texto_normal,
        bloco_formulario=formulario,
        desenhos_vetoriais=desenhos,
        desenhos_com_curva=curvas,
    )


def analisar_documento(doc: pymupdf.Document, max_paginas: int = MAX_PAGINAS) -> list[DecisaoPagina]:
    total = min(doc.page_count, max_paginas)
    return [analisar_pagina(doc, doc[indice]) for indice in range(total)]
