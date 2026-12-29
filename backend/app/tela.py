from __future__ import annotations

import json
import re
from collections.abc import Iterable

from app.ai.esquema import extrair_json

CAMPOS_TELA = (
    ("indice", "reajuste", "status_indice", "trecho_reajuste"),
    ("confidencialidade", "confidencialidade", "status_confidencialidade", "trecho_confidencialidade"),
    ("lgpd", "lgpd", "status_lgpd", "trecho_lgpd"),
    ("vigencia", "vigencia", "status_vigencia", None),
)
COLUNAS_STATUS = tuple(coluna for _, _, coluna, _ in CAMPOS_TELA)
PREFIXO_SEGUNDA_PASSADA = "segunda_passada."
_CAMINHO = re.compile(r"(reajuste|confidencialidade|lgpd|vigencia)\.(sem_reajuste|achados\[(\d+)\])")


def _dicionario(valor) -> dict:
    return valor if isinstance(valor, dict) else {}


def _textos(valor) -> list[str]:
    return [m for m in valor if isinstance(m, str)] if isinstance(valor, list) else []


def _resultado_v2(analise) -> dict | None:
    bruto = getattr(analise, "resultado_v2", None)
    if not bruto:
        return None
    try:
        valor = json.loads(bruto)
    except (TypeError, ValueError):
        return None
    return valor if isinstance(valor, dict) else None


def _resposta_da_ia(analise) -> dict | None:
    bruto = getattr(analise, "raw_json", None)
    if not bruto:
        return None
    try:
        return extrair_json(bruto)
    except ValueError:
        return None


def _trecho_da_resposta(resposta: dict | None, caminho: str) -> str | None:
    casa = _CAMINHO.fullmatch(caminho)
    if resposta is None or casa is None:
        return None
    secao = _dicionario(resposta.get(casa.group(1)))
    if casa.group(2) == "sem_reajuste":
        evidencia = secao.get("sem_reajuste")
    else:
        lista = secao.get("achados")
        indice = int(casa.group(3))
        evidencia = lista[indice] if isinstance(lista, list) and indice < len(lista) else None
    trecho = _dicionario(evidencia).get("trecho")
    return trecho if isinstance(trecho, str) else None


def _trecho(analise, resposta: dict | None, caminho, coluna_trecho: str | None) -> str | None:
    if not isinstance(caminho, str):
        return None
    if caminho.startswith(PREFIXO_SEGUNDA_PASSADA):
        return getattr(analise, coluna_trecho, None) if coluna_trecho else None
    return _trecho_da_resposta(resposta, caminho)


def campos_para_tela(analise, anexos: Iterable, paginas: Iterable) -> list[dict]:
    if analise is None or all(getattr(analise, coluna, None) is None for coluna in COLUNAS_STATUS):
        return []
    resultado = _resultado_v2(analise)
    if resultado is None:
        return []
    resposta = _resposta_da_ia(analise)
    nomes = {anexo.attached_document_id: anexo.file_name for anexo in anexos}
    paginas_por_chave = {(p.attached_document_id, p.numero): p for p in paginas}
    documentos = _dicionario(resultado.get("documentos"))

    saida = []
    for campo, nome_consolidado, coluna_status, coluna_trecho in CAMPOS_TELA:
        dados = _dicionario(resultado.get(nome_consolidado))
        documento = dados.get("documento")
        pagina = dados.get("pagina")
        caminho = dados.get("caminho")
        attached = documentos.get(documento) if isinstance(documento, str) else None
        lida = paginas_por_chave.get((attached, pagina)) if attached is not None and pagina is not None else None
        saida.append({
            "campo": campo,
            "status": getattr(analise, coluna_status, None),
            "valor": dados.get("valor"),
            "motivos": _textos(dados.get("motivos")),
            "documento": documento,
            "pagina": pagina,
            "attached_document_id": attached,
            "file_name": nomes.get(attached) if attached is not None else None,
            "trecho": _trecho(analise, resposta, caminho, coluna_trecho),
            "origem_pagina": lida.origem if lida is not None else None,
            "confianca_pagina": lida.confianca_ocr if lida is not None else None,
            "segunda_passada": isinstance(caminho, str) and caminho.startswith(PREFIXO_SEGUNDA_PASSADA),
        })
    return saida


def leitura_do_anexo(paginas: Iterable, confianca_minima: float) -> dict:
    lista = list(paginas)
    ocr = [p for p in lista if p.origem == "ocr"]
    confiancas = [p.confianca_ocr for p in ocr if p.confianca_ocr is not None]
    return {
        "paginas": len(lista),
        "paginas_ocr": len(ocr),
        "confianca_media_ocr": round(sum(confiancas) / len(confiancas), 1) if confiancas else None,
        "paginas_baixa_confianca": sum(1 for c in confiancas if c < confianca_minima),
    }
