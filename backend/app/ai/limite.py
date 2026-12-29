from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.ai.erros import ErroAnalise

FUSO_PADRAO = "America/Sao_Paulo"
TETO_PAUSA = timedelta(hours=24)
TETO_PAUSA_COM_DATA = timedelta(days=7)

_LIMITE = re.compile(
    r"usage limit|hit your (?:\d{1,2}-hour |weekly |daily |session |opus |sonnet )?limit|rate limit|overloaded"
    r"|too many requests",
    re.IGNORECASE,
)
_HORARIO = re.compile(
    r"resets\s+(?:([A-Za-z]{3})\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b"
    r"(?:\s*\(([^)]{1,40})\))?",
    re.IGNORECASE,
)
_EPOCH = re.compile(r"usage limit reached\s*\|\s*(\d{10})\b", re.IGNORECASE)
_MESES = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def agora() -> datetime:
    return datetime.now(timezone.utc)


class ErroLimiteUso(ErroAnalise):
    def __init__(self, retomar_em: datetime | None):
        super().__init__(
            "Limite de uso do Claude atingido."
            if retomar_em is None
            else f"Limite de uso do Claude atingido; retoma às {hhmm_local(retomar_em)}."
        )
        self.retomar_em = retomar_em


def e_limite(texto: str) -> bool:
    return bool(_LIMITE.search(texto or ""))


def hhmm_local(instante_utc: datetime, fuso: str = FUSO_PADRAO) -> str:
    return instante_utc.astimezone(ZoneInfo(fuso)).strftime("%H:%M")


def _com_teto(instante: datetime, agora_: datetime, teto: timedelta = TETO_PAUSA) -> datetime:
    return min(instante, agora_ + teto)


def _zona(nome: str | None) -> ZoneInfo | None:
    if nome is None:
        return ZoneInfo(FUSO_PADRAO)
    try:
        return ZoneInfo(nome.strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _no_fuso(ano: int, mes: int, dia: int, alvo: time, zona: ZoneInfo) -> datetime | None:
    try:
        return datetime(ano, mes, dia, alvo.hour, alvo.minute, tzinfo=zona)
    except ValueError:
        return None


def horario_de_retomada(texto: str, agora_: datetime) -> datetime | None:
    m_epoch = _EPOCH.search(texto or "")
    if m_epoch:
        instante = datetime.fromtimestamp(int(m_epoch.group(1)), timezone.utc)
        return _com_teto(instante, agora_) if instante > agora_ else None

    m = _HORARIO.search(texto or "")
    if not m:
        return None
    mes_txt, dia_txt, hora, minuto, periodo, fuso_txt = m.groups()
    if not 1 <= int(hora) <= 12 or (minuto is not None and int(minuto) > 59):
        return None
    zona = _zona(fuso_txt)
    if zona is None:
        return None
    hora_24 = int(hora) % 12 + (12 if periodo.lower() == "pm" else 0)
    alvo = time(hora_24, int(minuto or 0))
    local = agora_.astimezone(zona)

    if mes_txt is None:
        candidato = datetime.combine(local.date(), alvo, tzinfo=zona)
        if candidato <= local:
            candidato = datetime.combine(local.date() + timedelta(days=1), alvo, tzinfo=zona)
    else:
        mes = _MESES.get(mes_txt.lower())
        if mes is None:
            return None
        candidato = _no_fuso(local.year, mes, int(dia_txt), alvo, zona)
        if candidato is None:
            return None
        if candidato <= local:
            candidato = _no_fuso(local.year + 1, mes, int(dia_txt), alvo, zona)
            if candidato is None:
                return None

    instante = candidato.astimezone(timezone.utc)
    teto = TETO_PAUSA if mes_txt is None else TETO_PAUSA_COM_DATA
    return _com_teto(instante, agora_, teto) if instante > agora_ else None


def limite_da_api(exc: Exception, agora_: datetime) -> ErroLimiteUso | None:
    import anthropic

    if isinstance(exc, anthropic.RateLimitError):
        return ErroLimiteUso(_retry_after(exc, agora_))
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code == 529:
        return ErroLimiteUso(None)
    return None


def _retry_after(exc: Exception, agora_: datetime) -> datetime | None:
    resposta = getattr(exc, "response", None)
    cabecalho = (resposta.headers.get("retry-after") or "").strip() if resposta is not None else ""
    if re.fullmatch(r"[0-9]+", cabecalho):
        teto = TETO_PAUSA.total_seconds()
        segundos = teto if len(cabecalho) > 12 else min(int(cabecalho), teto)
        return _com_teto(agora_ + timedelta(seconds=segundos), agora_)
    return None
