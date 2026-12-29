from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.diagnostico_leitura as diag
from app.diagnostico_leitura import coletar, extensao_normalizada, main
from app.models import Analise, Anexo, Base, Contrato
from app.sonda_pdf import sondar_pdf, sondar_pdf_isolado

BACKEND = Path(__file__).resolve().parent.parent
FIXTURE_TYPE3 = Path(__file__).parent / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"

SENTINELA = "SENTINELA CONFIDENCIAL REAJUSTE IPCA ZXQW"
TRECHOS_SENTINELA = ("SENTINELA CONFIDENCIAL REAJUSTE", "CONFIDENCIAL REAJUSTE IPCA", "REAJUSTE IPCA ZXQW")
NOME_FICTICIO = "Fulano Beltrano"
TEXTO_NORMAL = (
    "Clausula primeira. O presente contrato tem como objeto a prestacao de servicos de limpeza predial, "
    "conforme as condicoes descritas na proposta que integra este instrumento. O prazo de vigencia e de doze "
    "meses, contados da data de assinatura, podendo ser prorrogado por acordo das partes. Os precos serao "
    "reajustados anualmente de acordo com a variacao do indice acordado entre as partes. As partes se "
    "comprometem a manter sigilo sobre as informacoes trocadas durante a execucao do contrato."
)


def _pdf(caminho: Path, texto: str) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), texto, fontsize=9, fontname="helv")
    doc.save(str(caminho))
    doc.close()
    return caminho


def _anexo(
    id_: int,
    contrato: int,
    *,
    arquivo: Path | None = None,
    nome: str = "documento.pdf",
    content_type: str | None = "application/pdf",
    download: str = "baixado",
    categoria: str | None = "principal",
    texto_status: str | None = "ok",
    texto: str | None = None,
    paginas: int | None = None,
) -> Anexo:
    return Anexo(
        attached_document_id=id_,
        agreement_header_id=contrato,
        file_name=nome,
        content_type=content_type,
        categoria=categoria,
        download_status=download,
        local_path=str(arquivo) if arquivo else None,
        texto_extraido=texto,
        paginas=paginas,
        texto_status=texto_status,
    )


def _banco(pasta: Path, contratos=(), anexos=(), analises=()) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "contratos.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add_all([*contratos, *anexos, *analises])
        s.commit()
    engine.dispose()
    return db


def _contrato(numero: int, origem: str | None = "contrato", agreement_number: str | None = None) -> Contrato:
    return Contrato(
        agreement_header_id=numero,
        agreement_number=agreement_number or f"2024/{numero}",
        origem=origem,
    )


def _sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _estado_da_pasta(pasta: Path, modo: str) -> tuple[list[str], dict[str, str]]:
    nomes = sorted(str(p.relative_to(pasta)) for p in pasta.rglob("*") if p.is_file())
    hashes = {n: _sha256(pasta / n) for n in nomes if not (modo == "wal" and n.endswith("-shm"))}
    return nomes, hashes


def _banco_com_varios_casos(pasta: Path) -> Path:
    agora = datetime.now(timezone.utc)
    contratos = [
        _contrato(101, "contrato"),
        _contrato(102, None),
        _contrato(103, "contrato"),
        _contrato(104, "contrato"),
    ]
    anexos = [
        _anexo(1001, 101, categoria="principal", texto_status="ok", texto="abc", paginas=3),
        _anexo(1002, 101, categoria="suporte", texto_status="ok", texto="x" * 10, paginas=1),
        _anexo(1003, 102, categoria=None, content_type="image/png", texto_status="vazio_precisa_ocr", paginas=None),
        _anexo(1004, 103, categoria="contrato", content_type=None, download="pendente", texto_status=None),
        _anexo(1005, 104, categoria="principal", download="erro", texto_status="ilegivel_precisa_ocr",
               texto="lixo", paginas=2),
        _anexo(1006, 104, categoria=None, content_type="application/vnd.openxmlformats", texto_status="nao_suportado"),
        _anexo(1007, 101, categoria="suporte", download="ignorado", texto_status=None),
    ]
    analises = [
        Analise(agreement_header_id=101, analisado_em=agora, precisa_revisao=False),
        Analise(agreement_header_id=102, motivo_sem_analise="Sem texto legível.", precisa_revisao=True),
        Analise(agreement_header_id=104, analisado_em=agora, precisa_revisao=True),
    ]
    return _banco(pasta, contratos, anexos, analises)


