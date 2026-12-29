from __future__ import annotations

import datetime as dt
import hashlib
import socket
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import init_db, sessao
from app.jobs import leitura_anexo as modulo_leitura
from app.jobs.carga import _extrair_se_preciso
from app.jobs.leitura_anexo import calcular_hash, ler_anexo
from app.leitura import despachante as modulo_despachante
from app.leitura.despachante import LEITURA_VERSAO, ler_documento
from app.models import Anexo, Contrato, PaginaAnexo
from app.reextrair import main as reextrair_main
from app.reextrair import reextrair
from tests import pdfs_sinteticos as sint

pytestmark = pytest.mark.anyio


def _config():
    from app.leitura.pdf import ConfigLeituraPdf

    return ConfigLeituraPdf()


def _gravar(pasta: Path, nome: str, dados: bytes) -> Path:
    arq = pasta / nome
    arq.write_bytes(dados)
    return arq


def _anexo(doc_id: int, arquivo: Path | None, nome: str = "doc.pdf", contrato: int = 1, **campos) -> None:
    with sessao() as s:
        if s.get(Contrato, contrato) is None:
            s.add(Contrato(agreement_header_id=contrato, agreement_number=f"FIC-{contrato}", has_attachments=True))
    base = {
        "download_status": "baixado" if arquivo else "pendente",
        "file_length": arquivo.stat().st_size if arquivo else None,
        "local_path": str(arquivo) if arquivo else None,
    }
    base.update(campos)
    with sessao() as s:
        s.add(Anexo(attached_document_id=doc_id, agreement_header_id=contrato, file_name=nome,
                    datatype_code="FILE", **base))


def _linha(doc_id: int) -> Anexo:
    with sessao() as s:
        return s.get(Anexo, doc_id)


def _paginas(doc_id: int) -> list[PaginaAnexo]:
    with sessao() as s:
        return list(s.scalars(select(PaginaAnexo).where(PaginaAnexo.attached_document_id == doc_id)
                              .order_by(PaginaAnexo.numero)))


def _checkpoint(db: Path) -> None:
    con = sqlite3.connect(db)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()


def _hash_do_banco(db: Path) -> str:
    _checkpoint(db)
    return hashlib.sha256(db.read_bytes()).hexdigest()


COLUNAS_NOVAS_T03 = (
    "tipo_real", "hash_sha256", "leitura_origem", "leitura_motivo", "leitura_versao",
    "paginas_ocr", "paginas_baixa_confianca", "confianca_ocr_media", "duplicado_de",
)


def _volta_para_esquema_antigo(db: Path) -> None:
    con = sqlite3.connect(db)
    for coluna in COLUNAS_NOVAS_T03:
        con.execute(f'ALTER TABLE anexos DROP COLUMN "{coluna}"')
    con.execute("DROP TABLE paginas_anexo")
    con.commit()
    con.close()
    _checkpoint(db)


def _colunas_de_anexos(db: Path) -> set[str]:
    con = sqlite3.connect(db)
    colunas = {linha[1] for linha in con.execute("PRAGMA table_info(anexos)")}
    con.close()
    return colunas


@pytest.fixture
def banco(tmp_path):
    init_db(tmp_path / "leitura_teste.db")
    return tmp_path


def test_simular_em_banco_de_esquema_antigo_nao_migra(tmp_path, capsys):
    db = tmp_path / "antigo.db"
    init_db(db)
    pasta = tmp_path / "arquivos"
    pasta.mkdir()
    arq = _gravar(pasta, "contrato.pdf", sint.pdf_texto(1))
    _anexo(1, arq, "contrato.pdf", texto_status="vazio_precisa_ocr", leitura_versao=None, file_length=arq.stat().st_size)
    _volta_para_esquema_antigo(db)
    antes = _hash_do_banco(db)
    colunas_antes = _colunas_de_anexos(db)

    codigo = reextrair_main(["--db", str(db), "--simular", "--sem-ocr", "--porta", "0"])

    assert codigo == 0
    assert _colunas_de_anexos(db) == colunas_antes, "--simular não pode acrescentar coluna ao banco"
    assert _hash_do_banco(db) == antes, "--simular não pode mudar o arquivo do banco (nem migração, nem página, nem hash)"


