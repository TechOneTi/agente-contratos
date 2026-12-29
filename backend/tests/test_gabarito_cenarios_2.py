import csv
import hashlib
import io
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine
import sqlite3

from app.avaliacao.gabarito import ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS, COLUNAS_CONTRATOS, main
from app.models import Base

BOM = "﻿"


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


def modelo_de(tmp_path: Path, contratos, anexos=()) -> tuple[Path, Path]:
    db = criar_banco(tmp_path / "banco", contratos, anexos)
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    return db, pasta


def ler_csv(caminho: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(caminho, encoding="utf-8-sig", newline="") as f:
        rd = list(csv.reader(f, delimiter=";"))
    cab = rd[0]
    return cab, [dict(zip(cab, linha)) for linha in rd[1:]]


def hashes(pasta: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(pasta.iterdir()) if p.is_file()}


@pytest.mark.parametrize("vazio", ["", "   "])
def test_caminhos_vazios_saem_2_e_nao_leem_nem_gravam_no_diretorio_atual(tmp_path, monkeypatch, capsys, vazio):
    db, pasta_valida = modelo_de(tmp_path / "a", [(1001, "9901", 1, "contrato")])
    trabalho = tmp_path / "onde_rodei"
    trabalho.mkdir()
    gabarito_no_cwd = tmp_path / "b"
    db_b = criar_banco(gabarito_no_cwd / "banco", [(1001, "9901", 1, "contrato")])
    assert main(["modelo", "--db", str(db_b), "--pasta", str(trabalho)]) == 0
    antes = hashes(trabalho)
    monkeypatch.chdir(trabalho)
    capsys.readouterr()

    assert main(["validar", vazio, "--db", str(db)]) == 2
    assert main(["validar", str(trabalho), "--db", vazio]) == 2
    assert main(["modelo", "--db", str(db), "--pasta", vazio]) == 2
    assert main(["modelo", "--db", vazio, "--pasta", str(tmp_path / "novo")]) == 2
    assert hashes(trabalho) == antes
    assert not (tmp_path / "novo").exists()
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("nome", [ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS])
def test_corrida_lstat_regular_e_open_em_link_sai_2_sem_ler_destino(tmp_path, monkeypatch, capsys, nome):
    db, pasta = modelo_de(tmp_path, [(1001, "9901", 1, "contrato")], [(11, 1001, "a.pdf", "contrato", "baixado")])
    externo = tmp_path / "fora.csv"
    externo.write_bytes((pasta / nome).read_bytes())
    alvo = pasta / nome
    alvo.unlink()
    alvo.symlink_to(externo)

    lstat_real = os.lstat
    regular_de_verdade = pasta / (ARQUIVO_ANEXOS if nome == ARQUIVO_CONTRATOS else ARQUIVO_CONTRATOS)

    def lstat_mentiroso(caminho, *args, **kwargs):
        if os.fspath(caminho) == os.fspath(alvo):
            return lstat_real(regular_de_verdade)
        return lstat_real(caminho, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat_mentiroso)
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    saida = capsys.readouterr()
    assert "Gabarito válido" not in saida.out
    assert "Traceback" not in saida.out + saida.err


NUMEROS_DE_BORDA = [
    " 9901", "9901 ", "\t9901", "'9901", "''9901", "' 9901", "=9901", "-9901", "+9901", "@9901",
    "99 01", "99'01", "9901'", "9901\r\n", "9 9 0 1", "  ", "'", "ção-9901",
]


@pytest.mark.parametrize("numero", NUMEROS_DE_BORDA)
def test_numero_de_borda_no_banco_gera_modelo_que_valida(tmp_path, capsys, numero):
    db, pasta = modelo_de(tmp_path, [(1001, numero, 1, "contrato")])
    capsys.readouterr()
    rc = main(["validar", str(pasta), "--db", str(db)])
    assert rc == 0, capsys.readouterr().out


def test_numero_digitado_sem_espaco_e_com_espaco_e_aceito(tmp_path, capsys):
    db, pasta = modelo_de(tmp_path, [(1001, " 9901 ", 1, "contrato")])
    cab, regs = ler_csv(pasta / ARQUIVO_CONTRATOS)
    for valor in ["9901", " 9901", "'9901", " '9901 "]:
        regs[0]["Numero"] = valor
        with open(pasta / ARQUIVO_CONTRATOS, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";", lineterminator="\r\n")
            w.writerow(cab)
            for r in regs:
                w.writerow([r.get(c, "") for c in cab])
        assert main(["validar", str(pasta), "--db", str(db)]) == 0, valor
        capsys.readouterr()


def test_modelo_sem_versao_e_sem_numero_no_banco_e_valido(tmp_path, capsys):
    db, pasta = modelo_de(tmp_path, [(1001, None, None, "contrato")], [(11, 1001, None, None, "baixado")])
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_modelo_com_categoria_fora_do_dominio_e_valido(tmp_path, capsys):
    db, pasta = modelo_de(tmp_path, [(1001, "9901", 1, "contrato")], [
        (11, 1001, "a.pdf", "anexo_acordo", "baixado"),
        (12, 1001, "b.pdf", "  Contrato ", "baixado"),
    ])
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_modelo_com_nome_de_arquivo_de_501_caracteres_e_valido(tmp_path, capsys):
    db, pasta = modelo_de(tmp_path, [(1001, "9901", 1, "contrato")],
                          [(11, 1001, "a" * 501 + ".pdf", "contrato", "baixado")])
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_modelo_com_id_negativo_no_banco_e_valido_ou_recusado(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco", [(-5, "9901", 1, "contrato")])
    pasta = tmp_path / "avaliacao"
    rc = main(["modelo", "--db", str(db), "--pasta", str(pasta)])
    if rc != 0:
        assert rc == 2 and not (pasta / ARQUIVO_CONTRATOS).exists()
        assert "Traceback" not in capsys.readouterr().err
        return
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_bom_triplo_e_espaco_antes_do_cabecalho_tem_mensagem_ou_aceita(tmp_path, capsys):
    db, pasta = modelo_de(tmp_path, [(1001, "9901", 1, "contrato")])
    caminho = pasta / ARQUIVO_CONTRATOS
    corpo = caminho.read_bytes().lstrip(b"\xef\xbb\xbf")
    caminho.write_bytes(b"\xef\xbb\xbf" * 3 + corpo)
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0
    capsys.readouterr()

    caminho.write_bytes(b"\xef\xbb\xbf\r\n" + corpo)
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    assert "primeira linha precisa ser o cabeçalho" in capsys.readouterr().err


@pytest.mark.parametrize("cenario", ["valido", "com_erro", "malformado"])
def test_validar_nao_altera_nem_cria_arquivos_na_pasta(tmp_path, capsys, cenario):
    db, pasta = modelo_de(tmp_path, [(1001, "9901", 1, "contrato")], [(11, 1001, "a.pdf", "contrato", "baixado")])
    if cenario == "com_erro":
        caminho = pasta / ARQUIVO_CONTRATOS
        cab, regs = ler_csv(caminho)
        regs[0]["quem_conferiu"] = "conferente"
        with open(caminho, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";", lineterminator="\r\n")
            w.writerow(cab)
            for r in regs:
                w.writerow([r.get(c, "") for c in cab])
    elif cenario == "malformado":
        (pasta / ARQUIVO_ANEXOS).write_bytes("Origem,ContratoId\r\n1,2\r\n".encode("utf-8"))
    antes = hashes(pasta)
    capsys.readouterr()
    rc = main(["validar", str(pasta), "--db", str(db)])
    assert rc == {"valido": 0, "com_erro": 1, "malformado": 2}[cenario]
    assert hashes(pasta) == antes
    assert "Traceback" not in capsys.readouterr().err