def test_totais_batem_com_sql_de_referencia(tmp_path):
    db = _banco_com_varios_casos(tmp_path / "dados")
    dados = coletar(db, analisar_arquivos=False)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        def ref(sql: str):
            return con.execute(sql).fetchall()

        assert dados["contratos_total"] == ref("SELECT COUNT(*) FROM contratos")[0][0]
        assert dados["contratos_por_origem"] == dict(
            ref("SELECT COALESCE(origem,'(vazio)'), COUNT(*) FROM contratos GROUP BY 1"))
        assert dados["anexos_total"] == ref("SELECT COUNT(*) FROM anexos")[0][0]
        assert dados["anexos_por_download_status"] == dict(
            ref("SELECT COALESCE(download_status,'(vazio)'), COUNT(*) FROM anexos GROUP BY 1"))
        assert dados["anexos_por_texto_status"] == dict(
            ref("SELECT COALESCE(texto_status,'(vazio)'), COUNT(*) FROM anexos GROUP BY 1"))
        assert dados["anexos_por_content_type"] == dict(
            ref("SELECT COALESCE(content_type,'(vazio)'), COUNT(*) FROM anexos GROUP BY 1"))
        por_categoria: dict[str, dict[str, int]] = {}
        for categoria, status, n in ref(
            "SELECT COALESCE(categoria,'(vazio)'), COALESCE(texto_status,'(vazio)'), COUNT(*) "
            "FROM anexos GROUP BY 1,2"
        ):
            por_categoria.setdefault(categoria, {})[status] = n
        assert dados["anexos_por_categoria_e_texto_status"] == por_categoria
        assert dados["paginas_caracteres_por_texto_status"] == {
            status: {"anexos": n, "paginas": paginas, "caracteres": caracteres}
            for status, n, paginas, caracteres in ref(
                "SELECT COALESCE(texto_status,'(vazio)'), COUNT(*), SUM(COALESCE(paginas,0)), "
                "SUM(COALESCE(LENGTH(texto_extraido),0)) FROM anexos GROUP BY 1"
            )
        }
        assert dados["ia"] == {
            "contratos_com_analise": ref(
                "SELECT COUNT(DISTINCT agreement_header_id) FROM analises WHERE analisado_em IS NOT NULL")[0][0],
            "contratos_com_motivo_sem_analise": ref(
                "SELECT COUNT(DISTINCT agreement_header_id) FROM analises WHERE motivo_sem_analise IS NOT NULL"
            )[0][0],
            "contratos_sem_registro_de_analise": ref(
                "SELECT COUNT(*) FROM contratos k WHERE NOT EXISTS "
                "(SELECT 1 FROM analises a WHERE a.agreement_header_id = k.agreement_header_id)")[0][0],
            "precisa_revisao": ref("SELECT COUNT(*) FROM analises WHERE precisa_revisao = 1")[0][0],
        }
    finally:
        con.close()
    assert dados["contratos_total"] == 4 and dados["anexos_total"] == 7
    assert "(vazio)" in dados["anexos_por_texto_status"]
    assert dados["ia"]["contratos_com_motivo_sem_analise"] == 1
    assert dados["ia"]["contratos_sem_registro_de_analise"] == 1


def test_saida_nao_contem_texto_nem_nome_de_arquivo(tmp_path, capsys):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    pdf = _pdf(pasta / f"{NOME_FICTICIO}.pdf", f"{SENTINELA}. {TEXTO_NORMAL}")
    db = _banco(
        pasta,
        contratos=[_contrato(101)],
        anexos=[_anexo(1, 101, arquivo=pdf, nome=f"{NOME_FICTICIO}.pdf", texto=f"{SENTINELA}. {TEXTO_NORMAL}",
                       paginas=1)],
    )
    saida = tmp_path / "saida"
    saida.mkdir()

    assert main(["--db", str(db)]) == 0
    stdout = capsys.readouterr().out
    assert main(["--db", str(db), "--saida", str(saida / "r.md"), "--json", str(saida / "r.json")]) == 0
    capsys.readouterr()
    gravados = (saida / "r.md").read_text(encoding="utf-8") + (saida / "r.json").read_text(encoding="utf-8")

    proibidos = ("ZXQW", "Fulano", "Beltrano", SENTINELA, *TRECHOS_SENTINELA)
    for texto in (stdout, gravados):
        for termo in proibidos:
            assert termo not in texto, f"a saída não pode conter {termo!r}"
    assert "# Diagnóstico de leitura" in stdout
    assert "pdf" in stdout


