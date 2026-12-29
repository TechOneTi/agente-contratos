from __future__ import annotations

import datetime
import re
import zipfile
from pathlib import Path

import openpyxl
from openpyxl.styles import Font

from app.config import Settings
from app.leitura.office import ler_office
from app.leitura.pdf import ConfigLeituraPdf


def _planilha(tmp_path: Path, nome: str, montar) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    montar(ws)
    arq = tmp_path / nome
    wb.save(arq)
    return arq


def test_xlsx_reset_dimensions_mantem_colunas_e_conta_formulas_certas(tmp_path):
    def montar(ws):
        ws["B2"] = "bb"
        ws["C2"] = "=1+1"
        ws["A4"] = "a4"
        ws["D4"] = 5
        ws["C5"] = "so C"
        ws["C7"] = "=SUM(C2:C2)"
        ws["E8"] = datetime.datetime(2026, 12, 3, 14, 30)
        ws["F8"] = 12.0
        ws["XFD1"].font = Font(bold=True)

    doc = ler_office(_planilha(tmp_path, "layout.xlsx", montar), ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 2}
    assert "formulas_sem_valor" in doc.paginas[0].alertas
    assert doc.paginas[0].texto == " | bb\na4 |  |  | 5\n |  | so C\n |  |  |  | 03/12/2026 14:30 | 12"


def test_xlsx_300_linhas_com_formato_em_xfd1_saem_ok(tmp_path):
    def montar(ws):
        for i in range(1, 301):
            ws.cell(row=i, column=1, value=f"linha fictícia {i}")
        ws["XFD1"].font = Font(bold=True)

    doc = ler_office(_planilha(tmp_path, "longa.xlsx", montar), ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.paginas[0].texto.split("\n") == [f"linha fictícia {i}" for i in range(1, 301)]
    assert "planilha_truncada" not in doc.paginas[0].alertas


def test_xlsx_formula_com_cache_nao_conta_e_sem_cache_conta_na_coluna_certa(tmp_path):
    def montar(ws):
        ws["A1"] = 2
        ws["A2"] = "=A1*3"
        ws["B3"] = "=A1+1"
        ws["A5"] = "x"
        ws["XFD1"] = "=2+2"

    arq = _planilha(tmp_path, "cache.xlsx", montar)
    com_cache = tmp_path / "cache_com_valor.xlsx"
    with zipfile.ZipFile(arq) as origem, zipfile.ZipFile(com_cache, "w", zipfile.ZIP_DEFLATED) as destino:
        for item in origem.infolist():
            dados = origem.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                texto = dados.decode("utf-8")
                texto, n = re.subn(r'(<c r="A2"[^>]*><f>A1\*3</f>)<v\s*/>|(<c r="A2"[^>]*><f>A1\*3</f>)<v></v>',
                                   lambda m: (m.group(1) or m.group(2)) + "<v>6</v>", texto)
                assert n == 1, "o XML gerado pelo openpyxl mudou: ajustar a sonda"
                dados = texto.encode("utf-8")
            destino.writestr(item, dados)

    doc = ler_office(com_cache, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 2}
    assert doc.paginas[0].texto.split("\n") == ["2", "6", "x"]


def test_xlsx_teto_minimo_formato_em_xfd1_nao_corta_planilha_pequena(tmp_path):
    configuracao = Settings(_env_file=None, leitura_planilha_max_celulas=1000)
    assert configuracao.leitura_planilha_max_celulas == 1000

    def montar(ws):
        for i in range(1, 31):
            ws.cell(row=i, column=1, value=f"linha fictícia {i}")
        ws["XFD1"].font = Font(bold=True)

    cfg = ConfigLeituraPdf(planilha_max_celulas=configuracao.leitura_planilha_max_celulas)
    doc = ler_office(_planilha(tmp_path, "pequena_xfd.xlsx", montar), cfg)
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert len(doc.paginas[0].texto.split("\n")) == 30
