from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from math import sqrt
from pathlib import Path
from unittest import mock

from app.ai import analisar as _analisar_mod
from app.ai.analisar import analisar_contrato
from app.ai.erros import ErroAnalise
from app.ai.esquema import extrair_json
from app.ai.limite import ErroLimiteUso
from app.avaliacao.gabarito import ErroGabarito, LinhaContrato, validar_pasta
from app.config import Settings
from app.diagnostico_leitura import ErroDiagnostico, abrir_somente_leitura
from app.pdf_text import STATUS_COM_TEXTO

MODO_ARMAZENADO = "armazenado"
MODO_MOCK = "mock"
MODO_REAL = "real"
MODOS = (MODO_ARMAZENADO, MODO_MOCK, MODO_REAL)

CAMPOS = ("indice", "confidencialidade", "lgpd", "vigencia")
NOME_CAMPO = {"indice": "Índice de reajuste", "confidencialidade": "Confidencialidade", "lgpd": "LGPD",
              "vigencia": "Vigência"}
CHAVE_RESULTADO = {"indice": "reajuste", "confidencialidade": "confidencialidade", "lgpd": "lgpd",
                   "vigencia": "vigencia"}
COLUNA_STATUS = {"indice": "status_indice", "confidencialidade": "status_confidencialidade", "lgpd": "status_lgpd",
                 "vigencia": "status_vigencia"}

SEM_RESPOSTA = "sem_resposta"
CONFIRMADO = "confirmado"
AUSENTE = "ausente"
CAUSAS = ("sem_analise", "leitura", "evidencia", "regra", "ia")

OCR_MINIMO_PADRAO = 70.0
Z_WILSON = 1.959963984540054
PORTA_PRECISAO = 0.98
PORTA_WILSON = 0.95
PORTA_N = 30
INDICES_PREVISTOS = ("IPCA", "IGP-M", "INPC", "INCC", "sem_reajuste")
MAPA_VIGENCIA_PREVISTA = {"data_fim": "data", "prazo_meses": "data", "indeterminada": "indeterminada",
                          "renovacao_automatica": "renovacao_automatica"}
MODO_TEXTO = {
    MODO_ARMAZENADO: "armazenado (análises gravadas no banco; nenhuma IA chamada)",
    MODO_MOCK: "mock (IA simulada por regras; nenhum Claude)",
    MODO_REAL: "real (IA de verdade, com confirmação de uso)",
}
MSG_REAL = ("o modo real chama a IA de verdade, gasta a assinatura e envia o texto dos contratos: peça autorização ao responsável "
            "e rode de novo com --confirmo-uso-ia. Nada foi chamado nem gravado.")
_COLUNAS_ANALISE = ("agreement_header_id", "status_indice", "status_confidencialidade", "status_lgpd",
                    "status_vigencia", "vigencia_tipo", "data_fim_vigencia_pdf", "cobertura", "resultado_v2",
                    "evidencias", "raw_json")
_COLUNAS_ANEXO = ("attached_document_id", "file_name", "oracle_creation_date", "texto_extraido", "texto_status",
                  "categoria", "versao_contrato", "download_status", "tipo_real", "leitura_origem",
                  "confianca_ocr_media", "hash_sha256", "leitura_versao", "duplicado_de")

PASTA_AVALIACOES = Path(__file__).resolve().parents[2] / "data" / "relatorios"


class ErroAvaliacao(Exception):
    pass


def wilson_inferior(k: int, n: int) -> float | None:
    if n <= 0:
        return None
    p = k / n
    z2 = Z_WILSON * Z_WILSON
    centro = p + z2 / (2 * n)
    margem = Z_WILSON * sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    return max(0.0, (centro - margem) / (1 + z2 / n))


def _razao(a: int, b: int) -> float | None:
    return None if b == 0 else a / b


@dataclass(frozen=True)
class Par:
    verdade: str
    previsao: str
    status: str
    certo: bool
    verdade_positiva: bool


