import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pymupdf
import pytest

from app import descobrir_contratos as dc
from app.oracle_client import (
    CAMPOS_CONTRATO_EC,
    MENSAGEM_URL_RECUSADA,
    AcaoRecusada,
    OracleClient,
    OracleErro,
    UrlRecusada,
    link_por_rel,
    montar_q_ec,
    normalizar_contrato_ec,
    normalizar_relacionado_ec,
    versoes_atuais,
)
from mock_oracle.app import criar_app

pytestmark = pytest.mark.anyio

BASE = "https://oracle.test/fscmRestApi/resources/11.13.18.05"
BASE_SIMULADO = "http://oracle.test/fscmRestApi/resources/11.13.18.05"
SENHA = "credencial-ficticia"
ACAO_EC = f"{BASE}/contracts/u1/child/ContractTerms/t1/action/downloadContractTerms"
AMOSTRAS = Path(__file__).resolve().parents[1] / "mock_oracle" / "amostras" / "contracts"
UID = re.compile(r"contracts/([0-9a-f]{40})")


class ClienteSemEspera(OracleClient):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.esperas: list[float] = []

    async def _esperar(self, segundos: float) -> None:
        self.esperas.append(segundos)


def cliente(handler) -> ClienteSemEspera:
    return ClienteSemEspera(BASE, "usuario", SENHA, transport=httpx.MockTransport(handler), backoff_base=0.0)


def cliente_asgi(app) -> ClienteSemEspera:
    return ClienteSemEspera(BASE_SIMULADO, "usuario", SENHA, transport=httpx.ASGITransport(app=app),
                            backoff_base=0.0)


def link(rel: str, href: str, name: str | None = None, kind: str = "item") -> dict:
    dados = {"rel": rel, "href": href, "kind": kind}
    if name:
        dados["name"] = name
    return dados


def pagina(itens: list[dict]) -> dict:
    return {"items": itens, "count": len(itens), "hasMore": False, "limit": 100, "offset": 0}


def texto_pdf(dados: bytes) -> str:
    with pymupdf.open(stream=dados, filetype="pdf") as doc:
        return "".join(pagina_pdf.get_text() for pagina_pdf in doc)


async def baixar(c: OracleClient, documento: dict, destino: Path) -> bytes:
    await c.baixar_arquivo(documento["url_download"], destino, documento["tamanho"])
    return destino.read_bytes()


def achar_item(itens: list[dict], numero: str, versao: int) -> dict:
    return next(i for i in itens if i["ContractNumber"] == numero and i["MajorVersion"] == versao)


class GravadorDeRequisicoes(httpx.AsyncBaseTransport):
    def __init__(self, app):
        self._interno = httpx.ASGITransport(app=app)
        self.pedidos: list[str] = []
        self.montadas: list[str] = []
        self._conhecidos: set[str] = set()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.pedidos.append(url)
        for uid in UID.findall(url):
            if uid not in self._conhecidos:
                self.montadas.append(url)
        resposta = await self._interno.handle_async_request(request)
        corpo = await resposta.aread()
        self._conhecidos.update(UID.findall(corpo.decode("utf-8", "replace")))
        return resposta


async def test_listar_contratos_ec_parametros_e_paginacao():
    pedidos = []
    resposta = {"items": [{"ContractNumber": "MOCK-EC-0001", "links": [link("self", f"{BASE}/contracts/u1",
                                                                           "contracts")]}],
                "count": 1, "hasMore": True, "limit": 2, "offset": 2, "totalResults": 6}

    def handler(req):
        pedidos.append(req)
        return httpx.Response(200, json=resposta)

    async with cliente(handler) as c:
        volta = await c.listar_contratos_ec(offset=2, limit=2, filtros={"ContractNumber": "MOCK-EC-0001"},
                                            atualizado_desde="2025-06-01")

    req = pedidos[0]
    p = req.url.params
    assert req.url.path.endswith("/contracts")
    assert p["limit"] == "2" and p["offset"] == "2" and p["totalResults"] == "true"
    assert p["fields"] == ",".join(CAMPOS_CONTRATO_EC)
    assert "onlyData" not in p
    assert p["q"] == "ContractNumber='MOCK-EC-0001';LastUpdateDate>'2025-06-01'"
    assert volta == resposta


