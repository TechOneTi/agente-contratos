import asyncio
import json
import subprocess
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
MENSAGEM_SEM_HORARIO = "You've hit your limit"
MENSAGEM_ERRO_COMUM = "texto de erro comum do modelo"
MSG_TETO = "O Claude recusou por limite de uso 7 vezes seguidas; analise este contrato de novo mais tarde."


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def erro_api(classe, status: int, cabecalhos: dict | None = None):
    resposta = httpx.Response(status, headers=cabecalhos or {},
                              request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
    return classe("erro falso para o teste", response=resposta, body=None)


AGORA_SP_1541 = utc(2026, 12, 15, 10, 0)


def test_virada_do_ano_jan_2_em_31_12_vai_para_o_ano_seguinte():
    assert limite.horario_de_retomada("resets Jan 2, 3pm (America/Sao_Paulo)", utc(2026, 12, 31, 20, 0)) == utc(2027, 1, 2, 18, 0)


def test_virada_do_ano_usa_o_ano_do_fuso_e_nao_o_do_utc():
    assert limite.horario_de_retomada("resets Dec 31, 11:59pm (America/Sao_Paulo)", utc(2027, 1, 1, 2, 0)) == utc(2027, 1, 1, 2, 59)


def test_data_a_10_dias_e_cortada_em_7_dias():
    assert limite.horario_de_retomada("resets Dec 25, 3pm (America/Sao_Paulo)", AGORA_SP_1541) == utc(2026, 12, 22, 10, 0)


def test_data_a_5_dias_nao_e_cortada():
    assert limite.horario_de_retomada("resets Dec 20, 3pm (America/Sao_Paulo)", AGORA_SP_1541) == utc(2026, 12, 20, 18, 0)


def test_mesmo_dia_e_mesma_hora_ja_passada_vai_para_o_ano_seguinte_cortado_em_7_dias():
    assert limite.horario_de_retomada("resets Dec 15, 7am (America/Sao_Paulo)", AGORA_SP_1541) == utc(2026, 12, 22, 10, 0)


def test_sem_data_mesmo_instante_vai_para_amanha_com_teto_de_24h():
    assert limite.horario_de_retomada("resets 7am (America/Sao_Paulo)", AGORA_SP_1541) == utc(2026, 12, 16, 10, 0)


def test_data_com_12am_e_meia_noite_local():
    assert limite.horario_de_retomada("resets Dec 16, 12am (America/Sao_Paulo)", AGORA_SP_1541) == utc(2026, 12, 16, 3, 0)


def test_mes_desconhecido_e_sem_horario():
    assert limite.horario_de_retomada("resets Foo 3, 3pm (America/Sao_Paulo)", AGORA_SP_1541) is None


def test_mes_com_quatro_letras_e_sem_horario_sem_excecao():
    assert limite.horario_de_retomada("resets Sept 3, 3pm (America/Sao_Paulo)", AGORA_SP_1541) is None


def test_data_inexistente_e_sem_horario():
    assert limite.horario_de_retomada("resets Feb 30, 3pm (America/Sao_Paulo)", AGORA_SP_1541) is None


def test_mes_em_maiusculas_e_aceito():
    assert limite.horario_de_retomada("RESETS DEC 16, 3PM (America/Sao_Paulo)", AGORA_SP_1541) == utc(2026, 12, 16, 18, 0)


@pytest.mark.parametrize(
    "texto",
    [
        "resets 3pm (../../etc/passwd)",
        "resets 3pm (/etc/localtime)",
        "resets 3pm (America)",
        "resets 3pm (Foo Bar)",
        "resets 3pm (" + "A" * 40 + ")",
        "resets 3pm ( )",
        "resets 3pm (America/Sao Paulo)",
    ],
)
def test_fuso_invalido_nao_levanta_e_nao_cai_em_sao_paulo(texto):
    assert limite.horario_de_retomada(texto, AGORA_SP_1541) is None


def test_fuso_com_espacos_nas_bordas_e_aceito():
    assert limite.horario_de_retomada("resets 11:30pm ( America/New_York )", utc(2026, 11, 18, 20, 0)) == utc(2026, 11, 19, 4, 30)


def test_utc_entre_parenteses_vale():
    assert limite.horario_de_retomada("resets 11:30pm (UTC)", utc(2026, 11, 18, 20, 0)) == utc(2026, 11, 18, 23, 30)


def test_epoch_igual_ao_agora_e_sem_horario():
    agora = datetime.fromtimestamp(1763520000, UTC)
    assert limite.horario_de_retomada("Claude AI usage limit reached|1763520000", agora) is None


@pytest.mark.parametrize("texto", ["hit your weekly limit", "hit your Opus limit", "You've hit your limit",
                                   "Too many requests", "overloaded", "rate limit exceeded"])
def test_variantes_de_limite_da_spec_sao_reconhecidas(texto):
    assert limite.e_limite(texto)


@pytest.mark.parametrize("texto", ["limit reached", "context limit reached", "token limit", "prompt is too long",
                                   "Maximum output token limit", "Invalid API key"])
def test_textos_fora_da_lista_da_spec_nao_sao_limite(texto):
    assert not limite.e_limite(texto)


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
            texto, _ = modulo._chamar_mock(INSTRUCOES, [{"role": "user", "content": kw["input"]}], get_settings())
            return SimpleNamespace(stdout=envelope(texto), stderr="", returncode=0)
        _, texto = acao
        return SimpleNamespace(stdout=envelope_de_erro(texto), stderr="", returncode=1)


class _Mensagens:
    def __init__(self, cliente):
        self._cliente = cliente

    def create(self, **kw):
        return self._cliente.responder(kw)


class ClientePorContrato:
    def __init__(self, limites: dict[str, int], retry_after: str = "60", relogio=None):
        self.messages = _Mensagens(self)
        self.restantes = dict(limites)
        self.retry_after = retry_after
        self.relogio = relogio
        self.chamadas_em: list[tuple[str, datetime]] = []

    def responder(self, kw):
        texto_msg = kw["messages"][-1]["content"] if isinstance(kw["messages"][-1]["content"], str) else ""
        rotulo = next((r for r in self.restantes if r in texto_msg), None)
        if self.relogio is not None:
            self.chamadas_em.append((rotulo or "?", self.relogio.t))
        if rotulo is not None and self.restantes[rotulo] > 0:
            self.restantes[rotulo] -= 1
            resposta = httpx.Response(429, headers={"retry-after": self.retry_after},
                                      request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
            raise anthropic.RateLimitError("erro falso", response=resposta, body=None)
        out, _ = modulo._chamar_mock(kw["system"], kw["messages"], get_settings())
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=out)], stop_reason="end_turn",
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


