from __future__ import annotations

import csv
import io
import json
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.config import Settings
from app.db import sessao
from app.models import Analise, Anexo, Contrato, PaginaAnexo, agora_utc
from app.tela import campos_para_tela, leitura_do_anexo
from tests.conftest import cliente_http

TRECHO = "Sintético: o reajuste segue o IGP-M, com acento: índice anual."
TRECHO_LGPD = "Sintético: cláusula de LGPD."
CAMPOS = ["indice", "confidencialidade", "lgpd", "vigencia"]
STATUS = dict(status_indice="confirmado", status_confidencialidade="ausente", status_lgpd="conflito",
              status_vigencia="indeterminado")


def _raw() -> str:
    return json.dumps({
        "documentos": [{"id": "D1"}, {"id": "D2"}],
        "reajuste": {"achados": [{"documento": "D1", "pagina": 2, "trecho": TRECHO}], "sem_reajuste": None},
        "confidencialidade": {"achados": []},
        "lgpd": {"achados": [{"documento": "D2", "pagina": 5, "trecho": TRECHO_LGPD}]},
        "vigencia": {"achados": []},
    }, ensure_ascii=False)


def _resultado(**por_campo) -> dict:
    base = {
        "reajuste": {"status": "confirmado", "valor": "IGP-M", "caminho": "reajuste.achados[0]", "documento": "D1",
                     "pagina": 2, "motivos": []},
        "confidencialidade": {"status": "ausente", "valor": None, "caminho": None, "documento": None, "pagina": None,
                              "motivos": []},
        "lgpd": {"status": "conflito", "valor": None, "caminho": "lgpd.achados[0]", "documento": "D2", "pagina": 5,
                 "motivos": ["documentos contraditórios"]},
        "vigencia": {"status": "indeterminado", "valor": None, "caminho": None, "documento": None, "pagina": None,
                     "motivos": ["1 documento não lido"]},
        "cobertura": "incompleta", "motivos_cobertura": ["1 documento não lido"],
        "documentos": {"D1": 101, "D2": 102},
    }
    base.update(por_campo)
    return base


def _analise(resultado=None, raw=None, **extra) -> SimpleNamespace:
    campos = dict(STATUS, resultado_v2=json.dumps(_resultado() if resultado is None else resultado, ensure_ascii=False),
                  raw_json=_raw() if raw is None else raw, trecho_reajuste=None, trecho_confidencialidade=None,
                  trecho_lgpd=None)
    campos.update(extra)
    return SimpleNamespace(**campos)


ANEXOS = [SimpleNamespace(attached_document_id=101, file_name="contrato-sintetico.pdf"),
          SimpleNamespace(attached_document_id=102, file_name="aditivo-sintetico.pdf")]


def _por_campo(lista):
    return {c["campo"]: c for c in lista}


@pytest.mark.parametrize("ruim", ["[1, 2]", '"texto"', "42", "null", "", "{quebrado"])
def test_resultado_v2_que_nao_e_objeto_vira_lista_vazia(ruim):
    analise = SimpleNamespace(**dict(STATUS, resultado_v2=ruim, raw_json=_raw(), trecho_reajuste=None,
                                     trecho_confidencialidade=None, trecho_lgpd=None))

    assert campos_para_tela(analise, ANEXOS, []) == []


def test_raw_json_corrompido_mantem_status_e_documento_sem_trecho():
    lista = campos_para_tela(_analise(raw="{quebrado"), ANEXOS, [])

    assert [c["campo"] for c in lista] == CAMPOS
    indice = _por_campo(lista)["indice"]
    assert indice["status"] == "confirmado" and indice["attached_document_id"] == 101
    assert indice["trecho"] is None


@pytest.mark.parametrize("caminho", [
    "reajuste.achados[7]",
    "reajuste.achados[-1]",
    "reajuste.sem_reajuste",
    "vigencia.achados[0]",
    "../reajuste.achados[0]",
    "reajuste.achados[0]; DROP",
    "reajuste.achados[0]\n",
    "lgpd",
    "",
])
def test_caminho_invalido_ou_inexistente_nao_gera_trecho(caminho):
    resultado = _resultado(reajuste={"status": "confirmado", "valor": "IGP-M", "caminho": caminho, "documento": "D1",
                                     "pagina": 2, "motivos": []})

    indice = _por_campo(campos_para_tela(_analise(resultado), ANEXOS, []))["indice"]

    assert indice["trecho"] is None
    assert indice["status"] == "confirmado"


