from __future__ import annotations

import datetime
import posixpath
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree as _ET_SEGURO
from defusedxml.common import DefusedXmlException

from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.pdf import ConfigLeituraPdf, _se_memoria_levanta
from app.leitura.tipo import detectar_tipo
from app.leitura.zip_seguro import (
    _ERROS_ZIP,
    ZipGrandeDemais,
    conferir_zip,
    ler_entrada,
    orcamento_restante,
)

TAMANHO_PARTE = 3000
FATOR_POSICOES_PERCORRIDAS = 10
TIPOS_OFFICE = ("docx", "xlsx", "pptx")
MOTIVO_SEM_TEXTO = "sem_texto"
TITULO_CABECALHOS = "[Cabeçalhos e rodapés]"
TITULO_NOTAS = "[Notas]"
TITULO_NOTAS_SLIDE = "[Notas do slide]"
_NOTAS_SEPARADORAS = ("separator", "continuationSeparator", "continuationNotice")

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"

W_BODY, W_P, W_TBL, W_TR, W_TC = _W + "body", _W + "p", _W + "tbl", _W + "tr", _W + "tc"
W_T, W_TAB, W_PTAB, W_BR, W_CR = _W + "t", _W + "tab", _W + "ptab", _W + "br", _W + "cr"
W_NOBREAK, W_DEL, W_MOVEFROM = _W + "noBreakHyphen", _W + "del", _W + "moveFrom"
W_DELTEXT, W_INSTRTEXT, W_PPR, W_RPR = _W + "delText", _W + "instrText", _W + "pPr", _W + "rPr"
W_TBLPR, W_TRPR, W_TCPR, W_SECTPR = _W + "tblPr", _W + "trPr", _W + "tcPr", _W + "sectPr"
W_FOOTNOTE, W_ENDNOTE, W_TYPE = _W + "footnote", _W + "endnote", _W + "type"
MC_ALTERNATE, MC_CHOICE = _MC + "AlternateContent", _MC + "Choice"
_IGNORAR_INLINE = {W_DEL, W_MOVEFROM, W_DELTEXT, W_INSTRTEXT, W_PPR, W_RPR}
_IGNORAR_BLOCO = {W_PPR, W_RPR, W_SECTPR, W_TBLPR, W_TRPR, W_TCPR, W_DEL, W_MOVEFROM}

A_P, A_T, A_BR, A_TBL, A_TR, A_TC = _A + "p", _A + "t", _A + "br", _A + "tbl", _A + "tr", _A + "tc"
P_SP, P_SLDID = _P + "sp", _P + "sldId"


def dividir_em_partes(texto: str, tamanho: int = TAMANHO_PARTE) -> list[str]:
    segmentos: list[tuple[str, str]] = []
    for linha in texto.split("\n"):
        if len(linha) <= tamanho:
            segmentos.append((linha, "\n"))
            continue
        pedacos = _cortar_linha(linha, tamanho)
        segmentos.extend((pedaco, "") for pedaco in pedacos[:-1])
        segmentos.append((pedacos[-1], "\n"))

    partes: list[str] = []
    atual = ""
    for trecho, separador in segmentos:
        if atual and len(atual) + len(trecho) > tamanho:
            partes.append(_sem_quebra_final(atual))
            atual = ""
        atual += trecho + separador
    partes.append(_sem_quebra_final(atual))
    return [parte for parte in partes if parte.strip()]


def ler_office(caminho: str | Path, config: ConfigLeituraPdf) -> DocumentoLido:
    gasto = _Gasto()
    doc = _ler_office(Path(caminho), config, gasto)
    return doc.model_copy(update={"metadados": {**doc.metadados, "bytes_descompactados": gasto.usado}})


