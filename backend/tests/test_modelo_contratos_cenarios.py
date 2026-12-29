import hashlib
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app import arquivar_acordos as arq
from app import db as db_mod
from app.arquivar_acordos import FalhaNaCopia, FalhaNoArquivamento, arquivar_acordos, main
from app.contratos_ec import dados_contrato_ec, dados_documento_ec
from app.db import init_db, sessao
from app.models import Analise, Anexo, Conferencia, Contrato
from app.oracle_client import normalizar_contrato_ec, normalizar_documento_ec

CARIMBO_FIXO = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
CARIMBO = "20261201-120000"
COLUNAS_NOVAS_CONTRATOS = [
    "origem", "contract_id", "intencao", "tipo_contrato", "parte_principal", "fornecedor_id",
    "valor_estimado", "pcd_nome", "tipo_documento", "href_item",
]
COLUNAS_NOVAS_ANEXOS = ["categoria", "filho", "versao_contrato"]

MARCA_FORN_ACENTO = "Fornecedor Ação Ñandú Ltda MARCA-EXTRA"
MARCA_NUMERO = "ACORDO-EXTRA-9913"
MARCA_ARQUIVO = "ARQUIVO-EXTRA-9913.pdf"


def criar_acordos(db_file, pdf_dir, ids_acordo=(500001, 500002), com_contrato=True) -> None:
    init_db(db_file)
    with sessao() as s:
        for n, agreement_id in enumerate(ids_acordo, start=1):
            s.add(Contrato(agreement_header_id=agreement_id, agreement_number=f"ACORDO-SINT-{n}",
                           supplier=f"Fornecedor sintético {n}", amount=Decimal("10.00"), status="Ativo"))
            s.flush()
            s.add(Anexo(attached_document_id=800000 + agreement_id, agreement_header_id=agreement_id,
                        file_name=f"acordo-{n}.pdf", datatype_code="FILE", download_status="baixado"))
            s.add(Analise(agreement_header_id=agreement_id, indice_reajuste="IPCA", resumo="sintético"))
            s.add(Conferencia(agreement_header_id=agreement_id, indice_reajuste="IPCA", observacao="sintético"))
        if com_contrato:
            s.add(Contrato(agreement_header_id=700001, agreement_number="CT-SINT-EC", origem="contrato",
                           contract_id=900001, amount=Decimal("5000.00"), revision_number=2))
            s.flush()
            s.add(Anexo(attached_document_id=600003, agreement_header_id=700001, file_name="contrato.pdf",
                        datatype_code="FILE", download_status="baixado", categoria="principal",
                        filho="ContractDocuments", versao_contrato=2))
    for agreement_id in list(ids_acordo) + ([700001] if com_contrato else []):
        pasta = pdf_dir / str(agreement_id)
        pasta.mkdir(parents=True, exist_ok=True)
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
    if not pdf_dir.exists():
        return {}
    return {str(p.relative_to(pdf_dir)): p.read_bytes() for p in sorted(pdf_dir.rglob("*")) if p.is_file()}


def sha256(caminho) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


@pytest.fixture
def area(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    criar_acordos(db_file, pdf_dir)
    return data_dir, db_file, pdf_dir


def argumentos(data_dir, db_file, pdf_dir, *extra) -> list[str]:
    return ["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir), "--porta", "0", *extra]


def test_falha_real_no_apagado_desfaz_tudo_e_devolve_pdfs(area, capsys):
    data_dir, db_file, pdf_dir = area
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)
    con = sqlite3.connect(db_file)
    con.execute("CREATE TRIGGER trava_teste BEFORE DELETE ON contratos WHEN OLD.origem IS NULL "
                "BEGIN SELECT RAISE(ABORT, 'bloqueado de teste'); END")
    con.commit()
    con.close()
    db_mod._engine.dispose()

    with pytest.raises(FalhaNoArquivamento):
        arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    assert contagens(db_file) == antes_banco, "rollback não desfez os apagados de análises/conferências/anexos"
    assert arquivos_pdf(pdf_dir) == antes_pdf, "as pastas de PDF não voltaram ao lugar"
    copia = data_dir / "backups" / f"acordos-piloto-{CARIMBO}.db"
    assert copia.is_file(), "a cópia deveria ficar no disco como salvaguarda"
    assert contagens(copia) == {"contratos": 3, "anexos": 3, "analises": 2, "conferencias": 2}


def test_main_codigo_5_quando_apagado_falha_sem_vazar_dado(area, capsys, monkeypatch):
    data_dir, db_file, pdf_dir = area
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)
    with sessao() as s:
        s.get(Contrato, 500001).agreement_number = MARCA_NUMERO
        s.get(Anexo, 800000 + 500001).file_name = MARCA_ARQUIVO
    db_mod._engine.dispose()
    antes_pdf = arquivos_pdf(pdf_dir)

    def falha(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(arq, "_apagar_acordos_no_banco", falha)
    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))

    assert codigo == 5
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf
    saida = capsys.readouterr().out
    assert "Erro:" in saida
    for marca in (MARCA_NUMERO, MARCA_ARQUIVO, "500001", "800001"):
        assert marca not in saida


