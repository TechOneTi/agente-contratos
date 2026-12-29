import base64
import json
import logging
import re

import httpx
import pymupdf
import pytest
from pydantic import ValidationError

from app import descobrir_contratos as dc
from app.oracle_client import (
    MENSAGEM_URL_RECUSADA,
    AcaoRecusada,
    OracleClient,
    OracleErro,
    UrlRecusada,
    link_por_rel,
    montar_q_ec,
    normalizar_contrato_ec,
    normalizar_documento_ec,
    versoes_atuais,
)
from mock_oracle.app import criar_app

pytestmark = pytest.mark.anyio

BASE = "https://oracle.test/fscmRestApi/resources/11.13.18.05"
BASE_SIMULADO = "http://oracle.test/fscmRestApi/resources/11.13.18.05"
SENHA = "credencial-ficticia"
ACAO = f"{BASE}/contracts/u1/child/ContractTerms/t1/action/downloadContractTerms"
CORPO_OK = json.dumps({"lockTerms": False, "regenerateContractTerms": False})
CPF = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
CNPJ = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}")
UID_ZERADO = "0" * 40
_BASIC = "Basic " + base64.b64encode(f"usuario:{SENHA}".encode()).decode()


class Cliente(OracleClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.esperas: list[float] = []

    async def _esperar(self, segundos: float) -> None:
        self.esperas.append(segundos)


def cliente(handler, base: str = BASE, **kwargs) -> Cliente:
    return Cliente(base, "usuario", SENHA, transport=httpx.MockTransport(handler), backoff_base=0.0, **kwargs)


def pagina(itens: list[dict]) -> dict:
    return {"items": itens, "count": len(itens), "hasMore": False, "limit": 100, "offset": 0}


@pytest.mark.parametrize("href", ["https://oracle.test/x\x00y", "https://oracle.test/a\nb", "http://[::1/x"])
async def test_href_malformado_continua_oracle_erro(href):
    chegou = []

    def handler(req):
        chegou.append(str(req.url))
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(OracleErro):
            await c._get_json(href)
    assert chegou == []


async def test_acao_com_chave_duplicada_e_recusada():
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    corpo = '{"lockTerms": true, "lockTerms": false, "regenerateContractTerms": false}'
    async with cliente(handler) as c:
        with pytest.raises(AcaoRecusada):
            await c._enviar("POST", ACAO, content=corpo)
    assert chegou == []


async def test_head_e_options_recusados_sem_chegar_ao_servidor():
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        for metodo in ("HEAD", "OPTIONS"):
            with pytest.raises(AcaoRecusada):
                await c._enviar(metodo, f"{BASE}/contracts")
        assert c.contagem_guarda == {"recusadas": 2, "redirecionamentos": 0}
    assert chegou == []


async def test_redirect_para_http_no_mesmo_host_barrado():
    chegou = []

    def handler(req):
        chegou.append(str(req.url))
        if req.url.path.endswith("/inicio"):
            return httpx.Response(302, headers={"Location": BASE.replace("https", "http") + "/contracts"})
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada):
            await c._enviar("GET", f"{BASE}/inicio")
    assert chegou == [f"{BASE}/inicio"]


async def test_redirect_relativo_no_mesmo_servidor_segue_e_conta():
    chegou = []

    def handler(req):
        chegou.append(str(req.url))
        if req.url.path.endswith("/inicio"):
            return httpx.Response(302, headers={"Location": "/fscmRestApi/resources/11.13.18.05/contracts"})
        return httpx.Response(200, json=pagina([]))

    async with cliente(handler) as c:
        resposta = await c._enviar("GET", f"{BASE}/inicio")
        assert resposta.status_code == 200
        assert c.contagem_guarda == {"recusadas": 0, "redirecionamentos": 1}
    assert chegou == [f"{BASE}/inicio", "https://oracle.test/fscmRestApi/resources/11.13.18.05/contracts"]


async def test_redirect_308_de_post_da_acao_para_outro_host_barrado():
    chegou = []

    def handler(req):
        chegou.append((req.method, req.url.host))
        if req.method == "POST":
            return httpx.Response(308, headers={"Location": "https://sso.outro.test/x/action/downloadContractTerms"})
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada):
            await c._enviar("POST", ACAO, content=CORPO_OK)
        assert c.contagem_guarda == {"recusadas": 1, "redirecionamentos": 1}
    assert chegou == [("POST", "oracle.test")]


