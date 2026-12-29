import asyncio
import json
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai import analisar as modulo
from app.ai import limite
from app.ai.prompt import INSTRUCOES
from app.config import Settings, get_settings
from app.db import sessao
from app.jobs import gerenciador
from app.jobs.analise import executar_analise
from app.jobs.gerenciador import Progresso
from app.models import Analise, Anexo, Contrato, Job
from app.routes.jobs import job_para_dict, router

UTC = timezone.utc
MENSAGEM_JOB_3 = "You've hit your 5-hour limit · resets 11:30pm (America/Sao_Paulo)"
TEXTO_CONTRATO = "Os preços serão reajustados anualmente pela variação do IPCA/IBGE. As partes manterão sigilo."
TEXTO_SECRETO = "TEXTO-SECRETO-DO-CONTRATO-NAO-PODE-VAZAR"


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def erro_api(classe, status: int, cabecalhos: dict | None = None):
    resposta = httpx.Response(status, headers=cabecalhos or {},
                              request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
    return classe("erro falso para o teste", response=resposta, body=None)


class Relogio:
    def __init__(self, agora: datetime):
        self._agora = agora
        self.colegas = 1
        self.esperas: list[tuple[datetime, datetime]] = []
        self.ao_esperar = None
        self._avisado = False

    def agora(self) -> datetime:
        return self._agora

    async def dormir_ate(self, fim, evento):
        self.esperas.append((self._agora, fim))
        for _ in range(100_000):
            if len(self.esperas) >= self.colegas or evento.is_set():
                break
            await asyncio.sleep(0)
        if self.ao_esperar and not self._avisado:
            self._avisado = True
            self.ao_esperar(fim)
        if evento.is_set():
            return
        self._agora = max(self._agora, fim)


@pytest.fixture
def relogio(monkeypatch):
    r = Relogio(utc(2026, 11, 18, 20, 0))
    monkeypatch.setattr(gerenciador, "agora", r.agora)
    monkeypatch.setattr(limite, "agora", r.agora)
    monkeypatch.setattr(gerenciador, "dormir_ate", r.dormir_ate)
    return r


def envelope(resultado: str) -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": resultado,
                       "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 10}}})


def envelope_de_erro(texto: str) -> str:
    return json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": texto})


class ClaudeFalso:
    def __init__(self, roteiro=()):
        self.roteiro = list(roteiro)
        self.chamadas = 0

    def __call__(self, cmd, **kw):
        if cmd[1:] == ["--help"]:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        self.chamadas += 1
        acao = self.roteiro.pop(0) if self.roteiro else "ok"
        if acao == "ok":
            texto, _modelo = modulo._chamar_mock(INSTRUCOES, [{"role": "user", "content": kw["input"]}], get_settings())
            return SimpleNamespace(stdout=envelope(texto), stderr="", returncode=0)
        tipo, texto = acao
        if tipo == "envelope_erro":
            return SimpleNamespace(stdout=envelope_de_erro(texto), stderr="", returncode=1)
        return SimpleNamespace(stdout=texto, stderr="", returncode=1)


class _Mensagens:
    def __init__(self, cliente):
        self._cliente = cliente

    def create(self, **kw):
        return self._cliente.responder(kw)


class ClienteApiFalso:
    def __init__(self, erro_fabrica, estouros=0):
        self.messages = _Mensagens(self)
        self._erro_fabrica = erro_fabrica
        self._estouros = estouros
        self._barreira = threading.Barrier(estouros) if estouros > 1 else None
        self._lock = threading.Lock()
        self.chamadas = 0

    def responder(self, kw):
        with self._lock:
            self.chamadas += 1
            n = self.chamadas
        if n <= self._estouros:
            if self._barreira:
                self._barreira.wait(timeout=10)
            raise self._erro_fabrica()
        texto, _modelo = modulo._chamar_mock(kw["system"], kw["messages"], get_settings())
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=texto)], stop_reason="end_turn",
                               model="api-falsa")


@pytest.fixture
def ia(settings, monkeypatch):
    def preparar(modo: str):
        monkeypatch.setenv("AI_MODE", modo)
        monkeypatch.setenv("AI_MOCK_ATRASO", "0")
        monkeypatch.setenv("AI_MOCK_FALHAS", "false")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(settings.claude_config_path))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "chave-falsa-so-para-teste")
        monkeypatch.setenv("DB_PATH", settings.db_path)
        get_settings.cache_clear()
        modulo.cli_tem_json_schema.cache_clear()

    yield preparar
    get_settings.cache_clear()
    modulo.cli_tem_json_schema.cache_clear()