@pytest.mark.parametrize("modo", ["delete", "wal"])
def test_banco_nao_e_alterado(tmp_path, modo):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    pdf = _pdf(pasta / "documento.pdf", TEXTO_NORMAL)
    db = _banco(pasta, contratos=[_contrato(101)],
                anexos=[_anexo(1, 101, arquivo=pdf, texto=TEXTO_NORMAL, paginas=1)])
    escritor = None
    if modo == "wal":
        escritor = sqlite3.connect(db)
        escritor.execute("PRAGMA journal_mode=wal")
        escritor.execute("INSERT INTO contratos (agreement_header_id, has_attachments) VALUES (999, 0)")
        escritor.commit()
        assert (pasta / "contratos.db-wal").stat().st_size > 0
    try:
        antes = _estado_da_pasta(pasta, modo)
        hash_antes = _sha256(db)
        assert main(["--db", str(db), "--saida", str(tmp_path / "r.md"), "--json", str(tmp_path / "r.json")]) == 0
        depois = _estado_da_pasta(pasta, modo)
        hash_depois = _sha256(db)
    finally:
        if escritor is not None:
            escritor.close()
    assert hash_depois == hash_antes
    assert depois == antes
    if modo == "wal":
        assert "contratos.db-wal" in antes[1]
        assert "contratos.db-shm" in antes[0]


def test_type3_e_legibilidade_na_tabela(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    type3 = shutil.copy(FIXTURE_TYPE3, pasta / "impresso_outlook.pdf")
    normal = _pdf(pasta / "normal.pdf", TEXTO_NORMAL)
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[
        _anexo(1, 101, arquivo=Path(type3), texto_status="ilegivel_precisa_ocr"),
        _anexo(2, 101, arquivo=normal, texto=TEXTO_NORMAL, paginas=1),
    ])
    por_id = {a["anexo"]: a for a in coletar(db)["anexos"]}
    assert por_id[1]["type3_sem_tounicode"] >= 1
    assert por_id[1]["erro_sonda"] is None
    assert por_id[2]["type3_sem_tounicode"] == 0
    assert por_id[2]["prop_legivel"] > 0.85
    assert por_id[2]["erro_sonda"] is None


def test_duplicados_por_sha256(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    a = _pdf(pasta / "a.pdf", TEXTO_NORMAL)
    b = shutil.copy(a, pasta / "b.pdf")
    c = _pdf(pasta / "c.pdf", "Outro documento, com outro conteudo, sem relacao nenhuma com o primeiro.")
    link = pasta / "link.pdf"
    link.symlink_to(a)
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[
        _anexo(1, 101, arquivo=a),
        _anexo(2, 101, arquivo=Path(b)),
        _anexo(3, 101, arquivo=c),
        _anexo(4, 101, arquivo=link),
    ])
    dados = coletar(db)
    assert dados["arquivos_analisados"] is True
    assert dados["arquivos"]["duplicados"] == [[1, 2]]
    assert dados["arquivos"]["duplicados_grupos"] == 1
    assert dados["arquivos"]["duplicados_anexos"] == 2
    assert dados["arquivos"]["baixados_sem_arquivo_local"] == 1
    por_id = {x["anexo"]: x for x in dados["anexos"]}
    assert por_id[4]["type3_sem_tounicode"] is None
    assert por_id[4]["prop_legivel"] is None
    assert por_id[4]["erro_sonda"] is None


ESQUEMA_ANTIGO = """
CREATE TABLE contratos (agreement_header_id INTEGER PRIMARY KEY, agreement_number TEXT, origem TEXT);
CREATE TABLE anexos (
    attached_document_id INTEGER PRIMARY KEY, agreement_header_id INTEGER, file_name TEXT,
    content_type TEXT, download_status TEXT, local_path TEXT, texto_extraido TEXT,
    paginas INTEGER, texto_status TEXT
);
CREATE TABLE analises (
    id INTEGER PRIMARY KEY, agreement_header_id INTEGER UNIQUE, analisado_em TEXT,
    motivo_sem_analise TEXT, precisa_revisao INTEGER
);
INSERT INTO contratos VALUES (101, '2024/101', 'contrato');
INSERT INTO anexos VALUES (1, 101, 'documento.pdf', 'application/pdf', 'baixado', NULL, 'abc', 1, 'ok');
"""


