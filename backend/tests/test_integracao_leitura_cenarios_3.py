from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import app.db as banco_db
from app.db import init_db, sessao
from app.jobs.leitura_anexo import ler_anexo
from app.leitura.despachante import ler_documento
from app.leitura.modelo import DocumentoLido
from app.models import Anexo, Contrato
from app.reextrair import config_da_reextracao
from tests import pdfs_sinteticos as sint

BACKEND = Path(__file__).resolve().parent.parent
SEGREDO = "SEGREDO-FICTICIO-X11"


def _fechar_wal(db: Path) -> None:
    if banco_db._engine is not None:
        banco_db._engine.dispose()
    con = sqlite3.connect(db)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()


def _cli(db: Path, tmpdir: Path, *extras: str) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", ""), "TMPDIR": str(tmpdir), "HOME": str(tmpdir)}
    return subprocess.run(
        [sys.executable, "-m", "app.reextrair", "--db", str(db), "--sem-ocr", "--porta", "0", *extras],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=300,
    )


def test_cli_por_subprocesso_com_hash_interrogacao_e_percent_no_caminho(tmp_path):
    pasta = tmp_path / "dados #1? %20"
    pasta.mkdir()
    db = pasta / "banco #x?.db"
    init_db(db)
    arquivos = pasta / "arquivos"
    arquivos.mkdir()
    contrato = arquivos / "contrato.pdf"
    contrato.write_bytes(sint.pdf_texto(1))
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="FIC-1", has_attachments=True))
    with sessao() as s:
        s.add(Anexo(attached_document_id=1, agreement_header_id=1, file_name="contrato.pdf", datatype_code="FILE",
                    download_status="baixado", file_length=contrato.stat().st_size, local_path=str(contrato),
                    texto_status="vazio_precisa_ocr", leitura_versao=None))
    _fechar_wal(db)
    antes = sorted(p.name for p in pasta.iterdir())
    tmpdir = tmp_path / "tmp_cli"
    tmpdir.mkdir()

    simulacao = _cli(db, tmpdir, "--simular")

    assert simulacao.returncode == 0, simulacao.stderr
    assert "vazio_precisa_ocr -> ok" in simulacao.stdout, "o banco certo tem o anexo: a CLI não pode ver zero"
    assert sorted(p.name for p in pasta.iterdir()) == antes, "a simulação não cria -wal/-shm nem backups ao lado"
    assert list(tmpdir.iterdir()) == [], "a cópia da simulação sai da pasta temporária"

    gravacao = _cli(db, tmpdir)

    assert gravacao.returncode == 0, gravacao.stderr
    assert "Gravado." in gravacao.stdout
    assert list((pasta / "backups").glob("banco #x?-antes-reextrair-*.db")), "o backup usa o caminho certo"
    con = sqlite3.connect(db)
    status = con.execute("SELECT texto_status FROM anexos WHERE attached_document_id=1").fetchone()[0]
    con.close()
    assert status == "ok", "a gravação foi no banco pedido"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dados #1? %20", "tmp_cli"], "nenhum arquivo vizinho"


def test_entradas_ruins_nao_levantam_e_nao_vazam_conteudo(tmp_path):
    arquivos = tmp_path / "a" / "b"
    arquivos.mkdir(parents=True)
    entradas = {
        "truncado.pdf": (b"%PDF-1.4\n%" + SEGREDO.encode() + b"\n1 0 obj << /Type", "truncado.pdf"),
        "falso.docx": (b"PK\x03\x04" + SEGREDO.encode() * 20, "falso.docx"),
        "texto_no_png.png": (SEGREDO.encode() + b" texto puro", "texto_no_png.png"),
        "vazio.pdf": (b"", "vazio.pdf"),
        "traversal.pdf": (sint.pdf_texto(1), "../../fora.pdf"),
        "acentuado.pdf": (sint.pdf_texto(1), "Contrato ção ã.pdf"),
    }
    config = config_da_reextracao(sem_ocr=True)
    for arquivo, (dados, nome_do_oracle) in entradas.items():
        caminho = arquivos / arquivo
        caminho.write_bytes(dados)

        doc = ler_documento(caminho, nome_do_oracle, None, config)

        assert isinstance(doc, DocumentoLido), arquivo
        assert doc.status in {"ok", "parcial", "nao_lido"}, arquivo
        assert SEGREDO not in (doc.motivo or ""), f"{arquivo}: o motivo não pode trazer o conteúdo"
        assert SEGREDO not in repr(doc.metadados), f"{arquivo}: os metadados não podem trazer o conteúdo"
    assert not (tmp_path / "fora.pdf").exists(), "nome com ../ não escreve fora da pasta"
    assert sorted(p.name for p in arquivos.iterdir()) == sorted(entradas), "nenhum arquivo novo na pasta"
    assert ler_documento(arquivos / "vazio.pdf", "vazio.pdf", None, config).motivo == "arquivo_vazio"


def test_texto_com_acento_chega_ao_banco_pelo_processo_isolado(tmp_path):
    init_db(tmp_path / "acento.db")
    arq = tmp_path / "Cláusula ção.txt"
    arq.write_text("Cláusula de confidencialidade fictícia, com acento e ç.\n", encoding="utf-8")
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="FIC-1", has_attachments=True))
    with sessao() as s:
        s.add(Anexo(attached_document_id=1, agreement_header_id=1, file_name=arq.name, datatype_code="FILE",
                    download_status="baixado", file_length=arq.stat().st_size, local_path=str(arq)))

    leitura = ler_anexo(1, config_da_reextracao(sem_ocr=True))

    assert leitura.resultado.status == "ok"
    with sessao() as s:
        anexo = s.get(Anexo, 1)
        assert anexo.texto_status == "ok" and anexo.tipo_real == "texto"
        assert "Cláusula de confidencialidade fictícia, com acento e ç." in anexo.texto_extraido
