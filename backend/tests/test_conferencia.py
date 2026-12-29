import pytest

from tests.test_analise_job import ORIGEM, api, com_dados  # noqa: F401


def test_conferencia_calcula_percentual_e_importa_csv(com_dados):
    api = com_dados
    assert api.put("/api/conferencia/300000000001", json={"indice_reajuste": "IPCA", "menciona_lgpd": True,
                                                          "data_fim_vigencia_pdf": "2026-12-10"}, headers=ORIGEM).status_code == 200
    assert api.put("/api/conferencia/300000000003", json={"indice_reajuste": "IPCA", "menciona_lgpd": False},
                   headers=ORIGEM).status_code == 200
    resumo = {r["pergunta"]: r for r in api.get("/api/conferencia").json()["resumo"]}
    assert resumo["indice_reajuste"]["conferidos"] == 2 and resumo["indice_reajuste"]["percentual"] == 50.0
    assert resumo["menciona_lgpd"]["percentual"] == 100.0
    assert resumo["tem_clausula_confidencialidade"]["percentual"] is None

    csv_txt = api.get("/api/conferencia/exportar").text
    assert "CORRETO_indice_reajuste" in csv_txt
    linhas = csv_txt.lstrip("﻿").splitlines()
    cab = linhas[0].split(";")
    nova = []
    for l in linhas[1:]:
        c = l.split(";")
        if len(c) == len(cab) and c[0] == "300000000005":
            c[cab.index("CORRETO_confidencialidade")] = "nao_encontrado"
            c[cab.index("CORRETO_fim_vigencia_pdf")] = "nenhuma"
        nova.append(";".join(c))
    r = api.post("/api/conferencia/importar", json={"csv": "\n".join([linhas[0]] + nova)}, headers=ORIGEM)
    assert r.status_code == 200 and r.json()["erros"] == [], r.json()
    resumo = {r["pergunta"]: r for r in api.get("/api/conferencia").json()["resumo"]}
    assert resumo["tem_clausula_confidencialidade"]["percentual"] == 100.0
    assert resumo["data_fim_vigencia_pdf"]["conferidos"] == 2


CAB = ("AgreementHeaderId;Nº;Fornecedor;IA_indice_reajuste;CORRETO_indice_reajuste;ACERTO_indice_reajuste;"
       "IA_confidencialidade;CORRETO_confidencialidade;ACERTO_confidencialidade;IA_lgpd;CORRETO_lgpd;ACERTO_lgpd;"
       "IA_fim_vigencia_pdf;CORRETO_fim_vigencia_pdf;ACERTO_fim_vigencia_pdf;Observacao")
SALVO = {"indice_reajuste": "IPCA", "tem_clausula_confidencialidade": "sim", "menciona_lgpd": True,
         "data_fim_vigencia_pdf": "2026-12-10"}


def _correto(api, numero):
    return next(i for i in api.get("/api/conferencia").json()["itens"] if i["agreement_number"] == numero)["correto"]


def _salvar_0001(api):
    assert api.put("/api/conferencia/300000000001", json=SALVO).status_code == 200


def test_csv_com_aspas_quebradas_e_recusado_sem_apagar(com_dados):
    api = com_dados
    _salvar_0001(api)
    csv_txt = CAB + '\n300000000001;"MOCK-0001;Forn;IPCA;IPCA\n'
    r = api.post("/api/conferencia/importar", json={"csv": csv_txt})
    assert r.status_code == 400 and "nada foi gravado" in r.json()["detail"].lower()
    assert _correto(api, "MOCK-0001") == SALVO


def test_celula_em_branco_mantem_o_que_estava_salvo(com_dados):
    api = com_dados
    _salvar_0001(api)
    csv_txt = "﻿" + CAB + "\n300000000001;MOCK-0001;Forn;IPCA;;;sim;;;sim;;;2026-12-10;;;\n"
    r = api.post("/api/conferencia/importar", json={"csv": csv_txt})
    assert r.status_code == 200 and r.json()["gravados"] == 0
    assert _correto(api, "MOCK-0001") == SALVO


