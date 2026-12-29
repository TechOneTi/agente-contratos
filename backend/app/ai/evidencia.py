from __future__ import annotations

import bisect
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from app.ai.prompt import DocumentoPrompt

TAMANHO_MINIMO_APROXIMADO = 15
FOLGA_MINIMA = 2
FOLGA_RELATIVA = 0.02
_LIMITE_DE_PALAVRA_LONGA = 8
_NEGACOES = frozenset({"nao", "sem", "nem"})
_SIMBOLOS_DE_OCR = frozenset("|!")
_LETRAS_QUE_O_SIMBOLO_LEMBRA = frozenset("il")

_ASPAS = frozenset("\"'“”‘’«»")
_HIFEN_DE_QUEBRA = re.compile(r"(?<=[a-zà-ÿ])-[ \t]*\n[ \t]*(?=[a-zà-ÿ])")
_QUEBRA_DEPOIS_DO_TRACO = re.compile(r"(?<=[^\W_])-([ \t]*\n[ \t]*)(?=[^\W_])")
_BASE_COM_TRACO_DE_INDICE = r"(?<![^\W_])(?:ipca|igp|incc|ipc)\s*-\s*(?:e|15|m|di|fipe)(?![^\W_])"
_TOKEN = re.compile(rf"(?:{_BASE_COM_TRACO_DE_INDICE}|[^\W_]+)(?:[-–/.,][^\W_]+)*")
_OCR_PCA = re.compile(r"(?<![a-z0-9])[i|l1!]\s?pca\b")
_IGP_COM_ESPACO = re.compile(r"igp\s+(m|di)\b")
_ABREV_AO_ANO = re.compile(r"(?<![a-z0-9])[ap]\.\s?a\.")
_ABREV_AO_MES = re.compile(r"(?<![a-z0-9])[ap]\.\s?m\.")
_ABREV_AO_DIA = re.compile(r"(?<![a-z0-9])a\.\s?d\.")
_SUBSTITUICOES_DE_OCR = (
    (_ABREV_AO_ANO, "aoano"),
    (_ABREV_AO_MES, "aomes"),
    (_ABREV_AO_DIA, "aodia"),
    (_OCR_PCA, "ipca"),
    (_IGP_COM_ESPACO, r"igp-\1"),
)
_ESPACO_EM_VOLTA_DA_BARRA = re.compile(r"\s*/\s*")
_NOMES_DE_INDICE = frozenset({"ipca", "ipcae", "ipca15", "inpc", "ipc", "igpm", "igpdi", "incc", "inccm", "inccdi",
                              "ipcfipe"})