async def test_redirect_307_de_post_da_acao_para_outra_acao_barrado():
    chegou = []

    def handler(req):
        chegou.append((req.method, req.url.path.rsplit("/", 1)[-1]))
        if req.method == "POST":
            return httpx.Response(307, headers={"Location": f"{BASE}/contracts/u1/action/downloadLatestContractDocument"})
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(AcaoRecusada):
            await c._enviar("POST", ACAO, content=CORPO_OK)
    assert chegou == [("POST", "downloadContractTerms")]


async def test_cadeia_mesmo_host_depois_outro_host_barrada():
    chegou = []

    def handler(req):
        chegou.append(req.url.path)
        if req.url.path.endswith("/a"):
            return httpx.Response(302, headers={"Location": f"{BASE}/b"})
        if req.url.path.endswith("/b"):
            return httpx.Response(302, headers={"Location": "https://sso.outro.test/c"})
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada):
            await c._enviar("GET", f"{BASE}/a")
        assert c.contagem_guarda == {"recusadas": 1, "redirecionamentos": 2}
    assert chegou == ["/fscmRestApi/resources/11.13.18.05/a", "/fscmRestApi/resources/11.13.18.05/b"]


async def test_erro_no_callback_nao_impede_a_recusa(caplog):
    chegou = []

    def handler(req):
        chegou.append(str(req.url))
        if req.url.path.endswith("/inicio"):
            return httpx.Response(302, headers={"Location": "https://sso.outro.test/x"})
        return httpx.Response(200, json={})

    def callback_ruim():
        raise RuntimeError("segredo-do-callback")

    async with cliente(handler) as c:
        c.ao_recusar = callback_ruim
        c.ao_redirecionar = callback_ruim
        with pytest.raises(AcaoRecusada):
            await c._enviar("DELETE", f"{BASE}/contracts")
        with pytest.raises(UrlRecusada):
            await c._enviar("GET", f"{BASE}/inicio")
    assert chegou == [f"{BASE}/inicio"]
    assert "segredo-do-callback" not in caplog.text


async def test_recusa_nao_gasta_retry():
    chegou = []

    def handler(req):
        chegou.append(str(req.url))
        return httpx.Response(200, json={})

    async with cliente(handler, max_tentativas=3) as c:
        with pytest.raises(UrlRecusada):
            await c._get_json("https://sso.outro.test/x")
        assert c.esperas == []
    assert chegou == []


async def test_mensagem_e_log_nao_levam_o_host(caplog):
    caplog.set_level(logging.DEBUG)

    def handler(req):
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada) as exc:
            await c._get_json("https://sso.segredo-host.test/x")
        with pytest.raises(UrlRecusada) as exc_acao:
            await c._enviar("POST", "https://sso.segredo-host.test/x/action/downloadContractTerms", content=CORPO_OK)
    assert str(exc.value) == MENSAGEM_URL_RECUSADA
    assert "segredo-host" not in str(exc.value) + str(exc_acao.value) + caplog.text


async def test_chamador_da_descoberta_conta_recusa_uma_vez():
    def handler(req):
        if req.url.path.endswith("/inicio"):
            return httpx.Response(302, headers={"Location": "https://sso.outro.test/x"})
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        chamador = dc.Chamador(c)
        with pytest.raises(dc.UrlRecusada):
            await chamador.get(f"{BASE}/inicio")
        assert chamador.contagem["recusadas"] == 1 and chamador.contagem["redirecionamentos"] == 1
        with pytest.raises(dc.UrlRecusada):
            await chamador.get("https://sso.outro.test/y")
        assert chamador.contagem["recusadas"] == 2


