import base64
import json
import re
import secrets
import sqlite3
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import descobrir_contratos as dc
from app.config import BACKEND_DIR
from app.descobrir_contratos import (
    NOME_ACAO,
    Opcoes,
    codigo_de_saida,
    conferir_esqueleto,
    cruzar_com_acordos,
    esqueleto,
    executar,
    extensao,
    hashes_do_banco,
    ler_acordos_do_piloto,
    linhas_terminal,
    modelo_href,
    procurar_vazamentos,
)
from app.oracle_client import OracleClient

BASE = "https://oracle.test/fscmRestApi/resources/11.13.18.05"
BASE_PATH = "/fscmRestApi/resources/11.13.18.05"
HOST = "oracle.test"
ACORDO_720112 = 300000012345001
ACORDO_OUTRO = 300000012345002
ACORDOS = {ACORDO_720112: "720112", ACORDO_OUTRO: "730555"}
PDF_FICTICIO = b"%PDF-1.7 ficticio"
PDF_ANTERIOR = b"%PDF-1.4 versao anterior ficticia"
CLAUSULA = "Cláusula 7.2: as partes não divulgarão informações sensíveis do contrato."
CAMPOS_ITEM = ["ContractId", "Id", "MajorVersion", "ContractNumber", "BuyOrSell", "StsCode", "ContractTypeName",
               "OrgName", "PCDFileName", "LastUpdateDate", "Supplier", "Description"]
FILHOS_LINKADOS = ["ContractDocuments", "SupportingDocuments", "ContractTerms", "RelatedDocument", "ContractParty",
                   "ContractLine", "Attachments"]
DADOS_CONTRATO = {
    ("9902", 4): {"Id": 300000012345678, "ContractId": 300000012340004, "PCDFileName": "9902-4.pdf",
                  "BuyOrSell": "COMPRA", "StsCode": "ATIVO"},
    ("9902", 5): {"Id": 300000012345678, "ContractId": 300000012340005, "PCDFileName": "9902-5.pdf",
                  "BuyOrSell": "COMPRA", "StsCode": "ATIVO"},
    ("9562", 1): {"Id": 300000012345562, "ContractId": 300000012345601, "PCDFileName": "9562-1.pdf",
                  "BuyOrSell": "COMPRA", "StsCode": "ATIVO"},
    ("9100", 1): {"Id": 300000012345100, "ContractId": 300000012345101, "PCDFileName": None,
                  "BuyOrSell": "VENDA", "StsCode": "ENCERRADO"},
}
COLECAO_BASE = [("9902", 5), ("9562", 1), ("9100", 1)]


