import copy
import json

import pytest

from app.ai.analisar import validar_resposta
from app.ai.esquema import (
    CONFIANCAS, ESQUEMA_V2, INDICES, PROMPT_VERSAO, TIPOS_DOCUMENTO, TIPOS_VIGENCIA, extrair_json, para_campos_antigos,
    validar_contexto, validar_resposta_v2,
)

SEGREDO = "CLAUSULA-SECRETA-NAO-PODE-APARECER-NO-ERRO"


def evidencia(**campos) -> dict:
    return {"documento": "D1", "pagina": 1, "trecho": "Os preços serão reajustados anualmente pelo IPCA.", **campos}


def achado_reajuste(**campos) -> dict:
    return {"indice": "IPCA", "papel": "principal", "periodicidade": "anual", **evidencia(), **campos}


def resposta_completa(**campos) -> dict:
    base = {
        "documentos": [
            {"id": "D1", "tipo": "aditivo", "data_documento": "2026-09-22", "numero_aditivo": "2"},
            {"id": "D2", "tipo": "contrato", "data_documento": None, "numero_aditivo": None},
        ],
        "reajuste": {"achados": [achado_reajuste(documento="D2", pagina=3)], "sem_reajuste": None},
        "confidencialidade": {"achados": [evidencia(documento="D2", pagina=5,
                                                    trecho="As partes manterão sigilo sobre as informações.")]},
        "lgpd": {"achados": [evidencia(documento="D2", pagina=6, trecho="Cumprirão a Lei 13.709/2018 (LGPD).")]},
        "vigencia": {"achados": [{"tipo": "data_fim", "data_fim": "2026-12-10", "prazo_meses": None,
                                  "inicio_referencia": None, "documento": "D1", "pagina": 1,
                                  "trecho": "Fica prorrogada a vigência até 10/12/2026."}]},
        "resumo": "Prestação de serviços de manutenção.",
        "confianca": "alta",
        "observacoes": None,
    }
    base.update(campos)
    return base


def resposta_vazia(**campos) -> dict:
    base = {
        "documentos": [],
        "reajuste": {"achados": [], "sem_reajuste": None},
        "confidencialidade": {"achados": []},
        "lgpd": {"achados": []},
        "vigencia": {"achados": []},
        "resumo": "Sem cláusulas localizadas.",
        "confianca": "media",
        "observacoes": None,
    }
    base.update(campos)
    return base


def texto(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)


MAPA = {"D1": {1, 2}, "D2": {1, 2, 3, 5, 6}}


def _objetos(no, caminho="raiz"):
    if isinstance(no, dict):
        if no.get("type") == "object":
            yield caminho, no
        for chave, valor in no.items():
            yield from _objetos(valor, f"{caminho}.{chave}")
    elif isinstance(no, list):
        for i, valor in enumerate(no):
            yield from _objetos(valor, f"{caminho}[{i}]")


def test_esquema_valido_para_saida_estruturada():
    objetos = list(_objetos(ESQUEMA_V2))
    assert len(objetos) >= 10
    for caminho, obj in objetos:
        assert obj.get("additionalProperties") is False, caminho
        assert set(obj["required"]) == set(obj["properties"]), caminho

    proibidas = {"minimum", "maximum", "minLength", "maxLength", "exclusiveMinimum", "exclusiveMaximum"}

    def sem_limites(no, caminho="raiz"):
        if isinstance(no, dict):
            for chave, valor in no.items():
                assert chave not in proibidas, f"{caminho}.{chave}"
                sem_limites(valor, f"{caminho}.{chave}")
        elif isinstance(no, list):
            for i, valor in enumerate(no):
                sem_limites(valor, f"{caminho}[{i}]")

    sem_limites(ESQUEMA_V2)
    assert ESQUEMA_V2["properties"]["reajuste"]["properties"]["achados"]["items"]["properties"]["indice"]["enum"] == list(INDICES)
    assert PROMPT_VERSAO == "2.1"


def test_esquema_serializa_para_json():
    assert json.loads(json.dumps(ESQUEMA_V2, ensure_ascii=False)) == ESQUEMA_V2


def test_exemplo_completo_valido():
    resp = validar_resposta_v2(texto(resposta_completa()))
    assert resp.reajuste.achados[0].indice == "IPCA"
    assert resp.vigencia.achados[0].data_fim == "2026-12-10"
    assert resp.documentos[0].tipo == "aditivo"


def test_exemplo_vazio_valido():
    resp = validar_resposta_v2(texto(resposta_vazia()))
    assert resp.reajuste.achados == [] and resp.reajuste.sem_reajuste is None
    assert resp.confidencialidade.achados == [] and resp.lgpd.achados == []


