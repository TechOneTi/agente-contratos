import json
import sqlite3
from decimal import Decimal

import pytest
from sqlalchemy import delete, inspect
from sqlalchemy.exc import IntegrityError

from app import arquivar_acordos
from app import db as db_mod
from app.ai import analisar as modulo
from app.ai.analisar import analisar_contrato, pos_processar
from app.ai.esquema import RespostaV2, validar_resposta_v2
from app.ai.prompt import montar_mensagem
from app.config import Settings
from app.db import init_db, sessao
from app.models import Analise, Anexo, Conferencia, Contrato, PaginaAnexo
from app.pdf_text import STATUS_COBERTURA_INCOMPLETA, STATUS_COM_TEXTO, STATUS_NAO_LIDOS, STATUS_PARCIAL

COLUNAS_NOVAS_ANEXOS = [
    "tipo_real", "hash_sha256", "leitura_origem", "leitura_motivo", "leitura_versao",
    "paginas_ocr", "paginas_baixa_confianca", "confianca_ocr_media", "duplicado_de",
]

CONTRATO = {
    "agreement_header_id": 1, "agreement_number": "C-1", "supplier": "Fornecedor X",
    "procurement_bu": "BU", "description": "Serviços", "start_date": "2025-01-01", "end_date": "2026-12-10",
}
TEXTO_REAJUSTE = "Os preços serão reajustados anualmente pelo IPCA."
TEXTO_SIGILO = "As partes manterão sigilo das informações."


def popular(db_file, com_paginas: bool) -> None:
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="A-1", supplier="F1", amount=Decimal("10.25"),
                       status="Ativo", revision_number=4))
        s.add(Contrato(agreement_header_id=2, agreement_number="A-2", supplier="F2", amount=Decimal("0.10"),
                       origem="contrato"))
        s.flush()
        s.add(Anexo(attached_document_id=11, agreement_header_id=1, file_name="x.pdf", datatype_code="FILE",
                    texto_status="ok", texto_extraido="Texto sintético um."))
        s.add(Anexo(attached_document_id=12, agreement_header_id=1, file_name="y.pdf", datatype_code="FILE",
                    texto_status="erro"))
        s.add(Anexo(attached_document_id=13, agreement_header_id=2, file_name="z.pdf", datatype_code="FILE",
                    texto_status="ok", texto_extraido="Texto sintético dois."))
        s.flush()
        s.add(Analise(agreement_header_id=1, indice_reajuste="IPCA", resumo="resumo sintético"))
        s.add(Conferencia(agreement_header_id=2, indice_reajuste="IGPM"))
        if com_paginas:
            s.add(PaginaAnexo(attached_document_id=11, numero=1, origem="nativo", texto="um", caracteres=2))
            s.add(PaginaAnexo(attached_document_id=11, numero=2, origem="ocr", texto="dois", caracteres=4,
                              confianca_ocr=55.0, alertas=json.dumps(["baixa_confianca"])))
            s.add(PaginaAnexo(attached_document_id=13, numero=1, origem="nativo", texto="tres", caracteres=4))
    db_mod._engine.dispose()


def contagens(db_file) -> dict:
    con = sqlite3.connect(db_file)
    try:
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("contratos", "anexos", "analises", "conferencias")}
    finally:
        con.close()