class OracleSimulado:
    def __init__(self, *, sem_enclosure=False, describe_com_travas=True, acordo_sem_cd=False, total=3,
                 lista_vazia=False, falha_total=None, link_externo=False, pcd_v5=None, contato_email=None):
        self.pcd_v5 = pcd_v5
        self.contato_email = contato_email
        self.sem_enclosure = sem_enclosure
        self.describe_com_travas = describe_com_travas
        self.acordo_sem_cd = acordo_sem_cd
        self.total = total
        self.lista_vazia = lista_vazia
        self.falha_total = falha_total
        self.link_externo = link_externo
        self.requisicoes: list[tuple[str, str, str, frozenset]] = []
        self.hrefs_emitidos: set[str] = set()
        self.tokens: list[str] = []
        self._uids: dict = {}
        self._tuids: dict = {}
        self._entidades: dict = {}
        for numero, versao in DADOS_CONTRATO:
            self._uid(numero, versao)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._responder)

    def _uid(self, numero: str, versao: int) -> str:
        if (numero, versao) not in self._uids:
            token = secrets.token_hex(20)
            self._uids[(numero, versao)] = token
            self.tokens.append(token)
            self._entidades[token] = ("contrato", numero, versao)
        return self._uids[(numero, versao)]

    def _tuid(self, numero: str, versao: int, nome: str, idx: int) -> str:
        chave = (numero, versao, nome, idx)
        if chave not in self._tuids:
            token = secrets.token_hex(20)
            self._tuids[chave] = token
            self.tokens.append(token)
            self._entidades[token] = ("filho", numero, versao, nome, idx)
        return self._tuids[chave]

    def _registrar_hrefs(self, no) -> None:
        if isinstance(no, dict):
            for chave, valor in no.items():
                if chave == "href" and isinstance(valor, str):
                    self.hrefs_emitidos.add(valor)
                else:
                    self._registrar_hrefs(valor)
        elif isinstance(no, list):
            for valor in no:
                self._registrar_hrefs(valor)

    def _emitir(self, corpo) -> httpx.Response:
        self._registrar_hrefs(corpo)
        return httpx.Response(200, json=corpo)

    def _responder(self, req: httpx.Request) -> httpx.Response:
        corpo = req.content.decode("utf-8") if req.content else ""
        self.requisicoes.append((req.method, str(req.url), corpo, frozenset(self.hrefs_emitidos)))
        if req.url.host != HOST:
            return httpx.Response(404, json={"title": "host desconhecido"})
        if self.falha_total:
            return httpx.Response(self.falha_total, json={"title": "falha simulada"})
        caminho = req.url.path
        if not caminho.startswith(BASE_PATH):
            return httpx.Response(404)
        partes = [p for p in caminho[len(BASE_PATH):].split("/") if p]
        if req.method == "GET" and partes == ["contracts"]:
            return self._colecao(req.url.params)
        if req.method == "GET" and partes == ["contracts", "describe"]:
            return self._emitir(self._describe())
        if partes[:1] == ["contracts"] and len(partes) >= 2:
            return self._rota_contrato(req, partes)
        if partes[:1] == ["purchaseAgreements"] and len(partes) >= 2:
            return self._rota_acordo(req, partes)
        return httpx.Response(404, json={"title": "não encontrado"})

    def _describe(self) -> dict:
        travas = [{"name": "lockTerms"}, {"name": "regenerateContractTerms"}] if self.describe_com_travas else []
        parametros = [*travas, {"name": "currentVersion"}]
        return {"resources": {"Contract": {
            "attributes": [{"name": c} for c in CAMPOS_ITEM],
            "children": {n: {"name": n} for n in FILHOS_LINKADOS},
            "actions": [{"name": "cancelContract", "parameters": [{"name": "motivo"}]},
                        {"name": NOME_ACAO, "parameters": parametros}],
        }}}

    def _links_contrato(self, uid: str) -> list[dict]:
        links = [{"rel": "self", "href": f"{BASE}/contracts/{uid}", "name": "contracts", "kind": "item"}]
        for nome in FILHOS_LINKADOS:
            href = f"{BASE}/contracts/{uid}/child/{nome}"
            if nome == "ContractDocuments" and self.link_externo:
                href = "https://outro.test/fscmRestApi/resources/11.13.18.05/contracts/x/child/ContractDocuments"
            links.append({"rel": "child", "href": href, "name": nome, "kind": "collection"})
        return links

    def _item(self, numero: str, versao: int, com_links: bool) -> dict:
        d = DADOS_CONTRATO[(numero, versao)]
        pcd = self.pcd_v5 if (numero, versao) == ("9902", 5) and self.pcd_v5 else d["PCDFileName"]
        item = {
            "ContractId": d["ContractId"], "Id": d["Id"], "MajorVersion": versao, "ContractNumber": numero,
            "BuyOrSell": d["BuyOrSell"], "StsCode": d["StsCode"], "ContractTypeName": "Contrato de Serviços",
            "OrgName": "Unidade Fictícia", "PCDFileName": pcd,
            "LastUpdateDate": f"2025-0{versao}-01T10:00:00+00:00",
            "Supplier": "Maria Fictícia da Silva",
            "Description": CLAUSULA if (numero, versao) == ("9902", 5) else "Contrato fictício",
        }
        if self.contato_email:
            item["ContactEmail"] = self.contato_email
        if com_links:
            item["links"] = self._links_contrato(self._uid(numero, versao))
        return item

    def _filler(self, i: int, com_links: bool) -> dict:
        item = {
            "ContractId": 300000099000000 + i, "Id": 300000099100000 + i, "MajorVersion": 1,
            "ContractNumber": f"F{i:05d}", "BuyOrSell": "COMPRA", "StsCode": "ATIVO",
            "ContractTypeName": "Contrato de Serviços", "OrgName": "Unidade Fictícia", "PCDFileName": None,
            "LastUpdateDate": "2025-01-01T00:00:00+00:00", "Supplier": "Fornecedor fictício",
            "Description": "Contrato fictício",
        }
        if com_links:
            item["links"] = [{"rel": "self", "href": f"{BASE}/contracts/{secrets.token_hex(20)}",
                              "name": "contracts", "kind": "item"}]
        return item

    def _colecao(self, params) -> httpx.Response:
        if "q" in params:
            numero = re.search(r"ContractNumber='([^']*)'", params["q"]).group(1)
            itens = [self._item(n, v, True) for (n, v) in DADOS_CONTRATO if n == numero]
            return self._emitir({"items": itens, "count": len(itens), "hasMore": False, "totalResults": len(itens)})
        if "finder" in params:
            m = re.fullmatch(r"ContractHeaderAltKey;Id=(\d+),MajorVersion=(\d+)", params["finder"])
            if m is None:
                return httpx.Response(400, json={"title": "finder inválido"})
            itens = [self._item(n, v, True) for (n, v), d in DADOS_CONTRATO.items()
                     if d["Id"] == int(m.group(1)) and v == int(m.group(2))]
            return self._emitir({"items": itens, "count": len(itens), "hasMore": False, "totalResults": len(itens)})
        so_dados = params.get("onlyData") == "true"
        limite = int(params.get("limit", 25))
        offset = int(params.get("offset", 0))
        if self.lista_vazia:
            todos: list[dict] = []
        else:
            todos = [self._item(n, v, not so_dados) for n, v in COLECAO_BASE]
            todos += [self._filler(i, not so_dados) for i in range(max(0, self.total - len(COLECAO_BASE)))]
            todos = todos[:self.total]
        campos = params.get("fields")
        if campos:
            pedidos = campos.split(",")
            permitidos = CAMPOS_ITEM + (["ContactEmail"] if self.contato_email else [])
            if any(p not in permitidos for p in pedidos):
                return httpx.Response(400, json={"title": "campo desconhecido"})
            todos = [{k: v for k, v in i.items() if k in pedidos or k == "links"} for i in todos]
        pagina = todos[offset:offset + limite]
        corpo = {"items": pagina, "count": len(pagina), "hasMore": offset + len(pagina) < len(todos),
                 "limit": limite, "offset": offset}
        if params.get("totalResults") == "true":
            corpo["totalResults"] = len(todos)
        return self._emitir(corpo)

    def _filho_brutos(self, numero: str, versao: int, nome: str) -> list[tuple[dict, bool]]:
        if (numero, versao) == ("9902", 5):
            if nome == "ContractDocuments":
                return [({"DocumentId": 1, "CategoryCode": "CONTRATO", "DocumentType": "PDF",
                          "FileName": "9902-5.pdf", "UploadedFileLength": 12345}, True),
                        ({"DocumentId": 2, "CategoryCode": "SUPORTE", "DocumentType": "PDF",
                          "FileName": "suporte.pdf"}, False)]
            if nome == "SupportingDocuments":
                return [({"DocumentId": 3, "CategoryCode": "SUPORTE", "FileName": "anexo.pdf"}, False)]
            if nome == "ContractTerms":
                return [({"ContractTermsId": 300000012345901, "FileName": "9902-5.pdf", "DatatypeCode": "FILE"}, True)]
            if nome == "ContractParty":
                return [({"PartyName": "Maria Fictícia da Silva", "PartyRoleCode": "CONTRATADO",
                          "TaxpayerId": "123.456.789-09", "EmailAddress": "pessoa@exemplo.com"}, False)]
            if nome == "ContractLine":
                return [({"LineNumber": 1, "ItemDescription": "Serviço fictício", "UnitPrice": 1500.5}, False)]
            return []
        if (numero, versao) == ("9902", 4) and nome == "ContractTerms":
            return [({"ContractTermsId": 300000012345900, "FileName": "9902-4.pdf", "DatatypeCode": "FILE"}, True)]
        if (numero, versao) == ("9562", 1) and nome == "RelatedDocument":
            return [({"RelatedObjPuid": "720112", "JtotObject1Code": "CONTRATO",
                      "RelationshipCode": "VINCULADO"}, False)]
        return []

    def _pagina_filho(self, numero: str, versao: int, nome: str, params) -> httpx.Response:
        if nome not in FILHOS_LINKADOS:
            return httpx.Response(404, json={"title": "filho desconhecido"})
        brutos = self._filho_brutos(numero, versao, nome)
        limite = int(params.get("limit", 25))
        offset = int(params.get("offset", 0))
        uid = self._uid(numero, versao)
        itens = []
        for idx, (dados, tem_enc) in enumerate(brutos):
            if not offset <= idx < offset + limite:
                continue
            tuid = self._tuid(numero, versao, nome, idx)
            links = [{"rel": "self", "href": f"{BASE}/contracts/{uid}/child/{nome}/{tuid}",
                      "name": nome, "kind": "item"}]
            if tem_enc and not (self.sem_enclosure and nome == "ContractTerms"):
                nome_enc = "AttachedDocFile" if nome == "ContractTerms" else "FileContents"
                links.append({"rel": "enclosure", "href": f"{BASE}/contracts/{uid}/child/{nome}/{tuid}/enclosure/{nome_enc}",
                              "name": nome_enc, "kind": "other"})
            itens.append({**dados, "links": links})
        corpo = {"items": itens, "count": len(itens), "hasMore": offset + len(itens) < len(brutos),
                 "limit": limite, "offset": offset, "totalResults": len(brutos),
                 "links": [{"rel": "self", "href": f"{BASE}/contracts/{uid}/child/{nome}",
                            "name": nome, "kind": "collection"}]}
        return self._emitir(corpo)

    def _rota_contrato(self, req: httpx.Request, partes: list[str]) -> httpx.Response:
        entidade = self._entidades.get(partes[1])
        if entidade is None or entidade[0] != "contrato":
            return httpx.Response(404)
        _, numero, versao = entidade
        if len(partes) == 4 and partes[2] == "child" and req.method == "GET":
            return self._pagina_filho(numero, versao, partes[3], req.url.params)
        if len(partes) == 7 and partes[2] == "child" and partes[5] == "enclosure" and req.method == "GET":
            return self._enclosure(partes[4])
        if (len(partes) == 7 and partes[2] == "child" and partes[5] == "action"
                and partes[6] == NOME_ACAO and req.method == "POST"):
            conteudo = base64.b64encode(PDF_FICTICIO).decode()
            return self._emitir({"ContractTermsContent": conteudo, "Status": "OK"})
        return httpx.Response(404)

    def _enclosure(self, tuid: str) -> httpx.Response:
        entidade = self._entidades.get(tuid)
        if entidade is None or entidade[0] != "filho":
            return httpx.Response(404)
        _, numero, versao, nome, _idx = entidade
        if nome == "ContractTerms" and (numero, versao) == ("9902", 5):
            conteudo = PDF_FICTICIO
        elif nome == "ContractTerms" and (numero, versao) == ("9902", 4):
            conteudo = PDF_ANTERIOR
        else:
            conteudo = b"%PDF-1.7 documento ficticio"
        return httpx.Response(200, content=conteudo, headers={"Content-Type": "application/octet-stream"})

    def _rota_acordo(self, req: httpx.Request, partes: list[str]) -> httpx.Response:
        if not partes[1].isdigit() or int(partes[1]) not in ACORDOS:
            return httpx.Response(404)
        acordo = int(partes[1])
        if len(partes) == 2 and req.method == "GET":
            links = [{"rel": "self", "href": f"{BASE}/purchaseAgreements/{acordo}",
                      "name": "purchaseAgreements", "kind": "item"}]
            if not self.acordo_sem_cd:
                links.append({"rel": "child", "href": f"{BASE}/purchaseAgreements/{acordo}/child/contractDocuments",
                              "name": "contractDocuments", "kind": "collection"})
            links.append({"rel": "child", "href": f"{BASE}/purchaseAgreements/{acordo}/child/AgreementLines",
                          "name": "AgreementLines", "kind": "collection"})
            return self._emitir({"AgreementHeaderId": acordo, "AgreementNumber": ACORDOS[acordo], "links": links})
        if len(partes) == 4 and partes[2] == "child" and partes[3] == "contractDocuments" and req.method == "GET":
            docs = ([{"DocumentId": 9001, "DocumentCategory": "CONTRATO", "FileName": "acordo-contrato.pdf"},
                     {"DocumentId": 9002, "DocumentCategory": "ADITIVO", "FileName": "acordo-aditivo.pdf"}]
                    if acordo == ACORDO_720112 else [])
            return self._emitir({"items": docs, "count": len(docs), "hasMore": False, "totalResults": len(docs)})
        return httpx.Response(404)


