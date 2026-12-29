from __future__ import annotations

import asyncio
import json
import logging
import os
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

CAMPOS_CONTRATO = [
    "AgreementHeaderId", "AgreementNumber", "ProcurementBU", "Supplier", "SupplierSite",
    "Status", "StatusCode", "StartDate", "EndDate", "AgreementAmount", "CurrencyCode",
    "ReleasedAmount", "Description", "RevisionNumber", "Buyer", "HasAttachmentsFlag",
    "LastUpdateDate",
]

MAX_TENTATIVAS_429 = 6
ESPERA_MAXIMA_429 = 60.0
LIMITE_DOWNLOAD_PADRAO = 100 * 1024 * 1024
_PORTA_PADRAO = {"http": 80, "https": 443}

MENSAGEM_URL_RECUSADA = "link para outro servidor ou sem https"
MENSAGEM_ACAO_RECUSADA = "requisição recusada: só GET e a ação de download com as travas desligadas"
NOME_ACAO_DOWNLOAD = "downloadContractTerms"
CHAVES_ACAO_DOWNLOAD = frozenset({"lockTerms", "regenerateContractTerms", "currentVersion"})

CAMPOS_CONTRATO_EC = [
    "ContractId", "Id", "MajorVersion", "ContractNumber", "BuyOrSell", "StsCode", "Status",
    "ContractTypeName", "OrgName", "Supplier", "SupplierId", "PartyName", "StartDate", "EndDate", "AgreedAmount",
    "EstimatedAmount", "CurrencyCode", "PCDFileName", "DocumentType", "LastUpdateDate",
]
FILHOS_DOCUMENTOS_EC = {
    "ContractDocuments": "contrato",
    "SupportingDocuments": "suporte",
    "UploadedRevisions": "revisao",
    "InternalSharedDocuments": "compartilhado",
    "ExternalSharedDocuments": "compartilhado",
}
CATEGORIA_PRINCIPAL_EC = "OKC_DOCUMENTS_PCD"


def _origem(url: str) -> tuple[str, str, int]:
    partes = urlsplit(url)
    esquema = (partes.scheme or "").lower()
    try:
        porta = partes.port
    except ValueError:
        porta = -1
    return esquema, (partes.hostname or "").lower(), porta or _PORTA_PADRAO.get(esquema, -1)


class OracleErro(Exception):
    def __init__(self, mensagem: str, status_code: int | None = None):
        super().__init__(mensagem)
        self.status_code = status_code


class OracleAuthErro(OracleErro):
    pass


class UrlRecusada(OracleErro):
    pass


class AcaoRecusada(OracleErro):
    pass


def _sem_chave_repetida(pares: list[tuple[str, Any]]) -> dict:
    chaves = [chave for chave, _ in pares]
    if len(chaves) != len(set(chaves)):
        raise ValueError("chave repetida no corpo")
    return dict(pares)


def acao_de_download_autorizada(request: httpx.Request) -> bool:
    url = request.url
    if not url.path.endswith(f"/action/{NOME_ACAO_DOWNLOAD}") or url.query or url.fragment:
        return False
    try:
        corpo = json.loads(request.content, object_pairs_hook=_sem_chave_repetida)
    except (ValueError, httpx.RequestNotRead, RecursionError):
        return False
    if not isinstance(corpo, dict) or not set(corpo) <= CHAVES_ACAO_DOWNLOAD:
        return False
    if corpo.get("lockTerms") is not False or corpo.get("regenerateContractTerms") is not False:
        return False
    return "currentVersion" not in corpo or isinstance(corpo["currentVersion"], bool)


def _flag_para_bool(valor: Any) -> bool:
    if isinstance(valor, bool):
        return valor
    if valor is None:
        return False
    return str(valor).strip().lower() in {"true", "y", "yes", "1", "s", "sim"}


def _decimal(valor: Any) -> Decimal | None:
    if valor is None or valor == "":
        return None
    return Decimal(str(valor))


def _int(valor: Any) -> int | None:
    if valor is None or valor == "":
        return None
    return int(valor)