def _ler_office(caminho: Path, config: ConfigLeituraPdf, gasto: _Gasto) -> DocumentoLido:
    try:
        tipo = detectar_tipo(caminho)
    except OSError as erro:
        return _nao_lido("desconhecido", f"erro_ao_abrir ({type(erro).__name__})")
    if tipo not in TIPOS_OFFICE:
        return _nao_lido(tipo, f"formato_nao_suportado ({tipo})")
    limite = orcamento_restante(config.zip_max_mb, config.zip_bytes_restantes)
    motivo = conferir_zip(caminho, limite)
    if motivo is not None:
        return _nao_lido(tipo, motivo)
    try:
        with zipfile.ZipFile(caminho) as zf:
            orcamento = _Orcamento(zf, limite, gasto)
            if tipo == "docx":
                return _ler_docx(orcamento)
            if tipo == "pptx":
                return _ler_pptx(orcamento)
            gasto.usado = orcamento.declarado()
            return _ler_xlsx(caminho, config)
    except ZipGrandeDemais as erro:
        return _nao_lido(tipo, erro.motivo)
    except DefusedXmlException as erro:
        return _nao_lido(tipo, f"xml_proibido ({type(erro).__name__})")
    except ParseError:
        return _nao_lido(tipo, "xml_invalido")
    except RecursionError:
        return _nao_lido(tipo, "erro_interno (RecursionError)")
    except ValueError as erro:
        causa = erro.__cause__ or erro.__context__
        if isinstance(causa, DefusedXmlException):
            return _nao_lido(tipo, f"xml_proibido ({type(causa).__name__})")
        if isinstance(causa, ParseError):
            return _nao_lido(tipo, "xml_invalido")
        return _nao_lido(tipo, f"erro_interno ({type(erro).__name__})")
    except _ERROS_ZIP as erro:
        return _nao_lido(tipo, f"zip_corrompido ({type(erro).__name__})")
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        return _nao_lido(tipo, f"erro_interno ({type(erro).__name__})")


@dataclass
class _Gasto:
    usado: int = 0


class _Orcamento:
    def __init__(self, zf: zipfile.ZipFile, limite_bytes: int, gasto: _Gasto):
        self.zf = zf
        self.nomes = set(zf.namelist())
        self.limite = limite_bytes
        self.gasto = gasto

    @property
    def usado(self) -> int:
        return self.gasto.usado

    def tem(self, nome: str) -> bool:
        return nome in self.nomes

    def ler(self, nome: str) -> bytes:
        dados = ler_entrada(self.zf, nome, self.limite - self.gasto.usado)
        self.gasto.usado += len(dados)
        return dados

    def declarado(self) -> int:
        return sum(info.file_size for info in self.zf.infolist())

    def xml(self, nome: str) -> Element:
        return _ET_SEGURO.fromstring(self.ler(nome), forbid_dtd=True)


def _nao_lido(tipo: str, motivo: str, metadados: dict[str, Any] | None = None) -> DocumentoLido:
    return DocumentoLido(tipo_real=tipo, status="nao_lido", motivo=motivo, metadados=metadados or {})


def _sem_quebra_final(texto: str) -> str:
    return texto[:-1] if texto.endswith("\n") else texto


def _cortar_linha(linha: str, tamanho: int) -> list[str]:
    pedacos: list[str] = []
    inicio = 0
    while len(linha) - inicio > tamanho:
        espaco = linha.rfind(" ", inicio, inicio + tamanho)
        fim = espaco + 1 if espaco >= 0 else inicio + tamanho
        pedacos.append(linha[inicio:fim])
        inicio = fim
    pedacos.append(linha[inicio:])
    return pedacos


def _juntar(blocos: list[str]) -> str:
    saida: list[str] = []
    for bloco in blocos:
        for linha in bloco.split("\n"):
            if linha.strip():
                saida.append(linha.rstrip())
    return "\n".join(saida)


def _celula(linhas: list[str]) -> str:
    return " ".join("\n".join(linhas).split())


def _visiveis(el: Element):
    for filho in el:
        if filho.tag == MC_ALTERNATE:
            for escolha in filho:
                if escolha.tag == MC_CHOICE:
                    yield from _visiveis(escolha)
                    break
        else:
            yield filho


def _texto_paragrafo(paragrafo: Element) -> str:
    partes: list[str] = []
    _inline_docx(paragrafo, partes)
    return "".join(partes)


def _inline_docx(el: Element, partes: list[str]) -> None:
    for filho in _visiveis(el):
        tag = filho.tag
        if tag == W_T:
            partes.append(filho.text or "")
        elif tag in (W_TAB, W_PTAB):
            partes.append("\t")
        elif tag in (W_BR, W_CR):
            partes.append("\n")
        elif tag == W_NOBREAK:
            partes.append("-")
        elif tag == W_P:
            partes.append("\n")
            _inline_docx(filho, partes)
            partes.append("\n")
        elif tag == W_TBL:
            partes.append("\n" + "\n".join(_tabela_docx(filho)) + "\n")
        elif tag in _IGNORAR_INLINE:
            continue
        else:
            _inline_docx(filho, partes)