async def test_fluxo_dos_acordos_so_faz_get_no_mesmo_servidor(tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=False)
    interno = httpx.ASGITransport(app=app)
    pedidos: list[tuple[str, str]] = []

    class Gravador(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            pedidos.append((request.method, request.url.host))
            return await interno.handle_async_request(request)

    async with Cliente(BASE_SIMULADO, "usuario", SENHA, transport=Gravador(), backoff_base=0.0) as c:
        acordos = (await c.listar_contratos(limit=100))["items"]
        baixado = False
        for acordo in acordos:
            anexos = await c.listar_anexos(int(acordo["AgreementHeaderId"]))
            for anexo in anexos:
                if anexo["file_contents_url"] and not baixado:
                    await c.baixar_arquivo(anexo["file_contents_url"], tmp_path / "anexo.pdf", anexo["file_length"])
                    baixado = True
    assert baixado, "o simulado devia ter ao menos um anexo com download"
    assert {m for m, _ in pedidos} == {"GET"}
    assert {h for _, h in pedidos} == {"oracle.test"}


async def test_child_sem_href_nao_e_pedido():
    chegou = []

    def handler(req):
        chegou.append(req.url.path)
        return httpx.Response(200, json=pagina([]))

    item = {"links": [
        {"rel": "child", "name": "ContractDocuments", "href": None, "kind": "collection"},
        {"rel": "child", "name": "SupportingDocuments", "href": "", "kind": "collection"},
        {"rel": "child", "name": "UploadedRevisions", "kind": "collection"},
    ]}
    async with cliente(handler) as c:
        assert await c.listar_documentos_ec(item) == []
        assert await c.listar_relacionados_ec(item) == []
    assert chegou == []


def test_url_download_so_sai_do_enclosure():
    solto = normalizar_documento_ec({"AttachedDocumentId": 1, "DatatypeCode": "FILE", "FileName": "a.pdf",
                                     "FileContentsUrl": f"{BASE}/x", "links": []}, "ContractDocuments")
    so_imagem = normalizar_documento_ec({"AttachedDocumentId": 2, "DatatypeCode": "FILE", "links": [
        {"rel": "enclosure", "name": "FileWebImage", "href": f"{BASE}/y"}]}, "ContractDocuments")
    sem_nome = normalizar_documento_ec({"AttachedDocumentId": 3, "DatatypeCode": "FILE", "links": [
        {"rel": "enclosure", "href": f"{BASE}/z"}]}, "ContractDocuments")
    assert solto["url_download"] is None
    assert so_imagem["url_download"] is None
    assert sem_nome["url_download"] is None


def test_contractterms_sem_enclosure_ou_com_outro_nome_nao_tem_download():
    sem_enclosure = normalizar_documento_ec({"AttachedDocumentId": 9, "AttachedDocumentFileName": "termos.pdf",
                                             "links": []}, "ContractTerms")
    outro_nome = normalizar_documento_ec({"AttachedDocumentId": 10, "AttachedDocumentFileName": "termos2.pdf",
                                          "links": [{"rel": "enclosure", "name": "FileContents",
                                                     "href": f"{BASE}/t"}]}, "ContractTerms")
    for doc in (sem_enclosure, outro_nome):
        assert doc["categoria"] == "contrato" and doc["url_download"] is None
    assert sem_enclosure["nome"] == "termos.pdf"


def test_web_page_com_enclosure_continua_sem_download():
    doc = normalizar_documento_ec({"AttachedDocumentId": 4, "DatatypeCode": "WEB_PAGE", "CategoryName": "OKC_DOCUMENTS_PCD",
                                   "links": [{"rel": "enclosure", "name": "FileContents", "href": f"{BASE}/w"}]},
                                  "ContractDocuments")
    assert doc["categoria"] == "principal" and doc["url_download"] is None


async def test_colecao_sem_items_para_sem_repetir():
    contagem = []

    def handler(req):
        contagem.append(req.url.path)
        return httpx.Response(200, json={"hasMore": True})

    item = {"links": [{"rel": "child", "name": "ContractDocuments", "href": f"{BASE}/contracts/u1/child/C",
                       "kind": "collection"}]}
    async with cliente(handler) as c:
        assert await c.listar_documentos_ec(item) == []
    assert len(contagem) == 1


def test_versoes_atuais_com_versao_textual_e_nula():
    itens = [
        {"ContractNumber": "A", "MajorVersion": "abc", "n": 1},
        {"ContractNumber": "A", "MajorVersion": "2", "n": 2},
        {"ContractNumber": "A", "MajorVersion": None, "n": 3},
        {"ContractNumber": "B", "MajorVersion": None, "n": 4},
    ]
    assert [i["n"] for i in versoes_atuais(itens)] == [2, 4]


def test_versoes_atuais_vazia_e_sem_numero_nao_quebra():
    assert versoes_atuais([]) == []
    assert versoes_atuais([{"ContractNumber": None}, {"ContractNumber": ""}, {}]) == []


def test_montar_q_ec_aspas_tipos_e_vazios():
    assert montar_q_ec({"ContractNumber": "A' OR '1'='1"}) == "ContractNumber='A'' OR ''1''=''1'"
    assert montar_q_ec({"ContractNumber": 123}) == "ContractNumber='123'"
    assert montar_q_ec(None, "2025-01-01'--") == "LastUpdateDate>'2025-01-01''--'"
    assert montar_q_ec({"ContractNumber": "X"}, "") == "ContractNumber='X'"


def test_normalizar_contrato_ec_valores_vazios_e_links_estranhos():
    n = normalizar_contrato_ec({"ContractId": "", "AgreedAmount": "", "ContractNumber": "",
                                "links": "abc"})
    assert n["contract_id"] is None and n["valor_acordado"] is None
    assert n["numero"] == "" and n["href_item"] is None


def test_link_por_rel_so_le_links_existentes():
    assert link_por_rel({"links": None}, "self") is None
    assert link_por_rel({"links": [{"rel": "child", "name": "X", "href": "h"}]}, "child", "Y") is None
    assert link_por_rel({"links": [None, "x", {"rel": "child", "name": "X", "href": "h"}]}, "child", "X") == "h"


async def _lista_simulado(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://oracle.test") as ac:
        resposta = await ac.get("/fscmRestApi/resources/11.13.18.05/contracts", params={"limit": 100},
                                headers={"Authorization": _BASIC})
        return resposta.json()["items"]


async def test_simulado_recusa_metodos_que_nao_sao_get():
    app = criar_app(atraso=0.0, simular_falhas=False)
    itens = await _lista_simulado(app)
    uid = re.search(r"contracts/([0-9a-f]{40})", itens[0]["links"][0]["href"]).group(1)
    cab = {"Authorization": _BASIC}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://oracle.test") as ac:
        respostas = [
            await ac.post("/fscmRestApi/resources/11.13.18.05/contracts", headers=cab, json={}),
            await ac.patch(f"/fscmRestApi/resources/11.13.18.05/contracts/{uid}", headers=cab, json={}),
            await ac.delete(f"/fscmRestApi/resources/11.13.18.05/contracts/{uid}", headers=cab),
            await ac.put(f"/fscmRestApi/resources/11.13.18.05/contracts/{uid}", headers=cab, json={}),
        ]
    assert all(r.status_code >= 400 for r in respostas), [r.status_code for r in respostas]


async def test_simulado_onlyData_tira_os_links_e_sem_ele_vem_com_links():
    app = criar_app(atraso=0.0, simular_falhas=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://oracle.test") as ac:
        cab = {"Authorization": _BASIC}
        so_dados = (await ac.get("/fscmRestApi/resources/11.13.18.05/contracts",
                                 params={"onlyData": "true", "limit": 2}, headers=cab)).json()["items"]
        com_links = (await ac.get("/fscmRestApi/resources/11.13.18.05/contracts",
                                  params={"limit": 2}, headers=cab)).json()["items"]
    assert all("links" not in i for i in so_dados)
    rels = [(lk["rel"], lk.get("name")) for lk in com_links[0]["links"]]
    assert ("child", "ContractDocuments") in rels and ("child", "RelatedDocument") in rels
    assert any(rel == "action" for rel, _ in rels)


async def test_simulado_uid_desconhecido_e_filho_errado_dao_404():
    app = criar_app(atraso=0.0, simular_falhas=False)
    itens = await _lista_simulado(app)
    uid = re.search(r"contracts/([0-9a-f]{40})", itens[0]["links"][0]["href"]).group(1)
    cab = {"Authorization": _BASIC}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://oracle.test") as ac:
        desconhecido = await ac.get(f"/fscmRestApi/resources/11.13.18.05/contracts/{UID_ZERADO}", headers=cab)
        filho_errado = await ac.get(f"/fscmRestApi/resources/11.13.18.05/contracts/{uid}/child/Inventado", headers=cab)
    assert desconhecido.status_code == 404
    assert filho_errado.status_code == 404


async def test_simulado_download_com_uid_de_outro_contrato_dao_404(tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=False)
    itens = await _lista_simulado(app)
    uid_0002 = next(re.search(r"contracts/([0-9a-f]{40})", i["links"][0]["href"]).group(1)
                    for i in itens if i["ContractNumber"] == "MOCK-EC-0002")
    cab = {"Authorization": _BASIC}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://oracle.test") as ac:
        r = await ac.get(f"/fscmRestApi/resources/11.13.18.05/contracts/{uid_0002}/child/ContractDocuments"
                         "/500000000011/enclosure/FileContents", headers=cab)
    assert r.status_code == 404


async def test_simulado_sem_falhas_nunca_da_429_nem_503(tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=False)
    async with Cliente(BASE_SIMULADO, "usuario", SENHA, transport=httpx.ASGITransport(app=app), backoff_base=0.0,
                       max_tentativas=1) as c:
        itens = (await c.listar_contratos_ec(limit=100))["items"]
        for item in itens:
            await c.listar_documentos_ec(item)
        pcd2 = next(d for d in await c.listar_documentos_ec(
            next(i for i in itens if i["ContractNumber"] == "MOCK-EC-0002")) if d["categoria"] == "principal")
        await c.baixar_arquivo(pcd2["url_download"], tmp_path / "p2.pdf", pcd2["tamanho"])
        assert c.esperas == []
    assert app.state.chamadas["download_ec"] == 1


async def test_simulado_falhas_sao_uma_vez_cada(tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=True)
    async with Cliente(BASE_SIMULADO, "usuario", SENHA, transport=httpx.ASGITransport(app=app), backoff_base=0.0,
                       max_tentativas=1) as c:
        itens = (await c.listar_contratos_ec(limit=100))["items"]
        for item in itens:
            await c.listar_documentos_ec(item)
        assert c.esperas == [1.0]
        pcd2 = next(d for d in await c.listar_documentos_ec(
            next(i for i in itens if i["ContractNumber"] == "MOCK-EC-0002")) if d["categoria"] == "principal")
        with pytest.raises(OracleErro):
            await c.baixar_arquivo(pcd2["url_download"], tmp_path / "p2.pdf", pcd2["tamanho"])
        await c.baixar_arquivo(pcd2["url_download"], tmp_path / "p2.pdf", pcd2["tamanho"])
    assert app.state.chamadas["download_ec"] == 2


async def test_simulado_pdf_0001_tem_clausulas_de_reajuste_vigencia_confidencialidade_e_lgpd():
    app = criar_app(atraso=0.0, simular_falhas=False)
    async with Cliente(BASE_SIMULADO, "usuario", SENHA, transport=httpx.ASGITransport(app=app),
                       backoff_base=0.0) as c:
        itens = (await c.listar_contratos_ec(limit=100))["items"]
        item = next(i for i in itens if i["ContractNumber"] == "MOCK-EC-0001")
        pcd = next(d for d in await c.listar_documentos_ec(item) if d["categoria"] == "principal")
        resposta = await c._enviar("GET", pcd["url_download"])
    with pymupdf.open(stream=resposta.content, filetype="pdf") as doc:
        texto = "".join(p.get_text() for p in doc).upper()
    for termo in ("REAJUSTE", "IPCA", "VIGÊNCIA", "CONFIDENCIALIDADE", "LGPD"):
        assert termo in texto, f"termo ausente no PCD fictício: {termo}"


async def test_simulado_dados_ficticios_sem_cpf_nem_cnpj():
    app = criar_app(atraso=0.0, simular_falhas=False)
    itens = await _lista_simulado(app)
    assert itens
    for item in itens:
        assert item["ContractNumber"].startswith("MOCK-EC-")
        assert "Fictíci" in item["Supplier"]
        texto = json.dumps({k: v for k, v in item.items() if k != "links"}, ensure_ascii=False)
        assert not CPF.search(texto) and not CNPJ.search(texto)


def test_cli_erro_de_validacao_mostra_so_nomes_de_campo(tmp_path, monkeypatch, capsys):
    dados = tmp_path.resolve()
    monkeypatch.setattr(dc, "DADOS_DIR", dados)
    erro = ValidationError.from_exception_data(
        "Settings", [{"type": "missing", "loc": ("ORACLE_PASSWORD",), "input": {"ORACLE_PASSWORD": "segredo-valor-x"}}])

    def settings_invalido():
        raise erro

    monkeypatch.setattr(dc, "Settings", settings_invalido)
    codigo = dc.main(["--saida", str(dados / "saida"), "--confirmo-leitura-no-oracle"])
    saida = capsys.readouterr().out
    assert codigo == 2
    assert "ORACLE_PASSWORD" in saida
    assert "segredo-valor-x" not in saida


@pytest.mark.parametrize("corpo", [
    '{"lockTerms": false, "LockTerms": true, "regenerateContractTerms": false}',
    '{"lockTerms": false, "regenerateContractTerms": false, "REGENERATECONTRACTTERMS": true}',
    '{"lockTerms": false, "lockTerms ": true, "regenerateContractTerms": false}',
])
async def test_acao_com_chave_de_outra_caixa_e_recusada(corpo):
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(AcaoRecusada):
            await c._enviar("POST", ACAO, content=corpo)
    assert chegou == []


async def test_chave_repetida_aninhada_e_recusada():
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    corpo = '{"x": {"lockTerms": true, "lockTerms": false}, "lockTerms": false, "regenerateContractTerms": false}'
    async with cliente(handler) as c:
        with pytest.raises(AcaoRecusada):
            await c._enviar("POST", ACAO, content=corpo)
    assert chegou == []


async def test_corpo_da_acao_em_bytes_invalidos_e_recusado():
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        for corpo in (b'{"lockTerms": false, "regenerateContractTerms": false, "x": "\xff"}', b"\xfe\xff{}"):
            with pytest.raises(AcaoRecusada):
                await c._enviar("POST", ACAO, content=corpo)
    assert chegou == []


async def test_href_malformado_sem_host_nem_no_traceback():
    import traceback

    def handler(req):
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada) as exc:
            await c._get_json("https://[oracle.test]/x")
    texto = str(exc.value) + "".join(traceback.format_exception_only(type(exc.value), exc.value))
    assert "oracle.test" not in texto and "Invalid" not in texto
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


async def test_redirecionamento_infinito_sem_url_no_traceback():
    import traceback

    def handler(req):
        return httpx.Response(302, headers={"Location": f"{BASE}/loop-segredo"})

    async with cliente(handler) as c:
        with pytest.raises(OracleErro) as exc:
            await c._enviar("GET", f"{BASE}/inicio")
    assert type(exc.value) is OracleErro
    texto = str(exc.value) + "".join(traceback.format_exception_only(type(exc.value), exc.value))
    assert "loop-segredo" not in texto and "oracle.test" not in texto and "fscmRestApi" not in texto
    assert exc.value.__cause__ is None


async def test_baixar_arquivo_com_enclosure_malformado_nao_cria_arquivo(tmp_path):
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, content=b"%PDF-falso")

    destino = tmp_path / "pasta" / "arq.pdf"
    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada):
            await c.baixar_arquivo("https://oracle.test/a\nb/enclosure/FileContents", destino, 10)
    assert chegou == [] and not destino.exists() and not list(tmp_path.rglob("*.part"))


