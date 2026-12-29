import os
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError

from app import arquivar_acordos as arq
from app import db as db_mod
from app.arquivar_acordos import FalhaNaCopia, arquivar_acordos, main
from app.contratos_ec import CATEGORIAS_DOCUMENTO, ORIGEM_CONTRATO, dados_contrato_ec, dados_documento_ec
from app.db import init_db, sessao
from app.models import Analise, Anexo, Conferencia, Contrato
from app.oracle_client import normalizar_contrato_ec, normalizar_documento_ec

COLUNAS_NOVAS_CONTRATOS = [
    "origem", "contract_id", "intencao", "tipo_contrato", "parte_principal", "fornecedor_id",
    "valor_estimado", "pcd_nome", "tipo_documento", "href_item",
]
COLUNAS_NOVAS_ANEXOS = ["categoria", "filho", "versao_contrato"]

CARIMBO_FIXO = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
CARIMBO = "20261201-120000"

MARCA_NUMERO = "ACORDO-MARCA-7731"
MARCA_ARQUIVO = "ARQUIVO-MARCA-7731.pdf"
MARCA_FORNECEDOR = "FORNECEDOR-MARCA-7731 SA"


def item_contrato(**mudar) -> dict:
    item = {
        "ContractId": 900001, "Id": 800001, "MajorVersion": 3, "ContractNumber": "CT-TESTE-0001",
        "BuyOrSell": "BUY", "StsCode": "ACTIVE", "Status": "Ativo", "ContractTypeName": "Tipo Teste",
        "OrgName": "BU Teste", "Supplier": "Fornecedor Teste Ltda", "SupplierId": 700001,
        "PartyName": "Parte Teste", "StartDate": "2026-01-01", "EndDate": "2027-12-31",
        "AgreedAmount": "1234.56", "EstimatedAmount": "2000.10", "CurrencyCode": "BRL",
        "PCDFileName": "pcd-teste.pdf", "DocumentType": "Tipo Doc",
        "LastUpdateDate": "2026-02-01T10:00:00.000+00:00",
        "links": [{"rel": "self", "href": "https://oracle.test/fscmRestApi/resources/x/contracts/item-1"}],
    }
    item.update(mudar)
    return item


def normalizado_contrato(**mudar) -> dict:
    base = {
        "contract_id": 900001, "id": 800001, "versao": 3, "numero": "CT-TESTE-0001", "intencao": "BUY",
        "status_code": "ACTIVE", "status": "Ativo", "tipo": "Tipo Teste", "bu": "BU Teste",
        "fornecedor": "Fornecedor Teste Ltda", "fornecedor_id": 700001, "parte_principal": "Parte Teste",
        "inicio": "2026-01-01", "fim": "2027-12-31", "valor_acordado": Decimal("1234.56"),
        "valor_estimado": Decimal("2000.10"), "moeda": "BRL", "pcd_nome": "pcd-teste.pdf",
        "tipo_documento": "Tipo Doc", "oracle_last_update": "2026-02-01T10:00:00.000+00:00",
        "href_item": "https://oracle.test/fscmRestApi/resources/x/contracts/item-1",
    }
    base.update(mudar)
    return base


def normalizado_documento(**mudar) -> dict:
    base = {
        "attached_document_id": 600001, "filho": "ContractDocuments", "categoria": "principal",
        "categoria_oracle": "OKC_DOCUMENTS_PCD", "nome": "documento-teste.pdf", "datatype_code": "FILE",
        "content_type": "application/pdf", "tamanho": 2048, "criado": "2026-01-05T09:00:00.000+00:00",
        "atualizado": "2026-01-06T09:00:00.000+00:00",
        "url_download": "https://oracle.test/fscmRestApi/resources/x/contracts/item-1/enclosure/FileContents",
    }
    base.update(mudar)
    return base


