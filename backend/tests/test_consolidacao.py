import ast
import json
from datetime import date
from pathlib import Path

import pytest

from app.ai.consolidacao import (
    STATUS, Consolidado, DocInfo, colunas_antigas, consolidar, docs_do_contexto, cobertura, somar_meses,
)
from app.ai.detectores import Candidato
from app.ai.esquema import Evidencia, RespostaV2
from app.ai.prompt import montar_mensagem

TRECHO = "Trecho sintético sobre o índice de reajuste acordado."
CONSOLIDACAO = Path(__file__).resolve().parent.parent / "app" / "ai" / "consolidacao.py"


def _resposta(documentos=(), reajuste=(), sem_reajuste=None, confidencialidade=(), lgpd=(), vigencia=()):
    return RespostaV2.model_validate({
        "documentos": [dict(d) for d in documentos],
        "reajuste": {"achados": [dict(a) for a in reajuste], "sem_reajuste": sem_reajuste},
        "confidencialidade": {"achados": [dict(a) for a in confidencialidade]},
        "lgpd": {"achados": [dict(a) for a in lgpd]},
        "vigencia": {"achados": [dict(a) for a in vigencia]},
        "resumo": "Resumo sintético.",
        "confianca": "alta",
        "observacoes": None,
    })


def _doc(id_, tipo, data=None):
    return {"id": id_, "tipo": tipo, "data_documento": data}


def _indice(indice, papel="principal", documento="D1", pagina=2, trecho=TRECHO):
    return {"indice": indice, "papel": papel, "periodicidade": "anual", "documento": documento,
            "pagina": pagina, "trecho": trecho}


def _citacao(documento="D1", pagina=2, trecho=TRECHO):
    return {"documento": documento, "pagina": pagina, "trecho": trecho}


def _vig(tipo, documento="D1", pagina=3, data_fim=None, prazo_meses=None, inicio_referencia=None):
    return {"tipo": tipo, "data_fim": data_fim, "prazo_meses": prazo_meses, "inicio_referencia": inicio_referencia,
            "documento": documento, "pagina": pagina, "trecho": TRECHO}


def _ev(caminho, documento="D1", pagina=2, verificada=True, paginas=None):
    return {
        "caminho": caminho, "documento": documento, "pagina": pagina, "verificada": verificada,
        "score": 100.0 if verificada else 40.0,
        "documento_encontrado": documento if verificada else None,
        "paginas_encontradas": ((paginas if paginas is not None else [pagina]) if verificada else []),
        "pagina_corrigida": False, "documento_corrigido": False,
        "inicio": 0 if verificada else None, "fim": 10 if verificada else None,
        "motivo": "exato" if verificada else "nao_encontrado",
    }


def _info(rotulo, categoria=None, versao=None, data=None, texto="ok", situacao="enviado", atual=False, baixa=0):
    return DocInfo(rotulo=rotulo, attached_document_id=int(rotulo[1:]) * 100, categoria=categoria,
                   versao_contrato=versao, data_anexo=data, texto_status=texto, situacao=situacao,
                   principal_atual=atual, paginas_baixa_confianca=baixa)


def _principal(rotulo="D1", versao=1, data=None, **kw):
    return _info(rotulo, categoria="principal", versao=versao, data=data, atual=True, **kw)


def _cand(campo, valor, forca, documento="D1", pagina=2):
    return Candidato(campo=campo, valor=valor, forca=forca, documento=documento, pagina=pagina, inicio=0, fim=10)


def _consolidar(resp, evidencias=(), docs=None, candidatos=(), inicio_erp=None):
    return consolidar(resp, list(evidencias), docs if docs is not None else {"D1": _principal()},
                      list(candidatos), inicio_erp)


def c01_contrato_ipca_verificado():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA")])

    def verificar(c):
        assert c.reajuste.status == "confirmado"
        assert c.reajuste.valor == "IPCA"
        assert c.reajuste.caminho == "reajuste.achados[0]"
        assert c.cobertura == "completa", c.motivos_cobertura
    return (resp, [_ev("reajuste.achados[0]")], {"D1": _principal()}, [], None), verificar


def c02_aditivo_mais_recente_igpm():
    resp = _resposta(
        documentos=[_doc("D1", "contrato", "2024-03-01"), _doc("D2", "aditivo", "2025-06-01")],
        reajuste=[_indice("IPCA", documento="D1", pagina=2), _indice("IGP-M", documento="D2", pagina=3)],
    )
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 3)]
    docs = {"D1": _principal(), "D2": _info("D2")}

    def verificar(c):
        assert c.reajuste.status == "confirmado"
        assert c.reajuste.valor == "IGP-M"
        assert c.reajuste.caminho == "reajuste.achados[1]"
        assert c.reajuste.documento == "D2"
    return (resp, evidencias, docs, [], None), verificar


def c03_principal_vence_substituto_no_mesmo_documento():
    resp = _resposta(
        documentos=[_doc("D1", "contrato")],
        reajuste=[_indice("IPCA", papel="principal", pagina=2), _indice("IGP-M", papel="substituto", pagina=3)],
    )
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D1", 3)]

    def verificar(c):
        assert c.reajuste.status == "confirmado"
        assert c.reajuste.valor == "IPCA"
        assert c.reajuste.caminho == "reajuste.achados[0]"
    return (resp, evidencias, {"D1": _principal()}, [], None), verificar


