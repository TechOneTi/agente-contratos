from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.ai.consolidacao import MOTIVO_PENDENCIA
from app.config import get_settings
from app.csv_seguro import celula_segura
from app.db import get_session
from app.models import Analise, Anexo, Contrato, PaginaAnexo, agora_utc
from app.pdf_text import STATUS_NAO_LIDOS
from app.tela import campos_para_tela, leitura_do_anexo
from app.texto import escapar_like, normalizar_busca, plural, so_digitos

router = APIRouter(prefix="/api", tags=["contratos"])

LIMITE_EXPORTACAO = 100_000


def hoje() -> date:
    return datetime.now(ZoneInfo(get_settings().fuso_horario)).date()


def _dinheiro(valor) -> str | None:
    return None if valor is None else str(valor)


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def contrato_para_dict(c: Contrato) -> dict:
    return {
        "agreement_header_id": c.agreement_header_id,
        "agreement_number": c.agreement_number,
        "procurement_bu": c.procurement_bu,
        "supplier": c.supplier,
        "supplier_cnpj": c.supplier_cnpj,
        "status": c.status,
        "status_code": c.status_code,
        "start_date": c.start_date,
        "end_date": c.end_date,
        "amount": _dinheiro(c.amount),
        "currency": c.currency,
        "released_amount": _dinheiro(c.released_amount),
        "description": c.description,
        "revision_number": c.revision_number,
        "buyer": c.buyer,
        "has_attachments": c.has_attachments,
        "oracle_last_update": c.oracle_last_update,
        "synced_at": _iso(c.synced_at),
    }


def _json_ou_none(texto: str | None):
    if not texto:
        return None
    try:
        return json.loads(texto)
    except ValueError:
        return None


def _json_lista(texto: str | None) -> list:
    valor = _json_ou_none(texto)
    return valor if isinstance(valor, list) else []


def analise_para_dict(a: Analise | None, completa: bool = False) -> dict | None:
    if a is None:
        return None
    d = {
        "analisado": a.analisado_em is not None,
        "indice_reajuste": a.indice_reajuste,
        "periodicidade_reajuste": a.periodicidade_reajuste,
        "tem_clausula_confidencialidade": a.tem_clausula_confidencialidade,
        "menciona_lgpd": a.menciona_lgpd,
        "data_fim_vigencia_pdf": a.data_fim_vigencia_pdf,
        "divergencia_vigencia": a.divergencia_vigencia,
        "confianca": a.confianca,
        "precisa_revisao": a.precisa_revisao,
        "revisado_por_humano": a.revisado_por_humano,
        "modelo_usado": a.modelo_usado,
        "analisado_em": _iso(a.analisado_em),
        "ultimo_erro": a.ultimo_erro,
        "ultimo_erro_em": _iso(a.ultimo_erro_em),
        "motivo_sem_analise": a.motivo_sem_analise,
        "status_indice": a.status_indice,
        "status_confidencialidade": a.status_confidencialidade,
        "status_lgpd": a.status_lgpd,
        "status_vigencia": a.status_vigencia,
        "vigencia_tipo": a.vigencia_tipo,
        "vigencia_calculada": a.vigencia_calculada,
        "cobertura": a.cobertura,
        "motivos_cobertura": _json_ou_none(a.motivos_cobertura),
        "contrato_principal_presente": a.contrato_principal_presente,
        "pendencia_documentacao": a.pendencia_documentacao,
        "motivos_revisao": _json_ou_none(a.motivos_revisao),
    }
    if completa:
        try:
            avisos = json.loads(a.avisos) if a.avisos else []
        except ValueError:
            avisos = []
        d.update(
            trecho_reajuste=a.trecho_reajuste,
            trecho_confidencialidade=a.trecho_confidencialidade,
            trecho_lgpd=a.trecho_lgpd,
            resumo=a.resumo,
            observacao_revisao=a.observacao_revisao,
            revisado_em=_iso(a.revisado_em),
            avisos=avisos,
            raw_json=a.raw_json,
            resultado_v2=_json_ou_none(a.resultado_v2),
        )
    return d