@pytest.mark.parametrize("caminho", [None, 123, ["reajuste.achados[0]"], {"a": 1}])
def test_caminho_que_nao_e_texto_nao_quebra(caminho):
    resultado = _resultado(reajuste={"status": "confirmado", "valor": "IGP-M", "caminho": caminho, "documento": "D1",
                                     "pagina": 2, "motivos": []})

    indice = _por_campo(campos_para_tela(_analise(resultado), ANEXOS, []))["indice"]

    assert indice["trecho"] is None and indice["segunda_passada"] is False


def test_trecho_que_nao_e_texto_no_raw_nao_vaza():
    raw = json.dumps({"reajuste": {"achados": [{"documento": "D1", "pagina": 2, "trecho": 12345}]}})

    assert _por_campo(campos_para_tela(_analise(raw=raw), ANEXOS, []))["indice"]["trecho"] is None


def test_achados_que_nao_e_lista_no_raw_nao_quebram():
    raw = json.dumps({"reajuste": {"achados": {"0": {"trecho": "x"}}}, "lgpd": "texto solto"})

    lista = _por_campo(campos_para_tela(_analise(raw=raw), ANEXOS, []))

    assert lista["indice"]["trecho"] is None and lista["lgpd"]["trecho"] is None


def test_segunda_passada_sem_coluna_de_trecho_fica_nula():
    resultado = _resultado(lgpd={"status": "confirmado", "valor": "sim", "caminho": "segunda_passada.lgpd",
                                 "documento": "D2", "pagina": 5, "motivos": []})

    lgpd = _por_campo(campos_para_tela(_analise(resultado, trecho_lgpd=None, status_lgpd="confirmado"), ANEXOS, []))["lgpd"]

    assert lgpd["trecho"] is None and lgpd["segunda_passada"] is True


def test_documento_sem_rotulo_no_mapa_fica_sem_anexo():
    resultado = _resultado(reajuste={"status": "confirmado", "valor": "IGP-M", "caminho": "reajuste.achados[0]",
                                     "documento": "D9", "pagina": 2, "motivos": []})

    indice = _por_campo(campos_para_tela(_analise(resultado), ANEXOS, []))["indice"]

    assert indice["documento"] == "D9" and indice["attached_document_id"] is None
    assert indice["file_name"] is None and indice["pagina"] == 2


@pytest.mark.parametrize("documento", [None, 5, ["D1"]])
def test_documento_que_nao_e_rotulo_texto_nao_quebra(documento):
    resultado = _resultado(reajuste={"status": "confirmado", "valor": "IGP-M", "caminho": None, "documento": documento,
                                     "pagina": None, "motivos": []})

    indice = _por_campo(campos_para_tela(_analise(resultado), ANEXOS, []))["indice"]

    assert indice["attached_document_id"] is None and indice["origem_pagina"] is None


def test_pagina_de_outro_anexo_nao_casa_com_a_evidencia():
    paginas = [SimpleNamespace(attached_document_id=102, numero=2, origem="ocr", confianca_ocr=40.0)]

    indice = _por_campo(campos_para_tela(_analise(), ANEXOS, paginas))["indice"]

    assert indice["origem_pagina"] is None and indice["confianca_pagina"] is None


def test_pagina_ocr_com_confianca_nula_nao_quebra():
    paginas = [SimpleNamespace(attached_document_id=101, numero=2, origem="ocr", confianca_ocr=None)]

    indice = _por_campo(campos_para_tela(_analise(), ANEXOS, paginas))["indice"]

    assert indice["origem_pagina"] == "ocr" and indice["confianca_pagina"] is None


def test_status_nulo_em_um_campo_nao_derruba_os_outros():
    lista = campos_para_tela(_analise(status_lgpd=None), ANEXOS, [])

    assert len(lista) == 4
    assert _por_campo(lista)["lgpd"]["status"] is None
    assert _por_campo(lista)["indice"]["status"] == "confirmado"


def test_motivos_com_tipos_estranhos_sao_filtrados():
    resultado = _resultado(reajuste={"status": "confirmado", "valor": "IGP-M", "caminho": None, "documento": None,
                                     "pagina": None, "motivos": [1, None, "ok", {"a": 1}]})

    assert _por_campo(campos_para_tela(_analise(resultado), ANEXOS, []))["indice"]["motivos"] == ["ok"]


def test_leitura_limite_exato_nao_conta_como_baixa_confianca():
    no_limite = [SimpleNamespace(origem="ocr", confianca_ocr=70.0)]
    abaixo = [SimpleNamespace(origem="ocr", confianca_ocr=69.9)]

    assert leitura_do_anexo(no_limite, 70.0)["paginas_baixa_confianca"] == 0
    assert leitura_do_anexo(abaixo, 70.0)["paginas_baixa_confianca"] == 1


