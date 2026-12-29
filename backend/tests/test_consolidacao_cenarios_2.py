import json

import pytest
from sqlalchemy import select

from app.ai import analisar as modulo
from app.ai.consolidacao import DocInfo, consolidar
from app.ai.detectores import Candidato
from app.ai.esquema import RespostaV2
from app.config import Settings
from app.db import sessao
from app.jobs import analise as job
from app.models import Analise, Anexo, Contrato, PaginaAnexo

TRECHO = "Trecho sintético sobre o reajuste acordado entre as partes."
IPCA = "Os preços serão reajustados anualmente pelo IPCA acumulado no período."
SEM_REAJUSTE = "Não haverá reajuste de preços durante o primeiro ano de vigência do contrato."
NEUTRO = "Cláusula sintética sobre o objeto do contrato, sem assunto de preço."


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


def _ach(indice, documento="D1", pagina=2, trecho=TRECHO, papel="principal"):
    return {"indice": indice, "papel": papel, "periodicidade": "anual", "documento": documento, "pagina": pagina,
            "trecho": trecho}


def _cit(documento="D1", pagina=2, trecho=TRECHO):
    return {"documento": documento, "pagina": pagina, "trecho": trecho}


def _ev(caminho, documento="D1", pagina=2, verificada=True, paginas=None):
    encontradas = list(paginas) if paginas else ([pagina] if verificada else [])
    return {
        "caminho": caminho, "documento": documento, "pagina": pagina, "verificada": verificada,
        "score": 100.0 if verificada else 40.0,
        "documento_encontrado": documento if verificada else None,
        "paginas_encontradas": encontradas,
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


def _cand(campo, valor, forca, documento="D1", pagina=2, inicio=0):
    return Candidato(campo=campo, valor=valor, forca=forca, documento=documento, pagina=pagina, inicio=inicio,
                     fim=inicio + 10)


def _consolidar(resp, evidencias, docs, candidatos=(), inicio_erp=None, nao_baixados=0):
    return consolidar(resp, list(evidencias), docs, list(candidatos), inicio_erp, anexos_nao_baixados=nao_baixados)


CAMPOS = ("reajuste", "confidencialidade", "lgpd", "vigencia")


@pytest.mark.parametrize("situacao, texto", [
    ("nao_lido", "imagem_precisa_ocr"),
    ("sem_texto", "ok"),
    ("cortado", "ok"),
    ("omitido", "ok"),
    ("enviado", "parcial"),
])
@pytest.mark.parametrize("nao_baixados", [0, 1])
def test_nenhum_campo_vira_ausente_com_documento_nao_lido_inteiro(situacao, texto, nao_baixados):
    docs = {"D1": _principal(), "D2": _info("D2", situacao=situacao, texto=texto)}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "proposta")])
    cands = [_cand("indice", "IPCA", "fraca", "D2", 1), _cand("confidencialidade", "sim", "fraca", "D2", 1),
             _cand("lgpd", "sim", "fraca", "D2", 1), _cand("vigencia", "data_fim", "fraca", "D2", 1)]
    cons = _consolidar(resp, [], docs, cands, nao_baixados=nao_baixados)
    assert cons.cobertura == "incompleta", cons.motivos_cobertura
    for campo in CAMPOS:
        status = getattr(cons, campo).status if campo != "reajuste" else cons.reajuste.status
        assert status == "indeterminado", f"{campo}: {status} com documento {situacao}/{texto}"
    assert cons.exige_revisao() is True


def test_controle_tudo_lido_sem_achado_vira_ausente_nos_quatro_campos():
    docs = {"D1": _principal(), "D2": _info("D2", situacao="enviado", texto="ok")}
    cons = _consolidar(_resp(documentos=[_doc("D1", "contrato"), _doc("D2", "proposta")]), [], docs)
    assert cons.cobertura == "completa"
    assert [getattr(cons, c).status for c in CAMPOS] == ["ausente"] * 4


