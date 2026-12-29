from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.diagnostico_leitura as diag
from app.diagnostico_leitura import coletar, main
from app.models import Anexo, Base, Contrato

BACKEND = Path(__file__).resolve().parent.parent
TEXTO = (
    "Clausula primeira. O presente contrato tem como objeto a prestacao de servicos de limpeza predial, "
    "conforme as condicoes descritas na proposta. O prazo de vigencia e de doze meses."
)


def _sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _pdf(caminho: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), TEXTO, fontsize=9, fontname="helv")
    doc.save(str(caminho))
    doc.close()
    return caminho


def _banco(pasta: Path, anexos=()) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "contratos.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(Contrato(agreement_header_id=101, agreement_number="2024/101", origem="contrato"))
        s.add_all(list(anexos))
        s.commit()
    engine.dispose()
    return db


def _anexo(id_: int, **kw) -> Anexo:
    base = dict(
        attached_document_id=id_, agreement_header_id=101, file_name="documento.pdf",
        content_type="application/pdf", categoria="principal", download_status="baixado",
        local_path=None, texto_extraido=None, paginas=None, texto_status="ok",
    )
    base.update(kw)
    return Anexo(**base)


def test_caminho_relativo_e_absoluto_do_mesmo_banco_nao_e_gravado(tmp_path, monkeypatch, capsys):
    pasta = tmp_path / "backend" / "data"
    db = _banco(pasta)
    antes = _sha256(db)
    monkeypatch.chdir(tmp_path / "backend")
    casos = [
        ["--db", "data/contratos.db", "--json", "data/contratos.db"],
        ["--db", "data/contratos.db", "--json", "./data/../data/contratos.db"],
        ["--db", "data/contratos.db", "--saida", str(db)],
        ["--db", str(db), "--json", "data/contratos.db"],
        ["--db", "data/contratos.db", "--json", "data/contratos.db-wal"],
        ["--db", "data/contratos.db", "--json", "data/contratos.db-journal"],
        ["--db", "data/contratos.db", "--saida", "data/contratos.db", "--json", "data/x.json"],
    ]
    for argv in casos:
        assert main([*argv, "--sem-arquivos"]) == 2, f"deveria recusar: {argv}"
        assert "Traceback" not in capsys.readouterr().err
    assert _sha256(db) == antes


def test_banco_inexistente_com_destino_no_proprio_caminho_do_banco_sai_2(tmp_path, capsys):
    caminho = tmp_path / "nao_existe" / "contratos.db"
    assert main(["--db", str(caminho), "--json", str(caminho), "--sem-arquivos"]) == 2
    assert "Traceback" not in capsys.readouterr().err
    assert not caminho.exists()


