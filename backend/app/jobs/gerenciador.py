from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from sqlalchemy import select

from app.ai.limite import hhmm_local
from app.db import sessao
from app.models import Job, agora_utc

log = logging.getLogger(__name__)

STATUS_ATIVOS = ("pendente", "rodando", "pausado")
STATUS_FINAIS = ("concluido", "erro", "cancelado")

MARGEM_RETOMADA = timedelta(minutes=1)
ESPERAS_SEM_HORARIO_MIN = (5, 15, 30, 60)
MAX_PAUSAS_POR_CONTRATO = 6


def agora() -> datetime:
    return datetime.now(timezone.utc)


async def dormir_ate(fim: datetime, evento: asyncio.Event) -> None:
    segundos = (fim - agora()).total_seconds()
    if segundos <= 0:
        return
    try:
        await asyncio.wait_for(evento.wait(), timeout=segundos)
    except TimeoutError:
        pass


NOME_TIPO = {"carga": "carga", "analise": "análise"}


class JobJaRodando(Exception):
    def __init__(self, tipo: str, job_id: int):
        super().__init__(f"Já existe uma {NOME_TIPO.get(tipo, tipo)} em andamento (#{job_id}).")
        self.job_id = job_id


class Progresso:
    def __init__(self, job_id: int, max_linhas: int = 200):
        self.job_id = job_id
        self.cancelar_evento = asyncio.Event()
        self._linhas: deque[str] = deque(maxlen=max_linhas)
        self.total = 0
        self.processados = 0
        self.sucesso = 0
        self.erros = 0
        self.sem_ia = 0
        self.etapa_atual = ""
        self.resumo_final: str | None = None
        self.fim_pausa: datetime | None = None
        self.pausas_sem_horario = 0
        self._lock_pausa = asyncio.Lock()
        self._etapa_antes_pausa = ""
        self._etapa_na_pausa: str | None = None

    @property
    def cancelado(self) -> bool:
        return self.cancelar_evento.is_set()

    def _gravar(self, **extra) -> None:
        with sessao() as s:
            job = s.get(Job, self.job_id)
            if job is None:
                return
            job.total = self.total
            job.processados = self.processados
            job.sucesso = self.sucesso
            job.erros = self.erros
            job.sem_ia = self.sem_ia
            job.etapa_atual = self.etapa_atual
            job.log = "\n".join(self._linhas)
            for k, v in extra.items():
                setattr(job, k, v)

    def log(self, mensagem: str) -> None:
        hora = datetime.now(timezone.utc).strftime("%H:%M:%S")
        self._linhas.append(f"[{hora} UTC] {mensagem}")
        log.info("job %s: %s", self.job_id, mensagem)
        self._gravar()

    def etapa(self, texto: str) -> None:
        if self.fim_pausa is not None:
            self._etapa_na_pausa = texto
            return
        self.etapa_atual = texto
        self._gravar()

    async def pausar_por_limite(self, retomar_em: datetime | None) -> None:
        async with self._lock_pausa:
            agora_ = agora()
            em_curso = self.fim_pausa is not None and self.fim_pausa > agora_
            if retomar_em is not None:
                fim = max(retomar_em, agora_) + MARGEM_RETOMADA
                if not em_curso:
                    self._iniciar_pausa(fim)
                elif fim > self.fim_pausa:
                    self._estender_pausa(fim)
            elif not em_curso:
                indice = min(self.pausas_sem_horario, len(ESPERAS_SEM_HORARIO_MIN) - 1)
                self._iniciar_pausa(agora_ + timedelta(minutes=ESPERAS_SEM_HORARIO_MIN[indice]))
                self.pausas_sem_horario += 1
        await self._esperar_fim_da_pausa()

    async def aguardar_se_pausado(self) -> None:
        await self._esperar_fim_da_pausa()

    async def _esperar_fim_da_pausa(self) -> None:
        while self.fim_pausa is not None and self.fim_pausa > agora() and not self.cancelado:
            await dormir_ate(self.fim_pausa, self.cancelar_evento)
        async with self._lock_pausa:
            if self.fim_pausa is not None and (self.cancelado or self.fim_pausa <= agora()):
                self._retomar()

    def zerar_esperas_sem_horario(self) -> None:
        self.pausas_sem_horario = 0

    def _iniciar_pausa(self, fim: datetime) -> None:
        if self.fim_pausa is None:
            self._etapa_antes_pausa = self.etapa_atual
        self.fim_pausa = fim
        self.etapa_atual = f"Pausado: limite de uso do Claude, retoma às {hhmm_local(fim)}"
        self._gravar(status="pausado", retomar_em=fim)
        self.log(f"Limite de uso do Claude atingido: análise pausada até {hhmm_local(fim)} (horário de Brasília).")

    def _estender_pausa(self, fim: datetime) -> None:
        self.fim_pausa = fim
        self.etapa_atual = f"Pausado: limite de uso do Claude, retoma às {hhmm_local(fim)}"
        self._gravar(retomar_em=fim)
        self.log(f"Novo limite de uso do Claude: pausa estendida até {hhmm_local(fim)} (horário de Brasília).")

    def _retomar(self) -> None:
        self.fim_pausa = None
        self.etapa_atual = self._etapa_na_pausa or self._etapa_antes_pausa
        self._etapa_na_pausa = None
        if self.cancelado:
            self._gravar(retomar_em=None)
            return
        self._gravar(status="rodando", retomar_em=None)
        self.log("Retomando a análise.")

    def definir_total(self, total: int) -> None:
        self.total = total
        self._gravar()

    def item_ok(self) -> None:
        self.processados += 1
        self.sucesso += 1
        self._gravar()

    def item_sem_ia(self) -> None:
        self.processados += 1
        self.sem_ia += 1
        self._gravar()

    def item_erro(self) -> None:
        self.processados += 1
        self.erros += 1
        self._gravar()

    def finalizar(self, status: str) -> None:
        self._gravar(status=status, finalizado_em=agora_utc())