def cliente_para(fake: OracleSimulado) -> OracleClient:
    return OracleClient(BASE, "usuario", "credencial-ficticia", transport=fake.transport(),
                        max_tentativas=3, backoff_base=0.0)


async def rodar(fake: OracleSimulado, tmp_path: Path, *, banco=None, **kw) -> dict:
    async with cliente_para(fake) as cliente:
        return await executar(cliente, Opcoes(saida=tmp_path / "saida", banco=banco, **kw), host_real=HOST)


def criar_banco(caminho: Path, acordos=((ACORDO_720112, "720112"), (ACORDO_OUTRO, "730555"))) -> Path:
    con = sqlite3.connect(caminho)
    con.execute("CREATE TABLE contratos (agreement_header_id INTEGER PRIMARY KEY, agreement_number TEXT)")
    con.executemany("INSERT INTO contratos VALUES (?, ?)", acordos)
    con.commit()
    con.close()
    return caminho


@pytest.fixture
def banco_piloto(tmp_path):
    return criar_banco(tmp_path / "contratos.db")


def test_modelo_href():
    h = "0a1b2c" * 6 + "0a1b"
    assert modelo_href(f"https://h/fscmRestApi/resources/11.13.18.05/contracts/{h}") == "{BASE}/contracts/{id}"
    assert modelo_href(f"https://h/fscmRestApi/resources/11.13.18.05/contracts/{h}/child/ContractTerms/300000012345678") \
        == "{BASE}/contracts/{id}/child/ContractTerms/{id}"
    assert modelo_href(f"https://h/fscmRestApi/resources/11.13.18.05/contracts/{h}/child/ContractTerms/77"
                       "/enclosure/AttachedDocFile?x=1") \
        == "{BASE}/contracts/{id}/child/ContractTerms/{id}/enclosure/AttachedDocFile"
    assert modelo_href("https://h:8443/fscmRestApi/resources/11.13.18.05/contracts?q=ContractNumber='9902'") \
        == "{BASE}/contracts"