def c04_aditivo_sem_data_usa_criacao_no_oracle():
    resp = _resposta(
        documentos=[_doc("D1", "contrato", "2024-01-10"), _doc("D2", "aditivo", None)],
        reajuste=[_indice("IPCA", documento="D1", pagina=2), _indice("IGP-M", documento="D2", pagina=3)],
    )
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 3)]
    docs = {"D1": _principal(data="2024-01-10"), "D2": _info("D2", data="2025-07-01")}

    def verificar(c):
        assert c.reajuste.valor == "IGP-M"
        assert c.reajuste.documento == "D2"
    return (resp, evidencias, docs, [], None), verificar


def c05_email_recente_nao_derruba_contrato():
    resp = _resposta(
        documentos=[_doc("D1", "contrato"), _doc("D3", "email", "2026-01-01")],
        reajuste=[_indice("IPCA", documento="D1", pagina=2), _indice("IGP-M", documento="D3", pagina=1)],
    )
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D3", 1)]
    docs = {"D1": _principal(), "D3": _info("D3", data="2026-01-01")}

    def verificar(c):
        assert c.reajuste.status == "confirmado"
        assert c.reajuste.valor == "IPCA"
        assert c.reajuste.documento == "D1"
    return (resp, evidencias, docs, [], None), verificar


def c06_versao_anterior_vale_quando_atual_nada_diz():
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato")],
                     reajuste=[_indice("IPCA", documento="D1", pagina=2)])
    docs = {"D1": _info("D1", categoria="principal", versao=1), "D2": _principal("D2", versao=2)}

    def verificar(c):
        assert c.reajuste.status == "confirmado"
        assert c.reajuste.valor == "IPCA"
        assert c.reajuste.documento == "D1"
    return (resp, [_ev("reajuste.achados[0]", "D1", 2)], docs, [], None), verificar


def c07_versao_atual_vence_versao_anterior():
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato")],
                     reajuste=[_indice("IPCA", documento="D1", pagina=2), _indice("INPC", documento="D2", pagina=2)])
    docs = {"D1": _info("D1", categoria="principal", versao=1), "D2": _principal("D2", versao=2)}
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 2)]

    def verificar(c):
        assert c.reajuste.valor == "INPC"
        assert c.reajuste.documento == "D2"
    return (resp, evidencias, docs, [], None), verificar


def c08_dois_aditivos_mesma_data_contradizem():
    resp = _resposta(
        documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo", "2025-03-01"), _doc("D3", "aditivo", "2025-03-01")],
        reajuste=[_indice("IPCA", documento="D2", pagina=2), _indice("IGP-M", documento="D3", pagina=2)],
    )
    evidencias = [_ev("reajuste.achados[0]", "D2", 2), _ev("reajuste.achados[1]", "D3", 2)]
    docs = {"D1": _principal(), "D2": _info("D2"), "D3": _info("D3")}

    def verificar(c):
        assert c.reajuste.status == "conflito"
        assert any("documentos contraditórios" in m for m in c.reajuste.motivos), c.reajuste.motivos
    return (resp, evidencias, docs, [], None), verificar


def c09_unico_achado_nao_verificado_conflito():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])

    def verificar(c):
        assert c.reajuste.status == "conflito"
        assert c.reajuste.motivos == ["evidência não conferida no texto (D1 p.2)"], c.reajuste.motivos
    return (resp, [_ev("reajuste.achados[0]", "D1", 2, verificada=False)], {"D1": _principal()}, [], None), verificar


def c10_sem_achado_detector_forte_conflito():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    cands = [_cand("indice", "IPCA", "forte", "D1", 3)]

    def verificar(c):
        assert c.reajuste.status == "conflito"
        assert c.reajuste.motivos == ["detector encontrou indício em D1 p.3 e a IA não"], c.reajuste.motivos
    return (resp, [], {"D1": _principal()}, cands, None), verificar


def c11_sem_achado_detector_fraco_ausente():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    cands = [_cand("indice", "IPCA", "fraca", "D1", 3)]

    def verificar(c):
        assert c.reajuste.status == "ausente"
        assert c.cobertura == "completa"
    return (resp, [], {"D1": _principal()}, cands, None), verificar


def c12_sem_achado_contrato_principal_nao_anexado_indeterminado():
    resp = _resposta(documentos=[_doc("D1", "outro")])
    docs = {"D1": _info("D1", categoria="suporte")}

    def verificar(c):
        assert c.reajuste.status == "indeterminado"
        assert "contrato principal não anexado" in c.reajuste.motivos
        assert c.contrato_principal_presente is False
    return (resp, [], docs, [], None), verificar


def c13_sem_achado_anexo_parcial_indeterminado():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    docs = {"D1": _principal(texto="parcial")}

    def verificar(c):
        assert c.reajuste.status == "indeterminado"
        assert any("lido parcialmente" in m for m in c.reajuste.motivos), c.reajuste.motivos
    return (resp, [], docs, [], None), verificar


def c14_sem_reajuste_verificado_confirmado():
    resp = _resposta(documentos=[_doc("D1", "contrato")], sem_reajuste=_citacao("D1", 2))

    def verificar(c):
        assert c.reajuste.status == "confirmado"
        assert c.reajuste.valor == "sem_reajuste"
        assert c.reajuste.caminho == "reajuste.sem_reajuste"
    return (resp, [_ev("reajuste.sem_reajuste", "D1", 2)], {"D1": _principal()}, [], None), verificar


def c15_sem_reajuste_e_indice_no_mesmo_documento_conflito():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    resp.reajuste.sem_reajuste = Evidencia(documento="D1", pagina=5, trecho=TRECHO)
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.sem_reajuste", "D1", 5)]

    def verificar(c):
        assert c.reajuste.status == "conflito"
        assert "documento diz que há e que não há reajuste (D1)" in c.reajuste.motivos
    return (resp, evidencias, {"D1": _principal()}, [], None), verificar