def test_montar_q_ec():
    assert montar_q_ec({"ContractNumber": "A", "BuyOrSell": "B"}) == "ContractNumber='A';BuyOrSell='B'"
    assert montar_q_ec({"ContractNumber": "D'O"}) == "ContractNumber='D''O'"
    assert montar_q_ec(None, "2025-01-01") == "LastUpdateDate>'2025-01-01'"
    assert montar_q_ec({"ContractNumber": "A"}, "2025-01-01") == "ContractNumber='A';LastUpdateDate>'2025-01-01'"
    assert montar_q_ec({}) is None
    assert montar_q_ec({"ContractNumber": None, "BuyOrSell": ""}) is None
    assert montar_q_ec(None, None) is None


def test_normalizar_contrato_ec():
    item = {
        "ContractId": 100200, "Id": 300000012345, "MajorVersion": 3, "ContractNumber": "MOCK-EC-0001",
        "BuyOrSell": "B", "StsCode": "ACTIVE", "Status": "Ativo (fictício)", "ContractTypeName": "Compra fictícia",
        "OrgName": "BU Fictícia Sul", "Supplier": "Fornecedor Fictício Alfa Ltda", "SupplierId": 900001,
        "PartyName": "Fornecedor Fictício Alfa Ltda", "StartDate": "2025-01-01", "EndDate": "2026-12-10",
        "AgreedAmount": "120000.50", "EstimatedAmount": 150000, "CurrencyCode": "BRL",
        "PCDFileName": "MOCK-EC-0001.pdf", "DocumentType": "ECM_BUY", "LastUpdateDate": "2025-06-01T10:00:00+00:00",
        "links": [link("self", f"{BASE}/contracts/abc", "contracts")],
    }
    n = normalizar_contrato_ec(item)
    assert isinstance(n["contract_id"], int) and n["contract_id"] == 100200
    assert isinstance(n["id"], int) and n["id"] == 300000012345
    assert n["versao"] == 3 and n["fornecedor_id"] == 900001
    assert isinstance(n["valor_acordado"], Decimal) and n["valor_acordado"] == Decimal("120000.50")
    assert n["valor_estimado"] == Decimal("150000")
    assert n["numero"] == "MOCK-EC-0001" and n["intencao"] == "B" and n["status_code"] == "ACTIVE"
    assert n["pcd_nome"] == "MOCK-EC-0001.pdf" and n["moeda"] == "BRL" and n["tipo_documento"] == "ECM_BUY"
    assert n["href_item"] == f"{BASE}/contracts/abc"

    vazio = normalizar_contrato_ec({"ContractNumber": "MOCK-EC-9999"})
    assert vazio["numero"] == "MOCK-EC-9999"
    assert vazio["fim"] is None and vazio["valor_acordado"] is None and vazio["contract_id"] is None
    assert vazio["href_item"] is None


def test_versoes_atuais():
    itens = [
        {"ContractNumber": "A", "MajorVersion": 1, "n": 1},
        {"ContractNumber": "B", "MajorVersion": 2, "n": 2},
        {"ContractNumber": "A", "MajorVersion": 3, "n": 3},
        {"ContractNumber": "C", "MajorVersion": 1, "n": 4},
        {"ContractNumber": "B", "MajorVersion": 2, "n": 5},
        {"MajorVersion": 9, "n": 6},
        {"ContractNumber": "", "MajorVersion": 9, "n": 7},
    ]
    atuais = versoes_atuais(itens)
    assert [i["n"] for i in atuais] == [3, 5, 4]


def _doc(doc_id: int, categoria: str = "OKC_DOCUMENTS_PCD", datatype: str = "FILE", nome: str = "arq.pdf") -> dict:
    dados = {"AttachedDocumentId": doc_id, "FileName": nome, "DatatypeCode": datatype,
             "CategoryName": categoria, "UploadedFileContentType": "application/pdf", "UploadedFileLength": 4,
             "links": []}
    if datatype == "FILE":
        dados["links"] = [link("enclosure", f"{BASE}/contracts/u1/child/ContractDocuments/{doc_id}/enclosure/"
                                            "FileContents", "FileContents", "other")]
    return dados