def test_acordo_so_com_conferencia_sem_analise_e_arquivado(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=900001, agreement_number="SO-CONF", supplier="X"))
        s.flush()
        s.add(Conferencia(agreement_header_id=900001, indice_reajuste="IGPM"))
    db_mod._engine.dispose()

    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    assert resultado["acordos"] == 1 and resultado["conferencias"] == 1 and resultado["analises"] == 0
    assert resultado["pastas_pdf"] == 0
    assert resultado["arquivado"] is True
    assert contagens(db_file) == {"contratos": 0, "anexos": 0, "analises": 0, "conferencias": 0}
    assert contagens(data_dir / "backups" / f"acordos-piloto-{CARIMBO}.db")["conferencias"] == 1


def test_pasta_de_pdf_inexistente_nao_quebra(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pasta-que-nao-existe"
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=900002, agreement_number="SEM-PASTA"))
    db_mod._engine.dispose()

    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    assert resultado["arquivado"] is True and resultado["pastas_pdf"] == 0
    assert contagens(db_file)["contratos"] == 0


def test_wal_nao_consolidado_entra_na_copia(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    criar_acordos(db_file, pdf_dir)
    keep = sqlite3.connect(db_file)
    keep.execute("PRAGMA wal_autocheckpoint=0")
    keep.execute("INSERT INTO contratos (agreement_header_id, agreement_number, supplier, has_attachments) "
                 "VALUES (500009, 'SO-NO-WAL', 'Só no WAL', 0)")
    keep.commit()
    outra = tmp_path / "queda"
    outra.mkdir()
    shutil.copy2(db_file, outra / "contratos.db")
    shutil.copy2(str(db_file) + "-wal", outra / "contratos.db-wal")
    keep.close()
    assert (outra / "contratos.db-wal").stat().st_size > 0
    pdf_outra = outra / "pdfs"
    pdf_outra.mkdir()
    shutil.copytree(pdf_dir, pdf_outra, dirs_exist_ok=True)

    simulado = arquivar_acordos(outra / "contratos.db", pdf_outra, outra, confirmar=False, agora=CARIMBO_FIXO)
    assert simulado["acordos"] == 3, "a simulação não enxergou o acordo que estava só no WAL"

    resultado = arquivar_acordos(outra / "contratos.db", pdf_outra, outra, confirmar=True, agora=CARIMBO_FIXO)
    assert resultado["acordos"] == 3
    copia = outra / "backups" / f"acordos-piloto-{CARIMBO}.db"
    con = sqlite3.connect(copia)
    ids = [r[0] for r in con.execute("SELECT agreement_header_id FROM contratos ORDER BY 1")]
    con.close()
    assert 500009 in ids, "o acordo que só estava no WAL ficou de fora da cópia"
    assert ids == [500001, 500002, 500009, 700001]


def test_pasta_de_acordo_symlink_recusa_na_simulacao_e_na_execucao(area, tmp_path, capsys):
    data_dir, db_file, pdf_dir = area
    fora = tmp_path / "fora-da-area"
    fora.mkdir()
    (fora / "segredo.pdf").write_bytes(b"%PDF fora")
    shutil.rmtree(pdf_dir / "500001")
    os.symlink(fora, pdf_dir / "500001")
    antes_banco = contagens(db_file)

    assert main(argumentos(data_dir, db_file, pdf_dir)) == 4
    assert main(argumentos(data_dir, db_file, pdf_dir, "--confirmar")) == 4

    assert contagens(db_file) == antes_banco
    assert (fora / "segredo.pdf").read_bytes() == b"%PDF fora"
    assert (pdf_dir / "500001").is_symlink()
    assert not (data_dir / "backups").exists()
    assert "500001" not in capsys.readouterr().out


def test_carimbo_repetido_com_acordo_novo_recusa_sem_mexer(area):
    data_dir, db_file, pdf_dir = area
    arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)
    copia = data_dir / "backups" / f"acordos-piloto-{CARIMBO}.db"
    hash_copia = sha256(copia)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=500003, agreement_number="REAPARECEU"))
    pasta = pdf_dir / "500003"
    pasta.mkdir()
    (pasta / "novo.pdf").write_bytes(b"%PDF novo")
    db_mod._engine.dispose()
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    with pytest.raises(FalhaNaCopia):
        arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    assert sha256(copia) == hash_copia
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_copia_e_completa_sem_wal_ao_lado_e_pastas_so_as_esperadas(area):
    data_dir, db_file, pdf_dir = area
    arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)
    backups = data_dir / "backups"

    nomes = sorted(p.name for p in backups.iterdir())
    assert nomes == [f"acordos-piloto-{CARIMBO}-pdfs", f"acordos-piloto-{CARIMBO}.db"]
    copia = backups / f"acordos-piloto-{CARIMBO}.db"
    con = sqlite3.connect(copia)
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    con.close()
    assert sorted(p.name for p in backups.iterdir()) == nomes


