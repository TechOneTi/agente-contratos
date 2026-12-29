from __future__ import annotations

import json
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

PROMPT_VERSAO = "2.1"
TIPOS_DOCUMENTO = ("contrato", "aditivo", "distrato", "proposta", "email", "notificacao", "planilha", "ata",
                   "nota_fiscal", "outro")
INDICES = ("IPCA", "IPCA-E", "IPCA-15", "INPC", "IGP-M", "IGP-DI", "INCC", "IPC-FIPE", "percentual_fixo", "outro")
PAPEIS_INDICE = ("principal", "substituto", "especifico")
PERIODICIDADES = ("anual", "outro")
TIPOS_VIGENCIA = ("data_fim", "prazo_meses", "indeterminada", "renovacao_automatica")
CONFIANCAS = ("alta", "media", "baixa")

INDICES_CAMPO_ANTIGO = ("IPCA", "IGP-M", "INPC", "INCC")

TRECHO_MAX = 1000
RESUMO_MAX = 1500
OBSERVACOES_MAX = 2000
PRAZO_MAX_MESES = 600
_ID_DOCUMENTO = r"D[1-9]\d*"


def _objeto(propriedades: dict) -> dict:
    return {"type": "object", "properties": propriedades, "required": list(propriedades),
            "additionalProperties": False}


def _opcional(esquema: dict) -> dict:
    return {"anyOf": [esquema, {"type": "null"}]}


def _lista(item: dict) -> dict:
    return {"type": "array", "items": item}


def _enum(valores: tuple) -> dict:
    return {"type": "string", "enum": list(valores)}


_TEXTO = {"type": "string"}
_INTEIRO = {"type": "integer"}
_DATA = {"type": "string", "format": "date"}
_EVIDENCIA = _objeto({"documento": _TEXTO, "pagina": _INTEIRO, "trecho": _TEXTO})

ESQUEMA_V2: dict = _objeto({
    "documentos": _lista(_objeto({
        "id": _TEXTO,
        "tipo": _enum(TIPOS_DOCUMENTO),
        "data_documento": _opcional(_DATA),
        "numero_aditivo": _opcional(_TEXTO),
    })),
    "reajuste": _objeto({
        "achados": _lista(_objeto({
            "indice": _enum(INDICES),
            "papel": _enum(PAPEIS_INDICE),
            "periodicidade": _opcional(_enum(PERIODICIDADES)),
            "documento": _TEXTO,
            "pagina": _INTEIRO,
            "trecho": _TEXTO,
        })),
        "sem_reajuste": _opcional(_EVIDENCIA),
    }),
    "confidencialidade": _objeto({"achados": _lista(_EVIDENCIA)}),
    "lgpd": _objeto({"achados": _lista(_EVIDENCIA)}),
    "vigencia": _objeto({"achados": _lista(_objeto({
        "tipo": _enum(TIPOS_VIGENCIA),
        "data_fim": _opcional(_DATA),
        "prazo_meses": _opcional(_INTEIRO),
        "inicio_referencia": _opcional(_DATA),
        "documento": _TEXTO,
        "pagina": _INTEIRO,
        "trecho": _TEXTO,
    }))}),
    "resumo": _TEXTO,
    "confianca": _enum(CONFIANCAS),
    "observacoes": _opcional(_TEXTO),
})


_CONFIG = ConfigDict(extra="forbid", hide_input_in_errors=True)


def _texto_opcional(valor):
    if isinstance(valor, str):
        limpo = valor.strip()
        return None if limpo.lower() in ("", "null", "none") else limpo
    return valor


def _sem_booleano(valor):
    if isinstance(valor, bool):
        raise ValueError("deve ser um número inteiro")
    return valor


def _data_iso(valor: str) -> str:
    try:
        return date.fromisoformat(valor).isoformat()
    except ValueError:
        raise ValueError("data deve estar no formato AAAA-MM-DD e existir (ou ser null)")


def _checar_id(valor: str) -> str:
    if not re.fullmatch(_ID_DOCUMENTO, valor):
        raise ValueError("deve ser o rótulo de um documento enviado (D1, D2, ...)")
    return valor