async def test_listar_documentos_ec_categorias_e_links():
    chamados: list[str] = []
    dados_por_filho = {
        "ContractDocuments": [
            _doc(1, "OKC_DOCUMENTS_PCD", nome="pcd.pdf"),
            _doc(2, "MOCK_OUTRO_DOCUMENTO", nome="outro.pdf"),
        ],
        "SupportingDocuments": [
            _doc(3, "OKC_DOCUMENTS_SUPPORTING_DOC", nome="suporte.pdf"),
            _doc(4, "OKC_DOCUMENTS_SUPPORTING_DOC", datatype="WEB_PAGE", nome=None),
        ],
        "UploadedRevisions": [_doc(5, "OKC_DOCUMENTS_REVISION", nome="revisao.pdf")],
        "ExternalSharedDocuments": [_doc(6, "OKC_DOCUMENTS_SHARED", nome="compartilhado.pdf")],
        "ContractTerms": [{"AttachedDocumentId": 9, "AttachedDocumentFileName": "termos.pdf", "links": [
            link("enclosure", f"{BASE}/contracts/u1/child/ContractTerms/9/enclosure/AttachedDocFile",
                 "AttachedDocFile", "other")]}],
    }

    def handler(req):
        nome = req.url.path.rsplit("/", 1)[-1]
        chamados.append(nome)
        return httpx.Response(200, json=pagina(dados_por_filho.get(nome, [])))

    item = {"ContractNumber": "MOCK-EC-0001", "links": [link("self", f"{BASE}/contracts/u1", "contracts")] + [
        link("child", f"{BASE}/contracts/u1/child/{n}", n, "collection") for n in dados_por_filho]}

    async with cliente(handler) as c:
        docs = await c.listar_documentos_ec(item)

    assert [(d["filho"], d["categoria"]) for d in docs] == [
        ("ContractDocuments", "principal"), ("ContractDocuments", "contrato"),
        ("SupportingDocuments", "suporte"), ("SupportingDocuments", "suporte"),
        ("UploadedRevisions", "revisao"), ("ExternalSharedDocuments", "compartilhado"),
        ("ContractTerms", "principal"),
    ]
    pcd = docs[0]
    assert pcd["url_download"] == f"{BASE}/contracts/u1/child/ContractDocuments/1/enclosure/FileContents"
    assert pcd["categoria_oracle"] == "OKC_DOCUMENTS_PCD" and pcd["tamanho"] == 4 and pcd["nome"] == "pcd.pdf"
    web = docs[3]
    assert web["datatype_code"] == "WEB_PAGE" and web["url_download"] is None
    termos = docs[6]
    assert termos["nome"] == "termos.pdf"
    assert termos["url_download"] == f"{BASE}/contracts/u1/child/ContractTerms/9/enclosure/AttachedDocFile"
    assert "InternalSharedDocuments" not in chamados
    assert "UploadedRevisions" in chamados


async def test_listar_documentos_ec_pagina_o_filho():
    offsets: list[int] = []
    paginas = {0: ([_doc(1), _doc(2)], True), 2: ([_doc(3)], True), 3: ([], True)}

    def handler(req):
        if not req.url.path.endswith("/child/ContractDocuments"):
            return httpx.Response(200, json=pagina([]))
        offset = int(req.url.params["offset"])
        offsets.append(offset)
        itens, mais = paginas[offset]
        return httpx.Response(200, json={"items": itens, "hasMore": mais, "count": len(itens)})

    item = {"links": [link("child", f"{BASE}/contracts/u1/child/ContractDocuments", "ContractDocuments",
                           "collection")]}
    async with cliente(handler) as c:
        docs = await c.listar_documentos_ec(item)

    assert [d["attached_document_id"] for d in docs] == [1, 2, 3]
    assert offsets == [0, 2, 3]