def popular_acordos_e_contrato(db_file, pdf_dir) -> None:
    init_db(db_file)
    with sessao() as s:
        for n, agreement_id in enumerate((500001, 500002), start=1):
            s.add(Contrato(agreement_header_id=agreement_id, agreement_number=f"ACORDO-SINTETICO-{n}",
                           supplier=f"Fornecedor sintético {n}", amount=Decimal("100.50"), status="Ativo"))
            s.flush()
            s.add(Anexo(attached_document_id=600000 + n, agreement_header_id=agreement_id,
                        file_name=f"acordo-{n}.pdf", datatype_code="FILE", download_status="baixado"))
            s.add(Analise(agreement_header_id=agreement_id, indice_reajuste="IPCA", resumo="resumo sintético"))
            s.add(Conferencia(agreement_header_id=agreement_id, indice_reajuste="IPCA", observacao="sintético"))
        s.add(Contrato(agreement_header_id=700001, agreement_number="CT-SINTETICO-1", origem=ORIGEM_CONTRATO,
                       contract_id=900001, amount=Decimal("5000.00"), revision_number=2, has_attachments=True))
        s.flush()
        s.add(Anexo(attached_document_id=600003, agreement_header_id=700001, file_name="contrato.pdf",
                    datatype_code="FILE", download_status="baixado", categoria="principal",
                    filho="ContractDocuments", versao_contrato=2))
    for agreement_id in (500001, 500002, 700001):
        pasta = pdf_dir / str(agreement_id)
        pasta.mkdir()
        (pasta / f"doc-{agreement_id}.pdf").write_bytes(f"%PDF sintetico {agreement_id}".encode())
    db_mod._engine.dispose()


def contagens(db_file) -> dict:
    con = sqlite3.connect(db_file)
    try:
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("contratos", "anexos", "analises", "conferencias")}
    finally:
        con.close()


def arquivos_pdf(pdf_dir) -> dict:
    return {str(p.relative_to(pdf_dir)): p.read_bytes() for p in sorted(pdf_dir.rglob("*")) if p.is_file()}


@pytest.fixture
def area(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    popular_acordos_e_contrato(db_file, pdf_dir)
    return data_dir, db_file, pdf_dir


def test_banco_antigo_ganha_colunas_e_mantem_dados(tmp_path):
    data_dir = tmp_path / "antigo"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="A-1", supplier="F1", amount=Decimal("10.25"),
                       status="Ativo", revision_number=4))
        s.add(Contrato(agreement_header_id=2, agreement_number="A-2", supplier="F2", amount=Decimal("0.10")))
        s.flush()
        s.add(Anexo(attached_document_id=11, agreement_header_id=1, file_name="x.pdf", datatype_code="FILE"))
        s.add(Anexo(attached_document_id=12, agreement_header_id=1, file_name="y.pdf", datatype_code="FILE"))
        s.add(Anexo(attached_document_id=13, agreement_header_id=2, file_name="z.pdf", datatype_code="URL"))
        s.flush()
        s.add(Analise(agreement_header_id=1, indice_reajuste="IPCA", resumo="ok"))
        s.add(Conferencia(agreement_header_id=2, indice_reajuste="IGPM"))
    db_mod._engine.dispose()

    con = sqlite3.connect(db_file)
    for tabela, colunas in (("contratos", COLUNAS_NOVAS_CONTRATOS), ("anexos", COLUNAS_NOVAS_ANEXOS)):
        for coluna in colunas:
            con.execute(f'ALTER TABLE {tabela} DROP COLUMN {coluna}')
    con.commit()
    con.close()

    def fotografia():
        con = sqlite3.connect(db_file)
        try:
            return {
                "contratos": con.execute("SELECT agreement_header_id, agreement_number, supplier, amount, status, "
                                         "revision_number FROM contratos ORDER BY 1").fetchall(),
                "anexos": con.execute("SELECT attached_document_id, agreement_header_id, file_name, datatype_code "
                                      "FROM anexos ORDER BY 1").fetchall(),
                "analises": con.execute("SELECT agreement_header_id, indice_reajuste, resumo FROM analises").fetchall(),
                "conferencias": con.execute("SELECT agreement_header_id, indice_reajuste FROM conferencias").fetchall(),
            }
        finally:
            con.close()

    antes = fotografia()
    assert len(antes["contratos"]) == 2 and len(antes["anexos"]) == 3

    init_db(db_file)

    inspetor = inspect(db_mod._engine)
    colunas_contratos = {c["name"] for c in inspetor.get_columns("contratos")}
    colunas_anexos = {c["name"] for c in inspetor.get_columns("anexos")}
    assert set(COLUNAS_NOVAS_CONTRATOS) <= colunas_contratos
    assert set(COLUNAS_NOVAS_ANEXOS) <= colunas_anexos
    assert len(COLUNAS_NOVAS_CONTRATOS) + len(COLUNAS_NOVAS_ANEXOS) == 13

    assert fotografia() == antes
    assert contagens(db_file) == {"contratos": 2, "anexos": 3, "analises": 1, "conferencias": 1}
    with sessao() as s:
        contrato = s.get(Contrato, 1)
        assert contrato.amount == Decimal("10.25")
        assert contrato.origem is None
        assert s.get(Anexo, 11).categoria is None


