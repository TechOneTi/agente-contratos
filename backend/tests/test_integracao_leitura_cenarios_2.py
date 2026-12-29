from __future__ import annotations

import datetime as dt
import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

import app.db as banco_db
import app.reextrair as modulo_reextrair
from app.db import init_db, sessao
from app.models import Anexo, Contrato
from app.reextrair import banco_de_simulacao, fazer_backup_antes_de_gravar
from app.reextrair import FalhaDeCopia, main as reextrair_main
from tests import pdfs_sinteticos as sint

BACKEND = Path(__file__).resolve().parent.parent


def _gravar(pasta: Path, nome: str, dados: bytes) -> Path:
    arq = pasta / nome
    arq.write_bytes(dados)
    return arq


def _anexo(doc_id: int, arquivo: Path, status: str | None, versao: int | None) -> None:
    with sessao() as s:
        if s.get(Contrato, 1) is None:
            s.add(Contrato(agreement_header_id=1, agreement_number="FIC-1", has_attachments=True))
    with sessao() as s:
        s.add(Anexo(attached_document_id=doc_id, agreement_header_id=1, file_name=arquivo.name, datatype_code="FILE",
                    download_status="baixado", file_length=arquivo.stat().st_size, local_path=str(arquivo),
                    texto_status=status, leitura_versao=versao))


def _esquema_antigo(db: Path) -> None:
    con = sqlite3.connect(db)
    for coluna in ("tipo_real", "hash_sha256", "leitura_origem", "leitura_motivo", "leitura_versao",
                   "paginas_ocr", "paginas_baixa_confianca", "confianca_ocr_media", "duplicado_de"):
        con.execute(f'ALTER TABLE anexos DROP COLUMN "{coluna}"')
    con.execute("DROP TABLE paginas_anexo")
    con.commit()
    con.close()


def _fechar_wal(db: Path) -> None:
    if banco_db._engine is not None:
        banco_db._engine.dispose()
    con = sqlite3.connect(db)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()


def _sha(caminho: Path) -> str | None:
    return hashlib.sha256(caminho.read_bytes()).hexdigest() if caminho.exists() else None


def _estado_do_banco(db: Path) -> dict[str, str | None]:
    return {
        "db": _sha(db),
        "wal": _sha(Path(f"{db}-wal")),
        "shm": _sha(Path(f"{db}-shm")),
    }


def _dump(caminho: Path) -> list[str]:
    con = sqlite3.connect(caminho)
    linhas = list(con.iterdump())
    con.close()
    return linhas


def _montar_banco_antigo(pasta: Path, nome: str = "antigo.db") -> Path:
    db = pasta / nome
    init_db(db)
    arquivos = pasta / "arquivos"
    arquivos.mkdir(exist_ok=True)
    _anexo(1, _gravar(arquivos, "contrato.pdf", sint.pdf_texto(1)), "vazio_precisa_ocr", None)
    _anexo(2, _gravar(arquivos, "planilha.xlsx", b"\x00\x01\x02" * 40), "erro", None)
    _anexo(3, _gravar(arquivos, "foto.png", sint.png_texto()), "imagem_precisa_ocr", None)
    _anexo(4, _gravar(arquivos, "outro.pdf", sint.pdf_texto(1)), "ok", None)
    _esquema_antigo(db)
    _fechar_wal(db)
    return db


def test_banco_de_simulacao_restaura_engine_quando_o_bloco_levanta(tmp_path):
    original = tmp_path / "orig.db"
    init_db(original)
    engine_antes, sessao_antes = banco_db._engine, banco_db._SessionLocal

    with pytest.raises(RuntimeError, match="fictício"):
        with banco_de_simulacao(original):
            assert banco_db._engine is not engine_antes, "dentro do bloco o banco da sessão é a cópia"
            raise RuntimeError("fictício")

    assert banco_db._engine is engine_antes and banco_db._SessionLocal is sessao_antes
    with sessao() as s:
        assert s.execute(text("select 1")).scalar() == 1


