import json

import pytest
from sqlalchemy import select

from app.ai import analisar as modulo
from app.ai.consolidacao import DocInfo, cobertura, consolidar
from app.ai.detectores import Candidato
from app.ai.esquema import RespostaV2
from app.config import Settings
from app.db import sessao
from app.jobs import analise as job
from app.models import Analise, Anexo, Contrato, PaginaAnexo

IPCA = "Os preços serão reajustados anualmente pelo IPCA acumulado no período sintético."
IGPM = "Os valores serão corrigidos pelo IGP-M acumulado, conforme termo sintético do aditivo."
NEUTRO = "Cláusula sintética sobre o objeto do contrato, sem assunto de preço."
CAMPOS = ("reajuste", "confidencialidade", "lgpd", "vigencia")
MOTIVO_V2_NAO_LIDO = "contrato principal (versão 2) não lido"
MOTIVO_V2_NAO_BAIXADO = "contrato principal (versão 2) não baixado"


def _resp(documentos=(), reajuste=(), sem_reajuste=None, confidencialidade=(), lgpd=(), vigencia=()):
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


def _ach(indice, documento="D1", pagina=1, trecho=IPCA, papel="principal"):
    return {"indice": indice, "papel": papel, "periodicidade": "anual", "documento": documento, "pagina": pagina,
            "trecho": trecho}


def _cit(documento, pagina, trecho):
    return {"documento": documento, "pagina": pagina, "trecho": trecho}


def _ev(caminho, documento="D1", pagina=1, verificada=True):
    return {
        "caminho": caminho, "documento": documento, "pagina": pagina, "verificada": verificada,
        "score": 100.0 if verificada else 40.0,
        "documento_encontrado": documento if verificada else None,
        "paginas_encontradas": [pagina] if verificada else [],
        "pagina_corrigida": False, "documento_corrigido": False,
        "inicio": 0 if verificada else None, "fim": 10 if verificada else None,
        "motivo": "exato" if verificada else "nao_encontrado",
    }


def _info(rotulo, categoria=None, versao=None, data=None, texto="ok", situacao="enviado", atual=False):
    return DocInfo(rotulo=rotulo, attached_document_id=int(rotulo[1:]) * 100, categoria=categoria,
                   versao_contrato=versao, data_anexo=data, texto_status=texto, situacao=situacao,
                   principal_atual=atual)


def _consolidar_v(resp, evidencias, docs, candidatos=(), versao=2, lido=False, nao_baixados=0, inicio=None):
    return consolidar(resp, list(evidencias), docs, list(candidatos), inicio, anexos_nao_baixados=nao_baixados,
                      principal_atual_versao=versao, principal_atual_lido=lido)


def _docs_v2_nao_lido(categoria_outro="proposta", situacao_outro="enviado"):
    return {
        "D1": _info("D1", categoria="principal", versao=2, situacao="nao_lido", texto="imagem_precisa_ocr"),
        "D2": _info("D2", categoria=categoria_outro, situacao=situacao_outro),
    }


@pytest.mark.parametrize("categoria, tipo_ia", [
    ("proposta", "proposta"),
    ("suporte", "email"),
    ("suporte", "planilha"),
    (None, "outro"),
])
def test_camada2_nao_confirma_com_principal_atual_nao_lido(categoria, tipo_ia):
    docs = _docs_v2_nao_lido(categoria_outro=categoria)
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", tipo_ia)], reajuste=[_ach("IPCA", "D2", 2)])
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D2", 2)], docs)
    assert cons.reajuste.status == "indeterminado", (cons.reajuste.status, cons.reajuste.motivos)
    assert cons.reajuste.valor is None and cons.reajuste.caminho is None
    assert cons.reajuste.motivos == ["contrato principal (versão 2) não lido"]
    assert cons.exige_revisao() is True


