from __future__ import annotations

ORIGEM_CONTRATO = "contrato"
CATEGORIAS_DOCUMENTO = ("principal", "contrato", "suporte", "revisao", "compartilhado", "outro")


def dados_contrato_ec(normalizado: dict) -> dict:
    if normalizado.get("id") is None:
        raise ValueError("Contrato sem Id: não dá para gravar.")
    return {
        "agreement_header_id": normalizado["id"],
        "agreement_number": normalizado.get("numero"),
        "procurement_bu": normalizado.get("bu"),
        "supplier": normalizado.get("fornecedor"),
        "supplier_cnpj": None,
        "status": normalizado.get("status"),
        "status_code": normalizado.get("status_code"),
        "start_date": normalizado.get("inicio"),
        "end_date": normalizado.get("fim"),
        "amount": normalizado.get("valor_acordado"),
        "currency": normalizado.get("moeda"),
        "released_amount": None,
        "description": None,
        "revision_number": normalizado.get("versao"),
        "buyer": None,
        "has_attachments": False,
        "oracle_last_update": normalizado.get("oracle_last_update"),
        "origem": ORIGEM_CONTRATO,
        "contract_id": normalizado.get("contract_id"),
        "intencao": normalizado.get("intencao"),
        "tipo_contrato": normalizado.get("tipo"),
        "parte_principal": normalizado.get("parte_principal"),
        "fornecedor_id": normalizado.get("fornecedor_id"),
        "valor_estimado": normalizado.get("valor_estimado"),
        "pcd_nome": normalizado.get("pcd_nome"),
        "tipo_documento": normalizado.get("tipo_documento"),
        "href_item": normalizado.get("href_item"),
    }


def dados_documento_ec(normalizado: dict, contrato_id: int, versao: int | None) -> dict:
    if normalizado.get("attached_document_id") is None:
        raise ValueError("Documento sem AttachedDocumentId: não dá para gravar.")
    categoria = normalizado.get("categoria")
    if categoria not in CATEGORIAS_DOCUMENTO:
        raise ValueError("Categoria de documento desconhecida: não dá para gravar.")
    datatype_code = normalizado.get("datatype_code") or ("FILE" if normalizado.get("url_download") else None)
    return {
        "attached_document_id": normalizado["attached_document_id"],
        "agreement_header_id": contrato_id,
        "file_name": normalizado.get("nome"),
        "datatype_code": datatype_code,
        "content_type": normalizado.get("content_type"),
        "file_length": normalizado.get("tamanho"),
        "category": normalizado.get("categoria_oracle"),
        "oracle_creation_date": normalizado.get("criado"),
        "oracle_last_update": normalizado.get("atualizado"),
        "file_contents_url": normalizado.get("url_download"),
        "categoria": categoria,
        "filho": normalizado.get("filho"),
        "versao_contrato": versao,
    }
