import csv
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.avaliacao.gabarito import ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS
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


def atualizar(db: Path, sql: str, valores=()) -> None:
    con = sqlite3.connect(db)
    con.execute(sql, valores)
    con.commit()
    con.close()


def ler_csv(pasta: Path, nome: str) -> list[list[str]]:
    with open(pasta / nome, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f, delimiter=";"))


BASE_CONTRATOS = [(1001, "9901", 1, "contrato")]
BASE_ANEXOS = [(11, 1001, "a.pdf", "contrato", "baixado")]


def afirma_recusa_limpa(r: subprocess.CompletedProcess, pasta: Path | None = None) -> None:
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "Traceback" not in r.stderr, r.stderr
    assert r.stderr.count("\n") <= 1, r.stderr
    if pasta is not None:
        assert not (pasta / ARQUIVO_CONTRATOS).exists()
        assert not (pasta / ARQUIVO_ANEXOS).exists()


@pytest.mark.parametrize("tabela_sql, valor", [
    ("UPDATE anexos SET agreement_header_id = ?", "abc"),
    ("UPDATE anexos SET agreement_header_id = ?", 1001.5),
    ("UPDATE anexos SET agreement_header_id = ?", b"\x01"),
    ("UPDATE anexos SET file_name = ?", b"a.pdf"),
    ("UPDATE anexos SET download_status = ?", b"baixado"),
    ("UPDATE anexos SET categoria = ?", b"contrato"),
    ("UPDATE contratos SET origem = ?", b"contrato"),
    ("UPDATE contratos SET agreement_number = ?", b"9901"),
])
def test_modelo_com_tipo_fora_do_esperado_sai_2_sem_traceback(tmp_path, tabela_sql, valor):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    atualizar(db, tabela_sql, (valor,))
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    afirma_recusa_limpa(r, pasta)


def test_modelo_contrato_legado_com_numero_blob_sai_2(tmp_path):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato"), (2002, b"9902", 1, None)], BASE_ANEXOS)
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    afirma_recusa_limpa(r, pasta)