def c16_detector_forte_outro_indice_no_mesmo_lugar_conflito():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    cands = [_cand("indice", "IGP-M", "forte", "D1", 2)]

    def verificar(c):
        assert c.reajuste.status == "conflito"
        assert c.reajuste.motivos == ["detector encontrou outro índice (IGP-M) em D1 p.2"], c.reajuste.motivos
    return (resp, [_ev("reajuste.achados[0]", "D1", 2)], {"D1": _principal()}, cands, None), verificar


def c17_confidencialidade_verificada_no_suporte_confirmada():
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D3", "outro")],
                     confidencialidade=[_citacao("D3", 4)])
    docs = {"D1": _principal(), "D3": _info("D3", categoria="suporte")}

    def verificar(c):
        assert c.confidencialidade.status == "confirmado"
        assert c.confidencialidade.valor == "sim"
        assert c.confidencialidade.documento == "D3"
    return (resp, [_ev("confidencialidade.achados[0]", "D3", 4)], docs, [], None), verificar


def c18_sigilo_bancario_fraco_sem_achado_ausente():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    cands = [_cand("confidencialidade", "sim", "fraca", "D1", 4)]

    def verificar(c):
        assert c.confidencialidade.status == "ausente"
    return (resp, [], {"D1": _principal()}, cands, None), verificar


def c19_lgpd_sem_achado_detector_forte_conflito():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    cands = [_cand("lgpd", "sim", "forte", "D1", 5)]

    def verificar(c):
        assert c.lgpd.status == "conflito"
        assert c.lgpd.motivos == ["detector encontrou indício em D1 p.5 e a IA não"]
    return (resp, [], {"D1": _principal()}, cands, None), verificar


def c20_vigencia_data_fim_confirmada():
    resp = _resposta(documentos=[_doc("D1", "contrato")], vigencia=[_vig("data_fim", data_fim="2026-12-31")])

    def verificar(c):
        assert c.vigencia.status == "confirmado"
        assert c.vigencia.valor == "2026-12-31"
        assert c.vigencia_calculada is False
        assert c.vigencia_tipo == "data_fim"
    return (resp, [_ev("vigencia.achados[0]", "D1", 3)], {"D1": _principal()}, [], None), verificar


def c21_prazo_12_meses_calculado():
    resp = _resposta(documentos=[_doc("D1", "contrato")],
                     vigencia=[_vig("prazo_meses", prazo_meses=12, inicio_referencia="2025-01-31")])

    def verificar(c):
        assert c.vigencia.status == "confirmado"
        assert c.vigencia.valor == "2026-01-30"
        assert c.vigencia_calculada is True
    return (resp, [_ev("vigencia.achados[0]", "D1", 3)], {"D1": _principal()}, [], None), verificar


def c22_prazo_1_mes_fim_de_fevereiro_bissexto():
    resp = _resposta(documentos=[_doc("D1", "contrato")],
                     vigencia=[_vig("prazo_meses", prazo_meses=1, inicio_referencia="2024-01-31")])

    def verificar(c):
        assert c.vigencia.valor == "2024-02-28"
        assert c.vigencia_calculada is True
    return (resp, [_ev("vigencia.achados[0]", "D1", 3)], {"D1": _principal()}, [], None), verificar


def c23_prazo_sem_inicio_nem_erp_data_nula_com_motivo():
    resp = _resposta(documentos=[_doc("D1", "contrato")], vigencia=[_vig("prazo_meses", prazo_meses=12)])

    def verificar(c):
        assert c.vigencia.status == "confirmado"
        assert c.vigencia.valor is None
        assert c.vigencia.motivos == ["prazo de 12 meses sem data de início"], c.vigencia.motivos
        assert c.vigencia_calculada is True
    return (resp, [_ev("vigencia.achados[0]", "D1", 3)], {"D1": _principal()}, [], None), verificar


def c24_aditivo_prorroga_vigencia():
    resp = _resposta(
        documentos=[_doc("D1", "contrato", "2024-01-10"), _doc("D2", "aditivo", "2025-06-01")],
        vigencia=[_vig("data_fim", documento="D1", data_fim="2025-12-31"),
                  _vig("data_fim", documento="D2", pagina=2, data_fim="2026-06-30")],
    )
    evidencias = [_ev("vigencia.achados[0]", "D1", 3), _ev("vigencia.achados[1]", "D2", 2)]
    docs = {"D1": _principal(data="2024-01-10"), "D2": _info("D2", data="2025-06-01")}

    def verificar(c):
        assert c.vigencia.valor == "2026-06-30"
        assert c.vigencia.caminho == "vigencia.achados[1]"
        assert c.vigencia.documento == "D2"
    return (resp, evidencias, docs, [], None), verificar


def c25_vigencia_indeterminada():
    resp = _resposta(documentos=[_doc("D1", "contrato")], vigencia=[_vig("indeterminada")])

    def verificar(c):
        assert c.vigencia.status == "confirmado"
        assert c.vigencia.valor is None
        assert c.vigencia_tipo == "indeterminada"
        assert c.vigencia_calculada is False
    return (resp, [_ev("vigencia.achados[0]", "D1", 3)], {"D1": _principal()}, [], None), verificar


def c26_texto_cortado_cobertura_incompleta():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    docs = {"D1": _principal(situacao="cortado")}

    def verificar(c):
        assert c.reajuste.status == "confirmado"
        assert c.cobertura == "incompleta"
        assert any("texto cortado" in m for m in c.motivos_cobertura), c.motivos_cobertura
    return (resp, [_ev("reajuste.achados[0]", "D1", 2)], docs, [], None), verificar