def calcular_metricas(pares: list[Par]) -> dict:
    n = len(pares)
    confirmados = [p for p in pares if p.status == CONFIRMADO]
    ausentes = [p for p in pares if p.status == AUSENTE]
    sem_resposta = [p for p in pares if p.status == SEM_RESPOSTA]
    certos = sum(1 for p in pares if p.certo)
    certos_confirmados = sum(1 for p in confirmados if p.certo)
    respondidos = len(confirmados) + len(ausentes)
    positivos = sum(1 for p in pares if p.verdade_positiva)
    tp = sum(1 for p in confirmados if p.verdade_positiva)
    falso_ausente = sum(1 for p in ausentes if p.verdade_positiva)
    precisao = _razao(certos_confirmados, len(confirmados))
    wilson = wilson_inferior(certos_confirmados, len(confirmados))
    matriz: dict[str, dict[str, int]] = {}
    for p in pares:
        linha = matriz.setdefault(p.verdade, {})
        linha[p.previsao] = linha.get(p.previsao, 0) + 1
    porta = (n >= PORTA_N and precisao is not None and precisao >= PORTA_PRECISAO and wilson is not None
             and wilson >= PORTA_WILSON and falso_ausente == 0)
    return {
        "n": n, "confirmados": len(confirmados), "ausentes": len(ausentes), "sem_resposta": len(sem_resposta),
        "cobertura": _razao(len(confirmados) + len(ausentes), n),
        "acuracia": _razao(certos, n),
        "respondidos": respondidos, "acuracia_respondidos": _razao(certos, respondidos),
        "precisao_confirmado": precisao, "wilson": wilson,
        "positivos_verdade": positivos, "tp": tp,
        "precisao_positivos": _razao(tp, len(confirmados)), "recall_positivos": _razao(tp, positivos),
        "falso_ausente": falso_ausente, "taxa_falso_ausente": _razao(falso_ausente, positivos),
        "criterio": porta,
        "matriz": matriz,
    }


@dataclass(frozen=True)
class Registro:
    status: dict
    valor_indice: str | None
    vigencia_tipo: str | None
    vigencia_data: str | None
    cobertura: str
    resultado: dict
    evidencias: list
    tipos_documentos: dict


@dataclass(frozen=True)
class Previsao:
    rotulo: str
    status: str
    data: str | None = None


def _json(valor):
    if isinstance(valor, str):
        try:
            return json.loads(valor)
        except ValueError:
            return None
    return valor


def _tipos_documentos(mapa, raw_json) -> dict[int, str]:
    if not isinstance(mapa, dict) or not raw_json:
        return {}
    try:
        bruto = extrair_json(raw_json) if isinstance(raw_json, str) else raw_json
    except ValueError:
        return {}
    lista = bruto.get("documentos") if isinstance(bruto, dict) else None
    if not isinstance(lista, list):
        return {}
    tipo_por_rotulo = {d["id"]: d["tipo"] for d in lista
                       if isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("tipo"), str)}
    return {aid: tipo_por_rotulo[rotulo] for rotulo, aid in mapa.items()
            if isinstance(aid, int) and not isinstance(aid, bool) and rotulo in tipo_por_rotulo}


def registro_de_analise(dados: dict | None) -> Registro | None:
    if not dados:
        return None
    status = {campo: dados.get(COLUNA_STATUS[campo]) for campo in CAMPOS}
    if any(not s for s in status.values()) or not dados.get("cobertura"):
        return None
    resultado = _json(dados.get("resultado_v2"))
    if not isinstance(resultado, dict) or not isinstance(resultado.get("reajuste"), dict):
        return None
    brutas = dados.get("evidencias")
    evidencias = _json(brutas) if brutas is not None else []
    if not isinstance(evidencias, list):
        return None
    return Registro(
        status=status,
        valor_indice=resultado["reajuste"].get("valor"),
        vigencia_tipo=dados.get("vigencia_tipo"),
        vigencia_data=dados.get("data_fim_vigencia_pdf"),
        cobertura=dados["cobertura"],
        resultado=resultado,
        evidencias=[e for e in evidencias if isinstance(e, dict)],
        tipos_documentos=_tipos_documentos(resultado.get("documentos"), dados.get("raw_json")),
    )