_SUFIXOS_DE_FONTE = ("fgv", "ibge")
_PREFIXO_MOEDA = re.compile(r"(?<![^\W_])(?:r\$|us\$|\$|£|¥|€)\s?$")
_SUFIXO_UNIDADE = re.compile(r"\s?(?:%|m[eê]s(?:es)?|anos?|dias?)(?![^\W_])")
_SEPARADOR_ENTRE_NUMERO_E_PALAVRA = re.compile(r"(?<=\d)[.\-–](?=[^\W\d_])|(?<=[^\W\d_])[.\-–](?=\d)")
_PLURAIS = (("meses", "mes"), ("anos", "ano"), ("dias", "dia"))
_SEPARADORES_EXTRAS = frozenset("−_")
_BASES_DE_INDICE = "(?:ipca|ipc|igp|inpc|incc|ipa|ivar|icv|ica|iccv)"
_INDICE_FORA_DA_LISTA = re.compile(rf"{_BASES_DE_INDICE}[a-z0-9]{{0,4}}")
_MINIMO_DE_MAIUSCULAS_NA_SIGLA = 2
_GRUPOS_DE_PALAVRA_CRITICA = (
    ("real", "reais"), ("dolar", "dolares"), ("euro", "euros"), ("libra", "libras"), ("iene", "ienes"),
    ("dia", "dias"), ("semana", "semanas"), ("quinzena", "quinzenas"), ("mes", "meses"), ("bimestre", "bimestres"),
    ("trimestre", "trimestres"), ("quadrimestre", "quadrimestres"), ("semestre", "semestres"), ("ano", "anos"),
    ("bienio",), ("trienio",),
    ("diario", "diarios", "diaria", "diarias"), ("semanal", "semanais"), ("quinzenal", "quinzenais"),
    ("mensal", "mensais"), ("bimestral", "bimestrais"), ("trimestral", "trimestrais"),
    ("quadrimestral", "quadrimestrais"), ("semestral", "semestrais"), ("anual", "anuais"), ("bienal", "bienais"),
    ("trienal", "trienais"), ("util", "uteis"), ("corrido", "corridos"),
    ("diariamente",), ("semanalmente",), ("quinzenalmente",), ("mensalmente",), ("bimestralmente",),
    ("trimestralmente",), ("quadrimestralmente",), ("semestralmente",), ("anualmente",),
    ("aoano",), ("aomes",), ("aodia",),
    ("janeiro",), ("fevereiro",), ("marco",), ("abril",), ("maio",), ("junho",), ("julho",), ("agosto",),
    ("setembro",), ("outubro",), ("novembro",), ("dezembro",),
    ("um", "uma"), ("dois", "duas"), ("tres",), ("quatro",), ("cinco",), ("seis",), ("sete",), ("oito",), ("nove",),
    ("dez",), ("onze",), ("doze",), ("treze",), ("catorze", "quatorze"), ("quinze",), ("dezesseis",),
    ("dezessete",), ("dezoito",), ("dezenove",), ("vinte",), ("trinta",), ("quarenta",), ("cinquenta",),
    ("sessenta",), ("setenta",), ("oitenta",), ("noventa",), ("cem",), ("cento",),
    ("duzentos", "duzentas"), ("trezentos", "trezentas"), ("quatrocentos", "quatrocentas"),
    ("quinhentos", "quinhentas"), ("seiscentos", "seiscentas"), ("setecentos", "setecentas"),
    ("oitocentos", "oitocentas"), ("novecentos", "novecentas"), ("mil",), ("milhao", "milhoes"),
    ("primeiro", "primeira", "primeiros", "primeiras"), ("segundo", "segunda", "segundos", "segundas"),
    ("terceiro", "terceira", "terceiros", "terceiras"), ("quarto", "quarta", "quartos", "quartas"),
    ("quinto", "quinta", "quintos", "quintas"), ("sexto", "sexta", "sextos", "sextas"),
    ("setimo", "setima", "setimos", "setimas"), ("oitavo", "oitava", "oitavos", "oitavas"),
    ("nono", "nona", "nonos", "nonas"), ("decimo", "decima", "decimos", "decimas"),
    ("hora", "horas"), ("minuto", "minutos"),
    ("nao",), ("sem",), ("nem",),
)
_LISTA_CRITICA: dict[str, str] = {
    variante: grupo[0] for grupo in _GRUPOS_DE_PALAVRA_CRITICA for variante in grupo
}
_PALAVRA = re.compile(r"[^\W\d_]+")
_TOKEN_DE_PALAVRA = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class PaginaTexto:
    texto: str
    ocr: bool


Paginas = dict[str, dict[int, PaginaTexto]]


@dataclass(frozen=True)
class ResultadoEvidencia:
    verificada: bool
    score: float
    documento_encontrado: str | None
    paginas_encontradas: tuple[int, ...]
    pagina_corrigida: bool
    documento_corrigido: bool
    inicio: int | None
    fim: int | None
    motivo: str


def normalizar_com_posicoes(texto: str, sem_acento: bool = False,
                            manter_hifen_de_quebra: bool = False) -> tuple[str, list[int]]:
    pulados: set[int] = set()
    for m in _HIFEN_DE_QUEBRA.finditer(texto):
        pulados.update(range(m.start() + 1, m.end()) if manter_hifen_de_quebra else range(m.start(), m.end()))
    for m in _QUEBRA_DEPOIS_DO_TRACO.finditer(texto):
        pulados.update(range(m.start(1), m.end(1)))
    saida: list[str] = []
    posicoes: list[int] = []
    for i, caractere in enumerate(texto):
        if i in pulados or unicodedata.category(caractere) == "Cf":
            continue
        if _e_separador(caractere):
            saida.append("-")
            posicoes.append(i)
            continue
        if caractere.isspace():
            if saida and saida[-1] != " ":
                saida.append(" ")
                posicoes.append(i)
            continue
        for minusculo in unicodedata.normalize("NFKC", caractere).lower():
            if minusculo in _ASPAS:
                continue
            for letra in (unicodedata.normalize("NFD", minusculo) if sem_acento else minusculo):
                if sem_acento and unicodedata.combining(letra):
                    continue
                saida.append(letra)
                posicoes.append(i)
    if saida and saida[-1] == " ":
        saida.pop()
        posicoes.pop()
    return "".join(saida), posicoes


