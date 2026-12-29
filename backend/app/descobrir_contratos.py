from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import ValidationError

from app.config import BACKEND_DIR, Settings
from app.oracle_client import (  # noqa: F401
    MENSAGEM_ACAO_RECUSADA,
    MENSAGEM_URL_RECUSADA,
    NOME_ACAO_DOWNLOAD,
    AcaoRecusada,
    OracleAuthErro,
    OracleClient,
    OracleErro,
    UrlRecusada,
    acao_de_download_autorizada,
)

DADOS_DIR = (BACKEND_DIR / "data").resolve()

API_PALAVRAS_FIXAS = {"fscmRestApi", "resources", "11.13.18.05", "contracts", "purchaseAgreements", "child",
                      "enclosure", "action", "describe"}
FILHOS_EXPLORADOS = ["ContractDocuments", "SupportingDocuments", "UploadedRevisions", "InternalSharedDocuments",
                     "ExternalSharedDocuments", "ContractTerms", "RelatedDocument", "ContractParty", "ContractLine"]
CAMPOS_AMOSTRA = ["ContractId", "Id", "MajorVersion", "ContractNumber", "BuyOrSell", "StsCode", "ContractTypeName",
                  "OrgName", "PCDFileName", "LastUpdateDate"]
CODIGOS_NAS_AMOSTRAS = frozenset({"BuyOrSell", "StsCode", "DatatypeCode", "CategoryCode", "CategoryName",
    "DocumentCategory", "ContractSourceCode", "JtotObject1Code", "RelationshipCode", "RoleCode", "PartyRoleCode",
    "UploadedFileContentType", "StatusCode", "CurrencyCode", "DocumentType"})
CAMPOS_COM_DISTRIBUICAO = CODIGOS_NAS_AMOSTRAS | {"ContractTypeName", "OrgName", "MajorVersion"}
MARCADORES = {"<texto>", "<inteiro>", "<decimal>", "<data>", "<data-hora>"}
TAMANHO_MINIMO_ID_CRUZAMENTO = 4
MAX_PAGINAS_POR_FILHO = 3

NOME_ACAO = NOME_ACAO_DOWNLOAD
TRAVAS = ("lockTerms", "regenerateContractTerms")
CAMPOS_RELACIONADO = ("JtotObject1Code", "RelationshipCode")
VOCABULARIO_LINK = ("rel", "name", "kind")
TAMANHO_PAGINA = 100
PDF_MAGICO = b"%PDF-"
EXTENSOES_CONHECIDAS = frozenset({"pdf", "doc", "docx", "xls", "xlsx", "xlsm", "ppt", "pptx", "odt", "ods", "odp",
                                  "rtf", "txt", "csv", "xml", "html", "htm", "msg", "eml", "zip", "rar", "7z", "png",
                                  "jpg", "jpeg", "tif", "tiff", "gif", "bmp", "p7s", "p7m"})
MODO_IMMUTABLE = "mode=ro&immutable=1"
PENDENCIA_ACESSO = ("pedir ao admin do Oracle o papel de leitura de contratos para o usuário de integração")
MENSAGEM_OK = ("A descoberta chama o Oracle de teste (só leitura) e precisa de autorização do responsável. "
               "Rode de novo com --confirmo-leitura-no-oracle.")

_VERSAO = re.compile(r"\d+(\.\d+)+")
_NOME_DE_SEGMENTO = re.compile(r"[A-Za-z]{1,40}")
_DATA = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATA_HORA = re.compile(r"\d{4}-\d{2}-\d{2}T")
_CPF_PONTUADO = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
_CPF_SEM_PONTUACAO = re.compile(r"(?<!\d)\d{11}(?!\d)")
_HEX_LONGO = re.compile(r"[0-9a-fA-F]{32,}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BASIC = re.compile(r"Basic ([A-Za-z0-9+/]{8,}={0,2})")
_SENHA = re.compile(r"""\b(?:password|senha)\b["']?\s*[:=]""", re.IGNORECASE)
_NOME_ARQUIVO = re.compile(r"[A-Za-z0-9]{1,40}")
_NUMERO_CONTRATO = re.compile(r"[0-9A-Za-z._-]{1,40}")
_NOME_CAMPO = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,59}")


class LimiteDeChamadas(Exception):
    pass


ERROS_DE_PASSO = (OracleErro, UrlRecusada, AcaoRecusada)


def erro_seguro(e: Exception) -> dict:
    return {"tipo": type(e).__name__, "http": getattr(e, "status_code", None)}


def modelo_href(href: str) -> str:
    segmentos = [s for s in urlsplit(href).path.split("/") if s]
    for i, segmento in enumerate(segmentos):
        if _VERSAO.fullmatch(segmento):
            segmentos = segmentos[i + 1:]
            break
    partes = []
    for segmento in segmentos:
        if segmento in API_PALAVRAS_FIXAS or _NOME_DE_SEGMENTO.fullmatch(segmento):
            partes.append(segmento)
        else:
            partes.append("{id}")
    return "/".join(["{BASE}", *partes])


def _vocabulario(valor):
    if valor is None:
        return None
    if isinstance(valor, str) and _NOME_CAMPO.fullmatch(valor):
        return valor
    return "(outro)"


def resumo_links(links: list[dict]) -> list[dict]:
    resultado = []
    for link in links or []:
        if not isinstance(link, dict):
            continue
        href = link.get("href")
        resultado.append({
            "rel": _vocabulario(link.get("rel")),
            "name": _vocabulario(link.get("name")),
            "kind": _vocabulario(link.get("kind")),
            "href": modelo_href(href) if isinstance(href, str) else None,
        })
    return resultado


def tipo_do_valor(valor) -> str | bool | None:
    if valor is None or isinstance(valor, bool):
        return valor
    if isinstance(valor, int):
        return "<inteiro>"
    if isinstance(valor, (float, Decimal)):
        return "<decimal>"
    if isinstance(valor, str):
        if _DATA.fullmatch(valor):
            return "<data>"
        if _DATA_HORA.match(valor):
            return "<data-hora>"
    return "<texto>"


def esqueleto(objeto, codigos: frozenset[str] = CODIGOS_NAS_AMOSTRAS, _campo: str | None = None):
    if isinstance(objeto, dict):
        saida = {}
        for chave, valor in objeto.items():
            if chave == "links" and isinstance(valor, list):
                saida[chave] = resumo_links(valor)
            else:
                saida[chave] = esqueleto(valor, codigos, chave)
        return saida
    if isinstance(objeto, list):
        return [esqueleto(item, codigos, _campo) for item in objeto[:2]]
    if isinstance(objeto, str) and _campo in codigos:
        return objeto
    return tipo_do_valor(objeto)


