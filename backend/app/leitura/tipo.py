from __future__ import annotations

import codecs
import os
import re
import struct
import unicodedata
import zipfile
import zlib
from pathlib import Path

TIPOS_REAIS = frozenset({
    "pdf", "docx", "xlsx", "pptx", "odt", "ods", "odp", "zip", "doc", "xls", "ppt", "msg", "ole2",
    "png", "jpeg", "gif", "tiff", "bmp", "webp", "heic", "eml", "html", "rtf", "texto", "vazio", "desconhecido",
})
BYTES_INICIO = 8192
ZIP_MAX_ENTRADAS_DETECCAO = 10_000
ZIP_MAX_DIRETORIO_BYTES = 8 * 1024 * 1024
EOCD_BUSCA_BYTES = 65_557
MIMETYPE_MAX_BYTES = 100
PDF_JANELA_BYTES = 1024
HTML_JANELA_CARACTERES = 1024
PROPORCAO_IMPRIMIVEL_MIN = 0.95

_ASSINATURAS_ZIP = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_EOCD = b"PK\x05\x06"
_EOCD_TAMANHO_MIN = 22
_OLE2 = bytes.fromhex("D0CF11E0A1B11AE1")
_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff"
_GIF = (b"GIF87a", b"GIF89a")
_TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
_HEIC_MARCAS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})
_BMP_CABECALHOS = frozenset({12, 40, 52, 56, 64, 108, 124})
_CABECALHOS_EML = frozenset({
    "from", "to", "cc", "subject", "date", "mime-version", "received", "return-path", "message-id",
    "reply-to", "sender", "delivered-to",
})
_LINHA_CABECALHO = re.compile(r"^[A-Za-z0-9-]+:")
_ERROS_ZIP = (
    zipfile.BadZipFile, NotImplementedError, EOFError, RuntimeError, ValueError, OSError, zlib.error, struct.error,
)

_ODF_MIMETYPES = {
    b"application/vnd.oasis.opendocument.text": "odt",
    b"application/vnd.oasis.opendocument.spreadsheet": "ods",
    b"application/vnd.oasis.opendocument.presentation": "odp",
}
_OLE2_POR_EXTENSAO = {
    ".doc": "doc", ".dot": "doc", ".xls": "xls", ".xlt": "xls",
    ".ppt": "ppt", ".pps": "ppt", ".pot": "ppt", ".msg": "msg",
}
_OLE2_POR_CONTENT_TYPE = {
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.ms-outlook": "msg",
}

_TEXTO_OU_HTML = ("texto", "html")
_DIVERGENCIA_EXTENSAO = {
    ".pdf": ("pdf",), ".docx": ("docx",), ".xlsx": ("xlsx",), ".pptx": ("pptx",),
    ".odt": ("odt",), ".ods": ("ods",), ".odp": ("odp",), ".zip": ("zip",),
    ".doc": ("doc",), ".xls": ("xls",), ".ppt": ("ppt",), ".msg": ("msg",), ".eml": ("eml",),
    ".png": ("png",), ".jpg": ("jpeg",), ".jpeg": ("jpeg",), ".jfif": ("jpeg",), ".gif": ("gif",),
    ".tif": ("tiff",), ".tiff": ("tiff",), ".bmp": ("bmp",), ".webp": ("webp",),
    ".heic": ("heic",), ".heif": ("heic",), ".htm": ("html",), ".html": ("html",), ".rtf": ("rtf",),
    ".txt": _TEXTO_OU_HTML, ".csv": _TEXTO_OU_HTML, ".tsv": _TEXTO_OU_HTML, ".log": _TEXTO_OU_HTML,
    ".xml": _TEXTO_OU_HTML, ".json": _TEXTO_OU_HTML,
}
_DIVERGENCIA_CONTENT_TYPE = {
    "application/pdf": ("pdf",),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ("docx",),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ("xlsx",),
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ("pptx",),
    "application/vnd.oasis.opendocument.text": ("odt",),
    "application/vnd.oasis.opendocument.spreadsheet": ("ods",),
    "application/vnd.oasis.opendocument.presentation": ("odp",),
    "application/zip": ("zip",), "application/x-zip-compressed": ("zip",),
    "application/msword": ("doc",), "application/vnd.ms-excel": ("xls",),
    "application/vnd.ms-powerpoint": ("ppt",), "application/vnd.ms-outlook": ("msg",),
    "message/rfc822": ("eml",),
    "image/png": ("png",),
    "image/jpeg": ("jpeg",), "image/jpg": ("jpeg",), "image/pjpeg": ("jpeg",),
    "image/gif": ("gif",), "image/tiff": ("tiff",),
    "image/bmp": ("bmp",), "image/x-ms-bmp": ("bmp",),
    "image/webp": ("webp",), "image/heic": ("heic",), "image/heif": ("heic",),
    "text/html": ("html",),
    "application/rtf": ("rtf",), "text/rtf": ("rtf",),
    "text/plain": ("texto",), "text/csv": ("texto",),
}


