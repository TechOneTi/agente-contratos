from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from app.leitura.arquivo_zip import ler_zip
from app.leitura.conversor import TIPOS_LEGADOS
from app.leitura.email import ler_email
from app.leitura.imagem import ler_imagem
from app.leitura.modelo import DocumentoLido
from app.leitura.office import ler_office
from app.leitura.pdf import ConfigLeituraPdf, ler_pdf
from app.leitura.texto import ler_texto
from app.leitura.tipo import detectar_tipo

LEITORES_LOCAIS: dict[str, Callable[[Path, ConfigLeituraPdf], DocumentoLido]] = {
    "pdf": ler_pdf,
    "png": ler_imagem,
    "jpeg": ler_imagem,
    "gif": ler_imagem,
    "tiff": ler_imagem,
    "bmp": ler_imagem,
    "webp": ler_imagem,
    "heic": ler_imagem,
    "eml": ler_email,
    "msg": ler_email,
    "docx": ler_office,
    "xlsx": ler_office,
    "pptx": ler_office,
    "texto": ler_texto,
    "html": ler_texto,
    "rtf": ler_texto,
    "zip": ler_zip,
}


def ler_local(
    caminho: str | Path,
    config: ConfigLeituraPdf,
    nome: str | None = None,
    content_type: str | None = None,
) -> DocumentoLido:
    caminho = Path(caminho)
    try:
        tipo = detectar_tipo(caminho, nome, content_type)
    except OSError as erro:
        return DocumentoLido(tipo_real="desconhecido", status="nao_lido",
                             motivo=f"erro_ao_abrir ({type(erro).__name__})")
    if tipo == "vazio":
        return DocumentoLido(tipo_real="vazio", status="nao_lido", motivo="arquivo_vazio")
    if tipo in TIPOS_LEGADOS:
        return DocumentoLido(
            tipo_real=tipo, status="nao_lido",
            motivo=f"formato_nao_suportado ({tipo}; conversão só no anexo principal)",
        )
    leitor = LEITORES_LOCAIS.get(tipo)
    if leitor is None:
        return DocumentoLido(tipo_real=tipo, status="nao_lido", motivo=f"formato_nao_suportado ({tipo})")
    return leitor(caminho, config)