def conferir_esqueleto(objeto, codigos: frozenset[str] = CODIGOS_NAS_AMOSTRAS) -> list[str]:
    problemas: list[str] = []

    def percorrer(no, caminho: str, campo: str | None, em_link: bool) -> None:
        if isinstance(no, dict):
            for chave, valor in no.items():
                caminho_filho = f"{caminho}.{chave}" if caminho else str(chave)
                percorrer(valor, caminho_filho, str(chave), em_link or chave == "links")
        elif isinstance(no, list):
            for i, valor in enumerate(no):
                percorrer(valor, f"{caminho}[{i}]", campo, em_link)
        elif isinstance(no, str):
            vocabulario = em_link and campo in VOCABULARIO_LINK and (
                _NOME_CAMPO.fullmatch(no) is not None or no == "(outro)")
            permitido = no.startswith("{BASE}") or no in MARCADORES or campo in codigos or vocabulario
            if not permitido:
                problemas.append(caminho)
        elif no is None or isinstance(no, bool):
            return
        else:
            problemas.append(caminho)

    percorrer(objeto, "", None, False)
    return problemas


def _contar(valores) -> dict[str, int]:
    contagem: Counter = Counter()
    for valor in valores:
        contagem["(vazio)" if valor is None or valor == "" else str(valor)] += 1
    return dict(contagem.most_common())


def distribuicao(itens: list[dict], campo: str) -> dict[str, int]:
    return _contar(item.get(campo) for item in itens)


def extensao(nome: str | None) -> str | None:
    if not isinstance(nome, str) or "." not in nome:
        return None
    sufixo = nome.rsplit(".", 1)[1].lower()
    if not sufixo:
        return None
    return sufixo if sufixo in EXTENSOES_CONHECIDAS else "(outra)"


def valores_escalares(objeto) -> dict[str, set[str]]:
    resultado: dict[str, set[str]] = {}
    if not isinstance(objeto, dict):
        return resultado
    for campo, valor in objeto.items():
        if campo == "links" or valor is None or isinstance(valor, (dict, list)):
            continue
        resultado.setdefault(campo, set()).add(str(valor).strip())
    return resultado


def cruzar_com_acordos(itens: list[dict], acordos: list[tuple[int, str | None]]) -> list[dict]:
    achados = []
    for item in itens:
        for campo in sorted(valores_escalares(item)):
            for valor in sorted(valores_escalares(item)[campo]):
                if len(valor) < TAMANHO_MINIMO_ID_CRUZAMENTO:
                    continue
                for acordo_id, numero in acordos:
                    if numero is not None and valor == str(numero).strip():
                        casou = "agreement_number"
                    elif valor == str(acordo_id):
                        casou = "agreement_header_id"
                    else:
                        continue
                    achados.append({"campo": campo, "acordo_id": acordo_id, "casou_com": casou})
    return achados


def ler_acordos_do_piloto(banco: Path) -> tuple[list[tuple[int, str | None]], str]:
    uri = Path(banco).resolve().as_uri()
    consulta = "SELECT agreement_header_id, agreement_number FROM contratos ORDER BY agreement_header_id"

    def ler(parametros: str):
        con = sqlite3.connect(f"{uri}?{parametros}", uri=True)
        try:
            linhas = con.execute(consulta).fetchall()
        finally:
            con.close()
        return [(int(i), n) for i, n in linhas], parametros

    try:
        return ler("mode=ro")
    except sqlite3.OperationalError:
        return ler(MODO_IMMUTABLE)


def sha256_arquivo(caminho: Path) -> str | None:
    caminho = Path(caminho)
    if not caminho.is_file():
        return None
    digest = hashlib.sha256()
    with caminho.open("rb") as f:
        for bloco in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(bloco)
    return digest.hexdigest()


def hashes_do_banco(banco: Path) -> dict[str, str | None]:
    banco = Path(banco)
    return {"db": sha256_arquivo(banco), "wal": sha256_arquivo(Path(f"{banco}-wal"))}


def cpf_valido(digitos: str) -> bool:
    if not re.fullmatch(r"\d{11}", digitos) or len(set(digitos)) == 1:
        return False
    for tamanho in (9, 10):
        soma = sum(int(digitos[i]) * (tamanho + 1 - i) for i in range(tamanho))
        dv = (soma * 10) % 11 % 10
        if dv != int(digitos[tamanho]):
            return False
    return True


def procurar_vazamentos(texto: str, host_real: str | None) -> list[str]:
    motivos: list[str] = []
    if _CPF_PONTUADO.search(texto):
        motivos.append("CPF com pontuação")
    hexadecimais = [m.span() for m in _HEX_LONGO.finditer(texto)]
    for m in _CPF_SEM_PONTUACAO.finditer(texto):
        if any(ini <= m.start() and m.end() <= fim for ini, fim in hexadecimais):
            continue
        if cpf_valido(m.group()):
            motivos.append("CPF sem pontuação")
            break
    if _EMAIL.search(texto):
        motivos.append("e-mail")
    if host_real and host_real.lower() in texto.lower():
        motivos.append("host do Oracle")
    for m in _BASIC.finditer(texto):
        try:
            decodificado = base64.b64decode(m.group(1), validate=True)
        except ValueError:
            continue
        if b":" in decodificado:
            motivos.append("credencial Basic")
            break
    if _SENHA.search(texto):
        motivos.append("senha ou password com valor")
    return motivos


def _itens(dados) -> list[dict]:
    if not isinstance(dados, dict):
        return []
    itens = dados.get("items")
    if not isinstance(itens, list):
        return []
    return [i for i in itens if isinstance(i, dict)]


def _tem_mais(dados) -> bool:
    return isinstance(dados, dict) and bool(dados.get("hasMore"))


def _links(obj) -> list[dict]:
    if not isinstance(obj, dict):
        return []
    links = obj.get("links")
    if not isinstance(links, list):
        return []
    return [link for link in links if isinstance(link, dict)]


def _links_filho(obj, nome: str) -> list[dict]:
    return [link for link in _links(obj) if link.get("rel") == "child" and link.get("name") == nome]


def _href_rel(obj, rel: str) -> str | None:
    for link in _links(obj):
        if link.get("rel") == rel and isinstance(link.get("href"), str):
            return link["href"]
    return None


def _tem_enclosure(item: dict) -> bool:
    return any(link.get("rel") == "enclosure" for link in _links(item))


def _item_com_enclosure(itens: list[dict]) -> dict | None:
    return next((i for i in itens if _tem_enclosure(i)), None)


def _href_enclosure(item: dict) -> str | None:
    for link in _links(item):
        if link.get("rel") == "enclosure" and isinstance(link.get("href"), str):
            return link["href"]
    return None


def _campos(itens: list[dict]) -> list[str]:
    return sorted({chave for item in itens for chave in item if chave != "links"})


def _tem_valor(valor) -> bool:
    return valor is not None and str(valor).strip() != ""


def _versao(item) -> int:
    try:
        return int(item.get("MajorVersion"))
    except (TypeError, ValueError, AttributeError):
        return -1


def _item_atual(itens: list[dict]) -> dict | None:
    return max(itens, key=_versao) if itens else None


def _nome_arquivo_seguro(nome: str) -> bool:
    return _NOME_ARQUIVO.fullmatch(nome) is not None


def _nomes(lista) -> list[str]:
    nomes = []
    for x in lista or []:
        if isinstance(x, dict) and isinstance(x.get("name"), str):
            nomes.append(x["name"])
        elif isinstance(x, str):
            nomes.append(x)
    return nomes


