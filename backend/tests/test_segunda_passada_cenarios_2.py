import json

from app.ai import segunda_passada as sp
from app.ai.consolidacao import consolidar, docs_do_contexto
from app.ai.detectores import detectar
from app.ai.esquema import RespostaV2
from app.ai.evidencia import paginas_do_mapa
from app.ai.prompt import montar_mensagem
from app.config import Settings

CONTRATO = {"agreement_number": "SINT-18R2", "supplier": "Fornecedor Sintético", "description": "Serviço sintético",
            "start_date": "2025-01-01", "end_date": "2027-12-31"}

VIG_INICIO = "A vigência deste contrato é de 12 meses a partir de 01/03/2025, prorrogável por acordo sintético."
VIG_INTERVALO = "A vigência é de 01/03/2025 a 28/02/2026, conforme o cronograma sintético."
VIG_PRAZO_SEM_INICIO = "O prazo de vigência é de 12 meses."
IPCA_CLAUSULA = "Os preços serão reajustados anualmente pelo IPCA acumulado."
PERCENTUAL = "O reajuste anual será de 5% ao ano sobre o valor vigente."
SEM_REAJUSTE_E_IPCA = "Os preços serão reajustados pelo IPCA. Não haverá reajuste no primeiro ano."
NAO_SERA_APLICADO = "Não será aplicado reajuste neste contrato."
BANCARIO = "As partes respeitam o sigilo bancário das contas sintéticas."
SIGILO_CLAUSULA = "As partes manterão sigilo sobre as informações sintéticas trocadas."


def _ajustes(**campos):
    base = {"ai_mode": "mock", "ai_mock_atraso": 0, "ai_mock_falhas": False}
    return Settings(_env_file=None, **{**base, **campos})


def _paginas_em_texto(*paginas):
    return "".join(f"--- Página {n} ---\n{t}\n" for n, t in enumerate(paginas, start=1))


def _resposta(decisao, valor=None, motivo=None, trecho=None, pagina=1, prazo=None):
    evidencia = None if trecho is None else {"documento": "D1", "pagina": pagina, "trecho": trecho}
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


def _caso(texto, *respostas, inicio="2025-01-01", ajustes=None):
    anexos = [{"attached_document_id": 100, "file_name": "sintetico.pdf", "categoria": "principal",
               "versao_contrato": 1, "data": "2025-01-01T00:00:00", "texto": texto, "texto_status": "ok"}]
    _, _, mapa = montar_mensagem(CONTRATO, anexos, 100_000)
    paginas = paginas_do_mapa(mapa)
    candidatos = detectar({rotulo: {n: p.texto for n, p in por.items()} for rotulo, por in paginas.items()})
    resp = RespostaV2.model_validate(_resp_vazia())
    cons = consolidar(resp, [], docs_do_contexto(mapa, anexos), candidatos, inicio)
    chamar = Falso(*respostas)
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, candidatos, chamar,
                                                 ajustes or _ajustes(), inicio)
    return cons, novo, resumo, avisos, chamar


def test_reajuste_sem_reajuste_contrariado_por_indice_na_mesma_pagina_fica_conflito():
    cons, novo, resumo, _avisos, chamar = _caso(
        _paginas_em_texto(SEM_REAJUSTE_E_IPCA),
        _resposta("confirmado", "sem_reajuste", trecho=SEM_REAJUSTE_E_IPCA))
    assert cons.reajuste.status == "conflito" and chamar.recebidas == 1
    assert novo.reajuste.status == "conflito"
    assert "detector encontrou índice (IPCA) em D1 p.1" in novo.reajuste.motivos
    assert next(c["motivo"] for c in resumo["campos"] if c["campo"] == "reajuste") == sp.MOTIVO_CONTRARIADO


def test_indice_contrariado_por_percentual_forte_no_mesmo_trecho_fica_conflito():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(PERCENTUAL),
        _resposta("confirmado", "IPCA", trecho=PERCENTUAL))
    assert novo.reajuste.status == "conflito"
    assert "detector encontrou outro índice (percentual_fixo) em D1 p.1" in novo.reajuste.motivos


