from __future__ import annotations

import zipfile
from pathlib import Path

import openpyxl
import pytest
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from app.leitura.office import _formula_sem_cache, ler_office
from app.leitura.pdf import ConfigLeituraPdf


def _trocar_no_xml(arq: Path, antigo: str, novo: str, parte: str = "xl/worksheets/sheet1.xml") -> None:
    tmp = arq.with_suffix(".troca.xlsx")
    with zipfile.ZipFile(arq) as origem, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as destino:
        for item in origem.infolist():
            dados = origem.read(item.filename)
            if item.filename == parte:
                texto = dados.decode("utf-8")
                assert antigo in texto, "trecho do XML não achado: a sonda está mal montada"
                dados = texto.replace(antigo, novo, 1).encode("utf-8")
            destino.writestr(item, dados)
    tmp.replace(arq)


def _planilha_matricial_e_tabela(tmp_path: Path, nome: str) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    ws["A1"] = "antes"
    ws["B2"] = ArrayFormula("B2", "=SUM(A1:A3*A1:A3)")
    ws["C3"] = DataTableFormula(ref="C3:C4", r1="A1")
    ws["A5"] = "depois"
    arq = tmp_path / nome
    wb.save(arq)
    return arq


def test_matricial_com_valor_em_cache_nao_alerta(tmp_path):
    arq = tmp_path / "matricial_cache.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    ws["A1"] = "antes"
    ws["B2"] = ArrayFormula("B2", "=SUM(A1:A3*A1:A3)")
    ws["A3"] = "depois"
    wb.save(arq)
    _trocar_no_xml(arq, '<f t="array" ref="B2">SUM(A1:A3*A1:A3)</f><v />', '<f t="array" ref="B2">SUM(A1:A3*A1:A3)</f><v>3</v>')

    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {}
    assert "formulas_sem_valor" not in doc.paginas[0].alertas
    assert doc.paginas[0].texto.split("\n") == ["antes", " | 3", "depois"]


def test_tabela_de_dados_com_valor_em_cache_nao_alerta(tmp_path):
    arq = tmp_path / "tabela_cache.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    ws["A1"] = "antes"
    ws["C3"] = DataTableFormula(ref="C3:C4", r1="A1")
    ws["A5"] = "depois"
    wb.save(arq)
    _trocar_no_xml(arq, '<f t="dataTable" ref="C3:C4" r1="A1" /><v />', '<f t="dataTable" ref="C3:C4" r1="A1" /><v>7</v>')

    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {}
    assert "formulas_sem_valor" not in doc.paginas[0].alertas


def test_matricial_comum_e_tabela_somam_na_planilha(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    ws["A1"] = "antes"
    ws["B2"] = ArrayFormula("B2", "=SUM(A1:A3*A1:A3)")
    ws["C3"] = DataTableFormula(ref="C3:C4", r1="A1")
    ws["B4"] = "=A1"
    ws["A5"] = "depois"
    arq = tmp_path / "misturado.xlsx"
    wb.save(arq)

    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 3}
    assert doc.paginas[0].alertas.count("formulas_sem_valor") == 1
    assert doc.paginas[0].texto.split("\n") == ["antes", "depois"]


def test_alerta_so_na_planilha_com_matricial(tmp_path):
    wb = openpyxl.Workbook()
    resumo = wb.active
    resumo.title = "Resumo"
    resumo["A1"] = "antes"
    resumo["B2"] = ArrayFormula("B2", "=SUM(A1:A3*A1:A3)")
    resumo["A3"] = "depois"
    dados = wb.create_sheet("Dados")
    dados["A1"] = "valor 1"
    dados["A2"] = "valor 2"
    arq = tmp_path / "duas_planilhas.xlsx"
    wb.save(arq)

    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {"Resumo": 1}
    paginas = {p.subdocumento: p for p in doc.paginas}
    assert "formulas_sem_valor" in paginas["planilha Resumo"].alertas
    assert paginas["planilha Dados"].alertas == []
    assert paginas["planilha Dados"].texto.split("\n") == ["valor 1", "valor 2"]


@pytest.mark.parametrize(
    "valor, formula, esperado",
    [
        (None, "=A1+1", True),
        (None, ArrayFormula("B2:B3", "=SUM(A1:A3)"), True),
        (None, DataTableFormula(ref="B2:B3", r1="A1"), True),
        ("3", ArrayFormula("B2", "=SUM(A1:A3)"), False),
        (0, "=A1", False),
        (7, DataTableFormula(ref="B2:B3", r1="A1"), False),
        (0, ArrayFormula("B2", "=SUM(A1:A3)"), False),
        (None, None, False),
        (None, "texto sem igual", False),
        (None, 5, False),
        (None, ArrayFormula("B2", None), False),
    ],
)
def test_formula_sem_cache_combinacoes_de_borda(valor, formula, esperado):
    assert _formula_sem_cache(valor, formula) is esperado