def c27_paginas_baixa_confianca_ocr():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    docs = {"D1": _principal(baixa=3)}

    def verificar(c):
        assert c.cobertura == "incompleta"
        assert "3 páginas com baixa confiança de OCR" in c.motivos_cobertura, c.motivos_cobertura
    return (resp, [_ev("reajuste.achados[0]", "D1", 2)], docs, [], None), verificar


def c28_anexos_sem_categoria_ia_classifica_contrato():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    docs = {"D1": _info("D1", categoria=None)}

    def verificar(c):
        assert c.contrato_principal_presente is True
        assert "contrato principal não anexado" not in c.motivos_cobertura
    return (resp, [_ev("reajuste.achados[0]", "D1", 2)], docs, [], None), verificar


CENARIOS = [
    c01_contrato_ipca_verificado, c02_aditivo_mais_recente_igpm, c03_principal_vence_substituto_no_mesmo_documento,
    c04_aditivo_sem_data_usa_criacao_no_oracle, c05_email_recente_nao_derruba_contrato,
    c06_versao_anterior_vale_quando_atual_nada_diz, c07_versao_atual_vence_versao_anterior,
    c08_dois_aditivos_mesma_data_contradizem, c09_unico_achado_nao_verificado_conflito,
    c10_sem_achado_detector_forte_conflito, c11_sem_achado_detector_fraco_ausente,
    c12_sem_achado_contrato_principal_nao_anexado_indeterminado, c13_sem_achado_anexo_parcial_indeterminado,
    c14_sem_reajuste_verificado_confirmado, c15_sem_reajuste_e_indice_no_mesmo_documento_conflito,
    c16_detector_forte_outro_indice_no_mesmo_lugar_conflito, c17_confidencialidade_verificada_no_suporte_confirmada,
    c18_sigilo_bancario_fraco_sem_achado_ausente, c19_lgpd_sem_achado_detector_forte_conflito,
    c20_vigencia_data_fim_confirmada, c21_prazo_12_meses_calculado, c22_prazo_1_mes_fim_de_fevereiro_bissexto,
    c23_prazo_sem_inicio_nem_erp_data_nula_com_motivo, c24_aditivo_prorroga_vigencia,
    c25_vigencia_indeterminada, c26_texto_cortado_cobertura_incompleta, c27_paginas_baixa_confianca_ocr,
    c28_anexos_sem_categoria_ia_classifica_contrato,
]


@pytest.mark.parametrize("montar", CENARIOS, ids=lambda f: f.__name__)
def test_cenario(montar):
    args, verificar = montar()
    cons = consolidar(*args)
    assert isinstance(cons, Consolidado)
    for campo in (cons.reajuste, cons.confidencialidade, cons.lgpd, cons.vigencia):
        assert campo.status in STATUS
    verificar(cons)


@pytest.mark.parametrize("inicio, meses, esperado", [
    ((2025, 1, 31), 1, date(2025, 2, 28)),
    ((2024, 1, 31), 1, date(2024, 2, 29)),
    ((2024, 2, 29), 12, date(2025, 2, 28)),
    ((2024, 12, 31), 2, date(2025, 2, 28)),
    ((2025, 1, 31), 12, date(2026, 1, 31)),
    ((2024, 1, 31), 13, date(2025, 2, 28)),
    ((2025, 3, 15), 0, date(2025, 3, 15)),
    ((2025, 11, 30), 3, date(2026, 2, 28)),
])
def test_somar_meses(inicio, meses, esperado):
    assert somar_meses(date(*inicio), meses) == esperado


def test_somar_meses_negativo_levanta():
    with pytest.raises(ValueError):
        somar_meses(date(2025, 1, 1), -1)


def test_para_dict_sem_trecho():
    trecho_unico = "TRECHO-SINTETICO-UNICO-4242 com texto que não pode vazar"
    resp = _resposta(documentos=[_doc("D1", "contrato")],
                     reajuste=[_indice("IPCA", pagina=2, trecho=trecho_unico)],
                     confidencialidade=[{"documento": "D1", "pagina": 4, "trecho": trecho_unico}],
                     lgpd=[{"documento": "D1", "pagina": 5, "trecho": trecho_unico}],
                     vigencia=[_vig("indeterminada")])
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("confidencialidade.achados[0]", "D1", 4),
                  _ev("lgpd.achados[0]", "D1", 5), _ev("vigencia.achados[0]", "D1", 3)]
    cons = _consolidar(resp, evidencias, {"D1": _principal(baixa=2)}, [], None)
    texto = json.dumps(cons.para_dict(), ensure_ascii=False)
    assert "TRECHO-SINTETICO" not in texto
    assert "texto que não pode vazar" not in texto
    assert "caminho" in texto and "status" in texto
    assert "TRECHO" not in " ".join(cons.motivos_cobertura)


def test_para_dict_tem_as_chaves_esperadas():
    cons = _consolidar(_resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA")]),
                       [_ev("reajuste.achados[0]")], {"D1": _principal()}, [], None)
    dados = cons.para_dict()
    assert set(dados) == {"reajuste", "confidencialidade", "lgpd", "vigencia", "vigencia_tipo", "vigencia_calculada",
                          "periodicidade", "cobertura", "motivos_cobertura", "contrato_principal_presente",
                          "documentos"}
    assert set(dados["reajuste"]) == {"status", "valor", "caminho", "documento", "pagina", "motivos"}
    assert dados["periodicidade"] == "anual"