def settings_job(settings, modo: str, concorrencia: int = 1) -> Settings:
    return Settings(_env_file=None, ai_mode=modo, ai_concorrencia=concorrencia, db_path=settings.db_path,
                    claude_config_dir=str(settings.claude_config_path))


def criar_contratos(n: int) -> None:
    with sessao() as s:
        for i in range(1, n + 1):
            s.add(Contrato(agreement_header_id=i, agreement_number=f"C-{i}", end_date="2026-12-10", has_attachments=True))
            s.add(Anexo(attached_document_id=1000 + i, agreement_header_id=i, file_name=f"contrato-{i}.pdf",
                        download_status="baixado", texto_status="ok", texto_extraido=TEXTO_CONTRATO,
                        oracle_creation_date="2025-01-01"))


async def rodar_analise(settings_do_job: Settings, ref: dict | None = None) -> int:
    async def executor(prog, params):
        await executar_analise(prog, params, settings_do_job)

    jid = gerenciador.iniciar_job("analise", {}, executor)
    if ref is not None:
        ref["id"] = jid
    await gerenciador.aguardar_job(jid)
    return jid


def ler_job(jid: int) -> Job:
    with sessao() as s:
        return s.get(Job, jid)


def analises() -> dict[int, Analise]:
    with sessao() as s:
        return {a.agreement_header_id: a for a in s.scalars(select(Analise))}


def estado_do_job(jid: int) -> dict:
    with sessao() as s:
        j = s.get(Job, jid)
        return {"status": j.status, "retomar_em": j.retomar_em, "etapa": j.etapa_atual}


def deltas(relogio: Relogio) -> list[timedelta]:
    return [fim - quando for quando, fim in relogio.esperas]


