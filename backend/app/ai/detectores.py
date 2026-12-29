from __future__ import annotations

import bisect
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Callable

from app.ai.esquema import INDICES, TIPOS_VIGENCIA

CAMPOS = ("indice", "sem_reajuste", "confidencialidade", "lgpd", "vigencia")
FORCAS = ("forte", "fraca")

JANELA_REAJUSTE = 150
JANELA_PERCENTUAL = 60
JANELA_PRAZO = 60


@dataclass(frozen=True)
class Candidato:
    campo: str
    valor: str
    forca: str
    documento: str
    pagina: int
    inicio: int
    fim: int
    data: str | None = None
    meses: int | None = None
    percentual: float | None = None


@lru_cache(maxsize=4096)
def _dobrar_caractere(caractere: str) -> str:
    base = unicodedata.normalize("NFD", caractere)[0]
    if unicodedata.combining(base):
        return " "
    minuscula = base.lower()
    return minuscula if len(minuscula) == 1 else base


def dobrar(texto: str) -> str:
    return "".join(_dobrar_caractere(caractere) for caractere in texto)


_MESES = {"janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
          "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12}

_DATA_MOLDE = (
    r"(?<!\d)(?:(?P<dd__S__>\d{1,2})(?P<sep__S__>[/.-])(?P<mm__S__>\d{1,2})(?P=sep__S__)(?P<aa__S__>\d{4})(?!\d)"
    r"|(?P<ed__S__>primeiro|1\s{0,3}[º°o]|\d{1,2})\s+de\s+(?P<em__S__>" + "|".join(_MESES) + r")\s+de\s+"
    r"(?P<ea__S__>\d{4})(?!\d))"
)


def _data_regex(sufixo: str = "") -> str:
    return _DATA_MOLDE.replace("__S__", sufixo)


_DATA = _data_regex()


def _data_iso(m: re.Match, sufixo: str = "") -> str | None:
    if m.group("dd" + sufixo) is not None:
        dia, mes, ano = int(m.group("dd" + sufixo)), int(m.group("mm" + sufixo)), int(m.group("aa" + sufixo))
    else:
        bruto = m.group("ed" + sufixo)
        dia = int(bruto) if bruto.isdigit() else 1
        mes = _MESES[m.group("em" + sufixo)]
        ano = int(m.group("ea" + sufixo))
    try:
        return date(ano, mes, dia).isoformat()
    except ValueError:
        return None


_NUMEROS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7,
            "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "dezoito": 18, "vinte e quatro": 24,
            "trinta": 30, "trinta e seis": 36, "quarenta e oito": 48, "sessenta": 60}
_NUM = r"\d{1,3}|" + "|".join(
    sorted((chave.replace(" ", r"\s+") for chave in _NUMEROS), key=lambda s: -len(s)))


def _numero(texto: str) -> int:
    return int(texto) if texto.isdigit() else _NUMEROS[" ".join(texto.split())]


_S = r"\s{0,3}[-–/]?\s{0,3}"
_PALAVRAS_REAJUSTE = re.compile(r"reajust|corrig|correcao|atualiza|indice")
_ANUAL = re.compile(r"ao ano|anual|anualmente")
_CONTEXTO_VIGENCIA = re.compile(r"vigencia|vigora|contrato")
_RE_SIGILO_ESPECIAL = re.compile(r"sigilo (?:bancario|fiscal|telefonico)")
_RE_LEI_ANTES = re.compile(r"\blei\b")
_RE_ANO_LEI = re.compile(r"\s{0,3}/\s{0,3}2018(?!\d)")


def _forca_reajuste(texto: str, inicio: int, fim: int) -> str:
    antes = texto[max(0, inicio - JANELA_REAJUSTE):inicio]
    depois = texto[fim:fim + JANELA_REAJUSTE]
    if _PALAVRAS_REAJUSTE.search(antes) or _PALAVRAS_REAJUSTE.search(depois):
        return "forte"
    return "fraca"


def _indice(valor: str) -> Callable:
    def regra(texto: str, m: re.Match):
        return valor, _forca_reajuste(texto, m.start(), m.end()), {}

    return regra


