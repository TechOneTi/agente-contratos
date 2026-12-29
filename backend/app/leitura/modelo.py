from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.leitura.tipo import TIPOS_REAIS

ORIGENS_PAGINA = ("nativo", "ocr", "formulario", "email", "office", "texto")
STATUS_DOCUMENTO = ("ok", "parcial", "nao_lido")
ORIGENS_LEITURA = ("nativo", "ocr", "misto", "email", "office", "texto")
ALERTA_BAIXA_CONFIANCA = "baixa_confianca"

_CONFIG = ConfigDict(extra="forbid", hide_input_in_errors=True)


class PaginaLida(BaseModel):
    model_config = _CONFIG

    numero: int = Field(ge=1)
    origem: Literal["nativo", "ocr", "formulario", "email", "office", "texto"]
    texto: str
    confianca_ocr: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    subdocumento: str | None = None
    alertas: list[str] = []

    @property
    def caracteres(self) -> int:
        return len(self.texto)


class DocumentoLido(BaseModel):
    model_config = _CONFIG

    tipo_real: str
    paginas: list[PaginaLida] = []
    status: Literal["ok", "parcial", "nao_lido"]
    motivo: str | None = None
    metadados: dict[str, Any] = {}

    @field_validator("tipo_real")
    @classmethod
    def _tipo_conhecido(cls, valor: str) -> str:
        if valor not in TIPOS_REAIS:
            raise ValueError(f"tipo_real desconhecido: {valor!r}")
        return valor

    @model_validator(mode="after")
    def _regras_de_consistencia(self):
        if self.status == "ok" and not self.paginas:
            raise ValueError("status 'ok' exige ao menos uma página lida")
        if self.status in ("parcial", "nao_lido") and not (self.motivo or "").strip():
            raise ValueError(f"status '{self.status}' exige o motivo")
        numeros = [p.numero for p in self.paginas]
        if any(depois <= antes for antes, depois in zip(numeros, numeros[1:])):
            recebido = ", ".join(str(n) for n in numeros)
            raise ValueError(
                f"números de página precisam ser crescentes e sem repetição (recebido: {recebido})"
            )
        return self

    def para_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def de_json(cls, dados: str | bytes) -> "DocumentoLido":
        return cls.model_validate_json(dados)


@dataclass(frozen=True)
class ResumoLeitura:
    leitura_origem: str | None
    paginas_ocr: int
    paginas_baixa_confianca: int
    confianca_ocr_media: float | None


_ROTULOS_DE_ORIGEM = {
    "nativo": "texto nativo",
    "formulario": "campos do formulário",
    "email": "e-mail",
    "office": "documento Office",
    "texto": "texto",
}


def _rotulo_da_pagina(pagina: PaginaLida) -> str:
    if pagina.origem == "ocr":
        rotulo = f"OCR, confiança {round(pagina.confianca_ocr)}%" if pagina.confianca_ocr is not None else "OCR"
    else:
        rotulo = _ROTULOS_DE_ORIGEM[pagina.origem]
    if pagina.subdocumento:
        rotulo += f" — {pagina.subdocumento}"
    return rotulo


def texto_com_marcadores(doc: DocumentoLido) -> str:
    return "\n\n".join(
        f"--- Página {pagina.numero} ({_rotulo_da_pagina(pagina)}) ---\n{pagina.texto}" for pagina in doc.paginas
    )


def resumo_leitura(doc: DocumentoLido) -> ResumoLeitura:
    origens = {"nativo" if p.origem == "formulario" else p.origem for p in doc.paginas}
    if not origens:
        origem = None
    elif origens == {"nativo"}:
        origem = "nativo"
    elif origens == {"ocr"}:
        origem = "ocr"
    elif origens == {"email"}:
        origem = "email"
    elif origens == {"office"}:
        origem = "office"
    elif origens == {"texto"}:
        origem = "texto"
    else:
        origem = "misto"

    confiancas = [p.confianca_ocr for p in doc.paginas if p.confianca_ocr is not None]
    media = round(sum(confiancas) / len(confiancas), 1) if confiancas else None
    return ResumoLeitura(
        leitura_origem=origem,
        paginas_ocr=sum(1 for p in doc.paginas if p.origem == "ocr"),
        paginas_baixa_confianca=sum(1 for p in doc.paginas if ALERTA_BAIXA_CONFIANCA in p.alertas),
        confianca_ocr_media=media,
    )
