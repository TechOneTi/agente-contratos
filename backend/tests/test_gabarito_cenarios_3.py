import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.avaliacao.gabarito import ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS, MAX_BYTES_CSV, main
from app.models import Base

MB = 1024 * 1024
CAB_CONTRATOS = ("Origem;ContratoId;Versao;Numero;contrato_principal_presente;indice_reajuste;indice_detalhe;"
                 "periodicidade;confidencialidade;lgpd;vigencia_tipo;data_fim_vigencia;evidencias;quem_conferiu;"
                 "conferido_em;observacao\r\n")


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


@pytest.mark.parametrize("versao_no_banco", ["abc", 2.5])
def test_defeito_validar_com_versao_nao_inteira_no_banco_sai_2_sem_traceback(tmp_path, capsys, versao_no_banco):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", versao_no_banco, "contrato")])
    pasta = tmp_path / "avaliacao"
    rc_modelo = main(["modelo", "--db", str(db), "--pasta", str(pasta)])
    if rc_modelo == 0:
        rc = main(["validar", str(pasta), "--db", str(db)])
        assert rc == 2
    saida = capsys.readouterr()
    assert "Traceback" not in saida.err


def test_teto_exato_50_mib_com_linhas_em_branco_passa_e_um_byte_a_mais_sai_2(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    capsys.readouterr()
    original = (pasta / ARQUIVO_CONTRATOS).read_bytes()
    for tamanho, esperado in [(MAX_BYTES_CSV, 0), (MAX_BYTES_CSV + 1, 2)]:
        preenchimento = tamanho - len(original)
        with open(pasta / ARQUIVO_CONTRATOS, "wb") as f:
            f.write(original)
            f.write(b"\r\n" * (preenchimento // 2) + b"\n" * (preenchimento % 2))
        assert (pasta / ARQUIVO_CONTRATOS).stat().st_size == tamanho
        assert main(["validar", str(pasta), "--db", str(db)]) == esperado, tamanho
        capsys.readouterr()


def test_arquivo_esparso_maior_que_o_teto_sai_2_sem_ler(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    capsys.readouterr()
    with open(pasta / ARQUIVO_ANEXOS, "wb") as f:
        f.truncate(60 * MB)
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    saida = capsys.readouterr()
    assert "grande demais" in saida.err
    assert "Traceback" not in saida.err


@pytest.mark.parametrize("cid", [0, -7])
def test_id_zero_ou_negativo_de_contrato_no_banco_recusa_modelo_sem_gravar(tmp_path, capsys, cid):
    db = criar_banco(tmp_path / "banco", [(cid, "9901", 1, "contrato")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 2
    assert not pasta.exists()
    assert "nada foi gravado" in capsys.readouterr().err


def test_id_maximo_2_63_menos_1_no_banco_e_aceito_no_modelo_e_na_validacao(tmp_path, capsys):
    teto = 2**63 - 1
    db = criar_banco(tmp_path / "banco", [(teto, "9901", 1, "contrato")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0
    assert f"{teto};" in (pasta / ARQUIVO_CONTRATOS).read_text(encoding="utf-8-sig")


def test_id_nao_positivo_em_documento_baixado_recusa_modelo(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato")], [(0, 1001, "a.pdf", "contrato", "baixado")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 2
    assert not pasta.exists()
    assert "documento" in capsys.readouterr().err


@pytest.mark.parametrize("numero", ["x\x00y", "x\x0by", "x\x1cy", "x y", "x\ry", "a\"b", "a;b", "=1+1", "12 345"])
def test_numero_com_caractere_de_controle_gera_modelo_que_valida(tmp_path, capsys, numero):
    db = criar_banco(tmp_path / "banco", [(1001, numero, 1, "contrato")], [(11, 1001, f"{numero}.pdf", None, "baixado")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_arquivo_com_quebra_de_linha_e_aspas_no_nome_nao_quebra_o_modelo(tmp_path, capsys):
    nome = 'linha1\nlinha2 "x"; y.pdf'
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato")],
                     [(11, 1001, nome, "contrato", "baixado"), (12, 1001, "b.pdf", None, "baixado")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0
    assert "Gabarito válido: 1 contratos (0 conferidos, 1 pendentes), 2 documentos" in capsys.readouterr().out