def test_sem_reajuste_sozinho_e_valido():
    obj = resposta_vazia()
    obj["reajuste"]["sem_reajuste"] = evidencia(trecho="Os preços são fixos e irreajustáveis.")
    resp = validar_resposta_v2(texto(obj))
    assert resp.reajuste.sem_reajuste.documento == "D1"


def test_indice_fora_do_enum_invalido():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["indice"] = "IGPM"
    with pytest.raises(ValueError, match="indice"):
        validar_resposta_v2(texto(obj))


@pytest.mark.parametrize("data", ["31/12/2026", "2026-02-30"])
def test_data_invalida(data):
    obj = resposta_completa()
    obj["vigencia"]["achados"][0]["data_fim"] = data
    with pytest.raises(ValueError, match="data_fim"):
        validar_resposta_v2(texto(obj))


def test_chave_extra_invalida():
    obj = resposta_completa(campo_inventado="x")
    with pytest.raises(ValueError, match="campo não previsto no formato") as e:
        validar_resposta_v2(texto(obj))
    assert "campo_inventado" not in str(e.value)


def test_trecho_vazio_invalido():
    obj = resposta_completa()
    obj["lgpd"]["achados"][0]["trecho"] = ""
    with pytest.raises(ValueError, match="trecho"):
        validar_resposta_v2(texto(obj))


def test_trecho_longo_invalido():
    obj = resposta_completa()
    obj["lgpd"]["achados"][0]["trecho"] = "x" * 1001
    with pytest.raises(ValueError, match="trecho"):
        validar_resposta_v2(texto(obj))


def test_pagina_zero_invalida():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["pagina"] = 0
    with pytest.raises(ValueError, match="pagina"):
        validar_resposta_v2(texto(obj))


def test_documento_mal_formado():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["documento"] = "doc1"
    with pytest.raises(ValueError, match="documento"):
        validar_resposta_v2(texto(obj))


def test_documento_com_quebra_de_linha_nao_passa():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["documento"] = "D1\n"
    with pytest.raises(ValueError, match="documento"):
        validar_resposta_v2(texto(obj))


def test_vigencia_data_fim_sem_data():
    obj = resposta_completa()
    obj["vigencia"]["achados"][0] = {**obj["vigencia"]["achados"][0], "tipo": "data_fim", "data_fim": None}
    with pytest.raises(ValueError, match="data_fim"):
        validar_resposta_v2(texto(obj))


def test_vigencia_prazo_sem_meses():
    obj = resposta_completa()
    obj["vigencia"]["achados"][0] = {**obj["vigencia"]["achados"][0], "tipo": "prazo_meses",
                                     "data_fim": None, "prazo_meses": None}
    with pytest.raises(ValueError, match="prazo_meses"):
        validar_resposta_v2(texto(obj))


def test_prazo_meses_fora_do_intervalo_invalido():
    obj = resposta_completa()
    obj["vigencia"]["achados"][0] = {**obj["vigencia"]["achados"][0], "tipo": "prazo_meses",
                                     "data_fim": None, "prazo_meses": 0}
    with pytest.raises(ValueError, match="prazo_meses"):
        validar_resposta_v2(texto(obj))


def test_tipo_de_vigencia_e_documento_do_enum():
    assert set(TIPOS_VIGENCIA) == {"data_fim", "prazo_meses", "indeterminada", "renovacao_automatica"}
    assert "aditivo" in TIPOS_DOCUMENTO and CONFIANCAS == ("alta", "media", "baixa")
    obj = resposta_completa()
    obj["documentos"][0]["tipo"] = "rascunho"
    with pytest.raises(ValueError, match="tipo"):
        validar_resposta_v2(texto(obj))


def test_sem_reajuste_com_achados_invalido():
    obj = resposta_completa()
    obj["reajuste"]["sem_reajuste"] = evidencia()
    with pytest.raises(ValueError, match="sem_reajuste com achados de reajuste"):
        validar_resposta_v2(texto(obj))


def test_resposta_sem_json_invalida():
    with pytest.raises(ValueError, match="JSON"):
        validar_resposta_v2("não é json")


def test_texto_antes_e_depois_e_markdown_sao_aceitos():
    envelope = "Claro!\n```json\n" + texto(resposta_vazia()) + "\n```\nQualquer dúvida, avise."
    assert extrair_json(envelope)["resumo"] == "Sem cláusulas localizadas."
    assert validar_resposta_v2(envelope).confianca == "media"