def paginas_do_mapa(mapa: dict[str, DocumentoPrompt]) -> Paginas:
    paginas: Paginas = {}
    for rotulo, doc in mapa.items():
        if not doc.texto:
            continue
        partes = re.split(rf"\[{re.escape(rotulo)} p\.(\d+)\]\n?", doc.texto)
        por_pagina: dict[int, PaginaTexto] = {}
        for k in range(1, len(partes) - 1, 2):
            numero = int(partes[k])
            corpo = unicodedata.normalize("NFC", partes[k + 1]).rstrip()
            if numero in por_pagina:
                corpo = por_pagina[numero].texto + "\n" + corpo
            por_pagina[numero] = PaginaTexto(texto=corpo, ocr=numero in doc.paginas_ocr)
        if por_pagina:
            paginas[rotulo] = por_pagina
    return paginas


@dataclass(frozen=True)
class _Texto:
    s: str
    caixa: list[bool]
    origem: list[tuple[int, int]]


def _texto_inicial(texto: str, caixa: list[bool]) -> _Texto:
    return _Texto(texto, list(caixa), [(k, k + 1) for k in range(len(texto))])


def _subs_de(texto: str, padrao: re.Pattern, troca: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), m.expand(troca)) for m in padrao.finditer(texto)]


def _substituir(t: _Texto, subs: list[tuple[int, int, str]]) -> _Texto:
    if not subs:
        return t
    partes: list[str] = []
    caixa: list[bool] = []
    origem: list[tuple[int, int]] = []
    fim = 0
    for ini, fim_do_trecho, troca in subs:
        partes.append(t.s[fim:ini])
        caixa.extend(t.caixa[fim:ini])
        origem.extend(t.origem[fim:ini])
        intervalo = (t.origem[ini][0], t.origem[fim_do_trecho - 1][1])
        partes.append(troca)
        caixa.extend([False] * len(troca))
        origem.extend([intervalo] * len(troca))
        fim = fim_do_trecho
    partes.append(t.s[fim:])
    caixa.extend(t.caixa[fim:])
    origem.extend(t.origem[fim:])
    return _Texto("".join(partes), caixa, origem)


def _canonizar(texto: str, caixa: list[bool]) -> _Texto:
    t = _texto_inicial(texto, caixa)
    for padrao, troca in _SUBSTITUICOES_DE_OCR:
        t = _substituir(t, _subs_de(t.s, padrao, troca))
    t = _substituir(t, _subs_de(t.s, _ESPACO_EM_VOLTA_DA_BARRA, "/"))
    spans = _spans_numericos(t.s, t.caixa)
    t = _substituir(t, [(ini, fim, _forma_do_termo(t.s[ini:fim])) for ini, fim in spans])
    subs: list[tuple[int, int, str]] = []
    for m in _TOKEN.finditer(t.s):
        canonico = _forma_canonica_do_indice(m.group(0), t.caixa[m.start(): m.end()])
        if canonico is not None:
            subs.append((m.start(), m.end(), canonico))
    return _substituir(t, subs)


def _forma_canonica_do_indice(token: str, caixa: list[bool]) -> str | None:
    inteiro = _nome_de_indice(token, sigla=_e_sigla(caixa))
    if inteiro is not None:
        return inteiro
    partes: list[str] = []
    inicio = 0
    for parte in re.split(r"[/,]", token):
        fim = inicio + len(parte)
        if parte.lower() not in _SUFIXOS_DE_FONTE:
            nome = _nome_de_indice(parte, sigla=_e_sigla(caixa[inicio:fim]))
            if nome is None:
                return None
            partes.append(nome)
        inicio = fim + 1
    return "/".join(partes) if partes else None


def _ocorrencias(texto: str, agulha: str) -> list[int]:
    posicoes: list[int] = []
    i = texto.find(agulha)
    while i >= 0:
        posicoes.append(i)
        i = texto.find(agulha, i + 1)
    return posicoes


def _sem_acentos(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if not unicodedata.combining(c))


def _tem_digito(texto: str) -> bool:
    return any(c.isdigit() for c in texto)


def _e_separador(caractere: str) -> bool:
    return caractere in _SEPARADORES_EXTRAS or unicodedata.category(caractere) == "Pd"


def _sem_acentos_com_caixa(texto: str, caixa: list[bool]) -> tuple[str, list[bool]]:
    saida: list[str] = []
    marcas: list[bool] = []
    for caractere, maiuscula in zip(texto, caixa):
        for base in unicodedata.normalize("NFD", caractere):
            if not unicodedata.combining(base):
                saida.append(base)
                marcas.append(maiuscula)
    return "".join(saida), marcas