def normalizar_contrato(item: dict) -> dict:
    return {
        "agreement_header_id": int(item["AgreementHeaderId"]),
        "agreement_number": item.get("AgreementNumber"),
        "procurement_bu": item.get("ProcurementBU"),
        "supplier": item.get("Supplier"),
        "supplier_cnpj": item.get("SupplierSite"),
        "status": item.get("Status"),
        "status_code": item.get("StatusCode"),
        "start_date": item.get("StartDate"),
        "end_date": item.get("EndDate"),
        "amount": _decimal(item.get("AgreementAmount")),
        "currency": item.get("CurrencyCode"),
        "released_amount": _decimal(item.get("ReleasedAmount")),
        "description": item.get("Description"),
        "revision_number": _int(item.get("RevisionNumber")),
        "buyer": item.get("Buyer"),
        "has_attachments": _flag_para_bool(item.get("HasAttachmentsFlag")),
        "oracle_last_update": item.get("LastUpdateDate"),
    }


def link_file_contents(item: dict) -> str | None:
    for link in item.get("links") or []:
        if link.get("rel") == "enclosure" and link.get("name") == "FileContents":
            return link.get("href")
    return None


def normalizar_anexo(item: dict, agreement_id: int) -> dict:
    return {
        "attached_document_id": int(item["AttachedDocumentId"]),
        "agreement_header_id": agreement_id,
        "file_name": item.get("FileName"),
        "datatype_code": item.get("DatatypeCode"),
        "content_type": item.get("UploadedFileContentType"),
        "file_length": _int(item.get("UploadedFileLength")),
        "category": item.get("CategoryName"),
        "oracle_creation_date": item.get("CreationDate"),
        "oracle_last_update": item.get("LastUpdateDate"),
        "file_contents_url": link_file_contents(item),
    }


def montar_q(filtros: dict | None) -> str | None:
    if not filtros:
        return None
    partes = []
    for campo, valor in filtros.items():
        if valor is None or valor == "":
            continue
        texto = str(valor).replace("'", "''")
        partes.append(f"{campo}='{texto}'")
    return ";".join(partes) or None


def montar_q_ec(filtros: dict | None, atualizado_desde: str | None = None) -> str | None:
    partes = []
    igualdades = montar_q(filtros)
    if igualdades:
        partes.append(igualdades)
    if atualizado_desde:
        texto = str(atualizado_desde).replace("'", "''")
        partes.append(f"LastUpdateDate>'{texto}'")
    return ";".join(partes) or None


def link_por_rel(item: dict, rel: str, name: str | None = None) -> str | None:
    for link in item.get("links") or []:
        if isinstance(link, dict) and link.get("rel") == rel and (name is None or link.get("name") == name):
            return link.get("href")
    return None


def normalizar_contrato_ec(item: dict) -> dict:
    return {
        "contract_id": _int(item.get("ContractId")),
        "id": _int(item.get("Id")),
        "versao": _int(item.get("MajorVersion")),
        "numero": item.get("ContractNumber"),
        "intencao": item.get("BuyOrSell"),
        "status_code": item.get("StsCode"),
        "status": item.get("Status"),
        "tipo": item.get("ContractTypeName"),
        "bu": item.get("OrgName"),
        "fornecedor": item.get("Supplier"),
        "fornecedor_id": _int(item.get("SupplierId")),
        "parte_principal": item.get("PartyName"),
        "inicio": item.get("StartDate"),
        "fim": item.get("EndDate"),
        "valor_acordado": _decimal(item.get("AgreedAmount")),
        "valor_estimado": _decimal(item.get("EstimatedAmount")),
        "moeda": item.get("CurrencyCode"),
        "pcd_nome": item.get("PCDFileName"),
        "tipo_documento": item.get("DocumentType"),
        "oracle_last_update": item.get("LastUpdateDate"),
        "href_item": link_por_rel(item, "self"),
    }


def _versao_ec(item: dict) -> int:
    try:
        return int(item.get("MajorVersion"))
    except (TypeError, ValueError):
        return -1


def versoes_atuais(itens: list[dict]) -> list[dict]:
    atuais: dict[str, dict] = {}
    for item in itens:
        numero = item.get("ContractNumber")
        if not numero:
            continue
        anterior = atuais.get(numero)
        if anterior is None or _versao_ec(item) >= _versao_ec(anterior):
            atuais[numero] = item
    return list(atuais.values())


