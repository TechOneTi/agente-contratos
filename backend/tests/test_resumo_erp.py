from app.ai.consolidacao import CampoConsolidado, DocInfo, cobertura, consolidar, regra_revisao
from app.ai.esquema import PROMPT_VERSAO, RespostaV2
from app.ai.prompt import INSTRUCOES
from app.config import Settings
from app.jobs.analise import versao_desatualizada

TRECHO = "Trecho sintético sobre o índice de reajuste acordado."
MOTIVO_RESUMO = "contrato assinado não anexado (só o resumo do ERP)"
MOTIVO_SO_ADITIVO = "contrato assinado não anexado"
MOTIVO_SEM_PRINCIPAL = "contrato principal não anexado"


def _resposta(documentos=(), reajuste=(), confidencialidade=()):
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


def _indice(indice="IPCA", documento="D1", pagina=2):
    return {"indice": indice, "papel": "principal", "periodicidade": "anual", "documento": documento,
            "pagina": pagina, "trecho": TRECHO}


def _citacao(documento="D1", pagina=3):
    return {"documento": documento, "pagina": pagina, "trecho": TRECHO}


def _ev(caminho, documento="D1", pagina=2):
    return {
        "caminho": caminho, "documento": documento, "pagina": pagina, "verificada": True, "score": 100.0,
        "documento_encontrado": documento, "paginas_encontradas": [pagina], "pagina_corrigida": False,
        "documento_corrigido": False, "inicio": 0, "fim": 10, "motivo": "exato",
    }


def _info(rotulo, categoria=None, versao=None, situacao="enviado", atual=False):
    return DocInfo(rotulo=rotulo, attached_document_id=int(rotulo[1:]) * 100, categoria=categoria,
                   versao_contrato=versao, data_anexo=None, texto_status="ok", situacao=situacao,
                   principal_atual=atual)


def _resumo_erp(rotulo="D1", versao=1):
    return _info(rotulo, categoria="principal", versao=versao, atual=True)


def _settings(*ligadas: str) -> Settings:
    return Settings(_env_file=None, **{chave: True for chave in ligadas})


CHAVES = ("auto_confirmar_indice", "auto_confirmar_confidencialidade", "auto_confirmar_lgpd",
          "auto_confirmar_vigencia")


def _consolidar(resp, docs, evidencias=(), inicio_erp=None, principal_atual_versao=None,
                principal_atual_lido=True):
    return consolidar(resp, list(evidencias), docs, [], inicio_erp,
                      principal_atual_versao=principal_atual_versao, principal_atual_lido=principal_atual_lido)


def test_so_resumo_principal_tipo_outro_incompleta():
    docs = {"D1": _resumo_erp()}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[_doc("D1", "outro")]))

    assert presente is False
    assert status == "incompleta"
    assert MOTIVO_RESUMO in motivos
    assert MOTIVO_SEM_PRINCIPAL not in motivos


def test_so_resumo_campo_sem_evidencia_vira_indeterminado_nao_ausente():
    docs = {"D1": _resumo_erp()}
    cons = _consolidar(_resposta(documentos=[_doc("D1", "outro")]), docs)

    assert cons.cobertura == "incompleta"
    assert cons.contrato_principal_presente is False
    assert cons.confidencialidade.status == "indeterminado"
    assert cons.confidencialidade.status != "ausente"
    assert MOTIVO_RESUMO in cons.confidencialidade.motivos
    assert cons.lgpd.status == "indeterminado"
    assert cons.vigencia.status == "indeterminado"


def test_contrato_como_suporte_conta_presente():
    docs = {"D1": _resumo_erp(), "D2": _info("D2", categoria="suporte")}
    status, motivos, presente = cobertura(
        docs, _resposta(documentos=[_doc("D1", "outro"), _doc("D2", "contrato")]))

    assert presente is True
    assert MOTIVO_RESUMO not in motivos
    assert MOTIVO_SEM_PRINCIPAL not in motivos
    assert status == "completa", motivos