def test_leitura_ocr_sem_confianca_nao_entra_na_media():
    paginas = [SimpleNamespace(origem="ocr", confianca_ocr=None), SimpleNamespace(origem="nativo", confianca_ocr=None)]

    assert leitura_do_anexo(paginas, 70.0) == {"paginas": 2, "paginas_ocr": 1, "confianca_media_ocr": None,
                                               "paginas_baixa_confianca": 0}


@pytest.fixture
def config_fixa(monkeypatch):
    from app.routes import contratos as rotas

    monkeypatch.setattr(rotas, "get_settings", lambda: Settings(_env_file=None))


@pytest.fixture
def cliente(settings, config_fixa):
    from app.main import app

    return cliente_http(app)


def _contrato(agreement_id: int, numero: str, analisado: bool = True, **analise) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=agreement_id, agreement_number=numero, supplier="Fornecedor sintético",
                       start_date="2025-01-01", end_date="2027-08-31", has_attachments=True))
        s.flush()
        if analisado:
            s.add(Analise(agreement_header_id=agreement_id, analisado_em=agora_utc(), **analise))


def _cenario(agreement_id: int, numero: str, **analise) -> None:
    documentos = {"D1": agreement_id * 10 + 1, "D2": agreement_id * 10 + 2}
    padrao = dict(STATUS, indice_reajuste="IGP-M", precisa_revisao=True, pendencia_documentacao=True,
                  motivos_revisao=json.dumps(["lgpd: documentos contraditórios", "pendência de documentação"],
                                             ensure_ascii=False),
                  motivos_cobertura=json.dumps(["1 documento não lido"]), cobertura="incompleta",
                  resultado_v2=json.dumps(_resultado(documentos=documentos), ensure_ascii=False), raw_json=_raw(),
                  trecho_reajuste=None)
    padrao.update(analise)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=agreement_id, agreement_number=numero, supplier="Fornecedor sintético",
                       start_date="2025-01-01", end_date="2027-08-31", has_attachments=True))
        s.flush()
        for doc_id, nome in ((documentos["D1"], "contrato-sintetico.pdf"), (documentos["D2"], "aditivo-sintetico.pdf")):
            s.add(Anexo(attached_document_id=doc_id, agreement_header_id=agreement_id, file_name=nome,
                        download_status="baixado", texto_status="ok", texto_extraido="Texto sintético.",
                        content_type="application/pdf", categoria="principal", versao_contrato=1, tipo_real="pdf",
                        leitura_origem="ocr", paginas=1, hash_sha256=f"h-{doc_id}", oracle_creation_date="2025-01-10"))
        s.flush()
        s.add(PaginaAnexo(attached_document_id=documentos["D1"], numero=1, origem="ocr", texto="Página sintética.",
                          caracteres=16, confianca_ocr=65.0, alertas=json.dumps(["baixa_confianca"])))
        s.add(Analise(agreement_header_id=agreement_id, analisado_em=agora_utc(), **padrao))


def _numeros(cliente, **params) -> set[str]:
    return {c["agreement_number"] for c in cliente.get("/api/contratos", params=params).json()["itens"]}


def test_detalhe_sem_analise_devolve_campos_vazios(settings, cliente):
    _contrato(9601, "T25X-0001", analisado=False)

    r = cliente.get("/api/contratos/9601")

    assert r.status_code == 200
    assert r.json()["campos"] == [] and r.json()["analise"] is None


def test_detalhe_resultado_v2_que_nao_e_objeto_nao_quebra(settings, cliente):
    _cenario(9602, "T25X-0002", resultado_v2="[1]")

    r = cliente.get("/api/contratos/9602")

    assert r.status_code == 200 and r.json()["campos"] == []


def test_detalhe_motivos_corrompidos_nao_quebram(settings, cliente):
    _cenario(9603, "T25X-0003", motivos_revisao="{corrompido", motivos_cobertura="{corrompido")

    r = cliente.get("/api/contratos/9603")

    assert r.status_code == 200
    alertas = r.json()["alertas"]
    pendencia = next(a for a in alertas if a["tipo"] == "pendencia_documentacao")
    assert pendencia["motivos"] == []
    revisao = next(a for a in alertas if a["tipo"] == "precisa_revisao")
    assert revisao["motivos"] == []