def test_esqueleto_troca_valores_e_mantem_estrutura():
    item = {"ContractId": 300000012345678, "BuyOrSell": "COMPRA", "OrgName": "Unidade Fictícia",
            "StartDate": "2025-01-01", "LastUpdateDate": "2025-06-01T10:00:00+00:00",
            "UnitPrice": Decimal("1500.50"), "Supplier": "Maria Fictícia da Silva", "Ativo": True, "Extra": None}
    objeto = {"items": [item, item, item], "hasMore": False, "count": 3,
              "links": [{"rel": "self", "href": BASE + "/contracts/" + "0a1b" * 10, "name": "contracts",
                         "kind": "item", "properties": {"x": 1}}]}
    esq = esqueleto(objeto)
    assert set(esq) == set(objeto)
    assert len(esq["items"]) == 2
    primeiro = esq["items"][0]
    assert primeiro["BuyOrSell"] == "COMPRA"
    assert primeiro["OrgName"] == "<texto>" and primeiro["Supplier"] == "<texto>"
    assert primeiro["StartDate"] == "<data>" and primeiro["LastUpdateDate"] == "<data-hora>"
    assert primeiro["UnitPrice"] == "<decimal>" and primeiro["ContractId"] == "<inteiro>"
    assert primeiro["Ativo"] is True and primeiro["Extra"] is None
    assert esq["links"] == [{"rel": "self", "href": "{BASE}/contracts/{id}", "name": "contracts", "kind": "item"}]
    assert conferir_esqueleto(esq) == []
    assert "Maria" not in json.dumps(esq, ensure_ascii=False)


def test_conferir_esqueleto_acusa_valor_real_sem_mostrar_o_valor():
    problemas = conferir_esqueleto({"items": [{"Supplier": "Maria"}]})
    assert problemas == ["items[0].Supplier"]
    assert "Maria" not in " ".join(problemas)
    problemas_link = conferir_esqueleto({"links": [{"rel": "self", "name": "Maria Fictícia da Silva",
                                                    "kind": "item", "href": "{BASE}/contracts/{id}"}]})
    assert problemas_link == ["links[0].name"]
    assert "Maria" not in " ".join(problemas_link)