def test_contrato_como_suporte_sem_anexo_principal_conta_presente():
    docs = {"D1": _info("D1", categoria="suporte")}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[_doc("D1", "contrato")]))

    assert presente is True
    assert MOTIVO_SEM_PRINCIPAL not in motivos
    assert status == "completa", motivos


def test_principal_tipo_contrato_continua_presente():
    docs = {"D1": _resumo_erp()}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[_doc("D1", "contrato")]))

    assert presente is True
    assert status == "completa"
    assert motivos == []


def test_sem_classificacao_usa_categoria_fallback():
    docs = {"D1": _resumo_erp()}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[]))

    assert presente is True
    assert status == "completa"
    assert motivos == []


def test_sem_classificacao_com_rotulo_fora_dos_docs_usa_categoria_fallback():
    docs = {"D1": _resumo_erp()}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[_doc("D9", "outro")]))

    assert presente is True
    assert MOTIVO_RESUMO not in motivos


def test_sem_classificacao_e_sem_principal_mantem_motivo_antigo():
    docs = {"D1": _info("D1", categoria="suporte")}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[]))

    assert presente is False
    assert status == "incompleta"
    assert MOTIVO_SEM_PRINCIPAL in motivos
    assert MOTIVO_RESUMO not in motivos


def test_so_aditivo_incompleta_mas_aditivo_confirma():
    docs = {"D1": _info("D1", categoria="suporte")}
    resp = _resposta(documentos=[_doc("D1", "aditivo", "2026-01-01")], reajuste=[_indice("IPCA", "D1", 2)])
    cons = _consolidar(resp, docs, [_ev("reajuste.achados[0]", "D1", 2)])

    assert cons.contrato_principal_presente is False
    assert cons.cobertura == "incompleta"
    assert MOTIVO_SO_ADITIVO in cons.motivos_cobertura
    assert MOTIVO_SEM_PRINCIPAL not in cons.motivos_cobertura
    assert cons.reajuste.status == "confirmado"
    assert cons.reajuste.valor == "IPCA"
    assert cons.confidencialidade.status == "indeterminado"


def test_legado_acordo_categoria_nula_tipo_contrato():
    docs = {"D1": _info("D1", categoria=None)}
    status, motivos, presente = cobertura(docs, _resposta(documentos=[_doc("D1", "contrato")]))

    assert presente is True
    assert MOTIVO_SEM_PRINCIPAL not in motivos
    assert status == "completa", motivos


def test_resumo_com_versao_atual_nao_baixada_nomeia_versao():
    docs = {"D1": _resumo_erp(versao=1)}
    status, motivos, presente = cobertura(
        docs, _resposta(documentos=[_doc("D1", "outro")]), principal_atual_versao=2, principal_atual_lido=False)

    assert presente is False
    assert MOTIVO_RESUMO in motivos
    assert "contrato principal (versão 2) não baixado" in motivos


def test_regra_antiga_nao_marca_presente_so_pela_categoria_com_classificacao():
    docs = {"D1": _resumo_erp(), "D2": _info("D2", categoria="principal", versao=0)}
    _, _, presente = cobertura(docs, _resposta(documentos=[_doc("D1", "outro"), _doc("D2", "outro")]))
    assert presente is False


def test_pendencia_documentacao_marcada():
    docs = {"D1": _resumo_erp()}
    cons = _consolidar(_resposta(documentos=[_doc("D1", "outro")]), docs)

    precisa, pendencia, motivos = regra_revisao(cons, _settings(*CHAVES))
    assert precisa is True
    assert pendencia is True
    assert "pendência de documentação" in motivos
    assert MOTIVO_RESUMO in motivos


def test_prompt_menciona_resumo_do_erp():
    assert "resumo executivo" in INSTRUCOES
    assert "tipo `outro`, não `contrato`" in INSTRUCOES


def test_versao_do_prompt_sobe_e_marca_analises_antigas():
    assert versao_desatualizada("2.0", PROMPT_VERSAO) is True
