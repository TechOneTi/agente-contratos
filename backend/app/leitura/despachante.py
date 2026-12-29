from __future__ import annotations

from pathlib import Path

from app.leitura.conversor import TIPOS_LEGADOS
from app.leitura.local import LEITORES_LOCAIS
from app.leitura.modelo import DocumentoLido
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import ler_isolado
from app.leitura.tipo import detectar_tipo, divergencias_tipo

LEITURA_VERSAO = 2

MOTIVO_ARQUIVO_VAZIO = "arquivo_vazio"


def ler_documento(
    caminho: str | Path, nome: str | None, content_type: str | None, config: ConfigLeituraPdf
) -> DocumentoLido:
    caminho = Path(caminho)
    try:
        tipo = detectar_tipo(caminho, nome, content_type)
    except OSError as erro:
        return DocumentoLido(
            tipo_real="desconhecido", status="nao_lido",
            motivo=f"arquivo_inacessivel ({type(erro).__name__})",
        )
    doc = _ler_pelo_tipo(caminho, config, tipo)
    divergencias = divergencias_tipo(tipo, nome, content_type)
    if divergencias:
        doc = doc.model_copy(update={"metadados": {**doc.metadados, "divergencias": divergencias}})
    return doc


def _ler_pelo_tipo(caminho: Path, config: ConfigLeituraPdf, tipo: str) -> DocumentoLido:
    if tipo == "vazio":
        return DocumentoLido(tipo_real="vazio", status="nao_lido", motivo=MOTIVO_ARQUIVO_VAZIO)
    if tipo in LEITORES_LOCAIS or tipo in TIPOS_LEGADOS:
        return ler_isolado(caminho, config, tipo)
    return DocumentoLido(tipo_real=tipo, status="nao_lido", motivo=f"formato_nao_suportado ({tipo})")
