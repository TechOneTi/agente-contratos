from __future__ import annotations

import json
import resource
import sys
from pathlib import Path

import openpyxl
import pytest
from openpyxl.styles import Font
from openpyxl.worksheet.formula import ArrayFormula

from app.leitura.conversor import converter_para_pdf
from app.leitura.office import _planilha as _planilha_de_producao
from app.leitura.office import ler_office
from app.leitura.pdf import ConfigLeituraPdf

OLE2 = bytes.fromhex("D0CF11E0A1B11AE1")


def _planilha(tmp_path: Path, nome: str, montar) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    montar(ws)
    arq = tmp_path / nome
    wb.save(arq)
    return arq


def test_alinhamento_formula_no_meio_no_fim_e_formatacao_longe(tmp_path):
    def montar(ws):
        ws["A1"] = "a"
        ws["B1"] = "=A1"
        ws["D1"] = "d"
        ws["XFD1"].font = Font(bold=True)
        ws["A2"] = "x"
        ws["B2"] = "=A2*2"
        ws["XFD3"].font = Font(bold=True)
        ws["C4"] = "=1+1"
        ws["A5"] = "y"
        ws["XFD5"].font = Font(bold=True)

    doc = ler_office(_planilha(tmp_path, "alinha.xlsx", montar), ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.paginas[0].texto.split("\n") == ["a |  |  | d", "x", "y"]
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 3}
    assert "formulas_sem_valor" in doc.paginas[0].alertas
    assert "planilha_truncada" not in doc.paginas[0].alertas


def test_linhas_esparsas_e_formula_so_no_meio_mantem_colunas(tmp_path):
    def montar(ws):
        ws["A1"] = "primeira"
        ws["C500"] = "meio"
        ws["A1000"] = "ultima"
        ws["B700"] = "=X1"

    doc = ler_office(_planilha(tmp_path, "esparsa.xlsx", montar), ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.paginas[0].texto.split("\n") == ["primeira", " |  | meio", "ultima"]
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 1}


def test_formatacao_longe_em_cada_linha_nao_corta_teto_minimo(tmp_path):
    def montar(ws):
        for i in range(1, 501):
            ws.cell(row=i, column=1, value=f"l{i}")
            ws.cell(row=i, column=16384).font = Font(bold=True)

    doc = ler_office(_planilha(tmp_path, "formato_por_linha.xlsx", montar), ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.paginas[0].texto.split("\n") == [f"l{i}" for i in range(1, 501)]
    assert "planilha_truncada" not in doc.paginas[0].alertas


def test_formula_compartilhada_sem_cache_conta_cada_celula(tmp_path):
    import re
    import zipfile

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    ws["A1"], ws["A2"], ws["A3"] = 1, 2, 3
    ws["B1"], ws["B2"], ws["B3"] = "=A1*2", "=A2*2", "=A3*2"
    base = tmp_path / "base.xlsx"
    wb.save(base)
    with zipfile.ZipFile(base) as origem:
        xml = origem.read("xl/worksheets/sheet1.xml").decode("utf-8")
        xml = re.sub(r'<c r="B1"([^>]*)><f>A1\*2</f><v\s*/></c>', r'<c r="B1"\1><f t="shared" ref="B1:B3" si="0">A1*2</f><v/></c>', xml)
        xml = re.sub(r'<c r="B2"([^>]*)><f>A2\*2</f><v\s*/></c>', r'<c r="B2"\1><f t="shared" si="0"/><v/></c>', xml)
        xml = re.sub(r'<c r="B3"([^>]*)><f>A3\*2</f><v\s*/></c>', r'<c r="B3"\1><f t="shared" si="0"/><v/></c>', xml)
        assert xml.count('t="shared"') == 3, "o XML do openpyxl mudou: ajustar a sonda"
        arq = tmp_path / "compartilhada.xlsx"
        with zipfile.ZipFile(arq, "w", zipfile.ZIP_DEFLATED) as destino:
            for item in origem.infolist():
                dados = xml.encode("utf-8") if item.filename == "xl/worksheets/sheet1.xml" else origem.read(item.filename)
                destino.writestr(item, dados)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 3}
    assert doc.paginas[0].texto.split("\n") == ["1", "2", "3"]