def _percentual(texto: str, m: re.Match):
    inicio, fim = m.start(), m.end()
    antes = texto[max(0, inicio - JANELA_PERCENTUAL):inicio]
    pos = antes.rfind("reajust")
    if pos < 0 or "." in antes[pos:] or "\n\n" in antes[pos:]:
        return None
    forte = _ANUAL.search(texto[fim:fim + 40]) or _ANUAL.search(antes)
    numero = float(m.group(0).rstrip("%").strip().replace(",", "."))
    return "percentual_fixo", "forte" if forte else "fraca", {"percentual": numero}


def _fixo(valor: str, forca: str) -> Callable:
    def regra(texto: str, m: re.Match):
        return valor, forca, {}

    return regra


def _prazo(texto: str, m: re.Match):
    meses = _numero(m.group("num"))
    if m.group("unidade").startswith("ano"):
        meses *= 12
    contexto = texto[max(0, m.start() - JANELA_PRAZO):m.end()]
    forca = "forte" if _CONTEXTO_VIGENCIA.search(contexto) else "fraca"
    return "prazo_meses", forca, {"meses": meses}


def _data_fim(texto: str, m: re.Match):
    iso = _data_iso(m)
    return None if iso is None else ("data_fim", "forte", {"data": iso})


def _inicio_referencia(texto: str, m: re.Match):
    iso = _data_iso(m)
    return None if iso is None else ("inicio_referencia", "fraca", {"data": iso})


def _intervalo(texto: str, m: re.Match):
    achados = []
    inicio = _data_iso(m, "1")
    if inicio is not None:
        achados.append(("inicio_referencia", "fraca", {"data": inicio}, m.start("ini"), m.end("ini")))
    fim = _data_iso(m, "2")
    if fim is not None:
        achados.append(("data_fim", "forte", {"data": fim}, m.start("fim"), m.end("fim")))
    return achados or None


def _lei_13709(texto: str, m: re.Match):
    antes = texto[max(0, m.start() - 30):m.start()]
    forte = _RE_LEI_ANTES.search(antes) or _RE_ANO_LEI.match(texto, m.end())
    return "sim", "forte" if forte else "fraca", {}


_GAP_SEM_INICIO = r"(?:(?!inici|comec|a partir)[^.]){0,80}?"
_RE_DATA_FIM_ATE = re.compile(
    r"(?:vigorar[a-z]{0,10}|vigencia|vigente|valid[a-z]{0,30}|prazo\s+(?:de\s+vigencia|contratual|do\s+contrato))"
    + r"[^.]{0,80}?"
    + r"\bate\s+(?:o dia\s+)?" + _DATA
)
_RE_DATA_FIM_TERMINO = re.compile(
    r"(?:termino|encerr[a-z]{0,20})" + _GAP_SEM_INICIO + r"\b(?:ate|em)\s+(?:o dia\s+)?" + _DATA
)
_RE_INTERVALO = re.compile(
    r"vigencia[^.]{0,40}?\bde\s+(?P<ini>" + _data_regex("1") + r")\s+(?:a|ate)\s+(?P<fim>" + _data_regex("2") + r")"
)
_RE_PRAZO = re.compile(
    r"prazo[^.]{0,30}?\b(?P<num>" + _NUM + r")\s*(?:\([a-z ]{0,40}\)\s*)?(?P<unidade>meses|mes|anos|ano)\b"
)
_RE_PRAZO_VIGENCIA = re.compile(
    r"vigencia[^.]{0,30}?\b(?:e|sera|de)\s+(?:de\s+)?(?P<num>" + _NUM + r")\s*(?:\([a-z ]{0,40}\)\s*)?"
    r"(?P<unidade>meses|mes|anos|ano)\b"
)
_RE_INICIO = re.compile(r"a partir d(?:e|o)\s+(?:o\s+)?(?:dia\s+)?" + _DATA)
_RE_PERCENTUAL = re.compile(r"(?<![\d.,])\d{1,2}(?:[.,]\d{1,2})?\s*%")
_RE_LEI_13709 = re.compile(r"(?<![\d.,])13\.?709(?!\d)(?![.,]\d)")