def _e_recurso(no: dict) -> bool:
    atributos = no.get("attributes")
    acoes = no.get("actions")
    return ((isinstance(atributos, list) and any(isinstance(a, dict) and "name" in a for a in atributos))
            or (isinstance(acoes, list) and any(isinstance(a, dict) and "name" in a for a in acoes)))


def _achar_recursos(no, caminho: str = "", saida: list[dict] | None = None) -> list[dict]:
    if saida is None:
        saida = []
    if isinstance(no, dict):
        if _e_recurso(no):
            filhos = no.get("children")
            acoes = no.get("actions")
            saida.append({
                "caminho": caminho,
                "atributos": _nomes(no.get("attributes")),
                "filhos": list(filhos.keys()) if isinstance(filhos, dict) else _nomes(filhos),
                "acoes": [{"nome": a.get("name"), "parametros": _nomes(a.get("parameters"))}
                          for a in (acoes if isinstance(acoes, list) else []) if isinstance(a, dict)],
            })
        for chave, valor in no.items():
            _achar_recursos(valor, f"{caminho}.{chave}" if caminho else str(chave), saida)
    elif isinstance(no, list):
        for i, valor in enumerate(no):
            _achar_recursos(valor, f"{caminho}[{i}]", saida)
    return saida


def _acao_download(recursos: list[dict]) -> dict:
    for recurso in recursos:
        for acao in recurso["acoes"]:
            if acao["nome"] == NOME_ACAO:
                parametros = acao["parametros"]
                return {
                    "existe": True,
                    "parametros": parametros,
                    "travas_presentes": all(trava in parametros for trava in TRAVAS),
                    "currentVersion_presente": "currentVersion" in parametros,
                }
    return {"existe": False, "parametros": [], "travas_presentes": False, "currentVersion_presente": False}


def _e_pdf(dados: bytes) -> bool:
    return PDF_MAGICO in dados[:1024]


def _e_pdf_arquivo(caminho: Path) -> bool:
    with caminho.open("rb") as f:
        return _e_pdf(f.read(1024))


def _pdf_em_base64(no) -> bytes | None:
    if isinstance(no, dict):
        valores = list(no.values())
    elif isinstance(no, list):
        valores = no
    elif isinstance(no, str) and len(no) >= 8:
        try:
            decodificado = base64.b64decode(no, validate=True)
        except ValueError:
            return None
        return decodificado if _e_pdf(decodificado) else None
    else:
        return None
    for valor in valores:
        achado = _pdf_em_base64(valor)
        if achado is not None:
            return achado
    return None


def _pdf_da_resposta(resp: httpx.Response) -> bytes | None:
    if _e_pdf(resp.content):
        return resp.content
    try:
        corpo = json.loads(resp.content)
    except ValueError:
        return None
    return _pdf_em_base64(corpo)


def _formato_resposta(resp: httpx.Response) -> dict:
    formato: dict = {"http": resp.status_code, "content_type": resp.headers.get("content-type"),
                     "tamanho": len(resp.content)}
    try:
        corpo = json.loads(resp.content)
    except ValueError:
        return formato
    if isinstance(corpo, dict):
        formato["json_chaves"] = sorted(str(c) for c in corpo)
    else:
        formato["json_tipo"] = type(corpo).__name__
    return formato


def _nome_igual(item_termo: dict, item_contrato: dict) -> bool | None:
    campo = next((c for c in sorted(item_termo) if c.endswith("FileName") and c != "PCDFileName"), None)
    if campo is None or item_contrato.get("PCDFileName") is None:
        return None
    return item_termo.get(campo) == item_contrato.get("PCDFileName")


def _resumir_item(item: dict) -> dict:
    return {
        "Id": item.get("Id"),
        "ContractId": item.get("ContractId"),
        "MajorVersion": item.get("MajorVersion"),
        "BuyOrSell": item.get("BuyOrSell"),
        "StsCode": item.get("StsCode"),
        "extensao_PCDFileName": extensao(item.get("PCDFileName")),
        "campos": _campos([item]),
        "filhos_nos_links": [_vocabulario(link.get("name")) for link in _links(item)
                             if link.get("rel") == "child"],
    }


def _resumir_filho(coleta: dict) -> dict:
    itens = coleta["itens"]
    campos = _campos(itens)
    total = coleta["total"]
    return {
        "contagem": total if isinstance(total, int) else len(itens),
        "paginas_cortadas": coleta["cortadas"],
        "campos": campos,
        "distribuicoes": {c: distribuicao(itens, c) for c in sorted(CAMPOS_COM_DISTRIBUICAO) if c in campos},
        "links_do_item": resumo_links(_links(itens[0])) if itens else [],
        "com_enclosure": sum(1 for i in itens if _tem_enclosure(i)),
        "nomes_enclosure": sorted({_vocabulario(link.get("name")) for i in itens for link in _links(i)
                                   if link.get("rel") == "enclosure" and link.get("name")}),
    }


def _resumir_relacionados(itens: list[dict], acordos: list[tuple[int, str | None]]) -> dict:
    campos = _campos(itens)
    return {
        "contagem": len(itens),
        "campos": campos,
        "distribuicoes": {c: distribuicao(itens, c) for c in CAMPOS_RELACIONADO if c in campos},
        "casamentos": cruzar_com_acordos(itens, acordos),
    }


def _nomes_a_explorar(opcoes: "Opcoes") -> list[str]:
    extras = sorted(n for n in opcoes.filhos_extras if n not in FILHOS_EXPLORADOS)
    return [*FILHOS_EXPLORADOS, *extras]


def _banco_piloto(antes: dict, depois: dict, modo: str | None) -> dict:
    return {
        "hashes_antes": antes,
        "hashes_depois": depois,
        "igual": antes == depois,
        "modo": modo,
        "aviso": ("modo immutable=1: o -wal foi ignorado; acordos recentes podem faltar"
                  if modo == MODO_IMMUTABLE else None),
    }


def _gravar_privado(caminho: Path, dados: bytes) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(dados)


def _converter_json(valor):
    if isinstance(valor, Decimal):
        return str(valor)
    if isinstance(valor, Path):
        return str(valor)
    raise TypeError(f"{type(valor).__name__} não vai para o resumo: converta antes")


def _json(dados) -> str:
    return json.dumps(dados, ensure_ascii=False, indent=2, default=_converter_json)


