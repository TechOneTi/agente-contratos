from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.diagnostico_leitura import abrir_somente_leitura, coletar, extensao_normalizada, gerar_markdown, main
from app.models import Analise, Anexo, Base, Contrato
from app.sonda_pdf import sondar_pdf_isolado

TEXTO = (
    "Clausula primeira. O presente contrato tem como objeto a prestacao de servicos de limpeza predial, "
    "conforme as condicoes descritas na proposta. O prazo de vigencia e de doze meses."
)


def _sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _pdf(caminho: Path, texto: str | None = TEXTO) -> Path:
    doc = pymupdf.open()
    pagina = doc.new_page()
    if texto:
        pagina.insert_textbox(pymupdf.Rect(40, 40, 560, 800), texto, fontsize=9, fontname="helv")
    doc.save(str(caminho))
    doc.close()
    return caminho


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


def _contrato(n: int) -> Contrato:
    return Contrato(agreement_header_id=n, agreement_number=f"2024/{n}", origem="contrato")


def _anexo(id_: int, contrato: int, **kw) -> Anexo:
    base = dict(
        attached_document_id=id_, agreement_header_id=contrato, file_name="documento.pdf",
        content_type="application/pdf", categoria="principal", download_status="baixado",
        local_path=None, texto_extraido=None, paginas=None, texto_status="ok",
    )
    base.update(kw)
    return Anexo(**base)


def test_saida_nao_pode_apontar_para_o_proprio_banco(tmp_path):
    db = _banco(tmp_path / "dados", contratos=[_contrato(101)], anexos=[_anexo(1, 101)])
    antes = _sha256(db)
    codigo = main(["--db", str(db), "--json", str(db), "--sem-arquivos"])
    assert codigo != 0, "o diagnóstico deveria recusar gravar a saída sobre o banco"
    assert _sha256(db) == antes, "o banco foi sobrescrito pela saída do diagnóstico"