def test_restauracao_seguindo_o_readme_devolve_o_estado_anterior(area):
    data_dir, db_file, pdf_dir = area
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)
    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)
    db_mod._engine.dispose()

    shutil.copy2(resultado["copia"], db_file)
    for sufixo in ("-wal", "-shm"):
        if (data_dir / ("contratos.db" + sufixo)).exists():
            (data_dir / ("contratos.db" + sufixo)).unlink()
    for pasta in sorted(Path(resultado["pasta_pdfs"]).iterdir()):
        shutil.move(str(pasta), str(pdf_dir / pasta.name))
    shutil.rmtree(resultado["pasta_pdfs"])

    init_db(db_file)
    db_mod._engine.dispose()
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_acento_e_nome_com_acento_nao_vazam_e_seguem_na_copia(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    criar_acordos(db_file, pdf_dir, ids_acordo=(500001,), com_contrato=False)
    with sessao() as s:
        s.get(Contrato, 500001).supplier = MARCA_FORN_ACENTO
    db_mod._engine.dispose()
    (pdf_dir / "500001" / "anexo ação ç.pdf").write_bytes(b"%PDF acento")

    assert main(argumentos(data_dir, db_file, pdf_dir, "--confirmar")) == 0

    achados = list((data_dir / "backups").glob("acordos-piloto-*.db"))
    assert len(achados) == 1
    con = sqlite3.connect(achados[0])
    assert con.execute("SELECT supplier FROM contratos").fetchone()[0] == MARCA_FORN_ACENTO
    con.close()
    pasta = next((data_dir / "backups").glob("acordos-piloto-*-pdfs"))
    assert (pasta / "500001" / "anexo ação ç.pdf").read_bytes() == b"%PDF acento"


def test_simulacao_nao_migra_nem_muda_o_arquivo_do_banco_antigo(tmp_path, capsys):
    data_dir = tmp_path / "antigo"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    criar_acordos(db_file, pdf_dir, com_contrato=False)
    con = sqlite3.connect(db_file)
    con.execute("PRAGMA journal_mode=DELETE")
    for tabela, colunas in (("contratos", COLUNAS_NOVAS_CONTRATOS), ("anexos", COLUNAS_NOVAS_ANEXOS)):
        for coluna in colunas:
            con.execute(f"ALTER TABLE {tabela} DROP COLUMN {coluna}")
    con.commit()
    con.close()
    db_mod._engine.dispose()
    hash_antes = sha256(db_file)

    assert main(argumentos(data_dir, db_file, pdf_dir)) == 0

    assert sha256(db_file) == hash_antes, "a simulação alterou o arquivo do banco"
    con = sqlite3.connect(db_file)
    colunas = {r[1] for r in con.execute("PRAGMA table_info(contratos)")}
    con.close()
    assert "origem" not in colunas
    assert "acordos" in capsys.readouterr().out.lower()


def test_banco_antigo_confirmado_arquiva_todos_os_acordos(tmp_path):
    data_dir = tmp_path / "antigo2"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    criar_acordos(db_file, pdf_dir, com_contrato=False)
    con = sqlite3.connect(db_file)
    for tabela, colunas in (("contratos", COLUNAS_NOVAS_CONTRATOS), ("anexos", COLUNAS_NOVAS_ANEXOS)):
        for coluna in colunas:
            con.execute(f"ALTER TABLE {tabela} DROP COLUMN {coluna}")
    con.commit()
    con.close()
    db_mod._engine.dispose()

    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    assert resultado["acordos"] == 2 and resultado["arquivado"] is True
    assert contagens(db_file)["contratos"] == 0


def test_carimbo_e_em_utc(area):
    data_dir, db_file, pdf_dir = area
    local = timezone(timedelta(hours=-3))
    resultado = arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True,
                                 agora=datetime(2026, 12, 1, 15, 30, 5, tzinfo=local))
    assert resultado["copia"].endswith("acordos-piloto-20261201-183005.db")