@pytest.mark.parametrize("categoria, tipo_ia", [("proposta", "proposta"), ("suporte", "email")])
def test_camada2_nao_confirma_com_principal_atual_nao_baixado(categoria, tipo_ia):
    docs = {"D1": _info("D1", categoria="principal", versao=1, data="2024-01-10", atual=True),
            "D2": _info("D2", categoria=categoria)}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", tipo_ia)], reajuste=[_ach("IGP-M", "D2", 1, IGPM)])
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D2", 1)], docs, nao_baixados=1)
    assert cons.reajuste.status == "indeterminado", (cons.reajuste.status, cons.reajuste.motivos)
    assert cons.reajuste.motivos == [MOTIVO_V2_NAO_BAIXADO]
    assert cons.cobertura == "incompleta" and MOTIVO_V2_NAO_BAIXADO in cons.motivos_cobertura


def test_camada2_bloqueada_nos_quatro_campos():
    docs = _docs_v2_nao_lido(categoria_outro="suporte")
    resp = _resp(
        documentos=[_doc("D1", "contrato"), _doc("D2", "email")],
        confidencialidade=[{"trecho": NEUTRO, "documento": "D2", "pagina": 1}],
        lgpd=[{"trecho": NEUTRO, "documento": "D2", "pagina": 1}],
        vigencia=[{"tipo": "data_fim", "data_fim": "2026-12-31", "prazo_meses": None, "inicio_referencia": None,
                   "documento": "D2", "pagina": 1, "trecho": NEUTRO}],
    )
    evidencias = [_ev("confidencialidade.achados[0]", "D2", 1), _ev("lgpd.achados[0]", "D2", 1),
                  _ev("vigencia.achados[0]", "D2", 1)]
    cons = _consolidar_v(resp, evidencias, docs)
    assert [cons.confidencialidade.status, cons.lgpd.status, cons.vigencia.status] == ["indeterminado"] * 3
    assert cons.vigencia.valor is None and cons.vigencia_tipo is None and cons.vigencia_calculada is False
    assert cons.cobertura == "incompleta"


def test_camada2_bloqueada_com_detector_forte_contrario_nao_vira_conflito_nem_confirma():
    docs = _docs_v2_nao_lido()
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "proposta")], reajuste=[_ach("IPCA", "D2", 1)])
    cands = [Candidato(campo="indice", valor="IGP-M", forca="forte", documento="D2", pagina=1, inicio=0, fim=10)]
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D2", 1)], docs, cands)
    assert cons.reajuste.status == "indeterminado"
    assert cons.reajuste.valor is None


def test_controle_aditivo_confirma_mesmo_com_proposta_mais_recente_e_principal_nao_lido():
    docs = {
        "D1": _info("D1", categoria="principal", versao=2, situacao="nao_lido", texto="imagem_precisa_ocr"),
        "D2": _info("D2", categoria="suporte", data="2025-06-01"),
        "D3": _info("D3", categoria="suporte", data="2026-11-01"),
    }
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo", "2025-06-01"),
                             _doc("D3", "proposta", "2026-11-01")],
                 reajuste=[_ach("IGP-M", "D2", 1, IGPM), _ach("IPCA", "D3", 1)])
    evidencias = [_ev("reajuste.achados[0]", "D2", 1), _ev("reajuste.achados[1]", "D3", 1)]
    cons = _consolidar_v(resp, evidencias, docs)
    assert cons.reajuste.status == "confirmado", (cons.reajuste.status, cons.reajuste.motivos)
    assert cons.reajuste.valor == "IGP-M" and cons.reajuste.documento == "D2"
    assert cons.reajuste.caminho == "reajuste.achados[0]"


def test_controle_proposta_confirma_quando_versao_atual_foi_lida():
    docs = {"D1": _info("D1", categoria="principal", versao=2, atual=True),
            "D2": _info("D2", categoria="proposta")}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "proposta")], reajuste=[_ach("IPCA", "D2", 1)])
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D2", 1)], docs, lido=True)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"
    assert cons.reajuste.documento == "D2"


def test_controle_versao_atual_cortada_conta_como_lida():
    docs = {"D1": _info("D1", categoria="principal", versao=1), "D2": _info("D2", categoria="principal", versao=2,
                                                                          situacao="cortado", atual=True)}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato")], reajuste=[_ach("IPCA", "D1", 1)])
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D1", 1)], docs, lido=True)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.documento == "D1"