@dataclass
class _JobAtivo:
    tipo: str
    progresso: Progresso
    task: asyncio.Task | None = field(default=None)


_ativos: dict[int, _JobAtivo] = {}

Executor = Callable[[Progresso, dict], Awaitable[None]]


def job_ativo_do_tipo(tipo: str) -> int | None:
    for job_id, ativo in _ativos.items():
        if ativo.tipo == tipo:
            return job_id
    with sessao() as s:
        job = s.scalars(
            select(Job).where(Job.tipo == tipo, Job.status.in_(STATUS_ATIVOS)).limit(1)
        ).first()
        return job.id if job else None


def iniciar_job(tipo: str, parametros: dict, executor: Executor, max_linhas_log: int = 200) -> int:
    existente = job_ativo_do_tipo(tipo)
    if existente is not None:
        raise JobJaRodando(tipo, existente)

    with sessao() as s:
        job = Job(
            tipo=tipo,
            status="rodando",
            parametros=json.dumps(parametros, ensure_ascii=False),
            iniciado_em=agora_utc(),
            etapa_atual="Iniciando",
        )
        s.add(job)
        s.flush()
        job_id = job.id

    progresso = Progresso(job_id, max_linhas_log)
    ativo = _JobAtivo(tipo=tipo, progresso=progresso)
    _ativos[job_id] = ativo
    ativo.task = asyncio.create_task(_rodar(job_id, executor, parametros))
    return job_id


async def _rodar(job_id: int, executor: Executor, parametros: dict) -> None:
    progresso = _ativos[job_id].progresso
    try:
        await executor(progresso, parametros)
        if progresso.cancelado and progresso.total > 0 and progresso.processados >= progresso.total:
            progresso.log("Cancelamento pedido, mas todos os itens já tinham terminado.")
            progresso.etapa(progresso.resumo_final or "Concluído")
            progresso.finalizar("concluido")
        elif progresso.cancelado:
            progresso.etapa("Cancelado pelo usuário")
            progresso.log("Job cancelado.")
            progresso.finalizar("cancelado")
        else:
            progresso.etapa(progresso.resumo_final or "Concluído")
            sem_ia = f", {progresso.sem_ia} sem IA" if progresso.sem_ia else ""
            progresso.log(
                f"Job concluído: {progresso.processados} processado{'' if progresso.processados == 1 else 's'}, "
                f"{progresso.sucesso} com sucesso{sem_ia}, {progresso.erros} com erro."
            )
            progresso.finalizar("concluido")
    except asyncio.CancelledError:
        progresso.log("Job interrompido (servidor encerrando).")
        progresso.finalizar("cancelado")
        raise
    except Exception as e:
        log.exception("job %s falhou", job_id)
        progresso.etapa("Erro")
        progresso.log(f"Job interrompido por erro: {e}")
        progresso.finalizar("erro")
    finally:
        _ativos.pop(job_id, None)


def cancelar_job(job_id: int) -> bool:
    ativo = _ativos.get(job_id)
    if ativo is None:
        return False
    ativo.progresso.cancelar_evento.set()
    ativo.progresso.log("Cancelamento solicitado; terminando o item em andamento...")
    return True


async def aguardar_job(job_id: int) -> None:
    ativo = _ativos.get(job_id)
    if ativo and ativo.task:
        await ativo.task


def marcar_interrompidos() -> None:
    with sessao() as s:
        for job in s.scalars(select(Job).where(Job.status.in_(STATUS_ATIVOS))):
            motivo = "Interrompido: o servidor foi reiniciado com o job em andamento"
            job.status = "erro"
            job.etapa_atual = motivo
            job.retomar_em = None
            job.finalizado_em = agora_utc()
            hora = datetime.now(timezone.utc).strftime("%H:%M:%S")
            job.log = ((job.log + "\n") if job.log else "") + f"[{hora} UTC] {motivo}. Dispare de novo para continuar."