def test_banco_de_simulacao_restaura_quando_init_db_da_copia_falha(tmp_path, monkeypatch):
    original = tmp_path / "orig.db"
    init_db(original)
    engine_antes, sessao_antes = banco_db._engine, banco_db._SessionLocal

    def init_quebrado(caminho):
        raise RuntimeError("falha de migração fictícia")

    monkeypatch.setattr(modulo_reextrair, "init_db", init_quebrado)
    with pytest.raises(RuntimeError):
        with banco_de_simulacao(original):
            pass

    assert banco_db._engine is engine_antes and banco_db._SessionLocal is sessao_antes


def test_banco_de_simulacao_restaura_quando_memoria_acaba(tmp_path):
    original = tmp_path / "orig.db"
    init_db(original)
    engine_antes, sessao_antes = banco_db._engine, banco_db._SessionLocal

    with pytest.raises(MemoryError):
        with banco_de_simulacao(original):
            raise MemoryError()

    assert banco_db._engine is engine_antes and banco_db._SessionLocal is sessao_antes


def test_banco_de_simulacao_apaga_a_copia_mesmo_com_erro(tmp_path, monkeypatch):
    original = tmp_path / "orig.db"
    init_db(original)
    temporaria = tmp_path / "tmp_da_simulacao"
    temporaria.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temporaria))
    with pytest.raises(ValueError):
        with banco_de_simulacao(original):
            raise ValueError("fictício")
    assert list(temporaria.iterdir()) == [], "a cópia precisa ser apagada mesmo quando a simulação levanta"


def test_backup_e_identico_ao_banco_antes_da_migracao(tmp_path, capsys):
    db = _montar_banco_antigo(tmp_path)
    antes = _dump(db)

    codigo = reextrair_main(["--db", str(db), "--sem-ocr", "--porta", "0"])

    assert codigo == 0
    backups = list((tmp_path / "backups").glob("antigo-antes-reextrair-*.db"))
    assert len(backups) == 1
    con = sqlite3.connect(backups[0])
    integridade = con.execute("PRAGMA integrity_check").fetchone()[0]
    con.close()
    assert integridade == "ok"
    assert _dump(backups[0]) == antes, "o backup precisa ter exatamente os dados de antes da migração"


def test_backup_nao_sobrescreve_o_do_mesmo_segundo(tmp_path, monkeypatch):
    db = _montar_banco_antigo(tmp_path)

    class RelogioFixo:
        @staticmethod
        def now():
            return dt.datetime(2026, 12, 3, 12, 0, 0)

    monkeypatch.setattr(modulo_reextrair, "datetime", RelogioFixo)
    primeiro = fazer_backup_antes_de_gravar(db)
    conteudo_primeiro = _sha(primeiro)

    with pytest.raises(FalhaDeCopia):
        fazer_backup_antes_de_gravar(db)

    assert _sha(primeiro) == conteudo_primeiro, "o backup anterior não pode ser sobrescrito"


def test_backup_e_simulacao_com_acento_e_espaco_no_caminho(tmp_path, capsys):
    pasta = tmp_path / "dados com acento ção"
    pasta.mkdir()
    db = _montar_banco_antigo(pasta, nome="banco ção.db")

    codigo_simular = reextrair_main(["--db", str(db), "--simular", "--sem-ocr", "--porta", "0"])
    assert codigo_simular == 0
    assert "erro -> nao_suportado" in capsys.readouterr().out
    assert not (pasta / "backups").exists()

    codigo = reextrair_main(["--db", str(db), "--sem-ocr", "--porta", "0"])
    assert codigo == 0
    assert list((pasta / "backups").glob("banco ção-antes-reextrair-*.db"))


def test_caminho_com_hash_e_interrogacao_nao_abre_o_banco_certo(tmp_path, capsys):
    pasta = tmp_path / "dados #1?"
    pasta.mkdir()
    db = _montar_banco_antigo(pasta, nome="banco #x?.db")

    codigo = reextrair_main(["--db", str(db), "--simular", "--sem-ocr", "--porta", "0"])

    saida = capsys.readouterr().out
    assert codigo == 0
    assert "erro -> nao_suportado" in saida, "o banco certo tem 4 anexos; a CLI não pode ver zero"


