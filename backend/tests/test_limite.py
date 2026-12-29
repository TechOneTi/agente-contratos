from datetime import datetime, timedelta, timezone

import anthropic
import httpx
import pytest

from app.ai import limite
from app.ai.analisar import ErroAnalise
from app.ai.limite import (
    FUSO_PADRAO, TETO_PAUSA, ErroLimiteUso, e_limite, hhmm_local, horario_de_retomada, limite_da_api,
)

UTC = timezone.utc
MENSAGEM_JOB_3 = "You've hit your 5-hour limit · resets 11:30pm (America/Sao_Paulo)"


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def erro_api(classe, status: int, cabecalhos: dict | None = None):
    resposta = httpx.Response(status, headers=cabecalhos or {},
                              request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
    return classe("erro falso para o teste", response=resposta, body=None)


def test_mensagem_real_do_job_3():
    agora = utc(2026, 11, 18, 20, 0)
    assert e_limite(MENSAGEM_JOB_3)
    assert horario_de_retomada(MENSAGEM_JOB_3, agora) == utc(2026, 11, 19, 2, 30)


def test_horario_ja_passou_vai_para_amanha():
    assert horario_de_retomada("resets 11:30pm (America/Sao_Paulo)", utc(2026, 11, 19, 3, 0)) == utc(2026, 11, 20, 2, 30)
    assert horario_de_retomada("resets 1am (America/Sao_Paulo)", utc(2026, 11, 18, 20, 0)) == utc(2026, 11, 19, 4, 0)


def test_sem_minutos_e_am():
    assert horario_de_retomada("resets 3am (America/Sao_Paulo)", utc(2026, 11, 18, 20, 0)) == utc(2026, 11, 19, 6, 0)


def test_meio_dia_e_meia_noite():
    agora = utc(2026, 11, 18, 20, 0)
    assert horario_de_retomada("resets 12pm (America/Sao_Paulo)", agora) == utc(2026, 11, 19, 15, 0)
    assert horario_de_retomada("resets 12am (America/Sao_Paulo)", agora) == utc(2026, 11, 19, 3, 0)


def test_sem_fuso_usa_sao_paulo():
    assert FUSO_PADRAO == "America/Sao_Paulo"
    assert horario_de_retomada("resets 11pm", utc(2026, 11, 18, 20, 0)) == utc(2026, 11, 19, 2, 0)


def test_outro_fuso():
    agora = utc(2026, 11, 18, 20, 0)
    assert horario_de_retomada("resets 11:30pm (America/New_York)", agora) == utc(2026, 11, 19, 4, 30)


def test_formato_antigo_epoch():
    instante = datetime.fromtimestamp(1763520000, UTC)
    texto = "Claude AI usage limit reached|1763520000"
    assert e_limite(texto)
    assert horario_de_retomada(texto, instante - timedelta(hours=1)) == instante


def test_sem_horario():
    texto = "usage limit reached"
    assert e_limite(texto)
    assert horario_de_retomada(texto, utc(2026, 11, 18, 20, 0)) is None


def test_teto_de_24h():
    agora = utc(2026, 11, 18, 20, 0)
    tres_dias = int((agora + timedelta(days=3)).timestamp())
    assert TETO_PAUSA == timedelta(hours=24)
    assert horario_de_retomada(f"Claude AI usage limit reached|{tres_dias}", agora) == agora + TETO_PAUSA


def test_erro_comum_nao_e_limite():
    for texto in ["Invalid API key", "timeout", "Not logged in · Please run /login", "Connection reset by peer", ""]:
        assert not e_limite(texto), texto


def test_api_429_com_retry_after():
    agora = utc(2026, 11, 18, 20, 0)
    erro = erro_api(anthropic.RateLimitError, 429, {"retry-after": "120"})
    limite = limite_da_api(erro, agora)
    assert isinstance(limite, ErroLimiteUso)
    assert limite.retomar_em == agora + timedelta(seconds=120)


def test_api_429_sem_retry_after_nao_tem_horario():
    limite = limite_da_api(erro_api(anthropic.RateLimitError, 429), utc(2026, 11, 18, 20, 0))
    assert isinstance(limite, ErroLimiteUso) and limite.retomar_em is None


def test_api_529_sobrecarga():
    agora = utc(2026, 11, 18, 20, 0)
    limite = limite_da_api(erro_api(anthropic.APIStatusError, 529), agora)
    assert isinstance(limite, ErroLimiteUso) and limite.retomar_em is None
    assert limite_da_api(erro_api(anthropic.APIStatusError, 500), agora) is None


def test_erro_limite_e_erro_analise_com_mensagem_de_horario():
    erro = ErroLimiteUso(utc(2026, 11, 19, 2, 31))
    assert isinstance(erro, ErroAnalise)
    assert erro.retomar_em == utc(2026, 11, 19, 2, 31)
    assert "retoma às 23:31" in str(erro)
    assert "retoma" not in str(ErroLimiteUso(None))


def test_hhmm_local_usa_sao_paulo():
    assert hhmm_local(utc(2026, 11, 19, 2, 31)) == "23:31"


def test_data_que_ja_passou_no_ano_vai_para_o_ano_seguinte():
    assert horario_de_retomada("resets Jan 1, 1am (America/Sao_Paulo)", utc(2026, 12, 31, 10, 0)) == utc(2027, 1, 1, 4, 0)


def test_data_explicita_a_10_dias_e_cortada_em_7_dias():
    agora = utc(2026, 12, 15, 10, 0)
    assert limite.TETO_PAUSA_COM_DATA == timedelta(days=7)
    assert horario_de_retomada("resets Dec 25, 3pm (America/Sao_Paulo)", agora) == agora + timedelta(days=7)


def test_data_explicita_dentro_de_7_dias_nao_e_cortada():
    assert horario_de_retomada("resets Dec 16, 3pm (America/Sao_Paulo)", utc(2026, 12, 15, 10, 0)) == utc(2026, 12, 16, 18, 0)


def test_sem_data_continua_teto_de_24h():
    agora = utc(2026, 12, 15, 10, 0)
    assert horario_de_retomada("resets 3pm (America/Sao_Paulo)", agora) - agora <= limite.TETO_PAUSA


def test_mes_desconhecido_sem_horario():
    assert horario_de_retomada("resets Foo 16, 3pm (America/Sao_Paulo)", utc(2026, 12, 15, 10, 0)) is None


def test_data_inexistente_sem_horario():
    assert horario_de_retomada("resets Feb 30, 3pm (America/Sao_Paulo)", utc(2026, 12, 15, 10, 0)) is None


def test_fuso_desconhecido_nao_cai_em_sao_paulo():
    agora = utc(2026, 11, 18, 20, 0)
    assert horario_de_retomada("resets 11:30pm (Mars/Olympus)", agora) is None
    assert horario_de_retomada("resets 11:30pm (xx yy)", agora) is None


def test_utc_entre_parenteses_vale():
    assert horario_de_retomada("resets 11:30pm (UTC)", utc(2026, 11, 18, 20, 0)) == utc(2026, 11, 18, 23, 30)


def test_epoch_no_passado_sem_horario():
    assert horario_de_retomada("Claude AI usage limit reached|1600000000", utc(2026, 11, 18, 20, 0)) is None


@pytest.mark.parametrize(
    "texto",
    ["You've hit your limit", "You've hit your weekly limit", "You've hit your 5-hour limit",
     "Rate limit exceeded", "The model is overloaded", "Too many requests", "Claude AI usage limit reached|1763520000"],
)
def test_variantes_reais_de_limite_sao_reconhecidas(texto):
    assert limite.e_limite(texto), texto


@pytest.mark.parametrize("texto", ["limit reached", "Request limit reached for this model", "context limit reached"])
def test_limit_reached_sozinho_nao_e_limite(texto):
    assert not limite.e_limite(texto), texto


def test_api_429_com_retry_after_zero_vira_agora():
    agora = utc(2026, 11, 18, 20, 0)
    erro = limite_da_api(erro_api(anthropic.RateLimitError, 429, {"retry-after": "0"}), agora)
    assert isinstance(erro, ErroLimiteUso) and erro.retomar_em == agora