def prever(campo: str, reg: Registro | None) -> Previsao:
    if reg is None:
        return Previsao(SEM_RESPOSTA, SEM_RESPOSTA)
    st = reg.status[campo]
    if campo == "indice":
        if st == CONFIRMADO:
            if reg.valor_indice is None:
                return Previsao(SEM_RESPOSTA, SEM_RESPOSTA)
            valor = reg.valor_indice if reg.valor_indice in INDICES_PREVISTOS else "outro"
            return Previsao(valor, CONFIRMADO)
        if st == AUSENTE:
            return Previsao("nao_encontrado", AUSENTE)
    elif campo in ("confidencialidade", "lgpd"):
        if st == CONFIRMADO:
            return Previsao("sim", CONFIRMADO)
        if st == AUSENTE:
            return Previsao("ausente", AUSENTE)
    elif campo == "vigencia":
        if st == CONFIRMADO:
            tipo = MAPA_VIGENCIA_PREVISTA.get(reg.vigencia_tipo or "")
            if tipo is not None:
                return Previsao(tipo, CONFIRMADO, reg.vigencia_data)
        if st == AUSENTE:
            return Previsao("nao_encontrada", AUSENTE)
    return Previsao(SEM_RESPOSTA, SEM_RESPOSTA)


def _data_prevista(texto: str | None) -> date | None:
    if not texto:
        return None
    try:
        return date.fromisoformat(texto[:10])
    except ValueError:
        return None


def acertou(campo: str, verdade: str, data_verdade: date | None, previsao: Previsao) -> bool:
    if previsao.status == SEM_RESPOSTA or previsao.rotulo != verdade:
        return False
    if campo == "vigencia" and verdade == "data":
        return _data_prevista(previsao.data) == data_verdade
    return True


def _positiva(campo: str, verdade: str) -> bool:
    if campo == "indice":
        return verdade != "nao_encontrado"
    if campo == "vigencia":
        return verdade != "nao_encontrada"
    return verdade == "sim"


def causa_do_erro(campo: str, reg: Registro | None) -> str:
    if reg is None:
        return "sem_analise"
    if reg.cobertura != "completa":
        return "leitura"
    chave = CHAVE_RESULTADO[campo]
    if any(str(e.get("caminho", "")).split(".")[0] == chave and not e.get("verificada") for e in reg.evidencias):
        return "evidencia"
    bloco = reg.resultado.get(chave)
    motivos = bloco.get("motivos") if isinstance(bloco, dict) else None
    status = reg.status[campo]
    if status == "conflito" and any("não conferida" in str(m) for m in (motivos or [])):
        return "evidencia"
    if status in ("conflito", "indeterminado"):
        return "regra"
    return "ia"


@dataclass(frozen=True)
class LinhaErro:
    contrato_id: int
    campo: str
    verdade: str
    previsao: str
    causa: str


def _lidas(con: sqlite3.Connection, ids: list[int]) -> dict[int, Registro | None]:
    existentes = {linha[1] for linha in con.execute("PRAGMA table_info(analises)")}
    colunas = [c for c in _COLUNAS_ANALISE if c in existentes]
    if not ids or "agreement_header_id" not in colunas:
        return {cid: None for cid in ids}
    marcas = ",".join("?" for _ in ids)
    linhas = con.execute(f"SELECT {', '.join(colunas)} FROM analises WHERE agreement_header_id IN ({marcas})",
                         ids).fetchall()
    saida: dict[int, Registro | None] = {cid: None for cid in ids}
    for linha in linhas:
        dados = dict(zip(colunas, linha))
        saida[dados["agreement_header_id"]] = registro_de_analise(dados)
    return saida


def _principal_da_versao_atual(principais: list[dict]) -> tuple[int | None, bool]:
    if not principais:
        return None, True
    maior = max(p["versao_contrato"] or 0 for p in principais)
    atuais = [p for p in principais if (p["versao_contrato"] or 0) == maior]
    lido = any(p["download_status"] == "baixado" and p["texto_status"] in STATUS_COM_TEXTO
               and (p["texto_extraido"] or "").strip() for p in atuais)
    return maior, lido


