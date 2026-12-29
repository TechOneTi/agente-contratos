import asyncio
import threading
from datetime import datetime, timedelta, timezone

import anthropic
import httpx
import pytest
from sqlalchemy import select

from app.ai import analisar as modulo
from app.ai import limite
from app.config import Settings, get_settings
from app.db import sessao
from app.jobs import gerenciador
from app.jobs.analise import executar_analise
from app.models import Analise, Anexo, Contrato, Job

UTC = timezone.utc
MSG_TETO = "O Claude recusou por limite de uso 7 vezes seguidas; analise este contrato de novo mais tarde."
T0 = datetime(2026, 11, 18, 20, 0, tzinfo=UTC)


def erro_api(classe, status: int, cabecalhos: dict | None = None):
    resposta = httpx.Response(status, headers=cabecalhos or {},
                              request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
    return classe("erro falso para o teste", response=resposta, body=None)


def _erro_429(cabecalho: str):
    resposta = httpx.Response(429, headers={"retry-after": cabecalho},
                              request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
    return anthropic.RateLimitError("erro falso", response=resposta, body=None)


def test_retry_after_com_5000_digitos_vira_pausa_com_teto():
    limite_ = limite.limite_da_api(_erro_429("1" * 5000), T0)
    assert limite_ is not None and limite_.retomar_em == T0 + limite.TETO_PAUSA


def test_retry_after_com_digito_sobrescrito_nao_quebra():
    from types import SimpleNamespace
    falso = SimpleNamespace(response=SimpleNamespace(headers={"retry-after": "\u00b2"}))
    assert limite._retry_after(falso, T0) is None


def test_retry_after_exatamente_o_teto_e_o_teto():
    assert limite.limite_da_api(_erro_429("86400"), T0).retomar_em == T0 + limite.TETO_PAUSA
    assert limite.limite_da_api(_erro_429("86401"), T0).retomar_em == T0 + limite.TETO_PAUSA


def test_retry_after_normal_nao_muda_com_o_clamp():
    assert limite.limite_da_api(_erro_429("120"), T0).retomar_em == T0 + timedelta(seconds=120)
    assert limite.limite_da_api(_erro_429("0"), T0).retomar_em == T0


@pytest.fixture
def relogio_fixo(monkeypatch):
    clock = {"t": T0}
    monkeypatch.setattr(gerenciador, "agora", lambda: clock["t"])
    monkeypatch.setattr(limite, "agora", lambda: clock["t"])
    return clock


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


def settings_job(settings, concorrencia: int) -> Settings:
    return Settings(_env_file=None, ai_mode="api", ai_concorrencia=concorrencia, db_path=settings.db_path,
                    claude_config_dir=str(settings.claude_config_path))


TEXTO_A = "TEXTO-A-do-contrato-um. Reajuste pelo IPCA."
TEXTO_B = "TEXTO-B-do-contrato-dois. Reajuste pelo IPCA."


def criar_contratos(n: int) -> None:
    textos = [TEXTO_A, TEXTO_B, "TEXTO-C-do-contrato-tres. Sigilo mutuo."]
    with sessao() as s:
        for i in range(1, n + 1):
            s.add(Contrato(agreement_header_id=i, agreement_number=f"C-{i}", end_date="2026-12-10", has_attachments=True))
            s.add(Anexo(attached_document_id=1000 + i, agreement_header_id=i, file_name=f"contrato-{i}.pdf",
                        download_status="baixado", texto_status="ok", texto_extraido=textos[i - 1],
                        oracle_creation_date="2025-01-01"))


async def rodar(settings_do_job, ref=None) -> int:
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


class _Mensagens:
    def __init__(self, cliente):
        self._cliente = cliente

    def create(self, **kw):
        return self._cliente.responder(kw)


class ClienteRoteiro:
    def __init__(self, roteiro: dict[str, list]):
        self.messages = _Mensagens(self)
        self.roteiro = {k: list(v) for k, v in roteiro.items()}
        self.chamadas = {k: 0 for k in roteiro}

    def responder(self, kw):
        texto = kw["messages"][-1]["content"]
        rotulo = "A" if "TEXTO-A" in texto else "B" if "TEXTO-B" in texto else "C"
        self.chamadas[rotulo] = self.chamadas.get(rotulo, 0) + 1
        fila = self.roteiro.get(rotulo) or []
        if fila:
            tipo, arg = fila.pop(0)
            if tipo == "429":
                raise erro_api(anthropic.RateLimitError, 429, {"retry-after": arg} if arg else None)
            if tipo == "500":
                raise erro_api(anthropic.APIStatusError, 500)
            if tipo == "esperar-500":
                evento, _ = arg
                evento.wait(timeout=10)
                raise erro_api(anthropic.APIStatusError, 500)
        out, _ = modulo._chamar_mock(kw["system"], kw["messages"], get_settings())
        return type("R", (), {"content": [type("T", (), {"type": "text", "text": out})()],
                              "stop_reason": "end_turn", "model": "api-falsa"})()


@pytest.mark.anyio
async def test_teto_continua_por_contrato_com_erro_comum_de_outro(settings, ia, relogio_fixo, monkeypatch):
    ia("api")
    criar_contratos(2)
    esperas = []

    async def dormir(fim, evento):
        esperas.append(fim)
        if not evento.is_set():
            relogio_fixo["t"] = max(relogio_fixo["t"], fim)

    monkeypatch.setattr(gerenciador, "dormir_ate", dormir)
    cliente = ClienteRoteiro({"A": [("429", "60")] * 7, "B": [("500", None)]})
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar(settings_job(settings, 2))

    job = ler_job(jid)
    assert job.status == "concluido" and job.erros == 2 and job.sucesso == 0, job.log
    assert len(esperas) == 6, esperas
    a = analises()
    assert a[1].ultimo_erro == MSG_TETO
    assert a[2].ultimo_erro == "Erro da API da Anthropic (HTTP 500)."
    assert cliente.chamadas["A"] == 7


@pytest.mark.anyio
async def test_erro_comum_de_outro_contrato_no_meio_da_pausa_nao_muda_o_fim_da_pausa(settings, ia, relogio_fixo, monkeypatch):
    ia("api")
    criar_contratos(2)
    pausou = threading.Event()
    estados = []
    esperas = []

    async def dormir(fim, evento):
        esperas.append(fim)
        if len(esperas) == 1:
            pausou.set()
            for i in range(50_000):
                if analises().get(2) is not None and analises()[2].ultimo_erro is not None:
                    break
                if i % 200 == 0:
                    await asyncio.sleep(0.01)
                else:
                    await asyncio.sleep(0)
            with sessao() as s:
                j = s.get(Job, ref["id"])
                estados.append({"status": j.status, "retomar_em": j.retomar_em})
        if not evento.is_set():
            relogio_fixo["t"] = max(relogio_fixo["t"], fim)

    ref = {}
    monkeypatch.setattr(gerenciador, "dormir_ate", dormir)
    cliente = ClienteRoteiro({"A": [("429", None)], "B": [("esperar-500", (pausou, None))]})
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda _s: cliente)

    jid = await rodar(settings_job(settings, 2), ref)

    assert estados, "B não falhou durante a pausa de A"
    assert estados[0]["status"] == "pausado"
    assert estados[0]["retomar_em"] == T0 + timedelta(minutes=5)
    job = ler_job(jid)
    assert job.status == "concluido" and job.sucesso == 1 and job.erros == 1, job.log
    assert analises()[1].ultimo_erro is None
    assert analises()[2].ultimo_erro == "Erro da API da Anthropic (HTTP 500)."
    assert job.log.count("análise pausada") == 1