@pytest.mark.parametrize("indice, esperado", [
    ("IPCA", "IPCA"), ("IGP-M", "IGP-M"), ("INPC", "INPC"), ("INCC", "INCC"),
    ("IPCA-E", "outro"), ("percentual_fixo", "outro"), ("outro", "outro"), ("sem_reajuste", "nao_encontrado"),
])
def test_colunas_antigas_indice(indice, esperado):
    if indice == "sem_reajuste":
        resp = _resposta(documentos=[_doc("D1", "contrato")], sem_reajuste=_citacao("D1", 2))
        evid = [_ev("reajuste.sem_reajuste", "D1", 2)]
    else:
        resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice(indice, pagina=2)])
        evid = [_ev("reajuste.achados[0]", "D1", 2)]
    cons = _consolidar(resp, evid, {"D1": _principal()}, [], None)
    assert colunas_antigas(cons, resp, None)["indice_reajuste"] == esperado


def test_colunas_antigas_sem_achado_e_conflito():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    cons = _consolidar(resp, [], {"D1": _principal()}, [_cand("indice", "IPCA", "forte")], None)
    colunas = colunas_antigas(cons, resp, None)
    assert colunas["indice_reajuste"] == "nao_encontrado"
    assert colunas["trecho_reajuste"] is None
    assert colunas["periodicidade_reajuste"] is None


def test_colunas_antigas_completas_e_divergencia():
    resp = _resposta(
        documentos=[_doc("D1", "contrato")],
        reajuste=[_indice("IPCA", pagina=2)],
        confidencialidade=[{"documento": "D1", "pagina": 4, "trecho": "Trecho de confidencialidade."}],
        lgpd=[{"documento": "D1", "pagina": 5, "trecho": "Trecho de LGPD."}],
        vigencia=[_vig("data_fim", data_fim="2026-12-31")],
    )
    evid = [_ev("reajuste.achados[0]", "D1", 2), _ev("confidencialidade.achados[0]", "D1", 4),
            _ev("lgpd.achados[0]", "D1", 5), _ev("vigencia.achados[0]", "D1", 3)]
    cons = _consolidar(resp, evid, {"D1": _principal()}, [], None)

    colunas = colunas_antigas(cons, resp, "2026-06-30")
    assert colunas["indice_reajuste"] == "IPCA"
    assert colunas["trecho_reajuste"] == TRECHO
    assert colunas["periodicidade_reajuste"] == "anual"
    assert colunas["tem_clausula_confidencialidade"] == "sim"
    assert colunas["trecho_confidencialidade"] == "Trecho de confidencialidade."
    assert colunas["menciona_lgpd"] is True
    assert colunas["trecho_lgpd"] == "Trecho de LGPD."
    assert colunas["data_fim_vigencia_pdf"] == "2026-12-31"
    assert colunas["divergencia_vigencia"] is True
    assert colunas_antigas(cons, resp, "2026-12-31")["divergencia_vigencia"] is False


def test_colunas_antigas_sem_reajuste_sem_trecho():
    resp = _resposta(documentos=[_doc("D1", "contrato")], sem_reajuste=_citacao("D1", 2))
    cons = _consolidar(resp, [_ev("reajuste.sem_reajuste", "D1", 2)], {"D1": _principal()}, [], None)
    colunas = colunas_antigas(cons, resp, None)
    assert colunas["indice_reajuste"] == "nao_encontrado"
    assert colunas["trecho_reajuste"] is None


def test_colunas_antigas_sem_confidencialidade():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    cons = _consolidar(resp, [], {"D1": _principal()}, [], None)
    colunas = colunas_antigas(cons, resp, None)
    assert colunas["tem_clausula_confidencialidade"] == "nao_encontrado"
    assert colunas["trecho_confidencialidade"] is None
    assert colunas["menciona_lgpd"] is False
    assert colunas["data_fim_vigencia_pdf"] is None
    assert colunas["divergencia_vigencia"] is False


def test_evidencia_nao_verificada_nao_derruba_verificada():
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo", "2026-01-01")],
                     reajuste=[_indice("IPCA", documento="D1", pagina=2), _indice("IGP-M", documento="D2", pagina=3)])
    evid = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 3, verificada=False)]
    cons = _consolidar(resp, evid, {"D1": _principal(), "D2": _info("D2")}, [], None)
    assert cons.reajuste.status == "confirmado"
    assert cons.reajuste.valor == "IPCA"


def test_detector_fraco_nao_gera_conflito_com_verificada():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D1", 2)], {"D1": _principal()},
                       [_cand("indice", "IGP-M", "fraca", "D1", 2)], None)
    assert cons.reajuste.status == "confirmado"


def test_detector_com_mesmo_indice_em_outro_lugar_nao_conflita():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    cands = [_cand("indice", "IGP-M", "forte", "D1", 2), _cand("indice", "IPCA", "forte", "D1", 9)]
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D1", 2)], {"D1": _principal()}, cands, None)
    assert cons.reajuste.status == "confirmado"


def test_empate_com_mesmo_valor_nao_conflita():
    resp = _resposta(
        documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo", "2025-03-01"), _doc("D3", "aditivo", "2025-03-01")],
        reajuste=[_indice("IPCA", documento="D2", pagina=2), _indice("IPCA", documento="D3", pagina=2)],
    )
    evid = [_ev("reajuste.achados[0]", "D2", 2), _ev("reajuste.achados[1]", "D3", 2)]
    docs = {"D1": _principal(), "D2": _info("D2"), "D3": _info("D3")}
    cons = _consolidar(resp, evid, docs, [], None)
    assert cons.reajuste.status == "confirmado"
    assert cons.reajuste.valor == "IPCA"


