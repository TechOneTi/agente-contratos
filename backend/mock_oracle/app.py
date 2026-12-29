from __future__ import annotations

import asyncio
import base64
import os
import re
import secrets
from collections import Counter

import pymupdf
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from mock_oracle import arquivos_ficticios as af

PREFIXO = "/fscmRestApi/resources/11.13.18.05"

PARAGRAFO_PADRAO = (
    "As partes acima qualificadas resolvem celebrar o presente instrumento, que se regerá pelas "
    "cláusulas e condições a seguir, as quais mutuamente aceitam e outorgam. Este documento é "
    "fictício e foi gerado automaticamente apenas para testes do sistema de análise de contratos."
)


def _pdf_texto(titulo: str, paginas: list[list[str]]) -> bytes:
    doc = pymupdf.open()
    for numero, paragrafos in enumerate(paginas, start=1):
        page = doc.new_page()
        texto = (f"{titulo}\n\n" if numero == 1 else "") + "\n\n".join(paragrafos)
        page.insert_textbox(pymupdf.Rect(60, 60, 540, 790), texto, fontsize=10, fontname="helv")
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def _pdf_escaneado(titulo: str) -> bytes:
    origem = pymupdf.open(stream=_pdf_texto(titulo, [[PARAGRAFO_PADRAO] * 4]), filetype="pdf")
    pix = origem[0].get_pixmap(dpi=60)
    origem.close()
    doc = pymupdf.open()
    for _ in range(2):
        page = doc.new_page()
        page.insert_image(page.rect, stream=pix.tobytes("png"))
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def _gerar_dados() -> tuple[list[dict], dict[int, list[dict]], dict[int, bytes]]:
    contratos = [
        {
            "AgreementHeaderId": 300000000001, "AgreementNumber": "MOCK-0001",
            "ProcurementBU": "BU Fictícia Sul", "Supplier": "Fornecedor Fictício Alfa Ltda",
            "SupplierSite": "00000000000191", "Status": "Open", "StatusCode": "OPEN",
            "StartDate": "2025-01-01", "EndDate": "2026-12-10", "AgreementAmount": 120000.50,
            "CurrencyCode": "BRL", "ReleasedAmount": 30000.25,
            "Description": "Serviços de manutenção predial (fictício)", "RevisionNumber": 1,
            "Buyer": "Comprador Fictício", "HasAttachmentsFlag": "true",
            "LastUpdateDate": "2025-06-01T10:00:00+00:00",
        },
        {
            "AgreementHeaderId": 300000000002, "AgreementNumber": "MOCK-0002",
            "ProcurementBU": "BU Fictícia Sul", "Supplier": "Fornecedor Fictício Beta S.A.",
            "SupplierSite": "00000000000272", "Status": "Open", "StatusCode": "OPEN",
            "StartDate": "2024-03-15", "EndDate": "2027-03-14", "AgreementAmount": 58000,
            "CurrencyCode": "BRL", "ReleasedAmount": 0,
            "Description": "Locação de equipamentos (fictício)", "RevisionNumber": 0,
            "Buyer": "Comprador Fictício", "HasAttachmentsFlag": "true",
            "LastUpdateDate": "2025-02-10T08:30:00+00:00",
        },
        {
            "AgreementHeaderId": 300000000003, "AgreementNumber": "MOCK-0003",
            "ProcurementBU": "BU Fictícia Norte", "Supplier": "Fornecedor Fictício Gama ME",
            "SupplierSite": "00000000000353", "Status": "On Hold", "StatusCode": "ON HOLD",
            "StartDate": "2025-07-01", "EndDate": "2026-06-30", "AgreementAmount": 9999.99,
            "CurrencyCode": "BRL", "ReleasedAmount": 1500.1,
            "Description": "Licenças de software (fictício)", "RevisionNumber": 2,
            "Buyer": "Comprador Fictício", "HasAttachmentsFlag": "true",
            "LastUpdateDate": "2025-08-20T14:00:00+00:00",
        },
        {
            "AgreementHeaderId": 300000000004, "AgreementNumber": "MOCK-0004",
            "ProcurementBU": "BU Fictícia Norte", "Supplier": "Fornecedor Fictício Delta Ltda",
            "SupplierSite": "00000000000434", "Status": "Open", "StatusCode": "OPEN",
            "StartDate": "2025-01-01", "EndDate": "2025-12-31", "AgreementAmount": 1000,
            "CurrencyCode": "BRL", "ReleasedAmount": 0,
            "Description": "Contrato sem anexos (fictício)", "RevisionNumber": 0,
            "Buyer": "Comprador Fictício", "HasAttachmentsFlag": "false",
            "LastUpdateDate": "2025-01-05T09:00:00+00:00",
        },
        {
            "AgreementHeaderId": 300000000005, "AgreementNumber": "MOCK-0005",
            "ProcurementBU": "BU Fictícia Sul", "Supplier": "Fornecedor Fictício Épsilon Ltda",
            "SupplierSite": "00000000000515", "Status": "Closed", "StatusCode": "CLOSED",
            "StartDate": "2023-01-01", "EndDate": "2025-01-01", "AgreementAmount": 75000,
            "CurrencyCode": "BRL", "ReleasedAmount": 75000,
            "Description": "Consultoria (fictício)", "RevisionNumber": 3,
            "Buyer": "Comprador Fictício", "HasAttachmentsFlag": "true",
            "LastUpdateDate": "2025-01-02T12:00:00+00:00",
        },
    ]

    arquivos: dict[int, bytes] = {
        400000000011: _pdf_texto("CONTRATO DE PRESTAÇÃO DE SERVIÇOS Nº MOCK-0001 (FICTÍCIO)", [
            [PARAGRAFO_PADRAO,
             "CLÁUSULA QUINTA - DO REAJUSTE. Os preços serão reajustados anualmente pela variação "
             "acumulada do IPCA/IBGE, contada a partir da data de assinatura deste contrato.",
             "CLÁUSULA SEXTA - DA VIGÊNCIA. Este contrato vigorará até 10/12/2026."],
            ["CLÁUSULA NONA - DA CONFIDENCIALIDADE. As partes manterão sigilo sobre todas as "
             "informações a que tiverem acesso em razão deste contrato.",
             "CLÁUSULA DÉCIMA - DA PROTEÇÃO DE DADOS. As partes cumprirão a Lei nº 13.709/2018 (LGPD) "
             "no tratamento de dados pessoais.", PARAGRAFO_PADRAO],
        ]),
        400000000012: _pdf_texto("PRIMEIRO TERMO ADITIVO AO CONTRATO MOCK-0001 (FICTÍCIO)", [
            [PARAGRAFO_PADRAO, "Fica prorrogada a vigência do contrato até 10/12/2026, mantidas as "
             "demais cláusulas."],
        ]),
        400000000021: _pdf_escaneado("CONTRATO MOCK-0002 (FICTÍCIO, ESCANEADO)"),
        400000000031: _pdf_texto("CONTRATO DE LICENCIAMENTO Nº MOCK-0003 (FICTÍCIO)", [
            [PARAGRAFO_PADRAO, "CLÁUSULA QUARTA - DO REAJUSTE. Reajuste anual pelo IGP-M/FGV.",
             PARAGRAFO_PADRAO],
        ]),
        400000000051: _pdf_texto("CONTRATO DE CONSULTORIA Nº MOCK-0005 (FICTÍCIO)", [
            [PARAGRAFO_PADRAO, "Os valores não sofrerão reajuste durante a vigência.", PARAGRAFO_PADRAO],
        ]),
    }

    def _anexo(doc_id: int, nome: str, criacao: str, categoria: str = "Contrato") -> dict:
        return {
            "AttachedDocumentId": doc_id, "FileName": nome, "DatatypeCode": "FILE",
            "UploadedFileContentType": "application/pdf", "UploadedFileLength": len(arquivos[doc_id]),
            "CategoryName": categoria, "CreationDate": criacao, "LastUpdateDate": criacao,
        }

    anexos = {
        300000000001: [
            _anexo(400000000011, "Contrato MOCK-0001.pdf", "2025-01-02T10:00:00+00:00"),
            _anexo(400000000012, "Aditivo 01 MOCK-0001.pdf", "2025-06-01T10:00:00+00:00", "Aditivo"),
        ],
        300000000002: [_anexo(400000000021, "Contrato MOCK-0002 escaneado.pdf", "2024-03-16T09:00:00+00:00")],
        300000000003: [
            _anexo(400000000031, "Contrato MOCK-0003.pdf", "2025-07-02T11:00:00+00:00"),
            {
                "AttachedDocumentId": 400000000032, "FileName": None, "DatatypeCode": "WEB_PAGE",
                "UploadedFileContentType": None, "UploadedFileLength": None,
                "CategoryName": "Referência", "CreationDate": "2025-07-03T11:00:00+00:00",
                "LastUpdateDate": "2025-07-03T11:00:00+00:00", "Url": "https://exemplo.invalid/pagina",
            },
        ],
        300000000004: [],
        300000000005: [_anexo(400000000051, "Contrato MOCK-0005.pdf", "2023-01-02T08:00:00+00:00")],
    }
    return contratos, anexos, arquivos