def test_alerta_de_pendencia_some_quando_ja_revisado(settings, cliente):
    _cenario(9604, "T25X-0004", revisado_por_humano=True)

    alertas = cliente.get("/api/contratos/9604").json()["alertas"]

    assert not any(a["tipo"] == "pendencia_documentacao" for a in alertas)


def test_detalhe_evidencia_de_anexo_que_nao_esta_no_contrato(settings, cliente):
    _cenario(9605, "T25X-0005", resultado_v2=json.dumps(_resultado(documentos={"D1": 999999, "D2": 96052})))

    r = cliente.get("/api/contratos/9605")

    assert r.status_code == 200
    indice = next(c for c in r.json()["campos"] if c["campo"] == "indice")
    assert indice["attached_document_id"] == 999999 and indice["file_name"] is None


def test_lista_nao_traz_campos_nem_trecho(settings, cliente):
    _cenario(9606, "T25X-0006")

    r = cliente.get("/api/contratos")

    assert r.status_code == 200
    item = next(i for i in r.json()["itens"] if i["agreement_number"] == "T25X-0006")
    assert "campos" not in item
    assert "Sintético" not in r.text


def test_rota_paginas_anexo_sem_paginas_devolve_lista_vazia(settings, cliente):
    with sessao() as s:
        s.add(Contrato(agreement_header_id=9607, agreement_number="T25X-0007", supplier="Fornecedor sintético",
                       start_date="2025-01-01", end_date="2027-08-31", has_attachments=True))
        s.flush()
        s.add(Anexo(attached_document_id=96071, agreement_header_id=9607, file_name="vazio-sintetico.pdf",
                    download_status="baixado", texto_status="ok", texto_extraido="", content_type="application/pdf",
                    categoria="principal", versao_contrato=1, tipo_real="pdf", leitura_origem="nativo", paginas=0,
                    hash_sha256="h-96071", oracle_creation_date="2025-01-10"))

    r = cliente.get("/api/anexos/96071/paginas")

    assert r.status_code == 200 and r.json() == []


def test_rota_paginas_com_alertas_corrompidos_devolve_lista_vazia(settings, cliente):
    _cenario(9608, "T25X-0008")
    with sessao() as s:
        s.query(PaginaAnexo).filter_by(attached_document_id=96081).one().alertas = "{quebrado"

    r = cliente.get("/api/anexos/96081/paginas")

    assert r.status_code == 200
    assert r.json()[0]["alertas"] == []


def test_filtros_de_status_invalidos_viram_422(settings, cliente):
    assert cliente.get("/api/contratos", params={"status_indice": "talvez"}).status_code == 422
    assert cliente.get("/api/contratos", params={"pendencia_documentacao": "talvez"}).status_code == 422
    assert cliente.get("/api/contratos/exportar", params={"status_lgpd": "x"}).status_code == 422


def test_filtro_conflito_combina_com_status_do_campo(settings, cliente):
    _contrato(9611, "T25X-0011", status_indice="confirmado", status_confidencialidade="ausente",
              status_lgpd="conflito", status_vigencia="ausente", precisa_revisao=True)
    _contrato(9612, "T25X-0012", status_indice="indeterminado", status_confidencialidade="ausente",
              status_lgpd="conflito", status_vigencia="ausente", precisa_revisao=True)

    assert _numeros(cliente, conflito="true", status_indice="confirmado") == {"T25X-0011"}


def test_dashboard_cards_batem_com_a_lista(settings, cliente):
    _contrato(9621, "T25X-A", status_indice="confirmado", precisa_revisao=True, pendencia_documentacao=False,
              revisado_por_humano=False)
    _contrato(9622, "T25X-B", status_indice="confirmado", precisa_revisao=True, pendencia_documentacao=None,
              revisado_por_humano=False)
    _contrato(9623, "T25X-C", status_indice="indeterminado", precisa_revisao=True, pendencia_documentacao=True,
              revisado_por_humano=False)
    _contrato(9624, "T25X-D", status_indice="indeterminado", precisa_revisao=True, pendencia_documentacao=True,
              revisado_por_humano=True)
    _contrato(9625, "T25X-E", status_indice="confirmado", precisa_revisao=False, pendencia_documentacao=False)

    cards = cliente.get("/api/dashboard").json()["cards"]
    revisao = _numeros(cliente, precisa_revisao="true", pendencia_documentacao="false")
    pendencia = _numeros(cliente, pendencia_documentacao="true")

    assert cards["revisao_ia_duvida"] == len(revisao) == 2
    assert revisao == {"T25X-A", "T25X-B"}
    assert cards["pendencia_documentacao"] == len(pendencia) == 1
    assert pendencia == {"T25X-C"}
    assert cards["precisam_revisao"] == 3