def test_null_em_campo_opcional_vira_none():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["periodicidade"] = "null"
    obj["documentos"][0]["numero_aditivo"] = ""
    resp = validar_resposta_v2(texto(obj))
    assert resp.reajuste.achados[0].periodicidade is None
    assert resp.documentos[0].numero_aditivo is None


def test_resumo_e_observacoes_sao_cortados():
    obj = resposta_completa(resumo="r" * 2000, observacoes="o" * 3000)
    resp = validar_resposta_v2(texto(obj))
    assert len(resp.resumo) == 1500 and len(resp.observacoes) == 2000


def test_resumo_vazio_invalido():
    with pytest.raises(ValueError, match="resumo"):
        validar_resposta_v2(texto(resposta_completa(resumo="   ")))


def test_id_de_documento_repetido_invalido():
    obj = resposta_completa()
    obj["documentos"][1]["id"] = "D1"
    with pytest.raises(ValueError, match="id repetido"):
        validar_resposta_v2(texto(obj))


def test_erro_nao_repete_conteudo():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["indice"] = "IGPM"
    obj["reajuste"]["achados"][0]["trecho"] = SEGREDO
    obj["resumo"] = SEGREDO
    with pytest.raises(ValueError) as e:
        validar_resposta_v2(texto(obj))
    assert SEGREDO not in str(e.value)
    assert "indice" in str(e.value)


def test_erro_de_contexto_nao_repete_conteudo():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["documento"] = "D9"
    obj["reajuste"]["achados"][0]["trecho"] = SEGREDO
    resp = validar_resposta_v2(texto(obj))
    with pytest.raises(ValueError) as e:
        validar_contexto(resp, MAPA)
    assert SEGREDO not in str(e.value)


def test_validar_resposta_do_modulo_analisar_usa_o_v2():
    assert validar_resposta(texto(resposta_vazia())).confianca == "media"
    with pytest.raises(ValueError):
        validar_resposta(json.dumps({"indice_reajuste": "IPCA"}))


def test_contexto_valido_passa():
    resp = validar_resposta_v2(texto(resposta_completa()))
    validar_contexto(resp, MAPA)


def test_contexto_documento_inexistente():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["documento"] = "D9"
    resp = validar_resposta_v2(texto(obj))
    with pytest.raises(ValueError, match="D9 não existe") as e:
        validar_contexto(resp, MAPA)
    assert "reajuste.achados[0].documento" in str(e.value)


def test_contexto_documento_da_lista_inexistente():
    obj = resposta_completa()
    obj["documentos"].append({"id": "D9", "tipo": "outro", "data_documento": None, "numero_aditivo": None})
    resp = validar_resposta_v2(texto(obj))
    with pytest.raises(ValueError, match="documentos\\[2\\].id: D9 não existe"):
        validar_contexto(resp, MAPA)


def test_contexto_pagina_fora():
    obj = resposta_completa()
    obj["vigencia"]["achados"][0]["documento"] = "D2"
    obj["vigencia"]["achados"][0]["pagina"] = 7
    resp = validar_resposta_v2(texto(obj))
    with pytest.raises(ValueError, match="vigencia.achados\\[0\\].pagina: página 7 não foi enviada para D2"):
        validar_contexto(resp, MAPA)


def test_contexto_duplicado_citado():
    obj = resposta_completa()
    obj["confidencialidade"]["achados"][0]["documento"] = "D3"
    resp = validar_resposta_v2(texto(obj))
    mapa = {**MAPA, "D3": set()}
    with pytest.raises(ValueError, match="D3 é cópia de outro documento: cite o original"):
        validar_contexto(resp, mapa, duplicados={"D3": "D2"})


def test_contexto_sem_pagina_enviada_sem_duplicado_informado():
    obj = resposta_completa()
    obj["confidencialidade"]["achados"][0]["documento"] = "D3"
    resp = validar_resposta_v2(texto(obj))
    with pytest.raises(ValueError, match="não foi enviada para D3"):
        validar_contexto(resp, {**MAPA, "D3": set()})


def test_contexto_sem_reajuste_conferido():
    obj = resposta_vazia()
    obj["reajuste"]["sem_reajuste"] = evidencia(documento="D9", trecho="Preços fixos.")
    resp = validar_resposta_v2(texto(obj))
    with pytest.raises(ValueError, match="reajuste.sem_reajuste.documento: D9 não existe"):
        validar_contexto(resp, MAPA)


