import csv
import io
import os
import random
from pathlib import Path

import pytest
from sqlalchemy import create_engine
import sqlite3

from app.avaliacao.gabarito import (
    ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS, COLUNAS_CONTRATOS, main,
)
from app.models import Base

CONTRATOS = [(1001, "9901", 1, "contrato"), (1002, "9902", 2, "contrato")]
ANEXOS = [(11, 1001, "contrato.pdf", "contrato", "baixado"), (13, 1002, "aditivo.pdf", "revisao", "baixado")]


def criar_banco(pasta: Path, contratos=CONTRATOS, anexos=ANEXOS) -> Path:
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


def ler_csv(caminho: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(caminho, encoding="utf-8-sig", newline="") as f:
        rd = list(csv.reader(f, delimiter=";"))
    cab = rd[0]
    return cab, [dict(zip(cab, linha)) for linha in rd[1:]]


def gravar_csv(caminho: Path, cabecalho: list[str], registros: list[dict[str, str]]) -> None:
    buf = io.StringIO()
    escritor = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    escritor.writerow(cabecalho)
    for r in registros:
        escritor.writerow([r.get(c, "") for c in cabecalho])
    caminho.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))


def gerar(tmp_path: Path, contratos=CONTRATOS, anexos=ANEXOS) -> tuple[Path, Path]:
    db = criar_banco(tmp_path / "banco", contratos, anexos)
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    return db, pasta


def test_defeito_validar_nao_ecoa_conteudo_de_arquivo_apontado_por_link(tmp_path, capsys):
    db, pasta = gerar(tmp_path)
    externo = tmp_path / "fora" / "texto_externo.txt"
    externo.parent.mkdir()
    externo.write_text("TEXTO_EXTERNO_SINTETICO;OUTRO_TRECHO\n", encoding="utf-8")
    (pasta / ARQUIVO_CONTRATOS).unlink()
    os.symlink(externo, pasta / ARQUIVO_CONTRATOS)

    main(["validar", str(pasta), "--db", str(db)])
    saida = capsys.readouterr()
    assert "TEXTO_EXTERNO_SINTETICO" not in saida.out + saida.err
    assert "OUTRO_TRECHO" not in saida.out + saida.err


def test_defeito_modelo_com_pasta_vazia_nao_grava_no_diretorio_atual(tmp_path, capsys, monkeypatch):
    db = criar_banco(tmp_path / "banco")
    trabalho = tmp_path / "onde_rodei"
    trabalho.mkdir()
    monkeypatch.chdir(trabalho)

    rc = main(["modelo", "--db", str(db), "--pasta", ""])
    assert rc == 2
    assert list(trabalho.iterdir()) == []


@pytest.mark.parametrize("numero_no_banco", [" 9901", "9901 ", "'9901"])
def test_defeito_modelo_com_numero_com_espaco_ou_apostrofo_e_valido(tmp_path, capsys, numero_no_banco):
    db = criar_banco(tmp_path / "banco", contratos=[(1001, numero_no_banco, 1, "contrato")], anexos=[])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


@pytest.mark.parametrize("categoria_no_banco", ["anexo_acordo", "desconhecida"])
def test_defeito_modelo_com_categoria_fora_do_dominio_no_banco_e_valido(tmp_path, capsys, categoria_no_banco):
    db = criar_banco(tmp_path / "banco", anexos=[(11, 1001, "a.pdf", categoria_no_banco, "baixado")])
    pasta = tmp_path / "avaliacao"
    rc = main(["modelo", "--db", str(db), "--pasta", str(pasta)])
    if rc != 0:
        assert not (pasta / ARQUIVO_ANEXOS).exists()
        return
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_defeito_bom_duplo_tem_mensagem_clara(tmp_path, capsys):
    db, pasta = gerar(tmp_path)
    (pasta / ARQUIVO_CONTRATOS).write_bytes(b"\xef\xbb\xbf" + (pasta / ARQUIVO_CONTRATOS).read_bytes())
    rc = main(["validar", str(pasta), "--db", str(db)])
    saida = capsys.readouterr()
    assert rc == 0 or "BOM" in saida.err, saida.err


PEDACOS = ['"', ';', '\n', '\r\n', '\r', '\x00', 'é', '﻿', ' ', "'", '=', '1001', '9999999999999999999',
           'sim', 'Não', 'IGP-M', '29/02/2027', '2026-12-02', 'x' * 30, '\t', ' ', ',', '\x1a', 'é', '1E+3']


def test_fuzz_validar_nunca_lanca_excecao_fora_do_codigo_de_saida(tmp_path, capsys):
    db, pasta = gerar(tmp_path)
    cab_anexos = (pasta / ARQUIVO_ANEXOS).read_bytes()
    rnd = random.Random(20261202)
    for _ in range(300):
        linhas = []
        for _ in range(rnd.randint(0, 5)):
            n = rnd.choice([16, 16, 15, 17, 1])
            linhas.append(";".join("".join(rnd.choice(PEDACOS) for _ in range(rnd.randint(0, 3))) for _ in range(n)))
        cab = ";".join(COLUNAS_CONTRATOS) if rnd.random() < 0.8 else ";".join(reversed(COLUNAS_CONTRATOS))
        (pasta / ARQUIVO_CONTRATOS).write_bytes(
            ("﻿" + cab + "\r\n" + "\r\n".join(linhas)).encode("utf-8", errors="replace"))
        (pasta / ARQUIVO_ANEXOS).write_bytes(cab_anexos)
        rc = main(["validar", str(pasta), "--db", str(db)])
        assert rc in (0, 1, 2)
        capsys.readouterr()