def _categoria_ec(doc: dict, filho: str) -> str:
    if filho == "ContractDocuments":
        return "principal" if doc.get("CategoryName") == CATEGORIA_PRINCIPAL_EC else "contrato"
    if filho == "ContractTerms":
        return "principal" if link_por_rel(doc, "enclosure", "AttachedDocFile") else "contrato"
    return FILHOS_DOCUMENTOS_EC.get(filho, "outro")


def normalizar_documento_ec(doc: dict, filho: str) -> dict:
    if filho == "ContractTerms":
        url = link_por_rel(doc, "enclosure", "AttachedDocFile")
        nome = doc.get("AttachedDocumentFileName")
    else:
        url = link_por_rel(doc, "enclosure", "FileContents") if doc.get("DatatypeCode") == "FILE" else None
        nome = doc.get("FileName") or doc.get("UploadedFileName")
    return {
        "attached_document_id": _int(doc.get("AttachedDocumentId")),
        "filho": filho,
        "categoria": _categoria_ec(doc, filho),
        "categoria_oracle": doc.get("CategoryName"),
        "nome": nome,
        "datatype_code": doc.get("DatatypeCode"),
        "content_type": doc.get("UploadedFileContentType"),
        "tamanho": _int(doc.get("UploadedFileLength")),
        "criado": doc.get("CreationDate"),
        "atualizado": doc.get("LastUpdateDate"),
        "url_download": url,
    }


def normalizar_relacionado_ec(rel: dict) -> dict:
    return {
        "tipo_objeto": rel.get("JtotObject1Code"),
        "id_objeto": rel.get("RelatedObjPuid"),
        "relacao": rel.get("RelationshipCode"),
        "campos": sorted(chave for chave in rel if chave != "links"),
    }