def _cli(db: Path, *extras: str, tmpdir: Path) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", ""), "TMPDIR": str(tmpdir), "HOME": str(tmpdir)}
    return subprocess.run(
        [sys.executable, "-m", "app.reextrair", "--db", str(db), "--sem-ocr", "--porta", "0", *extras],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=300,
    )


def test_c8_cli_simular_em_banco_antigo_nao_muda_nada(tmp_path):
    db = _montar_banco_antigo(tmp_path)
    tmpdir = tmp_path / "tmp_cli"
    tmpdir.mkdir()
    antes = _estado_do_banco(db)
    arquivos_antes = sorted(p.name for p in tmp_path.iterdir())

    proc = _cli(db, "--simular", tmpdir=tmpdir)

    assert proc.returncode == 0, proc.stderr
    assert _estado_do_banco(db) == antes
    assert sorted(p.name for p in tmp_path.iterdir()) == arquivos_antes, "nenhum arquivo novo ao lado do banco"
    assert not (tmp_path / "backups").exists()
    assert list(tmpdir.iterdir()) == [], "a cópia da simulação sai da pasta temporária"
    assert "vazio_precisa_ocr -> ok" in proc.stdout
    assert "erro -> nao_suportado" in proc.stdout
    assert "imagem_precisa_ocr -> imagem_precisa_ocr" in proc.stdout
    assert "(simulação: nada gravado)" in proc.stdout
    assert "Página" not in proc.stdout + proc.stderr


def test_c8_cli_simular_com_wal_pendente_em_outra_conexao(tmp_path):
    db = _montar_banco_antigo(tmp_path)
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("UPDATE anexos SET texto_status='erro' WHERE attached_document_id=1")
    con.commit()
    try:
        assert Path(f"{db}-wal").stat().st_size > 0 and Path(f"{db}-shm").exists()
        antes = _estado_do_banco(db)
        tmpdir = tmp_path / "tmp_cli"
        tmpdir.mkdir()

        proc = _cli(db, "--simular", tmpdir=tmpdir)

        assert proc.returncode == 0, proc.stderr
        assert "erro -> ok: 1" in proc.stdout, "a cópia tem de enxergar o que está só no -wal"
        assert _estado_do_banco(db) == antes, "--simular não muda .db, -wal nem -shm"
    finally:
        con.close()


def test_c8_cli_simular_em_banco_atual_nao_muda_nada(tmp_path):
    db = tmp_path / "atual.db"
    init_db(db)
    arquivos = tmp_path / "arquivos"
    arquivos.mkdir()
    _anexo(1, _gravar(arquivos, "a.pdf", sint.pdf_texto(1)), "vazio_precisa_ocr", None)
    _fechar_wal(db)
    antes = _estado_do_banco(db)
    tmpdir = tmp_path / "tmp_cli"
    tmpdir.mkdir()

    proc = _cli(db, "--simular", tmpdir=tmpdir)

    assert proc.returncode == 0, proc.stderr
    assert _estado_do_banco(db) == antes
    assert not (tmp_path / "backups").exists()
    assert "vazio_precisa_ocr -> ok" in proc.stdout


def test_c8_cli_gravar_faz_backup_e_depois_grava(tmp_path):
    db = _montar_banco_antigo(tmp_path)
    tmpdir = tmp_path / "tmp_cli"
    tmpdir.mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "TMPDIR": str(tmpdir), "HOME": str(tmpdir)}

    proc = subprocess.run(
        [sys.executable, "-m", "app.reextrair", "--db", str(db), "--sem-ocr", "--porta", "0"],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=300,
    )

    assert proc.returncode == 0, proc.stderr
    assert "Backup antes de gravar:" in proc.stdout and "Gravado." in proc.stdout
    pasta = tmp_path / "backups"
    assert oct(pasta.stat().st_mode & 0o777) == "0o700"
    (backup,) = pasta.glob("antigo-antes-reextrair-*.db")
    assert oct(backup.stat().st_mode & 0o777) == "0o600"
    con = sqlite3.connect(db)
    gravados = con.execute("SELECT texto_status FROM anexos WHERE attached_document_id=1").fetchone()[0]
    con.close()
    assert gravados == "ok"
