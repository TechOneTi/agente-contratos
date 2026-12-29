from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi import Path as FastApiPath
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.csv_seguro import celula_segura
from app.db import get_session
from app.models import Analise, Conferencia, Contrato, agora_utc

router = APIRouter(prefix="/api/conferencia", tags=["conferencia"])

INDICES = ("IPCA", "IGP-M", "INPC", "INCC", "outro", "nao_encontrado")
PERGUNTAS = {
    "indice_reajuste": "Índice de reajuste",
    "tem_clausula_confidencialidade": "Cláusula de confidencialidade",
    "menciona_lgpd": "Menciona LGPD",
    "data_fim_vigencia_pdf": "Fim de vigência no PDF",
}
SEM_DATA = "nenhuma"


class RespostaCorreta(BaseModel):
    indice_reajuste: Literal["IPCA", "IGP-M", "INPC", "INCC", "outro", "nao_encontrado"] | None = None
    tem_clausula_confidencialidade: Literal["sim", "nao_encontrado"] | None = None
    menciona_lgpd: bool | None = None
    data_fim_vigencia_pdf: str | None = Field(default=None, max_length=20)
    observacao: str | None = Field(default=None, max_length=2000)

    @field_validator("data_fim_vigencia_pdf")
    @classmethod
    def _data(cls, v: str | None) -> str | None:
        return normalizar_data(v)


def normalizar_data(v: str | None) -> str | None:
    v = (v or "").strip()
    if not v:
        return None
    if v.lower() == SEM_DATA:
        return SEM_DATA
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", v)
    try:
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        return date.fromisoformat(v).isoformat()
    except ValueError:
        pass
    raise ValueError('data inválida: use DD/MM/AAAA, AAAA-MM-DD ou "nenhuma"')


def _resposta_ia(a: Analise, pergunta: str):
    v = getattr(a, pergunta)
    if pergunta == "data_fim_vigencia_pdf":
        return v or SEM_DATA
    return v


def _acertou(a: Analise, conf: Conferencia | None, pergunta: str) -> bool | None:
    if conf is None:
        return None
    correto = getattr(conf, pergunta)
    if correto is None:
        return None
    return _resposta_ia(a, pergunta) == correto


def _linhas(db: Session):
    return db.execute(
        select(Contrato, Analise, Conferencia)
        .join(Analise, Analise.agreement_header_id == Contrato.agreement_header_id)
        .outerjoin(Conferencia, Conferencia.agreement_header_id == Contrato.agreement_header_id)
        .where(Analise.analisado_em.is_not(None))
        .order_by(Contrato.agreement_header_id)
    ).all()


def calcular(db: Session) -> dict:
    itens, totais = [], {p: {"conferidos": 0, "acertos": 0} for p in PERGUNTAS}
    for c, a, conf in _linhas(db):
        item = {
            "agreement_header_id": c.agreement_header_id,
            "agreement_number": c.agreement_number,
            "supplier": c.supplier,
            "ia": {p: _resposta_ia(a, p) for p in PERGUNTAS},
            "correto": {p: getattr(conf, p) if conf else None for p in PERGUNTAS},
            "acertos": {},
            "observacao": conf.observacao if conf else None,
        }
        for p in PERGUNTAS:
            ok = _acertou(a, conf, p)
            item["acertos"][p] = ok
            if ok is not None:
                totais[p]["conferidos"] += 1
                totais[p]["acertos"] += int(ok)
        itens.append(item)
    resumo = [
        {
            "pergunta": p,
            "rotulo": PERGUNTAS[p],
            **t,
            "percentual": round(100 * t["acertos"] / t["conferidos"], 1) if t["conferidos"] else None,
        }
        for p, t in totais.items()
    ]
    return {"itens": itens, "resumo": resumo}


@router.get("")
def conferencia(db: Session = Depends(get_session)):
    return calcular(db)


MAX_ID = 2**63 - 1


def ids_conferiveis(db: Session) -> set[int]:
    return set(db.scalars(select(Analise.agreement_header_id).where(Analise.analisado_em.is_not(None))))


def _gravar(db: Session, agreement_id: int, r: RespostaCorreta) -> None:
    if db.get(Contrato, agreement_id) is None:
        raise HTTPException(404, f"Contrato {agreement_id} não encontrado.")
    if agreement_id not in ids_conferiveis(db):
        raise HTTPException(409, f"O contrato {agreement_id} não foi analisado pela IA e não está na conferência.")
    conf = db.get(Conferencia, agreement_id)
    if conf is None:
        conf = Conferencia(agreement_header_id=agreement_id)
        db.add(conf)
    for campo, valor in r.model_dump().items():
        setattr(conf, campo, valor.strip() if isinstance(valor, str) else valor)
    conf.atualizado_em = agora_utc()