def test_item_minimo_do_ec_grava_sem_erro():
    dados = dados_contrato_ec(normalizar_contrato_ec({"ContractId": 1, "Id": 2}))
    assert dados["agreement_header_id"] == 2
    assert dados["origem"] == "contrato" and dados["has_attachments"] is False
    assert dados["amount"] is None and dados["valor_estimado"] is None


def test_contract_terms_com_enclosure_vira_principal_e_file():
    doc = {"AttachedDocumentId": 601234, "AttachedDocumentFileName": "gerado.pdf",
           "UploadedFileContentType": "application/pdf", "UploadedFileLength": 99,
           "links": [{"rel": "enclosure", "name": "AttachedDocFile", "href": "https://oracle.test/x/fc"}]}
    dados = dados_documento_ec(normalizar_documento_ec(doc, "ContractTerms"), contrato_id=2, versao=1)
    assert dados["categoria"] == "principal"
    assert dados["datatype_code"] == "FILE"
    assert dados["file_contents_url"] == "https://oracle.test/x/fc"
    assert dados["file_name"] == "gerado.pdf"


def test_falha_no_meio_da_movimentacao_devolve_as_pastas_ja_movidas(area, monkeypatch):
    data_dir, db_file, pdf_dir = area
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)
    real_move = shutil.move
    chamadas = {"n": 0}

    def move_com_falha(origem, destino, *a, **k):
        chamadas["n"] += 1
        if chamadas["n"] == 2:
            raise OSError(28, "Sem espaço no dispositivo")
        return real_move(origem, destino, *a, **k)

    monkeypatch.setattr(arq.shutil, "move", move_com_falha)
    with pytest.raises(FalhaNaCopia):
        arquivar_acordos(db_file, pdf_dir, data_dir, confirmar=True, agora=CARIMBO_FIXO)

    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_falha_ao_compactar_depois_do_apagado_da_mensagem_clara(area, capsys, monkeypatch):
    data_dir, db_file, pdf_dir = area

    def compactar_falha():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(arq, "compactar_banco", compactar_falha)
    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))

    saida = capsys.readouterr().out
    assert codigo != 0
    assert "acordos-piloto-" in saida, "a saída não diz onde está a cópia depois da falha"
    assert "500001" not in saida


