import csv
import io
import json
from datetime import date

import pytest
from openpyxl import load_workbook

from app.ai.analisar import pos_processar
from app.ai.esquema import validar_resposta_v2
from app.ai.prompt import montar_mensagem
from tests.test_analise_job import ORIGEM, _esperar, api, com_dados  # noqa: F401


def numeros(api, **q):
    r = api.get("/api/contratos", params=q)
    assert r.status_code == 200, r.text
    return {c["agreement_number"] for c in r.json()["itens"]}


@pytest.mark.parametrize("termo", ["Épsilon", "épsilon", "Epsilon", "EPSILON", "ficticio épsilon"])
def test_busca_ignora_acento_e_maiuscula(com_dados, termo):
    assert numeros(com_dados, q=termo) == {"MOCK-0005"}


def test_percentual_e_sublinhado_sao_texto(com_dados):
    assert numeros(com_dados, q="%") == set()
    assert numeros(com_dados, q="_") == set()


def test_cnpj_formatado(com_dados):
    assert numeros(com_dados, q="00.000.000/0003-53") == {"MOCK-0003"}
    assert numeros(com_dados, q="00000000000353") == {"MOCK-0003"}


def test_contrato_sem_anexo_vai_para_revisao_com_motivo(api):
    jid = api.post("/api/jobs/carga", json={"somente_com_anexo": False}).json()["id"]
    assert _esperar(api, jid)["status"] == "concluido"
    j = _esperar(api, api.post("/api/jobs/analise", json={}).json()["id"])
    assert j["total"] == 5 and j["sucesso"] == 3 and j["sem_ia"] == 2
    log = "\n".join(api.get(f"/api/jobs/{j['id']}").json()["ultimas_linhas_log"])
    assert "MOCK-0004" in log and "sem anexo" in log
    assert "MOCK-0004" in numeros(api, precisa_revisao="true")
    assert "MOCK-0004" not in numeros(api, analisado="true")
    d = api.get("/api/contratos/300000000004").json()
    assert "sem anexo" in d["analise"]["motivo_sem_analise"]
    assert api.get("/api/dashboard").json()["cards"]["analisados"] == 3
    j2 = _esperar(api, api.post("/api/jobs/analise", json={}).json()["id"])
    assert j2["total"] == 0


def test_sem_texto_nao_entra_no_percentual_da_conferencia(com_dados):
    itens = {i["agreement_number"] for i in com_dados.get("/api/conferencia").json()["itens"]}
    assert "MOCK-0002" not in itens


def test_trecho_inexistente_precisa_revisao():
    contrato = {"end_date": "2026-12-10"}
    anexos = [{"texto_status": "ok", "texto": "As partes manterão sigilo. Reajuste anual pelo IPCA."}]
    resp = validar_resposta_v2(json.dumps({
        "documentos": [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None}],
        "reajuste": {"achados": [{"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": "D1",
                                  "pagina": 1, "trecho": "Reajuste pelo IPCA conforme tabela anexa."}],
                     "sem_reajuste": None},
        "confidencialidade": {"achados": [{"documento": "D1", "pagina": 1, "trecho": "As partes manterão sigilo."}]},
        "lgpd": {"achados": []}, "vigencia": {"achados": []}, "resumo": "x", "confianca": "alta",
        "observacoes": None,
    }))
    mapa = montar_mensagem(contrato, anexos, 100_000)[2]
    dados, avisos = pos_processar(resp, contrato, anexos, mapa)
    assert dados["precisa_revisao"] is True and avisos


def test_job_interrompido_guarda_motivo_e_log(api):
    from app.db import sessao
    from app.jobs.gerenciador import marcar_interrompidos
    from app.models import Job

    with sessao() as s:
        s.add(Job(tipo="analise", status="rodando", log="[10:00:00 UTC] Análise iniciada"))
    marcar_interrompidos()
    j = api.get("/api/jobs?tipo=analise").json()[0]
    assert j["status"] == "erro" and "servidor foi reiniciado" in j["etapa_atual"]
    completo = api.get(f"/api/jobs/{j['id']}").json()
    assert completo["ultimas_linhas_log"][0].endswith("Análise iniciada")
    assert "reiniciado" in completo["ultimas_linhas_log"][-1]


def test_id_inexistente_e_recusado(com_dados):
    r = com_dados.post("/api/jobs/analise", json={"ids": [999], "somente_nao_analisados": False})
    assert r.status_code == 400 and "999" in r.json()["detail"]


def test_nada_a_analisar_explica_o_motivo(com_dados):
    j = _esperar(com_dados, com_dados.post("/api/jobs/analise", json={"ids": [300000000001]}).json()["id"])
    assert j["total"] == 0 and j["status"] == "concluido"
    assert "já foram analisados" in j["etapa_atual"] and "Desmarque" in j["etapa_atual"]
    j = _esperar(com_dados, com_dados.post("/api/jobs/analise", json={}).json()["id"])
    assert "todos os contratos já foram analisados" in j["etapa_atual"]