def test_contrariado_nao_faz_chamada_extra_e_nao_gasta_teto():
    _cons, novo, resumo, _avisos, chamar = _caso(
        _paginas_em_texto(IPCA_CLAUSULA),
        _resposta("confirmado", "IGP-M", trecho=IPCA_CLAUSULA),
        ajustes=_ajustes(ai_segunda_passada_max=2))
    assert novo.reajuste.status == "conflito"
    assert chamar.recebidas == 1 and resumo["chamadas"] == 1


def test_contrariado_nao_vaza_texto_para_resumo_nem_avisos():
    _cons, _novo, resumo, avisos, _chamar = _caso(
        _paginas_em_texto(IPCA_CLAUSULA),
        _resposta("confirmado", "IGP-M", trecho=IPCA_CLAUSULA))
    texto_resumo = json.dumps(resumo, ensure_ascii=False)
    assert "IPCA" not in texto_resumo and "acumulado" not in texto_resumo
    assert avisos == []
    assert resumo["resolvidos"] == 0


def test_vigencia_data_do_fim_do_intervalo_do_texto_confirma():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(VIG_INTERVALO),
        _resposta("confirmado", "2026-02-28", trecho=VIG_INTERVALO))
    assert novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2026-02-28"


def test_vigencia_data_diferente_do_fim_do_intervalo_fica_conflito():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(VIG_INTERVALO),
        _resposta("confirmado", "2026-12-31", trecho=VIG_INTERVALO))
    assert novo.vigencia.status == "conflito"
    assert "detector encontrou prazo ou data de fim diferente em D1 p.1" in novo.vigencia.motivos


def test_prazo_com_inicio_do_trecho_fecha_no_fim_do_intervalo_e_confirma():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(VIG_INTERVALO),
        _resposta("confirmado", None, trecho=VIG_INTERVALO, prazo=12))
    assert novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2026-02-28"


def test_prazo_sem_data_no_texto_confirma_com_calculo_do_erp():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(VIG_PRAZO_SEM_INICIO),
        _resposta("confirmado", None, trecho=VIG_PRAZO_SEM_INICIO, prazo=12))
    assert novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2025-12-31"
    assert novo.vigencia.motivos[-1] == sp.MOTIVO_CONFIRMADO


def test_expoe_falha_vigencia_por_prazo_ignora_inicio_escrito_no_texto():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(VIG_INICIO),
        _resposta("confirmado", None, trecho=VIG_INICIO, prazo=12))
    assert novo.vigencia.status == "conflito" or novo.vigencia.valor == "2026-02-28", (
        f"confirmou {novo.vigencia.valor} com trecho que dá início em 01/03/2025 (fim pelo texto: 2026-02-28)")


def test_expoe_falha_vigencia_por_data_errada_com_inicio_no_texto():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(VIG_INICIO),
        _resposta("confirmado", "2025-12-31", trecho=VIG_INICIO))
    assert not (novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2025-12-31"), (
        "confirmou 2025-12-31 com trecho que dá início em 01/03/2025")


def test_expoe_falha_confidencialidade_confirmada_so_com_sigilo_bancario():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(BANCARIO, SIGILO_CLAUSULA),
        _resposta("confirmado", "sim", trecho=BANCARIO, pagina=1))
    assert novo.confidencialidade.status != "confirmado", (
        "confirmou confidencialidade com trecho que é só sigilo bancário")


def test_expoe_falha_reajuste_confirmado_contra_texto_sem_reajuste_nao_detectado():
    _cons, novo, _resumo, _avisos, _chamar = _caso(
        _paginas_em_texto(NAO_SERA_APLICADO, IPCA_CLAUSULA),
        _resposta("confirmado", "IPCA", trecho=NAO_SERA_APLICADO, pagina=1))
    assert not (novo.reajuste.status == "confirmado" and novo.reajuste.valor == "IPCA"), (
        "confirmou IPCA com trecho que diz que não será aplicado reajuste")