def _trocar(padrao: re.Pattern, troca: str, texto: str, caixa: list[bool]) -> tuple[str, list[bool]]:
    saida: list[str] = []
    nova: list[bool] = []
    fim = 0
    for m in padrao.finditer(texto):
        saida.append(texto[fim: m.start()])
        nova.extend(caixa[fim: m.start()])
        trocado = m.expand(troca)
        saida.append(trocado)
        nova.extend([False] * len(trocado))
        fim = m.end()
    saida.append(texto[fim:])
    nova.extend(caixa[fim:])
    return "".join(saida), nova


def _e_sigla(caixa: list[bool]) -> bool:
    return sum(caixa) >= _MINIMO_DE_MAIUSCULAS_NA_SIGLA


def _nome_de_indice(token: str, sigla: bool) -> str | None:
    nome = re.sub(r"[-/.\s]", "", token)
    candidatos = [nome] + [nome[: -len(fonte)] for fonte in _SUFIXOS_DE_FONTE if nome.endswith(fonte)]
    for candidato in candidatos:
        if candidato in _NOMES_DE_INDICE:
            return candidato
    if sigla:
        for candidato in candidatos:
            if _INDICE_FORA_DA_LISTA.fullmatch(candidato):
                return candidato
    return None


def _indices_do_token(token: str, caixa: list[bool]) -> list[str]:
    nome = _nome_de_indice(token, sigla=False)
    if nome is not None:
        return [nome]
    if re.search(r"[/,]", token):
        nomes: list[str] = []
        inicio = 0
        for parte in re.split(r"[/,]", token):
            fim = inicio + len(parte)
            nome_da_parte = _nome_de_indice(parte, sigla=_e_sigla(caixa[inicio:fim]))
            if nome_da_parte is not None:
                nomes.append(nome_da_parte)
            inicio = fim + 1
        if nomes:
            return nomes
    nome = _nome_de_indice(token, sigla=_e_sigla(caixa))
    return [nome] if nome is not None else []


def _pedacos_do_token(texto: str, ini: int, fim: int) -> list[tuple[int, int]]:
    pedacos: list[tuple[int, int]] = []
    inicio = ini
    for m in _SEPARADOR_ENTRE_NUMERO_E_PALAVRA.finditer(texto, ini, fim):
        if _SUFIXO_UNIDADE.match(texto, m.start() + 1):
            continue
        pedacos.append((inicio, m.start()))
        inicio = m.end()
    pedacos.append((inicio, fim))
    return pedacos


def _tokens_de_busca(texto: str, caixa: list[bool]) -> list[tuple[int, int]]:
    tokens: list[tuple[int, int]] = []
    for m in _TOKEN.finditer(texto):
        if _tem_digito(m.group(0)) and not _indices_do_token(m.group(0), caixa[m.start(): m.end()]):
            tokens.extend(_pedacos_do_token(texto, m.start(), m.end()))
        else:
            tokens.append(m.span())
    return tokens