def _entrada_da_ia(con: sqlite3.Connection, cid: int, ocr_minimo: float) -> tuple[dict, list[dict]]:
    c = con.execute("SELECT agreement_number, supplier, procurement_bu, description, start_date, end_date "
                    "FROM contratos WHERE agreement_header_id = ?", (cid,)).fetchone()
    if c is None:
        raise ErroAvaliacao(f"o contrato {cid} do gabarito não está no banco: confira o --db.")
    linhas = [dict(zip(_COLUNAS_ANEXO, r)) for r in con.execute(
        f"SELECT {', '.join(_COLUNAS_ANEXO)} FROM anexos WHERE agreement_header_id = ?", (cid,)).fetchall()]
    baixados = sorted((a for a in linhas if a["download_status"] == "baixado"),
                      key=lambda a: (a["oracle_creation_date"] or "", a["attached_document_id"]), reverse=True)
    principais = [a for a in linhas if a["categoria"] == "principal"]
    versao, lido = _principal_da_versao_atual(principais)
    baixa = _paginas_baixa_confianca(con, [a["attached_document_id"] for a in baixados
                                            if a["duplicado_de"] is None], ocr_minimo)
    contrato = {
        "agreement_header_id": cid, "agreement_number": c[0], "supplier": c[1], "procurement_bu": c[2],
        "description": c[3], "start_date": c[4], "end_date": c[5],
        "anexos_nao_baixados": sum(1 for a in linhas if a["download_status"] in ("erro", "pendente")),
        "principal_atual_versao": versao, "principal_atual_lido": lido,
    }
    anexos = [{
        "attached_document_id": a["attached_document_id"], "file_name": a["file_name"],
        "data": (a["oracle_creation_date"] or "")[:10] or None, "texto": a["texto_extraido"] or "",
        "texto_status": a["texto_status"], "categoria": a["categoria"], "versao_contrato": a["versao_contrato"],
        "tipo_real": a["tipo_real"], "leitura_origem": a["leitura_origem"],
        "confianca_ocr_media": a["confianca_ocr_media"], "hash_sha256": a["hash_sha256"],
        "leitura_versao": a["leitura_versao"],
        "paginas_baixa_confianca": baixa.get(a["attached_document_id"], 0),
    } for a in baixados]
    return contrato, anexos


def _paginas_baixa_confianca(con: sqlite3.Connection, ids: list[int], limite: float) -> dict[int, int]:
    if not ids:
        return {}
    marcas = ",".join("?" for _ in ids)
    linhas = con.execute(
        f"SELECT attached_document_id, COUNT(*) FROM paginas_anexo WHERE attached_document_id IN ({marcas}) "
        "AND confianca_ocr IS NOT NULL AND confianca_ocr < ? GROUP BY attached_document_id", (*ids, limite)).fetchall()
    return dict(linhas)


@contextmanager
def _ia_simulada():
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0.0, ai_mock_falhas=False)
    with mock.patch.object(_analisar_mod, "get_settings", return_value=ajustes):
        yield


def _analisar(con: sqlite3.Connection, cid: int, modo: str, ocr_minimo: float) -> Registro | None:
    contrato, anexos = _entrada_da_ia(con, cid, ocr_minimo)
    try:
        if modo == MODO_MOCK:
            with _ia_simulada():
                dados = analisar_contrato(contrato, anexos)
        else:
            dados = analisar_contrato(contrato, anexos)
    except ErroLimiteUso:
        raise ErroAvaliacao("o limite de uso do Claude foi atingido no meio da avaliação. Rode de novo depois: a "
                            "avaliação não grava nada, então nada precisa ser desfeito.") from None
    except ErroAnalise:
        return None
    if dados.get("ia_chamada") is False:
        return None
    return registro_de_analise(dados)


def _verdade(campo: str, c: LinhaContrato) -> tuple[str, date | None]:
    if campo == "indice":
        return c.indice_reajuste or "", None
    if campo == "confidencialidade":
        return c.confidencialidade or "", None
    if campo == "lgpd":
        return c.lgpd or "", None
    return c.vigencia_tipo or "", c.data_fim_vigencia


