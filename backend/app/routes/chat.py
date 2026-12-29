import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.ai import limite
from app.ai.chat import Turno, responder
from app.ai.erros import ErroAnalise
from app.ai.limite import ErroLimiteUso
from app.config import get_settings
from app.jobs.analise import ContratoNaoEncontrado, MotorIndisponivel

router = APIRouter(prefix="/api", tags=["chat"])


class PerguntaChat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agreement_header_id: int | None = None
    pergunta: str = Field(min_length=1, max_length=2000)
    historico: list[Turno] = Field(default_factory=list, max_length=20)

    @field_validator("pergunta", mode="before")
    @classmethod
    def _sem_espacos_nas_pontas(cls, valor):
        return valor.strip() if isinstance(valor, str) else valor


def _mensagem_limite(erro: ErroLimiteUso) -> str:
    if erro.retomar_em is None:
        return "Limite de uso do Claude atingido. Tente de novo em alguns minutos."
    horario = limite.hhmm_local(erro.retomar_em, get_settings().fuso_horario)
    return f"Limite de uso do Claude atingido. Tente de novo depois de {horario}."


@router.post("/chat")
async def perguntar(corpo: PerguntaChat):
    try:
        return await asyncio.to_thread(responder, corpo.agreement_header_id, corpo.pergunta, corpo.historico)
    except ContratoNaoEncontrado:
        raise HTTPException(404, "Contrato não encontrado.")
    except MotorIndisponivel as e:
        raise HTTPException(400, str(e))
    except ErroLimiteUso as e:
        raise HTTPException(429, _mensagem_limite(e))
    except ErroAnalise as e:
        raise HTTPException(422, str(e))