def _spans_numericos(texto: str, caixa: list[bool]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for m in _TOKEN.finditer(texto):
        token = m.group(0)
        if not _tem_digito(token) or _indices_do_token(token, caixa[m.start(): m.end()]):
            continue
        for ini, fim in _pedacos_do_token(texto, m.start(), m.end()):
            if not _tem_digito(texto[ini:fim]):
                continue
            prefixo = _PREFIXO_MOEDA.search(texto, max(0, ini - 5), ini)
            if prefixo:
                ini = prefixo.start()
            if ini >= 1 and texto[ini - 1] == "-" and not (ini >= 2 and texto[ini - 2].isalnum()):
                ini -= 1
            sufixo = _SUFIXO_UNIDADE.match(texto, fim)
            if sufixo:
                fim = sufixo.end()
            spans.append((ini, fim))
    return spans


def _palavras_criticas(texto: str, spans: list[tuple[int, int]]) -> list[str]:
    canonicas: list[str] = []
    for m in _PALAVRA.finditer(texto):
        inicio, fim = m.span()
        if any(inicio < j and i < fim for i, j in spans):
            continue
        canonica = _LISTA_CRITICA.get(m.group())
        if canonica is not None:
            canonicas.append(canonica)
    return canonicas


def _forma_do_termo(termo: str) -> str:
    canonico = re.sub(r"\s+", "", _sem_acentos(termo))
    for plural, singular in _PLURAIS:
        if canonico.endswith(plural):
            canonico = canonico[: -len(plural)] + singular
    return canonico


def _termos_criticos(texto_sem_acento: str, caixa: list[bool]) -> tuple[Counter, Counter, Counter]:
    texto, caixa = texto_sem_acento, caixa
    for padrao, troca in _SUBSTITUICOES_DE_OCR:
        texto, caixa = _trocar(padrao, troca, texto, caixa)
    indices: Counter = Counter()
    for m in _TOKEN.finditer(texto):
        indices.update(_indices_do_token(m.group(0), caixa[m.start(): m.end()]))
    spans = _spans_numericos(texto, caixa)
    numeros: Counter = Counter(_forma_do_termo(texto[ini:fim]) for ini, fim in spans)
    palavras: Counter = Counter(_palavras_criticas(texto, spans))
    return numeros, indices, palavras


@dataclass(frozen=True)
class _Trecho:
    acento: str
    sem_acento: str
    canonica_acento: str
    canonica_sem_acento: str
    numeros: Counter
    indices: Counter
    palavras: Counter
    tokens: list[str]


def _preparar_trecho(trecho: str) -> _Trecho:
    trecho_nfc = unicodedata.normalize("NFC", trecho or "")
    forma_acento, posicoes_acento = normalizar_com_posicoes(trecho_nfc)
    forma_sem, posicoes_sem = normalizar_com_posicoes(trecho_nfc, sem_acento=True)
    caixa_acento = [trecho_nfc[p].isupper() for p in posicoes_acento]
    caixa_sem = [trecho_nfc[p].isupper() for p in posicoes_sem]
    numeros, indices, palavras = _termos_criticos(forma_sem, caixa_sem)
    canonica_acento = _canonizar(forma_acento, caixa_acento).s
    canonica_sem = _canonizar(forma_sem, caixa_sem).s
    return _Trecho(forma_acento, forma_sem, canonica_acento, canonica_sem, numeros, indices, palavras,
                   _TOKEN_DE_PALAVRA.findall(canonica_sem))


@dataclass(frozen=True)
class _Nota:
    score: float
    exato: bool
    k_ini: int = 0
    inicio: int = 0
    k_fim: int = 0
    fim: int = 0
    recusa: str | None = None
    por_borda: bool = False


@dataclass(frozen=True)
class _Versao:
    agulha: str
    agulha_canonica: str
    forma: str
    mapa: list[int]
    com_acento: bool
    tok_ini: list[int]
    tok_fim: list[int]
    num_ini: list[int]
    num_fim: list[int]
    caixa: list[bool]
    canonica: _Texto


_PCA_NO_INICIO = re.compile(r"pca\b")
_PREFIXO_DE_PCA_OCR = re.compile(r"(?<![^\W_])[|l1!i]\s?$")


def _incluir_prefixo_de_ocr(forma: str, ei: int) -> int:
    k = ei
    while k < len(forma) and forma[k] == " ":
        k += 1
    if not _PCA_NO_INICIO.match(forma, k):
        return ei
    prefixo = _PREFIXO_DE_PCA_OCR.search(forma, max(0, ei - 4), ei)
    return prefixo.start() if prefixo else ei


def _estender_ate_a_borda(versao: _Versao, i: int, j: int) -> tuple[int, int]:
    ei, ej = i, j
    while True:
        antes = (ei, ej)
        k = bisect.bisect_right(versao.tok_fim, ei)
        while k < len(versao.tok_ini) and versao.tok_ini[k] < ej:
            ei = min(ei, versao.tok_ini[k])
            ej = max(ej, versao.tok_fim[k])
            k += 1
        k = bisect.bisect_right(versao.num_fim, ei)
        while k < len(versao.num_ini) and versao.num_ini[k] < ej:
            ei = min(ei, versao.num_ini[k])
            ej = max(ej, versao.num_fim[k])
            k += 1
        if (ei, ej) == antes:
            return ei, ej


def _localizar(posicao: int, inicios: list[int], tamanhos: list[int]) -> tuple[int, int]:
    k = max(bisect.bisect_right(inicios, posicao) - 1, 0)
    return k, min(posicao - inicios[k], tamanhos[k])


def _sem_simbolos(token: str) -> str:
    return "".join(c for c in token if c not in _SIMBOLOS_DE_OCR)


def _critica(token: str) -> bool:
    return _sem_simbolos(token) in _LISTA_CRITICA or _tem_digito(token)


def _maiuscula_fora_do_lugar(palavra: str, caixa: list[bool], p: int) -> bool:
    letras = [k for k, c in enumerate(palavra) if c.isalpha()]
    if not letras or p not in letras or p == letras[0] or not caixa[p]:
        return False
    return not all(caixa[k] for k in letras)


def _divergencia_e_ruido(a: str, b: str, caixa_b: list[bool]) -> bool:
    for operacao in Levenshtein.editops(a, b):
        if operacao.tag == "delete":
            return False
        p = operacao.dest_pos
        if b[p] in _SIMBOLOS_DE_OCR:
            if operacao.tag != "replace" or a[operacao.src_pos] not in _LETRAS_QUE_O_SIMBOLO_LEMBRA:
                return False
        elif not _maiuscula_fora_do_lugar(b, caixa_b, p):
            return False
    return True


def _par_aceito(a: str, b: str, caixa_b: list[bool]) -> bool:
    if a == b:
        return True
    base_b = _sem_simbolos(b)
    if a in _NEGACOES or base_b in _NEGACOES:
        return False
    critica_a = a in _LISTA_CRITICA
    critica_b = base_b in _LISTA_CRITICA
    if critica_a and critica_b:
        return False
    if (critica_a or critica_b) and not _divergencia_e_ruido(a, b, caixa_b):
        return False
    if _tem_digito(a) or _tem_digito(b):
        return False
    limite = 2 if min(len(a), len(b)) >= _LIMITE_DE_PALAVRA_LONGA else 1
    return Levenshtein.distance(a, b) <= limite


def _palavras_da_regiao(texto: str, caixa: list[bool]) -> tuple[list[str], list[list[bool]]]:
    canonico = _canonizar(texto, caixa)
    s = canonico.s
    palavras: list[str] = []
    caixas: list[list[bool]] = []
    for m in _TOKEN_DE_PALAVRA.finditer(s):
        ini, fim = m.span()
        while ini > 0 and s[ini - 1] in _SIMBOLOS_DE_OCR:
            ini -= 1
        while fim < len(s) and s[fim] in _SIMBOLOS_DE_OCR:
            fim += 1
        palavras.append(s[ini:fim])
        caixas.append(canonico.caixa[ini:fim])
    return palavras, caixas


def _cortam_palavra(a: list[str], b: list[str], i1: int, ultimo: int) -> bool:
    for deslocamento, (x, y) in enumerate(zip(a, b)):
        k = i1 + deslocamento
        base = _sem_simbolos(y)
        if len(base) <= len(x):
            continue
        if (k == 0 and base.endswith(x)) or (k == ultimo and base.startswith(x)):
            return True
    return False


def _alinhar_palavras(trecho: list[str], regiao: list[str], caixas: list[list[bool]]) -> str | None:
    if not trecho:
        return "nao_encontrado"
    ultimo = len(trecho) - 1
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, trecho, regiao, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        a = trecho[i1:i2]
        b = regiao[j1:j2]
        if tag == "replace":
            if "".join(a) == "".join(b):
                continue
            if (len(a) == len(b) and all(_par_aceito(x, y, c) for x, y, c in zip(a, b, caixas[j1:j2]))
                    and not _cortam_palavra(a, b, i1, ultimo)):
                continue
        elif all(len(x) <= 2 and not _critica(x) for x in a + b):
            continue
        return "numero_diferente" if any(_critica(x) for x in a + b) else "nao_encontrado"
    return None


def _borda_de_palavra(agulha: str, forma: str, i: int, j: int) -> bool:
    if agulha[:1].isalnum():
        inicio = _incluir_prefixo_de_ocr(forma, i)
        if inicio > 0 and forma[inicio - 1].isalnum():
            return False
    if agulha[-1:].isalnum() and j < len(forma) and forma[j].isalnum():
        return False
    return True


def _corte_no_alinhamento(agulha: str, forma: str, i: int, j: int) -> bool:
    if agulha[:1].isalnum() and i < len(forma) and forma[i] == agulha[0]:
        inicio = _incluir_prefixo_de_ocr(forma, i)
        if inicio > 0 and forma[inicio - 1].isalnum():
            return True
    if agulha[-1:].isalnum() and 0 < j < len(forma) and forma[j - 1] == agulha[-1] and forma[j].isalnum():
        return True
    return False


def _recusa_da_regiao(t: _Trecho, versao: _Versao, i: int, j: int, cobre: bool, ocr: bool) -> str | None:
    ei, ej = _estender_ate_a_borda(versao, i, j)
    ei = _incluir_prefixo_de_ocr(versao.forma, ei)
    texto_da_regiao, caixa_da_regiao = _sem_acentos_com_caixa(versao.forma[ei:ej], versao.caixa[ei:ej])
    numeros_da_regiao, indices_da_regiao, palavras_da_regiao = _termos_criticos(texto_da_regiao, caixa_da_regiao)
    if indices_da_regiao != t.indices:
        return "indice_diferente"
    if numeros_da_regiao != t.numeros or (not ocr and palavras_da_regiao != t.palavras):
        return "numero_diferente"
    if ocr:
        palavras, caixas = _palavras_da_regiao(texto_da_regiao, caixa_da_regiao)
        recusa = _alinhar_palavras(t.tokens, palavras, caixas)
        if recusa is None and not cobre:
            recusa = "nao_encontrado"
        return recusa
    return None if cobre else "nao_encontrado"


def _nota(t: _Trecho, textos: list[str], ocr: bool, aproximar: bool, folga: int) -> _Nota:
    unido = "\n".join(textos)
    inicios: list[int] = []
    tamanhos: list[int] = []
    atual = 0
    for texto in textos:
        inicios.append(atual)
        tamanhos.append(len(texto))
        atual += len(texto) + 1

    versoes: list[_Versao] = []
    for agulha, agulha_canonica, sem_acento in ((t.acento, t.canonica_acento, False),
                                                (t.sem_acento, t.canonica_sem_acento, True)):
        if not agulha:
            continue
        formas = [normalizar_com_posicoes(unido, sem_acento=sem_acento)]
        if not ocr:
            com_hifen = normalizar_com_posicoes(unido, sem_acento=sem_acento, manter_hifen_de_quebra=True)
            if com_hifen[0] != formas[0][0]:
                formas.append(com_hifen)
        for forma, mapa in formas:
            caixa = [unido[p].isupper() for p in mapa]
            tokens = _tokens_de_busca(forma, caixa)
            numericos = _spans_numericos(forma, caixa)
            versoes.append(_Versao(agulha, agulha_canonica, forma, mapa, not sem_acento,
                                   [a for a, _ in tokens], [b for _, b in tokens],
                                   [a for a, _ in numericos], [b for _, b in numericos], caixa,
                                   _canonizar(forma, caixa)))

    def avaliar(score: float, exato: bool, versao: _Versao, i: int, j: int, cobre: bool, borda: bool) -> _Nota:
        recusa = _recusa_da_regiao(t, versao, i, j, cobre, ocr)
        if not borda and recusa not in ("numero_diferente", "indice_diferente"):
            recusa = "nao_encontrado"
        k1, o1 = _localizar(versao.mapa[i], inicios, tamanhos)
        k2, o2 = _localizar(versao.mapa[j - 1], inicios, tamanhos)
        return _Nota(score, exato, k1, o1, k2, min(o2 + 1, tamanhos[k2]), recusa, por_borda=not borda)

    recusa_exata: _Nota | None = None
    recusa_de_borda: _Nota | None = None
    for versao in versoes:
        for i in _ocorrencias(versao.forma, versao.agulha):
            j = i + len(versao.agulha)
            borda = _borda_de_palavra(versao.agulha, versao.forma, i, j)
            nota = avaliar(100.0, versao.com_acento, versao, i, j, True, borda)
            if nota.recusa is None:
                return nota
            if borda or nota.recusa != "nao_encontrado":
                recusa_exata = recusa_exata or nota
            else:
                recusa_de_borda = recusa_de_borda or nota
        if not ocr:
            for ci in _ocorrencias(versao.canonica.s, versao.agulha_canonica):
                cj = ci + len(versao.agulha_canonica)
                i = versao.canonica.origem[ci][0]
                j = versao.canonica.origem[cj - 1][1]
                borda = _borda_de_palavra(versao.agulha_canonica, versao.forma, i, j)
                nota = avaliar(100.0, False, versao, i, j, True, borda)
                if nota.recusa is None:
                    return nota
                if borda or nota.recusa != "nao_encontrado":
                    recusa_exata = recusa_exata or nota
                else:
                    recusa_de_borda = recusa_de_borda or nota
    if recusa_exata is not None:
        return recusa_exata
    if not aproximar:
        return recusa_de_borda or _Nota(0.0, False)

    melhor: tuple | None = None
    for versao in versoes:
        if len(versao.forma) < len(versao.agulha) - folga:
            continue
        alinhamento = fuzz.partial_ratio_alignment(versao.agulha, versao.forma)
        if alinhamento.dest_end > alinhamento.dest_start and (melhor is None or alinhamento.score > melhor[0].score):
            melhor = (alinhamento, versao)
    if melhor is None:
        return recusa_de_borda or _Nota(0.0, False)
    alinhamento, versao = melhor
    cobre = (alinhamento.dest_end - alinhamento.dest_start >= len(versao.agulha) - folga
             and alinhamento.src_start <= folga and len(versao.agulha) - alinhamento.src_end <= folga)
    borda = not _corte_no_alinhamento(versao.agulha, versao.forma, alinhamento.dest_start, alinhamento.dest_end)
    nota = avaliar(float(alinhamento.score), False, versao, alinhamento.dest_start, alinhamento.dest_end, cobre, borda)
    if not ocr and nota.recusa is None:
        nota = replace(nota, recusa="nao_encontrado")
    return nota


@dataclass(frozen=True)
class _Candidato:
    documento: str
    numeros: tuple[int, ...]
    paginas: tuple[PaginaTexto, ...]

    @property
    def ocr(self) -> bool:
        return all(p.ocr for p in self.paginas)


def _ordem_do_documento(rotulo: str) -> tuple[int, str]:
    digitos = re.sub(r"\D", "", rotulo)
    return (int(digitos) if digitos else 0, rotulo)


def _candidatos_do_documento(rotulo: str, doc: dict[int, PaginaTexto], excluir: int | None = None) -> list[_Candidato]:
    candidatos = [_Candidato(rotulo, (n,), (doc[n],)) for n in sorted(doc) if n != excluir]
    for n in sorted(doc):
        if n + 1 in doc and excluir not in (n, n + 1):
            candidatos.append(_Candidato(rotulo, (n, n + 1), (doc[n], doc[n + 1])))
    return candidatos


def _etapas(paginas: Paginas, documento: str, pagina: int) -> list[list[_Candidato]]:
    doc = paginas.get(documento, {})
    etapa1 = [_Candidato(documento, (pagina,), (doc[pagina],))] if pagina in doc else []
    etapa2 = [_Candidato(documento, (a, a + 1), (doc[a], doc[a + 1]))
              for a in (pagina - 1, pagina) if a in doc and a + 1 in doc]
    etapa3 = _candidatos_do_documento(documento, doc, excluir=pagina)
    etapa4: list[_Candidato] = []
    for rotulo in sorted(paginas, key=_ordem_do_documento):
        if rotulo != documento:
            etapa4 += _candidatos_do_documento(rotulo, paginas[rotulo])
    return [etapa1, etapa2, etapa3, etapa4]


def verificar(trecho: str, documento: str, pagina: int, paginas: Paginas,
              limiar_nativo: float = 95.0, limiar_ocr: float = 88.0) -> ResultadoEvidencia:
    t = _preparar_trecho(trecho)
    if not t.acento:
        return ResultadoEvidencia(False, 0.0, None, (), False, False, None, None, "trecho_vazio")
    if not any(c.isalnum() for c in t.acento):
        return ResultadoEvidencia(False, 0.0, None, (), False, False, None, None, "nao_encontrado")
    curto = len(t.acento) < TAMANHO_MINIMO_APROXIMADO
    folga = max(FOLGA_MINIMA, int(FOLGA_RELATIVA * len(t.acento)))

    melhor_vista = 0.0
    recusas: list[tuple[str, float]] = []
    borda_vista = False
    for etapa in _etapas(paginas, documento, pagina):
        aceitos = []
        for candidato in etapa:
            nota = _nota(t, [p.texto for p in candidato.paginas], ocr=candidato.ocr, aproximar=not curto,
                         folga=folga)
            melhor_vista = max(melhor_vista, nota.score)
            limiar = limiar_ocr if candidato.ocr else limiar_nativo
            if nota.score < limiar:
                continue
            if nota.recusa is None:
                aceitos.append((candidato, nota))
            else:
                recusas.append((nota.recusa, nota.score))
                borda_vista = borda_vista or nota.por_borda
        if aceitos:
            candidato, nota = min(
                aceitos, key=lambda cn: (-cn[1].score, cn[0].numeros[0], _ordem_do_documento(cn[0].documento)),
            )
            encontradas = candidato.numeros[nota.k_ini: nota.k_fim + 1]
            return ResultadoEvidencia(
                verificada=True,
                score=nota.score,
                documento_encontrado=candidato.documento,
                paginas_encontradas=encontradas,
                pagina_corrigida=candidato.documento == documento and pagina not in encontradas,
                documento_corrigido=candidato.documento != documento,
                inicio=nota.inicio,
                fim=nota.fim,
                motivo="exato" if nota.exato else "aproximado",
            )
    for motivo in ("numero_diferente", "indice_diferente"):
        notas = [nota for razao, nota in recusas if razao == motivo]
        if notas:
            return ResultadoEvidencia(False, max(notas), None, (), False, False, None, None, motivo)
    motivo = "nao_encontrado" if borda_vista else ("curto_sem_igualdade" if curto else "nao_encontrado")
    return ResultadoEvidencia(False, melhor_vista, None, (), False, False, None, None, motivo)