async def test_chamador_conta_href_malformado_uma_vez():
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        chamador = dc.Chamador(c)
        with pytest.raises(dc.UrlRecusada):
            await chamador.get("https://oracle.test/a\nb")
        assert chamador.contagem["recusadas"] == 1
    assert chegou == []


async def test_callback_quebrado_nao_impede_recusa_de_href_malformado():
    chegou = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    def quebrado():
        raise RuntimeError("segredo-do-callback")

    async with cliente(handler) as c:
        c.ao_recusar = quebrado
        with pytest.raises(UrlRecusada):
            await c._get_json("https://oracle.test/a\nb")
    assert chegou == []


def _corpo_acao_permitido(corpo) -> bool:
    from app.oracle_client import acao_de_download_autorizada

    bruto = corpo if isinstance(corpo, bytes) else corpo.encode("utf-8", "surrogatepass")
    return acao_de_download_autorizada(httpx.Request("POST", ACAO, content=bruto))


@pytest.mark.parametrize("corpo", [
    '{"lock\\u0054erms": true, "lockTerms": false, "regenerateContractTerms": false}',
    '{"\\u004Cock\\u0054erms": true, "regenerateContractTerms": false, "lockTerms": false}',
    '{"": true, "lockTerms": false, "regenerateContractTerms": false}',
    '{"lockTerms\\u0000": true, "lockTerms": false, "regenerateContractTerms": false}',
    '{" lockTerms": true, "lockTerms": false, "regenerateContractTerms": false}',
    '{"ｌockTerms": true, "lockTerms": false, "regenerateContractTerms": false}',
    '{"lockTerms": false, "regenerateContractTerms": false, "extra": true}',
    '{"lockTerms": false, "regenerateContractTerms": false, "currentVersion": true, "x": 1}',
])
def test_chave_escapada_vazia_ou_fora_da_lista_e_recusada(corpo):
    assert _corpo_acao_permitido(corpo) is False