def _estatistica_leitura(con: sqlite3.Connection, ids: list[int], ocr_minimo: float) -> dict:
    vazio = {"baixados": 0, "nao_lidos_por_status": {}, "paginas": 0, "paginas_ocr": 0, "confianca_media": None,
             "paginas_abaixo_minimo": 0, "ocr_minimo": ocr_minimo}
    if not ids:
        return vazio
    marcas = ",".join("?" for _ in ids)
    anexos = con.execute(f"SELECT attached_document_id, download_status, texto_status FROM anexos "
                         f"WHERE agreement_header_id IN ({marcas})", ids).fetchall()
    baixados = [a for a in anexos if a[1] == "baixado"]
    nao_lidos = Counter(a[2] or "(vazio)" for a in baixados if a[2] not in STATUS_COM_TEXTO)
    ids_docs = [a[0] for a in baixados]
    if not ids_docs:
        return {**vazio, "nao_lidos_por_status": dict(nao_lidos)}
    marcas_docs = ",".join("?" for _ in ids_docs)
    total, ocr, media, abaixo = con.execute(
        "SELECT COUNT(*), SUM(CASE WHEN origem = 'ocr' THEN 1 ELSE 0 END), AVG(confianca_ocr), "
        "SUM(CASE WHEN confianca_ocr IS NOT NULL AND confianca_ocr < ? THEN 1 ELSE 0 END) "
        f"FROM paginas_anexo WHERE attached_document_id IN ({marcas_docs})", (ocr_minimo, *ids_docs)).fetchone()
    return {
        "baixados": len(ids_docs), "nao_lidos_por_status": dict(nao_lidos), "paginas": total or 0,
        "paginas_ocr": ocr or 0, "confianca_media": None if media is None else float(media),
        "paginas_abaixo_minimo": abaixo or 0, "ocr_minimo": ocr_minimo,
    }


def _classificar_documentos(anexos_conferidos, regs: dict[int, Registro | None]) -> dict:
    avaliados = certos = sem_previsao = 0
    for a in anexos_conferidos:
        reg = regs.get(a.chave.contrato_id)
        tipo_ia = reg.tipos_documentos.get(a.attached_document_id) if reg is not None else None
        if tipo_ia is None:
            sem_previsao += 1
            continue
        avaliados += 1
        if tipo_ia == a.tipo_documento:
            certos += 1
    return {"conferidos": len(anexos_conferidos), "avaliados": avaliados, "certos": certos,
            "sem_previsao": sem_previsao, "acuracia": _razao(certos, avaliados)}


@dataclass
class Resultado:
    data: date
    modo: str
    gabarito: str
    contratos: int
    sem_analise: int
    documentos: dict
    campos: dict
    indeterminados: dict
    erros: list = field(default_factory=list)
    leitura: dict = field(default_factory=dict)
    ocr_minimo: float = OCR_MINIMO_PADRAO