def test_contexto_lista_todos_os_problemas():
    obj = resposta_completa()
    obj["reajuste"]["achados"][0]["documento"] = "D9"
    obj["lgpd"]["achados"][0]["pagina"] = 99
    resp = validar_resposta_v2(texto(obj))
    with pytest.raises(ValueError) as e:
        validar_contexto(resp, MAPA)
    assert "D9 não existe" in str(e.value) and "página 99 não foi enviada para D2" in str(e.value)


def _resp(**campos):
    return validar_resposta_v2(texto(resposta_completa(**campos)))


def test_campos_antigos_escolhem_o_principal():
    achados = [achado_reajuste(indice="IGP-M", papel="substituto", trecho="Trecho do substituto."),
               achado_reajuste(indice="IPCA", papel="principal", trecho="Trecho do principal.")]
    campos = para_campos_antigos(_resp(reajuste={"achados": achados, "sem_reajuste": None}))
    assert campos["indice_reajuste"] == "IPCA" and campos["trecho_reajuste"] == "Trecho do principal."


def test_campos_antigos_sem_principal_usa_o_primeiro():
    achados = [achado_reajuste(indice="INPC", papel="especifico", trecho="Trecho do item."),
               achado_reajuste(indice="IPCA", papel="substituto", trecho="Outro trecho.")]
    campos = para_campos_antigos(_resp(reajuste={"achados": achados, "sem_reajuste": None}))
    assert campos["indice_reajuste"] == "INPC" and campos["periodicidade_reajuste"] == "anual"


@pytest.mark.parametrize("indice", ["IPCA-E", "IPCA-15", "IGP-DI", "percentual_fixo", "outro"])
def test_campos_antigos_indice_fora_das_colunas_vira_outro(indice):
    achados = [achado_reajuste(indice=indice)]
    campos = para_campos_antigos(_resp(reajuste={"achados": achados, "sem_reajuste": None}))
    assert campos["indice_reajuste"] == "outro"


def test_campos_antigos_sem_achado_de_reajuste():
    campos = para_campos_antigos(_resp(reajuste={"achados": [], "sem_reajuste": None}))
    assert campos["indice_reajuste"] == "nao_encontrado"
    assert campos["trecho_reajuste"] is None and campos["periodicidade_reajuste"] is None


def test_campos_antigos_sem_confidencialidade_lgpd_nem_vigencia():
    campos = para_campos_antigos(_resp(confidencialidade={"achados": []}, lgpd={"achados": []},
                                       vigencia={"achados": []}))
    assert campos["tem_clausula_confidencialidade"] == "nao_encontrado"
    assert campos["trecho_confidencialidade"] is None
    assert campos["menciona_lgpd"] is False and campos["trecho_lgpd"] is None
    assert campos["data_fim_vigencia_pdf"] is None


def test_campos_antigos_data_fim_do_primeiro_achado_com_data():
    vigencia = {"achados": [
        {"tipo": "prazo_meses", "data_fim": None, "prazo_meses": 12, "inicio_referencia": "2025-01-01",
         "documento": "D1", "pagina": 1, "trecho": "Prazo de 12 meses."},
        {"tipo": "data_fim", "data_fim": "2027-03-31", "prazo_meses": None, "inicio_referencia": None,
         "documento": "D1", "pagina": 1, "trecho": "Vigência até 31/03/2027."},
    ]}
    campos = para_campos_antigos(_resp(vigencia=vigencia))
    assert campos["data_fim_vigencia_pdf"] == "2027-03-31"


def test_campos_antigos_confidencialidade_lgpd_e_resumo():
    campos = para_campos_antigos(_resp())
    assert campos["tem_clausula_confidencialidade"] == "sim"
    assert campos["trecho_confidencialidade"] == "As partes manterão sigilo sobre as informações."
    assert campos["menciona_lgpd"] is True and campos["trecho_lgpd"] == "Cumprirão a Lei 13.709/2018 (LGPD)."
    assert campos["resumo"] == "Prestação de serviços de manutenção." and campos["confianca"] == "alta"
    assert set(campos) == {"indice_reajuste", "trecho_reajuste", "periodicidade_reajuste",
                           "tem_clausula_confidencialidade", "trecho_confidencialidade", "menciona_lgpd",
                           "trecho_lgpd", "data_fim_vigencia_pdf", "resumo", "confianca"}


def test_campos_antigos_nao_mudam_a_resposta_original():
    obj = copy.deepcopy(resposta_completa())
    resp = validar_resposta_v2(json.dumps(obj))
    para_campos_antigos(resp)
    assert resp.model_dump()["reajuste"]["achados"][0]["indice"] == "IPCA"