def test_principal_nao_lido_com_outra_copia_lida_da_mesma_versao_confirma():
    docs = {"D1": _info("D1", categoria="principal", versao=2, situacao="nao_lido", texto="imagem_precisa_ocr"),
            "D2": _info("D2", categoria="principal", versao=2, situacao="enviado", atual=True),
            "D3": _info("D3", categoria="principal", versao=1)}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato"), _doc("D3", "contrato")],
                 reajuste=[_ach("IPCA", "D3", 1)])
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D3", 1)], docs)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.documento == "D3"
    assert "contrato principal não lido" not in cons.motivos_cobertura


@pytest.mark.parametrize("nao_baixados, situacao", [
    (0, "nao_lido"),
    (1, None),
])
def test_sem_evidencia_com_principal_atual_nao_lido_e_nunca_ausente(nao_baixados, situacao):
    if situacao is None:
        docs = {"D1": _info("D1", categoria="principal", versao=1, atual=True)}
    else:
        docs = {"D1": _info("D1", categoria="principal", versao=2, situacao=situacao, texto="imagem_precisa_ocr")}
    resp = _resp(documentos=[_doc("D1", "contrato")])
    cands = [Candidato(campo="indice", valor="IPCA", forca="fraca", documento="D1", pagina=1, inicio=0, fim=5),
             Candidato(campo="confidencialidade", valor="sim", forca="fraca", documento="D1", pagina=1, inicio=0, fim=5),
             Candidato(campo="lgpd", valor="sim", forca="fraca", documento="D1", pagina=1, inicio=0, fim=5),
             Candidato(campo="vigencia", valor="data_fim", forca="fraca", documento="D1", pagina=1, inicio=0, fim=5)]
    cons = _consolidar_v(resp, [], docs, cands, nao_baixados=nao_baixados)
    assert cons.cobertura == "incompleta"
    assert [getattr(cons, c).status for c in CAMPOS] == ["indeterminado"] * 4


def test_versao_atual_nao_lida_com_detector_forte_vira_conflito_e_nao_confirma():
    docs = {"D1": _info("D1", categoria="principal", versao=2, situacao="nao_lido", texto="imagem_precisa_ocr")}
    resp = _resp(documentos=[_doc("D1", "contrato")])
    cands = [Candidato(campo="indice", valor="IPCA", forca="forte", documento="D1", pagina=2, inicio=0, fim=5)]
    cons = _consolidar_v(resp, [], docs, cands)
    assert cons.reajuste.status == "conflito"
    assert cons.reajuste.valor is None


def test_observacao_sem_principal_anexado_proposta_verificada_confirma_com_cobertura_incompleta():
    docs = {"D1": _info("D1", categoria="proposta")}
    resp = _resp(documentos=[_doc("D1", "proposta")], reajuste=[_ach("IPCA", "D1", 1)])
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D1", 1)], docs, versao=None, lido=True)
    assert cons.contrato_principal_presente is False
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"
    assert cons.cobertura == "incompleta" and "contrato principal não anexado" in cons.motivos_cobertura


class MotorFalso:
    def __init__(self):
        self.texto = "{}"
        self.chamadas = 0

    def __call__(self, sistema, mensagens, settings):
        self.chamadas += 1
        return self.texto, "falso:teste"


@pytest.fixture
def motor(monkeypatch, settings):
    falso = MotorFalso()
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False, oracle_mock=True,
                       claude_config_dir=str(settings.claude_config_path), ocr_confianca_minima=70.0)
    monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
    monkeypatch.setattr(job, "get_settings", lambda: ajustes)
    monkeypatch.setattr(modulo, "_chamar_modelo", falso)
    return falso


def _json_resposta(documentos, reajuste=()):
    return json.dumps({
        "documentos": list(documentos),
        "reajuste": {"achados": list(reajuste), "sem_reajuste": None},
        "confidencialidade": {"achados": []},
        "lgpd": {"achados": []},
        "vigencia": {"achados": []},
        "resumo": "Resumo sintético para o teste.",
        "confianca": "alta",
        "observacoes": None,
    }, ensure_ascii=False)