def test_vigencia_prazo_usa_inicio_do_erp_quando_achado_nao_tem():
    resp = _resposta(documentos=[_doc("D1", "contrato")], vigencia=[_vig("prazo_meses", prazo_meses=12)])
    cons = _consolidar(resp, [_ev("vigencia.achados[0]", "D1", 3)], {"D1": _principal()}, [], "2025-01-31")
    assert cons.vigencia.valor == "2026-01-30"
    assert cons.vigencia.motivos == []


def test_vigencia_conflito_entre_documentos_com_mesma_data():
    resp = _resposta(
        documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo", "2025-03-01"), _doc("D3", "aditivo", "2025-03-01")],
        vigencia=[_vig("data_fim", documento="D2", data_fim="2026-06-30"),
                  _vig("indeterminada", documento="D3", pagina=4)],
    )
    evid = [_ev("vigencia.achados[0]", "D2", 3), _ev("vigencia.achados[1]", "D3", 4)]
    docs = {"D1": _principal(), "D2": _info("D2"), "D3": _info("D3")}
    cons = _consolidar(resp, evid, docs, [], None)
    assert cons.vigencia.status == "conflito"
    assert cons.vigencia.valor is None
    assert any("documentos contraditórios" in m for m in cons.vigencia.motivos)


def test_cobertura_principal_nao_lido_e_plural():
    docs = {"D1": _principal(situacao="nao_lido", texto="erro"), "D2": _info("D2", situacao="nao_lido")}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[_doc("D1", "contrato")]))
    assert status == "incompleta"
    assert presente is True
    assert "contrato principal não lido" in motivos
    assert "2 documentos não lidos" in motivos


def test_cobertura_completa_quando_nada_falta():
    status, motivos, presente = cobertura({"D1": _principal()}, _resposta(documentos=[_doc("D1", "contrato")]))
    assert status == "completa"
    assert motivos == []
    assert presente is True


def test_exige_revisao_com_conflito_e_sem_revisao_quando_ausente():
    cons_ok = _consolidar(_resposta(documentos=[_doc("D1", "contrato")]), [], {"D1": _principal()}, [], None)
    assert cons_ok.exige_revisao() is False
    cons_conflito = _consolidar(_resposta(documentos=[_doc("D1", "contrato")]), [], {"D1": _principal()},
                                [_cand("lgpd", "sim", "forte")], None)
    assert cons_conflito.exige_revisao() is True


def test_evidencia_sem_achado_correspondente_levanta():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA")])
    with pytest.raises(ValueError):
        _consolidar(resp, [_ev("reajuste.achados[7]")], {"D1": _principal()}, [], None)
    with pytest.raises(ValueError):
        _consolidar(resp, [], {"D1": _principal()}, [], None)


def test_docs_do_contexto_principal_duplicado_e_baixa_confianca():
    texto_b = "Cláusula sintética sobre reajuste anual pelo índice acordado."
    anexos = [
        {"attached_document_id": 10, "file_name": "a.pdf", "data": "2024-01-05", "texto": "Texto sintético um.",
         "texto_status": "ok", "categoria": "principal", "versao_contrato": 1, "tipo_real": "pdf",
         "leitura_origem": "texto", "hash_sha256": "h-a", "paginas_baixa_confianca": 0},
        {"attached_document_id": 20, "file_name": "b.pdf", "data": "2025-02-01T10:00:00", "texto": texto_b,
         "texto_status": "parcial", "categoria": "principal", "versao_contrato": 2, "tipo_real": "pdf",
         "leitura_origem": "texto", "hash_sha256": "h-b", "paginas_baixa_confianca": 3},
        {"attached_document_id": 30, "file_name": "c.pdf", "data": None, "texto": texto_b,
         "texto_status": "ok", "categoria": "contrato", "versao_contrato": None, "tipo_real": "pdf",
         "leitura_origem": "texto", "hash_sha256": "h-b", "paginas_baixa_confianca": 0},
        {"attached_document_id": 40, "file_name": "d.pdf", "data": None, "texto": "",
         "texto_status": "nao_suportado", "categoria": "suporte", "versao_contrato": None, "tipo_real": "pdf",
         "leitura_origem": None, "hash_sha256": "h-d", "paginas_baixa_confianca": 0},
    ]
    mapa, _ = _mapa(anexos)
    docs = docs_do_contexto(mapa, anexos)
    atual = docs["D1"]
    assert atual.attached_document_id == 20
    assert atual.principal_atual is True
    assert atual.paginas_baixa_confianca == 3
    assert atual.data_anexo == "2025-02-01"
    assert docs["D2"].principal_atual is False
    assert docs["D2"].versao_contrato == 1
    assert docs["D3"].situacao == "duplicado"
    assert docs["D4"].situacao == "nao_lido"


def _mapa(anexos):
    mensagem, info, mapa = montar_mensagem({"agreement_number": "SINT-17"}, anexos, 100_000)
    return mapa, info


def test_modulo_puro_sem_banco_rede_nem_config():
    proibidos = {"app.config", "app.db", "app.models", "sqlalchemy", "httpx", "requests", "urllib", "socket", "http",
                 "anthropic", "subprocess"}
    arvore = ast.parse(CONSOLIDACAO.read_text(encoding="utf-8"))
    importados = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            importados.update(a.name for a in no.names)
        elif isinstance(no, ast.ImportFrom) and no.module:
            importados.add(no.module)
    ofensores = {m for m in importados if any(m == p or m.startswith(p + ".") for p in proibidos)}
    assert not ofensores, ofensores


def test_consolidacao_nao_registra_log():
    fonte = CONSOLIDACAO.read_text(encoding="utf-8")
    assert "logging" not in fonte
    assert "print(" not in fonte


