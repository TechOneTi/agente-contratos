from __future__ import annotations

import struct
import zipfile
import zlib
from pathlib import Path

MAX_ENTRADAS_ZIP = 10_000
MB = 1024 * 1024
BLOCO_LEITURA = 64 * 1024
_ERROS_ZIP = (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError, RuntimeError, ValueError, struct.error)


class ZipGrandeDemais(Exception):
    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


def _mb(valor: int) -> str:
    return f"{valor / MB:.1f}".removesuffix(".0")


def conferir_zip(caminho: str | Path, max_bytes: int, max_entradas: int | None = None) -> str | None:
    limite_entradas = MAX_ENTRADAS_ZIP if max_entradas is None else max_entradas
    try:
        with zipfile.ZipFile(caminho) as zf:
            entradas = zf.infolist()
    except _ERROS_ZIP as erro:
        return f"zip_corrompido ({type(erro).__name__})"
    declarado = sum(entrada.file_size for entrada in entradas)
    if declarado > max_bytes:
        return f"zip_grande_demais ({_mb(declarado)} MB descompactados; limite {_mb(max_bytes)} MB)"
    if len(entradas) > limite_entradas:
        return f"zip_com_entradas_demais ({len(entradas)})"
    return None


def orcamento_restante(zip_max_mb: int, restantes: int | None) -> int:
    return max(0, restantes) if restantes is not None else zip_max_mb * MB


def ler_entrada(zf: zipfile.ZipFile, entrada: str | zipfile.ZipInfo, limite_bytes: int) -> bytes:
    partes: list[bytes] = []
    lidos = 0
    with zf.open(entrada) as arquivo:
        while True:
            bloco = arquivo.read(BLOCO_LEITURA)
            if not bloco:
                break
            lidos += len(bloco)
            if lidos > limite_bytes:
                raise ZipGrandeDemais("zip_grande_demais (conteúdo descompactado passou do limite)")
            partes.append(bloco)
    return b"".join(partes)
