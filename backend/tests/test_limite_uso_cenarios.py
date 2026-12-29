import asyncio
import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import anthropic
import httpx
import pytest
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


def test_12am_com_job_ainda_no_dia_anterior_em_sp():
    agora = utc(2026, 11, 19, 2, 59)
    assert limite.horario_de_retomada("resets 12am (America/Sao_Paulo)", agora) == utc(2026, 11, 19, 3, 0)


def test_12am_exatamente_na_meia_noite_vai_para_o_dia_seguinte():
    agora = utc(2026, 11, 19, 3, 0)
    assert limite.horario_de_retomada("resets 12am (America/Sao_Paulo)", agora) == utc(2026, 11, 20, 3, 0)


def test_1159pm_perto_da_meia_noite():
    agora = utc(2026, 11, 19, 2, 0)
    assert limite.horario_de_retomada("resets 11:59pm (America/Sao_Paulo)", agora) == utc(2026, 11, 19, 2, 59)


def test_data_dec_16_3pm_respeita_o_dia_informado():
    agora = utc(2026, 12, 15, 10, 0)
    assert limite.horario_de_retomada("resets Dec 16, 3pm (America/Sao_Paulo)", agora) == utc(2026, 12, 16, 18, 0)


def test_data_sem_virgula_respeita_o_dia_informado():
    agora = utc(2026, 12, 15, 10, 0)
    assert limite.horario_de_retomada("resets Dec 16 3pm (America/Sao_Paulo)", agora) == utc(2026, 12, 16, 18, 0)


def test_fuso_entre_parenteses_nao_reconhecido_nao_vira_sao_paulo_em_silencio():
    agora = utc(2026, 11, 18, 20, 0)
    assert limite.horario_de_retomada("resets 11:30pm (UTC)", agora) in (None, utc(2026, 11, 18, 23, 30))


@pytest.mark.parametrize(
    "texto",
    [
        "Prompt is too long: context limit reached",
        "Maximum token limit reached for this request",
        "token limit",
        "context limit",
        "Prompt is too long",
    ],
)
def test_texto_comum_com_limit_nao_e_limite_de_uso(texto):
    assert not limite.e_limite(texto), f"falso positivo: {texto!r}"


class Relogio:
    def __init__(self, agora: datetime):
        self.t = agora
        self.esperas: list[tuple[datetime, datetime]] = []

    def agora(self) -> datetime:
        return self.t

    async def dormir_ate(self, fim, evento):
        self.esperas.append((self.t, fim))
        if evento.is_set():
            return
        self.t = max(self.t, fim)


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


def envelope_de_erro(texto: str, subtipo: str = "error_during_execution") -> str:
    return json.dumps({"type": "result", "subtype": subtipo, "is_error": True, "result": texto})


class ClaudeFalso:
    def __init__(self, roteiro=(), ao_chamar=None):
        self.roteiro = list(roteiro)
        self.chamadas = 0
        self.ao_chamar = ao_chamar

    def __call__(self, cmd, **kw):
        if cmd[1:] == ["--help"]:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        self.chamadas += 1
        if self.ao_chamar:
            self.ao_chamar(self.chamadas)
        acao = self.roteiro.pop(0) if self.roteiro else "ok"
        if acao == "ok":
            texto, _ = modulo._chamar_mock(INSTRUCOES, [{"role": "user", "content": kw["input"]}], get_settings())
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
        self.chamadas = 0

    def responder(self, kw):
        self.chamadas += 1
        if self.chamadas <= self._estouros:
            raise self._erro_fabrica()
        texto, _ = modulo._chamar_mock(kw["system"], kw["messages"], get_settings())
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


def deltas(relogio: Relogio) -> list[timedelta]:
    return [fim - quando for quando, fim in relogio.esperas]