def test_anexo_nao_baixado_deixa_cobertura_incompleta_e_campo_indeterminado():
    resp = _resposta(documentos=[_doc("D1", "contrato")])
    status, motivos, _ = cobertura({"D1": _principal()}, resp, anexos_nao_baixados=2)
    assert status == "incompleta"
    assert "2 anexos não baixados" in motivos
    cons = consolidar(resp, [], {"D1": _principal()}, [], None, anexos_nao_baixados=1)
    assert cons.reajuste.status == "indeterminado"
    assert "1 anexo não baixado" in cons.reajuste.motivos
    assert cons.exige_revisao() is True


def test_anexo_nao_baixado_nao_muda_campo_confirmado_por_evidencia_verificada():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", pagina=2)])
    cons = consolidar(resp, [_ev("reajuste.achados[0]", "D1", 2)], {"D1": _principal()}, [], None,
                      anexos_nao_baixados=1)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"
    assert cons.cobertura == "incompleta"


def test_sem_reajuste_com_indice_forte_em_outro_documento_nao_conflita():
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo")], sem_reajuste=_citacao("D1", 2))
    cands = [_cand("indice", "IPCA", "forte", "D2", 3)]
    cons = _consolidar(resp, [_ev("reajuste.sem_reajuste", "D1", 2)],
                       {"D1": _principal(), "D2": _info("D2")}, cands, None)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "sem_reajuste"


def test_sem_reajuste_com_indice_fraco_no_mesmo_documento_nao_conflita():
    resp = _resposta(documentos=[_doc("D1", "contrato")], sem_reajuste=_citacao("D1", 2))
    cons = _consolidar(resp, [_ev("reajuste.sem_reajuste", "D1", 2)], {"D1": _principal()},
                       [_cand("indice", "IPCA", "fraca", "D1", 3)], None)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "sem_reajuste"


def test_sem_reajuste_com_indice_forte_no_mesmo_documento_motivo_detector_encontrou_indice():
    resp = _resposta(documentos=[_doc("D1", "contrato")], sem_reajuste=_citacao("D1", 2))
    cons = _consolidar(resp, [_ev("reajuste.sem_reajuste", "D1", 2)], {"D1": _principal()},
                       [_cand("indice", "IPCA", "forte", "D1", 3)], None)
    assert cons.reajuste.status == "conflito"
    assert any(m.startswith("detector encontrou índice") for m in cons.reajuste.motivos)


@pytest.mark.parametrize("forca, documento, pagina, conflita", [
    ("forte", "D1", 2, True),
    ("forte", "D1", 5, False),
    ("forte", "D2", 2, False),
    ("fraca", "D1", 2, False),
])
def test_indice_verificado_contra_sem_reajuste_so_conflita_no_mesmo_lugar_e_forte(forca, documento, pagina, conflita):
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo")],
                     reajuste=[_indice("IPCA", documento="D1", pagina=2)])
    cands = [_cand("sem_reajuste", "sem_reajuste", forca, documento, pagina)]
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D1", 2)],
                       {"D1": _principal(), "D2": _info("D2")}, cands, None)
    if conflita:
        assert cons.reajuste.status == "conflito"
        assert "detector encontrou cláusula sem reajuste em D1 p.2" in cons.reajuste.motivos
    else:
        assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"


def test_documento_sem_texto_deixa_cobertura_incompleta():
    docs = {"D1": _principal(), "D2": _info("D2", situacao="sem_texto")}
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "proposta")])
    status, motivos, _ = cobertura(docs, resp)
    assert status == "incompleta"
    assert motivos == ["1 documento sem texto"]
    cons = _consolidar(resp, [], docs, [], None)
    assert cons.reajuste.status == "indeterminado"
    assert cons.exige_revisao() is True


def test_documentos_sem_texto_no_plural_e_junto_com_nao_lido():
    docs = {"D1": _principal(), "D2": _info("D2", situacao="sem_texto"), "D3": _info("D3", situacao="sem_texto"),
            "D4": _info("D4", situacao="nao_lido", texto="nao_suportado")}
    status, motivos, _ = cobertura(docs, _resposta(documentos=[_doc("D1", "contrato")]))
    assert status == "incompleta"
    assert "2 documentos sem texto" in motivos
    assert "1 documento não lido" in motivos


@pytest.mark.parametrize("forca, documento, pagina", [
    ("fraca", "D3", 4),
    ("fraca", "D1", 2),
])
def test_indice_fraco_com_o_valor_da_ia_nao_anula_detector_forte(forca, documento, pagina):
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D3", "proposta")], reajuste=[_indice("IPCA", pagina=2)])
    cands = [_cand("indice", "IGP-M", "forte", "D1", 2), _cand("indice", "IPCA", forca, documento, pagina)]
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D1", 2)],
                       {"D1": _principal(), "D3": _info("D3")}, cands, None)
    assert cons.reajuste.status == "conflito"
    assert "detector encontrou outro índice (IGP-M) em D1 p.2" in cons.reajuste.motivos


def test_indice_forte_com_o_valor_da_ia_em_outro_documento_ainda_anula():
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D3", "proposta")], reajuste=[_indice("IPCA", pagina=2)])
    cands = [_cand("indice", "IGP-M", "forte", "D1", 2), _cand("indice", "IPCA", "forte", "D3", 4)]
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D1", 2)],
                       {"D1": _principal(), "D3": _info("D3")}, cands, None)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"


def _consolidar_atual(resp, evidencias, docs, candidatos=(), versao=2, lido=False, nao_baixados=0):
    return consolidar(resp, list(evidencias), docs, list(candidatos), None, anexos_nao_baixados=nao_baixados,
                      principal_atual_versao=versao, principal_atual_lido=lido)