def test_controle_duplicado_de_original_lido_nao_piora_a_cobertura():
    docs = {"D1": _principal(), "D2": _info("D2", situacao="duplicado", texto="ok")}
    cons = _consolidar(_resp(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo")]), [], docs)
    assert cons.cobertura == "completa" and cons.reajuste.status == "ausente"


@pytest.mark.parametrize("situacao, texto", [
    ("nao_lido", "imagem_precisa_ocr"),
    ("sem_texto", "ok"),
    ("omitido", "ok"),
])
def test_versao_anterior_nao_confirma_quando_principal_atual_nao_foi_lido(situacao, texto):
    docs = {"D1": _info("D1", categoria="principal", versao=2, situacao=situacao, texto=texto, atual=True),
            "D2": _info("D2", categoria="principal", versao=1, data="2024-01-01")}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato")], reajuste=[_ach("IPCA", "D2", 1)])
    cons = _consolidar(resp, [_ev("reajuste.achados[0]", "D2", 1)], docs)
    assert cons.reajuste.status != "confirmado", (cons.reajuste.status, cons.reajuste.motivos)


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


def _json_resposta(documentos, reajuste=(), sem_reajuste=None, confidencialidade=(), lgpd=(), vigencia=()):
    return json.dumps({
        "documentos": list(documentos),
        "reajuste": {"achados": list(reajuste), "sem_reajuste": sem_reajuste},
        "confidencialidade": {"achados": list(confidencialidade)},
        "lgpd": {"achados": list(lgpd)},
        "vigencia": {"achados": list(vigencia)},
        "resumo": "Resumo sintético para o teste.",
        "confianca": "alta",
        "observacoes": None,
    }, ensure_ascii=False)


def _json_doc(id_, tipo, data=None):
    return {"id": id_, "tipo": tipo, "data_documento": data, "numero_aditivo": None}


def _json_indice(indice, documento="D1", pagina=2, trecho=IPCA):
    return {"indice": indice, "papel": "principal", "periodicidade": "anual", "documento": documento,
            "pagina": pagina, "trecho": trecho}


def _pagina(texto, numero=1):
    return f"--- Página {numero} (texto nativo) ---\n{texto}"


def _contrato(agreement_id):
    return Contrato(agreement_header_id=agreement_id, agreement_number=f"SINT-T17R2-{agreement_id}",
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


def test_contagem_de_nao_baixados_conta_erro_e_pendente_e_nao_ignorado(settings):
    with sessao() as s:
        s.add(_contrato(801))
        s.add(_anexo(8001, 801, "principal", texto=_pagina(NEUTRO), versao=1))
        s.add(_anexo(8002, 801, "suporte", download="erro"))
        s.add(_anexo(8003, 801, "suporte", download="pendente"))
        s.add(_anexo(8004, 801, "suporte", download="pendente"))
        s.add(_anexo(8005, 801, None, download="ignorado"))
    contrato, anexos = job.dados_para_analise(801)
    assert contrato["anexos_nao_baixados"] == 3
    assert [a["attached_document_id"] for a in anexos] == [8001]


@pytest.mark.parametrize("download", ["erro", "pendente"])
def test_anexo_nao_baixado_nao_vira_ausente_na_analise(settings, motor, download):
    with sessao() as s:
        s.add(_contrato(802))
        s.add(_anexo(8021, 802, "principal", texto=_pagina(NEUTRO), versao=1))
        s.add(_anexo(8022, 802, "suporte", download=download))
    motor.texto = _json_resposta([_json_doc("D1", "contrato")])
    a = _analisar(802)
    assert motor.chamadas == 1
    assert a.status_indice == "indeterminado"
    assert a.cobertura == "incompleta" and "1 anexo não baixado" in json.loads(a.motivos_cobertura)
    assert a.precisa_revisao is True


def test_anexo_ignorado_nao_torna_cobertura_incompleta(settings, motor):
    with sessao() as s:
        s.add(_contrato(803))
        s.add(_anexo(8031, 803, "principal", texto=_pagina(NEUTRO), versao=1))
        s.add(_anexo(8032, 803, None, download="ignorado"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato")])
    a = _analisar(803)
    assert a.cobertura == "completa" and json.loads(a.motivos_cobertura) == []
    assert a.status_indice == "ausente"


def test_confirmado_por_evidencia_verificada_segue_com_anexo_nao_baixado(settings, motor):
    with sessao() as s:
        s.add(_contrato(804))
        s.add(_anexo(8041, 804, "principal", texto=_pagina(IPCA), versao=1))
        s.add(_anexo(8042, 804, "suporte", download="erro"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato")], reajuste=[_json_indice("IPCA", pagina=1)])
    a = _analisar(804)
    assert a.status_indice == "confirmado" and a.indice_reajuste == "IPCA"
    assert a.cobertura == "incompleta"


def test_principal_unico_com_download_erro_marca_principal_nao_anexado(settings, motor):
    with sessao() as s:
        s.add(_contrato(805))
        s.add(_anexo(8051, 805, "principal", download="erro", versao=1))
        s.add(_anexo(8052, 805, "suporte", texto=_pagina(NEUTRO)))
    motor.texto = _json_resposta([_json_doc("D1", "proposta")])
    a = _analisar(805)
    assert a.status_indice == "indeterminado"
    motivos = json.loads(a.motivos_cobertura)
    assert "contrato principal não anexado" in motivos and "1 anexo não baixado" in motivos
    assert a.contrato_principal_presente is False


@pytest.mark.parametrize("texto_status, texto, motivo", [
    ("parcial", _pagina(NEUTRO), "1 documento lido parcialmente"),
    ("ok", None, "1 documento sem texto"),
    ("imagem_precisa_ocr", None, "1 documento não lido"),
])
def test_suporte_com_texto_ruim_nao_vira_ausente(settings, motor, texto_status, texto, motivo):
    with sessao() as s:
        s.add(_contrato(806))
        s.add(_anexo(8061, 806, "principal", texto=_pagina(NEUTRO), versao=1))
        s.add(_anexo(8062, 806, "suporte", texto=texto, texto_status=texto_status))
    motor.texto = _json_resposta([_json_doc("D1", "contrato"), _json_doc("D2", "proposta")])
    a = _analisar(806)
    assert a.status_indice == "indeterminado"
    assert a.cobertura == "incompleta" and motivo in json.loads(a.motivos_cobertura)


def test_paginas_de_ocr_com_baixa_confianca_do_banco_entram_na_cobertura(settings, motor):
    with sessao() as s:
        s.add(_contrato(807))
        s.add(_anexo(8071, 807, "principal", texto=_pagina(NEUTRO), versao=1))
        for numero, confianca in ((1, 40.0), (2, 95.0), (3, 30.0)):
            s.add(PaginaAnexo(attached_document_id=8071, numero=numero, origem="ocr", texto="x", caracteres=1,
                              confianca_ocr=confianca))
    contrato, anexos = job.dados_para_analise(807)
    assert anexos[0]["paginas_baixa_confianca"] == 2
    motor.texto = _json_resposta([_json_doc("D1", "contrato")])
    a = _analisar(807)
    assert a.cobertura == "incompleta"
    assert "2 páginas com baixa confiança de OCR" in json.loads(a.motivos_cobertura)
    assert a.status_indice == "indeterminado"


def test_sem_reajuste_verificado_contra_indice_do_detector_real_vira_conflito(settings, motor):
    texto = _pagina(IPCA, 1) + "\n--- Página 2 (texto nativo) ---\n" + SEM_REAJUSTE
    with sessao() as s:
        s.add(_contrato(808))
        s.add(_anexo(8081, 808, "principal", texto=texto, versao=1))
    motor.texto = _json_resposta([_json_doc("D1", "contrato")],
                                 sem_reajuste={"documento": "D1", "pagina": 2, "trecho": SEM_REAJUSTE})
    a = _analisar(808)
    assert a.status_indice == "conflito"
    assert "detector encontrou índice (IPCA) em D1 p.1" in json.loads(a.resultado_v2)["reajuste"]["motivos"]
    assert a.precisa_revisao is True


def test_indice_verificado_contra_sem_reajuste_do_detector_real_na_mesma_pagina_vira_conflito(settings, motor):
    texto = _pagina(IPCA + " " + SEM_REAJUSTE, 1)
    with sessao() as s:
        s.add(_contrato(809))
        s.add(_anexo(8091, 809, "principal", texto=texto, versao=1))
    motor.texto = _json_resposta([_json_doc("D1", "contrato")], reajuste=[_json_indice("IPCA", pagina=1)])
    a = _analisar(809)
    assert a.status_indice == "conflito"
    assert "detector encontrou cláusula sem reajuste em D1 p.1" in json.loads(a.resultado_v2)["reajuste"]["motivos"]


def test_principal_atual_com_download_erro_nao_confirma_pela_versao_anterior(settings, motor):
    with sessao() as s:
        s.add(_contrato(810))
        s.add(_anexo(8101, 810, "principal", texto=_pagina(IPCA), versao=1, data="2024-01-10"))
        s.add(_anexo(8102, 810, "principal", download="erro", versao=2, data="2025-02-01"))
    motor.texto = _json_resposta([_json_doc("D1", "contrato")], reajuste=[_json_indice("IPCA", pagina=1)])
    a = _analisar(810)
    assert a.status_indice != "confirmado", (a.status_indice, a.cobertura, a.precisa_revisao)