def test_banco_antigo_ganha_colunas_e_tabela_e_mantem_dados(tmp_path):
    db_file = tmp_path / "antigo" / "contratos.db"
    popular(db_file, com_paginas=False)

    con = sqlite3.connect(db_file)
    for coluna in COLUNAS_NOVAS_ANEXOS:
        con.execute(f"ALTER TABLE anexos DROP COLUMN {coluna}")
    con.execute("DROP TABLE paginas_anexo")
    con.commit()
    con.close()

    def fotografia():
        con = sqlite3.connect(db_file)
        try:
            return {
                "contratos": con.execute("SELECT agreement_header_id, agreement_number, supplier, amount, status, "
                                         "revision_number FROM contratos ORDER BY 1").fetchall(),
                "anexos": con.execute("SELECT attached_document_id, agreement_header_id, file_name, texto_status, "
                                      "texto_extraido FROM anexos ORDER BY 1").fetchall(),
                "analises": con.execute("SELECT agreement_header_id, indice_reajuste, resumo FROM analises").fetchall(),
                "conferencias": con.execute("SELECT agreement_header_id, indice_reajuste FROM conferencias").fetchall(),
            }
        finally:
            con.close()

    antes = fotografia()
    assert len(antes["anexos"]) == 3 and len(antes["contratos"]) == 2

    init_db(db_file)
    inspetor = inspect(db_mod._engine)
    colunas_anexos = {c["name"] for c in inspetor.get_columns("anexos")}
    assert set(COLUNAS_NOVAS_ANEXOS) <= colunas_anexos
    assert "paginas_anexo" in inspetor.get_table_names()

    assert fotografia() == antes
    assert contagens(db_file) == {"contratos": 2, "anexos": 3, "analises": 1, "conferencias": 1}
    con = sqlite3.connect(db_file)
    colunas_sql = ", ".join(COLUNAS_NOVAS_ANEXOS)
    nulas = con.execute(f"SELECT COUNT(*) FROM anexos WHERE COALESCE({colunas_sql}) IS NOT NULL").fetchone()[0]
    con.close()
    assert nulas == 0, "linhas antigas devem ficar com as colunas novas nulas"

    init_db(db_file)
    assert fotografia() == antes


def test_grava_e_le_paginas(tmp_path):
    db_file = tmp_path / "paginas" / "contratos.db"
    popular(db_file, com_paginas=False)
    with sessao() as s:
        s.add(PaginaAnexo(attached_document_id=12, numero=2, origem="ocr", texto="segunda", caracteres=7,
                          confianca_ocr=48.5, alertas=json.dumps(["baixa_confianca"])))
        s.add(PaginaAnexo(attached_document_id=12, numero=1, origem="nativo", texto="primeira", caracteres=8))
    with sessao() as s:
        anexo = s.get(Anexo, 12)
        assert [p.numero for p in anexo.paginas_lidas] == [1, 2]
        segunda = anexo.paginas_lidas[1]
        assert segunda.origem == "ocr" and segunda.confianca_ocr == 48.5
        assert json.loads(segunda.alertas) == ["baixa_confianca"]
        assert anexo.paginas_lidas[0].alertas is None

    with pytest.raises(IntegrityError):
        with sessao() as s:
            s.add(PaginaAnexo(attached_document_id=12, numero=1, origem="nativo", texto="repetida", caracteres=8))


def contar_paginas(db_file, attached_document_id: int) -> int:
    con = sqlite3.connect(db_file)
    try:
        return con.execute("SELECT COUNT(*) FROM paginas_anexo WHERE attached_document_id = ?",
                           (attached_document_id,)).fetchone()[0]
    finally:
        con.close()


@pytest.mark.parametrize("caminho", ["orm", "orm_com_paginas_carregadas", "delete_em_massa", "sql"])
def test_excluir_anexo_apaga_paginas(tmp_path, caminho):
    db_file = tmp_path / "exclusao" / "contratos.db"
    popular(db_file, com_paginas=True)
    assert contar_paginas(db_file, 11) == 2

    if caminho == "sql":
        arquivar_acordos._apagar_acordos_no_banco()
    elif caminho == "delete_em_massa":
        with sessao() as s:
            s.execute(delete(Anexo).where(Anexo.attached_document_id == 11))
    else:
        with sessao() as s:
            anexo = s.get(Anexo, 11)
            if caminho == "orm_com_paginas_carregadas":
                assert len(anexo.paginas_lidas) == 2
            s.delete(anexo)
    db_mod._engine.dispose()

    assert contar_paginas(db_file, 11) == 0
    con = sqlite3.connect(db_file)
    try:
        assert con.execute("SELECT COUNT(*) FROM anexos WHERE attached_document_id = 11").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM paginas_anexo WHERE attached_document_id = 13").fetchone()[0] == 1
    finally:
        con.close()