@pytest.mark.parametrize("situacao, texto", [
    ("nao_lido", "imagem_precisa_ocr"),
    ("sem_texto", "ok"),
    ("omitido", "ok"),
])
def test_versao_anterior_nao_confirma_com_atual_presente_e_nao_lida(situacao, texto):
    docs = {"D1": _info("D1", categoria="principal", versao=2, situacao=situacao, texto=texto),
            "D2": _info("D2", categoria="principal", versao=1)}
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato")],
                     reajuste=[_indice("IPCA", documento="D2", pagina=2)])
    cons = _consolidar_atual(resp, [_ev("reajuste.achados[0]", "D2", 2)], docs, lido=False)
    assert cons.reajuste.status == "indeterminado", (cons.reajuste.status, cons.reajuste.motivos)
    assert cons.reajuste.valor is None
    assert cons.reajuste.motivos == ["contrato principal (versão 2) não lido"]
    assert cons.cobertura == "incompleta" and "contrato principal não lido" in cons.motivos_cobertura
    assert cons.exige_revisao() is True


def test_versao_anterior_nao_confirma_quando_atual_nao_foi_baixada():
    docs = {"D1": _principal("D1", versao=1, data="2024-01-10")}
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", documento="D1", pagina=2)])
    cons = _consolidar_atual(resp, [_ev("reajuste.achados[0]", "D1", 2)], docs, versao=2, lido=False, nao_baixados=1)
    assert cons.reajuste.status == "indeterminado", (cons.reajuste.status, cons.reajuste.motivos)
    assert cons.reajuste.motivos == ["contrato principal (versão 2) não baixado"]
    assert cons.cobertura == "incompleta"
    assert "contrato principal (versão 2) não baixado" in cons.motivos_cobertura
    assert "1 anexo não baixado" in cons.motivos_cobertura
    assert cons.exige_revisao() is True


@pytest.mark.parametrize("situacao_atual", ["nao_baixada", "nao_lida"])
def test_controle_aditivo_posterior_confirma_com_principal_atual_nao_lido(situacao_atual):
    docs = {"D1": _principal("D1", versao=1, data="2024-01-10"), "D2": _info("D2", data="2025-06-01")}
    documentos = [_doc("D1", "contrato", "2024-01-10"), _doc("D2", "aditivo", "2025-06-01")]
    if situacao_atual == "nao_lida":
        docs["D1"] = _info("D1", categoria="principal", versao=1, data="2024-01-10")
        docs["D3"] = _info("D3", categoria="principal", versao=2, situacao="nao_lido", texto="imagem_precisa_ocr")
        documentos.append(_doc("D3", "contrato"))
    resp = _resposta(documentos=documentos, reajuste=[_indice("IPCA", documento="D1", pagina=2),
                                                      _indice("IGP-M", documento="D2", pagina=3)])
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 3)]
    cons = _consolidar_atual(resp, evidencias, docs, versao=2, lido=False)
    assert cons.reajuste.status == "confirmado", (cons.reajuste.status, cons.reajuste.motivos)
    assert cons.reajuste.valor == "IGP-M"
    assert cons.reajuste.caminho == "reajuste.achados[1]" and cons.reajuste.documento == "D2"
    assert cons.cobertura == "incompleta"


def test_controle_versao_anterior_ainda_confirma_quando_atual_foi_lida():
    docs = {"D1": _info("D1", categoria="principal", versao=1),
            "D2": _info("D2", categoria="principal", versao=2, atual=True)}
    resp = _resposta(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato")],
                     reajuste=[_indice("IPCA", documento="D1", pagina=2)])
    cons = _consolidar_atual(resp, [_ev("reajuste.achados[0]", "D1", 2)], docs, versao=2, lido=True)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"
    assert cons.reajuste.documento == "D1"


def test_cobertura_nomeia_versao_atual_nao_baixada_so_com_outro_principal_anexado():
    motivos_com_principal = cobertura({"D1": _principal("D1", versao=1)}, _resposta(documentos=[_doc("D1", "contrato")]),
                                      principal_atual_versao=2, principal_atual_lido=False)
    assert motivos_com_principal == ("incompleta", ["contrato principal (versão 2) não baixado"], True)
    sem_principal = cobertura({"D1": _info("D1")}, _resposta(documentos=[_doc("D1", "proposta")]),
                              principal_atual_versao=2, principal_atual_lido=False)
    assert sem_principal == ("incompleta", ["contrato principal não anexado"], False)


@pytest.mark.parametrize("forca, pagina_candidato, conflita", [
    ("forte", 2, True),
    ("forte", 3, False),
    ("fraca", 2, False),
])
def test_juncao_de_paginas_entra_na_comparacao_com_o_detector(forca, pagina_candidato, conflita):
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", documento="D1", pagina=1)])
    cands = [_cand("indice", "IGP-M", forca, "D1", pagina_candidato)]
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D1", 1, paginas=[1, 2])], {"D1": _principal()}, cands, None)
    if conflita:
        assert cons.reajuste.status == "conflito"
        assert "detector encontrou outro índice (IGP-M) em D1 p.2" in cons.reajuste.motivos
    else:
        assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"


def test_juncao_de_paginas_contra_sem_reajuste_forte_na_segunda_pagina():
    resp = _resposta(documentos=[_doc("D1", "contrato")], reajuste=[_indice("IPCA", documento="D1", pagina=1)])
    cands = [_cand("sem_reajuste", "sem_reajuste", "forte", "D1", 2)]
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D1", 1, paginas=[1, 2])], {"D1": _principal()}, cands, None)
    assert cons.reajuste.status == "conflito"
    assert "detector encontrou cláusula sem reajuste em D1 p.2" in cons.reajuste.motivos
