from __future__ import annotations

import dataclasses
import posixpath
import re
import tempfile
import time
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.leitura.email import _codigo_do_anexo, _resumo_codigos
from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.pdf import ConfigLeituraPdf, _se_memoria_levanta
from app.leitura.tipo import detectar_tipo
from app.leitura.zip_seguro import _ERROS_ZIP, ZipGrandeDemais, conferir_zip, ler_entrada, orcamento_restante

ZIP_MAX_PROFUNDIDADE = 3
TAMANHO_CAMINHO_MAXIMO = 200
MOTIVO_COM_SENHA = "zip_com_senha"
MOTIVO_SEM_CONTEUDO = "zip_sem_conteudo_lido"
MOTIVO_ARQUIVO_DE_SISTEMA = "arquivo_de_sistema"
PASTA_IGNORADA = "__MACOSX"
NOMES_IGNORADOS = frozenset({".DS_Store", "Thumbs.db"})
FLAG_CIFRADO = 0x1
_EXTENSAO_SEGURA = re.compile(r"\.[A-Za-z0-9]{1,8}")

LeitorEntrada = Callable[[Path, str, ConfigLeituraPdf], DocumentoLido]


class _ParadaPorBytes(Exception):
    pass


@dataclass
class _Estado:
    config: ConfigLeituraPdf
    relogio: Callable[[], float]
    leitor: LeitorEntrada
    inicio: float
    limite_bytes: int
    paginas: list[PaginaLida] = field(default_factory=list)
    entradas: list[dict[str, Any]] = field(default_factory=list)
    ignorados: list[dict[str, str]] = field(default_factory=list)
    excedentes: list[dict[str, str]] = field(default_factory=list)
    usado: int = 0
    ocr_usadas: int = 0
    parado: str | None = None


def _leitor_padrao(caminho: Path, nome: str, config: ConfigLeituraPdf) -> DocumentoLido:
    from app.leitura.local import ler_local

    return ler_local(caminho, config, nome=nome)


def caminho_interno_seguro(nome: str) -> str:
    partes: list[str] = []
    for parte in nome.replace("\\", "/").split("/"):
        limpa = "".join(c for c in parte if unicodedata.category(c) != "Cc").strip()
        if limpa in ("", ".", ".."):
            continue
        partes.append(limpa)
    caminho = "/".join(partes)[:TAMANHO_CAMINHO_MAXIMO].rstrip("/")
    return caminho or "entrada"


def _extensao(interno: str) -> str:
    extensao = posixpath.splitext(interno)[1]
    return extensao if _EXTENSAO_SEGURA.fullmatch(extensao) else ""


def _ignorada(interno: str) -> bool:
    return any(parte == PASTA_IGNORADA or parte in NOMES_IGNORADOS for parte in interno.split("/"))


def _registro(nome: str, tipo_real: str, status: str, motivo: str | None, paginas: int, profundidade: int) -> dict:
    return {
        "nome": nome,
        "tipo_real": tipo_real,
        "status": status,
        "motivo": motivo,
        "paginas": paginas,
        "profundidade": profundidade,
    }


def _com_caminho(pagina: PaginaLida, caminho: str) -> PaginaLida:
    subdocumento = caminho if not pagina.subdocumento else f"{caminho} > {pagina.subdocumento}"
    return pagina.model_copy(update={"subdocumento": subdocumento})


def _ler_diretorio(arquivo_zip: Path, profundidade: int, prefixo: str | None, estado: _Estado) -> None:
    with zipfile.ZipFile(arquivo_zip) as zf, tempfile.TemporaryDirectory(prefix="zip_") as pasta:
        for numero, info in enumerate(zf.infolist(), start=1):
            if info.is_dir():
                continue
            _tratar_entrada(zf, info, numero, Path(pasta), profundidade, prefixo, estado)


def _tratar_entrada(
    zf: zipfile.ZipFile, info: zipfile.ZipInfo, numero: int, pasta: Path, profundidade: int,
    prefixo: str | None, estado: _Estado,
) -> None:
    interno = caminho_interno_seguro(info.filename)
    logico = interno if prefixo is None else f"{prefixo} > {interno}"
    if _ignorada(interno):
        estado.ignorados.append({"nome": logico, "motivo": MOTIVO_ARQUIVO_DE_SISTEMA})
        return
    if info.flag_bits & FLAG_CIFRADO:
        estado.entradas.append(_registro(logico, "desconhecido", "nao_lido", MOTIVO_COM_SENHA, 0, profundidade))
        return
    try:
        dados = ler_entrada(zf, info, estado.limite_bytes - estado.usado)
    except ZipGrandeDemais as erro:
        estado.excedentes.append({"nome": logico, "motivo": f"limite_de_bytes ({estado.config.zip_max_mb} MB)"})
        estado.parado = erro.motivo
        raise _ParadaPorBytes() from None
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        motivo = (f"zip_corrompido ({type(erro).__name__})" if isinstance(erro, _ERROS_ZIP)
                  else f"erro_interno ({type(erro).__name__})")
        estado.entradas.append(_registro(logico, "desconhecido", "nao_lido", motivo, 0, profundidade))
        return
    estado.usado += len(dados)
    arquivo = pasta / f"entrada_{numero:03d}{_extensao(interno)}"
    try:
        arquivo.write_bytes(dados)
        tipo = detectar_tipo(arquivo, interno)
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        estado.entradas.append(_registro(logico, "desconhecido", "nao_lido", f"erro_interno ({type(erro).__name__})",
                                         0, profundidade))
        return
    if tipo == "zip":
        _tratar_zip_interno(arquivo, logico, profundidade, estado)
        return
    _ler_com_leitor(arquivo, interno, logico, profundidade, estado)


