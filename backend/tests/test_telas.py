from __future__ import annotations

import csv
import io
import json
import logging
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.config import Settings
from app.db import sessao
from app.models import Analise, Anexo, Contrato, PaginaAnexo, agora_utc
from app.tela import campos_para_tela, leitura_do_anexo
from tests.conftest import cliente_http

TRECHO_INDICE = "Sintético: o reajuste segue o IPCA anual."
TRECHO_LGPD = "Sintético: as partes cumprirão a LGPD."
TRECHO_2A = "Sintético: trecho confirmado na segunda passada."
ORDEM_CAMPOS = ["indice", "confidencialidade", "lgpd", "vigencia"]
COLUNAS_NOVAS = ["status_indice", "status_confidencialidade", "status_lgpd", "status_vigencia", "vigencia_tipo",
                 "vigencia_calculada", "cobertura", "pendencia_documentacao", "motivos_revisao"]


def _raw() -> str:
    return json.dumps({
        "documentos": [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None},
                       {"id": "D2", "tipo": "aditivo", "data_documento": None, "numero_aditivo": "1"}],
        "reajuste": {"achados": [{"documento": "D1", "pagina": 2, "trecho": TRECHO_INDICE, "indice": "IPCA",
                                  "papel": "principal", "periodicidade": "anual"}], "sem_reajuste": None},
        "confidencialidade": {"achados": []},
        "lgpd": {"achados": [{"documento": "D2", "pagina": 5, "trecho": TRECHO_LGPD}]},
        "vigencia": {"achados": []},
        "resumo": "Resumo sintético.", "confianca": "alta", "observacoes": None,
    }, ensure_ascii=False)


def _resultado(**por_campo) -> dict:
    base = {
        "reajuste": {"status": "confirmado", "valor": "IPCA", "caminho": "reajuste.achados[0]", "documento": "D1",
                     "pagina": 2, "motivos": []},
        "confidencialidade": {"status": "ausente", "valor": None, "caminho": None, "documento": None, "pagina": None,
                              "motivos": []},
        "lgpd": {"status": "conflito", "valor": None, "caminho": "lgpd.achados[0]", "documento": "D2", "pagina": 5,
                 "motivos": ["documentos contraditórios (D1, D2)"]},
        "vigencia": {"status": "indeterminado", "valor": None, "caminho": None, "documento": None, "pagina": None,
                     "motivos": ["1 documento não lido"]},
        "vigencia_tipo": None, "vigencia_calculada": False, "periodicidade": "anual", "cobertura": "incompleta",
        "motivos_cobertura": ["1 documento não lido"], "contrato_principal_presente": True,
        "documentos": {"D1": 101, "D2": 102},
    }
    base.update(por_campo)
    return base


STATUS_PADRAO = dict(status_indice="confirmado", status_confidencialidade="ausente", status_lgpd="conflito",
                     status_vigencia="indeterminado")


def _analise(resultado: dict | None = None, raw: str | None = None, **extra) -> SimpleNamespace:
    campos = dict(STATUS_PADRAO, resultado_v2=json.dumps(resultado if resultado is not None else _resultado(),
                                                          ensure_ascii=False),
                  raw_json=raw if raw is not None else _raw(), trecho_reajuste=None, trecho_confidencialidade=None,
                  trecho_lgpd=None)
    campos.update(extra)
    return SimpleNamespace(**campos)


ANEXOS = [SimpleNamespace(attached_document_id=101, file_name="contrato-sintetico.pdf"),
          SimpleNamespace(attached_document_id=102, file_name="aditivo-sintetico.pdf")]


def _por_campo(lista: list[dict]) -> dict[str, dict]:
    return {c["campo"]: c for c in lista}


def test_campos_para_tela_quatro_campos_com_evidencia():
    lista = campos_para_tela(_analise(), ANEXOS, [])

    assert [c["campo"] for c in lista] == ORDEM_CAMPOS
    campos = _por_campo(lista)
    indice = campos["indice"]
    assert indice["status"] == "confirmado" and indice["valor"] == "IPCA"
    assert indice["documento"] == "D1" and indice["pagina"] == 2
    assert indice["attached_document_id"] == 101 and indice["file_name"] == "contrato-sintetico.pdf"
    assert indice["trecho"] == TRECHO_INDICE and indice["segunda_passada"] is False
    assert campos["lgpd"]["status"] == "conflito"
    assert campos["lgpd"]["motivos"] == ["documentos contraditórios (D1, D2)"]
    assert campos["lgpd"]["attached_document_id"] == 102 and campos["lgpd"]["trecho"] == TRECHO_LGPD
    assert campos["confidencialidade"]["status"] == "ausente" and campos["confidencialidade"]["documento"] is None
    assert campos["vigencia"]["status"] == "indeterminado" and campos["vigencia"]["motivos"] == ["1 documento não lido"]