def _json_doc(id_, tipo, data=None):
    return {"id": id_, "tipo": tipo, "data_documento": data, "numero_aditivo": None}


def _json_indice(indice, documento="D1", pagina=1, trecho=IPCA, papel="principal"):
    return {"indice": indice, "papel": papel, "periodicidade": "anual", "documento": documento, "pagina": pagina,
            "trecho": trecho}


def _pagina(texto, numero=1):
    return f"--- Página {numero} (texto nativo) ---\n{texto}"


def _contrato(agreement_id):
    return Contrato(agreement_header_id=agreement_id, agreement_number=f"SINT-T17R3-{agreement_id}",
                    start_date="2025-01-01", end_date="2027-08-31", has_attachments=True)


def _anexo(id_, agreement_id, categoria, texto=None, download="baixado", texto_status="ok", versao=None,
           data="2025-01-10"):
    lido = download == "baixado" and texto is not None
    return Anexo(attached_document_id=id_, agreement_header_id=agreement_id, file_name=f"sintetico-{id_}.pdf",
                 download_status=download, download_error=None if download == "baixado" else "falha sintética",
                 texto_status=texto_status if download == "baixado" else None,
                 texto_extraido=texto if lido else None, oracle_creation_date=data, categoria=categoria,
                 versao_contrato=versao, tipo_real="pdf", leitura_origem="nativo", hash_sha256=f"h-{id_}")


def _analisar(agreement_id) -> Analise:
    job.analisar_e_gravar(agreement_id)
    with sessao() as s:
        return s.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).one()


@pytest.mark.parametrize("v2_download, v2_texto, esperado", [
    ("erro", None, (2, False)),
    ("pendente", None, (2, False)),
    ("baixado", "imagem_precisa_ocr", (2, False)),
    ("baixado", "ok", (2, True)),
])
def test_dados_para_analise_informa_versao_atual_e_se_foi_lida(settings, v2_download, v2_texto, esperado):
    with sessao() as s:
        s.add(_contrato(901))
        s.add(_anexo(9011, 901, "principal", texto=_pagina(NEUTRO), versao=1))
        s.add(_anexo(9012, 901, "principal", download=v2_download, texto=_pagina(NEUTRO) if v2_texto == "ok" else None,
                     texto_status=v2_texto or "ok", versao=2, data="2025-02-01"))
    contrato, _ = job.dados_para_analise(901)
    assert (contrato["principal_atual_versao"], contrato["principal_atual_lido"]) == esperado


def test_dados_para_analise_sem_principal_nao_marca_versao(settings):
    with sessao() as s:
        s.add(_contrato(902))
        s.add(_anexo(9021, 902, "suporte", texto=_pagina(NEUTRO)))
    contrato, _ = job.dados_para_analise(902)
    assert contrato["principal_atual_versao"] is None and contrato["principal_atual_lido"] is True