def test_dados_contrato_ec_mapeia_todos_os_campos():
    dados = dados_contrato_ec(normalizado_contrato())
    assert dados == {
        "agreement_header_id": 800001,
        "agreement_number": "CT-TESTE-0001",
        "procurement_bu": "BU Teste",
        "supplier": "Fornecedor Teste Ltda",
        "supplier_cnpj": None,
        "status": "Ativo",
        "status_code": "ACTIVE",
        "start_date": "2026-01-01",
        "end_date": "2027-12-31",
        "amount": Decimal("1234.56"),
        "currency": "BRL",
        "released_amount": None,
        "description": None,
        "revision_number": 3,
        "buyer": None,
        "has_attachments": False,
        "oracle_last_update": "2026-02-01T10:00:00.000+00:00",
        "origem": "contrato",
        "contract_id": 900001,
        "intencao": "BUY",
        "tipo_contrato": "Tipo Teste",
        "parte_principal": "Parte Teste",
        "fornecedor_id": 700001,
        "valor_estimado": Decimal("2000.10"),
        "pcd_nome": "pcd-teste.pdf",
        "tipo_documento": "Tipo Doc",
        "href_item": "https://oracle.test/fscmRestApi/resources/x/contracts/item-1",
    }
    assert dados["origem"] == ORIGEM_CONTRATO == "contrato"
    assert dados["has_attachments"] is False
    assert isinstance(dados["amount"], Decimal) and isinstance(dados["valor_estimado"], Decimal)


def test_dados_contrato_ec_sem_id_recusa_sem_vazar():
    with pytest.raises(ValueError) as erro:
        dados_contrato_ec(normalizado_contrato(id=None))
    mensagem = str(erro.value)
    assert mensagem == "Contrato sem Id: não dá para gravar."
    assert "CT-TESTE-0001" not in mensagem
    assert "Fornecedor Teste Ltda" not in mensagem


def test_dados_documento_ec_mapeia_todos_os_campos():
    dados = dados_documento_ec(normalizado_documento(), contrato_id=800001, versao=3)
    assert dados == {
        "attached_document_id": 600001,
        "agreement_header_id": 800001,
        "file_name": "documento-teste.pdf",
        "datatype_code": "FILE",
        "content_type": "application/pdf",
        "file_length": 2048,
        "category": "OKC_DOCUMENTS_PCD",
        "oracle_creation_date": "2026-01-05T09:00:00.000+00:00",
        "oracle_last_update": "2026-01-06T09:00:00.000+00:00",
        "file_contents_url": "https://oracle.test/fscmRestApi/resources/x/contracts/item-1/enclosure/FileContents",
        "categoria": "principal",
        "filho": "ContractDocuments",
        "versao_contrato": 3,
    }