def anexo_para_dict(a: Anexo, com_texto: bool, leitura: dict | None = None) -> dict:
    d = {
        "attached_document_id": a.attached_document_id,
        "file_name": a.file_name,
        "datatype_code": a.datatype_code,
        "content_type": a.content_type,
        "file_length": a.file_length,
        "category": a.category,
        "categoria": a.categoria,
        "versao_contrato": a.versao_contrato,
        "oracle_creation_date": a.oracle_creation_date,
        "download_status": a.download_status,
        "download_error": a.download_error,
        "paginas": a.paginas,
        "texto_status": a.texto_status,
        "tem_arquivo": bool(a.local_path) and a.download_status == "baixado",
        "leitura": leitura,
    }
    if com_texto:
        d["texto_extraido"] = a.texto_extraido
    return d


StatusCampo = Literal["confirmado", "ausente", "indeterminado", "conflito"]


@dataclass
class Filtros:
    q: str | None = Query(None, max_length=200)
    bu: str | None = Query(None, max_length=240)
    status: str | None = Query(None, max_length=80)
    indice: Literal["IPCA", "IGP-M", "INPC", "INCC", "outro", "nao_encontrado"] | None = None
    confidencialidade: Literal["sim", "nao_encontrado"] | None = None
    lgpd: Literal["sim", "nao"] | None = None
    vence_em_dias: int | None = Query(None, ge=0, le=36_500)
    vence_mes: str | None = Query(None, pattern=r"^\d{4}-\d{2}$")
    precisa_revisao: bool | None = None
    divergencia: bool | None = None
    analisado: bool | None = None
    com_anexo: bool | None = None
    revisado: bool | None = None
    pendencia_documentacao: bool | None = None
    status_indice: StatusCampo | None = None
    status_confidencialidade: StatusCampo | None = None
    status_lgpd: StatusCampo | None = None
    status_vigencia: StatusCampo | None = None
    conflito: bool | None = None


_COLUNAS_STATUS_ANALISE = (Analise.status_indice, Analise.status_confidencialidade, Analise.status_lgpd,
                           Analise.status_vigencia)


def _aplicar_filtros(consulta, f: Filtros):
    if f.q and f.q.strip():
        termo = f"%{escapar_like(normalizar_busca(f.q.strip()))}%"
        condicoes = [
            func.normalizar(col).like(termo, escape="\\")
            for col in (Contrato.agreement_number, Contrato.supplier, Contrato.description, Contrato.supplier_cnpj)
        ]
        digitos = so_digitos(f.q)
        if len(digitos) >= 3 and digitos != f.q.strip():
            condicoes.append(func.so_digitos(Contrato.supplier_cnpj).like(f"%{digitos}%"))
        consulta = consulta.where(or_(*condicoes))
    if f.bu:
        consulta = consulta.where(Contrato.procurement_bu == f.bu)
    if f.status:
        consulta = consulta.where(or_(Contrato.status_code == f.status, Contrato.status == f.status))
    analisado = Analise.analisado_em.is_not(None)
    if f.indice:
        consulta = consulta.where(analisado, Analise.indice_reajuste == f.indice)
    if f.confidencialidade:
        consulta = consulta.where(analisado, Analise.tem_clausula_confidencialidade == f.confidencialidade)
    if f.lgpd:
        consulta = consulta.where(analisado, Analise.menciona_lgpd.is_(f.lgpd == "sim"))
    if f.vence_em_dias is not None:
        inicio = hoje()
        fim = inicio + timedelta(days=f.vence_em_dias)
        data = func.substr(Contrato.end_date, 1, 10)
        consulta = consulta.where(data >= inicio.isoformat(), data <= fim.isoformat())
    if f.vence_mes:
        consulta = consulta.where(func.substr(Contrato.end_date, 1, 7) == f.vence_mes)
    if f.precisa_revisao is not None:
        pendente = and_(Analise.precisa_revisao.is_(True), Analise.revisado_por_humano.is_not(True))
        consulta = consulta.where(pendente if f.precisa_revisao else ~pendente)
    if f.pendencia_documentacao is not None:
        pendente = and_(Analise.pendencia_documentacao.is_(True), Analise.revisado_por_humano.is_not(True))
        consulta = consulta.where(pendente if f.pendencia_documentacao else ~pendente)
    for campo, coluna in (
        ("status_indice", Analise.status_indice),
        ("status_confidencialidade", Analise.status_confidencialidade),
        ("status_lgpd", Analise.status_lgpd),
        ("status_vigencia", Analise.status_vigencia),
    ):
        valor = getattr(f, campo)
        if valor is not None:
            consulta = consulta.where(analisado, coluna == valor)
    if f.conflito is not None:
        algum = or_(*(func.coalesce(coluna == "conflito", False) for coluna in _COLUNAS_STATUS_ANALISE))
        consulta = consulta.where(analisado, algum if f.conflito else ~algum)
    if f.divergencia is not None:
        consulta = consulta.where(analisado, Analise.divergencia_vigencia.is_(f.divergencia))
    if f.analisado is not None:
        consulta = consulta.where(analisado if f.analisado else or_(Analise.id.is_(None), Analise.analisado_em.is_(None)))
    if f.com_anexo is not None:
        consulta = consulta.where(Contrato.has_attachments.is_(f.com_anexo))
    if f.revisado is not None:
        consulta = consulta.where(Analise.revisado_por_humano.is_(True) if f.revisado else Analise.revisado_por_humano.is_not(True))
    return consulta