FILHOS_EC = ("ContractDocuments", "SupportingDocuments", "UploadedRevisions", "InternalSharedDocuments",
             "ExternalSharedDocuments", "ContractTerms", "RelatedDocument")
_IGUALDADE_EC = re.compile(r"([A-Za-z]+)='((?:[^']|'')*)'")


def _gerar_contratos_ec() -> tuple[list[dict], dict[int, bytes]]:
    arquivos: dict[int, bytes] = {}

    def documento(doc_id: int, nome: str, categoria: str, dados: bytes, criacao: str,
                  content_type: str = "application/pdf") -> dict:
        arquivos[doc_id] = dados
        return {
            "AttachedDocumentId": doc_id, "FileName": nome, "DatatypeCode": "FILE",
            "UploadedFileContentType": content_type, "UploadedFileLength": len(dados),
            "CategoryName": categoria, "CreationDate": criacao, "LastUpdateDate": criacao,
            "Title": nome, "Description": "Documento fictício (MOCK)",
        }

    def item(indice: int, numero: str, versao: int, sts: str, status: str, fornecedor: str,
             pcd_nome: str | None) -> dict:
        return {
            "ContractId": 100000 + indice, "Id": 300100000 + int(numero[-4:]), "MajorVersion": versao,
            "ContractNumber": numero, "BuyOrSell": "B", "StsCode": sts, "Status": status,
            "ContractTypeName": "Compra fictícia (MOCK)", "OrgName": "BU Fictícia Sul",
            "Supplier": fornecedor, "SupplierId": 900000 + indice, "PartyName": fornecedor,
            "StartDate": "2025-01-01", "EndDate": "2026-12-10", "AgreedAmount": 120000 + indice,
            "EstimatedAmount": 150000.75, "CurrencyCode": "BRL", "PCDFileName": pcd_nome,
            "DocumentType": "ECM_BUY", "LastUpdateDate": "2025-06-01T10:00:00+00:00",
        }

    fornecedor_alfa = "Fornecedor Fictício Alfa Ltda"
    contratos = [
        {
            "item": item(1, "MOCK-EC-0001", 1, "ACTIVE", "Ativo (fictício)", fornecedor_alfa, "MOCK-EC-0001-PCD.pdf"),
            "filhos": {
                "ContractDocuments": [
                    documento(500000000011, "MOCK-EC-0001-PCD.pdf", "OKC_DOCUMENTS_PCD", _pdf_texto(
                        "CONTRATO DE PRESTAÇÃO DE SERVIÇOS Nº MOCK-EC-0001 (FICTÍCIO)", [
                            [PARAGRAFO_PADRAO,
                             "CLÁUSULA QUINTA - DO REAJUSTE. Os preços serão reajustados anualmente pela variação "
                             "acumulada do IPCA/IBGE.",
                             "CLÁUSULA SEXTA - DA VIGÊNCIA. Este contrato vigorará até 10/12/2026."],
                            ["CLÁUSULA NONA - DA CONFIDENCIALIDADE. As partes manterão sigilo sobre as informações "
                             "recebidas em razão deste contrato.",
                             "CLÁUSULA DÉCIMA - DA PROTEÇÃO DE DADOS. As partes cumprirão a Lei nº 13.709/2018 (LGPD) "
                             "no tratamento de dados pessoais.", PARAGRAFO_PADRAO],
                        ]), "2025-01-02T10:00:00+00:00"),
                    documento(500000000012, "Anexo MOCK-EC-0001 (fictício).pdf", "MOCK_OUTRO_DOCUMENTO", _pdf_texto(
                        "ANEXO DE REFERÊNCIA DO MOCK-EC-0001 (FICTÍCIO)", [[PARAGRAFO_PADRAO]]),
                        "2025-02-01T10:00:00+00:00"),
                ],
                "SupportingDocuments": [
                    documento(500000000013, "Suporte MOCK-EC-0001.pdf", "OKC_DOCUMENTS_SUPPORTING_DOC", _pdf_texto(
                        "DOCUMENTO DE SUPORTE DO MOCK-EC-0001 (FICTÍCIO)", [[PARAGRAFO_PADRAO]]),
                        "2025-03-01T10:00:00+00:00"),
                ],
            },
        },
        {
            "item": item(2, "MOCK-EC-0002", 1, "ACTIVE", "Ativo (fictício)", "Fornecedor Fictício Beta S.A.",
                         "MOCK-EC-0002-PCD.pdf"),
            "filhos": {
                "ContractDocuments": [
                    documento(500000000021, "MOCK-EC-0002-PCD.pdf", "OKC_DOCUMENTS_PCD",
                              _pdf_escaneado("CONTRATO MOCK-EC-0002 (FICTÍCIO, ESCANEADO)"),
                              "2024-03-16T09:00:00+00:00"),
                ],
            },
        },
        {
            "item": item(3, "MOCK-EC-0003", 1, "EXPIRED", "Vencido (fictício)", "Fornecedor Fictício Gama ME", None),
            "filhos": {
                "SupportingDocuments": [
                    documento(500000000031, "Suporte MOCK-EC-0003.pdf", "OKC_DOCUMENTS_SUPPORTING_DOC", _pdf_texto(
                        "DOCUMENTO DE SUPORTE DO MOCK-EC-0003 (FICTÍCIO)", [[PARAGRAFO_PADRAO]]),
                        "2025-07-02T11:00:00+00:00"),
                ],
            },
        },
        {
            "item": item(4, "MOCK-EC-0004", 1, "CLOSED", "Encerrado (fictício)", "Fornecedor Fictício Delta Ltda",
                         "MOCK-EC-0004-V1.pdf"),
            "filhos": {
                "ContractDocuments": [
                    documento(500000000041, "MOCK-EC-0004-V1.pdf", "OKC_DOCUMENTS_PCD", _pdf_texto(
                        "CONTRATO MOCK-EC-0004, VERSÃO 1 (FICTÍCIO, ENCERRADO)", [[PARAGRAFO_PADRAO]]),
                        "2024-01-05T09:00:00+00:00"),
                ],
            },
        },
        {
            "item": item(5, "MOCK-EC-0004", 2, "ACTIVE", "Ativo (fictício)", "Fornecedor Fictício Delta Ltda",
                         "MOCK-EC-0004-V2.pdf"),
            "filhos": {
                "ContractDocuments": [
                    documento(500000000051, "MOCK-EC-0004-V2.pdf", "OKC_DOCUMENTS_PCD", _pdf_texto(
                        "CONTRATO MOCK-EC-0004, VERSÃO 2 (FICTÍCIO, ATIVO)", [[PARAGRAFO_PADRAO,
                                                                              "CLÁUSULA TERCEIRA - Versão 2 do "
                                                                              "contrato fictício."]]),
                        "2025-01-06T09:00:00+00:00"),
                ],
            },
        },
        {
            "item": item(6, "MOCK-EC-0005", 1, "ACTIVE", "Ativo (fictício)", "Fornecedor Fictício Épsilon Ltda",
                         "MOCK-EC-0005-PCD.pdf"),
            "filhos": {
                "ContractDocuments": [
                    documento(500000000061, "MOCK-EC-0005-PCD.pdf", "OKC_DOCUMENTS_PCD", _pdf_texto(
                        "CONTRATO DE CONSULTORIA Nº MOCK-EC-0005 (FICTÍCIO)", [
                            [PARAGRAFO_PADRAO, "Os valores não sofrerão reajuste durante a vigência.",
                             PARAGRAFO_PADRAO]]), "2023-01-02T08:00:00+00:00"),
                ],
                "RelatedDocument": [{
                    "JtotObject1Code": "MOCK_ACORDO", "RelatedObjPuid": "300000000001",
                    "RelationshipCode": "MOCK_RELACIONADO",
                }],
            },
        },
        {
            "item": item(7, "MOCK-EC-0006", 1, "ACTIVE", "Ativo (fictício)", "Fornecedor Fictício Zeta Ltda",
                         "MOCK-EC-0006-PCD.pdf"),
            "filhos": {
                "ContractDocuments": [
                    documento(500000000071, "MOCK-EC-0006-PCD.pdf", "OKC_DOCUMENTS_PCD", af.pdf_type3(),
                              "2025-01-02T10:00:00+00:00"),
                ],
                "SupportingDocuments": [
                    documento(500000000072, "MOCK-EC-0006 anexo 01.pdf", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.pdf_escaneado_boa_resolucao(), "2025-02-01T10:00:00+00:00"),
                    documento(500000000073, "MOCK-EC-0006 anexo 02.pdf", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.pdf_misto(), "2025-02-02T10:00:00+00:00"),
                    documento(500000000074, "MOCK-EC-0006 anexo 03.png", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.png_texto(), "2025-02-03T10:00:00+00:00", "image/png"),
                    documento(500000000075, "MOCK-EC-0006 anexo 04.jpg", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.jpeg_texto(), "2025-02-04T10:00:00+00:00", "image/jpeg"),
                    documento(500000000076, "MOCK-EC-0006 anexo 05.eml", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.eml_com_pdf(), "2025-02-05T10:00:00+00:00", "message/rfc822"),
                    documento(500000000077, "MOCK-EC-0006 anexo 06.docx", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.docx_texto(), "2025-02-06T10:00:00+00:00",
                              "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                    documento(500000000078, "MOCK-EC-0006 anexo 07.xlsx", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.xlsx_texto(), "2025-02-07T10:00:00+00:00",
                              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                    documento(500000000079, "MOCK-EC-0006 anexo 08.pptx", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.pptx_texto(), "2025-02-08T10:00:00+00:00",
                              "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
                    documento(500000000080, "MOCK-EC-0006 anexo 09.pdf", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.pdf_com_senha_usuario(), "2025-02-09T10:00:00+00:00"),
                    documento(500000000081, "MOCK-EC-0006 anexo 10.pdf", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              af.pdf_corrompido(), "2025-02-10T10:00:00+00:00"),
                ],
            },
        },
        {
            "item": item(8, "MOCK-EC-0007", 1, "ACTIVE", "Ativo (fictício)", "Fornecedor Fictício Eta Ltda",
                         "MOCK-EC-0007-PCD.pdf"),
            "filhos": {
                "ContractDocuments": [
                    documento(500000000091, "MOCK-EC-0007-PCD.pdf", "OKC_DOCUMENTS_PCD", _pdf_texto(
                        "CONTRATO DE SERVIÇOS Nº MOCK-EC-0007 (FICTÍCIO)", [[PARAGRAFO_PADRAO]]),
                        "2025-03-01T10:00:00+00:00"),
                ],
                "SupportingDocuments": [
                    documento(500000000092, "MOCK-EC-0007 imagem repetida.png", "OKC_DOCUMENTS_SUPPORTING_DOC",
                              arquivos[500000000074], "2025-03-02T10:00:00+00:00", "image/png"),
                ],
            },
        },
    ]
    return contratos, arquivos


def nova_versao_ec(app: FastAPI, numero: str) -> int:
    linhas = app.state.contratos_ec
    arquivos = app.state.arquivos_ec
    atuais = [linha for linha in linhas if linha["item"]["ContractNumber"] == numero]
    if not atuais:
        raise ValueError(f"Contrato simulado inexistente: {numero}")
    atual = max(atuais, key=lambda linha: linha["item"]["MajorVersion"])
    versao = atual["item"]["MajorVersion"] + 1
    doc_id = max(arquivos) + 1
    nome = f"{numero}-V{versao}-PCD.pdf"
    arquivos[doc_id] = _pdf_texto(f"CONTRATO {numero}, VERSÃO {versao} (FICTÍCIO, NOVA VERSÃO)", [
        [PARAGRAFO_PADRAO, "CLÁUSULA QUINTA - DO REAJUSTE. Reajuste anual pela variação do IPCA/IBGE na nova versão."],
    ])
    item = dict(atual["item"])
    item.update({
        "MajorVersion": versao, "PCDFileName": nome,
        "ContractId": max(linha["item"]["ContractId"] for linha in linhas) + 1,
        "LastUpdateDate": "2026-01-02T10:00:00+00:00",
    })
    documento_novo = {
        "AttachedDocumentId": doc_id, "FileName": nome, "DatatypeCode": "FILE",
        "UploadedFileContentType": "application/pdf", "UploadedFileLength": len(arquivos[doc_id]),
        "CategoryName": "OKC_DOCUMENTS_PCD", "CreationDate": "2026-01-02T10:00:00+00:00",
        "LastUpdateDate": "2026-01-02T10:00:00+00:00", "Title": nome, "Description": "Documento fictício (MOCK)",
    }
    linhas.append({
        "item": item, "uid": secrets.token_hex(20),
        "filhos": {"ContractDocuments": [documento_novo]},
    })
    return doc_id


def criar_app(atraso: float = 0.0, simular_falhas: bool = False) -> FastAPI:
    app = FastAPI(title="Oracle Fusion SIMULADO (mock)")
    contratos, anexos, arquivos = _gerar_dados()
    contratos_ec, arquivos_ec = _gerar_contratos_ec()
    for linha in contratos_ec:
        linha["uid"] = secrets.token_hex(20)
    app.state.contratos_ec = contratos_ec
    app.state.arquivos_ec = arquivos_ec
    app.state.ultimo_q_ec = None
    app.state.chamadas = Counter()
    falhas_pendentes = {"anexos_429": simular_falhas, "download_503": simular_falhas,
                        "ec_429": simular_falhas, "ec_503": simular_falhas}

    def _checar_auth(request: Request) -> None:
        cab = request.headers.get("authorization", "")
        if not cab.lower().startswith("basic "):
            raise HTTPException(401, "Não autenticado")
        try:
            usuario, _, senha = base64.b64decode(cab[6:]).decode().partition(":")
        except Exception:
            raise HTTPException(401, "Não autenticado")
        if not usuario or not senha:
            raise HTTPException(401, "Não autenticado")

    @app.get(PREFIXO + "/purchaseAgreements")
    def listar(request: Request, limit: int = 25, offset: int = 0):
        _checar_auth(request)
        app.state.chamadas["listar_contratos"] += 1
        fatia = contratos[offset: offset + limit]
        return {
            "items": fatia,
            "totalResults": len(contratos),
            "count": len(fatia),
            "hasMore": offset + limit < len(contratos),
            "limit": limit,
            "offset": offset,
        }

    @app.get(PREFIXO + "/purchaseAgreements/{agreement_id}/child/attachments")
    def listar_anexos(agreement_id: int, request: Request):
        _checar_auth(request)
        app.state.chamadas["listar_anexos"] += 1
        if agreement_id not in anexos:
            raise HTTPException(404, "Contrato não encontrado")
        if falhas_pendentes["anexos_429"] and agreement_id == 300000000003:
            falhas_pendentes["anexos_429"] = False
            return JSONResponse({"title": "Too Many Requests"}, status_code=429, headers={"Retry-After": "1"})
        base = str(request.base_url).rstrip("/") + PREFIXO
        itens = []
        for a in anexos[agreement_id]:
            item = dict(a)
            href_item = f"{base}/purchaseAgreements/{agreement_id}/child/attachments/{a['AttachedDocumentId']}"
            item["links"] = [
                {"rel": "self", "href": href_item, "name": "attachments", "kind": "item"},
                {"rel": "canonical", "href": href_item, "name": "attachments", "kind": "item"},
            ]
            if a["DatatypeCode"] == "FILE":
                item["links"].append({
                    "rel": "enclosure", "href": href_item + "/enclosure/FileContents",
                    "name": "FileContents", "kind": "other",
                })
            itens.append(item)
        return {"items": itens, "count": len(itens), "hasMore": False, "limit": 25, "offset": 0}

    @app.get(PREFIXO + "/purchaseAgreements/{agreement_id}/child/attachments/{doc_id}/enclosure/FileContents")
    async def baixar(agreement_id: int, doc_id: int, request: Request):
        _checar_auth(request)
        app.state.chamadas["download"] += 1
        app.state.chamadas[f"download_{doc_id}"] += 1
        if doc_id not in arquivos:
            raise HTTPException(404, "Arquivo não encontrado")
        if falhas_pendentes["download_503"] and doc_id == 400000000051:
            falhas_pendentes["download_503"] = False
            return JSONResponse({"title": "Service Unavailable"}, status_code=503)
        if atraso:
            await asyncio.sleep(atraso)
        return Response(arquivos[doc_id], media_type="application/octet-stream")

    def _base(request: Request) -> str:
        return str(request.base_url).rstrip("/") + PREFIXO

    def _contrato(uid: str) -> dict:
        for linha in contratos_ec:
            if linha["uid"] == uid:
                return linha
        raise HTTPException(404, "Contrato não encontrado")

    def _item_ec(linha: dict, base: str, com_links: bool = True) -> dict:
        dados = dict(linha["item"])
        if com_links:
            href = f"{base}/contracts/{linha['uid']}"
            dados["links"] = [
                {"rel": "self", "href": href, "name": "contracts", "kind": "item"},
                {"rel": "canonical", "href": href, "name": "contracts", "kind": "item"},
            ] + [
                {"rel": "child", "href": f"{href}/child/{filho}", "name": filho, "kind": "collection"}
                for filho in FILHOS_EC
            ] + [
                {"rel": "action", "href": f"{href}/action/downloadLatestContractDocument",
                 "name": "downloadLatestContractDocument", "kind": "action"},
            ]
        return dados

    def _recurso_filho(linha: dict, filho: str, indice: int, registro: dict, base: str) -> dict:
        dados = dict(registro)
        href_contrato = f"{base}/contracts/{linha['uid']}"
        ident = registro.get("AttachedDocumentId", indice)
        href = f"{href_contrato}/child/{filho}/{ident}"
        dados["links"] = [
            {"rel": "self", "href": href, "name": filho, "kind": "item"},
            {"rel": "canonical", "href": href, "name": filho, "kind": "item"},
            {"rel": "parent", "href": href_contrato, "name": "contracts", "kind": "item"},
        ]
        if registro.get("DatatypeCode") == "FILE":
            dados["links"] += [
                {"rel": "enclosure", "href": f"{href}/enclosure/FileContents", "name": "FileContents",
                 "kind": "other"},
                {"rel": "enclosure", "href": f"{href}/enclosure/FileWebImage", "name": "FileWebImage",
                 "kind": "other"},
            ]
        return dados

    @app.get(PREFIXO + "/contracts")
    def listar_contratos_ec(request: Request, limit: int = 25, offset: int = 0, onlyData: str = "false",
                            q: str | None = None):
        _checar_auth(request)
        app.state.chamadas["listar_contratos_ec"] += 1
        app.state.ultimo_q_ec = q
        linhas = contratos_ec
        for campo, valor in _IGUALDADE_EC.findall(q or ""):
            valor = valor.replace("''", "'")
            if campo == "ContractNumber":
                linhas = [linha for linha in linhas if linha["item"]["ContractNumber"] == valor]
            elif campo == "BuyOrSell":
                linhas = [linha for linha in linhas if linha["item"]["BuyOrSell"] == valor]
        fatia = linhas[offset: offset + limit]
        so_dados = onlyData.lower() == "true"
        itens = [_item_ec(linha, _base(request), com_links=not so_dados) for linha in fatia]
        return {
            "items": itens, "totalResults": len(linhas), "count": len(itens),
            "hasMore": offset + limit < len(linhas), "limit": limit, "offset": offset,
        }

    @app.get(PREFIXO + "/contracts/{uid}")
    def obter_contrato_ec(uid: str, request: Request):
        _checar_auth(request)
        return _item_ec(_contrato(uid), _base(request))

    @app.get(PREFIXO + "/contracts/{uid}/child/{filho}")
    def listar_filho_ec(uid: str, filho: str, request: Request, limit: int = 25, offset: int = 0):
        _checar_auth(request)
        linha = _contrato(uid)
        if filho not in FILHOS_EC:
            raise HTTPException(404, "Filho não encontrado")
        app.state.chamadas[f"filho_{filho}"] += 1
        if falhas_pendentes["ec_429"] and filho == "ContractDocuments" and linha["item"]["ContractNumber"] == (
                "MOCK-EC-0001"):
            falhas_pendentes["ec_429"] = False
            return JSONResponse({"title": "Too Many Requests"}, status_code=429, headers={"Retry-After": "1"})
        registros = linha["filhos"].get(filho, [])
        fatia = registros[offset: offset + limit]
        base = _base(request)
        itens = [_recurso_filho(linha, filho, offset + i, r, base) for i, r in enumerate(fatia)]
        return {
            "items": itens, "count": len(itens), "hasMore": offset + limit < len(registros),
            "limit": limit, "offset": offset,
        }

    @app.get(PREFIXO + "/contracts/{uid}/child/{filho}/{doc_id}/enclosure/FileContents")
    async def baixar_ec(uid: str, filho: str, doc_id: int, request: Request):
        _checar_auth(request)
        linha = _contrato(uid)
        app.state.chamadas["download_ec"] += 1
        documentos = linha["filhos"].get(filho, [])
        if doc_id not in arquivos_ec or not any(d["AttachedDocumentId"] == doc_id for d in documentos):
            raise HTTPException(404, "Arquivo não encontrado")
        if (falhas_pendentes["ec_503"] and linha["item"]["ContractNumber"] == "MOCK-EC-0002"
                and filho == "ContractDocuments"):
            falhas_pendentes["ec_503"] = False
            return JSONResponse({"title": "Service Unavailable"}, status_code=503)
        if atraso:
            await asyncio.sleep(atraso)
        return Response(arquivos_ec[doc_id], media_type="application/octet-stream")

    return app


app = criar_app(
    atraso=float(os.getenv("MOCK_ORACLE_ATRASO", "0.6")),
    simular_falhas=os.getenv("MOCK_ORACLE_FALHAS", "true").lower() == "true",
)