@pytest.mark.parametrize("corpo", [
    '{"lockTerms": 0, "regenerateContractTerms": false}',
    '{"lockTerms": "", "regenerateContractTerms": false}',
    '{"lockTerms": null, "regenerateContractTerms": false}',
    '{"lockTerms": false, "regenerateContractTerms": 0}',
    '{"lockTerms": false, "regenerateContractTerms": null}',
    '{"lockTerms": false}',
    '{}',
    '[]',
])
def test_valores_zero_vazio_null_ou_chave_faltando_sao_recusados(corpo):
    assert _corpo_acao_permitido(corpo) is False


@pytest.mark.parametrize("extra", ['1', '0', '""', 'null', '"true"', '[]', '{}', 'NaN'])
def test_current_version_nao_booleana_e_recusada(extra):
    corpo = f'{{"lockTerms": false, "regenerateContractTerms": false, "currentVersion": {extra}}}'
    assert _corpo_acao_permitido(corpo) is False


def test_corpo_valido_com_espacos_e_quebras_passa():
    assert _corpo_acao_permitido('  \n{ "lockTerms" : false ,\n "regenerateContractTerms" : false }  ') is True
    assert _corpo_acao_permitido('{"lockTerms": false, "regenerateContractTerms": false, "currentVersion": false}')