def _tratar_zip_interno(arquivo: Path, logico: str, profundidade: int, estado: _Estado) -> None:
    if profundidade + 1 > ZIP_MAX_PROFUNDIDADE:
        estado.excedentes.append({"nome": logico, "motivo": f"profundidade_maxima ({ZIP_MAX_PROFUNDIDADE})"})
        return
    motivo = conferir_zip(arquivo, max(0, estado.limite_bytes - estado.usado))
    if motivo is not None:
        estado.entradas.append(_registro(logico, "zip", "nao_lido", motivo, 0, profundidade + 1))
        return
    _ler_diretorio(arquivo, profundidade + 1, logico, estado)


def _ler_com_leitor(arquivo: Path, interno: str, logico: str, profundidade: int, estado: _Estado) -> None:
    restante = max(0.0, estado.config.prazo_segundos - (estado.relogio() - estado.inicio))
    config_entrada = dataclasses.replace(
        estado.config,
        prazo_segundos=restante,
        max_paginas_ocr=max(0, estado.config.max_paginas_ocr - estado.ocr_usadas),
        zip_profundidade=profundidade + 1,
        zip_bytes_restantes=max(0, estado.limite_bytes - estado.usado),
    )
    try:
        doc = estado.leitor(arquivo, interno, config_entrada)
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        estado.entradas.append(_registro(logico, "desconhecido", "nao_lido", f"erro_interno ({type(erro).__name__})",
                                         0, profundidade))
        return
    estado.ocr_usadas += int(doc.metadados.get("paginas_ocr", 0))
    estado.usado += int(doc.metadados.get("bytes_descompactados", 0))
    paginas = [_com_caminho(pagina, logico) for pagina in doc.paginas]
    estado.paginas.extend(paginas)
    estado.entradas.append(_registro(logico, doc.tipo_real, doc.status, doc.motivo, len(paginas), profundidade))


def _montar(estado: _Estado) -> DocumentoLido:
    metadados = {
        "entradas": estado.entradas,
        "ignorados": estado.ignorados,
        "excedentes": estado.excedentes,
        "bytes_descompactados": estado.usado,
    }
    numeradas = [pagina.model_copy(update={"numero": n}) for n, pagina in enumerate(estado.paginas, start=1)]
    if not numeradas:
        motivo = estado.parado or MOTIVO_SEM_CONTEUDO
        return DocumentoLido(tipo_real="zip", status="nao_lido", motivo=motivo, metadados=metadados)
    partes: list[str] = []
    nao_lidas = [registro for registro in estado.entradas if registro["status"] != "ok"]
    if nao_lidas:
        codigos = _resumo_codigos([_codigo_do_anexo(registro) for registro in nao_lidas])
        partes.append(f"{len(nao_lidas)} de {len(estado.entradas)} entradas não lidas por completo ({codigos})")
    if estado.excedentes:
        codigos = _resumo_codigos([item["motivo"].split(" (", 1)[0] for item in estado.excedentes])
        partes.append(f"{len(estado.excedentes)} itens não lidos por limite ({codigos})")
    if partes:
        return DocumentoLido(tipo_real="zip", status="parcial", paginas=numeradas, motivo="; ".join(partes),
                             metadados=metadados)
    return DocumentoLido(tipo_real="zip", status="ok", paginas=numeradas, metadados=metadados)


def ler_zip(
    caminho: str | Path,
    config: ConfigLeituraPdf,
    relogio: Callable[[], float] = time.monotonic,
    leitor_entrada: LeitorEntrada | None = None,
) -> DocumentoLido:
    caminho = Path(caminho)
    if config.zip_profundidade > ZIP_MAX_PROFUNDIDADE:
        return DocumentoLido(tipo_real="zip", status="nao_lido", motivo=f"profundidade_maxima ({ZIP_MAX_PROFUNDIDADE})")
    inicio = relogio()
    limite = orcamento_restante(config.zip_max_mb, config.zip_bytes_restantes)
    motivo = conferir_zip(caminho, limite)
    if motivo is not None:
        return DocumentoLido(tipo_real="zip", status="nao_lido", motivo=motivo)
    estado = _Estado(
        config=config,
        relogio=relogio,
        leitor=leitor_entrada or _leitor_padrao,
        inicio=inicio,
        limite_bytes=limite,
    )
    try:
        _ler_diretorio(caminho, config.zip_profundidade, None, estado)
    except _ParadaPorBytes:
        pass
    return _montar(estado)