@router.put("/{agreement_id}")
def salvar(agreement_id: Annotated[int, FastApiPath(ge=1, le=MAX_ID)], corpo: RespostaCorreta,
           db: Session = Depends(get_session)):
    _gravar(db, agreement_id, corpo)
    db.commit()
    return {"ok": True}


COLUNAS_CSV = [
    "AgreementHeaderId", "Nº", "Fornecedor",
    "IA_indice_reajuste", "CORRETO_indice_reajuste", "ACERTO_indice_reajuste",
    "IA_confidencialidade", "CORRETO_confidencialidade", "ACERTO_confidencialidade",
    "IA_lgpd", "CORRETO_lgpd", "ACERTO_lgpd",
    "IA_fim_vigencia_pdf", "CORRETO_fim_vigencia_pdf", "ACERTO_fim_vigencia_pdf",
    "Observacao",
]
_SIM_NAO = {True: "sim", False: "nao", None: ""}


@router.get("/exportar")
def exportar(db: Session = Depends(get_session)):
    dados = calcular(db)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(COLUNAS_CSV)
    for i in dados["itens"]:
        ia, co, ac = i["ia"], i["correto"], i["acertos"]
        w.writerow([celula_segura(v) for v in [
            i["agreement_header_id"], i["agreement_number"], i["supplier"],
            ia["indice_reajuste"], co["indice_reajuste"], _SIM_NAO[ac["indice_reajuste"]],
            ia["tem_clausula_confidencialidade"], co["tem_clausula_confidencialidade"], _SIM_NAO[ac["tem_clausula_confidencialidade"]],
            _SIM_NAO[ia["menciona_lgpd"]], _SIM_NAO.get(co["menciona_lgpd"], ""), _SIM_NAO[ac["menciona_lgpd"]],
            ia["data_fim_vigencia_pdf"], co["data_fim_vigencia_pdf"], _SIM_NAO[ac["data_fim_vigencia_pdf"]],
            i["observacao"],
        ]])
    w.writerow([])
    w.writerow(["Pergunta", "Conferidos", "Acertos", "% acerto"])
    for r in dados["resumo"]:
        w.writerow([r["rotulo"], r["conferidos"], r["acertos"],
                    "" if r["percentual"] is None else str(r["percentual"]).replace(".", ",")])
    return Response(
        "﻿" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="conferencia-ia.csv"'},
    )


class ImportacaoCsv(BaseModel):
    csv: str = Field(max_length=5_000_000)


def _chave(v: str) -> str:
    v = unicodedata.normalize("NFKD", (v or "").strip().lstrip("'")).encode("ascii", "ignore").decode()
    return re.sub(r"[\s_]+", " ", v.lower()).strip()


_INDICES = {"ipca": "IPCA", "igp-m": "IGP-M", "igpm": "IGP-M", "inpc": "INPC", "incc": "INCC", "outro": "outro",
            "nao encontrado": "nao_encontrado", "nao tem": "nao_encontrado", "nenhum": "nao_encontrado"}
_CONFIDENCIALIDADE = {"sim": "sim", "nao encontrado": "nao_encontrado", "nao encontrada": "nao_encontrado",
                      "nao tem": "nao_encontrado", "nao": "nao_encontrado"}
_SIM_NAO_CSV = {"sim": True, "s": True, "true": True, "1": True, "x": True,
                "nao": False, "n": False, "false": False, "0": False}

def _conv(mapa: dict, rotulo: str):
    def converter(v: str):
        chave = _chave(v)
        if chave not in mapa:
            raise ValueError(f'valor "{v.strip()[:40]}" inválido; use {rotulo}')
        return mapa[chave]
    return converter


COLUNAS_CORRETO = {
    "CORRETO_indice_reajuste": ("indice_reajuste", _conv(_INDICES, "IPCA, IGP-M, INPC, INCC, outro ou nao_encontrado")),
    "CORRETO_confidencialidade": ("tem_clausula_confidencialidade", _conv(_CONFIDENCIALIDADE, "sim ou nao_encontrado")),
    "CORRETO_lgpd": ("menciona_lgpd", _conv(_SIM_NAO_CSV, "sim ou nao")),
    "CORRETO_fim_vigencia_pdf": ("data_fim_vigencia_pdf", normalizar_data),
    "Observacao": ("observacao", lambda v: v.strip().lstrip("'")[:2000]),
}