def test_colunas_opcionais(tmp_path, capsys):
    antigo = tmp_path / "antigo.db"
    con = sqlite3.connect(antigo)
    con.executescript(ESQUEMA_ANTIGO)
    con.commit()
    con.close()
    dados = coletar(antigo, analisar_arquivos=False)
    assert "categoria" not in dados["colunas_opcionais"]
    assert dados["anexos_por_categoria_e_texto_status"] is None
    assert dados["leitura_nova"] is None
    assert dados["anexos"][0]["categoria"] is None
    assert main(["--db", str(antigo), "--sem-arquivos"]) == 0
    texto = capsys.readouterr().out
    assert "## Por categoria" not in texto
    assert "## Leitura nova" not in texto
    assert "Categoria" not in texto

    novo = _banco(tmp_path / "novo", contratos=[_contrato(101)], anexos=[_anexo(1, 101, texto=None)])
    con = sqlite3.connect(novo)
    con.execute("UPDATE anexos SET leitura_origem='ocr', confianca_ocr_media=91.5, paginas_baixa_confianca=2")
    con.commit()
    con.close()
    dados = coletar(novo, analisar_arquivos=False)
    assert dados["colunas_opcionais"] == [
        "categoria", "leitura_origem", "confianca_ocr_media", "paginas_baixa_confianca"]
    assert dados["leitura_nova"] == {
        "por_leitura_origem": {"ocr": 1},
        "confianca_ocr_media_media": 91.5,
        "paginas_baixa_confianca_total": 2,
    }
    linha = dados["anexos"][0]
    assert linha["leitura_origem"] == "ocr"
    assert linha["confianca_ocr_media"] == 91.5
    assert linha["paginas_baixa_confianca"] == 2
    assert main(["--db", str(novo), "--sem-arquivos"]) == 0
    texto = capsys.readouterr().out
    assert "## Leitura nova" in texto
    assert "Origem da leitura" in texto


def test_sem_arquivos(tmp_path, monkeypatch, capsys):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    pdf = _pdf(pasta / "documento.pdf", TEXTO_NORMAL)
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[_anexo(1, 101, arquivo=pdf, texto=TEXTO_NORMAL)])

    def proibido(*_args, **_kwargs):
        raise AssertionError("com --sem-arquivos a sonda e o SHA-256 não podem rodar")

    monkeypatch.setattr(diag, "sondar_pdf_isolado", proibido)
    monkeypatch.setattr(diag, "_sha256", proibido)
    dados = coletar(db, analisar_arquivos=False)
    assert dados["arquivos_analisados"] is False
    assert dados["arquivos"] is None
    assert dados["anexos"][0]["type3_sem_tounicode"] is None
    assert dados["anexos"][0]["prop_legivel"] is None
    assert main(["--db", str(db), "--sem-arquivos"]) == 0
    assert "## Arquivos e duplicados" not in capsys.readouterr().out


def test_codigos_de_saida(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "nao_existe.db")]) == 1
    err = capsys.readouterr().err
    assert "Banco não encontrado" in err
    assert "Traceback" not in err

    ruim = tmp_path / "texto.db"
    ruim.write_bytes(b"isto nao e um banco SQLite\n" * 50)
    assert main(["--db", str(ruim), "--sem-arquivos"]) == 1
    err = capsys.readouterr().err
    assert "não é um banco SQLite" in err
    assert "Traceback" not in err

    vazio = tmp_path / "vazio.db"
    sqlite3.connect(vazio).close()
    assert main(["--db", str(vazio), "--sem-arquivos"]) == 1
    err = capsys.readouterr().err
    assert "anexos" in err and "Traceback" not in err

    db = _banco_com_varios_casos(tmp_path / "dados")
    assert main(["--db", str(db), "--saida", str(tmp_path / "pasta_que_nao_existe" / "r.md")]) == 2
    err = capsys.readouterr().err
    assert "pasta" in err.lower()
    assert "Traceback" not in err
    assert main(["--db", str(db), "--json", str(tmp_path / "nao_existe" / "d.json")]) == 2
    assert "Traceback" not in capsys.readouterr().err

    for opcao in ("--saida", "--json"):
        assert main(["--db", str(db), opcao, "", "--sem-arquivos"]) == 2, opcao
        captura = capsys.readouterr()
        assert "vazio" in captura.err and "Traceback" not in captura.err, opcao
        assert captura.out == "", f"{opcao} vazio não pode imprimir o relatório no stdout"