REGRAS: dict[str, list[tuple[re.Pattern, Callable, bool]]] = {
    "indice": [
        (re.compile(r"\bipca\s{0,3}[-–]\s{0,3}e\b"), _indice("IPCA-E"), False),
        (re.compile(r"indice nacional de precos ao consumidor amplo especial"), _indice("IPCA-E"), False),
        (re.compile(r"\bipca\s{0,3}[-–]?\s{0,3}15\b"), _indice("IPCA-15"), False),
        (re.compile(r"(?:\bi|(?<![a-z0-9])[|l1]\s?)pca\b(?!\s{0,3}[-–]\s{0,3}e\b)(?!\s{0,3}[-–]?\s{0,3}15\b)"),
         _indice("IPCA"), False),
        (re.compile(r"indice nacional de precos ao consumidor\s{0,3}[-–(]?\s{0,3}amplo\b(?!\s+especial)"
                    r"(?!\s{0,3}[-–(]?\s{0,3}ipca\s{0,3}[-–]\s{0,3}(?:e|15)\b)"), _indice("IPCA"), False),
        (re.compile(r"\binpc\b"), _indice("INPC"), False),
        (re.compile(r"indice nacional de precos ao consumidor\b(?!\s{0,3}[-–(]?\s{0,3}amplo)"), _indice("INPC"), False),
        (re.compile(r"\bigp" + _S + r"di\b"), _indice("IGP-DI"), False),
        (re.compile(r"indice geral de precos\s{0,3}[-–]?\s{0,3}(?:de\s+)?disponibilidade interna"), _indice("IGP-DI"),
         False),
        (re.compile(r"\bigp" + _S + r"m\b"), _indice("IGP-M"), False),
        (re.compile(r"indice geral de precos\s{0,3}(?:do|de)\s+mercado"), _indice("IGP-M"), False),
        (re.compile(r"\bincc(?:\s{0,3}[-–]\s{0,3}(?:di|m))?\b"), _indice("INCC"), False),
        (re.compile(r"indice nacional de custo da construcao"), _indice("INCC"), False),
        (re.compile(r"\bipc\s{0,3}[-–/]\s{0,3}fipe\b"), _indice("IPC-FIPE"), False),
        (re.compile(r"\bipc\s+da\s+fipe\b"), _indice("IPC-FIPE"), False),
        (_RE_PERCENTUAL, _percentual, False),
    ],
    "sem_reajuste": [
        (re.compile(r"precos?\s+fixos?\s+e\s+irreajustave"), _fixo("sem_reajuste", "forte"), False),
        (re.compile(r"nao\s+havera\s+reajuste"), _fixo("sem_reajuste", "forte"), False),
        (re.compile(r"nao\s+(?:serao|sera)\s+reajustad[oa]s?"), _fixo("sem_reajuste", "forte"), False),
        (re.compile(r"sem\s+(?:qualquer\s+)?reajuste"), _fixo("sem_reajuste", "forte"), False),
        (re.compile(r"irreajustave(?:l|is)"), _fixo("sem_reajuste", "forte"), False),
    ],
    "confidencialidade": [
        (re.compile(r"acordo de confidencialidade"), _fixo("sim", "forte"), True),
        (re.compile(r"termo de (?:confidencialidade|sigilo)"), _fixo("sim", "forte"), True),
        (re.compile(r"\bnda\b"), _fixo("sim", "forte"), True),
        (re.compile(r"clausula[^.]{0,40}confidencialidade"), _fixo("sim", "forte"), True),
        (re.compile(r"\b(?:manter|mantera|manterao|guardar|guardara|guardarao)[^.]{0,30}(?:sigilo|confidencial)"),
         _fixo("sim", "forte"), True),
        (re.compile(r"\bobrig[a-z]{0,20}[^.]{0,40}(?:sigilo|confidencialidade)"), _fixo("sim", "forte"), True),
        (re.compile(r"nao (?:divulgar|revelar|repassar|transmitir)[^.]{0,60}terceiros"), _fixo("sim", "forte"), True),
        (re.compile(r"informac(?:ao|oes) confidencia(?:l|is)"), _fixo("sim", "forte"), True),
        (re.compile(r"confidencia[a-z]{0,20}"), _fixo("sim", "fraca"), True),
        (re.compile(r"sigilo[a-z]{0,5}"), _fixo("sim", "fraca"), True),
    ],
    "lgpd": [
        (re.compile(r"\blgpd\b"), _fixo("sim", "forte"), False),
        (_RE_LEI_13709, _lei_13709, False),
        (re.compile(r"lei geral de protecao de dados"), _fixo("sim", "forte"), False),
        (re.compile(r"dados pessoais"), _fixo("sim", "fraca"), False),
        (re.compile(r"tratamento de dados"), _fixo("sim", "fraca"), False),
        (re.compile(r"protecao de dados"), _fixo("sim", "fraca"), False),
    ],
    "vigencia": [
        (_RE_INTERVALO, _intervalo, False),
        (_RE_DATA_FIM_ATE, _data_fim, False),
        (_RE_DATA_FIM_TERMINO, _data_fim, False),
        (_RE_PRAZO, _prazo, False),
        (_RE_PRAZO_VIGENCIA, _prazo, False),
        (re.compile(r"(?:prazo|tempo|vigencia)\s+indeterminad[oa]"), _fixo("indeterminada", "forte"), False),
        (re.compile(r"renova[a-z]{0,30}\s+automatica[a-z]{0,20}"), _fixo("renovacao_automatica", "forte"), False),
        (re.compile(r"automaticamente\s+(?:renovad|prorrogad)[a-z]{0,30}"), _fixo("renovacao_automatica", "forte"),
         False),
        (re.compile(r"prorroga[a-z]{0,30}\s+automatica[a-z]{0,20}"), _fixo("renovacao_automatica", "forte"), False),
        (_RE_INICIO, _inicio_referencia, False),
    ],
}