@pytest.mark.anyio
async def test_epoch_antigo_nao_vira_retentativa_sem_espera(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(1)
    roteiro = [("envelope_erro", "Claude AI usage limit reached|1600000000")] * 3 + ["ok"]
    claude = ClaudeFalso(roteiro)
    monkeypatch.setattr(subprocess, "run", claude)

    jid = await rodar_analise(settings_job(settings, "cli"))

    assert all(fim > quando for quando, fim in relogio.esperas), deltas(relogio)
    assert ler_job(jid).status == "concluido"


@pytest.mark.anyio
async def test_falso_positivo_context_limit_pausa_sem_fim(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(1)
    claude = ClaudeFalso([("envelope_erro", "Prompt is too long: context limit reached")] * 30 + ["ok"])
    monkeypatch.setattr(subprocess, "run", claude)

    jid = await rodar_analise(settings_job(settings, "cli"))

    assert deltas(relogio) == []
    job = ler_job(jid)
    assert job.erros == 1 and analises()[1].ultimo_erro is not None
    assert "Limite de uso do Claude" not in (job.log or "")


@pytest.mark.anyio
async def test_segredo_depois_da_frase_de_limite_nao_vai_para_log(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(1)
    texto = f"{MENSAGEM_JOB_3}. Trecho: {TEXTO_SECRETO}"
    monkeypatch.setattr(subprocess, "run", ClaudeFalso([("envelope_erro", texto), "ok"]))

    jid = await rodar_analise(settings_job(settings, "cli"))

    job = ler_job(jid)
    assert TEXTO_SECRETO not in (job.log or "") and TEXTO_SECRETO not in (job.etapa_atual or "")
    assert job.status == "concluido" and job.erros == 0


@pytest.mark.anyio
async def test_erro_de_limite_na_segunda_tentativa_pausa_de_novo(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(1)
    monkeypatch.setattr(subprocess, "run", ClaudeFalso([("envelope_erro", MENSAGEM_JOB_3)] * 2 + ["ok"]))

    jid = await rodar_analise(settings_job(settings, "cli"))

    assert len(relogio.esperas) == 2
    job = ler_job(jid)
    assert job.status == "concluido" and job.sucesso == 1 and job.erros == 0
    assert analises()[1].ultimo_erro is None


@pytest.mark.anyio
async def test_erro_comum_antes_do_limite_fica_so_no_contrato_certo(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(2)
    monkeypatch.setattr(subprocess, "run", ClaudeFalso([("envelope_erro", "texto " + TEXTO_SECRETO), ("envelope_erro", MENSAGEM_JOB_3), "ok"]))

    jid = await rodar_analise(settings_job(settings, "cli"))

    job = ler_job(jid)
    assert job.erros == 1 and job.sucesso == 1 and job.status == "concluido"
    a = analises()
    assert a[1].ultimo_erro == "O Claude Code devolveu erro (error_during_execution)."
    assert a[2].ultimo_erro is None
    assert TEXTO_SECRETO not in (a[1].ultimo_erro or "") and TEXTO_SECRETO not in job.log


@pytest.mark.anyio
async def test_cancelar_antes_do_limite_chegar_termina_cancelado(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(3)
    ref = {}

    def cancela_na_primeira(n):
        if n == 1:
            gerenciador.cancelar_job(ref["id"])

    claude = ClaudeFalso([("envelope_erro", MENSAGEM_JOB_3)], ao_chamar=cancela_na_primeira)
    monkeypatch.setattr(subprocess, "run", claude)

    jid = await rodar_analise(settings_job(settings, "cli"), ref)

    assert ler_job(jid).status == "cancelado"
    assert claude.chamadas == 1
    assert analises().get(1) is None or analises()[1].ultimo_erro is None


@pytest.mark.anyio
async def test_api_429_sem_retry_after_pausa_cinco_minutos(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(1)
    cliente = ClienteApiFalso(lambda: erro_api(anthropic.RateLimitError, 429), estouros=1)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar_analise(settings_job(settings, "api"))

    assert deltas(relogio) == [timedelta(minutes=5)]
    assert ler_job(jid).sucesso == 1


@pytest.mark.anyio
async def test_api_500_continua_erro_comum_sem_pausa(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(1)
    cliente = ClienteApiFalso(lambda: erro_api(anthropic.APIStatusError, 500), estouros=1)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar_analise(settings_job(settings, "api"))

    assert relogio.esperas == []
    job = ler_job(jid)
    assert job.erros == 1 and job.sucesso == 0
    assert analises()[1].ultimo_erro == "Erro da API da Anthropic (HTTP 500)."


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
async def test_segundo_limite_no_meio_da_pausa_junta_se_a_ela(settings, monkeypatch):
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

    a = asyncio.create_task(prog.pausar_por_limite(t0 + timedelta(minutes=10)))
    await _ceder()
    assert prog.fim_pausa == t0 + timedelta(minutes=11)
    clock["agora"] = t0 + timedelta(minutes=5)
    b = asyncio.create_task(prog.pausar_por_limite(t0 + timedelta(minutes=60)))
    await _ceder()
    liberar.set()
    await asyncio.gather(a, b)

    assert esperas[0] == t0 + timedelta(minutes=11)
    assert all(e == t0 + timedelta(minutes=61) for e in esperas[1:]) and len(esperas) >= 2
    assert clock["agora"] == t0 + timedelta(minutes=61)
    job = ler_job(prog.job_id)
    assert job.log.count("análise pausada") == 1
    assert job.log.count("pausa estendida") == 1
    assert job.log.count("Retomando a análise") == 1
    assert prog.fim_pausa is None and job.status == "rodando"


@pytest.mark.anyio
async def test_etapa_pausado_nao_some_com_item_concluido_na_pausa(settings, monkeypatch):
    t0 = utc(2026, 11, 18, 20, 0)
    clock = {"agora": t0}
    monkeypatch.setattr(gerenciador, "agora", lambda: clock["agora"])
    liberar = asyncio.Event()
    ao_estar_pausado = {}

    async def dormir(fim, evento):
        ao_estar_pausado["etapa_no_banco"] = ler_job(prog.job_id).etapa_atual
        await liberar.wait()
        if not evento.is_set():
            clock["agora"] = max(clock["agora"], fim)

    monkeypatch.setattr(gerenciador, "dormir_ate", dormir)
    prog = Progresso(_job_no_banco())

    a = asyncio.create_task(prog.pausar_por_limite(t0 + timedelta(minutes=10)))
    await _ceder()
    assert ao_estar_pausado["etapa_no_banco"].startswith("Pausado: limite de uso do Claude, retoma às")
    prog.item_ok()
    prog.etapa("Analisando contratos (2 de 3)")
    await _ceder()
    assert ler_job(prog.job_id).etapa_atual.startswith("Pausado")
    assert ler_job(prog.job_id).status == "pausado"
    liberar.set()
    await a
    assert ler_job(prog.job_id).etapa_atual == "Analisando contratos (2 de 3)"
    assert ler_job(prog.job_id).status == "rodando"


@pytest.mark.anyio
async def test_cancelar_na_pausa_com_espera_real_nao_dorme(settings, monkeypatch):
    monkeypatch.setattr(gerenciador, "agora", lambda: utc(2026, 11, 18, 20, 0))
    prog = Progresso(_job_no_banco())
    inicio = time.monotonic()

    async def cancelar_depois():
        await _ceder()
        prog.cancelar_evento.set()

    t = asyncio.create_task(cancelar_depois())
    await prog.pausar_por_limite(utc(2026, 11, 19, 2, 30))
    await t
    assert time.monotonic() - inicio < 5
    assert prog.fim_pausa is None


@pytest.mark.anyio
async def test_dormir_ate_real_retorna_quando_cancelado(monkeypatch):
    evento = asyncio.Event()
    fim = datetime.now(UTC) + timedelta(hours=3)
    inicio = time.monotonic()

    async def cancelar():
        await _ceder()
        evento.set()

    t = asyncio.create_task(cancelar())
    await gerenciador.dormir_ate(fim, evento)
    await t
    assert time.monotonic() - inicio < 5


def test_migracao_adiciona_retomar_em_em_banco_antigo(settings):
    from sqlalchemy import text

    from app.db import init_db

    with sessao() as s:
        s.add(Job(tipo="analise", status="concluido", etapa_atual="Concluído", log="antigo"))
    with sessao() as s:
        s.execute(text("ALTER TABLE jobs DROP COLUMN retomar_em"))
    init_db(settings.db_file_path)
    with sessao() as s:
        colunas = {linha[1] for linha in s.execute(text("PRAGMA table_info(jobs)"))}
        antigo = s.scalars(select(Job)).one()
    assert "retomar_em" in colunas
    assert antigo.log == "antigo" and antigo.retomar_em is None