class Chamador:
    def __init__(self, cliente: OracleClient, max_chamadas: int = 150):
        self.cliente = cliente
        self.max_chamadas = max_chamadas
        self.contagem = {"GET": 0, "POST_acao": 0, "download": 0, "recusadas": 0, "redirecionamentos": 0}
        cliente.ao_recusar = self._contar_recusa
        cliente.ao_redirecionar = self._contar_redirecionamento

    def _contar_recusa(self) -> None:
        self.contagem["recusadas"] += 1

    def _contar_redirecionamento(self) -> None:
        self.contagem["redirecionamentos"] += 1

    def _conferir(self, url: str, classe_erro: type[Exception] = UrlRecusada) -> None:
        recusada = False
        try:
            self.cliente.conferir_url(url)
        except OracleErro:
            recusada = True
        if recusada:
            self.contagem["recusadas"] += 1
            raise classe_erro(MENSAGEM_URL_RECUSADA)

    def _contar(self, tipo: str) -> None:
        gastas = self.contagem["GET"] + self.contagem["POST_acao"] + self.contagem["download"]
        if gastas >= self.max_chamadas:
            raise LimiteDeChamadas(f"limite de {self.max_chamadas} chamadas atingido")
        self.contagem[tipo] += 1

    async def get(self, url: str, params: dict | None = None) -> dict:
        self._conferir(url)
        self._contar("GET")
        return await self.cliente._get_json(url, params)

    async def baixar(self, url: str, destino: Path) -> int:
        self._conferir(url)
        self._contar("download")
        return await self.cliente.baixar_arquivo(url, destino)

    async def acao_download(self, url_item_termos: str, com_versao_atual: bool) -> httpx.Response:
        partes = urlsplit(url_item_termos)
        caminho = partes.path.rstrip("/") + f"/action/{NOME_ACAO}"
        url = urlunsplit((partes.scheme, partes.netloc, caminho, "", ""))
        self._conferir(url, AcaoRecusada)
        corpo = {"lockTerms": False, "regenerateContractTerms": False}
        if com_versao_atual:
            corpo["currentVersion"] = True
        self._contar("POST_acao")
        return await self.cliente._enviar(
            "POST", url,
            headers={"Content-Type": "application/vnd.oracle.adf.action+json", "Accept": "*/*"},
            content=json.dumps(corpo),
        )


@dataclass
class Opcoes:
    saida: Path
    banco: Path | None = None
    contratos: list[str] = field(default_factory=lambda: ["9902"])
    contratos_vinculo: list[str] = field(default_factory=lambda: ["9562"])
    amostra: int = 500
    max_chamadas: int = 150
    valores_de: frozenset[str] = frozenset()
    filhos_extras: frozenset[str] = frozenset()
    acordos_amostra: int = 10
    baixar: bool = True