def test_nada_carregado(api):
    j = _esperar(api, api.post("/api/jobs/analise", json={}).json()["id"])
    assert "nenhum contrato carregado" in j["etapa_atual"]


def test_conflito_com_acento(api, monkeypatch):
    from app.jobs import analise as job_analise
    import time

    monkeypatch.setattr(job_analise, "analisar_e_gravar", lambda i: time.sleep(0.4) or {"avisos": []})
    jid = api.post("/api/jobs/carga", json={}).json()["id"]
    _esperar(api, jid)
    r1 = api.post("/api/jobs/analise", json={})
    r2 = api.post("/api/jobs/analise", json={})
    assert r2.status_code == 409 and "análise em andamento" in r2.json()["detail"]
    _esperar(api, r1.json()["id"])


def test_filtro_por_mes_de_vencimento(com_dados):
    assert numeros(com_dados, vence_mes="2026-12") == {"MOCK-0001"}
    assert com_dados.get("/api/contratos", params={"vence_mes": "12/2026"}).status_code == 422


def test_exportacao_com_datas_e_acentos(com_dados):
    r = com_dados.get("/api/contratos/exportar", params={"formato": "csv"})
    linhas = list(csv.reader(io.StringIO(r.text[1:]), delimiter=";"))
    cab = linhas[0]
    por_numero = {l[0]: l for l in linhas[1:]}
    assert por_numero["MOCK-0001"][cab.index("Fim vigência (ERP)")] == "10/12/2026"
    assert por_numero["MOCK-0003"][cab.index("Confiança")] == "média"
    assert "IA não chamada" in por_numero["MOCK-0002"][cab.index("Revisão")]
    ws = load_workbook(io.BytesIO(com_dados.get("/api/contratos/exportar", params={"formato": "xlsx"}).content)).active
    celula = ws.cell(row=2, column=7)
    assert celula.value.date() == date(2026, 12, 10) and celula.number_format == "DD/MM/YYYY"


def test_alerta_de_divergencia_com_data_brasileira(com_dados):
    from app.db import sessao
    from app.models import Analise

    with sessao() as s:
        a = s.query(Analise).filter_by(agreement_header_id=300000000001).one()
        a.divergencia_vigencia, a.data_fim_vigencia_pdf = True, "2027-01-31"
    alertas = com_dados.get("/api/contratos/300000000001").json()["alertas"]
    msg = next(a["mensagem"] for a in alertas if a["tipo"] == "divergencia_vigencia")
    assert "31/01/2027" in msg and "10/12/2026" in msg


def test_log_da_analise_com_acento(com_dados):
    jid = com_dados.get("/api/jobs?tipo=analise").json()[0]["id"]
    log = json.dumps(com_dados.get(f"/api/jobs/{jid}").json()["ultimas_linhas_log"], ensure_ascii=False)
    assert "confiança média" in log and "confiança media" not in log


def test_sem_ia_tem_contador_proprio(com_dados):
    j = com_dados.get("/api/jobs?tipo=analise").json()[0]
    assert j["sucesso"] == 3 and j["sem_ia"] == 1 and j["processados"] == 4
    log = "\n".join(com_dados.get(f"/api/jobs/{j['id']}").json()["ultimas_linhas_log"])
    assert "3 com sucesso, 1 sem IA, 0 com erro" in log


def test_nova_carga_so_reavalia_sem_ia_se_anexo_mudou(com_dados):
    from app.db import sessao
    from app.models import Anexo, agora_utc

    api = com_dados
    _esperar(api, api.post("/api/jobs/carga", json={}).json()["id"])
    j = _esperar(api, api.post("/api/jobs/analise", json={}).json()["id"])
    assert j["total"] == 0
    with sessao() as s:
        s.get(Anexo, 400000000021).alterado_em = agora_utc()
    j = _esperar(api, api.post("/api/jobs/analise", json={}).json()["id"])
    assert j["total"] == 1 and j["sem_ia"] == 1


@pytest.mark.anyio
async def test_mudanca_de_status_do_anexo_marca_alterado_em(settings):
    from app.db import sessao
    from app.jobs.carga import _atualizar_anexo
    from app.models import Anexo, Contrato

    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="X", has_attachments=True))
        s.add(Anexo(attached_document_id=5, agreement_header_id=1, download_status="erro"))
    _atualizar_anexo(5, download_error="de novo")
    with sessao() as s:
        assert s.get(Anexo, 5).alterado_em is None
    _atualizar_anexo(5, download_status="baixado")
    with sessao() as s:
        assert s.get(Anexo, 5).alterado_em is not None


def test_plural_no_log(com_dados):
    j = _esperar(com_dados, com_dados.post("/api/jobs/analise",
                                           json={"ids": [300000000001], "somente_nao_analisados": False}).json()["id"])
    log = "\n".join(com_dados.get(f"/api/jobs/{j['id']}").json()["ultimas_linhas_log"])
    assert "1 contrato selecionado para análise" in log and "1 processado," in log