async def test_duplicado_de_original_com_versao_antiga_nao_e_reaproveitado(banco, monkeypatch):
    arq = _gravar(banco, "a.pdf", sint.pdf_texto(1))
    dados = arq.read_bytes()
    _anexo(1, arq, "a.pdf", texto_status="ok", leitura_versao=0, hash_sha256=hashlib.sha256(dados).hexdigest())
    arq_b = _gravar(banco, "b.pdf", dados)
    _anexo(2, arq_b, "b.pdf")
    chamadas = []

    def contar(caminho, nome, content_type, config):
        chamadas.append(nome)
        return ler_documento(caminho, nome, content_type, config)

    monkeypatch.setattr(modulo_leitura, "ler_documento", contar)

    leitura = ler_anexo(2, _config())

    assert chamadas == ["b.pdf"], "original com versão antiga não pode ser copiado: o leitor tem de rodar"
    assert leitura.duplicado_de is None and _linha(2).duplicado_de is None


async def test_duplicado_de_original_sem_status_nao_e_reaproveitado(banco, monkeypatch):
    arq = _gravar(banco, "a.pdf", sint.pdf_texto(1))
    dados = arq.read_bytes()
    _anexo(1, arq, "a.pdf", texto_status=None, leitura_versao=LEITURA_VERSAO,
           hash_sha256=hashlib.sha256(dados).hexdigest())
    _anexo(2, _gravar(banco, "b.pdf", dados), "b.pdf")
    chamadas = []

    def contar(caminho, nome, content_type, config):
        chamadas.append(nome)
        return ler_documento(caminho, nome, content_type, config)

    monkeypatch.setattr(modulo_leitura, "ler_documento", contar)

    leitura = ler_anexo(2, _config())

    assert chamadas == ["b.pdf"] and leitura.duplicado_de is None


async def test_duplicado_vale_entre_contratos(banco):
    dados = sint.pdf_texto(1)
    _anexo(1, _gravar(banco, "a.pdf", dados), "a.pdf", contrato=1)
    _anexo(2, _gravar(banco, "b.pdf", dados), "b.pdf", contrato=2)
    ler_anexo(1, _config())

    leitura = ler_anexo(2, _config())

    assert leitura.duplicado_de == 1 and _linha(2).duplicado_de == 1


async def test_falha_no_meio_da_gravacao_nao_deixa_meio_termo(banco, monkeypatch):
    arq = _gravar(banco, "contrato.pdf", sint.pdf_texto(2))
    _anexo(1, arq, "contrato.pdf")
    ler_anexo(1, _config())
    antes_paginas = [(p.numero, p.texto) for p in _paginas(1)]
    antes = _linha(1)
    antes_status, antes_versao, antes_texto = antes.texto_status, antes.leitura_versao, antes.texto_extraido

    def paginas_invalidas(doc):
        return [{"campo_que_nao_existe": 1, "numero": 1, "origem": "nativo", "texto": "x", "caracteres": 1}]

    monkeypatch.setattr(modulo_leitura, "_paginas_do_documento", paginas_invalidas)
    with pytest.raises(TypeError):
        ler_anexo(1, _config())

    assert [(p.numero, p.texto) for p in _paginas(1)] == antes_paginas, "páginas antigas não podem sumir"
    depois = _linha(1)
    assert (depois.texto_status, depois.leitura_versao, depois.texto_extraido) == (antes_status, antes_versao, antes_texto)