class _Execucao:
    def __init__(self, cliente: OracleClient, opcoes: Opcoes, host_real: str | None):
        self.chamador = Chamador(cliente, opcoes.max_chamadas)
        self.base = cliente.base_url
        self.op = opcoes
        self.host_real = host_real
        self.saida = Path(opcoes.saida)
        self.gravadas: list[str] = []
        self.recusadas: list[dict] = []
        self.brutos: dict[str, dict] = {}
        self.primeiro: str | None = None
        self.campos_item: set[str] = set()
        self.sha_atual: str | None = None
        self.resumo: dict = {"opcoes": {
            "contratos": list(opcoes.contratos),
            "contratos_vinculo": list(opcoes.contratos_vinculo),
            "amostra": opcoes.amostra,
            "max_chamadas": opcoes.max_chamadas,
            "valores_de": sorted(opcoes.valores_de),
            "filhos_extras": sorted(opcoes.filhos_extras),
            "acordos_amostra": opcoes.acordos_amostra,
            "baixar": opcoes.baixar,
            "com_banco": opcoes.banco is not None,
        }}

    async def rodar(self) -> dict:
        self._preparar_saida()
        try:
            if await self._passo(self.passo_1_acesso):
                for passo in (self.passo_2_describe, self.passo_3_amostra, self.passo_4_contratos,
                              self.passo_5_documento_principal, self.passo_6_versao_anterior,
                              self.passo_7_vinculo):
                    await self._passo(passo)
        except LimiteDeChamadas:
            self.resumo["abortado"] = "limite de chamadas"
        self.resumo["chamadas"] = dict(self.chamador.contagem)
        return self._fechar()

    async def _passo(self, passo):
        try:
            return await passo()
        except LimiteDeChamadas:
            raise
        except Exception as e:
            tipo = type(e).__name__
            self.resumo.setdefault("erros_internos", []).append({"passo": passo.__name__, "tipo": tipo})
            if passo.__name__ == "passo_1_acesso":
                self.resumo.update(acesso="erro", erro={"tipo": tipo, "http": None})
            return False

    def _preparar_saida(self) -> None:
        for pasta in (self.saida, self.saida / "amostras", self.saida / "arquivos"):
            pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
        for antiga in (self.saida / "amostras").glob("*.json"):
            antiga.unlink()

    def _gravar_amostra(self, relativo: str, dados) -> None:
        problemas = conferir_esqueleto(dados)
        if problemas:
            self.recusadas.append({"arquivo": relativo, "caminhos": problemas})
            return
        _gravar_privado(self.saida / relativo, _json(dados).encode("utf-8"))
        self.gravadas.append(relativo)

    async def _coletar_filho(self, href: str) -> dict:
        itens: list[dict] = []
        pagina0 = None
        total = None
        offset = 0
        cortadas = False
        for _ in range(MAX_PAGINAS_POR_FILHO):
            dados = await self.chamador.get(href, {"limit": TAMANHO_PAGINA, "offset": offset})
            if pagina0 is None:
                pagina0 = dados
                total = dados.get("totalResults") if isinstance(dados, dict) else None
            lote = _itens(dados)
            itens.extend(lote)
            if not _tem_mais(dados) or not lote:
                break
            offset += len(lote)
        else:
            cortadas = _tem_mais(dados)
        return {"itens": itens, "pagina0": pagina0, "total": total, "cortadas": cortadas}

    async def _buscar_contrato(self, numero: str) -> list[dict]:
        dados = await self.chamador.get(f"{self.base}/contracts", {"q": f"ContractNumber='{numero}'"})
        return _itens(dados)

    async def passo_1_acesso(self) -> bool:
        try:
            lista = await self.chamador.get(f"{self.base}/contracts", {"limit": 1, "totalResults": "true"})
        except OracleAuthErro as e:
            self.resumo.update(acesso="negado", erro=erro_seguro(e), pendencias=[PENDENCIA_ACESSO])
            return False
        except ERROS_DE_PASSO as e:
            self.resumo.update(acesso="erro", erro=erro_seguro(e))
            return False
        itens = _itens(lista)
        total = lista.get("totalResults") if isinstance(lista, dict) else None
        self.resumo["total"] = total
        if total == 0 or not itens:
            self.resumo["acesso"] = "vazio"
            return False
        item = itens[0]
        self.campos_item = set(_campos([item]))
        self.resumo.update(
            acesso="ok",
            campos_item=sorted(self.campos_item),
            links_item=resumo_links(_links(item)),
            links_colecao=resumo_links(_links(lista)),
        )
        self._gravar_amostra("amostras/contracts-lista.json", esqueleto(lista))
        return True

    async def passo_2_describe(self) -> None:
        try:
            dados = await self.chamador.get(f"{self.base}/contracts/describe")
        except ERROS_DE_PASSO as e:
            self.resumo["describe"] = {"erro": erro_seguro(e)}
            return
        recursos = _achar_recursos(dados)
        descricao: dict = {
            "formato": "reconhecido" if recursos else "não reconhecido",
            "recursos": recursos,
            "acao_download": _acao_download(recursos),
        }
        if not recursos:
            descricao["chaves_topo"] = sorted(str(c) for c in dados) if isinstance(dados, dict) else []
        self.resumo["describe"] = descricao

    async def passo_3_amostra(self) -> None:
        presentes = self.campos_item
        campos = [c for c in CAMPOS_AMOSTRA if c in presentes]
        ausentes = [c for c in CAMPOS_AMOSTRA if c not in presentes]
        extras = sorted(c for c in self.op.valores_de if c in presentes and c not in campos)
        pedidos = campos + extras
        itens: list[dict] = []
        try:
            offset = 0
            while len(itens) < self.op.amostra:
                limite = min(TAMANHO_PAGINA, self.op.amostra - len(itens))
                params = {"limit": limite, "offset": offset, "onlyData": "true", "totalResults": "true"}
                if pedidos:
                    params["fields"] = ",".join(pedidos)
                pagina = await self.chamador.get(f"{self.base}/contracts", params)
                lote = _itens(pagina)[:limite]
                itens.extend(lote)
                offset += len(lote)
                if not lote or not _tem_mais(pagina):
                    break
        except ERROS_DE_PASSO as e:
            self.resumo["amostra"] = {"erro": erro_seguro(e), "campos_ausentes": ausentes}
            return
        n = len(itens)
        com_pcd = sum(1 for i in itens if _tem_valor(i.get("PCDFileName")))
        datas = sorted(i["LastUpdateDate"] for i in itens
                       if isinstance(i.get("LastUpdateDate"), str) and i["LastUpdateDate"])
        presentes_na_amostra = _campos(itens)
        self.resumo["amostra"] = {
            "n": n,
            "campos": pedidos,
            "campos_ausentes": ausentes,
            "distribuicoes": {c: distribuicao(itens, c)
                              for c in sorted(CAMPOS_COM_DISTRIBUICAO | self.op.valores_de)
                              if c in presentes_na_amostra},
            "pct_com_PCDFileName": round(100 * com_pcd / n, 1) if n else None,
            "extensoes_PCDFileName": _contar(extensao(i.get("PCDFileName")) for i in itens),
            "LastUpdateDate": {"min": datas[0] if datas else None, "max": datas[-1] if datas else None},
        }

    async def passo_4_contratos(self) -> None:
        contratos: dict = {}
        self.resumo["contratos"] = contratos
        for numero in self.op.contratos:
            try:
                contratos[numero] = await self._explorar_contrato(numero)
            except ERROS_DE_PASSO as e:
                contratos[numero] = {"erro": erro_seguro(e)}

    async def _explorar_contrato(self, numero: str) -> dict:
        itens = await self._buscar_contrato(numero)
        info: dict = {"itens": {"quantos": len(itens), "versoes": [_versao(i) for i in itens]}}
        atual = _item_atual(itens)
        if atual is None:
            return info
        primeiro = self.primeiro is None
        if primeiro:
            self.primeiro = numero
            self._gravar_amostra("amostras/contracts-item.json", esqueleto(atual))
        info.update(_resumir_item(atual))
        nomes = _nomes_a_explorar(self.op)
        com_link = {link.get("name") for link in _links(atual) if link.get("rel") == "child"}
        filhos: dict = {}
        brutos_filhos: dict[str, list[dict]] = {}
        for nome in nomes:
            ligacoes = [link for link in _links_filho(atual, nome) if isinstance(link.get("href"), str)]
            if not ligacoes:
                continue
            try:
                coleta = await self._coletar_filho(ligacoes[0]["href"])
            except ERROS_DE_PASSO as e:
                filhos[nome] = {"erro": erro_seguro(e)}
                continue
            filhos[nome] = _resumir_filho(coleta)
            brutos_filhos[nome] = coleta["itens"]
            if primeiro and _nome_arquivo_seguro(nome):
                self._gravar_amostra(f"amostras/contracts-filho-{nome}.json", esqueleto(coleta["pagina0"]))
        info["filhos"] = filhos
        info["filhos_nao_encontrados"] = [n for n in nomes if n not in com_link]
        self.brutos[numero] = {"item": atual, "filhos": brutos_filhos}
        return info

    async def passo_5_documento_principal(self) -> None:
        doc: dict = {}
        self.resumo["documento_principal"] = doc
        if self.primeiro is None:
            doc.update(via="nenhum", motivo="nenhum contrato com item")
            return
        if not self.op.baixar:
            doc.update(via="nenhum", motivo="--sem-download")
            return
        brutos = self.brutos[self.primeiro]
        item = brutos["item"]
        termos = brutos["filhos"].get("ContractTerms")
        if not termos:
            doc.update(via="nenhum", motivo="sem itens em ContractTerms (ou filho não lido)")
            return
        mv = _versao(item)
        termo = _item_com_enclosure(termos)
        if termo is not None:
            try:
                info = await self._baixar_pdf(_href_enclosure(termo), f"principal-v{mv}",
                                              extensao(item.get("PCDFileName")))
                doc.update(via="enclosure", **info, nome_igual_PCDFileName=_nome_igual(termo, item))
                self.sha_atual = info["sha256"]
                return
            except ERROS_DE_PASSO as e:
                doc["erro_enclosure"] = erro_seguro(e)
        await self._documento_pela_acao(doc, termos, item, mv)

    async def _baixar_pdf(self, href: str, nome_base: str, ext: str | None) -> dict:
        sufixo = f".{ext}" if ext in EXTENSOES_CONHECIDAS else ".bin"
        destino = self.saida / "arquivos" / f"{nome_base}{sufixo}"
        tamanho = await self.chamador.baixar(href, destino)
        return {
            "arquivo": f"arquivos/{destino.name}",
            "tamanho": tamanho,
            "pdf": _e_pdf_arquivo(destino),
            "sha256": sha256_arquivo(destino),
        }

    async def _documento_pela_acao(self, doc: dict, termos: list[dict], item: dict, mv: int) -> None:
        acao = self.resumo.get("describe", {}).get("acao_download") or {
            "travas_presentes": False, "currentVersion_presente": False}
        if not acao["travas_presentes"]:
            doc.update(via="nenhum", motivo="sem enclosure e a ação não lista as travas no describe")
            return
        termo_ref = _item_com_enclosure(termos) or termos[0]
        href_self = _href_rel(termo_ref, "self")
        if href_self is None:
            doc.update(via="nenhum", motivo="item de ContractTerms sem link self")
            return
        try:
            resp = await self.chamador.acao_download(href_self, com_versao_atual=acao["currentVersion_presente"])
        except ERROS_DE_PASSO as e:
            doc.update(via="nenhum", motivo="ação falhou", erro_acao=erro_seguro(e))
            return
        doc["acao_formato"] = _formato_resposta(resp)
        conteudo = _pdf_da_resposta(resp)
        if conteudo is None:
            doc.update(via="nenhum", motivo="resposta da ação sem PDF")
            return
        destino = self.saida / "arquivos" / f"principal-acao-v{mv}.pdf"
        _gravar_privado(destino, conteudo)
        sha = sha256_arquivo(destino)
        doc.update(via="acao", arquivo=f"arquivos/{destino.name}", tamanho=len(conteudo), pdf=True, sha256=sha,
                   nome_igual_PCDFileName=_nome_igual(termo_ref, item))
        self.sha_atual = sha

    async def passo_6_versao_anterior(self) -> None:
        v: dict = {}
        self.resumo["versao_anterior"] = v
        if self.primeiro is None:
            v.update(aplicavel=False, motivo="nenhum contrato com item")
            return
        item = self.brutos[self.primeiro]["item"]
        mv = _versao(item)
        if mv <= 1:
            v.update(aplicavel=False, motivo="versão 1: não há versão anterior")
            return
        v["aplicavel"] = True
        id_item = item.get("Id")
        if id_item is None:
            v.update(encontrada=False, motivo="item sem Id")
            return
        try:
            dados = await self.chamador.get(
                f"{self.base}/contracts",
                {"finder": f"ContractHeaderAltKey;Id={id_item},MajorVersion={mv - 1}"},
            )
        except ERROS_DE_PASSO as e:
            v.update(encontrada=False, erro=erro_seguro(e))
            return
        itens = _itens(dados)
        v["encontrada"] = bool(itens)
        if not itens:
            return
        anterior = itens[0]
        pcd_anterior = anterior.get("PCDFileName")
        pcd_atual = item.get("PCDFileName")
        v["extensao_PCDFileName"] = extensao(pcd_anterior)
        v["PCDFileName_igual_ao_atual"] = None if pcd_anterior is None or pcd_atual is None else pcd_anterior == pcd_atual
        if not self.op.baixar:
            v["documento"] = {"via": "nenhum", "motivo": "--sem-download"}
            return
        v["documento"] = await self._documento_anterior(anterior, mv - 1)
        sha_anterior = v["documento"].get("sha256")
        v["mesmo_sha256_do_atual"] = (None if sha_anterior is None or self.sha_atual is None
                                      else sha_anterior == self.sha_atual)

    async def _documento_anterior(self, anterior: dict, versao: int) -> dict:
        href_termos = next((link["href"] for link in _links_filho(anterior, "ContractTerms")
                            if isinstance(link.get("href"), str)), None)
        if href_termos is None:
            return {"via": "nenhum", "motivo": "sem link ContractTerms no item anterior"}
        try:
            coleta = await self._coletar_filho(href_termos)
        except ERROS_DE_PASSO as e:
            return {"via": "nenhum", "erro": erro_seguro(e)}
        termo = _item_com_enclosure(coleta["itens"])
        if termo is None:
            return {"via": "nenhum", "motivo": "sem enclosure no ContractTerms anterior"}
        try:
            info = await self._baixar_pdf(_href_enclosure(termo), f"principal-v{versao}",
                                          extensao(anterior.get("PCDFileName")))
        except ERROS_DE_PASSO as e:
            return {"via": "nenhum", "erro": erro_seguro(e)}
        return {"via": "enclosure", **info}

    async def passo_7_vinculo(self) -> None:
        vinculo: dict = {"relacionados": {}, "casamentos_no_item": {}}
        self.resumo["vinculo"] = vinculo
        banco = self.op.banco
        acordos: list[tuple[int, str | None]] = []
        modo: str | None = None
        antes = hashes_do_banco(banco) if banco is not None else None
        try:
            if banco is None:
                vinculo["cruzamento"] = {"feito": False, "motivo": "sem --banco"}
            else:
                try:
                    acordos, modo = ler_acordos_do_piloto(banco)
                    vinculo["cruzamento"] = {"feito": True, "acordos_no_banco": len(acordos)}
                except sqlite3.Error as e:
                    vinculo["cruzamento"] = {"feito": False, "motivo": "banco não lido", "erro": erro_seguro(e)}
            await self._relacionar(acordos, vinculo)
            if banco is not None and acordos and self.op.acordos_amostra > 0:
                await self._contract_documents(acordos, vinculo)
        finally:
            if banco is None:
                self.resumo["banco_piloto"] = {"motivo": "sem --banco"}
            else:
                self.resumo["banco_piloto"] = _banco_piloto(antes, hashes_do_banco(banco), modo)

    async def _relacionar(self, acordos, vinculo: dict) -> None:
        numeros = list(dict.fromkeys([*self.op.contratos, *self.op.contratos_vinculo]))
        for numero in numeros:
            try:
                item, itens_rel, motivo = await self._item_e_relacionados(numero)
            except ERROS_DE_PASSO as e:
                vinculo["relacionados"][numero] = {"erro": erro_seguro(e)}
                continue
            if item is None:
                vinculo["relacionados"][numero] = {"contagem": 0, "motivo": "contrato não encontrado"}
                continue
            resumo_rel = _resumir_relacionados(itens_rel, acordos)
            if motivo:
                resumo_rel["motivo"] = motivo
            vinculo["relacionados"][numero] = resumo_rel
            vinculo["casamentos_no_item"][numero] = cruzar_com_acordos([item], acordos)

    async def _item_e_relacionados(self, numero: str) -> tuple[dict | None, list[dict], str | None]:
        if numero in self.brutos:
            dados = self.brutos[numero]
            itens_rel = dados["filhos"].get("RelatedDocument")
            motivo = None if itens_rel is not None else "filho RelatedDocument não lido na exploração"
            return dados["item"], itens_rel or [], motivo
        atual = _item_atual(await self._buscar_contrato(numero))
        if atual is None:
            return None, [], None
        href = next((link["href"] for link in _links_filho(atual, "RelatedDocument")
                     if isinstance(link.get("href"), str)), None)
        if href is None:
            return atual, [], "sem filho RelatedDocument"
        coleta = await self._coletar_filho(href)
        return atual, coleta["itens"], None

    async def _contract_documents(self, acordos, vinculo: dict) -> None:
        casados = [c["acordo_id"] for rel in vinculo["relacionados"].values() for c in rel.get("casamentos", [])]
        casados += [c["acordo_id"] for lista in vinculo["casamentos_no_item"].values() for c in lista]
        referencia = casados[0] if casados else acordos[0][0]
        try:
            dados = await self.chamador.get(f"{self.base}/purchaseAgreements/{int(referencia)}")
        except ERROS_DE_PASSO as e:
            vinculo["acordo_referencia"] = {"acordo_id": referencia, "erro": erro_seguro(e)}
            return
        nomes = [_vocabulario(link.get("name")) for link in _links(dados) if link.get("rel") == "child"]
        vinculo["acordo_referencia"] = {"acordo_id": referencia, "filhos_nos_links": nomes}
        if "contractDocuments" not in nomes:
            vinculo["contractDocuments_dos_acordos"] = {"existe": False}
            return
        alvo: list[int] = []
        for acordo_id in casados:
            if acordo_id not in alvo:
                alvo.append(acordo_id)
        for acordo_id, _ in acordos:
            if len(alvo) >= self.op.acordos_amostra:
                break
            if acordo_id not in alvo:
                alvo.append(acordo_id)
        com_erro: dict[str, int] = {}
        com_itens = 0
        sem_itens = 0
        todos: list[dict] = []
        primeira_resposta = None
        for acordo_id in alvo:
            try:
                dados = await self.chamador.get(f"{self.base}/purchaseAgreements/{acordo_id}/child/contractDocuments")
            except ERROS_DE_PASSO as e:
                erro = erro_seguro(e)
                chave = f"HTTP {erro['http']}" if erro["http"] else erro["tipo"]
                com_erro[chave] = com_erro.get(chave, 0) + 1
                continue
            itens = _itens(dados)
            if itens:
                com_itens += 1
                todos.extend(itens)
                if primeira_resposta is None:
                    primeira_resposta = dados
            else:
                sem_itens += 1
        campos = _campos(todos)
        vinculo["contractDocuments_dos_acordos"] = {
            "existe": True,
            "acordos_no_banco": len(acordos),
            "consultados": len(alvo),
            "com_itens": com_itens,
            "sem_itens": sem_itens,
            "com_erro": com_erro,
            "campos": campos,
            "distribuicoes": {c: distribuicao(todos, c) for c in sorted(CAMPOS_COM_DISTRIBUICAO) if c in campos},
        }
        if primeira_resposta is not None:
            self._gravar_amostra("amostras/purchaseAgreements-contractDocuments.json", esqueleto(primeira_resposta))

    def _chaves_com_vazamento(self) -> list[str]:
        return [k for k in self.resumo if procurar_vazamentos(_json({k: self.resumo[k]}), self.host_real)]

    def _fechar(self) -> dict:
        r = self.resumo
        r["amostras_recusadas"] = self.recusadas
        r["vazamentos"] = []
        for relativo in list(self.gravadas):
            caminho = self.saida / relativo
            motivos = procurar_vazamentos(caminho.read_text(encoding="utf-8"), self.host_real)
            if motivos:
                r["vazamentos"].append({"arquivo": relativo, "motivos": motivos})
                caminho.unlink(missing_ok=True)
                self.gravadas.remove(relativo)
        r["amostras"] = list(self.gravadas)
        for nome, texto in (("resumo.json", _json(r)), ("resumo.md", _markdown(r))):
            caminho = self.saida / nome
            motivos = procurar_vazamentos(texto, self.host_real)
            if motivos:
                entrada = {"arquivo": nome, "motivos": motivos}
                if nome == "resumo.json":
                    entrada["chaves"] = self._chaves_com_vazamento()
                r["vazamentos"].append(entrada)
                caminho.unlink(missing_ok=True)
            else:
                _gravar_privado(caminho, texto.encode("utf-8"))
        return r