def avaliar(pasta: Path, db: Path, modo: str = MODO_ARMAZENADO, ocr_minimo: float = OCR_MINIMO_PADRAO,
            hoje: date | None = None, confirmo_uso_ia: bool = False) -> Resultado:
    if modo not in MODOS:
        raise ErroAvaliacao(f"modo desconhecido: {modo}. Use um de: {', '.join(MODOS)}.")
    if modo == MODO_REAL and not confirmo_uso_ia:
        raise ErroAvaliacao(MSG_REAL)
    if not 0 <= ocr_minimo <= 100:
        raise ErroAvaliacao("--ocr-minimo precisa estar entre 0 e 100 (confiança do OCR).")
    hoje = hoje or date.today()
    try:
        validacao = validar_pasta(pasta, db, hoje)
    except ErroGabarito as erro:
        raise ErroAvaliacao(str(erro)) from None
    if not validacao.ok:
        n = len(validacao.erros)
        raise ErroAvaliacao(f"gabarito recusado: {n} {'erro' if n == 1 else 'erros'}. Rode "
                            f"`python -m app.avaliacao.gabarito validar {pasta} --db {db}` para ver a lista.")

    conferidos = sorted((c for c in validacao.contratos if c.conferido), key=lambda c: c.chave.contrato_id)
    anexos_conferidos = [a for a in validacao.anexos if a.conferido]
    ids = [c.chave.contrato_id for c in conferidos]
    try:
        con = abrir_somente_leitura(db)
    except ErroDiagnostico as erro:
        raise ErroAvaliacao(str(erro)) from None
    try:
        if modo == MODO_ARMAZENADO:
            regs = _lidas(con, ids)
        else:
            regs = {cid: _analisar(con, cid, modo, ocr_minimo) for cid in ids}
        leitura = _estatistica_leitura(con, ids, ocr_minimo)
    except sqlite3.Error as erro:
        raise ErroAvaliacao(f"não foi possível ler o banco ({type(erro).__name__}). Confira se é o banco do app "
                            "(data/contratos.db).") from None
    finally:
        con.close()

    pares: dict[str, list[Par]] = {campo: [] for campo in CAMPOS}
    indeterminados = {"confidencialidade": 0, "lgpd": 0}
    erros: list[LinhaErro] = []
    for c in conferidos:
        cid = c.chave.contrato_id
        reg = regs.get(cid)
        for campo in CAMPOS:
            verdade, data_verdade = _verdade(campo, c)
            if campo in ("confidencialidade", "lgpd") and verdade == "indeterminado":
                indeterminados[campo] += 1
                continue
            previsao = prever(campo, reg)
            certo = acertou(campo, verdade, data_verdade, previsao)
            pares[campo].append(Par(verdade, previsao.rotulo, previsao.status, certo, _positiva(campo, verdade)))
            if not certo:
                erros.append(LinhaErro(cid, campo, verdade, previsao.rotulo, causa_do_erro(campo, reg)))

    return Resultado(
        data=hoje,
        modo=modo,
        gabarito=Path(pasta).resolve().name or str(pasta),
        contratos=len(conferidos),
        sem_analise=sum(1 for cid in ids if regs.get(cid) is None),
        documentos=_classificar_documentos(anexos_conferidos, regs),
        campos={campo: calcular_metricas(pares[campo]) for campo in CAMPOS},
        indeterminados=indeterminados,
        erros=erros,
        leitura=leitura,
        ocr_minimo=ocr_minimo,
    )


def _pct(x: float | None) -> str:
    return "n/d" if x is None else f"{x * 100:.1f}%".replace(".", ",")


def _num(x: float | None, casas: int = 4) -> str:
    return "n/d" if x is None else f"{x:.{casas}f}".replace(".", ",")


def _tabela(cabecalhos: list[str], linhas: list[list]) -> str:
    saida = ["| " + " | ".join(cabecalhos) + " |", "|" + "---|" * len(cabecalhos)]
    for linha in linhas:
        saida.append("| " + " | ".join("-" if v is None else str(v) for v in linha) + " |")
    return "\n".join(saida)


def _previsoes_da_matriz(matriz: dict) -> list[str]:
    presentes = {p for linha in matriz.values() for p in linha}
    return sorted(presentes, key=lambda p: (p == SEM_RESPOSTA, p))


