import json
from types import SimpleNamespace

from app.ai.consolidacao import DocInfo, cobertura, consolidar, regra_revisao
from app.ai.esquema import RespostaV2
from app.ai.prompt import INSTRUCOES
from app.ai.segunda_passada import RespostaSegunda, _resolver_campo
from app.config import Settings
from app.routes.contratos import _alertas

TRECHO = "Trecho sintético sobre o índice de reajuste acordado."
MOTIVO_RESUMO = "contrato assinado não anexado (só o resumo do ERP)"
MOTIVO_SO_ADITIVO = "contrato assinado não anexado"
MOTIVO_SEM_PRINCIPAL = "contrato principal não anexado"


def _resp(documentos=(), reajuste=(), confidencialidade=()):
    return RespostaV2.model_validate({
        "documentos": [dict(d) for d in documentos],
        "reajuste": {"achados": [dict(a) for a in reajuste], "sem_reajuste": None},
        "confidencialidade": {"achados": [dict(a) for a in confidencialidade]},
        "lgpd": {"achados": []},
        "vigencia": {"achados": []},
        "resumo": "Resumo sintético.",
        "confianca": "alta",
        "observacoes": None,
    })


def _doc(id_, tipo, data=None):
    return {"id": id_, "tipo": tipo, "data_documento": data}


def _info(rotulo, categoria=None, versao=None, situacao="enviado", atual=False):
    return DocInfo(rotulo=rotulo, attached_document_id=int(rotulo[1:]) * 100, categoria=categoria,
                   versao_contrato=versao, data_anexo=None, texto_status="ok", situacao=situacao,
                   principal_atual=atual)


def _resumo(rotulo="D1", versao=1):
    return _info(rotulo, categoria="principal", versao=versao, atual=True)


def _indice(documento="D1", pagina=2):
    return {"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": documento,
            "pagina": pagina, "trecho": TRECHO}


def _citacao(documento="D1", pagina=3):
    return {"documento": documento, "pagina": pagina, "trecho": TRECHO}


def _ev(caminho, documento="D1", pagina=2):
    return {
        "caminho": caminho, "documento": documento, "pagina": pagina, "verificada": True, "score": 100.0,
        "documento_encontrado": documento, "paginas_encontradas": [pagina], "pagina_corrigida": False,
        "documento_corrigido": False, "inicio": 0, "fim": 10, "motivo": "exato",
    }


def _consolidar(resp, docs, evidencias=(), principal_atual_versao=None, principal_atual_lido=True):
    return consolidar(resp, list(evidencias), docs, [], None,
                      principal_atual_versao=principal_atual_versao, principal_atual_lido=principal_atual_lido)


def test_regressao_versao_atual_nao_baixada_com_contrato_de_suporte_fica_incompleta():
    docs = {"D1": _info("D1", categoria="suporte", versao=1)}
    status, motivos, presente = cobertura(
        docs, _resp(documentos=[_doc("D1", "contrato")]), principal_atual_versao=2, principal_atual_lido=False)

    assert presente is True
    assert status == "incompleta", motivos
    assert "contrato principal (versão 2) não baixado" in motivos


def test_regressao_versao_atual_nao_baixada_com_contrato_de_suporte_nao_vira_ausente():
    docs = {"D1": _info("D1", categoria="suporte", versao=1)}
    cons = _consolidar(_resp(documentos=[_doc("D1", "contrato")]), docs,
                       principal_atual_versao=2, principal_atual_lido=False)

    assert cons.cobertura == "incompleta"
    assert cons.confidencialidade.status == "indeterminado"
    assert cons.lgpd.status == "indeterminado"
    assert cons.vigencia.status == "indeterminado"


def test_versao_atual_nao_baixada_com_resumo_e_contrato_de_suporte_mantem_motivo():
    docs = {"D1": _resumo(versao=1), "D2": _info("D2", categoria="suporte", versao=1)}
    status, motivos, presente = cobertura(
        docs, _resp(documentos=[_doc("D1", "outro"), _doc("D2", "contrato")]),
        principal_atual_versao=2, principal_atual_lido=False)

    assert presente is True
    assert status == "incompleta"
    assert "contrato principal (versão 2) não baixado" in motivos
    assert MOTIVO_RESUMO not in motivos