def test_conexao_de_diagnostico_recusa_escrita(tmp_path):
    db = _banco(tmp_path / "dados", contratos=[_contrato(101)], anexos=[_anexo(1, 101)])
    con = abrir_somente_leitura(db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("DELETE FROM contratos")
    finally:
        con.close()
    con = sqlite3.connect(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM contratos").fetchone()[0] == 1
    finally:
        con.close()


def test_sonda_com_pouca_memoria_nao_derruba_o_diagnostico(tmp_path):
    pdf = _pdf(tmp_path / "ok.pdf")
    r = sondar_pdf_isolado(pdf, memoria_mb=4)
    assert r.erro, "com 4 MB de memória a sonda deveria falhar com motivo, não passar"
    assert r.paginas is None and r.prop_legivel is None and r.fontes_type3_sem_tounicode is None


def test_pdf_protegido_por_senha_vira_erro_sem_conteudo(tmp_path):
    pdf = tmp_path / "protegido.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), TEXTO, fontsize=9, fontname="helv")
    doc.save(str(pdf), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="dono123", user_pw="usuario123")
    doc.close()
    r = sondar_pdf_isolado(pdf)
    assert r.erro == "PDF protegido por senha."
    assert r.prop_legivel is None and r.prop_palavras_comuns is None


def test_pdf_vazio_ou_em_branco(tmp_path):
    vazio = tmp_path / "zero.pdf"
    vazio.write_bytes(b"")
    r = sondar_pdf_isolado(vazio)
    assert r.erro and r.prop_legivel is None

    em_branco = _pdf(tmp_path / "branco.pdf", texto=None)
    r = sondar_pdf_isolado(em_branco)
    assert r.erro is None
    assert r.paginas == 1
    assert r.prop_legivel is None
    assert r.fontes_type3_sem_tounicode == 0


def test_local_path_que_e_diretorio_conta_como_ausente(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    (pasta / "subpasta.pdf").mkdir()
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[
        _anexo(1, 101, local_path=str(pasta / "subpasta.pdf")),
    ])
    dados = coletar(db)
    assert dados["arquivos"]["baixados_sem_arquivo_local"] == 1
    assert dados["anexos"][0]["erro_sonda"] is None
    assert dados["anexos"][0]["prop_legivel"] is None


def test_local_path_nao_sai_no_relatorio(tmp_path, capsys):
    pasta_db = tmp_path / "dados"
    pasta_arquivos = tmp_path / "outra_pasta_SIGILOSA_QWERTY"
    pasta_arquivos.mkdir()
    pdf = _pdf(pasta_arquivos / "arquivo_QWERTY_sigiloso.pdf")
    db = _banco(pasta_db, contratos=[_contrato(101)], anexos=[_anexo(1, 101, local_path=str(pdf))])
    assert main(["--db", str(db)]) == 0
    stdout = capsys.readouterr().out
    assert "SIGILOSA" not in stdout and "QWERTY" not in stdout
    assert main(["--db", str(db), "--saida", str(tmp_path / "r.md"), "--json", str(tmp_path / "r.json")]) == 0
    capsys.readouterr()
    gravado = (tmp_path / "r.md").read_text(encoding="utf-8") + (tmp_path / "r.json").read_text(encoding="utf-8")
    assert "SIGILOSA" not in gravado and "QWERTY" not in gravado


def test_tres_copias_formam_um_grupo_com_os_tres_ids(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    a = _pdf(pasta / "a.pdf")
    b = pasta / "b.pdf"
    b.write_bytes(a.read_bytes())
    c = pasta / "c.pdf"
    c.write_bytes(a.read_bytes())
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[
        _anexo(3, 101, local_path=str(c)), _anexo(1, 101, local_path=str(a)), _anexo(2, 101, local_path=str(b)),
    ])
    dados = coletar(db)
    assert dados["arquivos"]["duplicados"] == [[1, 2, 3]]
    assert dados["arquivos"]["duplicados_anexos"] == 3


@pytest.mark.parametrize("nome, esperado", [
    ("Contrato Ação Ñandú.PDF", "pdf"),
    ("Relatório final.DOCX", "docx"),
    ("planilha.xlsx ", "xlsx"),
    ("\\\\servidor\\pasta\\x.PDF", "pdf"),
    ("", "-"),
])
def test_extensao_com_acento_e_caminho(nome, esperado):
    assert extensao_normalizada(nome) == esperado


def test_nome_com_acento_nao_sai_no_relatorio(tmp_path):
    pasta = tmp_path / "dados"
    pasta.mkdir()
    pdf = _pdf(pasta / "x.pdf")
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[
        _anexo(1, 101, file_name="Relatório Ação José Ñ.pdf", local_path=str(pdf), texto_status="ok"),
    ])
    dados = coletar(db)
    md = gerar_markdown(dados)
    assert "José" not in md and "Ação" not in md
    assert dados["anexos"][0]["extensao"] == "pdf"


def test_banco_sem_linhas_roda_sem_erro(tmp_path, capsys):
    db = _banco(tmp_path / "vazio")
    assert main(["--db", str(db)]) == 0
    texto = capsys.readouterr().out
    assert "# Diagnóstico de leitura" in texto
    assert "Nenhum anexo." in texto
    dados = coletar(db)
    assert dados["contratos_total"] == 0 and dados["anexos_total"] == 0 and dados["anexos"] == []
    assert dados["ia"]["contratos_sem_registro_de_analise"] == 0


def test_saida_json_tem_permissao_0600_mesmo_se_ja_existia(tmp_path, capsys):
    db = _banco(tmp_path / "dados", contratos=[_contrato(101)], anexos=[_anexo(1, 101)])
    alvo = tmp_path / "d.json"
    alvo.write_text("{}", encoding="utf-8")
    alvo.chmod(0o644)
    assert main(["--db", str(db), "--json", str(alvo), "--sem-arquivos"]) == 0
    capsys.readouterr()
    assert oct(alvo.stat().st_mode & 0o777) == "0o600"
    dados = json.loads(alvo.read_text(encoding="utf-8"))
    assert dados["contratos_total"] == 1


def test_markdown_escapa_barra_vertical_na_tabela(tmp_path):
    db = _banco(tmp_path / "dados", contratos=[_contrato(101)],
                anexos=[_anexo(1, 101, content_type="application/x|estranho", download_status="pendente")])
    md = gerar_markdown(coletar(db, analisar_arquivos=False))
    assert "application/x\\|estranho" in md


def test_sem_tabela_analises_falha_com_codigo_1(tmp_path, capsys):
    db = tmp_path / "sem_analises.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE contratos (agreement_header_id INTEGER PRIMARY KEY, agreement_number TEXT, origem TEXT);"
        "CREATE TABLE anexos (attached_document_id INTEGER PRIMARY KEY, agreement_header_id INTEGER, "
        "file_name TEXT, content_type TEXT, download_status TEXT, local_path TEXT, texto_extraido TEXT, "
        "paginas INTEGER, texto_status TEXT);"
    )
    con.commit()
    con.close()
    assert main(["--db", str(db), "--sem-arquivos"]) == 1
    err = capsys.readouterr().err
    assert "analises" in err and "Traceback" not in err


def test_arquivo_em_pasta_sem_permissao_nao_derruba_o_diagnostico(tmp_path, capsys):
    import os

    pasta = tmp_path / "dados"
    pasta.mkdir()
    fechada = tmp_path / "fechada"
    fechada.mkdir()
    pdf = _pdf(fechada / "x.pdf")
    db = _banco(pasta, contratos=[_contrato(101)], anexos=[_anexo(1, 101, local_path=str(pdf))])
    fechada.chmod(0o000)
    try:
        if os.access(pdf, os.F_OK):
            pytest.skip("permissão não se aplica (provavelmente root)")
        dados = coletar(db)
        assert dados["arquivos"]["baixados_sem_arquivo_local"] == 1
        assert main(["--db", str(db)]) == 0
        assert "Traceback" not in capsys.readouterr().err
    finally:
        fechada.chmod(0o755)
