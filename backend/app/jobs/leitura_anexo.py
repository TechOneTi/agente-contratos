from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db import sessao
from app.leitura.despachante import LEITURA_VERSAO, ler_documento
from app.leitura.modelo import DocumentoLido, resumo_leitura
from app.leitura.pdf import ConfigLeituraPdf
from app.models import Anexo, PaginaAnexo, agora_utc
from app.pdf_text import ResultadoTexto, resultado_de_leitura
from app.texto import plural

TAMANHO_BLOCO_HASH = 1024 * 1024
TAMANHO_SUBDOCUMENTO = 500
ROTULO_ORIGEM = {
    "nativo": "texto nativo", "ocr": "OCR", "misto": "misto", "email": "e-mail",
    "office": "Office", "texto": "texto",
}
COLUNAS_DE_RESUMO = (
    "tipo_real", "leitura_origem", "leitura_motivo", "paginas_ocr", "paginas_baixa_confianca",
    "confianca_ocr_media", "duplicado_de",
)
COLUNAS_DE_LEITURA = ("texto_extraido", "paginas", "texto_status", "hash_sha256", "leitura_versao") + COLUNAS_DE_RESUMO
COLUNAS_COPIADAS = (
    "texto_extraido", "paginas", "texto_status", "tipo_real", "leitura_origem", "leitura_motivo",
    "paginas_ocr", "paginas_baixa_confianca", "confianca_ocr_media",
)


@dataclass
class LeituraAnexo:
    doc: DocumentoLido | None
    resultado: ResultadoTexto
    duplicado_de: int | None


def calcular_hash(caminho: str | Path) -> str:
    sha = hashlib.sha256()
    with open(caminho, "rb") as arquivo:
        for bloco in iter(lambda: arquivo.read(TAMANHO_BLOCO_HASH), b""):
            sha.update(bloco)
    return sha.hexdigest()


def apagar_paginas(s: Session, doc_id: int) -> None:
    s.execute(delete(PaginaAnexo).where(PaginaAnexo.attached_document_id == doc_id))


def limpar_leitura(s: Session, anexo: Anexo) -> None:
    apagar_paginas(s, anexo.attached_document_id)
    for campo in COLUNAS_DE_LEITURA:
        setattr(anexo, campo, None)


def ler_anexo(
    doc_id: int,
    config: ConfigLeituraPdf,
    gravar: bool = True,
    ler: Callable[..., DocumentoLido] | None = None,
) -> LeituraAnexo:
    leitor = ler or ler_documento
    with sessao() as s:
        anexo = s.get(Anexo, doc_id)
        if anexo is None:
            raise ValueError(f"anexo {doc_id} não está no banco")
        caminho, nome, content_type = anexo.local_path, anexo.file_name, anexo.content_type
        hash_guardado = anexo.hash_sha256

    if not caminho or not Path(caminho).is_file():
        return _sem_arquivo(doc_id, "arquivo local não encontrado", gravar)
    try:
        hash_sha256 = hash_guardado or calcular_hash(caminho)
    except OSError as erro:
        return _sem_arquivo(doc_id, f"arquivo_inacessivel ({type(erro).__name__})", gravar)

    original = _original_identico(doc_id, hash_sha256)
    if original is not None:
        colunas, paginas = _copia_do_original(original)
        if gravar:
            _gravar(doc_id, paginas, colunas, hash_sha256)
        resultado = ResultadoTexto(
            colunas["texto_extraido"] or "", colunas["paginas"], colunas["texto_status"],
            erro=colunas["leitura_motivo"] if colunas["texto_status"] == "erro" else None,
        )
        return LeituraAnexo(None, resultado, colunas["duplicado_de"])

    doc = leitor(caminho, nome, content_type, config)
    resultado = resultado_de_leitura(doc)
    resumo = resumo_leitura(doc)
    colunas = {
        "texto_extraido": resultado.texto,
        "paginas": resultado.paginas,
        "texto_status": resultado.status,
        "tipo_real": doc.tipo_real,
        "leitura_origem": resumo.leitura_origem,
        "leitura_motivo": doc.motivo,
        "leitura_versao": LEITURA_VERSAO,
        "paginas_ocr": resumo.paginas_ocr,
        "paginas_baixa_confianca": resumo.paginas_baixa_confianca,
        "confianca_ocr_media": resumo.confianca_ocr_media,
        "duplicado_de": None,
    }
    if gravar:
        _gravar(doc_id, _paginas_do_documento(doc), colunas, hash_sha256)
    return LeituraAnexo(doc, resultado, None)