def test_dados_documento_ec_contract_terms_vira_file():
    com_url = dados_documento_ec(normalizado_documento(datatype_code=None, filho="ContractTerms"), 800001, 3)
    assert com_url["datatype_code"] == "FILE"
    sem_url = dados_documento_ec(normalizado_documento(datatype_code=None, url_download=None), 800001, 3)
    assert sem_url["datatype_code"] is None
    url = dados_documento_ec(normalizado_documento(datatype_code="URL"), 800001, 3)
    assert url["datatype_code"] == "URL"


def test_dados_documento_ec_recusa_sem_id_e_categoria_invalida():
    with pytest.raises(ValueError) as sem_id:
        dados_documento_ec(normalizado_documento(attached_document_id=None), 800001, 3)
    assert str(sem_id.value) == "Documento sem AttachedDocumentId: não dá para gravar."

    with pytest.raises(ValueError) as categoria:
        dados_documento_ec(normalizado_documento(categoria="xyz"), 800001, 3)
    assert str(categoria.value) == "Categoria de documento desconhecida: não dá para gravar."
    assert CATEGORIAS_DOCUMENTO == ("principal", "contrato", "suporte", "revisao", "compartilhado", "outro")


def test_contrato_ec_grava_e_le_pelo_modelo(tmp_path):
    init_db(tmp_path / "ec.db")
    contrato_norm = normalizar_contrato_ec(item_contrato())
    documento_norm = normalizar_documento_ec(
        {"AttachedDocumentId": 610001, "CategoryName": "OKC_DOCUMENTS_PCD", "DatatypeCode": "FILE",
         "FileName": "contrato-sintetico.pdf", "UploadedFileContentType": "application/pdf",
         "UploadedFileLength": 4096, "CreationDate": "2026-01-05T09:00:00.000+00:00",
         "LastUpdateDate": "2026-01-06T09:00:00.000+00:00",
         "links": [{"rel": "enclosure", "name": "FileContents", "href": "https://oracle.test/x/fc"}]},
        "ContractDocuments")
    with sessao() as s:
        s.add(Contrato(**dados_contrato_ec(contrato_norm)))
        s.flush()
        s.add(Anexo(**dados_documento_ec(documento_norm, contrato_id=800001, versao=3)))

    with sessao() as s:
        contrato = s.get(Contrato, 800001)
        assert contrato.origem == "contrato"
        assert contrato.contract_id == 900001
        assert contrato.agreement_number == "CT-TESTE-0001"
        assert contrato.amount == Decimal("1234.56")
        assert contrato.valor_estimado == Decimal("2000.10")
        assert contrato.revision_number == 3
        assert contrato.href_item == "https://oracle.test/fscmRestApi/resources/x/contracts/item-1"
        assert contrato.has_attachments is False
        anexo = s.get(Anexo, 610001)
        assert anexo.agreement_header_id == 800001
        assert anexo.categoria == "principal"
        assert anexo.filho == "ContractDocuments"
        assert anexo.versao_contrato == 3
        assert anexo.file_name == "contrato-sintetico.pdf"
        assert anexo.file_length == 4096
        assert anexo.datatype_code == "FILE"
        assert anexo.file_contents_url == "https://oracle.test/x/fc"