def test_status_parcial_constantes():
    assert STATUS_PARCIAL == "parcial"
    assert "parcial" not in STATUS_NAO_LIDOS
    assert "parcial" in STATUS_COM_TEXTO and "ok" in STATUS_COM_TEXTO
    assert "parcial" in STATUS_COBERTURA_INCOMPLETA
    assert "ok" not in STATUS_COBERTURA_INCOMPLETA
    assert STATUS_NAO_LIDOS <= STATUS_COBERTURA_INCOMPLETA


def resposta(**extra) -> RespostaV2:
    r = {
        "documentos": [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None}],
        "reajuste": {"achados": [{"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": "D1",
                                  "pagina": 1, "trecho": "reajustados anualmente pelo IPCA"}], "sem_reajuste": None},
        "confidencialidade": {"achados": [{"documento": "D1", "pagina": 1, "trecho": "sigilo das informações"}]},
        "lgpd": {"achados": []}, "vigencia": {"achados": []},
        "resumo": "Resumo sintético.", "confianca": "alta", "observacoes": None,
    }
    r.update(extra)
    return validar_resposta_v2(json.dumps(r))


def pos(resp, anexos, settings=None):
    return pos_processar(resp, CONTRATO, anexos, montar_mensagem(CONTRATO, anexos, 100_000)[2], settings)


def anexo_texto(status: str, texto: str, nome: str = "contrato.pdf") -> dict:
    return {"file_name": nome, "data": None, "texto": texto, "texto_status": status}


def test_parcial_vai_para_a_ia_e_marca_revisao():
    texto = f"{TEXTO_REAJUSTE} {TEXTO_SIGILO}"
    dados, avisos = pos(resposta(), [anexo_texto(STATUS_PARCIAL, texto)])
    assert not any("não encontrado" in a for a in avisos) and avisos == []
    assert dados["precisa_revisao"] is True


def test_mesmo_texto_com_ok_nao_marca_revisao():
    texto = f"{TEXTO_REAJUSTE} {TEXTO_SIGILO}"
    ligadas = Settings(
        _env_file=None, auto_confirmar_indice=True, auto_confirmar_confidencialidade=True,
        auto_confirmar_lgpd=True, auto_confirmar_vigencia=True)
    dados, avisos = pos(resposta(), [anexo_texto("ok", texto)], ligadas)
    assert dados["precisa_revisao"] is False
    assert avisos == []


@pytest.fixture
def ia_mock(monkeypatch, tmp_path):
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0,
                       claude_config_dir=str(tmp_path / "claude-login"))
    monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
    return ajustes


def test_analisar_parcial_chama_ia_com_aviso(ia_mock):
    anexos = [anexo_texto(STATUS_PARCIAL, f"{TEXTO_REAJUSTE} {TEXTO_SIGILO}", nome="contrato.pdf")]
    r = analisar_contrato(CONTRATO, anexos)
    assert r["ia_chamada"] is True
    assert not r.get("motivo_sem_analise")
    assert any("lido parcialmente" in a for a in r["avisos"]), r["avisos"]
    assert r["precisa_revisao"] is True


def test_analisar_dois_parciais_usa_plural(ia_mock):
    anexos = [anexo_texto(STATUS_PARCIAL, f"{TEXTO_REAJUSTE} {TEXTO_SIGILO}", nome="a.pdf"),
              anexo_texto(STATUS_PARCIAL, TEXTO_REAJUSTE, nome="b.pdf")]
    r = analisar_contrato(CONTRATO, anexos)
    assert any("2 anexos lidos parcialmente: a.pdf, b.pdf" in a for a in r["avisos"]), r["avisos"]


def test_analisar_so_erro_nao_chama_ia(ia_mock, monkeypatch):
    def proibido(*a, **k):
        raise AssertionError("a IA não deveria ser chamada sem texto legível")

    monkeypatch.setattr(modulo, "_chamar_modelo", proibido)
    r = analisar_contrato(CONTRATO, [anexo_texto("erro", "")])
    assert r["ia_chamada"] is False
    assert r["motivo_sem_analise"]
    assert r["precisa_revisao"] is True