def test_db_por_link_simbolico_e_destino_por_link_nao_sobrescrevem(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    antes = _sha256(db)
    link_db = tmp_path / "link_do_banco.db"
    link_db.symlink_to(db)
    link_saida = tmp_path / "link_saida.json"
    link_saida.symlink_to(pasta / "contratos.db")

    assert main(["--db", str(link_db), "--json", str(db), "--sem-arquivos"]) == 2
    assert main(["--db", str(db), "--json", str(link_db), "--sem-arquivos"]) == 2
    assert main(["--db", str(link_db), "--saida", str(link_saida), "--sem-arquivos"]) == 2
    fisico = tmp_path / "fisico.json"
    try:
        os.link(db, fisico)
    except OSError:
        pytest.skip("o sistema de arquivos não aceita link físico")
    assert main(["--db", str(link_db), "--json", str(fisico), "--sem-arquivos"]) == 2
    capsys.readouterr()
    assert _sha256(db) == antes


def test_destino_por_pasta_link_para_a_pasta_do_banco_sai_2(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    antes = _sha256(db)
    pasta_link = tmp_path / "atalho_dados"
    pasta_link.symlink_to(pasta, target_is_directory=True)
    assert main(["--db", str(db), "--json", str(pasta_link / "contratos.db"), "--sem-arquivos"]) == 2
    assert "Traceback" not in capsys.readouterr().err
    assert _sha256(db) == antes


def test_saida_e_json_mesmo_arquivo_por_link_fisico_existente_sai_2(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    a = tmp_path / "a.json"
    a.write_text("{}", encoding="utf-8")
    b = tmp_path / "b.md"
    try:
        os.link(a, b)
    except OSError:
        pytest.skip("o sistema de arquivos não aceita link físico")
    assert main(["--db", str(db), "--saida", str(b), "--json", str(a), "--sem-arquivos"]) == 2
    assert "mesmo arquivo" in capsys.readouterr().err
    assert a.read_text(encoding="utf-8") == "{}"


def test_nome_com_acento_e_espaco_no_destino_grava(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    destino = tmp_path / "Relatório de leitura final.md"
    assert main(["--db", str(db), "--saida", str(destino), "--sem-arquivos"]) == 0
    capsys.readouterr()
    assert destino.is_file() and destino.stat().st_mode & 0o777 == 0o600


def test_destino_com_nome_do_banco_em_maiusculas(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    antes = _sha256(db)
    maiusculo = pasta / "CONTRATOS.DB"
    if maiusculo.exists():
        assert main(["--db", str(db), "--json", str(maiusculo), "--sem-arquivos"]) == 2
    else:
        assert main(["--db", str(db), "--json", str(maiusculo), "--sem-arquivos"]) == 0
    capsys.readouterr()
    assert _sha256(db) == antes


def test_gravacao_nao_segue_link_criado_depois_da_checagem(tmp_path, monkeypatch, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    alvo = tmp_path / "alvo_sensivel.txt"
    alvo.write_text("conteudo que nao pode mudar\n", encoding="utf-8")
    destino = tmp_path / "saida.json"
    destino.symlink_to(alvo)
    monkeypatch.setattr(diag, "_recusa_destinos", lambda *_a, **_k: None)
    assert main(["--db", str(db), "--json", str(destino), "--sem-arquivos"]) == 2
    assert "Traceback" not in capsys.readouterr().err
    assert alvo.read_text(encoding="utf-8") == "conteudo que nao pode mudar\n"


def test_banco_em_pasta_sem_permissao_nao_gera_traceback(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    pasta.chmod(0o000)
    try:
        if os.access(db, os.F_OK):
            pytest.skip("permissão não se aplica (provavelmente root)")
        codigo = main(["--db", str(db), "--sem-arquivos"])
        err = capsys.readouterr().err
        assert codigo == 1
        assert "Traceback" not in err
        assert "Erro:" in err
    finally:
        pasta.chmod(0o755)


def test_saida_em_pasta_so_leitura_sai_2_sem_traceback(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    so_leitura = tmp_path / "so_leitura"
    so_leitura.mkdir()
    so_leitura.chmod(0o500)
    try:
        if os.access(so_leitura, os.W_OK):
            pytest.skip("permissão não se aplica (provavelmente root)")
        assert main(["--db", str(db), "--json", str(so_leitura / "d.json"), "--sem-arquivos"]) == 2
        assert "Traceback" not in capsys.readouterr().err
    finally:
        so_leitura.chmod(0o755)


def test_saida_em_pasta_sem_permissao_de_entrada_sai_2_sem_traceback(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    fechada = tmp_path / "fechada"
    fechada.mkdir()
    fechada.chmod(0o000)
    try:
        if os.access(fechada, os.X_OK):
            pytest.skip("permissão não se aplica (provavelmente root)")
        assert main(["--db", str(db), "--saida", str(fechada / "r.md"), "--sem-arquivos"]) == 2
        assert "Traceback" not in capsys.readouterr().err
    finally:
        fechada.chmod(0o755)


def test_local_path_fifo_conta_como_ausente_sem_travar(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    fifo = pasta / "fila.pdf"
    os.mkfifo(fifo)
    db = _banco(pasta, anexos=[_anexo(1, local_path=str(fifo))])
    r = subprocess.run(
        [sys.executable, "-m", "app.diagnostico_leitura", "--db", str(db), "--json", str(tmp_path / "d.json")],
        cwd=BACKEND, capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stderr
    assert '"baixados_sem_arquivo_local": 1' in (tmp_path / "d.json").read_text(encoding="utf-8")


def test_local_path_com_byte_nulo_nao_derruba_a_coleta(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    db = _banco(pasta, anexos=[_anexo(1, local_path="abc\x00def.pdf")])
    dados = coletar(db)
    assert dados["arquivos"]["baixados_sem_arquivo_local"] == 1
    assert dados["anexos"][0]["erro_sonda"] is None


def test_local_path_diretorio_no_cli_sai_0(tmp_path, capsys):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    (pasta / "pasta.pdf").mkdir()
    db = _banco(pasta, anexos=[_anexo(1, local_path=str(pasta / "pasta.pdf"))])
    assert main(["--db", str(db)]) == 0
    capsys.readouterr()


def test_pdf_lido_por_link_no_diretorio_pai_nao_e_seguido(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    (tmp_path / "fora").mkdir()
    real = _pdf(tmp_path / "fora" / "real.pdf")
    link = pasta / "link.pdf"
    link.symlink_to(real)
    db = _banco(pasta, anexos=[_anexo(1, local_path=str(link))])
    dados = coletar(db)
    assert dados["arquivos"]["baixados_sem_arquivo_local"] == 1
    assert dados["anexos"][0]["prop_legivel"] is None


def test_banco_sem_permissao_de_leitura_nao_gera_traceback(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    db.chmod(0o000)
    try:
        if os.access(db, os.R_OK):
            pytest.skip("permissão não se aplica (provavelmente root)")
        assert main(["--db", str(db), "--sem-arquivos"]) == 1
        err = capsys.readouterr().err
        assert "Traceback" not in err and "Erro:" in err
    finally:
        db.chmod(0o600)


def test_destino_existente_so_leitura_sai_2_sem_traceback(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta)
    somente = tmp_path / "somente_leitura.json"
    somente.write_text("{}", encoding="utf-8")
    somente.chmod(0o400)
    try:
        if os.access(somente, os.W_OK):
            pytest.skip("permissão não se aplica (provavelmente root)")
        assert main(["--db", str(db), "--json", str(somente), "--sem-arquivos"]) == 2
        assert "Traceback" not in capsys.readouterr().err
        assert somente.read_text(encoding="utf-8") == "{}"
    finally:
        somente.chmod(0o600)