def test_bom_com_chave_true_e_recusado():
    assert _corpo_acao_permitido(b'\xef\xbb\xbf{"lockTerms": true, "regenerateContractTerms": false}') is False


async def test_post_da_acao_por_307_ou_308_do_mesmo_host_e_recusado():
    for codigo in (307, 308):
        chegou = []

        def handler(req, codigo=codigo):
            chegou.append(str(req.url))
            if len(chegou) == 1:
                return httpx.Response(codigo, headers={"Location": ACAO})
            return httpx.Response(200, json={})

        async with cliente(handler) as c:
            with pytest.raises(AcaoRecusada):
                await c._enviar("POST", ACAO, content=CORPO_OK)
        assert chegou == [ACAO], codigo


async def test_post_da_acao_por_308_para_outro_host_e_recusado():
    chegou = []

    def handler(req):
        chegou.append(str(req.url))
        if len(chegou) == 1:
            return httpx.Response(308, headers={"Location": "https://sso.outro.test/x/action/downloadContractTerms"})
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada):
            await c._enviar("POST", ACAO, content=CORPO_OK)
    assert chegou == [ACAO]


async def test_chamador_monta_corpo_que_a_regra_aceita_e_chega_ao_servidor():
    chegou = []

    def handler(req):
        chegou.append(req.content.decode())
        return httpx.Response(200, json={"ok": True})

    async with cliente(handler) as c:
        ch = dc.Chamador(c)
        for com_versao in (False, True):
            resposta = await ch.acao_download(f"{BASE}/contracts/u1/child/ContractTerms/t1?v=1", com_versao)
            assert resposta.status_code == 200
    assert len(chegou) == 2
    assert '"currentVersion": true' in chegou[1] and "currentVersion" not in chegou[0]


async def test_chamador_com_acao_no_simulado_passa_a_guarda():
    app = criar_app(atraso=0.0, simular_falhas=False)
    async with Cliente(BASE_SIMULADO, "usuario", SENHA, transport=httpx.ASGITransport(app=app),
                       backoff_base=0.0) as c:
        ch = dc.Chamador(c)
        with pytest.raises(OracleErro) as exc:
            await ch.acao_download(f"{BASE_SIMULADO}/contracts/x/child/ContractTerms/1", True)
    assert not isinstance(exc.value, AcaoRecusada)
    assert exc.value.status_code == 404
