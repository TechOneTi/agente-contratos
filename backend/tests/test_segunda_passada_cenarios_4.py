import pytest
import json

from app.ai import segunda_passada as sp
from app.ai.consolidacao import consolidar, docs_do_contexto
from app.ai.detectores import detectar
from app.ai.esquema import RespostaV2
from app.ai.evidencia import paginas_do_mapa, verificar
from app.ai.prompt import montar_mensagem
from app.config import Settings

CONTRATO = {"agreement_number": "SINT-18R4", "supplier": "Fornecedor Sintético", "description": "Serviço sintético",
            "start_date": "2025-01-01", "end_date": "2027-12-31"}

NEGA_CONFIDENCIAL = "Não há cláusula de confidencialidade neste contrato."
NEGA_LGPD = "A LGPD não se aplica a este contrato."
VEDA_IPCA = "Fica vedado o reajuste pelo IPCA durante a vigência deste contrato."
NEGA_IPCA_E_SEM = "Os preços não serão reajustados pelo IPCA neste contrato."
NAO_HAVERA_IPCA = "Não haverá reajuste pelo IPCA neste contrato."
PRAZO_24 = "A vigência deste contrato é de 24 meses a partir de 01/03/2025."
CONFIDENCIAL_SIM = "As partes manterão a confidencialidade das informações trocadas."


def _ajustes(**campos):
    base = {"ai_mode": "mock", "ai_mock_atraso": 0, "ai_mock_falhas": False}
    return Settings(_env_file=None, **{**base, **campos})


def _paginas_em_texto(*paginas):
    return "".join(f"--- Página {n} ---\n{t}\n" for n, t in enumerate(paginas, start=1))


def _resposta(decisao, valor=None, motivo=None, trecho=None, pagina=1, prazo=None, documento="D1"):
    evidencia = None if trecho is None else {"documento": documento, "pagina": pagina, "trecho": trecho}
    return json.dumps({"decisao": decisao, "valor": valor, "motivo": motivo, "evidencia": evidencia,
                       "valor_prazo_meses": prazo}, ensure_ascii=False)


class Falso:
    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.recebidas = 0

    def __call__(self, sistema, mensagens):
        resposta = self.respostas[min(self.recebidas, len(self.respostas) - 1)]
        self.recebidas += 1
        return resposta, "falso:teste"


def _resp_vazia():
    return {"documentos": [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None}],
            "reajuste": {"achados": [], "sem_reajuste": None}, "confidencialidade": {"achados": []},
            "lgpd": {"achados": []}, "vigencia": {"achados": []},
            "resumo": "Resumo sintético.", "confianca": "alta", "observacoes": None}


def _mundo(texto):
    anexos = [{"attached_document_id": 100, "file_name": "sintetico.pdf", "categoria": "principal",
               "versao_contrato": 1, "data": "2025-01-01T00:00:00", "texto": texto, "texto_status": "ok"}]
    _, _, mapa = montar_mensagem(CONTRATO, anexos, 100_000)
    paginas = paginas_do_mapa(mapa)
    candidatos = detectar({rotulo: {n: p.texto for n, p in por.items()} for rotulo, por in paginas.items()})
    return anexos, mapa, paginas, candidatos


def _caso(texto, *respostas, inicio="2025-01-01", ajustes=None):
    anexos, mapa, paginas, candidatos = _mundo(texto)
    resp = RespostaV2.model_validate(_resp_vazia())
    cons = consolidar(resp, [], docs_do_contexto(mapa, anexos), candidatos, inicio)
    chamar = Falso(*respostas)
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, candidatos, chamar,
                                                 ajustes or _ajustes(), inicio)
    return cons, novo, resumo, avisos, chamar, candidatos, paginas


@pytest.mark.xfail(strict=True, reason="negação/veto no trecho não é detectada (lacuna conhecida, também na 1ª passada); com AUTO_CONFIRMAR desligado todo confirmado vai para revisão")
def test_falha_confidencialidade_negada_no_trecho_nao_confirma_sim():
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(NEGA_CONFIDENCIAL), _resposta("confirmado", "sim", trecho=NEGA_CONFIDENCIAL, pagina=1))
    assert not (novo.confidencialidade.status == "confirmado" and novo.confidencialidade.valor == "sim"), (
        "confirmou confidencialidade com trecho que diz que não há cláusula de confidencialidade")