def _sem_arquivo(doc_id: int, motivo: str, gravar: bool) -> LeituraAnexo:
    resultado = ResultadoTexto("", None, "erro", motivo)
    if gravar:
        with sessao() as s:
            anexo = s.get(Anexo, doc_id)
            antes = anexo.texto_status
            limpar_leitura(s, anexo)
            anexo.texto_status = "erro"
            anexo.leitura_motivo = motivo
            if antes != "erro":
                anexo.alterado_em = agora_utc()
    return LeituraAnexo(None, resultado, None)


def _original_identico(doc_id: int, hash_sha256: str) -> dict | None:
    with sessao() as s:
        original = s.scalars(
            select(Anexo).where(
                Anexo.hash_sha256 == hash_sha256,
                Anexo.leitura_versao == LEITURA_VERSAO,
                Anexo.texto_status.is_not(None),
                Anexo.attached_document_id != doc_id,
            ).order_by(Anexo.attached_document_id)
        ).first()
        if original is None:
            return None
        return {
            "id": original.attached_document_id,
            "duplicado_de": original.duplicado_de,
            "colunas": {campo: getattr(original, campo) for campo in COLUNAS_COPIADAS},
            "paginas": [_pagina_como_dict(p) for p in original.paginas_lidas],
        }


def _pagina_como_dict(pagina: PaginaAnexo) -> dict:
    return {
        "numero": pagina.numero, "origem": pagina.origem, "subdocumento": pagina.subdocumento,
        "texto": pagina.texto, "confianca_ocr": pagina.confianca_ocr, "caracteres": pagina.caracteres,
        "alertas": pagina.alertas,
    }


def _copia_do_original(original: dict) -> tuple[dict, list[dict]]:
    colunas = {campo: original["colunas"][campo] for campo in COLUNAS_COPIADAS}
    colunas["leitura_versao"] = LEITURA_VERSAO
    colunas["duplicado_de"] = original["duplicado_de"] or original["id"]
    return colunas, original["paginas"]


def _paginas_do_documento(doc: DocumentoLido) -> list[dict]:
    return [
        {
            "numero": p.numero,
            "origem": p.origem,
            "subdocumento": p.subdocumento[:TAMANHO_SUBDOCUMENTO] if p.subdocumento else None,
            "texto": p.texto,
            "confianca_ocr": p.confianca_ocr,
            "caracteres": len(p.texto),
            "alertas": json.dumps(p.alertas, ensure_ascii=False),
        }
        for p in doc.paginas
    ]


def _gravar(doc_id: int, paginas: list[dict], colunas: dict, hash_sha256: str) -> None:
    with sessao() as s:
        anexo = s.get(Anexo, doc_id)
        antes = anexo.texto_status
        apagar_paginas(s, doc_id)
        s.add_all(PaginaAnexo(attached_document_id=doc_id, **pagina) for pagina in paginas)
        for campo, valor in colunas.items():
            setattr(anexo, campo, valor)
        anexo.hash_sha256 = hash_sha256
        if antes != colunas["texto_status"]:
            anexo.alterado_em = agora_utc()


def mensagem_de_status(resultado: ResultadoTexto, content_type: str | None) -> str | None:
    paginas = plural(resultado.paginas or 0, "página")
    mensagens = {
        "vazio_precisa_ocr": f"pouco texto ({paginas}) - provável escaneado, precisa OCR",
        "ilegivel_precisa_ocr": f"texto ilegível ({paginas}: caracteres sem mapeamento) - precisa OCR",
        "imagem_precisa_ocr": f"anexo é imagem ({content_type or 'tipo desconhecido'}) - não lido, precisa OCR",
        "nao_suportado": f"tipo de arquivo não suportado para leitura ({content_type or 'desconhecido'}) - não lido",
    }
    return mensagens.get(resultado.status)


def registrar_leitura(registrar, rotulo: str, leitura: LeituraAnexo, content_type: str | None = None) -> bool:
    resultado = leitura.resultado
    if leitura.duplicado_de is not None and resultado.status != "erro":
        registrar(f"  {rotulo}: leitura reaproveitada do anexo {leitura.duplicado_de} (mesmo arquivo)")
        return True
    if leitura.doc is not None and resultado.status in ("ok", "parcial"):
        resumo = resumo_leitura(leitura.doc)
        base = f"{ROTULO_ORIGEM.get(resumo.leitura_origem, 'desconhecida')}, {plural(resultado.paginas or 0, 'página')}"
        if resultado.status == "parcial":
            registrar(f"  {rotulo}: leitura parcial ({base}): {leitura.doc.motivo} - entra na revisão")
            return True
        if resumo.confianca_ocr_media is not None:
            base += f", confiança {round(resumo.confianca_ocr_media)}%"
        registrar(f"  {rotulo}: lido ({base})")
        return True
    mensagem = mensagem_de_status(resultado, content_type)
    if mensagem is None:
        registrar(f"  {rotulo}: erro na extração - {resultado.erro}")
        return False
    registrar(f"  {rotulo}: {mensagem}")
    return True