def criar_contratos(n: int, textos: list[str] | None = None) -> None:
    with sessao() as s:
        for i in range(1, n + 1):
            texto = textos[i - 1] if textos else f"Reajuste pelo IPCA do contrato número {i}. Sigilo mútuo."
            s.add(Contrato(agreement_header_id=i, agreement_number=f"C-{i}", end_date="2026-12-10", has_attachments=True))
            s.add(Anexo(attached_document_id=1000 + i, agreement_header_id=i, file_name=f"contrato-{i}.pdf",
                        download_status="baixado", texto_status="ok", texto_extraido=texto,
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
async def test_teto_com_contratos_em_paralelo_e_por_contrato(settings, ia, relogio, monkeypatch):
    ia("api")
    textos = ["TEXTO-A-do-contrato-um. Reajuste pelo IPCA.", "TEXTO-B-do-contrato-dois. Reajuste pelo IPCA."]
    criar_contratos(2, textos)
    cliente = ClientePorContrato({"TEXTO-A": 6, "TEXTO-B": 6}, relogio=relogio)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar_analise(settings_job(settings, "api", concorrencia=2))

    job = ler_job(jid)
    assert job.status == "concluido" and job.sucesso == 2 and job.erros == 0, job.log
    assert len(relogio.esperas) == 12
    assert all(a.ultimo_erro is None for a in analises().values())


@pytest.mark.anyio
async def test_teto_com_contratos_em_paralelo_7_cada_um_vira_erro_de_cada_um(settings, ia, relogio, monkeypatch):
    ia("api")
    textos = ["TEXTO-A-do-contrato-um. Reajuste pelo IPCA.", "TEXTO-B-do-contrato-dois. Reajuste pelo IPCA."]
    criar_contratos(2, textos)
    cliente = ClientePorContrato({"TEXTO-A": 7, "TEXTO-B": 7}, relogio=relogio)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar_analise(settings_job(settings, "api", concorrencia=2))

    job = ler_job(jid)
    assert job.status == "concluido" and job.erros == 2 and job.sucesso == 0, job.log
    assert len(relogio.esperas) == 12
    a = analises()
    assert a[1].ultimo_erro == MSG_TETO and a[2].ultimo_erro == MSG_TETO


@pytest.mark.anyio
async def test_erro_comum_depois_de_pausas_sem_horario_zera_a_escalada(settings, ia, relogio, monkeypatch):
    ia("cli")
    criar_contratos(2)
    claude = ClaudeFalso([("envelope_erro", MENSAGEM_SEM_HORARIO), ("envelope_erro", MENSAGEM_ERRO_COMUM),
                          ("envelope_erro", MENSAGEM_SEM_HORARIO), "ok"])
    monkeypatch.setattr(subprocess, "run", claude)

    jid = await rodar_analise(settings_job(settings, "cli"))

    job = ler_job(jid)
    assert job.erros == 1 and job.sucesso == 1
    assert deltas(relogio) == [timedelta(minutes=5), timedelta(minutes=5)], deltas(relogio)


def test_erro_comum_nao_mexe_em_pausa_nenhuma_no_progresso(settings):
    prog = Progresso(_job_no_banco(settings))
    prog.pausas_sem_horario = 2
    prog.item_erro()
    assert prog.fim_pausa is None and prog.pausas_sem_horario == 2


def _job_no_banco(settings) -> int:
    with sessao() as s:
        j = Job(tipo="analise", status="rodando", etapa_atual="Analisando", log="")
        s.add(j)
        s.flush()
        return j.id


@pytest.mark.anyio
async def test_extensao_da_pausa_grava_retomar_em_etapa_e_nao_reenvia_antes(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(2, ["TEXTO-A-do-contrato-um. Reajuste pelo IPCA.", "TEXTO-B-do-contrato-dois. Reajuste pelo IPCA."])
    cliente = _ClienteRetryAfterSequencial([120, 3600], relogio)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)
    ref, no_meio = {}, []
    fim_esperado = utc(2026, 11, 18, 21, 1)

    liberar = asyncio.Event()
    chamadas_dormir = []

    async def dormir(fim, evento):
        chamadas_dormir.append(fim)
        if len(chamadas_dormir) == 2:
            no_meio.append(estado_do_job(ref["id"]))
            liberar.set()
        await liberar.wait()
        if not evento.is_set():
            relogio.t = max(relogio.t, fim)

    monkeypatch.setattr(gerenciador, "dormir_ate", dormir)
    jid = await rodar_analise(settings_job(settings, "api", concorrencia=2), ref)

    assert no_meio, "a extensão não aconteceu"
    assert no_meio[0]["status"] == "pausado"
    assert no_meio[0]["retomar_em"] == fim_esperado
    assert "retoma às 18:01" in no_meio[0]["etapa"]
    assert cliente.chamadas_em and all(quando >= fim_esperado for _, quando in cliente.chamadas_em[2:])
    job = ler_job(jid)
    assert job.status == "concluido" and job.sucesso == 2 and job.erros == 0, job.log
    assert "pausa estendida" in job.log


@pytest.mark.anyio
async def test_cancelar_durante_pausa_estendida_termina_cancelado(settings, ia, relogio, monkeypatch):
    ia("api")
    criar_contratos(2, ["TEXTO-A-do-contrato-um. Reajuste pelo IPCA.", "TEXTO-B-do-contrato-dois. Reajuste pelo IPCA."])
    cliente = _ClienteRetryAfterSequencial([120, 3600], relogio)
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)
    ref, estado = {}, []
    chamadas_dormir = []

    async def dormir(fim, evento):
        chamadas_dormir.append(fim)
        if len(chamadas_dormir) == 2:
            estado.append(estado_do_job(ref["id"]))
            gerenciador.cancelar_job(ref["id"])
        for _ in range(100_000):
            if evento.is_set():
                return
            await asyncio.sleep(0)

    monkeypatch.setattr(gerenciador, "dormir_ate", dormir)
    jid = await rodar_analise(settings_job(settings, "api", concorrencia=2), ref)

    assert estado and estado[0]["retomar_em"] == utc(2026, 11, 18, 21, 1)
    assert ler_job(jid).status == "cancelado"
    a = analises()
    assert a.get(1) is None or a[1].ultimo_erro is None
    assert a.get(2) is None or a[2].ultimo_erro is None
    assert cliente.chamadas_em and len(cliente.chamadas_em) == 2


class _ClienteRetryAfterSequencial:
    def __init__(self, retry_afters: list[int], relogio: Relogio):
        self.messages = _Mensagens(self)
        self.retry_afters = list(retry_afters)
        self.relogio = relogio
        self.chamadas_em: list[tuple[str, datetime]] = []

    def responder(self, kw):
        self.chamadas_em.append(("?", self.relogio.t))
        if self.retry_afters:
            segundos = self.retry_afters.pop(0)
            resposta = httpx.Response(429, headers={"retry-after": str(segundos)},
                                      request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
            raise anthropic.RateLimitError("erro falso", response=resposta, body=None)
        out, _ = modulo._chamar_mock(kw["system"], kw["messages"], get_settings())
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=out)], stop_reason="end_turn",
                               model="api-falsa")