def test_rotulo_classificado_como_contrato_fora_dos_documentos_enviados_nao_conta():
    docs = {"D1": _resumo()}
    status, motivos, presente = cobertura(
        docs, _resp(documentos=[_doc("D1", "outro"), _doc("D9", "contrato")]))

    assert presente is False
    assert status == "incompleta"
    assert MOTIVO_RESUMO in motivos


def test_so_distrato_com_resumo_fica_incompleta_com_motivo_do_resumo():
    docs = {"D1": _resumo()}
    status, motivos, presente = cobertura(docs, _resp(documentos=[_doc("D1", "distrato")]))

    assert presente is False
    assert status == "incompleta"
    assert MOTIVO_RESUMO in motivos


def test_so_distrato_sem_principal_usa_motivo_antigo():
    docs = {"D1": _info("D1", categoria="suporte")}
    status, motivos, presente = cobertura(docs, _resp(documentos=[_doc("D1", "distrato")]))

    assert presente is False
    assert MOTIVO_SEM_PRINCIPAL in motivos
    assert MOTIVO_RESUMO not in motivos


def test_aditivo_com_resumo_mostra_motivo_do_resumo_e_nao_o_do_aditivo():
    docs = {"D1": _resumo(), "D2": _info("D2", categoria="suporte")}
    status, motivos, presente = cobertura(
        docs, _resp(documentos=[_doc("D1", "outro"), _doc("D2", "aditivo", "2026-01-01")]))

    assert presente is False
    assert MOTIVO_RESUMO in motivos
    assert MOTIVO_SO_ADITIVO not in motivos


def test_documento_nao_classificado_nao_vira_contrato_com_resumo_presente():
    docs = {"D1": _resumo(), "D2": _info("D2", categoria="suporte")}
    status, motivos, presente = cobertura(docs, _resp(documentos=[_doc("D1", "outro")]))

    assert presente is False
    assert status == "incompleta"
    assert MOTIVO_RESUMO in motivos


def test_sem_documentos_e_sem_anexos_usa_motivo_antigo():
    status, motivos, presente = cobertura({}, _resp(documentos=[_doc("D1", "contrato")]))

    assert presente is False
    assert status == "incompleta"
    assert motivos == [MOTIVO_SEM_PRINCIPAL]


def test_contrato_sem_texto_como_suporte_nao_vira_ausente():
    docs = {"D1": _resumo(), "D2": _info("D2", categoria="suporte", situacao="sem_texto")}
    cons = _consolidar(_resp(documentos=[_doc("D1", "outro"), _doc("D2", "contrato")]), docs)

    assert cons.contrato_principal_presente is True
    assert cons.cobertura == "incompleta"
    assert any("documento sem texto" in m for m in cons.motivos_cobertura)
    assert cons.confidencialidade.status == "indeterminado"
    assert cons.lgpd.status == "indeterminado"


def test_contrato_nao_lido_como_suporte_nao_vira_ausente():
    docs = {"D1": _resumo(), "D2": _info("D2", categoria="suporte", situacao="nao_lido")}
    cons = _consolidar(_resp(documentos=[_doc("D1", "outro"), _doc("D2", "contrato")]), docs)

    assert cons.contrato_principal_presente is True
    assert cons.cobertura == "incompleta"
    assert any("documento não lido" in m for m in cons.motivos_cobertura)
    assert cons.confidencialidade.status == "indeterminado"


def test_principal_atual_sem_texto_classificado_como_contrato_nao_vira_ausente():
    docs = {"D1": _info("D1", categoria="principal", versao=1, situacao="sem_texto", atual=True)}
    cons = _consolidar(_resp(documentos=[_doc("D1", "contrato")]), docs)

    assert cons.contrato_principal_presente is True
    assert cons.cobertura == "incompleta"
    assert "contrato principal não lido" in cons.motivos_cobertura
    assert cons.confidencialidade.status == "indeterminado"