def test_campos_segunda_passada_usa_coluna_de_trecho():
    resultado = _resultado(
        reajuste={"status": "confirmado", "valor": "IGP-M", "caminho": "segunda_passada.reajuste", "documento": "D2",
                  "pagina": 4, "motivos": ["confirmado na segunda passada"]},
        vigencia={"status": "confirmado", "valor": "2027-08-31", "caminho": "segunda_passada.vigencia",
                  "documento": "D1", "pagina": 3, "motivos": []},
    )
    lista = campos_para_tela(_analise(resultado, trecho_reajuste=TRECHO_2A, status_vigencia="confirmado"), ANEXOS, [])

    campos = _por_campo(lista)
    assert campos["indice"]["trecho"] == TRECHO_2A and campos["indice"]["segunda_passada"] is True
    assert campos["indice"]["attached_document_id"] == 102
    assert campos["vigencia"]["segunda_passada"] is True and campos["vigencia"]["trecho"] is None


def test_campos_sem_mapa_documentos_attached_nulo():
    resultado = _resultado()
    del resultado["documentos"]

    campos = _por_campo(campos_para_tela(_analise(resultado), ANEXOS, []))

    assert campos["indice"]["documento"] == "D1"
    assert campos["indice"]["attached_document_id"] is None and campos["indice"]["file_name"] is None
    assert campos["indice"]["trecho"] == TRECHO_INDICE


def test_campos_analise_antiga_lista_vazia():
    antiga = SimpleNamespace(status_indice=None, status_confidencialidade=None, status_lgpd=None,
                             status_vigencia=None, resultado_v2=None, raw_json=_raw(), trecho_reajuste=None,
                             trecho_confidencialidade=None, trecho_lgpd=None)

    assert campos_para_tela(antiga, ANEXOS, []) == []
    assert campos_para_tela(None, ANEXOS, []) == []


def test_campo_com_pagina_ocr_traz_origem_e_confianca():
    paginas = [SimpleNamespace(attached_document_id=101, numero=2, origem="ocr", confianca_ocr=91.0),
               SimpleNamespace(attached_document_id=102, numero=5, origem="nativo", confianca_ocr=None)]

    campos = _por_campo(campos_para_tela(_analise(), ANEXOS, paginas))

    assert campos["indice"]["origem_pagina"] == "ocr" and campos["indice"]["confianca_pagina"] == 91.0
    assert campos["lgpd"]["origem_pagina"] == "nativo" and campos["lgpd"]["confianca_pagina"] is None
    assert campos["confidencialidade"]["origem_pagina"] is None


def test_leitura_do_anexo_agrega_paginas():
    paginas = [SimpleNamespace(origem="nativo", confianca_ocr=None),
               SimpleNamespace(origem="ocr", confianca_ocr=95.0),
               SimpleNamespace(origem="ocr", confianca_ocr=60.0),
               SimpleNamespace(origem="ocr", confianca_ocr=88.0),
               SimpleNamespace(origem="formulario", confianca_ocr=None)]

    assert leitura_do_anexo(paginas, 70.0) == {"paginas": 5, "paginas_ocr": 3, "confianca_media_ocr": 81.0,
                                               "paginas_baixa_confianca": 1}
    assert leitura_do_anexo(paginas, 90.0)["paginas_baixa_confianca"] == 2
    assert leitura_do_anexo([], 70.0) == {"paginas": 0, "paginas_ocr": 0, "confianca_media_ocr": None,
                                          "paginas_baixa_confianca": 0}


@pytest.fixture
def cliente(settings):
    from app.main import app

    return cliente_http(app)


@pytest.fixture
def config_fixa(monkeypatch):
    from app.routes import contratos as rotas

    monkeypatch.setattr(rotas, "get_settings", lambda: Settings(_env_file=None))


def _contrato(agreement_id: int, numero: str, analisado: bool = True, **analise) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=agreement_id, agreement_number=numero, supplier="Fornecedor sintético",
                       start_date="2025-01-01", end_date="2027-08-31", has_attachments=True))
        s.flush()
        if analisado:
            s.add(Analise(agreement_header_id=agreement_id, analisado_em=agora_utc(), **analise))