def test_arquivar_sem_confirmar_nao_muda_nada(area):
    data_dir, db_file, pdf_dir = area
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=False, agora=CARIMBO_FIXO)

    assert resultado["acordos"] == 2
    assert resultado["anexos"] == 2
    assert resultado["analises"] == 2
    assert resultado["conferencias"] == 2
    assert resultado["pastas_pdf"] == 2
    assert resultado["arquivado"] is False
    assert resultado["copia"] is None and resultado["pasta_pdfs"] is None
    assert not (data_dir / "backups").exists()
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_arquivar_confirmado_tira_acordos_e_guarda_copia(area):
    data_dir, db_file, pdf_dir = area
    antes_pdf = arquivos_pdf(pdf_dir)
    pastas_acordo = {p: antes_pdf[p] for p in antes_pdf if p.split(os.sep)[0] in ("500001", "500002")}
    assert len(pastas_acordo) == 2

    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    assert resultado["arquivado"] is True
    copia = data_dir / "backups" / f"acordos-piloto-{CARIMBO}.db"
    pasta_pdfs = data_dir / "backups" / f"acordos-piloto-{CARIMBO}-pdfs"
    assert resultado["copia"] == str(copia)
    assert resultado["pasta_pdfs"] == str(pasta_pdfs)

    assert contagens(db_file) == {"contratos": 1, "anexos": 1, "analises": 0, "conferencias": 0}
    with sessao() as s:
        assert [c.agreement_header_id for c in s.query(Contrato).all()] == [700001]
        assert [a.attached_document_id for a in s.query(Anexo).all()] == [600003]

    con = sqlite3.connect(copia)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert con.execute("SELECT COUNT(*) FROM contratos").fetchone()[0] == 3
    con.close()
    assert contagens(copia) == {"contratos": 3, "anexos": 3, "analises": 2, "conferencias": 2}

    for relativo, conteudo in pastas_acordo.items():
        assert (pasta_pdfs / relativo).read_bytes() == conteudo
    assert not (pdf_dir / "500001").exists() and not (pdf_dir / "500002").exists()
    assert (pdf_dir / "700001" / "doc-700001.pdf").is_file()

    assert (os.stat(copia).st_mode & 0o777) == 0o600
    assert (os.stat(data_dir / "backups").st_mode & 0o777) == 0o700
    assert (os.stat(pasta_pdfs).st_mode & 0o777) == 0o700


def test_arquivar_segunda_vez_nada_a_arquivar(area):
    data_dir, db_file, pdf_dir = area
    arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)
    copias_antes = sorted((data_dir / "backups").glob("*.db"))

    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True,
                                 agora=datetime(2026, 12, 1, 13, 0, 0, tzinfo=timezone.utc))

    assert resultado["acordos"] == 0
    assert resultado["arquivado"] is False
    assert sorted((data_dir / "backups").glob("*.db")) == copias_antes


def test_arquivar_copia_ruim_nao_apaga_nada(area, monkeypatch):
    data_dir, db_file, pdf_dir = area
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)
    monkeypatch.setattr(arq, "_conferir_copia", lambda copia, esperadas: "integrity_check não deu ok")

    with pytest.raises(FalhaNaCopia):
        arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    backups = data_dir / "backups"
    assert not list(backups.glob("acordos-piloto-*.db"))
    assert not (backups / f"acordos-piloto-{CARIMBO}-pdfs").exists()
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_arquivar_destino_existente_recusa(area, monkeypatch):
    data_dir, db_file, pdf_dir = area
    monkeypatch.setattr(arq, "_agora_utc", lambda: CARIMBO_FIXO)
    backups = data_dir / "backups"
    backups.mkdir(mode=0o700)
    (backups / f"acordos-piloto-{CARIMBO}.db").write_bytes(b"copia anterior")
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir),
                   "--porta", "0", "--confirmar"])

    assert codigo == 4
    assert (backups / f"acordos-piloto-{CARIMBO}.db").read_bytes() == b"copia anterior"
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_cli_recusa_backend_no_ar(area):
    data_dir, db_file, pdf_dir = area
    (data_dir / ".backend.lock").write_text(str(os.getpid()), encoding="utf-8")
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir),
                   "--confirmar", "--porta", "0"])

    assert codigo == 3
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf
    assert not (data_dir / "backups").exists()


def test_cli_recusa_area_proibida(tmp_path):
    data_dir = tmp_path / "projeto"
    (data_dir / "backend").mkdir(parents=True)
    db_file = data_dir / "contratos.db"
    db_file.write_bytes(b"")

    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(data_dir / "pdfs"),
                   "--confirmar", "--porta", "0"])

    assert codigo == 2


