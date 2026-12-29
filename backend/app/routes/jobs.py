import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import servicos
from app.config import get_settings
from app.db import get_session, sessao
from app.jobs import gerenciador
from app.jobs.analise import (
    MotorIndisponivel, ParametrosAnalise, desatualizados, executar_analise, ids_inexistentes, verificar_motor,
)
from app.jobs.carga import ParametrosCarga, executar_carga
from app.jobs.carga_contratos import executar_carga_contratos
from app.models import Job

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

LINHAS_LOG_SSE = 50
INTERVALO_SSE = 0.5
HEARTBEAT_SSE = 15.0


def job_para_dict(job: Job, linhas_log: int | None = None) -> dict:
    linhas = (job.log or "").split("\n") if job.log else []
    if linhas_log is not None:
        linhas = linhas[-linhas_log:]
    return {
        "id": job.id,
        "tipo": job.tipo,
        "status": job.status,
        "parametros": json.loads(job.parametros) if job.parametros else {},
        "total": job.total,
        "processados": job.processados,
        "sucesso": job.sucesso,
        "erros": job.erros,
        "sem_ia": job.sem_ia or 0,
        "etapa_atual": job.etapa_atual,
        "retomar_em": job.retomar_em.isoformat() if job.retomar_em else None,
        "iniciado_em": job.iniciado_em.isoformat() if job.iniciado_em else None,
        "finalizado_em": job.finalizado_em.isoformat() if job.finalizado_em else None,
        "ultimas_linhas_log": linhas,
    }


@router.post("/carga", status_code=202)
async def iniciar_carga(parametros: ParametrosCarga):
    settings = get_settings()
    if not settings.oracle_configurado:
        raise HTTPException(400, "Conexão com o Oracle não configurada no .env.")

    params = parametros.model_dump()

    async def executor(progresso, params_job):
        client = servicos.criar_cliente_oracle(settings)
        if settings.fonte_contratos == "acordos":
            await executar_carga(progresso, params_job, settings, client)
        else:
            await executar_carga_contratos(progresso, params_job, settings, client)

    try:
        job_id = gerenciador.iniciar_job("carga", params, executor, settings.job_log_linhas)
    except gerenciador.JobJaRodando as e:
        raise HTTPException(409, str(e))
    return {"id": job_id}


@router.post("/analise", status_code=202)
async def iniciar_analise(parametros: ParametrosAnalise):
    settings = get_settings()
    if parametros.ids:
        faltando = ids_inexistentes(parametros.ids)
        if faltando:
            lista = ", ".join(map(str, faltando[:10]))
            nome = "Contrato não encontrado" if len(faltando) == 1 else "Contratos não encontrados"
            raise HTTPException(400, f"{nome}: {lista}. Use o AgreementHeaderId de um contrato carregado.")
    try:
        await asyncio.to_thread(verificar_motor, settings)
    except MotorIndisponivel as e:
        raise HTTPException(400, str(e))

    async def executor(progresso, params_job):
        await executar_analise(progresso, params_job, settings)

    try:
        job_id = gerenciador.iniciar_job("analise", parametros.model_dump(), executor, settings.job_log_linhas)
    except gerenciador.JobJaRodando as e:
        raise HTTPException(409, str(e))
    return {"id": job_id}


@router.get("")
def listar_jobs(tipo: str | None = None, limite: int = 50, db: Session = Depends(get_session)):
    limite = max(1, min(limite, 500))
    consulta = select(Job).order_by(Job.id.desc()).limit(limite)
    if tipo:
        consulta = consulta.where(Job.tipo == tipo)
    return [job_para_dict(j, linhas_log=0) for j in db.scalars(consulta)]


@router.get("/analise/desatualizados")
def contagem_desatualizados():
    info = desatualizados()
    return {"total": len(info["ids"]), "por_motivo": info["por_motivo"], "revisados_fora": info["revisados_fora"]}


@router.get("/{job_id}")
def obter_job(job_id: int, db: Session = Depends(get_session)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job não encontrado.")
    return job_para_dict(job)


@router.post("/{job_id}/cancelar")
def cancelar(job_id: int, db: Session = Depends(get_session)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job não encontrado.")
    if job.status in gerenciador.STATUS_FINAIS:
        raise HTTPException(409, f"O job já terminou (status: {job.status}).")
    if not gerenciador.cancelar_job(job_id):
        raise HTTPException(409, "O job não está em execução neste servidor.")
    return {"ok": True, "mensagem": "Cancelamento solicitado."}


@router.get("/{job_id}/stream")
async def stream(job_id: int, request: Request):
    with sessao() as s:
        if s.get(Job, job_id) is None:
            raise HTTPException(404, "Job não encontrado.")

    async def eventos():
        ultimo = None
        desde_envio = 0.0
        while True:
            if await request.is_disconnected():
                break
            with sessao() as s:
                job = s.get(Job, job_id)
                dados = job_para_dict(job, LINHAS_LOG_SSE)
            payload = json.dumps(
                {k: dados[k] for k in ("id", "status", "etapa_atual", "retomar_em", "total", "processados",
                                       "sucesso", "erros", "sem_ia", "ultimas_linhas_log")},
                ensure_ascii=False,
            )
            if payload != ultimo:
                yield f"data: {payload}\n\n"
                ultimo = payload
                desde_envio = 0.0
            elif desde_envio >= HEARTBEAT_SSE:
                yield ": ping\n\n"
                desde_envio = 0.0
            if dados["status"] in gerenciador.STATUS_FINAIS:
                yield "event: fim\ndata: {}\n\n"
                break
            await asyncio.sleep(INTERVALO_SSE)
            desde_envio += INTERVALO_SSE

    return StreamingResponse(
        eventos(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