def detectar_tipo(caminho: str | Path, nome: str | None = None, content_type: str | None = None) -> str:
    caminho = Path(caminho)
    with open(caminho, "rb") as f:
        ini = f.read(BYTES_INICIO)
        if not ini:
            return "vazio"
        if ini[:4] in _ASSINATURAS_ZIP:
            return _tipo_zip(f, caminho)

    if ini.startswith(_OLE2):
        return _tipo_ole2((nome or "").strip() or caminho.name, _content_type_limpo(content_type))
    if ini.startswith(_PNG):
        return "png"
    if ini.startswith(_JPEG):
        return "jpeg"
    if ini.startswith(_GIF):
        return "gif"
    if ini.startswith(_TIFF):
        return "tiff"
    if ini[:4] == b"RIFF" and ini[8:12] == b"WEBP":
        return "webp"
    if ini[4:8] == b"ftyp" and ini[8:12] in _HEIC_MARCAS:
        return "heic"
    if ini[:2] == b"BM" and len(ini) >= 18 and int.from_bytes(ini[14:18], "little") in _BMP_CABECALHOS:
        return "bmp"
    if b"%PDF-" in ini[:PDF_JANELA_BYTES]:
        return "pdf"

    texto, decodificado_utf16 = _decodificar(ini)
    if ini.lstrip()[:5] == b"{\\rtf":
        return "rtf"
    minusculas = texto.lstrip().lower()
    if minusculas.startswith(("<!doctype html", "<html")):
        return "html"
    if minusculas.startswith("<") and "<html" in minusculas[:HTML_JANELA_CARACTERES]:
        return "html"
    if _parece_eml(texto, cortado=len(ini) == BYTES_INICIO):
        return "eml"
    if (decodificado_utf16 or b"\x00" not in ini) and _proporcao_imprimivel(texto) >= PROPORCAO_IMPRIMIVEL_MIN:
        return "texto"
    return "desconhecido"


def divergencias_tipo(tipo_real: str, nome: str | None, content_type: str | None) -> list[str]:
    if tipo_real == "vazio":
        return []
    mensagens: list[str] = []
    extensao = Path(nome.strip()).suffix.lower() if nome else ""
    aceitos = _DIVERGENCIA_EXTENSAO.get(extensao)
    if aceitos and tipo_real not in aceitos:
        mensagens.append(f"extensão '{extensao}' indica {aceitos[0]}, mas o conteúdo é {tipo_real}")
    ct = _content_type_limpo(content_type)
    aceitos = _DIVERGENCIA_CONTENT_TYPE.get(ct) if ct else None
    if aceitos and tipo_real not in aceitos:
        mensagens.append(f"content-type '{ct}' indica {aceitos[0]}, mas o conteúdo é {tipo_real}")
    return mensagens


def _tipo_zip(f, caminho: Path) -> str:
    f.seek(0, os.SEEK_END)
    tamanho = f.tell()
    f.seek(max(0, tamanho - EOCD_BUSCA_BYTES))
    cauda = f.read(EOCD_BUSCA_BYTES)
    pos = cauda.rfind(_EOCD)
    if pos < 0 or len(cauda) - pos < _EOCD_TAMANHO_MIN:
        return "zip"
    entradas = struct.unpack_from("<H", cauda, pos + 10)[0]
    diretorio_bytes = struct.unpack_from("<I", cauda, pos + 12)[0]
    if entradas == 0xFFFF or entradas > ZIP_MAX_ENTRADAS_DETECCAO or diretorio_bytes > ZIP_MAX_DIRETORIO_BYTES:
        return "zip"
    try:
        with zipfile.ZipFile(caminho) as zf:
            nomes = zf.namelist()
            conjunto = set(nomes)
            if "[Content_Types].xml" in conjunto:
                if any(n.startswith("word/") for n in nomes):
                    return "docx"
                if any(n.startswith("xl/") for n in nomes):
                    return "xlsx"
                if any(n.startswith("ppt/") for n in nomes):
                    return "pptx"
            if nomes and nomes[0] == "mimetype":
                with zf.open("mimetype") as m:
                    declarado = m.read(MIMETYPE_MAX_BYTES).strip()
                if declarado in _ODF_MIMETYPES:
                    return _ODF_MIMETYPES[declarado]
    except _ERROS_ZIP:
        return "zip"
    return "zip"


def _tipo_ole2(nome: str, content_type: str | None) -> str:
    por_extensao = _OLE2_POR_EXTENSAO.get(Path(nome).suffix.lower())
    if por_extensao:
        return por_extensao
    if content_type and content_type in _OLE2_POR_CONTENT_TYPE:
        return _OLE2_POR_CONTENT_TYPE[content_type]
    return "ole2"


def _decodificar(ini: bytes) -> tuple[str, bool]:
    if ini[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return ini.decode("utf-16", errors="replace"), True
    dados = ini[3:] if ini.startswith(b"\xef\xbb\xbf") else ini
    try:
        return codecs.getincrementaldecoder("utf-8")().decode(dados, final=False), False
    except UnicodeDecodeError:
        return dados.decode("cp1252", errors="replace"), False


def _proporcao_imprimivel(texto: str) -> float:
    if not texto:
        return 1.0
    imprimiveis = 0
    for c in texto:
        if c == "�":
            continue
        if c in "\n\r\t\f" or c.isprintable() or unicodedata.category(c) == "Zs":
            imprimiveis += 1
    return imprimiveis / len(texto)


def _parece_eml(texto: str, cortado: bool = False) -> bool:
    linhas = texto.splitlines()
    if cortado and linhas and not texto.endswith(("\n", "\r")):
        ultima = linhas[-1]
        if re.fullmatch(r"[A-Za-z0-9-]{0,64}", ultima):
            linhas.pop()
    i = 0
    while i < len(linhas) and not linhas[i].strip():
        i += 1
    if i < len(linhas) and linhas[i].startswith("From "):
        i += 1
    nomes: set[str] = set()
    for linha in linhas[i:]:
        if not linha.strip():
            break
        if linha[:1] in (" ", "\t"):
            continue
        m = _LINHA_CABECALHO.match(linha)
        if not m:
            return False
        nomes.add(m.group(0)[:-1].lower())
    return len(nomes & _CABECALHOS_EML) >= 2


def _content_type_limpo(content_type: str | None) -> str | None:
    if not content_type:
        return None
    return content_type.split(";")[0].strip().lower() or None
