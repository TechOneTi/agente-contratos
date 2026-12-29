import base64
from decimal import Decimal

import httpx
import pytest

from app.oracle_client import (
    OracleAuthErro,
    OracleClient,
    OracleErro,
    link_file_contents,
    montar_q,
    normalizar_contrato,
)

pytestmark = pytest.mark.anyio

BASE = "https://oracle.test/fscmRestApi/resources/11.13.18.05"
SENHA = "S3gr3d0!x"

PAGINA_CONTRATOS = """{
  "items": [
    {"AgreementHeaderId": 300000123, "AgreementNumber": "AG-1", "ProcurementBU": "BU X",
     "Supplier": "Fornecedor X", "SupplierSite": "12345678000199", "Status": "Open",
     "StatusCode": "OPEN", "StartDate": "2025-01-01", "EndDate": "2026-01-01",
     "AgreementAmount": 120000.50, "CurrencyCode": "BRL", "ReleasedAmount": 0.1,
     "Description": "Teste", "RevisionNumber": 2, "Buyer": "Comprador",
     "HasAttachmentsFlag": "true", "LastUpdateDate": "2025-05-01T10:00:00+00:00"},
    {"AgreementHeaderId": 300000124, "AgreementNumber": "AG-2", "HasAttachmentsFlag": "false",
     "AgreementAmount": null}
  ],
  "totalResults": 7900, "count": 2, "hasMore": true, "limit": 2, "offset": 0
}"""

ANEXOS = {
    "items": [
        {
            "AttachedDocumentId": 1001, "FileName": "contrato.pdf", "DatatypeCode": "FILE",
            "UploadedFileContentType": "application/pdf", "UploadedFileLength": 10,
            "CategoryName": "Contrato", "CreationDate": "2025-01-01T00:00:00+00:00",
            "LastUpdateDate": "2025-01-01T00:00:00+00:00",
            "links": [
                {"rel": "self", "href": BASE + "/x/1001", "name": "attachments", "kind": "item"},
                {"rel": "enclosure", "href": BASE + "/x/1001/enclosure/FileContents",
                 "name": "FileContents", "kind": "other"},
            ],
        },
        {
            "AttachedDocumentId": 1002, "FileName": None, "DatatypeCode": "WEB_PAGE",
            "links": [{"rel": "self", "href": BASE + "/x/1002", "name": "attachments", "kind": "item"}],
        },
    ],
    "count": 2, "hasMore": False, "limit": 25, "offset": 0,
}


class ClienteSemEspera(OracleClient):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.esperas: list[float] = []

    async def _esperar(self, segundos: float) -> None:
        self.esperas.append(segundos)


def cliente(handler, **kw) -> ClienteSemEspera:
    return ClienteSemEspera(BASE, "usuario", SENHA, transport=httpx.MockTransport(handler), **kw)


async def test_listar_contratos_envia_parametros_e_basic_auth():
    pedidos = []

    def handler(req: httpx.Request):
        pedidos.append(req)
        return httpx.Response(200, text=PAGINA_CONTRATOS, headers={"Content-Type": "application/json"})

    async with cliente(handler) as c:
        pagina = await c.listar_contratos(offset=0, limit=2)

    req = pedidos[0]
    assert req.url.path.endswith("/purchaseAgreements")
    p = req.url.params
    assert p["limit"] == "2" and p["offset"] == "0"
    assert p["onlyData"] == "true" and p["totalResults"] == "true"
    assert p["orderBy"] == "AgreementHeaderId:asc"
    assert "HasAttachmentsFlag" in p["fields"]
    assert req.headers["authorization"] == "Basic " + base64.b64encode(f"usuario:{SENHA}".encode()).decode()
    assert pagina["hasMore"] is True and pagina["totalResults"] == 7900


async def test_normalizar_contrato_flag_string_e_dinheiro_decimal():
    async with cliente(lambda r: httpx.Response(200, text=PAGINA_CONTRATOS)) as c:
        pagina = await c.listar_contratos()
    a, b = (normalizar_contrato(i) for i in pagina["items"])
    assert a["has_attachments"] is True
    assert b["has_attachments"] is False
    assert a["amount"] == Decimal("120000.50")
    assert a["released_amount"] == Decimal("0.1")
    assert b["amount"] is None
    assert a["supplier_cnpj"] == "12345678000199"
    assert a["revision_number"] == 2


async def test_filtros_viram_parametro_q():
    pedidos = []

    def handler(req):
        pedidos.append(req)
        return httpx.Response(200, json={"items": [], "hasMore": False})

    async with cliente(handler) as c:
        await c.listar_contratos(filtros={"ProcurementBU": "BU D'Oeste", "StatusCode": None})
    assert pedidos[0].url.params["q"] == "ProcurementBU='BU D''Oeste'"
    assert montar_q({}) is None