async def executar(cliente: OracleClient, opcoes: Opcoes, host_real: str | None = None) -> dict:
    return await _Execucao(cliente, opcoes, host_real).rodar()


def codigo_de_saida(resumo: dict) -> int:
    if resumo.get("erros_internos"):
        return 4
    if resumo.get("acesso") in ("negado", "erro", "vazio"):
        return 3
    if resumo.get("abortado") or resumo.get("vazamentos"):
        return 4
    return 0


def _texto(valor) -> str:
    if isinstance(valor, (dict, list)):
        return json.dumps(valor, ensure_ascii=False, default=_converter_json, sort_keys=True)
    return str(valor)


def _md_secao(titulo: str, dados: dict) -> list[str]:
    linhas = [f"## {titulo}"]
    for chave, valor in dados.items():
        if valor is None or valor in ([], {}):
            continue
        linhas.append(f"- {chave}: {_texto(valor)}")
    if len(linhas) == 1:
        linhas.append("- nenhum")
    return [*linhas, ""]


def _markdown(r: dict) -> str:
    linhas = ["# Descoberta da API de contratos (Oracle de teste)", "",
              "Gerado por `python -m app.descobrir_contratos` (só leitura). Valores de campo trocados pelo tipo: "
              "aqui só nomes, contagens, códigos de lista fechada e IDs.", ""]
    linhas += _md_secao("1. Acesso e total", {"acesso": r.get("acesso"), "total": r.get("total"),
                                                "erro": r.get("erro"), "pendencias": r.get("pendencias")})
    if "campos_item" in r:
        linhas += _md_secao("1b. Campos e links", {"campos_item": ", ".join(r["campos_item"]),
                                                    "links_item": r.get("links_item"),
                                                    "links_colecao": r.get("links_colecao")})
    if "describe" in r:
        d = r["describe"]
        linhas += _md_secao("2. Describe", {"erro": d.get("erro"), "formato": d.get("formato"),
                                             "chaves_topo": d.get("chaves_topo"),
                                             "acao_download": d.get("acao_download"),
                                             "recursos": [f"{x['caminho']}: filhos {len(x['filhos'])}, "
                                                          f"ações {[a['nome'] for a in x['acoes']]}"
                                                          for x in d.get("recursos", [])]})
    if "amostra" in r:
        linhas += _md_secao("3. Amostra", r["amostra"])
    for numero, info in r.get("contratos", {}).items():
        linhas += _md_secao(f"4. Contrato {numero}", {k: v for k, v in info.items() if k != "filhos"})
        if "filhos" in info:
            linhas += _md_secao(f"4b. Filhos do contrato {numero}", info["filhos"])
    for chave, titulo in (("documento_principal", "5. Documento principal"),
                          ("versao_anterior", "6. Versão anterior"),
                          ("vinculo", "7. Vínculo com os acordos"),
                          ("banco_piloto", "7b. Banco do piloto"),
                          ("chamadas", "8. Chamadas"),
                          ("amostras", "9. Amostras"),
                          ("amostras_recusadas", "9b. Amostras recusadas"),
                          ("erros_internos", "9c. Erros internos"),
                          ("vazamentos", "10. Vazamentos"),
                          ("opcoes", "Opções")):
        if chave in r:
            dados = r[chave] if isinstance(r[chave], dict) else {"itens": r[chave]}
            linhas += _md_secao(titulo, dados)
    if "abortado" in r:
        linhas += _md_secao("Abortado", {"motivo": r["abortado"]})
    return "\n".join(linhas) + "\n"