def test_saida_recusa_wal_shm_link_e_mesmo_destino(tmp_path, capsys):
    pasta = tmp_path / "dados"
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[_anexo(1, 101)])
    sufixos = ("-wal", "-shm", "-journal")
    for sufixo in sufixos:
        (pasta / f"contratos.db{sufixo}").write_bytes(b"conteudo que nao pode mudar\n" * 4)
    antes_db = _sha256(db)
    antes_auxiliares = {s: _sha256(pasta / f"contratos.db{s}") for s in sufixos}

    alvo_real = tmp_path / "alvo_real.json"
    alvo_real.write_text("{}", encoding="utf-8")
    antes_alvo = _sha256(alvo_real)
    link_para_banco = tmp_path / "link_banco.json"
    link_para_banco.symlink_to(db)
    link_para_arquivo = tmp_path / "link_arquivo.json"
    link_para_arquivo.symlink_to(alvo_real)
    hard_link_para_banco = tmp_path / "hard_banco.json"
    try:
        os.link(db, hard_link_para_banco)
    except OSError:
        pytest.skip("o sistema de arquivos não aceita link físico")

    destinos = {
        "-wal": pasta / "contratos.db-wal",
        "-shm": pasta / "contratos.db-shm",
        "-journal": pasta / "contratos.db-journal",
        "o próprio banco": db,
        "link para o banco": link_para_banco,
        "link para arquivo": link_para_arquivo,
        "link físico para o banco": hard_link_para_banco,
    }
    for opcao in ("--saida", "--json"):
        for nome, destino in destinos.items():
            assert main(["--db", str(db), opcao, str(destino), "--sem-arquivos"]) == 2, f"{opcao} -> {nome}"
            err = capsys.readouterr().err
            assert "Erro:" in err and "Traceback" not in err, f"{opcao} -> {nome}"

    mesmo = tmp_path / "mesmo.md"
    assert main(["--db", str(db), "--saida", str(mesmo), "--json", str(mesmo), "--sem-arquivos"]) == 2
    assert "mesmo arquivo" in capsys.readouterr().err
    assert not mesmo.exists(), "nada deve ser gravado quando os dois destinos coincidem"

    assert _sha256(db) == antes_db
    assert {s: _sha256(pasta / f"contratos.db{s}") for s in sufixos} == antes_auxiliares
    assert _sha256(alvo_real) == antes_alvo


def test_nao_importa_config_nem_db():
    r = subprocess.run(
        [sys.executable, "-c",
         "import app.diagnostico_leitura, sys; print('app.config' in sys.modules, 'app.db' in sys.modules)"],
        cwd=BACKEND, capture_output=True, text=True, timeout=120, env=os.environ.copy(),
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "False False"


@pytest.mark.parametrize(
    "nome, esperado",
    [
        ("x.PDF", "pdf"),
        ("semext", "-"),
        ("a.tar.GZ", "outra"),
        ("a.p$d f", "pdf"),
        ("Nome.Sobrenome", "outra"),
        ("a.abcdefghijkl", "outra"),
        (None, "-"),
        ("a.", "-"),
    ],
)
def test_extensao_normalizada(nome, esperado):
    assert extensao_normalizada(nome) == esperado


def test_sonda_isolada_timeout_e_arquivo_invalido(tmp_path):
    falso = tmp_path / "nao_e_pdf.pdf"
    falso.write_bytes(b"isto nao e um PDF, so texto\n" * 20)
    for r in (sondar_pdf(falso), sondar_pdf_isolado(falso)):
        assert r.erro, "arquivo que não é PDF deve ter o motivo preenchido"
        assert r.paginas is None
        assert r.fontes_type3_sem_tounicode is None
        assert r.prop_legivel is None
        assert r.prop_palavras_comuns is None

    pdf = _pdf(tmp_path / "ok.pdf", TEXTO_NORMAL)
    lenta = sondar_pdf_isolado(pdf, timeout=0.001)
    assert lenta.erro and "passou de" in lenta.erro
    assert lenta.paginas is None and lenta.prop_legivel is None

    boa = sondar_pdf_isolado(pdf)
    assert boa.erro is None
    assert boa.paginas == 1


def test_anexo_sem_arquivo_local_conta_como_ausente(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[
        _anexo(1, 101, arquivo=pasta / "nao_existe.pdf"),
        _anexo(2, 101, arquivo=None, download="pendente"),
    ])
    dados = coletar(db)
    assert dados["arquivos"]["baixados_sem_arquivo_local"] == 1
    assert dados["arquivos"]["duplicados"] == []