async def test_listar_anexos_sem_onlydata_e_link_enclosure():
    pedidos = []

    def handler(req):
        pedidos.append(req)
        return httpx.Response(200, json=ANEXOS)

    async with cliente(handler) as c:
        anexos = await c.listar_anexos(300000123)

    assert "onlyData" not in pedidos[0].url.params
    assert pedidos[0].url.path.endswith("/purchaseAgreements/300000123/child/attachments")
    arquivo, web = anexos
    assert arquivo["file_contents_url"] == BASE + "/x/1001/enclosure/FileContents"
    assert arquivo["file_length"] == 10 and arquivo["agreement_header_id"] == 300000123
    assert web["datatype_code"] == "WEB_PAGE" and web["file_contents_url"] is None


async def test_listar_anexos_pagina_quando_hasmore():
    def handler(req):
        offset = int(req.url.params.get("offset", 0))
        item = dict(ANEXOS["items"][0], AttachedDocumentId=2000 + offset)
        return httpx.Response(200, json={"items": [item], "hasMore": offset == 0})

    async with cliente(handler) as c:
        anexos = await c.listar_anexos(1)
    assert [a["attached_document_id"] for a in anexos] == [2000, 2001]


def test_link_file_contents_exige_rel_e_name():
    assert link_file_contents({"links": [{"rel": "enclosure", "name": "Outro", "href": "x"}]}) is None
    assert link_file_contents({}) is None


async def test_baixar_arquivo_binario(tmp_path):
    conteudo = b"%PDF-1.4\x00\x01\x02binario"

    def handler(req):
        assert req.headers["accept"] == "application/octet-stream"
        return httpx.Response(200, content=conteudo, headers={"Content-Type": "application/octet-stream"})

    destino = tmp_path / "123" / "1001_contrato.pdf"
    async with cliente(handler) as c:
        tamanho = await c.baixar_arquivo(BASE + "/arq", destino, len(conteudo))
    assert tamanho == len(conteudo)
    assert destino.read_bytes() == conteudo
    assert not destino.with_name(destino.name + ".part").exists()


async def test_baixar_arquivo_tamanho_divergente_nao_deixa_arquivo(tmp_path):
    destino = tmp_path / "a.pdf"
    async with cliente(lambda r: httpx.Response(200, content=b"12345")) as c:
        with pytest.raises(OracleErro, match="Tamanho"):
            await c.baixar_arquivo(BASE + "/arq", destino, 999)
    assert list(tmp_path.iterdir()) == []


async def test_429_respeita_retry_after_e_repete():
    respostas = iter([
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json={"items": [], "hasMore": False, "totalResults": 0}),
    ])
    async with cliente(lambda r: next(respostas)) as c:
        pagina = await c.listar_contratos()
        assert c.esperas == [7.0]
    assert pagina["totalResults"] == 0


async def test_5xx_com_retry_e_backoff_exponencial():
    chamadas = []

    def handler(req):
        chamadas.append(1)
        if len(chamadas) < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"items": [], "hasMore": False})

    async with cliente(handler, backoff_base=1.0) as c:
        await c.listar_contratos()
        assert c.esperas == [1.0, 2.0]
    assert len(chamadas) == 3


async def test_5xx_desiste_apos_3_tentativas():
    chamadas = []

    def handler(req):
        chamadas.append(1)
        return httpx.Response(500)

    async with cliente(handler) as c:
        with pytest.raises(OracleErro, match="HTTP 500"):
            await c.listar_contratos()
    assert len(chamadas) == 3


async def test_timeout_tem_retry():
    chamadas = []

    def handler(req):
        chamadas.append(1)
        if len(chamadas) == 1:
            raise httpx.ReadTimeout("demorou", request=req)
        return httpx.Response(200, json={"items": [], "hasMore": False})

    async with cliente(handler) as c:
        await c.listar_contratos()
    assert len(chamadas) == 2


async def test_download_com_5xx_tem_retry(tmp_path):
    respostas = iter([httpx.Response(502), httpx.Response(200, content=b"abc")])
    async with cliente(lambda r: next(respostas)) as c:
        assert await c.baixar_arquivo(BASE + "/arq", tmp_path / "x.pdf", 3) == 3


async def test_401_nao_repete_e_mensagem_sem_senha():
    chamadas = []

    def handler(req):
        chamadas.append(1)
        return httpx.Response(401)

    async with cliente(handler) as c:
        with pytest.raises(OracleAuthErro) as erro:
            await c.testar_conexao()
    assert len(chamadas) == 1
    assert SENHA not in str(erro.value)


async def test_testar_conexao_usa_limit_1():
    pedidos = []

    def handler(req):
        pedidos.append(req)
        return httpx.Response(200, text=PAGINA_CONTRATOS)

    async with cliente(handler) as c:
        r = await c.testar_conexao()
    assert pedidos[0].url.params["limit"] == "1"
    assert r == {"total_contratos": 7900}