def _consulta_base():
    return select(Contrato, Analise).outerjoin(Analise, Analise.agreement_header_id == Contrato.agreement_header_id)


def _ordenar(consulta, ordem: str):
    if ordem == "fim_vigencia":
        return consulta.order_by(Contrato.end_date.is_(None), Contrato.end_date, Contrato.agreement_header_id)
    return consulta.order_by(Contrato.agreement_header_id)


@router.get("/contratos")
def listar_contratos(
    f: Filtros = Depends(),
    limite: int = Query(500, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    ordem: Literal["numero", "fim_vigencia"] = "numero",
    db: Session = Depends(get_session),
):
    filtrada = _aplicar_filtros(_consulta_base(), f)
    total = db.scalar(select(func.count()).select_from(filtrada.subquery()))
    linhas = db.execute(_ordenar(filtrada, ordem).limit(limite).offset(offset)).all()
    ids = [c.agreement_header_id for c, _ in linhas]
    resumo: dict[int, dict] = {i: {"anexos": 0, "baixados": 0, "precisa_ocr": 0} for i in ids}
    if ids:
        for a in db.scalars(select(Anexo).where(Anexo.agreement_header_id.in_(ids))):
            r = resumo[a.agreement_header_id]
            r["anexos"] += 1
            r["baixados"] += a.download_status == "baixado"
            r["precisa_ocr"] += a.texto_status in STATUS_NAO_LIDOS
    return {
        "total": total,
        "itens": [
            {**contrato_para_dict(c), **resumo[c.agreement_header_id], "analise": analise_para_dict(a)}
            for c, a in linhas
        ],
    }


@router.get("/contratos/opcoes-filtro")
def opcoes_filtro(db: Session = Depends(get_session)):
    status = db.scalars(select(Contrato.status_code).distinct().where(Contrato.status_code.is_not(None))).all()
    bus = db.scalars(select(Contrato.procurement_bu).distinct().where(Contrato.procurement_bu.is_not(None))).all()
    return {"status": sorted(status), "procurement_bu": sorted(bus)}


ROTULOS_INDICE = {"nao_encontrado": "não encontrado"}
ROTULOS_CONFIANCA = {"alta": "alta", "media": "média", "baixa": "baixa"}


def _data_iso(valor: str | None):
    if not valor:
        return None
    try:
        return date.fromisoformat(valor[:10])
    except ValueError:
        return valor


def _data_br(valor: str | None) -> str:
    d = _data_iso(valor)
    return d.strftime("%d/%m/%Y") if isinstance(d, date) else (valor or "")


def _colunas_v2(a: Analise | None, ok: bool) -> list:
    if a is None:
        return [""] * 9
    motivos = _json_lista(a.motivos_revisao)
    return [
        (a.status_indice or "") if ok else "",
        (a.status_confidencialidade or "") if ok else "",
        (a.status_lgpd or "") if ok else "",
        (a.status_vigencia or "") if ok else "",
        (a.vigencia_tipo or "") if ok else "",
        ("" if a.vigencia_calculada is None else "sim" if a.vigencia_calculada else "não") if ok else "",
        (a.cobertura or "") if ok else "",
        "" if a.pendencia_documentacao is None else "sim" if a.pendencia_documentacao else "não",
        " | ".join(str(m) for m in motivos),
    ]


def _linha_exportacao(c: Contrato, a: Analise | None) -> list:
    ok = a is not None and a.analisado_em is not None
    revisao = ""
    if a is not None and a.revisado_por_humano:
        revisao = "revisado"
    elif ok:
        revisao = "precisa revisão" if a.precisa_revisao else "ok"
    elif a is not None and a.motivo_sem_analise:
        revisao = f"precisa revisão ({a.motivo_sem_analise})"
    return [
        c.agreement_number, c.supplier, c.supplier_cnpj, c.procurement_bu, c.status, c.start_date, c.end_date,
        c.amount, c.currency,
        ROTULOS_INDICE.get(a.indice_reajuste, a.indice_reajuste) if ok else "",
        a.periodicidade_reajuste or "" if ok else "",
        ("sim" if a.tem_clausula_confidencialidade == "sim" else "não encontrado") if ok else "",
        ("sim" if a.menciona_lgpd else "não") if ok else "",
        a.data_fim_vigencia_pdf or "" if ok else "",
        ("sim" if a.divergencia_vigencia else "não") if ok else "",
        ROTULOS_CONFIANCA.get(a.confianca, a.confianca or "") if ok else "",
        revisao,
        a.observacao_revisao or "" if a else "",
        a.trecho_reajuste or "" if ok else "",
        a.trecho_confidencialidade or "" if ok else "",
        a.trecho_lgpd or "" if ok else "",
        a.resumo or "" if ok else "",
        a.modelo_usado or "" if ok else "",
        *_colunas_v2(a, ok),
        c.agreement_header_id,
    ]


CABECALHO_EXPORTACAO = [
    "Nº", "Fornecedor", "CNPJ/Site", "BU", "Status", "Início", "Fim vigência (ERP)", "Valor", "Moeda",
    "Índice reajuste", "Periodicidade", "Confidencialidade", "LGPD", "Fim vigência (PDF)", "Divergência vigência",
    "Confiança", "Revisão", "Observação revisão", "Trecho reajuste", "Trecho confidencialidade", "Trecho LGPD",
    "Resumo", "Modelo",
    "status_indice", "status_confidencialidade", "status_lgpd", "status_vigencia", "vigencia_tipo",
    "vigencia_calculada", "cobertura", "pendencia_documentacao", "motivos_revisao",
    "AgreementHeaderId",
]


@router.get("/contratos/exportar")
def exportar(
    f: Filtros = Depends(),
    formato: Literal["csv", "xlsx"] = "csv",
    ordem: Literal["numero", "fim_vigencia"] = "numero",
    db: Session = Depends(get_session),
):
    linhas = db.execute(_ordenar(_aplicar_filtros(_consulta_base(), f), ordem).limit(LIMITE_EXPORTACAO)).all()
    nome = f"contratos-{hoje().isoformat()}"
    if formato == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(CABECALHO_EXPORTACAO)
        for c, a in linhas:
            valores = _linha_exportacao(c, a)
            for i in (5, 6, 13):
                valores[i] = _data_br(valores[i])
            valores[7] = "" if c.amount is None else f"{c.amount:.2f}".replace(".", ",")
            w.writerow([celula_segura(v) for v in valores])
        return Response(
            "﻿" + buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{nome}.csv"'},
        )

    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Contratos"
    ws.append(CABECALHO_EXPORTACAO)
    for celula in ws[1]:
        celula.font = Font(bold=True)
    for c, a in linhas:
        valores = _linha_exportacao(c, a)
        for i in (5, 6, 13):
            valores[i] = _data_iso(valores[i])
        ws.append([v if i == 7 or isinstance(v, date) else celula_segura(v) for i, v in enumerate(valores)])
    for coluna in ws.iter_cols(min_row=2, min_col=8, max_col=8):
        for celula in coluna:
            celula.number_format = "#,##0.00"
    for col in (6, 7, 14):
        for coluna in ws.iter_cols(min_row=2, min_col=col, max_col=col):
            for celula in coluna:
                if isinstance(celula.value, (date, datetime)):
                    celula.number_format = "DD/MM/YYYY"
    ws.freeze_panes = "A2"
    saida = io.BytesIO()
    wb.save(saida)
    return Response(
        saida.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{nome}.xlsx"'},
    )


def _revisao_sem_pendencia(a: Analise) -> list[str] | None:
    motivos = _json_ou_none(a.motivos_revisao)
    if not isinstance(motivos, list):
        return None
    cobertura = set(_json_lista(a.motivos_cobertura))
    return [m for m in motivos if m != MOTIVO_PENDENCIA and m not in cobertura]


def _alertas(c: Contrato, anexos: list[Anexo], a: Analise | None) -> list[dict]:
    alertas = []
    nao_lidos = sum(1 for x in anexos if x.texto_status in STATUS_NAO_LIDOS)
    if nao_lidos:
        alertas.append({"tipo": "escaneado", "nivel": "alerta",
                        "mensagem": f"{plural(nao_lidos, 'anexo não pôde', 'anexos não puderam')} ser lido{'' if nao_lidos == 1 else 's'} (escaneado, ilegível, imagem ou "
                                    "tipo não suportado): precisam de OCR ou conferência manual."})
    if a is not None and a.pendencia_documentacao and not a.revisado_por_humano:
        alertas.insert(0, {"tipo": "pendencia_documentacao", "nivel": "alerta",
                           "mensagem": "Pendência de documentação: falta documento ou leitura para responder.",
                           "motivos": _json_lista(a.motivos_cobertura)})
    if a is not None and a.analisado_em is not None:
        if a.divergencia_vigencia:
            alertas.append({"tipo": "divergencia_vigencia", "nivel": "alerta",
                            "mensagem": f"Fim de vigência no PDF ({_data_br(a.data_fim_vigencia_pdf)}) diferente "
                                        f"do ERP ({_data_br(c.end_date)})."})
        if a.confianca == "baixa":
            alertas.append({"tipo": "baixa_confianca", "nivel": "alerta",
                            "mensagem": "A IA indicou baixa confiança nesta análise: confira os trechos."})
        if a.precisa_revisao and not a.revisado_por_humano:
            motivos = _revisao_sem_pendencia(a)
            if motivos is None or motivos:
                alertas.append({"tipo": "precisa_revisao", "nivel": "info",
                                "mensagem": "Análise precisa de revisão humana.", "motivos": motivos or []})
    if a is not None and a.analisado_em is None and a.motivo_sem_analise and not a.revisado_por_humano:
        alertas.append({"tipo": "sem_analise", "nivel": "info",
                        "mensagem": f"{a.motivo_sem_analise}. Precisa de revisão humana."})
    if a is not None and a.ultimo_erro:
        alertas.append({"tipo": "erro_analise", "nivel": "erro", "mensagem": f"Última tentativa de análise falhou: {a.ultimo_erro}"})
    return alertas


@router.get("/contratos/{agreement_id}")
def detalhe_contrato(agreement_id: int, db: Session = Depends(get_session)):
    c = db.get(Contrato, agreement_id)
    if c is None:
        raise HTTPException(404, "Contrato não encontrado.")
    anexos = db.scalars(
        select(Anexo).where(Anexo.agreement_header_id == agreement_id).order_by(Anexo.attached_document_id)
    ).all()
    a = db.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).first()
    ids = [x.attached_document_id for x in anexos]
    paginas = db.execute(
        select(PaginaAnexo.attached_document_id, PaginaAnexo.numero, PaginaAnexo.origem, PaginaAnexo.confianca_ocr)
        .where(PaginaAnexo.attached_document_id.in_(ids))
    ).all() if ids else []
    por_anexo: dict[int, list] = {}
    for p in paginas:
        por_anexo.setdefault(p.attached_document_id, []).append(p)
    minimo = get_settings().ocr_confianca_minima
    return {
        **contrato_para_dict(c),
        "anexos": [
            anexo_para_dict(x, com_texto=True, leitura=leitura_do_anexo(por_anexo.get(x.attached_document_id, []), minimo))
            for x in anexos
        ],
        "analise": analise_para_dict(a, completa=True),
        "alertas": _alertas(c, anexos, a),
        "campos": campos_para_tela(a, anexos, paginas),
    }