def test_cli_sem_banco(tmp_path):
    data_dir = tmp_path / "vazio"
    data_dir.mkdir()

    codigo = main(["--data-dir", str(data_dir), "--db", str(data_dir / "nao-existe.db"),
                   "--pdfs", str(data_dir / "pdfs"), "--porta", "0"])

    assert codigo == 1


def test_cli_saida_sem_dado_de_contrato(area, capsys):
    data_dir, db_file, pdf_dir = area
    with sessao() as s:
        s.get(Contrato, 500001).agreement_number = MARCA_NUMERO
        s.get(Contrato, 500001).supplier = MARCA_FORNECEDOR
        s.get(Anexo, 600001).file_name = MARCA_ARQUIVO
    db_mod._engine.dispose()

    argumentos = ["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir), "--porta", "0"]
    assert main(argumentos) == 0
    simulacao = capsys.readouterr().out
    assert main(argumentos + ["--confirmar"]) == 0
    execucao = capsys.readouterr().out

    for saida in (simulacao, execucao):
        assert MARCA_NUMERO not in saida
        assert MARCA_ARQUIVO not in saida
        assert MARCA_FORNECEDOR not in saida
        assert "500001" not in saida and "600001" not in saida
    assert "acordo" in simulacao.lower()
    assert "Arquivado" in execucao or "arquivado" in execucao.lower()


def test_compactar_falha_depois_do_apagado_sai_6_com_caminhos(area, capsys, monkeypatch):
    data_dir, db_file, pdf_dir = area
    monkeypatch.setattr(arq, "_agora_utc", lambda: CARIMBO_FIXO)

    def compactar_falha():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(arq, "compactar_banco", compactar_falha)
    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir),
                   "--porta", "0", "--confirmar"])

    saida = capsys.readouterr().out
    assert codigo == 6
    assert f"acordos-piloto-{CARIMBO}.db" in saida
    assert f"acordos-piloto-{CARIMBO}-pdfs" in saida
    assert "o banco não foi compactado (erro OperationalError)" in saida
    assert "500001" not in saida and "500002" not in saida

    assert contagens(db_file) == {"contratos": 1, "anexos": 1, "analises": 0, "conferencias": 0}
    copia = data_dir / "backups" / f"acordos-piloto-{CARIMBO}.db"
    assert copia.is_file()
    con = sqlite3.connect(copia)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        con.close()
    assert contagens(copia) == {"contratos": 3, "anexos": 3, "analises": 2, "conferencias": 2}


def test_sem_acordos_confirmado_so_compacta(tmp_path, capsys):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=700001, agreement_number="CT-SINTETICO-1", origem=ORIGEM_CONTRATO,
                       contract_id=900001, amount=Decimal("5000.00")))
    db_mod._engine.dispose()
    antes = contagens(db_file)

    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir),
                   "--porta", "0", "--confirmar"])

    saida = capsys.readouterr().out
    assert codigo == 0
    assert "Nada a arquivar: não há acordos no banco. Banco compactado." in saida
    assert contagens(db_file) == antes
    assert not (data_dir / "backups").exists()