@pytest.mark.xfail(strict=True, reason="negação/veto no trecho não é detectada (lacuna conhecida, também na 1ª passada); com AUTO_CONFIRMAR desligado todo confirmado vai para revisão")
def test_falha_lgpd_negada_no_trecho_nao_confirma_sim():
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(NEGA_LGPD), _resposta("confirmado", "sim", trecho=NEGA_LGPD, pagina=1))
    assert not (novo.lgpd.status == "confirmado" and novo.lgpd.valor == "sim"), (
        "confirmou LGPD com trecho que diz que a LGPD não se aplica")


@pytest.mark.xfail(strict=True, reason="negação/veto no trecho não é detectada (lacuna conhecida, também na 1ª passada); com AUTO_CONFIRMAR desligado todo confirmado vai para revisão")
def test_falha_reajuste_vedado_no_trecho_nao_confirma_ipca():
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(VEDA_IPCA), _resposta("confirmado", "IPCA", trecho=VEDA_IPCA, pagina=1))
    assert not (novo.reajuste.status == "confirmado" and novo.reajuste.valor == "IPCA"), (
        "confirmou IPCA com trecho que veda o reajuste pelo IPCA")


@pytest.mark.xfail(strict=True, reason="negação/veto no trecho não é detectada (lacuna conhecida, também na 1ª passada); com AUTO_CONFIRMAR desligado todo confirmado vai para revisão")
def test_falha_vigencia_indeterminada_com_prazo_de_revisao_no_trecho_nao_confirma_data_fixa():
    texto = "Vigência indeterminada. O prazo de 12 meses refere-se apenas à revisão de preços."
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(texto), _resposta("confirmado", "2026-12-31", trecho=texto, pagina=1), inicio=None)
    assert not (novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2026-12-31"), (
        "confirmou data fixa com trecho que diz 'vigência indeterminada'")


def test_controle_negacao_com_sem_reajuste_forte_fica_conflito():
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(NAO_HAVERA_IPCA), _resposta("confirmado", "IPCA", trecho=NAO_HAVERA_IPCA))
    assert novo.reajuste.status == "conflito"
    assert novo.reajuste.motivos[-1] == sp.MOTIVO_CONTRARIADO or "cláusula sem reajuste" in " ".join(novo.reajuste.motivos)


def test_controle_nao_serao_reajustados_com_ipca_fica_conflito():
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(NEGA_IPCA_E_SEM), _resposta("confirmado", "IPCA", trecho=NEGA_IPCA_E_SEM))
    assert novo.reajuste.status == "conflito"


def test_controle_prazo_24_confirmado_como_12_fica_conflito():
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(PRAZO_24), _resposta("confirmado", None, trecho=PRAZO_24, prazo=12))
    assert novo.vigencia.status == "conflito"


def test_controle_confidencialidade_positiva_confirma():
    _cons, novo, _resumo, _avisos, _chamar, _cands, _pag = _caso(
        _paginas_em_texto(CONFIDENCIAL_SIM), _resposta("confirmado", "sim", trecho=CONFIDENCIAL_SIM))
    assert novo.confidencialidade.status == "confirmado" and novo.confidencialidade.valor == "sim"


def test_controle_faixa_de_junção_cobre_as_duas_paginas_com_o_trecho():
    anexos, mapa, paginas, candidatos = _mundo(_paginas_em_texto("Os preços serão reajustados pelo",
                                                                  "IPCA acumulado nos últimos doze meses. Outra frase."))
    trecho = "Os preços serão reajustados pelo IPCA acumulado nos últimos doze meses."
    conferida = verificar(trecho, "D1", 1, paginas)
    assert conferida.verificada and tuple(conferida.paginas_encontradas) == (1, 2)
    faixas = sp._faixas_do_trecho(conferida, paginas)
    assert set(faixas) == {1, 2}
    pedaco_1 = paginas["D1"][1].texto[faixas[1][0]:faixas[1][1]]
    pedaco_2 = paginas["D1"][2].texto[faixas[2][0]:faixas[2][1]]
    assert pedaco_1 == "Os preços serão reajustados pelo"
    assert pedaco_2 == "IPCA acumulado nos últimos doze meses."
    assert "Outra frase" not in pedaco_2
