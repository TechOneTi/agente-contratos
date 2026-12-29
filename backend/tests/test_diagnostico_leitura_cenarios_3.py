from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.diagnostico_leitura import main
from app.models import Anexo, Base, Contrato

BACKEND = Path(__file__).resolve().parent.parent
TIMEOUT_CLI = 120


def _sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _banco(pasta: Path) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "contratos.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(Contrato(agreement_header_id=101, agreement_number="2024/101", origem="contrato"))
        s.add(Anexo(attached_document_id=1, agreement_header_id=101, file_name="doc.pdf",
                    content_type="application/pdf", download_status="pendente", texto_status=None))
        s.commit()
    engine.dispose()
    return db


def _cli(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "app.diagnostico_leitura", *argv],
        cwd=BACKEND, capture_output=True, text=True, timeout=TIMEOUT_CLI,
    )


@pytest.mark.parametrize("caminho_fn", [
    lambda tmp: "",
    lambda tmp: str(tmp / "pasta_do_banco"),
    lambda tmp: str(tmp / ("b" * 300 + ".db")),
    lambda tmp: "/dev/null",
], ids=["vazio", "pasta", "nome_longo", "dev_null"])
def test_db_invalido_sai_1_sem_traceback(tmp_path, caminho_fn):
    (tmp_path / "pasta_do_banco").mkdir()
    r = _cli("--db", caminho_fn(tmp_path), "--sem-arquivos")
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "Traceback" not in r.stderr
    assert r.stderr.startswith("Erro:")
    assert r.stdout == ""


def test_banco_truncado_sai_1_sem_traceback(tmp_path):
    db = _banco(tmp_path / "dados")
    corte = tmp_path / "truncado.db"
    corte.write_bytes(db.read_bytes()[:4096])
    r = _cli("--db", str(corte), "--sem-arquivos")
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "Traceback" not in r.stderr and r.stderr.startswith("Erro:")


def test_arquivo_com_cabecalho_sqlite_e_lixo_sai_1(tmp_path):
    lixo = tmp_path / "lixo.db"
    lixo.write_bytes(b"SQLite format 3\x00" + os.urandom(4000))
    r = _cli("--db", str(lixo), "--sem-arquivos")
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "Traceback" not in r.stderr


def test_fifo_no_lugar_do_banco_nao_trava(tmp_path):
    fifo = tmp_path / "fila.db"
    os.mkfifo(fifo)
    r = _cli("--db", str(fifo), "--sem-arquivos")
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "Traceback" not in r.stderr


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignora permissão de arquivo")
def test_wal_com_wal_ilegivel_e_dado_nao_checkpointado_sai_1(tmp_path):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    subprocess.run(
        [sys.executable, "-c",
         "import sqlite3, os, sys\n"
         "c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=wal')\n"
         "c.execute(\"INSERT INTO contratos (agreement_header_id, agreement_number, origem, has_attachments) VALUES (999, '9', 'c', 0)\")\n"
         "c.commit(); os._exit(0)\n",
         str(db)], check=True, timeout=TIMEOUT_CLI)
    wal = pasta / "contratos.db-wal"
    assert wal.stat().st_size > 0
    wal.chmod(0o000)
    try:
        r = _cli("--db", str(db), "--sem-arquivos")
        assert r.returncode == 1, (r.returncode, r.stderr)
        assert "Traceback" not in r.stderr and r.stderr.startswith("Erro:")
    finally:
        wal.chmod(0o600)


def test_banco_travado_por_escritor_exclusivo_sai_1_sem_traceback(tmp_path, capsys):
    db = _banco(tmp_path / "dados")
    escritor = sqlite3.connect(db, isolation_level=None)
    escritor.execute("BEGIN EXCLUSIVE")
    try:
        assert main(["--db", str(db), "--sem-arquivos"]) == 1
        err = capsys.readouterr().err
        assert "Traceback" not in err and err.startswith("Erro:")
    finally:
        escritor.execute("ROLLBACK")
        escritor.close()


def test_destino_com_nome_longo_sai_2_sem_traceback(tmp_path, capsys):
    db = _banco(tmp_path / "dados")
    antes = _sha256(db)
    assert main(["--db", str(db), "--json", str(tmp_path / ("a" * 300 + ".json")), "--sem-arquivos"]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err and err.startswith("Erro:")
    assert _sha256(db) == antes


@pytest.mark.parametrize("opcao", ["--saida", "--json"])
def test_caminho_vazio_nao_grava_nada(tmp_path, capsys, opcao):
    db = _banco(tmp_path / "dados")
    antes = _sha256(db)
    assert main(["--db", str(db), opcao, "", "--sem-arquivos"]) == 2
    captura = capsys.readouterr()
    assert captura.out == "" and "Traceback" not in captura.err
    assert _sha256(db) == antes


def test_banco_com_caracteres_especiais_no_nome_le_e_nao_muda(tmp_path, capsys):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    nome = "contratos #1 ?x %41 ação.db"
    db = pasta / nome
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE contratos (agreement_header_id INTEGER PRIMARY KEY, agreement_number TEXT, origem TEXT)")
    con.execute("CREATE TABLE anexos (attached_document_id INTEGER PRIMARY KEY, agreement_header_id INTEGER, "
                "file_name TEXT, content_type TEXT, download_status TEXT, local_path TEXT, texto_extraido TEXT, "
                "paginas INTEGER, texto_status TEXT)")
    con.execute("CREATE TABLE analises (id INTEGER PRIMARY KEY, agreement_header_id INTEGER, analisado_em TEXT, "
                "motivo_sem_analise TEXT, precisa_revisao INTEGER)")
    con.execute("INSERT INTO contratos VALUES (1, '2024/1', 'contrato')")
    con.commit()
    con.close()
    antes = _sha256(db)
    destino = tmp_path / "saida ação #2.json"
    assert main(["--db", str(db), "--json", str(destino), "--sem-arquivos"]) == 0
    capsys.readouterr()
    assert '"contratos_total": 1' in destino.read_text(encoding="utf-8")
    assert _sha256(db) == antes


def test_wal_com_dado_nao_checkpointado_conta_como_o_sql(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    subprocess.run(
        [sys.executable, "-c",
         "import sqlite3, os, sys\n"
         "c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=wal')\n"
         "c.execute(\"INSERT INTO contratos (agreement_header_id, agreement_number, origem, has_attachments) VALUES (999, '9', 'c', 0)\")\n"
         "c.commit(); os._exit(0)\n",
         str(db)], check=True, timeout=TIMEOUT_CLI)
    assert (pasta / "contratos.db-wal").stat().st_size > 0
    antes = _sha256(db)
    destino = tmp_path / "d.json"
    assert main(["--db", str(db), "--json", str(destino), "--sem-arquivos"]) == 0
    capsys.readouterr()
    assert '"contratos_total": 2' in destino.read_text(encoding="utf-8")
    assert _sha256(db) == antes