def test_procurar_vazamentos():
    assert procurar_vazamentos("CPF 123.456.789-09 no texto", None) != []
    assert procurar_vazamentos("cpf 12345678909 no texto", None) != []
    assert procurar_vazamentos("contato pessoa@exemplo.com", None) != []
    assert procurar_vazamentos("acesso em oracle.test", "oracle.test") != []
    assert procurar_vazamentos("cabeçalho Authorization: Basic dXN1YXJpbzpzZW5oYQ==", None) != []
    assert procurar_vazamentos('{"password": "x"}', None) != []
    assert procurar_vazamentos("Basic dXNlcjpzZW5oYQ==", None) == ["credencial Basic"]
    assert procurar_vazamentos("tipo Basic Agreement Services", None) == []
    assert procurar_vazamentos("id 300000012345678", None) == []
    assert procurar_vazamentos("valor 12345678900", None) == []
    assert procurar_vazamentos("texto limpo do resumo, 9902 e 2025-06-01", None) == []


def test_cruzamento_e_leitura_do_banco_sintetico(tmp_path):
    acordos = [(ACORDO_720112, "720112"), (ACORDO_OUTRO, "730555")]
    achados = cruzar_com_acordos([{"RelatedObjPuid": "720112", "Curto": "12"}], acordos)
    assert achados == [{"campo": "RelatedObjPuid", "acordo_id": ACORDO_720112, "casou_com": "agreement_number"}]
    banco = criar_banco(tmp_path / "x.db")
    lidos, modo = ler_acordos_do_piloto(banco)
    assert modo == "mode=ro" and lidos == acordos


def test_banco_do_piloto_so_leitura_e_inalterado(tmp_path):
    banco = tmp_path / "contratos.db"
    escritora = sqlite3.connect(banco)
    try:
        escritora.execute("PRAGMA journal_mode=WAL")
        escritora.execute("PRAGMA wal_autocheckpoint=0")
        escritora.execute("CREATE TABLE contratos (agreement_header_id INTEGER PRIMARY KEY, agreement_number TEXT)")
        escritora.execute("INSERT INTO contratos VALUES (?, ?)", (ACORDO_720112, "720112"))
        escritora.commit()
        escritora.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        escritora.execute("INSERT INTO contratos VALUES (?, ?)", (ACORDO_OUTRO, "730555"))
        escritora.commit()
        wal = Path(f"{banco}-wal")
        assert wal.exists() and wal.stat().st_size > 0

        antes = hashes_do_banco(banco)
        acordos, modo = ler_acordos_do_piloto(banco)
        assert modo == "mode=ro"
        assert (ACORDO_OUTRO, "730555") in acordos
        assert hashes_do_banco(banco) == antes

        leitora = sqlite3.connect(f"{banco.as_uri()}?mode=ro", uri=True)
        try:
            with pytest.raises(sqlite3.OperationalError):
                leitora.execute("INSERT INTO contratos VALUES (1, 'x')")
        finally:
            leitora.close()
    finally:
        escritora.close()


@pytest.mark.anyio
async def test_descoberta_completa_no_oracle_simulado(tmp_path, banco_piloto):
    fake = OracleSimulado()
    r = await rodar(fake, tmp_path, banco=banco_piloto)

    assert r["acesso"] == "ok" and r["total"] == 3
    assert "BuyOrSell" in r["campos_item"] and "PCDFileName" in r["campos_item"]
    assert r["amostra"]["distribuicoes"]["BuyOrSell"] == {"COMPRA": 2, "VENDA": 1}
    assert r["amostra"]["pct_com_PCDFileName"] == 66.7
    filhos = r["contratos"]["9902"]["filhos"]
    assert filhos["ContractDocuments"]["contagem"] == 2
    assert filhos["ContractDocuments"]["com_enclosure"] == 1
    assert "UploadedRevisions" in r["contratos"]["9902"]["filhos_nao_encontrados"]
    doc = r["documento_principal"]
    assert doc["via"] == "enclosure" and doc["pdf"] is True and doc["nome_igual_PCDFileName"] is True
    assert (tmp_path / "saida" / "arquivos" / "principal-v5.pdf").read_bytes().startswith(b"%PDF-")
    assert r["versao_anterior"]["encontrada"] is True
    assert r["versao_anterior"]["PCDFileName_igual_ao_atual"] is False
    assert r["versao_anterior"]["mesmo_sha256_do_atual"] is False
    assert r["vinculo"]["relacionados"]["9562"]["casamentos"] == [
        {"campo": "RelatedObjPuid", "acordo_id": ACORDO_720112, "casou_com": "agreement_number"}]
    contratos_docs = r["vinculo"]["contractDocuments_dos_acordos"]
    assert contratos_docs["existe"] is True and contratos_docs["consultados"] == 2
    assert r["banco_piloto"]["igual"] is True and r["banco_piloto"]["modo"] == "mode=ro"
    assert "abortado" not in r and r["vazamentos"] == []
    assert r["amostras_recusadas"] == []
    assert {"amostras/contracts-lista.json", "amostras/contracts-item.json",
            "amostras/contracts-filho-ContractDocuments.json", "amostras/contracts-filho-ContractTerms.json",
            "amostras/purchaseAgreements-contractDocuments.json"} <= set(r["amostras"])
    assert codigo_de_saida(r) == 0