def test_formula_matricial_sem_cache_gera_alerta(tmp_path):
    def montar(ws):
        ws["A1"] = "antes"
        ws["B2"] = ArrayFormula("B2", "=SUM(A1:A3*A1:A3)")
        ws["A3"] = "depois"

    doc = ler_office(_planilha(tmp_path, "matricial.xlsx", montar), ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 1}
    assert "formulas_sem_valor" in doc.paginas[0].alertas


def test_conversor_aplica_teto_de_memoria_no_filho(tmp_path):
    registro = tmp_path / "limite.json"
    falso = tmp_path / "soffice_limite"
    falso.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, resource, sys\n"
        "args = sys.argv[1:]\n"
        f"pathlib.Path({str(registro)!r}).write_text(json.dumps(list(resource.getrlimit(resource.RLIMIT_AS))))\n"
        "saida = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "entrada = pathlib.Path(args[-1])\n"
        "(saida / (entrada.stem + '.pdf')).write_bytes(b'%PDF-1.4 falso')\n",
        encoding="utf-8",
    )
    falso.chmod(0o755)
    arq = tmp_path / "antigo.doc"
    arq.write_bytes(OLE2 + b"\x00" * 512)
    converter_para_pdf(arq, tmp_path / "trabalho", "doc", soffice_bin=str(falso), memoria_mb=512)

    soft, _hard = json.loads(registro.read_text(encoding="utf-8"))
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    esperado = 512 * 1024 * 1024
    if hard != resource.RLIM_INFINITY:
        esperado = min(esperado, hard)
    assert soft == esperado


class _Falsa:
    def __init__(self, linhas):
        self._linhas = linhas

    def iter_rows(self, values_only: bool = False):
        return iter(self._linhas)


def _celula_oraculo(valor) -> str:
    if valor is None or valor == "":
        return ""
    return str(valor)


def _oraculo(valores_linhas, formulas_linhas, max_celulas: int):
    linhas, sem, percorridas, com_valor = [], 0, 0, 0
    for vals, forms in zip(valores_linhas, formulas_linhas):
        comp = 0
        for i in range(max(len(vals), len(forms))):
            v = vals[i] if i < len(vals) else None
            f = forms[i] if i < len(forms) else None
            if (v is not None and v != "") or (v is None and isinstance(f, str) and f.startswith("=")):
                comp = i + 1
        cortados = [vals[i] if i < len(vals) else None for i in range(comp)]
        n_valores = sum(1 for v in cortados if v is not None and v != "")
        if percorridas + comp > max_celulas * 10 or com_valor + n_valores > max_celulas:
            return linhas, sem, True
        percorridas += comp
        com_valor += n_valores
        sem += sum(
            1 for i in range(comp)
            if (vals[i] if i < len(vals) else None) is None
            and isinstance(forms[i] if i < len(forms) else None, str)
            and (forms[i] if i < len(forms) else "").startswith("=")
        )
        celulas = [_celula_oraculo(v) for v in cortados]
        while celulas and celulas[-1] == "":
            celulas.pop()
        texto = " | ".join(celulas)
        if texto:
            linhas.append(texto)
    return linhas, sem, False


@pytest.mark.parametrize("semente", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("max_celulas", [1000, 1_000_000])
def test_planilha_bate_com_oraculo_em_linhas_aleatorias(semente, max_celulas):
    import random

    sorteio = random.Random(semente)
    valores_linhas, formulas_linhas = [], []
    for _ in range(400):
        tamanho = sorteio.choice([0, 1, 2, 3, 5, 8, 13])
        vals, forms = [], []
        for _i in range(tamanho):
            escolha = sorteio.random()
            if escolha < 0.25:
                vals.append(sorteio.choice(["x", "texto", 0, 7]))
                forms.append(None)
            elif escolha < 0.40:
                vals.append("")
                forms.append(None)
            elif escolha < 0.55:
                vals.append(None)
                forms.append("=A1*2")
            elif escolha < 0.60:
                vals.append(None)
                forms.append("rótulo sem igual")
            else:
                vals.append(None)
                forms.append(None)
        if sorteio.random() < 0.1:
            vals += [None] * 16_000
            forms += [None] * 16_000
        valores_linhas.append(tuple(vals))
        formulas_linhas.append(tuple(forms))

    esperado = _oraculo(valores_linhas, formulas_linhas, max_celulas)
    obtido = _planilha_de_producao(_Falsa(valores_linhas), _Falsa(formulas_linhas), max_celulas)
    assert obtido == esperado