async def test_listar_relacionados_ec():
    pedidos: list[str] = []
    relacionado = {"JtotObject1Code": "MOCK_ACORDO", "RelatedObjPuid": "300000000001",
                   "RelationshipCode": "MOCK_RELACIONADO", "links": [link("self", f"{BASE}/x/1", "RelatedDocument")]}

    def handler(req):
        pedidos.append(req.url.path)
        return httpx.Response(200, json=pagina([relacionado]))

    item_com_link = {"links": [link("child", f"{BASE}/contracts/u5/child/RelatedDocument", "RelatedDocument",
                                    "collection")]}
    async with cliente(handler) as c:
        rels = await c.listar_relacionados_ec(item_com_link)
        sem_link = await c.listar_relacionados_ec({"links": []})

    assert rels == [{"tipo_objeto": "MOCK_ACORDO", "id_objeto": "300000000001", "relacao": "MOCK_RELACIONADO",
                     "campos": sorted(["JtotObject1Code", "RelatedObjPuid", "RelationshipCode"])}]
    assert normalizar_relacionado_ec(relacionado)["id_objeto"] == "300000000001"
    assert sem_link == [] and len(pedidos) == 1


async def test_simulado_cenarios_ec(tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=False)
    async with cliente_asgi(app) as c:
        itens = (await c.listar_contratos_ec(limit=100))["items"]
        assert len(itens) == 8
        assert len(versoes_atuais(itens)) == 7

        docs: dict[tuple[str, int], list[dict]] = {}
        brutos: dict[tuple[str, int], dict] = {}
        for item in itens:
            n = normalizar_contrato_ec(item)
            chave = (n["numero"], n["versao"])
            brutos[chave] = item
            docs[chave] = await c.listar_documentos_ec(item)

        cats = {k: [(d["filho"], d["categoria"]) for d in v] for k, v in docs.items()}
        assert cats[("MOCK-EC-0001", 1)] == [("ContractDocuments", "principal"), ("ContractDocuments", "contrato"),
                                             ("SupportingDocuments", "suporte")]
        assert cats[("MOCK-EC-0002", 1)] == [("ContractDocuments", "principal")]
        assert cats[("MOCK-EC-0003", 1)] == [("SupportingDocuments", "suporte")]
        assert cats[("MOCK-EC-0004", 1)] == [("ContractDocuments", "principal")]
        assert cats[("MOCK-EC-0004", 2)] == [("ContractDocuments", "principal")]
        assert cats[("MOCK-EC-0005", 1)] == [("ContractDocuments", "principal")]

        def pcd(chave):
            return next(d for d in docs[chave] if d["categoria"] == "principal")

        dados = await baixar(c, pcd(("MOCK-EC-0001", 1)), tmp_path / "pcd1.pdf")
        assert dados.startswith(b"%PDF-")
        assert "REAJUSTE" in texto_pdf(dados)

        escaneado = await baixar(c, pcd(("MOCK-EC-0002", 1)), tmp_path / "pcd2.pdf")
        assert escaneado.startswith(b"%PDF-") and texto_pdf(escaneado).strip() == ""

        assert not any(d["categoria"] == "principal" for d in docs[("MOCK-EC-0003", 1)])

        v1 = pcd(("MOCK-EC-0004", 1))
        v2 = pcd(("MOCK-EC-0004", 2))
        assert v1["attached_document_id"] != v2["attached_document_id"] and v1["nome"] != v2["nome"]
        bytes_v1 = await baixar(c, v1, tmp_path / "v1.pdf")
        bytes_v2 = await baixar(c, v2, tmp_path / "v2.pdf")
        assert hashlib.sha256(bytes_v1).digest() != hashlib.sha256(bytes_v2).digest()

        rels = await c.listar_relacionados_ec(brutos[("MOCK-EC-0005", 1)])
        assert [r["id_objeto"] for r in rels] == ["300000000001"]
        assert rels[0]["tipo_objeto"] == "MOCK_ACORDO" and rels[0]["relacao"] == "MOCK_RELACIONADO"