@pytest.mark.anyio
async def test_so_get_e_a_acao_de_download_com_travas_desligadas(tmp_path, banco_piloto):
    fake = OracleSimulado(sem_enclosure=True)
    r = await rodar(fake, tmp_path, banco=banco_piloto)

    metodos = {m for m, _, _, _ in fake.requisicoes}
    assert metodos <= {"GET", "POST"}
    posts = [(u, c) for m, u, c, _ in fake.requisicoes if m == "POST"]
    assert len(posts) == 1 and posts[0][0].endswith(f"/action/{NOME_ACAO}")
    corpo = json.loads(posts[0][1])
    assert corpo["lockTerms"] is False and corpo["regenerateContractTerms"] is False
    assert corpo.get("currentVersion") is True
    assert r["documento_principal"]["via"] == "acao"
    assert (tmp_path / "saida" / "arquivos" / "principal-acao-v5.pdf").read_bytes().startswith(b"%PDF-")


@pytest.mark.anyio
async def test_acao_nao_e_chamada_sem_as_travas_no_describe(tmp_path, banco_piloto):
    fake = OracleSimulado(sem_enclosure=True, describe_com_travas=False)
    r = await rodar(fake, tmp_path, banco=banco_piloto)

    assert not [m for m, _, _, _ in fake.requisicoes if m == "POST"]
    assert r["documento_principal"]["via"] == "nenhum"
    assert "travas" in r["documento_principal"]["motivo"]


@pytest.mark.anyio
async def test_nenhuma_url_de_item_montada_a_mao(tmp_path, banco_piloto):
    fake = OracleSimulado()
    await rodar(fake, tmp_path, banco=banco_piloto)

    assert fake.requisicoes
    base_sem_item = {f"{BASE}/contracts", f"{BASE}/contracts/describe"}
    for metodo, url, _, vistos in fake.requisicoes:
        sem_query = url.split("?")[0]
        if any(token in sem_query for token in fake.tokens):
            assert any(sem_query.startswith(h.split("?")[0]) for h in vistos), (metodo, sem_query)
        else:
            assert (sem_query in base_sem_item
                    or re.fullmatch(re.escape(BASE) + r"/purchaseAgreements/\d+(/child/contractDocuments)?", sem_query)), \
                sem_query


@pytest.mark.anyio
async def test_401_registra_acesso_negado_e_para(tmp_path):
    fake = OracleSimulado(falha_total=401)
    r = await rodar(fake, tmp_path)

    assert r["acesso"] == "negado" and len(fake.requisicoes) == 1
    assert r["erro"]["http"] == 401
    assert r["pendencias"] and "papel de leitura" in r["pendencias"][0]
    assert (tmp_path / "saida" / "resumo.json").is_file()


@pytest.mark.anyio
async def test_erro_no_passo_1_registra_e_para(tmp_path):
    fake = OracleSimulado(falha_total=404)
    r = await rodar(fake, tmp_path)

    assert r["acesso"] == "erro"
    assert r["erro"] == {"tipo": "OracleErro", "http": 404}
    assert len(fake.requisicoes) == 1
    assert (tmp_path / "saida" / "resumo.json").is_file()


@pytest.mark.anyio
async def test_lista_vazia_registra_e_para(tmp_path):
    fake = OracleSimulado(lista_vazia=True)
    r = await rodar(fake, tmp_path)

    assert r["acesso"] == "vazio" and r["total"] == 0
    assert len(fake.requisicoes) == 1
    assert codigo_de_saida(r) == 3


@pytest.mark.anyio
async def test_acordos_sem_contractDocuments_no_item(tmp_path, banco_piloto):
    fake = OracleSimulado(acordo_sem_cd=True)
    r = await rodar(fake, tmp_path, banco=banco_piloto)

    assert r["vinculo"]["contractDocuments_dos_acordos"] == {"existe": False}
    assert not [u for _, u, _, _ in fake.requisicoes if u.split("?")[0].endswith("/child/contractDocuments")]


@pytest.mark.anyio
async def test_limite_de_chamadas_aborta(tmp_path):
    fake = OracleSimulado()
    r = await rodar(fake, tmp_path, max_chamadas=3)

    assert r["abortado"] == "limite de chamadas"
    assert len(fake.requisicoes) <= 3
    assert codigo_de_saida(r) == 4


@pytest.mark.anyio
async def test_paginacao_da_amostra_respeita_o_limite(tmp_path):
    fake = OracleSimulado(total=250)
    r = await rodar(fake, tmp_path, amostra=150)

    paginas = [u for _, u, _, _ in fake.requisicoes if "onlyData=true" in u]
    assert len(paginas) == 2
    assert "limit=100" in paginas[0] and "limit=50" in paginas[1]
    assert r["amostra"]["n"] == 150


@pytest.mark.anyio
async def test_versao_anterior_pelo_finder(tmp_path):
    fake = OracleSimulado()
    r = await rodar(fake, tmp_path)

    finders = [httpx.URL(u).params["finder"] for _, u, _, _ in fake.requisicoes if "finder=" in u]
    assert finders == ["ContractHeaderAltKey;Id=300000012345678,MajorVersion=4"]
    assert r["versao_anterior"]["encontrada"] is True