def test_integracao_proposta_nao_confirma_com_principal_v2_com_erro_no_download(settings, motor):
    with sessao() as s:
        s.add(_contrato(903))
        s.add(_anexo(9031, 903, "principal", texto=_pagina(NEUTRO), versao=1, data="2024-01-10"))
        s.add(_anexo(9032, 903, "principal", download="erro", versao=2, data="2025-02-01"))
        s.add(_anexo(9033, 903, "suporte", texto=_pagina(IGPM), data="2025-03-01"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato"), _json_doc("D2", "proposta")],
                                 reajuste=[_json_indice("IGP-M", documento="D2", pagina=1, trecho=IGPM,
                                                        papel="substituto")])
    a = _analisar(903)
    assert motor.chamadas == 1
    assert a.status_indice == "indeterminado", (a.status_indice, a.resultado_v2)
    assert a.indice_reajuste == "nao_encontrado"
    motivos = json.loads(a.motivos_cobertura)
    assert MOTIVO_V2_NAO_BAIXADO in motivos and "1 anexo não baixado" in motivos
    assert a.cobertura == "incompleta" and a.precisa_revisao is True
    assert MOTIVO_V2_NAO_BAIXADO in json.loads(a.resultado_v2)["reajuste"]["motivos"]


def test_integracao_versao_anterior_nao_confirma_com_v2_imagem_sem_ocr(settings, motor):
    with sessao() as s:
        s.add(_contrato(904))
        s.add(_anexo(9041, 904, "principal", texto=_pagina(IPCA), versao=1, data="2024-01-10"))
        s.add(_anexo(9042, 904, "principal", texto=None, texto_status="imagem_precisa_ocr", versao=2,
                     data="2025-02-01"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato"), _json_doc("D2", "contrato")],
                                 reajuste=[_json_indice("IPCA", documento="D2", pagina=1)])
    a = _analisar(904)
    assert a.status_indice == "indeterminado", (a.status_indice, a.resultado_v2)
    assert a.indice_reajuste == "nao_encontrado"
    assert "contrato principal não lido" in json.loads(a.motivos_cobertura)
    assert MOTIVO_V2_NAO_LIDO in json.loads(a.resultado_v2)["reajuste"]["motivos"]
    assert a.precisa_revisao is True


def test_integracao_aditivo_confirma_com_principal_v2_com_erro_no_download(settings, motor):
    with sessao() as s:
        s.add(_contrato(905))
        s.add(_anexo(9051, 905, "principal", texto=_pagina(NEUTRO), versao=1, data="2024-01-10"))
        s.add(_anexo(9052, 905, "principal", download="erro", versao=2, data="2025-02-01"))
        s.add(_anexo(9053, 905, "suporte", texto=_pagina(IGPM), data="2025-06-01"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato"), _json_doc("D2", "aditivo", "2025-06-01")],
                                 reajuste=[_json_indice("IGP-M", documento="D2", pagina=1, trecho=IGPM,
                                                        papel="especifico")])
    a = _analisar(905)
    assert a.status_indice == "confirmado", (a.status_indice, a.resultado_v2)
    assert a.indice_reajuste == "IGP-M"
    assert a.cobertura == "incompleta"


def test_integracao_controle_proposta_confirma_com_principal_v2_lido(settings, motor):
    with sessao() as s:
        s.add(_contrato(906))
        s.add(_anexo(9061, 906, "principal", texto=_pagina(NEUTRO), versao=2, data="2025-02-01"))
        s.add(_anexo(9062, 906, "suporte", texto=_pagina(IGPM), data="2025-03-01"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato"), _json_doc("D2", "proposta")],
                                 reajuste=[_json_indice("IGP-M", documento="D2", pagina=1, trecho=IGPM,
                                                        papel="substituto")])
    a = _analisar(906)
    assert a.status_indice == "confirmado" and a.indice_reajuste == "IGP-M"


def test_resultado_v2_e_logs_sem_trecho_de_contrato(settings, motor, caplog):
    caplog.set_level("DEBUG")
    with sessao() as s:
        s.add(_contrato(907))
        s.add(_anexo(9071, 907, "principal", texto=_pagina(IPCA), versao=1, data="2024-01-10"))
        s.add(_anexo(9072, 907, "suporte", download="erro"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato")], reajuste=[_json_indice("IPCA", pagina=1)])
    a = _analisar(907)
    assert IPCA not in (a.resultado_v2 or "")
    assert IPCA not in (a.motivos_cobertura or "")
    assert IPCA not in caplog.text


def test_observacao_documento_que_a_ia_chama_de_contrato_confirma_com_principal_atual_nao_lido():
    docs = {"D1": _info("D1", categoria="principal", versao=2, situacao="nao_lido", texto="imagem_precisa_ocr"),
            "D2": _info("D2", categoria="suporte", data="2024-03-01")}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato", "2024-03-01")],
                 reajuste=[_ach("IPCA", "D2", 1)])
    cons = _consolidar_v(resp, [_ev("reajuste.achados[0]", "D2", 1)], docs)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.documento == "D2"