def _cenario(agreement_id: int = 9501, numero: str = "CT25-0001", resultado_bruto: str | None = None) -> None:
    documentos = {"D1": agreement_id * 10 + 1, "D2": agreement_id * 10 + 2}
    resultado = resultado_bruto if resultado_bruto is not None else json.dumps(
        _resultado(documentos=documentos), ensure_ascii=False)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=agreement_id, agreement_number=numero, supplier="Fornecedor sintético",
                       start_date="2025-01-01", end_date="2027-08-31", has_attachments=True))
        s.flush()
        for doc_id, nome in ((agreement_id * 10 + 1, "contrato-sintetico.pdf"),
                             (agreement_id * 10 + 2, "aditivo-sintetico.pdf")):
            s.add(Anexo(attached_document_id=doc_id, agreement_header_id=agreement_id, file_name=nome,
                        download_status="baixado", texto_status="ok", texto_extraido=_raw(),
                        content_type="application/pdf", categoria="principal", versao_contrato=1, tipo_real="pdf",
                        leitura_origem="ocr", paginas=2, hash_sha256=f"h-{doc_id}",
                        oracle_creation_date="2025-01-10"))
        s.flush()
        s.add(PaginaAnexo(attached_document_id=agreement_id * 10 + 1, numero=1, origem="nativo",
                          texto="Página sintética 1.", caracteres=19, confianca_ocr=None, alertas=None))
        s.add(PaginaAnexo(attached_document_id=agreement_id * 10 + 1, numero=2, origem="ocr",
                          texto="Página sintética 2.", caracteres=19, confianca_ocr=65.0,
                          alertas=json.dumps(["baixa_confianca"])))
        s.add(PaginaAnexo(attached_document_id=agreement_id * 10 + 2, numero=1, origem="ocr",
                          texto="Página sintética 3.", caracteres=19, confianca_ocr=91.0, alertas=None))
        s.add(Analise(agreement_header_id=agreement_id, analisado_em=agora_utc(), indice_reajuste="IPCA",
                      precisa_revisao=True, pendencia_documentacao=True,
                      motivos_revisao=json.dumps(["lgpd: documentos contraditórios (D1, D2)",
                                                  "pendência de documentação", "1 documento não lido"],
                                                 ensure_ascii=False),
                      motivos_cobertura=json.dumps(["1 documento não lido"]), cobertura="incompleta",
                      vigencia_tipo=None, vigencia_calculada=False, raw_json=_raw(), resultado_v2=resultado,
                      trecho_reajuste=None, **STATUS_PADRAO))


def test_rota_paginas_do_anexo(cenario_api, cliente):
    r = cliente.get(f"/api/anexos/{9501 * 10 + 1}/paginas")

    assert r.status_code == 200
    paginas = r.json()
    assert [p["numero"] for p in paginas] == [1, 2]
    assert set(paginas[0]) == {"numero", "origem", "confianca_ocr", "caracteres", "alertas", "texto"}
    assert paginas[1]["origem"] == "ocr" and paginas[1]["confianca_ocr"] == 65.0
    assert paginas[1]["alertas"] == ["baixa_confianca"] and paginas[0]["alertas"] == []
    assert cliente.get("/api/anexos/999999999/paginas").status_code == 404


@pytest.fixture
def cenario_api(settings, config_fixa):
    _cenario()


def test_detalhe_traz_campos_e_leitura_do_anexo(cenario_api, cliente):
    d = cliente.get("/api/contratos/9501").json()

    assert [c["campo"] for c in d["campos"]] == ORDEM_CAMPOS
    assert d["campos"][0]["trecho"] == TRECHO_INDICE and d["campos"][0]["attached_document_id"] == 95011
    assert d["campos"][2]["status"] == "conflito"
    por_id = {a["attached_document_id"]: a for a in d["anexos"]}
    assert por_id[95011]["leitura"] == {"paginas": 2, "paginas_ocr": 1, "confianca_media_ocr": 65.0,
                                        "paginas_baixa_confianca": 1}
    assert por_id[95012]["leitura"] == {"paginas": 1, "paginas_ocr": 1, "confianca_media_ocr": 91.0,
                                        "paginas_baixa_confianca": 0}


def test_detalhe_nao_quebra_com_resultado_v2_corrompido(settings, config_fixa, cliente):
    _cenario(9502, "CT25-0002", resultado_bruto="{resultado quebrado")

    r = cliente.get("/api/contratos/9502")

    assert r.status_code == 200
    assert r.json()["campos"] == [] and r.json()["analise"]["analisado"] is True


def test_detalhe_nao_loga_trecho(cenario_api, cliente, caplog):
    caplog.set_level(logging.DEBUG)

    r = cliente.get("/api/contratos/9501")

    assert TRECHO_INDICE in json.dumps(r.json(), ensure_ascii=False)
    assert TRECHO_INDICE not in caplog.text and TRECHO_LGPD not in caplog.text