def gerar_relatorio(r: Resultado) -> str:
    docs = r.documentos
    linhas = [
        "# Avaliação do acerto",
        "",
        f"- Data: {r.data.isoformat()}",
        f"- Modo: {MODO_TEXTO[r.modo]}",
        f"- Gabarito: pasta `{r.gabarito}`",
        f"- Contratos conferidos: {r.contratos} · documentos conferidos: {docs['conferidos']}",
        f"- Contratos sem análise utilizável: {r.sem_analise}",
        f"- Fora das métricas (indeterminado no gabarito): confidencialidade {r.indeterminados['confidencialidade']}, "
        f"LGPD {r.indeterminados['lgpd']}",
        "",
        "## Métricas por campo",
        "",
        _tabela(["Campo", "n", "Cobertura", "Acurácia", "Acurácia (respondidos)", "Precisão do confirmado",
                 "Wilson 95% (inferior)", "Precisão dos positivos", "Recall dos positivos", "Falso ausente",
                 "Critério"],
                [[NOME_CAMPO[c], m["n"], _pct(m["cobertura"]), _pct(m["acuracia"]),
                  _pct(m["acuracia_respondidos"]), _pct(m["precisao_confirmado"]), _num(m["wilson"]),
                  _pct(m["precisao_positivos"]), _pct(m["recall_positivos"]),
                  f"{m['falso_ausente']} de {m['positivos_verdade']} ({_pct(m['taxa_falso_ausente'])})",
                  "passa" if m["criterio"] else "não passa"]
                 for c, m in ((c, r.campos[c]) for c in CAMPOS)]),
        "",
        "O critério de aprovação (só informativa aqui) passa com precisão do confirmado ≥ 98%, Wilson ≥ 95%, n ≥ 30 e falso "
        "ausente = 0.",
        "",
        "## Falso ausente (métrica mais importante)",
        "",
        "Falso ausente é a análise dizer \"ausente\" quando o campo existe no contrato. Conta sobre os positivos da "
        "verdade.",
        "",
    ]
    for c in CAMPOS:
        m = r.campos[c]
        linhas.append(f"- {NOME_CAMPO[c]}: {m['falso_ausente']} de {m['positivos_verdade']} "
                      f"({_pct(m['taxa_falso_ausente'])})")
    linhas += ["", "## Matriz verdade × previsão", ""]
    for c in CAMPOS:
        matriz = r.campos[c]["matriz"]
        previsoes = _previsoes_da_matriz(matriz)
        linhas += [f"### {NOME_CAMPO[c]}", ""]
        linhas.append(_tabela(["Verdade \\ previsão", *previsoes],
                              [[verdade, *[matriz[verdade].get(p, 0) for p in previsoes]]
                               for verdade in sorted(matriz)]) if matriz else "_Sem linhas no gabarito._")
        linhas.append("")
    linhas += [
        "## Documentos",
        "",
        f"- Conferidos: {docs['conferidos']}",
        f"- Com previsão da IA (avaliados): {docs['avaliados']}",
        f"- Acertos do tipo: {docs['certos']}",
        f"- Acurácia do tipo: {_pct(docs['acuracia'])}",
        f"- Sem previsão (n/d: análise antiga sem o mapa de documentos, ou sem análise): {docs['sem_previsao']}",
        "",
    ]
    lei = r.leitura
    linhas += [
        "## Leitura (documentos dos contratos conferidos)",
        "",
        f"- Documentos baixados: {lei['baixados']}",
        f"- Páginas: {lei['paginas']} (com OCR: {lei['paginas_ocr']})",
        f"- Confiança média do OCR: {_num(lei['confianca_media'], 1)}",
        f"- Páginas abaixo de {_num(lei['ocr_minimo'], 0)} de confiança: {lei['paginas_abaixo_minimo']}",
    ]
    if lei["nao_lidos_por_status"]:
        linhas += ["", _tabela(["Status do texto (não lido)", "Documentos"],
                               [[s, n] for s, n in sorted(lei["nao_lidos_por_status"].items())])]
    else:
        linhas.append("- Documentos não lidos: nenhum")
    linhas += ["", "## Erros", ""]
    causas = Counter(e.causa for e in r.erros)
    linhas.append(_tabela(["Causa", "Linhas"], [[c, causas.get(c, 0)] for c in CAUSAS]))
    linhas.append("")
    if r.erros:
        ordem = {c: i for i, c in enumerate(CAMPOS)}
        linhas.append(_tabela(["ContratoId", "Campo", "Verdade", "Previsão", "Causa"],
                              [[e.contrato_id, NOME_CAMPO[e.campo], e.verdade, e.previsao, e.causa]
                               for e in sorted(r.erros, key=lambda e: (e.contrato_id, ordem[e.campo]))]))
    else:
        linhas.append("Nenhum erro nem resposta ausente.")
    return "\n".join(linhas) + "\n"


def caminho_padrao(hoje: date) -> Path:
    return PASTA_AVALIACOES / f"{hoje.isoformat()}-avaliacao.md"


def gravar_relatorio(texto: str, base: Path) -> Path:
    n = 1
    while True:
        alvo = base if n == 1 else base.with_name(f"{base.stem}-{n}{base.suffix}")
        try:
            fd = os.open(alvo, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            n += 1
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(texto)
        return alvo
