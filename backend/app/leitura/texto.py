from __future__ import annotations

import codecs
import csv
import io
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path

from app.leitura.html_texto import html_para_texto
from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.office import dividir_em_partes
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.tipo import detectar_tipo
from app.leitura.zip_seguro import MB

MAX_BYTES_TEXTO = 50 * 1024 * 1024
MAX_GRUPOS_RTF = 500
CSV_AMOSTRA_CARACTERES = 64 * 1024
CSV_CAMPO_MAXIMO = 10 * 1024 * 1024
DELIMITADORES_CSV = ";,\t|"
MOTIVO_SEM_TEXTO = "sem_texto"
ALERTA_CSV_INVALIDO = "csv_invalido"
ALERTA_TEXTO_TRUNCADO = "texto_truncado"
DESTINOS_RTF_IGNORADOS = frozenset({
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "listtable", "listoverridetable", "rsidtbl",
    "generator", "xmlnstbl", "themedata", "colorschememapping", "datastore", "latentstyles",
})
_CONTROLES_QUEBRA = frozenset({"par", "line", "row"})
_TOKEN_RTF = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}]+)", re.DOTALL)
_SIMBOLOS_RTF = {"{": "{", "}": "}", "\\": "\\", "~": " ", "_": "-"}


class RtfInvalido(Exception):
    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


@dataclass
class _Grupo:
    ignorar: bool = False
    uc: int = 1
    cp: str = "cp1252"
    pular: int = 0
    primeiro: bool = True


def decodificar_texto(dados: bytes, truncado: bool = False) -> tuple[str, str]:
    if dados[:2] in (b"\xff\xfe", b"\xfe\xff"):
        if truncado and len(dados) % 2:
            dados = dados[:-1]
        return dados.decode("utf-16", errors="replace"), "utf-16"
    if dados.startswith(b"\xef\xbb\xbf"):
        dados = dados[3:]
    try:
        return codecs.getincrementaldecoder("utf-8")().decode(dados, final=not truncado), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return dados.decode("cp1252"), "cp1252"
    except UnicodeDecodeError:
        return dados.decode("latin-1"), "latin-1"


def rtf_para_texto(rtf: str) -> str:
    pilha: list[_Grupo] = [_Grupo()]
    saida: list[str] = []
    pos = 0
    while pos < len(rtf):
        m = _TOKEN_RTF.match(rtf, pos)
        if m is None:
            pos += 1
            continue
        pos = m.end()
        palavra, parametro, hexadecimal, simbolo, chave, trecho = m.groups()
        grupo = pilha[-1]
        if chave == "{":
            pilha.append(replace(grupo, primeiro=True, pular=0))
            if len(pilha) - 1 > MAX_GRUPOS_RTF:
                raise RtfInvalido("profundidade")
            continue
        if chave == "}":
            if len(pilha) > 1:
                pilha.pop()
            continue
        if trecho is not None:
            if grupo.primeiro and not trecho.strip():
                continue
            grupo.primeiro = False
            for caractere in trecho:
                if caractere in "\r\n":
                    continue
                _caractere(grupo, caractere, saida)
            continue
        if grupo.primeiro:
            grupo.primeiro = False
            if simbolo == "*" or (palavra is not None and palavra in DESTINOS_RTF_IGNORADOS):
                grupo.ignorar = True
        if palavra == "bin":
            valor = _inteiro(parametro)
            if valor is None:
                grupo.ignorar = True
            else:
                pos += max(0, valor)
            continue
        if hexadecimal is not None:
            _caractere(grupo, bytes([int(hexadecimal, 16)]).decode(grupo.cp, errors="replace"), saida)
        elif palavra is not None:
            _controle(grupo, palavra, parametro, saida)
        elif simbolo is not None and simbolo in _SIMBOLOS_RTF:
            _caractere(grupo, _SIMBOLOS_RTF[simbolo], saida)
        elif simbolo in ("\r", "\n"):
            _emitir(grupo, "\n", saida)
    linhas = "".join(saida).split("\n")
    return "\n".join(linha[:-3] if linha.endswith(" | ") else linha for linha in linhas)


def _inteiro(texto: str | None) -> int | None:
    if texto is None:
        return None
    try:
        return int(texto)
    except ValueError:
        return None


def _emitir(grupo: _Grupo, texto: str, saida: list[str]) -> None:
    if not grupo.ignorar:
        saida.append(texto)


def _caractere(grupo: _Grupo, caractere: str, saida: list[str]) -> None:
    if grupo.pular > 0:
        grupo.pular -= 1
        return
    _emitir(grupo, caractere, saida)