def _tabela_docx(tabela: Element) -> list[str]:
    linhas: list[str] = []
    for tr in _visiveis(tabela):
        if tr.tag != W_TR:
            continue
        celulas = [_celula(_bloco_docx(tc)) for tc in _visiveis(tr) if tc.tag == W_TC]
        if any(celulas):
            linhas.append(" | ".join(celulas).rstrip())
    return linhas


def _bloco_docx(el: Element) -> list[str]:
    saida: list[str] = []
    for filho in _visiveis(el):
        tag = filho.tag
        if tag == W_P:
            saida.append(_texto_paragrafo(filho))
        elif tag == W_TBL:
            saida.extend(_tabela_docx(filho))
        elif tag in _IGNORAR_BLOCO:
            continue
        else:
            saida.extend(_bloco_docx(filho))
    return saida


def _notas_docx(raiz: Element) -> list[str]:
    textos: list[str] = []
    for nota in _visiveis(raiz):
        if nota.tag not in (W_FOOTNOTE, W_ENDNOTE) or nota.get(W_TYPE) in _NOTAS_SEPARADORAS:
            continue
        texto = _juntar(_bloco_docx(nota))
        if texto:
            textos.append(texto)
    return textos


def _ordem_cabecalhos(nomes: set[str]) -> list[str]:
    achados = []
    for nome in nomes:
        m = re.fullmatch(r"word/(?:header|footer)(\d*)\.xml", nome)
        if m:
            achados.append((int(m.group(1) or 0), nome))
    return [nome for _, nome in sorted(achados)]


def _ler_docx(orc: _Orcamento) -> DocumentoLido:
    if not orc.tem("word/document.xml"):
        return _nao_lido("docx", "parte_ausente (word/document.xml)")
    corpo = orc.xml("word/document.xml").find(W_BODY)
    linhas_corpo = _bloco_docx(corpo) if corpo is not None else []

    cabecalhos: list[str] = []
    vistos: set[str] = set()
    for nome in _ordem_cabecalhos(orc.nomes):
        texto = _juntar(_bloco_docx(orc.xml(nome)))
        if texto and texto not in vistos:
            vistos.add(texto)
            cabecalhos.append(texto)

    notas: list[str] = []
    for nome in ("word/footnotes.xml", "word/endnotes.xml"):
        if orc.tem(nome):
            notas.extend(_notas_docx(orc.xml(nome)))

    secoes = [_juntar(linhas_corpo)]
    if cabecalhos:
        secoes.append(TITULO_CABECALHOS + "\n" + "\n".join(cabecalhos))
    if notas:
        secoes.append(TITULO_NOTAS + "\n" + "\n".join(notas))
    texto = "\n\n".join(secao for secao in secoes if secao)
    metadados = {"cabecalhos_rodapes": len(cabecalhos), "notas": len(notas), "caracteres": len(texto)}
    if not texto:
        return _nao_lido("docx", MOTIVO_SEM_TEXTO, metadados)
    paginas = [
        PaginaLida(numero=n, origem="office", texto=parte, subdocumento=f"parte {n}")
        for n, parte in enumerate(dividir_em_partes(texto), start=1)
    ]
    return DocumentoLido(tipo_real="docx", status="ok", paginas=paginas, metadados=metadados)


def _texto_celula(valor: Any) -> str:
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "VERDADEIRO" if valor else "FALSO"
    if isinstance(valor, datetime.datetime):
        texto = valor.strftime("%d/%m/%Y")
        if valor.hour or valor.minute:
            texto += valor.strftime(" %H:%M")
        return texto
    if isinstance(valor, datetime.date):
        return valor.strftime("%d/%m/%Y")
    if isinstance(valor, datetime.time):
        return valor.strftime("%H:%M")
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    return str(valor).replace("\r", " ").replace("\n", " ").strip()


def _linha_tabular(valores: tuple) -> str:
    celulas = [_texto_celula(valor) for valor in valores]
    while celulas and not celulas[-1]:
        celulas.pop()
    return " | ".join(celulas)