def test_caminho_com_dotdot_fora_da_area_e_recusado(area):
    data_dir, db_file, pdf_dir = area
    fora = data_dir.parent / "pdfs-de-outro-lugar"
    fora.mkdir(exist_ok=True)
    (fora / "300001").mkdir(exist_ok=True)
    (fora / "300001" / "x.pdf").write_bytes(b"%PDF")
    antes_banco = contagens(db_file)

    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(data_dir / ".." / "pdfs-de-outro-lugar"),
                   "--confirmar", "--porta", "0"])

    assert codigo == 2
    assert contagens(db_file) == antes_banco
    assert (fora / "300001" / "x.pdf").is_file()
    assert not (data_dir / "backups").exists()


def _banco_so_contrato_ec(data_dir):
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir(exist_ok=True)
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=700001, agreement_number="CT-SO-EC", origem="contrato",
                       contract_id=900001, amount=Decimal("5000.00")))
        s.flush()
        s.add(Anexo(attached_document_id=600003, agreement_header_id=700001, file_name="contrato-ec.pdf",
                    datatype_code="FILE", download_status="baixado", categoria="principal",
                    filho="ContractDocuments", versao_contrato=2))
    (pdf_dir / "700001").mkdir()
    (pdf_dir / "700001" / "doc.pdf").write_bytes(b"%PDF contrato sintetico")
    db_mod._engine.dispose()
    return db_file, pdf_dir


def test_sem_acordos_com_backend_no_ar_sai_3_sem_compactar(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file, pdf_dir = _banco_so_contrato_ec(data_dir)
    (data_dir / ".backend.lock").write_text(str(os.getpid()), encoding="utf-8")
    antes_hash = sha256(db_file)

    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))

    assert codigo == 3
    assert sha256(db_file) == antes_hash
    assert not (data_dir / "backups").exists()


def test_simulacao_sem_acordos_nao_muda_banco_nem_pdfs(tmp_path, capsys):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file, pdf_dir = _banco_so_contrato_ec(data_dir)
    antes_hash = sha256(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)
    antes_contagens = contagens(db_file)

    codigo = main(argumentos(data_dir, db_file, pdf_dir))

    assert codigo == 0
    assert "Nada a arquivar" in capsys.readouterr().out
    assert sha256(db_file) == antes_hash, "a simulação sem acordos alterou o arquivo do banco"
    assert arquivos_pdf(pdf_dir) == antes_pdf
    assert contagens(db_file) == antes_contagens
    assert not (data_dir / "backups").exists()


def test_sem_acordos_confirmado_com_falha_na_compactacao_sai_6(tmp_path, capsys, monkeypatch):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file, pdf_dir = _banco_so_contrato_ec(data_dir)

    def compactar_falha():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(arq, "compactar_banco", compactar_falha)
    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))

    saida = capsys.readouterr().out
    assert codigo == 6
    assert "Nada a arquivar" in saida
    assert "o banco não foi compactado (erro OperationalError)" in saida
    assert "Banco compactado." not in saida
    assert "CT-SO-EC" not in saida and "700001" not in saida
    assert not (data_dir / "backups").exists()
    assert contagens(db_file)["contratos"] == 1


def test_sem_acordos_confirmado_so_compacta_e_preserva_contrato_e_pdf(tmp_path, capsys):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file, pdf_dir = _banco_so_contrato_ec(data_dir)
    antes_contagens = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))

    assert codigo == 0
    assert "Banco compactado." in capsys.readouterr().out
    assert contagens(db_file) == antes_contagens
    assert arquivos_pdf(pdf_dir) == antes_pdf
    assert not (data_dir / "backups").exists()


@pytest.mark.parametrize("conteudo", [b"", b"isto nao e um banco sqlite " * 100], ids=["vazio", "corrompido"])
def test_banco_vazio_ou_corrompido_sai_sem_levantar(tmp_path, conteudo):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    db_file = data_dir / "contratos.db"
    db_file.write_bytes(conteudo)
    antes = db_file.read_bytes()

    for extra in ([], ["--confirmar"]):
        codigo = main(argumentos(data_dir, db_file, pdf_dir, *extra))
        assert codigo != 0
    assert db_file.read_bytes() == antes
    assert not (data_dir / "backups").exists()