class OracleClient:
    def __init__(
        self,
        base_url: str,
        usuario: str,
        senha: str,
        *,
        timeout: float = 60.0,
        max_tentativas: int = 3,
        backoff_base: float = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,
        exigir_https: bool = False,
        limite_download: int = LIMITE_DOWNLOAD_PADRAO,
    ):
        self.base_url = base_url.rstrip("/")
        self.exigir_https = exigir_https
        self.limite_download = limite_download
        self.max_tentativas = max_tentativas
        self.backoff_base = backoff_base
        self.aviso: Callable[[str], None] | None = None
        self.contagem_guarda: dict[str, int] = {"recusadas": 0, "redirecionamentos": 0}
        self.ao_recusar: Callable[[], None] | None = None
        self.ao_redirecionar: Callable[[], None] | None = None
        self._client = httpx.AsyncClient(
            auth=httpx.BasicAuth(usuario, senha),
            timeout=httpx.Timeout(timeout),
            transport=transport,
            headers={"Accept": "application/json"},
            follow_redirects=True,
            event_hooks={"request": [self._guarda_requisicao], "response": [self._guarda_resposta]},
        )

    @classmethod
    def a_partir_de_settings(cls, settings, transport=None) -> "OracleClient":
        usuario, senha = settings.oracle_credenciais
        return cls(
            settings.oracle_url_efetiva,
            usuario,
            senha,
            timeout=settings.oracle_timeout_segundos,
            max_tentativas=settings.oracle_max_tentativas,
            transport=transport,
            exigir_https=not settings.oracle_mock,
            limite_download=settings.max_download_mb * 1024 * 1024,
        )

    async def fechar(self) -> None:
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.fechar()

    async def _esperar(self, segundos: float) -> None:
        await asyncio.sleep(segundos)

    def _avisar(self, mensagem: str) -> None:
        log.warning("Oracle: %s", mensagem)
        if self.aviso:
            self.aviso(mensagem)

    def _backoff(self, tentativa: int) -> float:
        return self.backoff_base * (2 ** (tentativa - 1))

    def _espera_429(self, resp: httpx.Response, tentativa: int) -> float:
        valor = resp.headers.get("Retry-After")
        if valor:
            try:
                return min(float(valor), ESPERA_MAXIMA_429)
            except ValueError:
                pass
        return min(self._backoff(tentativa), ESPERA_MAXIMA_429)

    def conferir_url(self, url: str) -> None:
        esquema, host, porta = _origem(url)
        if self.exigir_https and esquema != "https":
            raise OracleErro("Endereço do Oracle sem https: recusado (as credenciais iriam sem criptografia).")
        if (esquema, host, porta) != _origem(self.base_url):
            raise OracleErro(
                f"Link aponta para outro servidor ({host or 'desconhecido'}), diferente do ORACLE_BASE_URL: recusado."
            )

    def _url_permitida(self, url: str) -> bool:
        try:
            self.conferir_url(url)
        except OracleErro:
            return False
        return True

    def _chamar_callback(self, callback: Callable[[], None] | None, evento: str) -> None:
        if callback is None:
            return
        try:
            callback()
        except Exception as e:
            log.warning("Oracle: callback de %s falhou (%s)", evento, type(e).__name__)

    def _recusar(self) -> None:
        self.contagem_guarda["recusadas"] += 1
        self._chamar_callback(self.ao_recusar, "recusa")

    async def _guarda_requisicao(self, request: httpx.Request) -> None:
        if not self._url_permitida(str(request.url)):
            self._recusar()
            raise UrlRecusada(MENSAGEM_URL_RECUSADA)
        if request.method == "GET" or (request.method == "POST" and acao_de_download_autorizada(request)):
            return
        self._recusar()
        raise AcaoRecusada(MENSAGEM_ACAO_RECUSADA)

    async def _guarda_resposta(self, response: httpx.Response) -> None:
        if response.has_redirect_location:
            self.contagem_guarda["redirecionamentos"] += 1
            self._chamar_callback(self.ao_redirecionar, "redirecionamento")

    async def _enviar(self, metodo: str, url: str, *, stream: bool = False, **kwargs) -> httpx.Response:
        tentativa_erro = 0
        tentativa_429 = 0
        while True:
            try:
                req = self._client.build_request(metodo, url, **kwargs)
                resp = await self._client.send(req, stream=stream)
            except httpx.InvalidURL:
                self._recusar()
                raise UrlRecusada(MENSAGEM_URL_RECUSADA) from None
            except httpx.TooManyRedirects:
                raise OracleErro("Oracle redirecionou demais: requisição interrompida.") from None
            except (httpx.TimeoutException, httpx.TransportError) as e:
                tentativa_erro += 1
                if tentativa_erro >= self.max_tentativas:
                    raise OracleErro(
                        f"Sem resposta do Oracle após {tentativa_erro} tentativas ({type(e).__name__})."
                    ) from e
                espera = self._backoff(tentativa_erro)
                self._avisar(f"{type(e).__name__}; nova tentativa em {espera:.1f}s")
                await self._esperar(espera)
                continue

            codigo = resp.status_code
            if codigo < 400:
                return resp

            if stream:
                await resp.aclose()

            if codigo == 429:
                tentativa_429 += 1
                if tentativa_429 >= MAX_TENTATIVAS_429:
                    raise OracleErro("Oracle continua limitando as requisições (HTTP 429).", codigo)
                espera = self._espera_429(resp, tentativa_429)
                self._avisar(f"HTTP 429 (limite de requisições); aguardando {espera:.1f}s")
                await self._esperar(espera)
                continue

            if codigo >= 500:
                tentativa_erro += 1
                if tentativa_erro >= self.max_tentativas:
                    raise OracleErro(
                        f"Oracle respondeu HTTP {codigo} após {tentativa_erro} tentativas.", codigo
                    )
                espera = self._backoff(tentativa_erro)
                self._avisar(f"HTTP {codigo}; nova tentativa em {espera:.1f}s")
                await self._esperar(espera)
                continue

            if codigo in (401, 403):
                raise OracleAuthErro(
                    "Oracle recusou as credenciais (HTTP %s). Confira ORACLE_USER e ORACLE_PASSWORD no .env."
                    % codigo,
                    codigo,
                )
            if codigo == 404:
                raise OracleErro("Recurso não encontrado no Oracle (HTTP 404). Confira ORACLE_BASE_URL.", codigo)
            raise OracleErro(f"Oracle respondeu HTTP {codigo}.", codigo)

    async def _get_json(self, url: str, params: dict | None = None) -> dict:
        resp = await self._enviar("GET", url, params=params)
        try:
            return json.loads(resp.text, parse_float=Decimal)
        except ValueError as e:
            raise OracleErro("Oracle devolveu uma resposta que não é JSON.") from e

    async def listar_contratos(self, offset: int = 0, limit: int = 100, filtros: dict | None = None) -> dict:
        params = {
            "limit": limit,
            "offset": offset,
            "totalResults": "true",
            "onlyData": "true",
            "orderBy": "AgreementHeaderId:asc",
            "fields": ",".join(CAMPOS_CONTRATO),
        }
        q = montar_q(filtros)
        if q:
            params["q"] = q
        return await self._get_json(f"{self.base_url}/purchaseAgreements", params)

    async def listar_anexos(self, agreement_id: int) -> list[dict]:
        url = f"{self.base_url}/purchaseAgreements/{int(agreement_id)}/child/attachments"
        anexos: list[dict] = []
        offset = 0
        while True:
            pagina = await self._get_json(url, {"limit": 100, "offset": offset})
            itens = pagina.get("items") or []
            anexos.extend(normalizar_anexo(i, int(agreement_id)) for i in itens)
            if not pagina.get("hasMore") or not itens:
                break
            offset += len(itens)
        return anexos

    async def listar_contratos_ec(self, offset: int = 0, limit: int = 100, filtros: dict | None = None,
                                  atualizado_desde: str | None = None) -> dict:
        params = {
            "limit": limit,
            "offset": offset,
            "totalResults": "true",
            "fields": ",".join(CAMPOS_CONTRATO_EC),
        }
        q = montar_q_ec(filtros, atualizado_desde)
        if q:
            params["q"] = q
        return await self._get_json(f"{self.base_url}/contracts", params)

    async def _colecao_ec(self, href: str, max_paginas: int = 50) -> list[dict]:
        itens: list[dict] = []
        offset = 0
        for _ in range(max_paginas):
            pagina = await self._get_json(href, {"limit": 100, "offset": offset})
            lote = pagina.get("items") or []
            itens.extend(lote)
            if not pagina.get("hasMore") or not lote:
                return itens
            offset += len(lote)
        raise OracleErro(f"Coleção de documentos grande demais (mais de {max_paginas} páginas).")

    async def listar_documentos_ec(self, item: dict) -> list[dict]:
        documentos: list[dict] = []
        for filho in [*FILHOS_DOCUMENTOS_EC, "ContractTerms"]:
            href = link_por_rel(item, "child", filho)
            if not href:
                continue
            for doc in await self._colecao_ec(href):
                documentos.append(normalizar_documento_ec(doc, filho))
        return documentos

    async def listar_relacionados_ec(self, item: dict) -> list[dict]:
        href = link_por_rel(item, "child", "RelatedDocument")
        if not href:
            return []
        return [normalizar_relacionado_ec(rel) for rel in await self._colecao_ec(href)]

    async def baixar_arquivo(self, url: str, destino: Path, tamanho_esperado: int | None = None) -> int:
        destino = Path(destino)
        limite_mb = self.limite_download // (1024 * 1024)
        if tamanho_esperado is not None and tamanho_esperado > self.limite_download:
            raise OracleErro(f"Arquivo de {tamanho_esperado} bytes passa do limite de {limite_mb} MB: não baixado.")
        destino.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporario = destino.with_name(destino.name + ".part")
        resp = await self._enviar("GET", url, stream=True, headers={"Accept": "application/octet-stream"})
        tamanho = 0
        try:
            fd = os.open(temporario, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                async for bloco in resp.aiter_bytes(64 * 1024):
                    tamanho += len(bloco)
                    if tamanho > self.limite_download:
                        raise OracleErro(f"Arquivo passa do limite de {limite_mb} MB: download interrompido.")
                    f.write(bloco)
        except OracleErro:
            temporario.unlink(missing_ok=True)
            raise
        except httpx.HTTPError as e:
            temporario.unlink(missing_ok=True)
            raise OracleErro(f"Download interrompido ({type(e).__name__}).") from e
        finally:
            await resp.aclose()

        if tamanho_esperado is not None and tamanho != tamanho_esperado:
            temporario.unlink(missing_ok=True)
            raise OracleErro(
                f"Tamanho do arquivo baixado ({tamanho} bytes) diferente do informado pelo Oracle "
                f"({tamanho_esperado} bytes)."
            )
        os.replace(temporario, destino)
        return tamanho

    async def testar_conexao(self) -> dict:
        pagina = await self.listar_contratos(offset=0, limit=1)
        return {"total_contratos": pagina.get("totalResults")}