def _tem_valor(valor: Any) -> bool:
    return valor is not None and valor != ""


def _formula_sem_cache(valor: Any, formula: Any) -> bool:
    if valor is not None:
        return False
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

    if isinstance(formula, str):
        return formula.startswith("=")
    if isinstance(formula, ArrayFormula):
        return isinstance(formula.text, str) and formula.text.startswith("=")
    return isinstance(formula, DataTableFormula)


def _ultima_posicao_util(valores: tuple, formulas: tuple) -> int:
    for indice in range(max(len(valores), len(formulas)) - 1, -1, -1):
        valor = valores[indice] if indice < len(valores) else None
        formula = formulas[indice] if indice < len(formulas) else None
        if _tem_valor(valor) or _formula_sem_cache(valor, formula):
            return indice + 1
    return 0


def _planilha(ws_valores, ws_formulas, max_celulas: int) -> tuple[list[str], int, bool]:
    linhas: list[str] = []
    com_valor = 0
    percorridas = 0
    sem_cache = 0
    for valores_linha, formulas_linha in zip(
        ws_valores.iter_rows(values_only=True), ws_formulas.iter_rows(values_only=True)
    ):
        comprimento = _ultima_posicao_util(valores_linha, formulas_linha)
        valores = valores_linha[:comprimento]
        formulas = formulas_linha[:comprimento]
        if percorridas + comprimento > max_celulas * FATOR_POSICOES_PERCORRIDAS:
            return linhas, sem_cache, True
        valores_da_linha = sum(1 for v in valores if _tem_valor(v))
        if com_valor + valores_da_linha > max_celulas:
            return linhas, sem_cache, True
        percorridas += comprimento
        com_valor += valores_da_linha
        sem_cache += sum(1 for v, f in zip(valores, formulas) if _formula_sem_cache(v, f))
        texto = _linha_tabular(valores)
        if texto:
            linhas.append(texto)
    return linhas, sem_cache, False


def _ler_xlsx(caminho: Path, config: ConfigLeituraPdf) -> DocumentoLido:
    import openpyxl

    valores_wb = openpyxl.load_workbook(caminho, read_only=True, data_only=True)
    try:
        formulas_wb = openpyxl.load_workbook(caminho, read_only=True, data_only=False)
        try:
            for ws in (*valores_wb.worksheets, *formulas_wb.worksheets):
                ws.reset_dimensions()
            return _ler_planilhas(list(zip(valores_wb.worksheets, formulas_wb.worksheets)), config)
        finally:
            formulas_wb.close()
    finally:
        valores_wb.close()


def _ler_planilhas(pares, config: ConfigLeituraPdf) -> DocumentoLido:
    paginas: list[PaginaLida] = []
    vazias: list[str] = []
    formulas_por_planilha: dict[str, int] = {}
    truncadas: list[str] = []
    for ws_valores, ws_formulas in pares:
        nome = ws_valores.title
        linhas, sem_cache, truncada = _planilha(ws_valores, ws_formulas, config.planilha_max_celulas)
        if sem_cache:
            formulas_por_planilha[nome] = sem_cache
        if truncada:
            truncadas.append(nome)
        if not linhas:
            vazias.append(nome)
            continue
        alertas = []
        if ws_valores.sheet_state != "visible":
            alertas.append("planilha_oculta")
        if truncada:
            alertas.append("planilha_truncada")
        if sem_cache:
            alertas.append("formulas_sem_valor")
        paginas.append(PaginaLida(
            numero=len(paginas) + 1, origem="office", texto="\n".join(linhas),
            subdocumento=f"planilha {nome}", alertas=alertas,
        ))
    metadados = {
        "planilhas": len(pares),
        "planilhas_vazias": vazias,
        "formulas_sem_valor": formulas_por_planilha,
        "planilhas_truncadas": len(truncadas),
    }
    if not paginas:
        motivo = f"planilha_truncada: {len(truncadas)}" if truncadas else MOTIVO_SEM_TEXTO
        return _nao_lido("xlsx", motivo, metadados)
    if truncadas:
        return DocumentoLido(
            tipo_real="xlsx", status="parcial", paginas=paginas, motivo=f"planilha_truncada: {len(truncadas)}",
            metadados=metadados,
        )
    return DocumentoLido(tipo_real="xlsx", status="ok", paginas=paginas, metadados=metadados)