async def test_simulado_falhas_429_e_503_ec(tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=True)
    async with cliente_asgi(app) as c:
        itens = (await c.listar_contratos_ec(limit=100))["items"]
        assert app.state.chamadas["listar_contratos_ec"] == 1

        docs1 = await c.listar_documentos_ec(achar_item(itens, "MOCK-EC-0001", 1))
        assert [d["categoria"] for d in docs1] == ["principal", "contrato", "suporte"]
        assert app.state.chamadas["filho_ContractDocuments"] == 2
        assert c.esperas == [1.0]

        pcd2 = next(d for d in await c.listar_documentos_ec(achar_item(itens, "MOCK-EC-0002", 1))
                    if d["categoria"] == "principal")
        dados = await baixar(c, pcd2, tmp_path / "pcd2.pdf")
        assert dados.startswith(b"%PDF-")
        assert app.state.chamadas["download_ec"] == 2
        assert len(c.esperas) == 2


async def test_nenhum_contractsUniqID_montado_ec(tmp_path):
    app = criar_app(atraso=0.0, simular_falhas=False)
    gravador = GravadorDeRequisicoes(app)
    async with ClienteSemEspera(BASE_SIMULADO, "usuario", SENHA, transport=gravador, backoff_base=0.0) as c:
        itens = (await c.listar_contratos_ec(limit=100))["items"]
        for item in itens:
            await c.listar_documentos_ec(item)
            await c.listar_relacionados_ec(item)
        pcd = next(d for d in await c.listar_documentos_ec(achar_item(itens, "MOCK-EC-0001", 1))
                   if d["categoria"] == "principal")
        await baixar(c, pcd, tmp_path / "pcd.pdf")

    assert gravador.montadas == []
    sem_uid = [u for u in gravador.pedidos if not UID.search(u)]
    assert sem_uid and all(urlsplit(u).path.endswith("/contracts") for u in sem_uid)


async def test_link_de_outro_host_e_recusado_ec():
    pedidos: list[str] = []

    def handler(req):
        pedidos.append(str(req.url))
        return httpx.Response(200, json=pagina([]))

    item = {"ContractNumber": "MOCK-EC-0001", "links": [link(
        "child", "https://sso.outro.test/contracts/u1/child/ContractDocuments", "ContractDocuments", "collection")]}
    async with cliente(handler) as c:
        with pytest.raises(UrlRecusada) as exc:
            await c.listar_documentos_ec(item)

    assert pedidos == []
    assert str(exc.value) == MENSAGEM_URL_RECUSADA
    assert "outro.test" not in repr(exc.value)


async def test_guarda_de_saida_do_cliente():
    chegou: list[tuple[str, str]] = []

    def anotar(req):
        chegou.append((req.method, str(req.url)))

    def pelo_outro_host(req):
        anotar(req)
        return httpx.Response(302, headers={"Location": "https://sso.outro.test/login"})

    async with cliente(pelo_outro_host) as c:
        with pytest.raises(UrlRecusada):
            await c._enviar("GET", f"{BASE}/contracts")
        assert c.contagem_guarda == {"recusadas": 1, "redirecionamentos": 1}
    assert chegou == [("GET", f"{BASE}/contracts")]

    def mesmo_servidor(req):
        anotar(req)
        if req.url.path.endswith("/contracts/u1"):
            return httpx.Response(302, headers={"Location": f"{BASE}/contracts"})
        return httpx.Response(200, json=pagina([]))

    async with cliente(mesmo_servidor) as c:
        resposta = await c._enviar("GET", f"{BASE}/contracts/u1")
        assert resposta.status_code == 200
        assert c.contagem_guarda == {"recusadas": 0, "redirecionamentos": 1}

    chegou.clear()

    def aceitar(req):
        anotar(req)
        return httpx.Response(200, json={})

    acao = f"{BASE}/contracts/u1/child/ContractTerms/t1/action/downloadContractTerms"
    async with cliente(aceitar) as c:
        recusas: list[int] = []
        c.ao_recusar = lambda: recusas.append(1)
        for metodo, url in [("DELETE", f"{BASE}/contracts"), ("PATCH", f"{BASE}/contracts/u1"),
                            ("PUT", f"{BASE}/contracts/u1"), ("POST", f"{BASE}/contracts/u1")]:
            with pytest.raises(AcaoRecusada):
                await c._enviar(metodo, url, content="{}")
        with pytest.raises(AcaoRecusada):
            await c._enviar("POST", acao, content=json.dumps({"lockTerms": True,
                                                              "regenerateContractTerms": False}))
        assert len(recusas) == 5

        resposta = await c._enviar("POST", acao, content=json.dumps({"lockTerms": False,
                                                                     "regenerateContractTerms": False}))
        assert resposta.status_code == 200
        assert len(c._client.event_hooks["request"]) == 1
        assert len(c._client.event_hooks["response"]) == 1

    assert [m for m, _ in chegou] == ["POST"]
    assert chegou[0][1] == acao