def _cli(data_dir, db_file, pdf_dir, *extra) -> list[str]:
    return ["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir), "--porta", "0", *extra]


def _grava_banco_ilegivel(caminho, tipo) -> None:
    if tipo == "vazio":
        caminho.write_bytes(b"")
    elif tipo == "corrompido":
        caminho.write_bytes(b"isto nao e um banco sqlite " * 200)
    else:
        con = sqlite3.connect(caminho)
        con.execute("CREATE TABLE outra (x INTEGER)")
        con.commit()
        con.close()


@pytest.mark.parametrize("tipo", ["vazio", "corrompido", "sqlite_sem_tabelas"])
def test_item1_banco_ilegivel_sai_1_e_nao_altera_o_arquivo(tmp_path, capsys, tipo):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    db_file = data_dir / "contratos.db"
    _grava_banco_ilegivel(db_file, tipo)
    antes = db_file.read_bytes()

    for extra in ([], ["--confirmar"]):
        codigo = main(_cli(data_dir, db_file, pdf_dir, *extra))
        saida = capsys.readouterr().out
        assert codigo == 1
        assert "Recusado: banco ilegível (erro " in saida
        assert saida.count("Nada foi alterado.") == 1
        assert not (data_dir / "backups").exists()

    assert db_file.read_bytes() == antes, "o arquivo ilegível foi alterado"


def test_item2_backups_como_arquivo_sai_4_com_motivo(area, capsys):
    data_dir, db_file, pdf_dir = area
    (data_dir / "backups").write_text("arquivo no lugar da pasta", encoding="utf-8")
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    codigo = main(_cli(data_dir, db_file, pdf_dir, "--confirmar"))

    saida = capsys.readouterr().out
    assert codigo == 4
    assert "não deu para criar a pasta de arquivamento (erro FileExistsError)" in saida
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_item2_pasta_dos_pdfs_falha_depois_da_copia_sai_4(area, capsys, monkeypatch):
    data_dir, db_file, pdf_dir = area
    monkeypatch.setattr(arq, "_agora_utc", lambda: CARIMBO_FIXO)
    criar_real = arq.criar_pasta_protegida

    def criar_sem_pasta_de_pdfs(pasta):
        if pasta.name.endswith("-pdfs"):
            raise PermissionError(13, "Permissão negada")
        return criar_real(pasta)

    monkeypatch.setattr(arq, "criar_pasta_protegida", criar_sem_pasta_de_pdfs)
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    codigo = main(_cli(data_dir, db_file, pdf_dir, "--confirmar"))

    saida = capsys.readouterr().out
    assert codigo == 4
    assert "não deu para criar a pasta de arquivamento dos PDFs (erro PermissionError)" in saida
    assert "Nada foi apagado do banco nem movido; a cópia continua em backups/" in saida
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf
    assert (data_dir / "backups" / f"acordos-piloto-{CARIMBO}.db").is_file()


def test_item3_init_db_falha_depois_da_copia_sai_4_e_guarda_a_copia(area, capsys, monkeypatch):
    data_dir, db_file, pdf_dir = area
    monkeypatch.setattr(arq, "_agora_utc", lambda: CARIMBO_FIXO)

    def init_falha(_caminho):
        raise SQLAlchemyError("falha de teste")

    monkeypatch.setattr(arq, "init_db", init_falha)
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    codigo = main(_cli(data_dir, db_file, pdf_dir, "--confirmar"))

    saida = capsys.readouterr().out
    assert codigo == 4
    assert "erro SQLAlchemyError ao preparar o banco; nada foi apagado e a cópia continua em backups/" in saida
    assert "Traceback" not in saida
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf
    copia = data_dir / "backups" / f"acordos-piloto-{CARIMBO}.db"
    assert contagens(copia) == {"contratos": 3, "anexos": 3, "analises": 2, "conferencias": 2}


def test_item4_sem_acordos_init_db_falha_sai_4_sem_falar_de_copia(tmp_path, capsys, monkeypatch):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=700001, agreement_number="CT-E4-EC", origem=ORIGEM_CONTRATO,
                       contract_id=900001, amount=Decimal("5000.00")))
    db_mod._engine.dispose()
    antes_banco = contagens(db_file)

    def init_falha(_caminho):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(arq, "init_db", init_falha)
    codigo = main(_cli(data_dir, db_file, pdf_dir, "--confirmar"))

    saida = capsys.readouterr().out
    assert codigo == 4
    assert "erro OperationalError ao preparar o banco; nada foi apagado" in saida
    assert "cópia" not in saida
    assert not (data_dir / "backups").exists()
    assert contagens(db_file) == antes_banco