def test_falha_no_init_db_depois_da_copia_sai_com_codigo(area, monkeypatch):
    data_dir, db_file, pdf_dir = area
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    def init_falha(_caminho):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(arq, "init_db", init_falha)
    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))

    assert codigo in (4, 5)
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_backups_como_arquivo_com_acordos_sai_4_sem_levantar(area):
    data_dir, db_file, pdf_dir = area
    (data_dir / "backups").write_text("arquivo no lugar da pasta", encoding="utf-8")
    antes_banco = contagens(db_file)
    antes_pdf = arquivos_pdf(pdf_dir)

    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))

    assert codigo == 4
    assert contagens(db_file) == antes_banco
    assert arquivos_pdf(pdf_dir) == antes_pdf


def test_erro_de_disco_na_compactacao_nao_sai_com_traceback(area, capsys, monkeypatch):
    data_dir, db_file, pdf_dir = area

    def compactar_disco_cheio():
        raise OSError(28, "Sem espaço no dispositivo")

    monkeypatch.setattr(arq, "compactar_banco", compactar_disco_cheio)
    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir),
                   "--porta", "0", "--confirmar"])
    saida = capsys.readouterr().out
    assert codigo == 6
    assert "o banco não foi compactado" in saida


def test_simulacao_nao_muda_o_conteudo_do_banco_em_wal(tmp_path):
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_file = data_dir / "contratos.db"
    pdf_dir = data_dir / "pdfs"
    pdf_dir.mkdir()
    from app.db import init_db
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=500001, agreement_number="SIM-WAL", supplier="X"))
    keep = sqlite3.connect(db_file)
    keep.execute("PRAGMA wal_autocheckpoint=0")
    keep.execute("INSERT INTO contratos (agreement_header_id, agreement_number, has_attachments) VALUES (500002, 'W', 0)")
    keep.commit()
    keep.close()
    db_mod._engine.dispose()
    antes_conteudo = sqlite3.connect(db_file).execute("SELECT COUNT(*) FROM contratos").fetchone()[0]

    codigo = main(["--data-dir", str(data_dir), "--db", str(db_file), "--pdfs", str(pdf_dir), "--porta", "0"])

    assert codigo == 0
    assert sqlite3.connect(db_file).execute("SELECT COUNT(*) FROM contratos").fetchone()[0] == antes_conteudo
    assert not (data_dir / "backups").exists()


@pytest.mark.parametrize("cenario", ["symlink", "backups_arquivo", "pasta_pdf_falha", "init_db_falha"])
def test_recusas_nao_vazam_dado_nem_traceback(area, capsys, monkeypatch, cenario):
    data_dir, db_file, pdf_dir = area
    marca = "ACORDO-R3-MARCA-4417"
    with sessao() as s:
        s.get(Contrato, 500001).agreement_number = marca
    db_mod._engine.dispose()
    if cenario == "symlink":
        fora = data_dir.parent / "fora-r3"
        fora.mkdir(exist_ok=True)
        shutil.rmtree(pdf_dir / "500001")
        os.symlink(fora, pdf_dir / "500001")
    elif cenario == "backups_arquivo":
        (data_dir / "backups").write_text("arquivo", encoding="utf-8")
    elif cenario == "pasta_pdf_falha":
        criar_real = arq.criar_pasta_protegida

        def falha(pasta):
            if pasta.name.endswith("-pdfs"):
                raise PermissionError(13, "negada")
            return criar_real(pasta)

        monkeypatch.setattr(arq, "criar_pasta_protegida", falha)
    else:
        def init_falha(_c):
            raise SQLAlchemyError("falha de teste")

        monkeypatch.setattr(arq, "init_db", init_falha)

    codigo = main(argumentos(data_dir, db_file, pdf_dir, "--confirmar"))
    saida = capsys.readouterr().out
    assert codigo == 4, f"{cenario}: código {codigo}"
    assert "Traceback" not in saida
    for vazou in (marca, "CT-SINT-EC", "ACORDO-SINT-1", "acordo-1.pdf", "doc-500001.pdf", "fora-r3", "500001", "800001"):
        assert vazou not in saida, f"{cenario}: vazou {vazou}"