@pytest.mark.parametrize("corpo", [
    {"lockTerms": False, "regenerateContractTerms": False, "mergeAltChunk": True},
    {"lockTerms": False, "regenerateContractTerms": False, "currentVersion": "true"},
    {"lockTerms": False, "regenerateContractTerms": False, "currentVersion": 1},
    {"regenerateContractTerms": False},
])
async def test_acao_com_chave_desconhecida_ou_versao_nao_booleana_e_recusada(corpo):
    chegou: list[str] = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        with pytest.raises(AcaoRecusada):
            await c._enviar("POST", ACAO_EC, content=json.dumps(corpo))
    assert chegou == []


async def test_acao_com_current_version_booleana_passa():
    chegou: list[str] = []

    def handler(req):
        chegou.append(req.method)
        return httpx.Response(200, json={})

    async with cliente(handler) as c:
        resposta = await c._enviar("POST", ACAO_EC, content=json.dumps(
            {"lockTerms": False, "regenerateContractTerms": False, "currentVersion": True}))
    assert resposta.status_code == 200 and chegou == ["POST"]


async def test_redirecionamento_infinito_vira_oracle_erro_sem_url():
    chegou: list[str] = []

    def loop(req):
        chegou.append(str(req.url))
        return httpx.Response(302, headers={"Location": f"{BASE}/contracts/loop"})

    async with cliente(loop) as c:
        with pytest.raises(OracleErro) as exc:
            await c._get_json(f"{BASE}/contracts/loop")

    assert type(exc.value) is OracleErro
    assert str(exc.value) == "Oracle redirecionou demais: requisição interrompida."
    assert "loop" not in str(exc.value)
    assert len(chegou) > 1


async def test_simulado_usa_nomes_de_campo_reais():
    esq_item = json.loads((AMOSTRAS / "contracts-item.json").read_text(encoding="utf-8"))
    esq_docs = {
        "ContractDocuments": json.loads((AMOSTRAS / "contracts-filho-ContractDocuments.json")
                                        .read_text(encoding="utf-8"))["items"][0],
        "SupportingDocuments": json.loads((AMOSTRAS / "contracts-filho-SupportingDocuments.json")
                                          .read_text(encoding="utf-8"))["items"][0],
    }
    app = criar_app(atraso=0.0, simular_falhas=False)
    vistos = 0
    async with cliente_asgi(app) as c:
        itens = (await c.listar_contratos_ec(limit=100))["items"]
        for item in itens:
            assert set(item) - {"links"} <= set(esq_item) - {"links"}
            for filho, esq in esq_docs.items():
                href = link_por_rel(item, "child", filho)
                if not href:
                    continue
                for doc in await c._colecao_ec(href):
                    vistos += 1
                    assert set(doc) - {"links"} <= set(esq) - {"links"}
    assert vistos == 21


def test_cli_descoberta_erro_de_configuracao_qualquer_sai_2(tmp_path, monkeypatch, capsys):
    dados = tmp_path.resolve()
    monkeypatch.setattr(dc, "DADOS_DIR", dados)

    def settings_que_falha():
        raise ValueError("segredo-x")

    monkeypatch.setattr(dc, "Settings", settings_que_falha)

    codigo = dc.main(["--saida", str(dados / "saida"), "--confirmo-leitura-no-oracle"])
    saida = capsys.readouterr().out

    assert codigo == 2
    assert "Configuração não lida: ValueError" in saida
    assert "segredo-x" not in saida