class _Ocupacao:
    def __init__(self) -> None:
        self._inicios: list[int] = []
        self._fins: list[int] = []

    def livre(self, inicio: int, fim: int) -> bool:
        k = bisect.bisect_left(self._inicios, fim)
        return not (k > 0 and self._fins[k - 1] > inicio)

    def ocupar(self, inicio: int, fim: int) -> None:
        k = bisect.bisect_left(self._inicios, inicio)
        self._inicios.insert(k, inicio)
        self._fins.insert(k, fim)


def detectar_texto(texto: str, documento: str = "D1", pagina: int = 1) -> list[Candidato]:
    if not texto:
        return []
    d = dobrar(texto)
    mascarado = _RE_SIGILO_ESPECIAL.sub(lambda m: "x" * len(m.group(0)), d)
    candidatos: list[Candidato] = []
    for m in _RE_SIGILO_ESPECIAL.finditer(d):
        candidatos.append(Candidato(
            campo="confidencialidade", valor="sim", forca="fraca", documento=documento, pagina=pagina,
            inicio=m.start(), fim=m.end(),
        ))
    for campo in CAMPOS:
        ocupacao = _Ocupacao()
        for regex, regra, mascarar in REGRAS[campo]:
            alvo = mascarado if mascarar else d
            for m in regex.finditer(alvo):
                resultado = regra(alvo, m)
                if resultado is None:
                    continue
                itens = resultado if isinstance(resultado, list) else [(*resultado, m.start(), m.end())]
                for valor, forca, extras, inicio, fim in itens:
                    if not ocupacao.livre(inicio, fim):
                        continue
                    ocupacao.ocupar(inicio, fim)
                    candidatos.append(Candidato(
                        campo=campo, valor=valor, forca=forca, documento=documento, pagina=pagina,
                        inicio=inicio, fim=fim, data=extras.get("data"), meses=extras.get("meses"),
                        percentual=extras.get("percentual"),
                    ))
    candidatos.sort(key=lambda c: (c.inicio, c.fim))
    return candidatos


def _ordem_documento(nome: str) -> tuple[int, int, str]:
    m = re.fullmatch(r"D(\d+)", nome)
    return (0, int(m.group(1)), nome) if m else (1, 0, nome)


def detectar(paginas: dict[str, dict[int, str]]) -> list[Candidato]:
    saida: list[Candidato] = []
    for documento in sorted(paginas, key=_ordem_documento):
        textos = paginas[documento]
        for numero in sorted(textos):
            saida.extend(detectar_texto(textos[numero], documento, numero))
    return saida