def _controle(grupo: _Grupo, palavra: str, parametro: str | None, saida: list[str]) -> None:
    if palavra in _CONTROLES_QUEBRA:
        _emitir(grupo, "\n", saida)
    elif palavra == "tab":
        _emitir(grupo, "\t", saida)
    elif palavra == "cell":
        _emitir(grupo, " | ", saida)
    elif palavra == "uc":
        valor = _inteiro(parametro)
        if valor is not None:
            grupo.uc = max(0, valor)
    elif palavra == "ansicpg" and parametro is not None:
        nome = f"cp{parametro}"
        try:
            codecs.lookup(nome)
            grupo.cp = nome
        except LookupError:
            pass
    elif palavra == "u":
        codigo = _inteiro(parametro)
        if codigo is None:
            return
        if codigo < 0:
            codigo += 65536
        valido = 0 <= codigo <= 0x10FFFF and not 0xD800 <= codigo <= 0xDFFF
        _emitir(grupo, chr(codigo) if valido else "?", saida)
        grupo.pular = grupo.uc


def _delimitador(texto: str, extensao: str) -> str:
    if extensao == ".tsv":
        return "\t"
    try:
        return csv.Sniffer().sniff(texto[:CSV_AMOSTRA_CARACTERES], delimiters=DELIMITADORES_CSV).delimiter
    except csv.Error:
        primeira = texto.split("\n", 1)[0]
        return ";" if primeira.count(";") > primeira.count(",") else ","


def _linhas_csv(texto: str, delimitador: str) -> list[str]:
    csv.field_size_limit(CSV_CAMPO_MAXIMO)
    linhas: list[str] = []
    for linha in csv.reader(io.StringIO(texto), delimiter=delimitador):
        celulas = [" ".join(celula.split()) for celula in linha]
        while celulas and not celulas[-1]:
            celulas.pop()
        if celulas:
            linhas.append(" | ".join(celulas))
    return linhas


def _limpar(texto: str) -> str:
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in texto if c in "\n\t" or unicodedata.category(c) != "Cc")


def _tamanho(valor: int) -> str:
    return f"{valor // MB} MB" if valor >= MB and valor % MB == 0 else f"{valor} bytes"


def ler_texto(caminho: str | Path, config: ConfigLeituraPdf) -> DocumentoLido:
    caminho = Path(caminho)
    limite = MAX_BYTES_TEXTO
    try:
        with open(caminho, "rb") as arq:
            dados = arq.read(limite + 1)
        tipo = detectar_tipo(caminho)
    except OSError as erro:
        return DocumentoLido(tipo_real="texto", status="nao_lido", motivo=f"erro_ao_abrir ({type(erro).__name__})")
    truncado = len(dados) > limite
    if truncado:
        dados = dados[:limite]
    tipo_real = tipo if tipo in ("html", "rtf") else "texto"
    texto, codificacao = decodificar_texto(dados, truncado)
    metadados: dict = {"codificacao": codificacao}
    if tipo_real == "rtf":
        try:
            texto = rtf_para_texto(texto)
        except RtfInvalido as erro:
            return DocumentoLido(tipo_real="rtf", status="nao_lido", motivo=f"rtf_invalido ({erro.motivo})",
                                 metadados=metadados)
    elif tipo_real == "html":
        texto = html_para_texto(texto.replace("\r", " ").replace("\n", " "))
    texto = _limpar(texto)
    extensao = caminho.suffix.lower()
    csv_invalido = False
    if tipo_real == "texto" and extensao in (".csv", ".tsv"):
        try:
            delimitador = _delimitador(texto, extensao)
            texto = "\n".join(_linhas_csv(texto, delimitador))
            metadados["delimitador"] = delimitador
        except csv.Error:
            csv_invalido = True
    if not texto.strip():
        return DocumentoLido(tipo_real=tipo_real, status="nao_lido", motivo=MOTIVO_SEM_TEXTO, metadados=metadados)
    metadados["caracteres"] = len(texto)
    partes = dividir_em_partes(texto)
    paginas = []
    for numero, parte in enumerate(partes, start=1):
        alertas = []
        if csv_invalido:
            alertas.append(ALERTA_CSV_INVALIDO)
        if truncado and numero == len(partes):
            alertas.append(ALERTA_TEXTO_TRUNCADO)
        paginas.append(PaginaLida(numero=numero, origem="texto", texto=parte, subdocumento=f"parte {numero}",
                                  alertas=alertas))
    if truncado:
        return DocumentoLido(
            tipo_real=tipo_real, status="parcial", paginas=paginas,
            motivo=f"{ALERTA_TEXTO_TRUNCADO} ({_tamanho(limite)})", metadados=metadados,
        )
    return DocumentoLido(tipo_real=tipo_real, status="ok", paginas=paginas, metadados=metadados)