class Evidencia(BaseModel):
    model_config = _CONFIG

    documento: str
    pagina: int = Field(ge=1)
    trecho: str

    @field_validator("documento")
    @classmethod
    def _documento(cls, v: str) -> str:
        return _checar_id(v)

    @field_validator("pagina", mode="before")
    @classmethod
    def _pagina(cls, v):
        return _sem_booleano(v)

    @field_validator("trecho")
    @classmethod
    def _trecho(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("trecho não pode ser vazio (copie o trecho literal do documento)")
        if len(v) > TRECHO_MAX:
            raise ValueError(f"trecho com mais de {TRECHO_MAX} caracteres (cite uma ou duas frases)")
        return v


class AchadoReajuste(Evidencia):
    indice: Literal[INDICES]
    papel: Literal[PAPEIS_INDICE]
    periodicidade: Literal[PERIODICIDADES] | None = None

    @field_validator("periodicidade", mode="before")
    @classmethod
    def _periodicidade(cls, v):
        return _texto_opcional(v)


class AchadoVigencia(Evidencia):
    tipo: Literal[TIPOS_VIGENCIA]
    data_fim: str | None = None
    prazo_meses: int | None = Field(default=None, ge=1, le=PRAZO_MAX_MESES)
    inicio_referencia: str | None = None

    @field_validator("data_fim", "inicio_referencia", mode="before")
    @classmethod
    def _datas(cls, v):
        v = _texto_opcional(v)
        return None if v is None else _data_iso(v)

    @field_validator("prazo_meses", mode="before")
    @classmethod
    def _prazo_nulo(cls, v):
        return _sem_booleano(_texto_opcional(v))

    @model_validator(mode="after")
    def _coerencia_do_tipo(self):
        if self.tipo == "data_fim" and not self.data_fim:
            raise ValueError("vigência do tipo data_fim exige data_fim")
        if self.tipo == "prazo_meses" and self.prazo_meses is None:
            raise ValueError("vigência do tipo prazo_meses exige prazo_meses")
        return self


class DocumentoClassificado(BaseModel):
    model_config = _CONFIG

    id: str
    tipo: Literal[TIPOS_DOCUMENTO]
    data_documento: str | None = None
    numero_aditivo: str | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _checar_id(v)

    @field_validator("data_documento", mode="before")
    @classmethod
    def _data(cls, v):
        v = _texto_opcional(v)
        return None if v is None else _data_iso(v)

    @field_validator("numero_aditivo", mode="before")
    @classmethod
    def _numero(cls, v):
        return _texto_opcional(v)


class Reajuste(BaseModel):
    model_config = _CONFIG

    achados: list[AchadoReajuste]
    sem_reajuste: Evidencia | None = None

    @model_validator(mode="after")
    def _sem_reajuste_sozinho(self):
        if self.sem_reajuste is not None and self.achados:
            raise ValueError("sem_reajuste com achados de reajuste: use um ou outro")
        return self


class ListaAchados(BaseModel):
    model_config = _CONFIG

    achados: list[Evidencia]


class Vigencia(BaseModel):
    model_config = _CONFIG

    achados: list[AchadoVigencia]


class RespostaV2(BaseModel):
    model_config = _CONFIG

    documentos: list[DocumentoClassificado]
    reajuste: Reajuste
    confidencialidade: ListaAchados
    lgpd: ListaAchados
    vigencia: Vigencia
    resumo: str
    confianca: Literal[CONFIANCAS]
    observacoes: str | None = None

    @field_validator("resumo")
    @classmethod
    def _resumo(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("resumo não pode ser vazio")
        return v[:RESUMO_MAX]

    @field_validator("observacoes", mode="before")
    @classmethod
    def _observacoes(cls, v):
        v = _texto_opcional(v)
        return None if v is None else v[:OBSERVACOES_MAX]

    @model_validator(mode="after")
    def _ids_sem_repeticao(self):
        ids = [d.id for d in self.documentos]
        repetidos = sorted({i for i in ids if ids.count(i) > 1})
        if repetidos:
            raise ValueError(f"documentos: id repetido ({', '.join(repetidos)})")
        return self


def extrair_json(texto: str) -> dict:
    if not texto or not texto.strip():
        raise ValueError("resposta vazia")
    texto = re.sub(r"```(?:json)?", "", texto)
    inicio, fim = texto.find("{"), texto.rfind("}")
    if inicio < 0 or fim <= inicio:
        raise ValueError("a resposta não contém um objeto JSON")
    try:
        obj = json.loads(texto[inicio : fim + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON inválido ({e.msg}, posição {e.pos})")
    if not isinstance(obj, dict):
        raise ValueError("o JSON não é um objeto")
    return obj


def _caminho(loc: tuple) -> str:
    caminho = ""
    for parte in loc:
        if isinstance(parte, int):
            caminho += f"[{parte}]"
        else:
            caminho += ("." if caminho else "") + str(parte)
    return caminho or "resposta"


def validar_resposta_v2(texto: str) -> RespostaV2:
    obj = extrair_json(texto)
    try:
        return RespostaV2.model_validate(obj)
    except ValidationError as e:
        partes = []
        for erro in e.errors(include_input=False, include_url=False):
            loc = tuple(erro.get("loc", ()))
            if erro.get("type") == "extra_forbidden":
                partes.append(f"{_caminho(loc[:-1])}: campo não previsto no formato")
            else:
                partes.append(f"{_caminho(loc)}: {erro.get('msg')}")
        raise ValueError("; ".join(partes))


def validar_contexto(resp: RespostaV2, paginas_por_documento: dict[str, set[int]],
                     duplicados: dict[str, str] | None = None) -> None:
    duplicados = duplicados or {}
    problemas: list[str] = []

    for i, doc in enumerate(resp.documentos):
        if doc.id not in paginas_por_documento:
            problemas.append(f"documentos[{i}].id: {doc.id} não existe")

    def checar(caminho: str, evidencia: Evidencia) -> None:
        doc = evidencia.documento
        if doc not in paginas_por_documento:
            problemas.append(f"{caminho}.documento: {doc} não existe")
        elif doc in duplicados:
            problemas.append(f"{caminho}.documento: {doc} é cópia de outro documento: cite o original "
                             f"({duplicados[doc]})")
        elif evidencia.pagina not in paginas_por_documento[doc]:
            problemas.append(f"{caminho}.pagina: página {evidencia.pagina} não foi enviada para {doc}")

    for i, achado in enumerate(resp.reajuste.achados):
        checar(f"reajuste.achados[{i}]", achado)
    if resp.reajuste.sem_reajuste is not None:
        checar("reajuste.sem_reajuste", resp.reajuste.sem_reajuste)
    for i, achado in enumerate(resp.confidencialidade.achados):
        checar(f"confidencialidade.achados[{i}]", achado)
    for i, achado in enumerate(resp.lgpd.achados):
        checar(f"lgpd.achados[{i}]", achado)
    for i, achado in enumerate(resp.vigencia.achados):
        checar(f"vigencia.achados[{i}]", achado)

    if problemas:
        raise ValueError("; ".join(problemas))


def para_campos_antigos(resp: RespostaV2) -> dict:
    achados = resp.reajuste.achados
    escolhido = next((a for a in achados if a.papel == "principal"), achados[0] if achados else None)
    if escolhido is None:
        indice, trecho, periodicidade = "nao_encontrado", None, None
    else:
        indice = escolhido.indice if escolhido.indice in INDICES_CAMPO_ANTIGO else "outro"
        trecho, periodicidade = escolhido.trecho, escolhido.periodicidade

    confidencialidade = resp.confidencialidade.achados
    lgpd = resp.lgpd.achados
    data_fim = next((v.data_fim for v in resp.vigencia.achados if v.data_fim), None)
    return {
        "indice_reajuste": indice,
        "trecho_reajuste": trecho,
        "periodicidade_reajuste": periodicidade,
        "tem_clausula_confidencialidade": "sim" if confidencialidade else "nao_encontrado",
        "trecho_confidencialidade": confidencialidade[0].trecho if confidencialidade else None,
        "menciona_lgpd": bool(lgpd),
        "trecho_lgpd": lgpd[0].trecho if lgpd else None,
        "data_fim_vigencia_pdf": data_fim,
        "resumo": resp.resumo,
        "confianca": resp.confianca,
    }
