from datetime import datetime, timedelta, timezone

import anthropic
import httpx

from app.ai import limite

UTC = timezone.utc


def _erro_429(retry_after: str):
    resposta = httpx.Response(429, headers={"retry-after": retry_after},
                              request=httpx.Request("POST", "https://api.teste.invalid/v1/messages"))
    return anthropic.RateLimitError("erro falso", response=resposta, body=None)


def test_retry_after_grande_demais_vira_pausa_com_teto_e_nao_estoura():
    agora = datetime(2026, 11, 18, 20, 0, tzinfo=UTC)
    limite_ = limite.limite_da_api(_erro_429("1000000000000"), agora)
    assert limite_ is not None and limite_.retomar_em == agora + limite.TETO_PAUSA


def test_retry_after_maior_que_o_limite_do_timedelta_nao_estoura():
    agora = datetime(2026, 11, 18, 20, 0, tzinfo=UTC)
    limite_ = limite.limite_da_api(_erro_429("99999999999999999999"), agora)
    assert limite_ is not None and limite_.retomar_em == agora + limite.TETO_PAUSA


def test_retry_after_negativo_ou_com_sinal_nao_e_horario():
    agora = datetime(2026, 11, 18, 20, 0, tzinfo=UTC)
    for cabecalho in ["-5", "+60", "1.5", "Wed, 21 Oct 2015 07:28:00 GMT"]:
        limite_ = limite.limite_da_api(_erro_429(cabecalho), agora)
        assert limite_ is not None and limite_.retomar_em is None, cabecalho
