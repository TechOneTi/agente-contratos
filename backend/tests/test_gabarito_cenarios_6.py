import csv
import os
from pathlib import Path

import pytest

from app.avaliacao.gabarito import ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS, main
from tests.test_gabarito_cenarios_5 import (BASE_ANEXOS, BASE_CONTRATOS, afirma_recusa_limpa, criar_banco, ler_csv,
                                         rodar)

BACKEND = Path(__file__).resolve().parents[1]
NAO_E_ROOT = hasattr(os, "geteuid") and os.geteuid() != 0


def _modelo_em(tmp_path: Path) -> tuple[Path, Path]:
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    pasta = tmp_path / "avaliacao"
    assert rodar("modelo", "--db", str(db), "--pasta", str(pasta)).returncode == 0
    return db, pasta


def test_modelo_db_com_nome_longo_demais_sai_2_e_nada_gravado(tmp_path):
    pasta = tmp_path / "avaliacao"
    r = rodar("modelo", "--db", str(tmp_path / ("b" * 300) / "x.db"), "--pasta", str(pasta))
    afirma_recusa_limpa(r, pasta)


@pytest.mark.skipif(not NAO_E_ROOT, reason="root ignora permissão de leitura")
def test_validar_pasta_sem_permissao_de_leitura_sai_2(tmp_path):
    db, pasta = _modelo_em(tmp_path)
    try:
        os.chmod(pasta, 0o000)
        r = rodar("validar", str(pasta), "--db", str(db))
    finally:
        os.chmod(pasta, 0o700)
    afirma_recusa_limpa(r)


@pytest.mark.skipif(not NAO_E_ROOT, reason="root ignora permissão de escrita")
def test_modelo_pasta_sem_permissao_de_escrita_sai_2_e_nada_gravado(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    pasta = tmp_path / "avaliacao"
    pasta.mkdir()
    try:
        os.chmod(pasta, 0o500)
        r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    finally:
        os.chmod(pasta, 0o700)
    afirma_recusa_limpa(r, pasta)


@pytest.mark.skipif(not NAO_E_ROOT, reason="root ignora permissão de escrita")
def test_modelo_pasta_de_cima_sem_permissao_de_escrita_sai_2(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    pai = tmp_path / "pai"
    pai.mkdir()
    pasta = pai / "avaliacao"
    try:
        os.chmod(pai, 0o500)
        r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    finally:
        os.chmod(pai, 0o700)
    afirma_recusa_limpa(r, pasta)
    assert not pasta.exists()


@pytest.mark.skipif(not NAO_E_ROOT, reason="root ignora permissão de leitura")
def test_validar_arquivo_do_gabarito_sem_permissao_sai_2(tmp_path):
    db, pasta = _modelo_em(tmp_path)
    alvo = pasta / ARQUIVO_CONTRATOS
    try:
        os.chmod(alvo, 0o000)
        r = rodar("validar", str(pasta), "--db", str(db))
    finally:
        os.chmod(alvo, 0o600)
    afirma_recusa_limpa(r)


@pytest.mark.skipif(not NAO_E_ROOT, reason="root ignora permissão de leitura")
def test_validar_banco_sem_permissao_de_leitura_sai_2(tmp_path):
    db, pasta = _modelo_em(tmp_path)
    try:
        os.chmod(db, 0o000)
        r = rodar("validar", str(pasta), "--db", str(db))
    finally:
        os.chmod(db, 0o600)
    afirma_recusa_limpa(r)


def test_validar_db_que_e_pasta_sai_2(tmp_path):
    _, pasta = _modelo_em(tmp_path)
    r = rodar("validar", str(pasta), "--db", str(tmp_path))
    afirma_recusa_limpa(r)


def test_modelo_com_anexos_csv_que_e_pasta_sai_2_e_nao_grava_contratos(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    pasta = tmp_path / "avaliacao"
    (pasta / ARQUIVO_ANEXOS).mkdir(parents=True)
    r = rodar("modelo", "--db", str(db), "--pasta", str(pasta))
    afirma_recusa_limpa(r)
    assert not (pasta / ARQUIVO_CONTRATOS).exists()


def test_validar_contratos_csv_que_e_pasta_sai_2(tmp_path):
    db, pasta = _modelo_em(tmp_path)
    (pasta / ARQUIVO_CONTRATOS).unlink()
    (pasta / ARQUIVO_CONTRATOS).mkdir()
    r = rodar("validar", str(pasta), "--db", str(db))
    afirma_recusa_limpa(r)


def test_validar_pasta_com_nome_longo_nao_ecoa_o_caminho(tmp_path):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    r = rodar("validar", str(tmp_path / ("zq" * 150)), "--db", str(db))
    afirma_recusa_limpa(r)
    assert "zqzq" not in r.stderr and "zqzq" not in r.stdout


def test_conteudo_ruim_continua_codigo_1_e_nao_vira_saida_2(tmp_path):
    db, pasta = _modelo_em(tmp_path)
    caminho = pasta / ARQUIVO_CONTRATOS
    linhas = ler_csv(pasta, ARQUIVO_CONTRATOS)
    linhas[1][4] = "talvez"
    with open(caminho, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, delimiter=";", lineterminator="\r\n").writerows(linhas)
    r = rodar("validar", str(pasta), "--db", str(db))
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "Traceback" not in r.stderr
    assert "contrato_principal_presente" in r.stdout


def test_main_em_processo_valido_devolve_0(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco", BASE_CONTRATOS, BASE_ANEXOS)
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    assert main(["validar", str(pasta), "--db", str(db)]) == 0
    assert "Gabarito válido" in capsys.readouterr().out


def test_main_oserror_de_conteudo_nao_mascarado_devolve_2_com_uma_linha(tmp_path, monkeypatch, capsys):
    import app.avaliacao.gabarito as g

    def falso(pasta, db, hoje=None):
        raise OSError(36, "File name too long")

    monkeypatch.setattr(g, "validar_pasta", falso)
    assert main(["validar", str(tmp_path / "x"), "--db", str(tmp_path / "y.db")]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert err.count("\n") == 1
    assert str(tmp_path) not in err