def _erro_curto(erro: dict | None) -> str:
    if not erro:
        return "erro"
    http = erro.get("http")
    return f"{erro.get('tipo')}" + (f" (HTTP {http})" if http else "")


def linhas_terminal(r: dict) -> list[str]:
    linhas: list[str] = []
    acesso = r.get("acesso")
    if acesso == "ok":
        linhas.append(f"Passo 1: acesso ok, total {r.get('total')}")
    elif acesso == "vazio":
        linhas.append("Passo 1: lista vazia")
    else:
        linhas.append(f"Passo 1: acesso {acesso} — {_erro_curto(r.get('erro'))}")
    if "describe" in r:
        d = r["describe"]
        if "erro" in d:
            linhas.append(f"Passo 2: erro — {_erro_curto(d['erro'])}")
        else:
            acao = d["acao_download"]
            linhas.append(f"Passo 2: {len(d['recursos'])} recurso(s); ação de download "
                          f"{'encontrada' if acao['existe'] else 'não encontrada'}; "
                          f"travas {'presentes' if acao['travas_presentes'] else 'ausentes'}")
    if "amostra" in r:
        a = r["amostra"]
        if "erro" in a:
            linhas.append(f"Passo 3: erro — {_erro_curto(a['erro'])}")
        else:
            linhas.append(f"Passo 3: amostra de {a['n']} itens")
    for numero, info in r.get("contratos", {}).items():
        if "erro" in info:
            linhas.append(f"Passo 4: contrato {numero} — erro {_erro_curto(info['erro'])}")
        elif "campos" not in info:
            linhas.append(f"Passo 4: contrato {numero} — não encontrado")
        else:
            linhas.append(f"Passo 4: contrato {numero} — {len(info.get('filhos', {}))} filhos explorados")
    if "documento_principal" in r:
        doc = r["documento_principal"]
        texto = f"Passo 5: documento principal via {doc.get('via')}"
        if doc.get("motivo"):
            texto += f" ({doc['motivo']})"
        linhas.append(texto)
    if "versao_anterior" in r:
        v = r["versao_anterior"]
        if not v.get("aplicavel"):
            linhas.append("Passo 6: versão anterior não aplicável")
        elif v.get("encontrada"):
            linhas.append(f"Passo 6: versão anterior encontrada; documento via {v.get('documento', {}).get('via')}")
        else:
            linhas.append("Passo 6: versão anterior não encontrada")
    if "vinculo" in r:
        vinc = r["vinculo"]
        casamentos = sum(len(x.get("casamentos", [])) for x in vinc.get("relacionados", {}).values())
        consultados = vinc.get("contractDocuments_dos_acordos", {}).get("consultados", 0)
        linhas.append(f"Passo 7: {len(vinc.get('relacionados', {}))} contrato(s) relacionado(s) lido(s), "
                      f"{casamentos} casamento(s) com acordos do piloto, {consultados} acordo(s) consultado(s)")
    chamadas = r.get("chamadas", {})
    if chamadas:
        linhas.append(f"Chamadas: GET {chamadas.get('GET', 0)}, ação {chamadas.get('POST_acao', 0)}, "
                      f"download {chamadas.get('download', 0)}, recusadas {chamadas.get('recusadas', 0)}")
    if r.get("abortado"):
        linhas.append(f"ABORTADO: {r['abortado']}")
    erros = r.get("erros_internos", [])
    if erros:
        linhas.append(f"Erros internos: {len(erros)} ({', '.join(e['passo'] for e in erros)})")
    linhas.append(f"Vazamentos: {len(r.get('vazamentos', []))}")
    return linhas