@pytest.mark.anyio
async def test_saida_sem_dados_sensiveis(tmp_path, banco_piloto):
    fake = OracleSimulado()
    await rodar(fake, tmp_path, banco=banco_piloto)
    saida = tmp_path / "saida"

    proibidos = ["Maria", "123.456.789-09", "pessoa@exemplo.com", "não divulgarão informações sensíveis",
                 "9902-5.pdf", "oracle.test", "outro.test"]
    arquivos = [p for p in saida.rglob("*") if p.is_file() and "arquivos" not in p.relative_to(saida).parts]
    assert any(p.name == "resumo.json" for p in arquivos)
    for arquivo in arquivos:
        texto = arquivo.read_text(encoding="utf-8")
        for trecho in proibidos:
            assert trecho not in texto, arquivo.name
        assert procurar_vazamentos(texto, HOST) == [], arquivo.name
        if arquivo.parent.name == "amostras":
            assert conferir_esqueleto(json.loads(texto)) == [], arquivo.name
    assert json.loads((saida / "resumo.json").read_text(encoding="utf-8"))["vazamentos"] == []


@pytest.mark.anyio
async def test_documento_baixado_tem_nome_ficticio(tmp_path):
    fake = OracleSimulado()
    await rodar(fake, tmp_path)
    saida = tmp_path / "saida"

    assert (saida / "arquivos" / "principal-v5.pdf").is_file()
    assert not [p for p in saida.rglob("*") if p.name == "9902-5.pdf"]


def test_link_para_outro_servidor_e_recusado_sem_vazar_host(tmp_path, monkeypatch, capsys):
    fake = OracleSimulado(link_externo=True)
    cliente = cliente_para(fake)
    dados = (tmp_path / "dados").resolve()
    dados.mkdir()
    banco = criar_banco(dados / "contratos.db")
    monkeypatch.setattr(dc, "DADOS_DIR", dados)
    monkeypatch.setattr(dc, "Settings", lambda: SimpleNamespace(oracle_url_efetiva=BASE))
    monkeypatch.setattr(dc, "OracleClient", SimpleNamespace(a_partir_de_settings=lambda s: cliente))

    codigo = dc.main(["--saida", str(dados / "descoberta"), "--banco", str(banco), "--confirmo-leitura-no-oracle"])

    saida_terminal = capsys.readouterr()
    assert codigo == 0
    assert all("outro.test" not in u for _, u, _, _ in fake.requisicoes)
    assert "outro.test" not in saida_terminal.out + saida_terminal.err
    for arquivo in (dados / "descoberta").rglob("*"):
        if arquivo.is_file() and "arquivos" not in arquivo.relative_to(dados / "descoberta").parts:
            assert "outro.test" not in arquivo.read_text(encoding="utf-8"), arquivo.name
    resumo = json.loads((dados / "descoberta" / "resumo.json").read_text(encoding="utf-8"))
    assert resumo["contratos"]["9902"]["filhos"]["ContractDocuments"] == {
        "erro": {"tipo": "UrlRecusada", "http": None}}
    assert resumo["contratos"]["9902"]["filhos"]["ContractParty"]["contagem"] == 1


@pytest.mark.anyio
async def test_extensao_so_conhecidas(tmp_path):
    assert extensao("9902-5.PDF") == "pdf"
    assert extensao("a.DOCX") == "docx"
    assert extensao("Contrato.Silva") == "(outra)"
    assert extensao("semponto") is None
    assert extensao("x.") is None
    assert extensao(None) is None
    fake = OracleSimulado(pcd_v5="9902-5.Contrato.Silva")
    r = await rodar(fake, tmp_path)
    assert r["contratos"]["9902"]["extensao_PCDFileName"] == "(outra)"
    assert r["documento_principal"]["arquivo"] == "arquivos/principal-v5.bin"
    assert (tmp_path / "saida" / "arquivos" / "principal-v5.bin").read_bytes().startswith(b"%PDF-")


@pytest.mark.anyio
async def test_erro_interno_num_passo_e_registrado_e_o_resto_segue(tmp_path, monkeypatch):
    async def passo_3_amostra(self):
        raise RuntimeError("segredo-interno")

    monkeypatch.setattr(dc._Execucao, "passo_3_amostra", passo_3_amostra)
    fake = OracleSimulado()
    r = await rodar(fake, tmp_path)

    assert r["erros_internos"] == [{"passo": "passo_3_amostra", "tipo": "RuntimeError"}]
    assert "9902" in r["contratos"]
    assert codigo_de_saida(r) == 4
    for arquivo in (tmp_path / "saida").rglob("*"):
        if arquivo.is_file() and "arquivos" not in arquivo.relative_to(tmp_path / "saida").parts:
            assert "segredo-interno" not in arquivo.read_text(encoding="utf-8"), arquivo.name

    async def passo_1_acesso(self):
        raise RuntimeError("segredo-interno")

    monkeypatch.setattr(dc._Execucao, "passo_1_acesso", passo_1_acesso)
    fake2 = OracleSimulado()
    r2 = await rodar(fake2, tmp_path / "outra")
    assert r2["acesso"] == "erro" and r2["erro"] == {"tipo": "RuntimeError", "http": None}
    assert fake2.requisicoes == [] and codigo_de_saida(r2) == 4


@pytest.mark.anyio
async def test_vazamento_no_resumo_nao_grava_e_aponta_a_chave(tmp_path):
    fake = OracleSimulado(contato_email="pessoa@exemplo.com")
    r = await rodar(fake, tmp_path, valores_de=frozenset({"ContactEmail"}))
    saida = tmp_path / "saida"

    assert not (saida / "resumo.json").exists() and not (saida / "resumo.md").exists()
    assert {"arquivo": "resumo.json", "motivos": ["e-mail"], "chaves": ["amostra"]} in r["vazamentos"]
    assert {"arquivo": "resumo.md", "motivos": ["e-mail"]} in r["vazamentos"]
    assert codigo_de_saida(r) == 4
    assert "pessoa@exemplo.com" not in "\n".join(linhas_terminal(r))