def _ler_linhas(texto: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    texto = texto.lstrip("\ufeff")
    if not texto.strip():
        raise HTTPException(400, "Arquivo vazio.")
    primeira = texto.splitlines()[0]
    if ";" not in primeira:
        if "," in primeira or "\t" in primeira:
            raise HTTPException(400, "O arquivo não usa ponto e vírgula (;) como separador. Salve como "
                                     "\"CSV separado por ponto e vírgula\" ou use o arquivo exportado desta tela.")
        raise HTTPException(400, "Arquivo não reconhecido: use o CSV exportado desta tela.")
    leitor = csv.reader(io.StringIO(texto, newline=""), delimiter=";", strict=True)
    try:
        cabecalho = [c.strip() for c in next(leitor)]
        linhas = []
        for linha in leitor:
            if not any(c.strip() for c in linha):
                break
            linhas.append((leitor.line_num, linha))
    except csv.Error as e:
        raise HTTPException(400, f"Arquivo malformado perto da linha {leitor.line_num} ({e}). "
                                 "Confira as aspas. Nada foi gravado.")
    return cabecalho, linhas


@router.post("/importar")
def importar(corpo: ImportacaoCsv, db: Session = Depends(get_session)):
    cabecalho, linhas = _ler_linhas(corpo.csv)
    if "AgreementHeaderId" not in cabecalho:
        raise HTTPException(400, "CSV sem a coluna AgreementHeaderId. Use o arquivo exportado desta tela.")
    colunas = {nome: cabecalho.index(nome) for nome in COLUNAS_CORRETO if nome in cabecalho}
    if not any(n.startswith("CORRETO_") for n in colunas):
        raise HTTPException(400, "CSV sem nenhuma coluna CORRETO_*. Use o arquivo exportado desta tela.")
    i_id = cabecalho.index("AgreementHeaderId")

    erros: list[str] = []
    mudancas: list[tuple[int, dict]] = []
    conferiveis = ids_conferiveis(db)
    vistos: set[int] = set()
    for num, linha in linhas:
        if len(linha) != len(cabecalho):
            erros.append(f"linha {num}: tem {len(linha)} colunas, o cabeçalho tem {len(cabecalho)}")
            continue
        ident = linha[i_id].strip().lstrip("'")
        if not re.fullmatch(r"[0-9]{1,19}", ident) or int(ident) > MAX_ID:
            erros.append(f"linha {num}: AgreementHeaderId \"{ident[:30]}\" inválido")
            continue
        agreement_id = int(ident)
        if agreement_id in vistos:
            erros.append(f"linha {num}: contrato {agreement_id} repetido no arquivo")
            continue
        vistos.add(agreement_id)
        if db.get(Contrato, agreement_id) is None:
            erros.append(f"linha {num}: contrato {agreement_id} não encontrado")
            continue
        fora_da_conferencia = agreement_id not in conferiveis
        dados = {}
        for nome, idx in colunas.items():
            bruto = linha[idx]
            if not bruto.strip():
                continue
            campo, converter = COLUNAS_CORRETO[nome]
            try:
                dados[campo] = converter(bruto)
            except ValueError as e:
                erros.append(f"linha {num}, coluna {nome}: {str(e).splitlines()[0][:150]}")
        if dados and fora_da_conferencia:
            erros.append(f"linha {num}: contrato {agreement_id} não foi analisado pela IA e não está na conferência")
            continue
        if dados:
            mudancas.append((agreement_id, dados))

    if erros:
        mostrados = "; ".join(erros[:10]) + (f" (e mais {len(erros) - 10})" if len(erros) > 10 else "")
        raise HTTPException(400, f"Arquivo recusado, nada foi gravado. {mostrados}")

    for agreement_id, dados in mudancas:
        conf = db.get(Conferencia, agreement_id)
        if conf is None:
            conf = Conferencia(agreement_header_id=agreement_id)
            db.add(conf)
        for campo, valor in dados.items():
            setattr(conf, campo, valor)
        conf.atualizado_em = agora_utc()
    db.commit()
    return {"gravados": len(mudancas), "sem_alteracao": len(linhas) - len(mudancas), "erros": []}