def _resolver(base: str, alvo: str) -> str:
    if alvo.startswith("/"):
        return alvo[1:]
    return posixpath.normpath(posixpath.join(base, alvo))


def _ordem_slides(orc: _Orcamento) -> list[str]:
    if orc.tem("ppt/presentation.xml") and orc.tem("ppt/_rels/presentation.xml.rels"):
        rels = orc.xml("ppt/_rels/presentation.xml.rels")
        alvos = {rel.get("Id"): rel.get("Target", "") for rel in rels.iter(_PKG + "Relationship")}
        ordem = []
        for sld in orc.xml("ppt/presentation.xml").iter(P_SLDID):
            alvo = alvos.get(sld.get(_R + "id"))
            if alvo:
                ordem.append(_resolver("ppt", alvo))
        if ordem:
            return ordem
    achados = []
    for nome in orc.nomes:
        m = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", nome)
        if m:
            achados.append((int(m.group(1)), nome))
    return [nome for _, nome in sorted(achados)]


def _eh_numero_do_slide(forma: Element) -> bool:
    ph = forma.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
    return ph is not None and ph.get("type") == "sldNum"


def _texto_paragrafo_pptx(paragrafo: Element) -> str:
    partes = []
    for el in paragrafo.iter():
        if el.tag == A_T:
            partes.append(el.text or "")
        elif el.tag == A_BR:
            partes.append("\n")
    return "".join(partes)


def _tabela_pptx(tabela: Element) -> list[str]:
    linhas = []
    for tr in tabela.findall(A_TR):
        celulas = [_celula(_bloco_pptx(tc)) for tc in tr.findall(A_TC)]
        if any(celulas):
            linhas.append(" | ".join(celulas).rstrip())
    return linhas


def _bloco_pptx(el: Element, sem_numero: bool = False) -> list[str]:
    saida: list[str] = []
    for filho in el:
        if filho.tag == P_SP and sem_numero and _eh_numero_do_slide(filho):
            continue
        if filho.tag == A_P:
            saida.append(_texto_paragrafo_pptx(filho))
        elif filho.tag == A_TBL:
            saida.extend(_tabela_pptx(filho))
        else:
            saida.extend(_bloco_pptx(filho, sem_numero))
    return saida


def _notas_do_slide(orc: _Orcamento, slide: str) -> str:
    base, arquivo = posixpath.split(slide)
    rels = f"{base}/_rels/{arquivo}.rels"
    if not orc.tem(rels):
        return ""
    for rel in orc.xml(rels).iter(_PKG + "Relationship"):
        if not rel.get("Type", "").endswith("/notesSlide"):
            continue
        alvo = _resolver(base, rel.get("Target", ""))
        if orc.tem(alvo):
            return _juntar(_bloco_pptx(orc.xml(alvo), sem_numero=True))
    return ""


def _ler_pptx(orc: _Orcamento) -> DocumentoLido:
    ordem = _ordem_slides(orc)
    paginas: list[PaginaLida] = []
    sem_texto = 0
    sem_parte = 0
    for posicao, slide in enumerate(ordem, start=1):
        if not orc.tem(slide):
            sem_parte += 1
            continue
        raiz = orc.xml(slide)
        corpo = _juntar(_bloco_pptx(raiz))
        notas = _notas_do_slide(orc, slide)
        blocos = [corpo] if corpo else []
        if notas:
            blocos.append(TITULO_NOTAS_SLIDE + "\n" + notas)
        texto = "\n".join(blocos)
        if not texto:
            sem_texto += 1
            continue
        alertas = ["slide_oculto"] if raiz.get("show") == "0" else []
        paginas.append(PaginaLida(
            numero=posicao, origem="office", texto=texto, subdocumento=f"slide {posicao}", alertas=alertas,
        ))
    metadados = {"slides": len(ordem), "slides_sem_texto": sem_texto, "slides_sem_parte": sem_parte}
    if not paginas:
        return _nao_lido("pptx", MOTIVO_SEM_TEXTO, metadados)
    return DocumentoLido(tipo_real="pptx", status="ok", paginas=paginas, metadados=metadados)