async def test_alterado_em_so_muda_com_o_status(banco):
    sentinela = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    arq = _gravar(banco, "contrato.pdf", sint.pdf_texto(1))
    _anexo(1, arq, "contrato.pdf", texto_status="ok", leitura_versao=None, alterado_em=sentinela)

    ler_anexo(1, _config())
    assert _linha(1).alterado_em == sentinela
    assert _linha(1).leitura_versao == LEITURA_VERSAO

    with sessao() as s:
        s.get(Anexo, 1).texto_status = "erro"
    ler_anexo(1, _config())
    assert _linha(1).alterado_em != sentinela


async def test_arquivo_corrompido_nao_impede_o_proximo_da_carga(banco):
    ruim = _gravar(banco, "ruim.pdf", b"%PDF-1.7\n" + b"lixo sem estrutura " * 200)
    boa = _gravar(banco, "boa.pdf", sint.pdf_texto(1))
    _anexo(1, ruim, "ruim.pdf", texto_status=None)
    _anexo(2, boa, "boa.pdf", texto_status=None)

    class Prog:
        linhas: list[str] = []

        def log(self, m):
            self.linhas.append(m)

    prog = Prog()
    assert await _extrair_se_preciso(prog, 1, 1) is False
    assert await _extrair_se_preciso(prog, 2, 1) is True
    assert _linha(1).texto_status == "erro"
    assert _linha(2).texto_status == "ok"
    assert not any("%PDF" in linha or "lixo sem estrutura" in linha for linha in prog.linhas)


def test_porta_ocupada_recusa_com_codigo_2(tmp_path, capsys):
    db = tmp_path / "porta.db"
    init_db(db)
    servidor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    servidor.bind(("127.0.0.1", 0))
    servidor.listen(1)
    try:
        porta = servidor.getsockname()[1]
        codigo = reextrair_main(["--db", str(db), "--simular", "--porta", str(porta)])
    finally:
        servidor.close()

    assert codigo == 2
    assert "Pare o backend antes de reextrair" in capsys.readouterr().err


def test_somente_nao_lidos_pega_erro_nao_suportado_e_imagem_mesmo_com_versao_atual(tmp_path):
    db = tmp_path / "selecao.db"
    init_db(db)
    pasta = tmp_path / "arquivos"
    pasta.mkdir()
    casos = [
        (1, b"\x00\x01\x02" * 40, "erro", 0),
        (2, b"\x00\x01\x02" * 41, "nao_suportado", 0),
        (3, sint.png_texto(), "imagem_precisa_ocr", LEITURA_VERSAO),
        (4, sint.pdf_texto(1), "ok", LEITURA_VERSAO),
    ]
    for doc_id, dados, status, versao in casos:
        arq = _gravar(pasta, f"{doc_id}.bin", dados)
        _anexo(doc_id, arq, f"{doc_id}.bin", texto_status=status, leitura_versao=versao, file_length=len(dados))

    ids = sorted(r["anexo"] for r in reextrair(True, somente_nao_lidos=True, sem_ocr=True))

    assert ids == [1, 2, 3]


def _pdf_com_marcador(texto: str) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), texto, fontsize=12)
    dados = doc.tobytes()
    doc.close()
    return dados


def test_saida_da_cli_nao_mostra_texto_do_documento(tmp_path, capsys):
    marcador = "MARCADOR-FICTICIO-NAO-PODE-APARECER"
    db = tmp_path / "saida.db"
    init_db(db)
    pasta = tmp_path / "arquivos"
    pasta.mkdir()
    arq = _gravar(pasta, "contrato.pdf", _pdf_com_marcador(marcador))
    _anexo(1, arq, "contrato.pdf", texto_status="vazio_precisa_ocr", file_length=arq.stat().st_size)
    ler_anexo(1, _config(), gravar=False)
    assert marcador in ler_anexo(1, _config(), gravar=False).resultado.texto

    reextrair_main(["--db", str(db), "--forcar", "--sem-ocr", "--porta", "0", "--simular"])
    saida = capsys.readouterr()

    assert "anexo 1 |" in saida.out
    assert marcador not in saida.out + saida.err
    assert "Página" not in saida.out
