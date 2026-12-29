import asyncio

from fastapi import APIRouter, HTTPException

from app.ai.analisar import ErroAnalise
from app.config import get_settings
from app.jobs import gerenciador
from app.jobs.analise import ContratoNaoEncontrado, MotorIndisponivel, analisar_e_gravar, concorrencia, verificar_motor

router = APIRouter(prefix="/api/analise", tags=["analise"])


@router.get("/motor")
def motor():
    s = get_settings()
    return {
        "ai_mode": s.ai_mode,
        "simulado": s.ai_mode == "mock",
        "modelo": s.anthropic_model if s.ai_mode == "api" else None,
        "concorrencia": concorrencia(s),
        "max_caracteres": s.ai_max_caracteres,
    }


@router.post("/teste/{agreement_id}")
async def analisar_um(agreement_id: int):
    s = get_settings()
    if gerenciador.job_ativo_do_tipo("analise") is not None:
        raise HTTPException(409, "Já existe uma análise em andamento; aguarde terminar.")
    try:
        await asyncio.to_thread(verificar_motor, s)
    except MotorIndisponivel as e:
        raise HTTPException(400, str(e))
    try:
        resultado = await asyncio.to_thread(analisar_e_gravar, agreement_id)
    except ContratoNaoEncontrado as e:
        raise HTTPException(404, str(e))
    except ErroAnalise as e:
        raise HTTPException(422, str(e))
    return {"ok": True, "agreement_header_id": agreement_id, "analise": resultado}