def test_modelo_documento_nao_baixado_com_file_name_blob_sai_2(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS,
                     [(11, 1001, "a.pdf", "contrato", "baixado"), (12, 1001, b"b.pdf", "contrato", "erro")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    afirma_recusa_limpa(r, pasta)


def test_modelo_documento_de_contrato_legado_com_id_texto_sai_2(tmp_path):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato"), (2002, "9902", 1, None)],
                     [(11, 1001, "a.pdf", "contrato", "baixado"), (12, "x", "b.pdf", "contrato", "erro")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    afirma_recusa_limpa(r, pasta)


@pytest.mark.parametrize("tabela_sql, valor", [
    ("UPDATE anexos SET file_name = ?", b"a.pdf"),
    ("UPDATE anexos SET agreement_header_id = ?", "abc"),
    ("UPDATE anexos SET download_status = ?", b"baixado"),
    ("UPDATE anexos SET categoria = ?", b"contrato"),
    ("UPDATE contratos SET origem = ?", b"contrato"),
    ("UPDATE contratos SET agreement_number = ?", b"9901"),
])
def test_validar_com_tipo_fora_do_esperado_depois_do_modelo_sai_2(tmp_path, tabela_sql, valor):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    pasta = tmp_path / "avaliacao"
    assert rodar("modelo", "--db", str(db), "--pasta", str(pasta)).returncode == 0
    atualizar(db, tabela_sql, (valor,))
    r = rodar("validar", str(pasta), "--db", str(db))
    afirma_recusa_limpa(r)


def test_validar_pasta_com_nome_longo_demais_sai_2_sem_traceback(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    r = rodar("validar", str(tmp_path / ("p" * 300)), "--db", str(db))
    afirma_recusa_limpa(r)


def test_modelo_pasta_com_nome_longo_demais_sai_2_sem_traceback(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    r = rodar("modelo", "--db", str(db), "--pasta", str(tmp_path / ("p" * 300)))
    afirma_recusa_limpa(r)


def test_validar_db_com_nome_longo_demais_sai_2_sem_traceback(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    pasta = tmp_path / "avaliacao"
    assert rodar("modelo", "--db", str(db), "--pasta", str(pasta)).returncode == 0
    r = rodar("validar", str(pasta), "--db", str(tmp_path / ("b" * 300) / "x.db"))
    afirma_recusa_limpa(r)


def test_validar_pasta_que_e_arquivo_sai_2(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    arquivo = tmp_path / "solto.csv"
    arquivo.write_text("x", encoding="utf-8")
    r = rodar("validar", str(arquivo), "--db", str(db))
    afirma_recusa_limpa(r)


VALORES_DIFICEIS = [
    " 9901 ",
    "'9901",
    "''x",
    "=SOMA(A1)",
    "-5",
    "+7",
    "@x",
    "a;b",
    'a"b',
    "linha\nnova",
    "ção ",
    "​9901",
    "9901\t",
    "",
    "x" * 500,
]


@pytest.mark.parametrize("numero", VALORES_DIFICEIS)
def test_round_trip_numero_dificil_modelo_grava_e_validar_aceita(tmp_path, numero):
    db = criar_banco(tmp_path / "banco", [(1001, numero, 1, "contrato")],
                     [(11, 1001, "a.pdf", "contrato", "baixado")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert r.returncode == 0, (r.stdout, r.stderr)
    r = rodar("validar", str(pasta), "--db", str(db))
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    assert "Traceback" not in r.stderr


def test_round_trip_nome_de_arquivo_com_quebra_e_separador_nao_quebra_o_validar(tmp_path):
    nome = 'rel;"ato"\nfinal.pdf'
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, [(11, 1001, nome, "contrato", "baixado")])
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert r.returncode == 0, (r.stdout, r.stderr)
    r = rodar("validar", str(pasta), "--db", str(db))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_c1_modelo_bate_com_sql_independente(tmp_path, capsys):
    contratos = [(1001, "9901", 1, "contrato"), (1002, "9902", 2, "contrato"), (1003, "9903", 5, "contrato"),
                 (2001, "8801", 1, None)]
    anexos = [(11, 1001, "a.pdf", "contrato", "baixado"), (12, 1001, "b.pdf", "contrato", "baixado"),
              (13, 1002, "c.pdf", "contrato", "baixado"), (14, 1003, "d.pdf", "contrato", "baixado"),
              (15, 1003, "e.pdf", "contrato", "baixado"), (16, 1002, "f.pdf", "contrato", "erro"),
              (17, 2001, "g.pdf", "contrato", "baixado")]
    db = criar_banco(tmp_path / "banco", contratos, anexos)
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    assert r.returncode == 0, r.stderr
    con = sqlite3.connect(db)
    esperado_contratos = con.execute(
        "SELECT agreement_header_id, revision_number, agreement_number FROM contratos WHERE origem = 'contrato' "
        "ORDER BY agreement_number, agreement_header_id").fetchall()
    esperado_anexos = con.execute(
        "SELECT attached_document_id, agreement_header_id FROM anexos WHERE download_status = 'baixado' "
        "AND agreement_header_id IN (SELECT agreement_header_id FROM contratos WHERE origem = 'contrato') "
        "ORDER BY attached_document_id").fetchall()
    con.close()
    lidos_c = ler_csv(pasta, ARQUIVO_CONTRATOS)[1:]
    lidos_a = ler_csv(pasta, ARQUIVO_ANEXOS)[1:]
    assert [(int(l[1]), l[2], l[3]) for l in lidos_c] == [(c, str(v or ""), n) for c, v, n in esperado_contratos]
    assert [(int(l[0]), int(l[2])) for l in lidos_a] == [(a, c) for a, c in esperado_anexos]
    assert len(lidos_c) == 3 and len(lidos_a) == 5
    assert "Modelo gravado em" in r.stdout and "3 contratos, 5 documentos" in r.stdout


def test_fuzz_csv_mutado_nunca_vaza_excecao(tmp_path, capsys):
    import random

    from app.avaliacao.gabarito import main

    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato"), (1002, "9902", 2, "contrato")],
                     [(11, 1001, "a.pdf", "contrato", "baixado"), (12, 1002, "b.pdf", "contrato", "baixado")])
    modelo = tmp_path / "modelo"
    assert rodar("modelo", "--db", str(db), "--pasta", str(modelo)).returncode == 0
    originais = {n: (modelo / n).read_bytes() for n in (ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS)}
    pecas = [b"\x00", b"\r", b"\n", b'"', b";", b"\xef\xbb\xbf", b"\xff", b"'", b"=", b"\r\n", b"\xc3", b"x" * 3000,
             b"\n;;;\n", "ção".encode("utf-8")]
    rng = random.Random(20261202)
    pasta = tmp_path / "fuzz"
    pasta.mkdir()
    for _ in range(250):
        for nome, dados in originais.items():
            b = bytearray(dados)
            for _ in range(rng.randint(0, 4)):
                op = rng.random()
                pos = rng.randint(0, len(b))
                if op < 0.6:
                    b[pos:pos] = rng.choice(pecas)
                elif op < 0.8 and b:
                    del b[pos:pos + rng.randint(1, 5)]
                elif op < 0.9:
                    b = b[:pos]
                else:
                    b = bytearray(rng.choice(pecas) + bytes(b))
            (pasta / nome).write_bytes(bytes(b))
        capsys.readouterr()
        try:
            rc = main(["validar", str(pasta), "--db", str(db)])
        except BaseException as e:
            pytest.fail(f"validar levantou {type(e).__name__}: {str(e)[:200]}")
        assert rc in (0, 1, 2), rc