class Revisao(BaseModel):
    revisado: bool = True
    observacao: str | None = Field(default=None, max_length=2000)


@router.post("/contratos/{agreement_id}/revisao")
def marcar_revisao(agreement_id: int, corpo: Revisao, db: Session = Depends(get_session)):
    a = db.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).first()
    if a is None or (a.analisado_em is None and not a.motivo_sem_analise):
        raise HTTPException(409, "Este contrato ainda não tem análise para revisar.")
    a.revisado_por_humano = corpo.revisado
    a.revisado_em = agora_utc() if corpo.revisado else None
    a.observacao_revisao = (corpo.observacao or "").strip() or None
    db.commit()
    return analise_para_dict(a, completa=True)


CABECALHOS_ARQUIVO = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cache-Control": "no-store",
}


def eh_pdf_de_verdade(caminho: Path, content_type: str | None) -> bool:
    if (content_type or "").split(";")[0].strip().lower() != "application/pdf":
        return False
    try:
        with open(caminho, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


@router.get("/anexos/{doc_id}/arquivo")
def arquivo_anexo(doc_id: int, db: Session = Depends(get_session)):
    a = db.get(Anexo, doc_id)
    if a is None or a.download_status != "baixado" or not a.local_path:
        raise HTTPException(404, "Arquivo não disponível.")
    pdf_dir = get_settings().pdf_dir_path.resolve()
    caminho = Path(a.local_path).resolve()
    if not caminho.is_relative_to(pdf_dir) or not caminho.is_file():
        raise HTTPException(404, "Arquivo não disponível.")
    if eh_pdf_de_verdade(caminho, a.content_type):
        return FileResponse(caminho, media_type="application/pdf", filename=caminho.name,
                            content_disposition_type="inline", headers=CABECALHOS_ARQUIVO)
    return FileResponse(caminho, media_type="application/octet-stream", filename=caminho.name,
                        content_disposition_type="attachment", headers=CABECALHOS_ARQUIVO)


@router.get("/anexos/{doc_id}/paginas")
def paginas_anexo(doc_id: int, db: Session = Depends(get_session)):
    if db.get(Anexo, doc_id) is None:
        raise HTTPException(404, "Anexo não encontrado.")
    paginas = db.scalars(
        select(PaginaAnexo).where(PaginaAnexo.attached_document_id == doc_id).order_by(PaginaAnexo.numero)
    ).all()
    return [
        {
            "numero": p.numero,
            "origem": p.origem,
            "confianca_ocr": p.confianca_ocr,
            "caracteres": p.caracteres,
            "alertas": _json_lista(p.alertas),
            "texto": p.texto,
        }
        for p in paginas
    ]


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_session)):
    hj = hoje()
    em30 = (hj + timedelta(days=30)).isoformat()
    analisado = Analise.analisado_em.is_not(None)
    data_fim = func.substr(Contrato.end_date, 1, 10)

    def contar(*condicoes, com_analise: bool = False) -> int:
        consulta = select(func.count()).select_from(Contrato)
        if com_analise:
            consulta = consulta.join(Analise, Analise.agreement_header_id == Contrato.agreement_header_id)
        return db.scalar(consulta.where(*condicoes)) or 0

    cards = {
        "total": contar(),
        "com_anexo": contar(Contrato.has_attachments.is_(True)),
        "analisados": contar(analisado, com_analise=True),
        "vencem_30_dias": contar(data_fim >= hj.isoformat(), data_fim <= em30),
        "reajuste_ipca": contar(analisado, Analise.indice_reajuste == "IPCA", com_analise=True),
        "sem_confidencialidade": contar(analisado, Analise.tem_clausula_confidencialidade == "nao_encontrado", com_analise=True),
        "precisam_revisao": contar(Analise.precisa_revisao.is_(True),
                                   Analise.revisado_por_humano.is_not(True), com_analise=True),
        "pendencia_documentacao": contar(Analise.pendencia_documentacao.is_(True),
                                         Analise.revisado_por_humano.is_not(True), com_analise=True),
        "revisao_ia_duvida": contar(Analise.precisa_revisao.is_(True), Analise.revisado_por_humano.is_not(True),
                                    Analise.pendencia_documentacao.is_not(True), com_analise=True),
        "conflitos": contar(analisado, or_(*(coluna == "conflito" for coluna in _COLUNAS_STATUS_ANALISE)),
                            com_analise=True),
    }

    por_indice = dict(
        db.execute(
            select(Analise.indice_reajuste, func.count()).where(analisado).group_by(Analise.indice_reajuste)
        ).all()
    )
    ordem_indices = ["IPCA", "IGP-M", "INPC", "INCC", "outro", "nao_encontrado"]
    grafico_indices = [{"indice": i, "total": por_indice.get(i, 0)} for i in ordem_indices]

    meses = []
    ano, mes = hj.year, hj.month
    for _ in range(6):
        meses.append((ano, mes))
        mes += 1
        if mes > 12:
            ano, mes = ano + 1, 1
    fim_periodo = date(meses[-1][0] + (meses[-1][1] // 12), meses[-1][1] % 12 + 1, 1) - timedelta(days=1)
    contagem = dict(
        db.execute(
            select(func.substr(Contrato.end_date, 1, 7), func.count())
            .where(data_fim >= hj.isoformat(), data_fim <= fim_periodo.isoformat())
            .group_by(func.substr(Contrato.end_date, 1, 7))
        ).all()
    )
    grafico_meses = [{"mes": f"{a:04d}-{m:02d}", "total": contagem.get(f"{a:04d}-{m:02d}", 0)} for a, m in meses]

    vencem = db.execute(
        select(Contrato, Analise)
        .outerjoin(Analise, Analise.agreement_header_id == Contrato.agreement_header_id)
        .where(data_fim >= hj.isoformat(), data_fim <= em30)
        .order_by(Contrato.end_date)
        .limit(100)
    ).all()
    lista_vencem = [
        {
            "agreement_header_id": c.agreement_header_id,
            "agreement_number": c.agreement_number,
            "supplier": c.supplier,
            "procurement_bu": c.procurement_bu,
            "end_date": c.end_date,
            "dias_restantes": (date.fromisoformat(c.end_date[:10]) - hj).days,
            "amount": _dinheiro(c.amount),
            "currency": c.currency,
            "indice_reajuste": a.indice_reajuste if a and a.analisado_em else None,
        }
        for c, a in vencem
    ]
    return {
        "hoje": hj.isoformat(),
        "cards": cards,
        "por_indice": grafico_indices,
        "vencimentos_por_mes": grafico_meses,
        "vencem_30_dias": lista_vencem,
    }