def test_contrato_completo_sem_achados_continua_ausente():
    docs = {"D1": _info("D1", categoria="suporte")}
    cons = _consolidar(_resp(documentos=[_doc("D1", "contrato")]), docs)

    assert cons.cobertura == "completa"
    assert cons.confidencialidade.status == "ausente"
    assert cons.lgpd.status == "ausente"


def test_evidencia_verificada_no_resumo_continua_confirmando():
    docs = {"D1": _resumo()}
    resp = _resp(documentos=[_doc("D1", "outro")], reajuste=[_indice("D1", 2)],
                 confidencialidade=[_citacao("D1", 3)])
    cons = _consolidar(resp, docs, [_ev("reajuste.achados[0]", "D1", 2),
                                    _ev("confidencialidade.achados[0]", "D1", 3)])

    assert cons.cobertura == "incompleta"
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"
    assert cons.confidencialidade.status == "confirmado"


def test_contrato_completo_nao_marca_pendencia_nem_revisao():
    docs = {"D1": _info("D1", categoria="suporte")}
    cons = _consolidar(_resp(documentos=[_doc("D1", "contrato")]), docs)
    precisa, pendencia, motivos = regra_revisao(cons, Settings(_env_file=None))

    assert cons.cobertura == "completa"
    assert pendencia is False
    assert "pendência de documentação" not in motivos


def test_so_resumo_marca_pendencia_com_motivo_novo_nos_motivos_de_revisao():
    docs = {"D1": _resumo()}
    cons = _consolidar(_resp(documentos=[_doc("D1", "outro")]), docs)
    precisa, pendencia, motivos = regra_revisao(cons, Settings(_env_file=None))

    assert precisa is True and pendencia is True
    assert "pendência de documentação" in motivos
    assert MOTIVO_RESUMO in motivos


def test_tela_mostra_motivo_novo_na_pendencia_de_documentacao():
    docs = {"D1": _resumo()}
    cons = _consolidar(_resp(documentos=[_doc("D1", "outro")]), docs)
    precisa, pendencia, motivos = regra_revisao(cons, Settings(_env_file=None))
    analise = SimpleNamespace(
        pendencia_documentacao=pendencia, revisado_por_humano=False, analisado_em="2026-12-18",
        motivos_cobertura=json.dumps(cons.motivos_cobertura, ensure_ascii=False), divergencia_vigencia=False,
        confianca="alta", precisa_revisao=precisa, motivos_revisao=json.dumps(motivos, ensure_ascii=False),
        motivo_sem_analise=None, ultimo_erro=None, data_fim_vigencia_pdf=None)

    alertas = _alertas(SimpleNamespace(end_date=None), [], analise)
    pendencia_tela = [a for a in alertas if a["tipo"] == "pendencia_documentacao"]
    revisao_tela = [a for a in alertas if a["tipo"] == "precisa_revisao"]

    assert len(pendencia_tela) == 1
    assert MOTIVO_RESUMO in pendencia_tela[0]["motivos"]
    assert revisao_tela == []


def test_segunda_passada_ausente_com_so_resumo_vira_indeterminado():
    docs = {"D1": _resumo()}
    cons = _consolidar(_resp(documentos=[_doc("D1", "outro")]), docs)
    resposta = RespostaSegunda(decisao="ausente", motivo="negacao")

    desfecho = _resolver_campo("confidencialidade", cons.confidencialidade, resposta, cons, None, None, None, [])

    assert desfecho.campo.status == "indeterminado"
    assert MOTIVO_RESUMO in desfecho.campo.motivos


def test_segunda_passada_ausente_com_contrato_lido_continua_ausente():
    docs = {"D1": _info("D1", categoria="suporte")}
    cons = _consolidar(_resp(documentos=[_doc("D1", "contrato")]), docs)
    resposta = RespostaSegunda(decisao="ausente", motivo="negacao")

    desfecho = _resolver_campo("confidencialidade", cons.confidencialidade, resposta, cons, None, None, None, [])

    assert desfecho.campo.status == "ausente"


def test_prompt_resumo_do_erp_esta_nas_instrucoes_de_documentos():
    assert "categoria principal gerado pelo ERP" in INSTRUCOES
    assert INSTRUCOES.index("categoria principal gerado pelo ERP") > INSTRUCOES.index("DOCUMENTOS")