def _lista(texto: str) -> list[str]:
    return [s.strip() for s in texto.split(",") if s.strip()]


def _tipo_contratos(texto: str) -> list[str]:
    itens = _lista(texto)
    for item in itens:
        if not _NUMERO_CONTRATO.fullmatch(item):
            raise argparse.ArgumentTypeError(f"número de contrato inválido: {item!r}")
    return itens


def _tipo_filhos(texto: str) -> list[str]:
    itens = _lista(texto)
    for item in itens:
        if not _NOME_ARQUIVO.fullmatch(item):
            raise argparse.ArgumentTypeError(f"nome de filho inválido: {item!r} (só letras e números)")
    return itens


def _tipo_campos(texto: str) -> list[str]:
    itens = _lista(texto)
    for item in itens:
        if not _NOME_CAMPO.fullmatch(item):
            raise argparse.ArgumentTypeError(f"nome de campo inválido: {item!r}")
    return itens


def _tipo_inteiro(minimo: int, maximo: int):
    def converter(texto: str) -> int:
        try:
            valor = int(texto)
        except ValueError:
            raise argparse.ArgumentTypeError(f"esperado um número inteiro, veio {texto!r}")
        if not minimo <= valor <= maximo:
            raise argparse.ArgumentTypeError(f"deve estar entre {minimo} e {maximo}")
        return valor
    return converter


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m app.descobrir_contratos",
        description="Descoberta da API de contratos no Oracle de teste. SÓ LEITURA. Precisa de autorização do responsável.",
    )
    p.add_argument("--saida", default="data/descoberta", help="pasta de saída (dentro de backend/data)")
    p.add_argument("--banco", default="data/contratos.db", help="banco do piloto (abre só para leitura)")
    p.add_argument("--contratos", type=_tipo_contratos, default="9902", help="contratos explorados por completo")
    p.add_argument("--contratos-vinculo", type=_tipo_contratos, default="9562",
                   help="contratos só para o vínculo (item e RelatedDocument)")
    p.add_argument("--amostra", type=_tipo_inteiro(1, 2000), default=500, help="itens na amostra (1..2000)")
    p.add_argument("--max-chamadas", type=_tipo_inteiro(1, 10000), default=150, help="orçamento de chamadas")
    p.add_argument("--valores-de", type=_tipo_campos, default="", help="campos extras só na distribuição local")
    p.add_argument("--filhos", type=_tipo_filhos, default="", help="filhos extras a explorar")
    p.add_argument("--acordos-amostra", type=_tipo_inteiro(0, 100), default=10,
                   help="acordos consultados em child/contractDocuments (0..100)")
    p.add_argument("--sem-download", action="store_true", help="não baixa documentos")
    p.add_argument("--confirmo-leitura-no-oracle", action="store_true",
                   help="confirma a autorização para a leitura no Oracle de teste")
    return p


async def _rodar_com_cliente(cliente: OracleClient, opcoes: Opcoes, host_real: str | None) -> dict:
    async with cliente:
        return await executar(cliente, opcoes, host_real)


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)

    saida = Path(args.saida).resolve()
    if saida == DADOS_DIR or not saida.is_relative_to(DADOS_DIR):
        print(f"A saída precisa ficar dentro de {DADOS_DIR} (ex.: data/descoberta). Nada foi lido nem gravado.")
        return 2
    if not args.confirmo_leitura_no_oracle:
        print(MENSAGEM_OK)
        return 2

    try:
        settings = Settings()
    except ValidationError as e:
        campos = sorted({".".join(str(p) for p in erro["loc"]) for erro in e.errors()})
        print(f"Configuração inválida nos campos: {', '.join(campos)}. "
              "Corrija o valor e confira o arquivo de configuração (.env).")
        return 2
    except Exception as e:
        print(f"Configuração não lida: {type(e).__name__}")
        return 2
    banco = Path(args.banco).resolve()
    if not banco.is_file():
        print("Banco do piloto não encontrado: confira --banco (rode o comando de dentro de backend/).")
        return 2
    opcoes = Opcoes(
        saida=saida,
        banco=banco,
        contratos=args.contratos,
        contratos_vinculo=args.contratos_vinculo,
        amostra=args.amostra,
        max_chamadas=args.max_chamadas,
        valores_de=frozenset(args.valores_de),
        filhos_extras=frozenset(args.filhos),
        acordos_amostra=args.acordos_amostra,
        baixar=not args.sem_download,
    )
    host_real = urlsplit(settings.oracle_url_efetiva).hostname
    cliente = OracleClient.a_partir_de_settings(settings)
    try:
        resumo = asyncio.run(_rodar_com_cliente(cliente, opcoes, host_real))
    except Exception as e:
        print(f"Erro interno: {type(e).__name__}")
        return 4
    for linha in linhas_terminal(resumo):
        print(linha)
    if (saida / "resumo.md").exists():
        print(f"Resumo: {saida / 'resumo.md'}")
    else:
        print("Resumo não gravado: dado sensível encontrado (ver vazamentos).")
    return codigo_de_saida(resumo)


if __name__ == "__main__":
    raise SystemExit(main())
