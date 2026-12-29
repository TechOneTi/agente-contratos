import csv
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.avaliacao.gabarito import ARQUIVO_CONTRATOS
from app.models import Base

BACKEND = Path(__file__).resolve().parents[1]


def rodar(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "app.avaliacao.gabarito", *args], cwd=BACKEND, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)


def criar_banco(pasta: Path, contratos, anexos=()) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "contratos.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    engine.dispose()
    con = sqlite3.connect(db)
    con.executemany(
        "INSERT INTO contratos (agreement_header_id, agreement_number, revision_number, origem, has_attachments) "
        "VALUES (?, ?, ?, ?, 0)", contratos)
    con.executemany(
        "INSERT INTO anexos (attached_document_id, agreement_header_id, file_name, categoria, download_status) "
        "VALUES (?, ?, ?, ?, ?)", anexos)
    con.commit()
    con.close()
    return db


def ler_csv(pasta: Path, nome: str) -> list[list[str]]:
    with open(pasta / nome, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f, delimiter=";"))


@pytest.mark.parametrize("versao", [
    -1, "abc", 2.5, 1e300, float("inf"), "", "٣", b"\x01", b"5", "1,5",
])
def test_versao_nao_inteira_ou_negativa_recusa_modelo_sem_traceback_e_sem_gravar(tmp_path, versao):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", versao, "contrato")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "Traceback" not in r.stderr
    assert "versão fora do formato" in r.stderr
    assert "nada foi gravado" in r.stderr
    assert not pasta.exists()


@pytest.mark.parametrize("versao_no_banco, esperado", [
    ("5", "5"),
    (3.0, "3"),
    (True, "1"),
    ("1e3", "1000"),
    (" 5", "5"),
    (float("nan"), ""),
    (None, ""),
    (2**63 - 1, str(2**63 - 1)),
])
def test_versao_que_o_sqlite_converte_para_inteiro_ou_nula_e_aceita(tmp_path, capsys, versao_no_banco, esperado):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", versao_no_banco, "contrato")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert r.returncode == 0, r.stderr
    linhas = ler_csv(pasta, ARQUIVO_CONTRATOS)
    assert linhas[1][2] == esperado, linhas[1]
    r = rodar("validar", str(pasta), "--db", str(db))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Traceback" not in r.stderr


@pytest.mark.parametrize("versao_depois", ["abc", -3, b"\x01"])
def test_versao_ruim_depois_do_modelo_validar_sai_2_sem_traceback(tmp_path, versao_depois):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato")], [(11, 1001, "a.pdf", "contrato", "baixado")])
    pasta = tmp_path / "avaliacao"
    assert rodar("modelo", "--db", str(db), "--pasta", str(pasta)).returncode == 0
    con = sqlite3.connect(db)
    con.execute("UPDATE contratos SET revision_number = ?", (versao_depois,))
    con.commit()
    con.close()
    r = rodar("validar", str(pasta), "--db", str(db))
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "Traceback" not in r.stderr
    assert "versão fora do formato" in r.stderr


def test_contrato_legado_com_versao_ruim_recusa_o_banco_inteiro_como_decidido_na_e4(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato"), (2002, "9902", "abc", None)])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert r.returncode == 2
    assert "Traceback" not in r.stderr
    assert not pasta.exists()


def test_defeito_numero_blob_no_banco_nao_gera_traceback(tmp_path):
    db = criar_banco(tmp_path / "banco", [(1001, b"9901", 1, "contrato")], [(11, 1001, "a.pdf", "contrato", "baixado")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert "Traceback" not in r.stderr, r.stderr
    assert r.returncode in (0, 2), (r.returncode, r.stderr)
    if r.returncode == 0:
        assert rodar("validar", str(pasta), "--db", str(db)).returncode == 0


def test_defeito_numero_blob_depois_do_modelo_validar_nao_gera_traceback(tmp_path):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato")])
    pasta = tmp_path / "avaliacao"
    assert rodar("modelo", "--db", str(db), "--pasta", str(pasta)).returncode == 0
    con = sqlite3.connect(db)
    con.execute("UPDATE contratos SET agreement_number = ?", (b"9901",))
    con.commit()
    con.close()
    r = rodar("validar", str(pasta), "--db", str(db))
    assert "Traceback" not in r.stderr, r.stderr
    assert r.returncode == 2, (r.returncode, r.stderr)


def test_defeito_categoria_blob_no_banco_nao_gera_traceback(tmp_path):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato")],
                     [(11, 1001, "a.pdf", b"contrato", "baixado")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert "Traceback" not in r.stderr, r.stderr
    assert r.returncode in (0, 2), (r.returncode, r.stderr)
    if r.returncode == 0:
        assert rodar("validar", str(pasta), "--db", str(db)).returncode == 0