def test_alertas_pendencia_separada_da_revisao(cenario_api, cliente):
    alertas = cliente.get("/api/contratos/9501").json()["alertas"]

    assert alertas[0]["tipo"] == "pendencia_documentacao" and alertas[0]["nivel"] == "alerta"
    assert alertas[0]["motivos"] == ["1 documento não lido"]
    revisao = next(a for a in alertas if a["tipo"] == "precisa_revisao")
    assert revisao["motivos"] == ["lgpd: documentos contraditórios (D1, D2)"]
    assert "pendência de documentação" not in json.dumps(revisao, ensure_ascii=False)


def test_exportar_csv_e_excel_com_colunas_novas(cenario_api, settings, cliente):
    with sessao() as s:
        s.query(Analise).filter_by(agreement_header_id=9501).one().vigencia_tipo = "=HYPERLINK(\"x\")"

    r = cliente.get("/api/contratos/exportar", params={"formato": "csv"})
    linhas = list(csv.reader(io.StringIO(r.text[1:]), delimiter=";"))
    cab = linhas[0]
    linha = next(x for x in linhas[1:] if x[0] == "CT25-0001")

    for coluna in COLUNAS_NOVAS:
        assert coluna in cab
    assert linha[cab.index("status_indice")] == "confirmado"
    assert linha[cab.index("status_lgpd")] == "conflito"
    assert linha[cab.index("cobertura")] == "incompleta"
    assert linha[cab.index("pendencia_documentacao")] == "sim"
    assert linha[cab.index("vigencia_calculada")] == "não"
    assert linha[cab.index("motivos_revisao")] == (
        "lgpd: documentos contraditórios (D1, D2) | pendência de documentação | 1 documento não lido")
    assert linha[cab.index("vigencia_tipo")] == "'=HYPERLINK(\"x\")"

    ws = load_workbook(io.BytesIO(cliente.get("/api/contratos/exportar", params={"formato": "xlsx"}).content)).active
    cab_xlsx = [c.value for c in ws[1]]
    for coluna in COLUNAS_NOVAS:
        assert coluna in cab_xlsx
    assert ws.cell(row=2, column=cab_xlsx.index("status_lgpd") + 1).value == "conflito"
    assert ws.cell(row=2, column=cab_xlsx.index("vigencia_tipo") + 1).value == "'=HYPERLINK(\"x\")"


def test_dashboard_revisao_sem_pendencia(settings, cliente):
    _contrato(9511, "CT25-0011", status_indice="conflito", precisa_revisao=True, pendencia_documentacao=False,
              revisado_por_humano=False)
    _contrato(9512, "CT25-0012", status_indice="indeterminado", precisa_revisao=True, pendencia_documentacao=True,
              revisado_por_humano=False)
    _contrato(9513, "CT25-0013", status_indice="indeterminado", precisa_revisao=True, pendencia_documentacao=True,
              revisado_por_humano=True)
    _contrato(9514, "CT25-0014", status_indice="confirmado", precisa_revisao=True, pendencia_documentacao=None,
              revisado_por_humano=False)

    cards = cliente.get("/api/dashboard").json()["cards"]

    assert cards["revisao_ia_duvida"] == 2
    assert cards["pendencia_documentacao"] == 1
    assert cards["precisam_revisao"] == 3
    assert cards["conflitos"] == 1


def test_filtro_conflito_e_status(settings, cliente):
    _contrato(9521, "CT25-0021", status_indice="confirmado", status_lgpd="conflito", status_confidencialidade="ausente",
              status_vigencia="ausente", precisa_revisao=True, pendencia_documentacao=False)
    _contrato(9522, "CT25-0022", status_indice="confirmado", status_lgpd="confirmado", status_confidencialidade="ausente",
              status_vigencia="ausente", precisa_revisao=False, pendencia_documentacao=False)
    _contrato(9523, "CT25-0023", analisado=False)

    def numeros(**params):
        return {c["agreement_number"] for c in cliente.get("/api/contratos", params=params).json()["itens"]}

    assert numeros(conflito="true") == {"CT25-0021"}
    assert numeros(conflito="false") == {"CT25-0022"}
    assert numeros(status_lgpd="conflito") == {"CT25-0021"}
    assert numeros(status_lgpd="confirmado") == {"CT25-0022"}
    assert numeros(pendencia_documentacao="false") == {"CT25-0021", "CT25-0022", "CT25-0023"}
    assert cliente.get("/api/contratos", params={"conflito": "talvez"}).status_code == 422