def test_dashboard_conflitos_bate_com_o_filtro(settings, cliente):
    _contrato(9631, "T25X-F", status_indice="confirmado", status_confidencialidade="conflito",
              status_lgpd="ausente", status_vigencia="ausente", precisa_revisao=True, pendencia_documentacao=False)
    _contrato(9632, "T25X-G", status_indice="confirmado", status_confidencialidade="ausente",
              status_lgpd="ausente", status_vigencia="ausente", precisa_revisao=False, pendencia_documentacao=False)

    cards = cliente.get("/api/dashboard").json()["cards"]

    assert cards["conflitos"] == 1
    assert _numeros(cliente, conflito="true") == {"T25X-F"}


def _csv(cliente, **params) -> list[list[str]]:
    r = cliente.get("/api/contratos/exportar", params={"formato": "csv", **params})
    assert r.status_code == 200
    return list(csv.reader(io.StringIO(r.content.decode("utf-8-sig")), delimiter=";"))


def test_exportacao_todas_as_linhas_com_o_mesmo_numero_de_colunas(settings, cliente):
    _cenario(9641, "T25X-0041")
    _contrato(9642, "T25X-0042", analisado=False)
    _contrato(9643, "T25X-0043", status_indice="confirmado", motivos_revisao="{corrompido")

    linhas = _csv(cliente)

    cabecalho = linhas[0]
    assert len(linhas) == 4
    assert all(len(linha) == len(cabecalho) for linha in linhas[1:])


@pytest.mark.parametrize("motivo", ["=1+1", "+1", "-1", "@SOMA(A1)"])
def test_exportacao_protege_motivo_que_comeca_com_formula(settings, cliente, motivo):
    _cenario(9651, "T25X-0051", motivos_revisao=json.dumps([motivo]))

    linhas = _csv(cliente)
    cabecalho = linhas[0]
    linha = next(x for x in linhas[1:] if x[0] == "T25X-0051")

    assert linha[cabecalho.index("motivos_revisao")] == "'" + motivo

    ws = load_workbook(io.BytesIO(cliente.get("/api/contratos/exportar", params={"formato": "xlsx"}).content)).active
    cab_xlsx = [c.value for c in ws[1]]
    linha_xlsx = next(r for r in ws.iter_rows(min_row=2, values_only=True) if r[0] == "T25X-0051")
    assert linha_xlsx[cab_xlsx.index("motivos_revisao")] == "'" + motivo


def test_exportacao_preserva_acentos_nas_colunas_novas(settings, cliente):
    _cenario(9661, "T25X-0061", motivos_revisao=json.dumps(["pendência: índice não lido"], ensure_ascii=False))

    linhas = _csv(cliente)
    cabecalho = linhas[0]
    linha = next(x for x in linhas[1:] if x[0] == "T25X-0061")

    assert linha[cabecalho.index("motivos_revisao")] == "pendência: índice não lido"


def test_exportacao_com_filtro_conflito_so_traz_os_conflitos(settings, cliente):
    _contrato(9671, "T25X-0071", status_lgpd="conflito", status_indice="confirmado", status_confidencialidade="ausente",
              status_vigencia="ausente", precisa_revisao=True)
    _contrato(9672, "T25X-0072", status_lgpd="confirmado", status_indice="confirmado",
              status_confidencialidade="ausente", status_vigencia="ausente", precisa_revisao=False)

    linhas = _csv(cliente, conflito="true")

    numeros = {x[0] for x in linhas[1:]}
    assert numeros == {"T25X-0071"}


@pytest.mark.parametrize("campo_ausente", ["raw_json", "resultado_v2"])
def test_coluna_ausente_null_nao_quebra_campos(campo_ausente):
    analise = _analise(**{campo_ausente: None})

    lista = campos_para_tela(analise, ANEXOS, [])

    if campo_ausente == "resultado_v2":
        assert lista == []
    else:
        assert [c["campo"] for c in lista] == CAMPOS
        assert _por_campo(lista)["indice"]["trecho"] is None


def test_detalhe_com_raw_json_nulo_nao_quebra(settings, cliente):
    _cenario(9681, "T25X-0081", raw_json=None)

    r = cliente.get("/api/contratos/9681")

    assert r.status_code == 200
    assert [c["campo"] for c in r.json()["campos"]] == CAMPOS
    assert r.json()["campos"][0]["trecho"] is None