@pytest.mark.anyio
async def test_guarda_de_saida_recusa_outro_metodo_corpo_e_origem():
    fake = OracleSimulado()
    async with cliente_para(fake) as cliente:
        dc.Chamador(cliente)
        acao = f"{BASE}/contracts/{'0a1b' * 10}/child/ContractTerms/{'1c2d' * 10}/action/{NOME_ACAO}"
        travas_ok = json.dumps({"lockTerms": False, "regenerateContractTerms": False})
        with pytest.raises(dc.AcaoRecusada):
            await cliente._enviar("DELETE", f"{BASE}/contracts")
        with pytest.raises(dc.AcaoRecusada):
            await cliente._enviar("POST", f"{BASE}/contracts/{'0a1b' * 10}", content="{}")
        with pytest.raises(dc.AcaoRecusada):
            await cliente._enviar("POST", acao, content=json.dumps({"lockTerms": True,
                                                                     "regenerateContractTerms": False}))
        with pytest.raises(dc.AcaoRecusada):
            await cliente._enviar("POST", acao + "?v=1", content=travas_ok)
    assert fake.requisicoes == []

    visitas: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        visitas.append(str(req.url))
        if len(visitas) == 1:
            return httpx.Response(302, headers={"Location": f"{BASE}/contracts?limit=1"})
        return httpx.Response(200, json={"items": [], "hasMore": False})

    cliente2 = OracleClient(BASE, "usuario", "credencial-ficticia", transport=httpx.MockTransport(handler),
                            max_tentativas=3, backoff_base=0.0)
    async with cliente2:
        chamador = dc.Chamador(cliente2)
        await chamador.get(f"{BASE}/contracts")
    assert chamador.contagem["redirecionamentos"] == 1
    assert len(visitas) == 2


def test_links_com_nome_fora_do_vocabulario_viram_outro():
    href = f"{BASE}/contracts/x/child/ContractTerms"
    links = dc.resumo_links([
        {"rel": "child", "name": "9902-5.pdf", "kind": "other", "href": href},
        {"rel": "enclosure", "name": "AttachedDocFile", "kind": "other", "href": href},
    ])
    assert links[0]["name"] == "(outro)"
    assert links[1]["name"] == "AttachedDocFile"
    assert links[0]["rel"] == "child"
    assert "9902-5" not in json.dumps(links)
    assert conferir_esqueleto({"links": [{"rel": "child", "name": "(outro)", "kind": "other",
                                          "href": "{BASE}/contracts/{id}/child/ContractTerms"},
                                         {"rel": "enclosure", "name": "ContractTerms", "kind": "item",
                                          "href": "{BASE}/contracts/{id}"}]}) == []
    problemas = conferir_esqueleto({"links": [{"rel": "child", "name": "9902-5.pdf", "kind": "other",
                                               "href": "{BASE}/contracts/{id}"}]})
    assert problemas == ["links[0].name"]
    assert "9902-5" not in " ".join(problemas)


def test_cli_configuracao_invalida_sai_2_sem_mostrar_o_valor(monkeypatch, tmp_path, capsys):
    def settings_invalido():
        from app.config import Settings
        return Settings(_env_file=None, oracle_mock="valor-secreto-invalido")

    class Proibido:
        @staticmethod
        def a_partir_de_settings(*a, **kw):
            raise AssertionError("cliente não deveria ser criado")

    dados = (tmp_path / "dados").resolve()
    dados.mkdir()
    monkeypatch.setattr(dc, "DADOS_DIR", dados)
    monkeypatch.setattr(dc, "Settings", settings_invalido)
    monkeypatch.setattr(dc, "OracleClient", Proibido)

    codigo = dc.main(["--saida", str(dados / "descoberta"), "--confirmo-leitura-no-oracle"])

    saida = capsys.readouterr()
    assert codigo == 2
    assert "oracle_mock" in saida.out
    assert "valor-secreto-invalido" not in saida.out + saida.err


def test_cli_sem_confirmacao_nao_cria_cliente(monkeypatch, capsys):
    class Proibido:
        def __init__(self, *a, **kw):
            raise AssertionError("não deveria ser instanciado")

        @staticmethod
        def a_partir_de_settings(*a, **kw):
            raise AssertionError("cliente não deveria ser criado")

    monkeypatch.setattr(dc, "Settings", Proibido)
    monkeypatch.setattr(dc, "OracleClient", Proibido)
    saida = BACKEND_DIR / "data" / "descoberta-teste-sem-flag-inexistente"

    codigo = dc.main(["--saida", str(saida)])

    assert codigo == 2
    assert "precisa de autorização" in capsys.readouterr().out
    assert not saida.exists()


def test_cli_recusa_saida_fora_de_backend_data(monkeypatch, tmp_path):
    class Proibido:
        def __init__(self, *a, **kw):
            raise AssertionError("não deveria ser instanciado")

        @staticmethod
        def a_partir_de_settings(*a, **kw):
            raise AssertionError("cliente não deveria ser criado")

    monkeypatch.setattr(dc, "Settings", Proibido)
    monkeypatch.setattr(dc, "OracleClient", Proibido)

    codigo = dc.main(["--saida", str(tmp_path / "x"), "--confirmo-leitura-no-oracle"])

    assert codigo == 2
    assert not (tmp_path / "x").exists()