def test_celula_preenchida_atualiza_so_aquela_resposta(com_dados):
    api = com_dados
    _salvar_0001(api)
    csv_txt = CAB + "\n300000000001;MOCK-0001;Forn;IPCA;IGP-M;;sim;;;sim;;;2026-12-10;31/12/2026;;\n"
    r = api.post("/api/conferencia/importar", json={"csv": csv_txt})
    assert r.status_code == 200, r.text
    assert _correto(api, "MOCK-0001") == {**SALVO, "indice_reajuste": "IGP-M", "data_fim_vigencia_pdf": "2026-12-31"}


def test_tudo_ou_nada(com_dados):
    api = com_dados
    _salvar_0001(api)
    csv_txt = (CAB + "\n300000000003;MOCK-0003;F;IGP-M;IGP-M;;;;;;;;;;;"
               + "\n300000000001;MOCK-0001;F;IPCA;XPTO;;;;;;;;;;;\n")
    r = api.post("/api/conferencia/importar", json={"csv": csv_txt})
    assert r.status_code == 400
    detalhe = r.json()["detail"]
    assert "linha 3" in detalhe and "CORRETO_indice_reajuste" in detalhe and "XPTO" in detalhe
    assert _correto(api, "MOCK-0003")["indice_reajuste"] is None
    assert _correto(api, "MOCK-0001") == SALVO


@pytest.mark.parametrize("csv_txt,trecho", [
    ("AgreementHeaderId,CORRETO_indice_reajuste\n300000000001,IPCA\n", "ponto e vírgula"),
    ("", "vazio"),
    (CAB + "\n300000000001;MOCK-0001\n", "colunas"),
    (CAB + "\n999;X;F;IPCA;IPCA;;;;;;;;;;;\n", "não encontrado"),
    (CAB + "\n300000000001;X;F;IPCA;IPCA;;;;;;;;;2026-02-30;;\n", "CORRETO_fim_vigencia_pdf"),
])
def test_mensagens_claras(com_dados, csv_txt, trecho):
    r = com_dados.post("/api/conferencia/importar", json={"csv": csv_txt})
    assert r.status_code == 400 and trecho in r.json()["detail"], r.text


def test_data_em_formato_brasileiro_na_tela(com_dados):
    r = com_dados.put("/api/conferencia/300000000001", json={"data_fim_vigencia_pdf": "31/12/2026"})
    assert r.status_code == 200
    assert _correto(com_dados, "MOCK-0001")["data_fim_vigencia_pdf"] == "2026-12-31"


@pytest.mark.parametrize("ident", ["²", "1" * 23, "9999999999999999999", "١٢٣", "-1", "1.0"])
def test_id_estranho_no_csv_da_400(com_dados, ident):
    r = com_dados.post("/api/conferencia/importar", json={"csv": CAB + f"\n{ident};X;F;IPCA;IPCA;;;;;;;;;;;\n"})
    assert r.status_code == 400 and "AgreementHeaderId" in r.json()["detail"]


def test_id_grande_demais_na_url_da_400(com_dados):
    assert com_dados.put("/api/conferencia/" + "1" * 23, json={}).status_code in (400, 422)
    assert com_dados.get("/api/contratos/" + "1" * 23).status_code in (400, 422)


def test_contrato_fora_da_conferencia_e_recusado(com_dados):
    api = com_dados
    _salvar_0001(api)
    itens = {i["agreement_number"] for i in api.get("/api/conferencia").json()["itens"]}
    assert "MOCK-0002" not in itens
    csv_txt = (CAB + "\n300000000001;MOCK-0001;F;IPCA;IGP-M;;;;;;;;;;;"
               + "\n300000000002;MOCK-0002;F;;IPCA;;;;;;;;;;;\n")
    r = api.post("/api/conferencia/importar", json={"csv": csv_txt})
    assert r.status_code == 400
    assert "300000000002" in r.json()["detail"] and "não está na conferência" in r.json()["detail"]
    assert _correto(api, "MOCK-0001") == SALVO
    vazio = CAB + "\n300000000002;MOCK-0002;F;;;;;;;;;;;;;\n"
    r = api.post("/api/conferencia/importar", json={"csv": vazio})
    assert r.status_code == 200 and r.json()["gravados"] == 0
    assert api.put("/api/conferencia/300000000002", json={"indice_reajuste": "IPCA"}).status_code == 409