@pytest.mark.anyio
async def test_cli_limite_no_segundo_contrato_pausa_e_retoma(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(3)
    claude = ClaudeFalso(["ok", ("envelope_erro", MENSAGEM_JOB_3), "ok", "ok"])
    monkeypatch.setattr(subprocess, "run", claude)
    ref, pausas = {}, []
    relogio.ao_esperar = lambda fim: pausas.append(estado_do_job(ref["id"]))

    jid = await rodar_analise(settings_job(settings, "cli"), ref)

    job = ler_job(jid)
    assert job.status == "concluido", job.log
    assert [fim for _, fim in relogio.esperas] == [utc(2026, 11, 19, 2, 31)]
    assert len(pausas) == 1
    assert pausas[0]["status"] == "pausado"
    assert pausas[0]["retomar_em"] == utc(2026, 11, 19, 2, 31)
    assert "retoma às 23:31" in pausas[0]["etapa"]
    assert job.sucesso == 3 and job.erros == 0
    assert job.retomar_em is None
    assert "Retomando a análise" in job.log
    assert claude.chamadas == 4


@pytest.mark.anyio
async def test_contrato_do_limite_sem_ultimo_erro(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(3)
    monkeypatch.setattr(subprocess, "run", ClaudeFalso(["ok", ("envelope_erro", MENSAGEM_JOB_3), "ok", "ok"]))

    await rodar_analise(settings_job(settings, "cli"))

    a = analises()
    assert set(a) == {1, 2, 3}
    assert a[2].ultimo_erro is None and a[2].ultimo_erro_em is None
    assert a[2].analisado_em is not None and a[2].indice_reajuste == "IPCA"
    assert all(x.ultimo_erro is None for x in a.values())


@pytest.mark.anyio
async def test_cancelar_durante_a_pausa(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(3)
    claude = ClaudeFalso(["ok", ("envelope_erro", MENSAGEM_JOB_3)])
    monkeypatch.setattr(subprocess, "run", claude)
    ref = {}
    relogio.ao_esperar = lambda fim: gerenciador.cancelar_job(ref["id"])

    jid = await rodar_analise(settings_job(settings, "cli"), ref)

    assert ler_job(jid).status == "cancelado"
    assert claude.chamadas == 2
    a = analises()
    assert 1 in a and a[1].analisado_em is not None
    assert a.get(2) is None or a[2].ultimo_erro is None
    assert 3 not in a


@pytest.mark.anyio
async def test_sem_horario_espera_crescente(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(2)
    limite_sem_horario = "You've hit your limit"
    claude = ClaudeFalso([
        ("envelope_erro", limite_sem_horario), ("envelope_erro", "usage limit reached"),
        ("envelope_erro", limite_sem_horario), "ok",
        ("envelope_erro", "usage limit reached"), "ok",
    ])
    monkeypatch.setattr(subprocess, "run", claude)

    jid = await rodar_analise(settings_job(settings, "cli"))

    assert deltas(relogio) == [timedelta(minutes=m) for m in (5, 15, 30, 5)]
    job = ler_job(jid)
    assert job.status == "concluido" and job.sucesso == 2 and job.erros == 0
    assert analises()[1].ultimo_erro is None


@pytest.mark.anyio
async def test_saida_nao_json_com_limite(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(1)
    monkeypatch.setattr(subprocess, "run", ClaudeFalso([("saida", MENSAGEM_JOB_3), "ok"]))

    jid = await rodar_analise(settings_job(settings, "cli"))

    assert [fim for _, fim in relogio.esperas] == [utc(2026, 11, 19, 2, 31)]
    job = ler_job(jid)
    assert job.status == "concluido" and job.sucesso == 1 and job.erros == 0


@pytest.mark.anyio
async def test_erro_comum_continua_erro(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(1)
    monkeypatch.setattr(subprocess, "run", ClaudeFalso([("envelope_erro", "Texto " + TEXTO_SECRETO)]))

    jid = await rodar_analise(settings_job(settings, "cli"))

    assert relogio.esperas == []
    job = ler_job(jid)
    assert job.status == "concluido" and job.erros == 1
    a = analises()[1]
    assert a.ultimo_erro == "O Claude Code devolveu erro (error_during_execution)."
    assert TEXTO_SECRETO not in a.ultimo_erro and TEXTO_SECRETO not in job.log


@pytest.mark.anyio
async def test_api_429_com_retry_after_pausa_pelo_horario(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(1)
    cliente = ClienteApiFalso(lambda: erro_api(anthropic.RateLimitError, 429, {"retry-after": "120"}), estouros=1)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar_analise(settings_job(settings, "api"))

    assert deltas(relogio) == [timedelta(seconds=180)]
    assert ler_job(jid).sucesso == 1


@pytest.mark.anyio
async def test_api_529_sobrecarga_pausa_sem_horario(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(1)
    cliente = ClienteApiFalso(lambda: erro_api(anthropic.APIStatusError, 529), estouros=1)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar_analise(settings_job(settings, "api"))

    assert deltas(relogio) == [timedelta(minutes=5)]
    job = ler_job(jid)
    assert job.sucesso == 1 and job.erros == 0 and analises()[1].ultimo_erro is None


@pytest.mark.anyio
async def test_concorrencia_uma_pausa_so(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(3)
    relogio.colegas = 2
    cliente = ClienteApiFalso(lambda: erro_api(anthropic.RateLimitError, 429), estouros=2)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)
    ref, pausas = {}, []
    relogio.ao_esperar = lambda fim: pausas.append(estado_do_job(ref["id"]))

    jid = await rodar_analise(settings_job(settings, "api", concorrencia=3), ref)

    job = ler_job(jid)
    assert job.status == "concluido" and job.sucesso == 3 and job.erros == 0, job.log
    assert job.log.count("análise pausada") == 1
    assert job.log.count("Retomando a análise") == 1
    assert len(relogio.esperas) == 2 and relogio.esperas[0][1] == relogio.esperas[1][1]
    assert all(p["status"] == "pausado" and p["etapa"].startswith("Pausado") for p in pausas)
    assert set(analises()) == {1, 2, 3}
    assert all(x.ultimo_erro is None for x in analises().values())


def test_job_para_dict_e_sse_tem_retomar_em(settings):
    fim = utc(2026, 11, 19, 2, 31)
    with sessao() as s:
        s.add(Job(tipo="analise", status="concluido", retomar_em=fim, etapa_atual="Concluído", log=""))
        s.add(Job(tipo="analise", status="concluido", retomar_em=None, etapa_atual="Concluído", log=""))
    with sessao() as s:
        com_fim, sem_fim = s.scalars(select(Job).order_by(Job.id)).all()
    assert job_para_dict(com_fim)["retomar_em"] == "2026-11-19T02:31:00+00:00"
    assert job_para_dict(sem_fim)["retomar_em"] is None

    app = FastAPI()
    app.include_router(router)
    cliente = TestClient(app)
    assert cliente.get(f"/api/jobs/{com_fim.id}").json()["retomar_em"] == "2026-11-19T02:31:00+00:00"
    with cliente.stream("GET", f"/api/jobs/{com_fim.id}/stream") as r:
        corpo = "".join(r.iter_text())
    dados = json.loads(corpo.split("data: ", 1)[1].split("\n", 1)[0])
    assert dados["retomar_em"] == "2026-11-19T02:31:00+00:00"


def test_pausado_e_status_ativo(settings):
    with sessao() as s:
        s.add(Job(tipo="analise", status="pausado", etapa_atual="Pausado", log=""))
    with sessao() as s:
        jid = s.scalars(select(Job.id)).one()

    assert gerenciador.job_ativo_do_tipo("analise") == jid

    async def executor(prog, params):
        pass

    with pytest.raises(gerenciador.JobJaRodando):
        gerenciador.iniciar_job("analise", {}, executor)

    cliente = TestClient(_app_com_rotas())
    r = cliente.post(f"/api/jobs/{jid}/cancelar")
    assert r.status_code == 409 and "não está em execução" in r.json()["detail"]

    gerenciador.marcar_interrompidos()
    job = ler_job(jid)
    assert job.status == "erro" and "servidor foi reiniciado" in job.etapa_atual


def _app_com_rotas() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


def _job_no_banco() -> int:
    with sessao() as s:
        j = Job(tipo="analise", status="rodando", etapa_atual="Analisando contratos (1 de 3)", log="")
        s.add(j)
        s.flush()
        return j.id


async def _ceder(vezes: int = 20) -> None:
    for _ in range(vezes):
        await asyncio.sleep(0)


@pytest.mark.anyio
async def test_teto_de_pausas_por_contrato_vira_erro_do_contrato(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(2)
    claude = ClaudeFalso([("envelope_erro", MENSAGEM_JOB_3)] * (gerenciador.MAX_PAUSAS_POR_CONTRATO + 1) + ["ok"])
    monkeypatch.setattr(subprocess, "run", claude)

    jid = await rodar_analise(settings_job(settings, "cli"))

    assert gerenciador.MAX_PAUSAS_POR_CONTRATO == 6
    assert len(relogio.esperas) == 6
    job = ler_job(jid)
    assert job.status == "concluido" and job.erros == 1 and job.sucesso == 1
    a = analises()
    assert a[1].ultimo_erro == (
        "O Claude recusou por limite de uso 7 vezes seguidas; analise este contrato de novo mais tarde."
    )
    assert a[2].analisado_em is not None and a[2].ultimo_erro is None
    assert claude.chamadas == 8


@pytest.mark.anyio
async def test_api_429_com_retry_after_zero_espera_um_minuto(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(1)
    cliente = ClienteApiFalso(lambda: erro_api(anthropic.RateLimitError, 429, {"retry-after": "0"}), estouros=1)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar_analise(settings_job(settings, "api"))

    assert deltas(relogio) == [timedelta(minutes=1)]
    assert ler_job(jid).sucesso == 1


@pytest.mark.anyio
async def test_extensao_da_pausa_nao_libera_o_primeiro_antes_do_novo_fim(settings, monkeypatch):
    t0 = utc(2026, 11, 18, 20, 0)
    clock = {"agora": t0}
    monkeypatch.setattr(gerenciador, "agora", lambda: clock["agora"])
    liberar = asyncio.Event()
    esperas = []

    async def dormir(fim, evento):
        esperas.append(fim)
        await liberar.wait()
        if not evento.is_set():
            clock["agora"] = max(clock["agora"], fim)

    monkeypatch.setattr(gerenciador, "dormir_ate", dormir)
    prog = Progresso(_job_no_banco())
    saiu_em = []

    async def primeiro_contrato():
        await prog.pausar_por_limite(t0 + timedelta(minutes=10))
        saiu_em.append(clock["agora"])

    a = asyncio.create_task(primeiro_contrato())
    await _ceder()
    assert prog.fim_pausa == t0 + timedelta(minutes=11)

    b = asyncio.create_task(prog.pausar_por_limite(t0 + timedelta(minutes=60)))
    await _ceder()
    assert prog.fim_pausa == t0 + timedelta(minutes=61)
    job = ler_job(prog.job_id)
    assert job.retomar_em == t0 + timedelta(minutes=61)
    assert job.status == "pausado" and job.log.count("estendida") == 1

    liberar.set()
    await asyncio.gather(a, b)

    assert saiu_em and saiu_em[0] >= t0 + timedelta(minutes=61)
    assert prog.fim_pausa is None
    assert ler_job(prog.job_id).status == "rodando"
