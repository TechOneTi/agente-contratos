from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.formula import DataTableFormula
from pydantic import ValidationError

from app.config import Settings
from app.leitura import processo, zip_seguro
from app.leitura.conversor import ConversaoFalhou, converter_para_pdf
from app.leitura.office import TAMANHO_PARTE, _cortar_linha, _planilha, dividir_em_partes, ler_office
from app.leitura.pdf import ConfigLeituraPdf, config_leitura_pdf
from app.leitura.processo import MOTIVO_SEM_CONVERSOR, config_de_json, config_para_json, ler_isolado
from app.leitura.zip_seguro import ZipGrandeDemais, conferir_zip, ler_entrada
from tests import office_sinteticos as off

SOFFICE = shutil.which("soffice")
sem_soffice = pytest.mark.skipif(SOFFICE is None, reason="LibreOffice (soffice) não instalado nesta máquina")
OLE2 = bytes.fromhex("D0CF11E0A1B11AE1")


def _gravar(pasta: Path, nome: str, dados: bytes) -> Path:
    arq = pasta / nome
    arq.write_bytes(dados)
    return arq


def _texto(doc) -> str:
    return "\n".join(p.texto for p in doc.paginas)


def _linhas(pagina) -> list[str]:
    return pagina.texto.split("\n")


def test_docx_paragrafo_tabela_cabecalho_rodape_notas(tmp_path):
    corpo = off.par("Contrato fictício de teste") + off.tabela(off.linha("A", "B"))
    arq = _gravar(tmp_path, "c.docx", off.docx_bytes(corpo, {
        "word/header1.xml": off.cabecalho_xml("Cabeçalho fictício"),
        "word/footer1.xml": off.rodape_xml("Rodapé fictício"),
        "word/footnotes.xml": off.notas_xml("Nota fictícia"),
    }))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "docx"
    assert all(p.origem == "office" for p in doc.paginas)
    texto = _texto(doc)
    for trecho in [
        "Contrato fictício de teste", "A | B", "[Cabeçalhos e rodapés]", "Cabeçalho fictício",
        "Rodapé fictício", "[Notas]", "Nota fictícia",
    ]:
        assert trecho in texto, trecho
    assert "separator" not in texto


def test_docx_revisao_inserido_entra_excluido_nao(tmp_path):
    corpo = (
        '<w:p><w:r><w:t>Base</w:t></w:r>'
        '<w:ins w:id="1" w:author="fictício"><w:r><w:t>INSERIDO_FICTICIO</w:t></w:r></w:ins>'
        '<w:del w:id="2" w:author="fictício"><w:r><w:delText>EXCLUIDO_FICTICIO</w:delText></w:r></w:del>'
        '<w:moveFrom w:id="3"><w:r><w:t>MOVIDO_DE_FICTICIO</w:t></w:r></w:moveFrom>'
        '<w:r><w:instrText>CODIGO_DE_CAMPO_FICTICIO</w:instrText></w:r></w:p>'
    )
    arq = _gravar(tmp_path, "rev.docx", off.docx_bytes(corpo))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok"
    texto = _texto(doc)
    assert "BaseINSERIDO_FICTICIO" in texto
    for apagado in ["EXCLUIDO_FICTICIO", "MOVIDO_DE_FICTICIO", "CODIGO_DE_CAMPO_FICTICIO"]:
        assert apagado not in texto


def test_docx_alternate_content_sem_duplicar(tmp_path):
    caixa_choice = (
        '<w:r><w:drawing><wps:wsp><wps:txbx><w:txbxContent><w:p><w:r><w:t>CAIXA_UNICA</w:t></w:r></w:p>'
        "</w:txbxContent></wps:txbx></wps:wsp></w:drawing></w:r>"
    )
    caixa_fallback = (
        '<w:r><w:pict><w:txbxContent><w:p><w:r><w:t>CAIXA_UNICA</w:t></w:r></w:p></w:txbxContent></w:pict></w:r>'
    )
    corpo = (
        "<w:p><mc:AlternateContent><mc:Choice Requires=\"wps\">" + caixa_choice + "</mc:Choice>"
        "<mc:Fallback>" + caixa_fallback + "</mc:Fallback></mc:AlternateContent></w:p>"
    )
    arq = _gravar(tmp_path, "caixa.docx", off.docx_bytes(corpo))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok"
    assert _texto(doc).count("CAIXA_UNICA") == 1


def test_docx_partes_de_3000(tmp_path):
    linhas = [f"Linha {i:03d} " + "x" * 90 for i in range(70)]
    arq = _gravar(tmp_path, "longo.docx", off.docx_bytes("".join(off.par(linha) for linha in linhas)))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok"
    assert [p.subdocumento for p in doc.paginas] == ["parte 1", "parte 2", "parte 3"]
    assert [p.numero for p in doc.paginas] == [1, 2, 3]
    assert all(len(p.texto) <= TAMANHO_PARTE for p in doc.paginas)
    assert "\n".join(p.texto for p in doc.paginas) == "\n".join(linhas)


def test_dividir_linha_maior_que_parte():
    sem_espaco = "A" * 7000
    partes = dividir_em_partes(sem_espaco)
    assert [len(p) for p in partes] == [3000, 3000, 1000]
    assert "".join(partes) == sem_espaco

    com_espacos = " ".join(f"palavra{i}" for i in range(1000))
    partes = dividir_em_partes(com_espacos)
    assert len(partes) >= 4
    assert all(len(p) <= TAMANHO_PARTE for p in partes)
    assert "".join(partes) == com_espacos
    assert partes[0].endswith(" ")

    assert dividir_em_partes("") == []
    assert dividir_em_partes("   \n  ") == []


def test_docx_sem_texto_nao_lido(tmp_path):
    arq = _gravar(tmp_path, "vazio.docx", off.docx_bytes("<w:p/>"))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "sem_texto"
    assert doc.tipo_real == "docx"


def test_xlsx_planilhas_viram_paginas(tmp_path):
    arq = _gravar(tmp_path, "planilhas.xlsx", off.xlsx_bytes([
        ("Resumo", [["Item", None, "Valor"], ["Taxa", datetime(2026, 12, 1)], ["Qtd", 12.0]]),
        ("Anexo B", [["Dado fictício", True], ["Horário", datetime(2026, 12, 1, 14, 30)]]),
        ("Vazia", []),
    ]))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "xlsx"
    assert [p.subdocumento for p in doc.paginas] == ["planilha Resumo", "planilha Anexo B"]
    resumo, anexo = doc.paginas
    assert _linhas(resumo) == ["Item |  | Valor", "Taxa | 01/12/2026", "Qtd | 12"]
    assert _linhas(anexo) == ["Dado fictício | VERDADEIRO", "Horário | 01/12/2026 14:30"]
    assert "12.0" not in _texto(doc)
    assert doc.metadados["planilhas_vazias"] == ["Vazia"]


def test_xlsx_planilha_oculta_e_formula_sem_valor(tmp_path):
    arq = _gravar(tmp_path, "formulas.xlsx", off.xlsx_bytes(
        [("Dados", [["Item", 1], ["Total", "=B1*2"]]), ("Escondida", [["Segredo", "texto oculto fictício"]])],
        ocultas={"Escondida"},
    ))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", doc.motivo
    dados, escondida = doc.paginas
    assert "formulas_sem_valor" in dados.alertas
    assert "planilha_oculta" in escondida.alertas
    assert doc.metadados["formulas_sem_valor"] == {"Dados": 1}


def test_xlsx_teto_de_celulas(tmp_path):
    linhas = [[f"c{r}_{c}" for c in range(50)] for r in range(40)]
    arq = _gravar(tmp_path, "grande.xlsx", off.xlsx_bytes([("Grande", linhas)]))
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "parcial"
    assert doc.motivo == "planilha_truncada: 1"
    pagina = doc.paginas[0]
    assert "planilha_truncada" in pagina.alertas
    assert len(_linhas(pagina)) == 20


class _PlanilhaFalsa:
    def __init__(self, linhas: list[tuple]):
        self._linhas = linhas

    def iter_rows(self, values_only: bool = False):
        return iter(self._linhas)


def test_teto_conta_so_celula_com_valor_unitario():
    linhas = [("x", "", None)] * 500
    linhas_saida, _, truncada = _planilha(_PlanilhaFalsa(linhas), _PlanilhaFalsa(linhas), max_celulas=1000)
    assert truncada is False
    assert len(linhas_saida) == 500


def test_teto_corta_na_linha_que_passa_do_numero_de_valores_unitario():
    linhas = [("x", "y")] * 501
    linhas_saida, _, truncada = _planilha(_PlanilhaFalsa(linhas), _PlanilhaFalsa(linhas), max_celulas=1000)
    assert truncada is True
    assert len(linhas_saida) == 500


def test_teto_de_celulas_percorridas_corta_linha_larga_com_valor_no_fim():
    linhas = [(None,) * 19_999 + ("x",)]
    linhas_saida, _, truncada = _planilha(_PlanilhaFalsa(linhas), _PlanilhaFalsa(linhas), max_celulas=1000)
    assert truncada is True
    assert linhas_saida == []


def test_linha_larga_sem_nada_util_nao_conta_nem_corta():
    linhas = [(None,) * 20_000]
    linhas_saida, _, truncada = _planilha(_PlanilhaFalsa(linhas), _PlanilhaFalsa(linhas), max_celulas=1000)
    assert truncada is False
    assert linhas_saida == []


def test_xlsx_celulas_so_com_formato_nao_contam_no_teto(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Formatada"
    for r in range(1, 601):
        ws.cell(row=r, column=1, value=f"linha fictícia {r}")
        ws.cell(row=r, column=3).font = Font(bold=True)
    arq = tmp_path / "formatada.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert len(_linhas(doc.paginas[0])) == 600
    assert "planilha_truncada" not in doc.paginas[0].alertas


def test_xlsx_formatacao_longe_nao_conta_como_celula(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Resumo"
    for i in range(1, 31):
        ws.cell(row=i, column=1, value=f"linha fictícia {i}")
    ws["XFD1"].font = Font(bold=True)
    arq = tmp_path / "larga.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert len(_linhas(doc.paginas[0])) == 30
    assert "planilha_truncada" not in doc.paginas[0].alertas


def _planilha_larga(caminho: Path, linhas: int, com_valores: bool, com_formula: bool = True) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Larga"
    for r in range(1, linhas + 1):
        if com_valores and r <= 5:
            ws.cell(row=r, column=1, value=f"linha fictícia {r}")
        if com_formula:
            ws.cell(row=r, column=10, value=f"=A{r}*2")
        else:
            ws.cell(row=r, column=10).font = Font(bold=True)
    wb.save(caminho)
    return caminho


def test_xlsx_teto_de_celulas_percorridas_corta_planilha_larga(tmp_path):
    arq = _planilha_larga(tmp_path / "larga_com_valores.xlsx", linhas=1500, com_valores=True)
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert doc.motivo == "planilha_truncada: 1"
    pagina = doc.paginas[0]
    assert "planilha_truncada" in pagina.alertas
    assert _linhas(pagina) == [f"linha fictícia {r}" for r in range(1, 6)]


def test_xlsx_posicoes_percorridas_dentro_do_teto_nao_cortam(tmp_path):
    arq = _planilha_larga(tmp_path / "larga_dentro.xlsx", linhas=150, com_valores=True)
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert "planilha_truncada" not in doc.paginas[0].alertas
    assert _linhas(doc.paginas[0]) == [f"linha fictícia {r}" for r in range(1, 6)]


def test_xlsx_so_formula_sem_valor_longa_truncada_vira_nao_lido(tmp_path):
    arq = _planilha_larga(tmp_path / "larga_sem_valores.xlsx", linhas=1500, com_valores=False)
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "nao_lido"
    assert doc.motivo == "planilha_truncada: 1"


def test_xlsx_so_formatacao_longa_nao_corta_e_vira_sem_texto(tmp_path):
    arq = _planilha_larga(tmp_path / "formatada_longa.xlsx", linhas=1500, com_valores=False, com_formula=False)
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "nao_lido", (doc.status, doc.motivo)
    assert doc.motivo == "sem_texto"
    assert doc.metadados["planilhas_truncadas"] == 0


def test_xlsx_com_entidade_externa(tmp_path):
    segredo = tmp_path / "segredo.txt"
    segredo.write_text("MARCADOR_SEGREDO_FICTICIO", encoding="utf-8")
    planilha = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<!DOCTYPE worksheet [<!ENTITY x SYSTEM "file://{segredo}">]>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>&x;</t></is></c></row>'
        "</sheetData></worksheet>"
    )
    base = off.xlsx_bytes([("Planilha", [["ok"]])])
    arq = _gravar(tmp_path, "entidade.xlsx", off.xlsx_com_entradas(base, {"xl/worksheets/sheet1.xml": planilha.encode()}))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("xml_proibido (")
    assert "MARCADOR_SEGREDO_FICTICIO" not in doc.model_dump_json()


def test_pptx_slides_e_notas(tmp_path):
    tabela = off._tabela_pptx([["A", "B"]])
    slides = [
        {"formas": off._sp_texto("Primeiro slide fictício") + tabela, "notas": "Nota do primeiro fictícia"},
        {"formas": off._sp_texto("Segundo slide fictício"), "notas": None},
        {"formas": "", "notas": None},
    ]
    arq = _gravar(tmp_path, "apres.pptx", off.pptx_bytes(slides, ordem_na_apresentacao=[1, 0, 2]))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "pptx"
    assert [p.subdocumento for p in doc.paginas] == ["slide 1", "slide 2"]
    assert [p.numero for p in doc.paginas] == [1, 2]
    assert _linhas(doc.paginas[0]) == ["Segundo slide fictício"]
    assert _linhas(doc.paginas[1]) == [
        "Primeiro slide fictício", "A | B", "[Notas do slide]", "Nota do primeiro fictícia",
    ]
    assert doc.metadados["slides_sem_texto"] == 1
    assert doc.metadados["slides"] == 3


def test_pptx_slide_oculto(tmp_path):
    slides = [
        {"formas": off._sp_texto("Oculto fictício"), "oculto": True},
        {"formas": off._sp_texto("Visível fictício")},
    ]
    arq = _gravar(tmp_path, "oculto.pptx", off.pptx_bytes(slides))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok"
    oculto, visivel = doc.paginas
    assert oculto.alertas == ["slide_oculto"]
    assert visivel.alertas == []


def test_pptx_sem_apresentacao_usa_ordem_numerica(tmp_path):
    slides = [{"formas": off._sp_texto("Um fictício")}, {"formas": off._sp_texto("Dois fictício")}]
    arq = _gravar(tmp_path, "sem_apres.pptx", off.pptx_bytes(slides, com_apresentacao=False))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert [_linhas(p)[0] for p in doc.paginas] == ["Um fictício", "Dois fictício"]


def test_zip_bomb_nao_lido(tmp_path):
    arq = _gravar(tmp_path, "bomba.docx", off.docx_zip_bomba(5))
    doc = ler_office(arq, ConfigLeituraPdf(zip_max_mb=1))
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("zip_grande_demais")
    assert doc.tipo_real == "docx"


def test_tamanho_declarado_mentiroso(tmp_path):
    conteudo = off.par("TEXTO_FICTICIO_MENTIROSO") * 2000
    dados = off.zip_com_tamanho_declarado(
        "word/document.xml", off.documento_xml(conteudo).encode("utf-8"), 10,
        extras={"[Content_Types].xml": off._content_types()},
    )
    arq = _gravar(tmp_path, "mentiroso.docx", dados)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("zip_")
    assert "TEXTO_FICTICIO_MENTIROSO" not in doc.model_dump_json()


def test_ler_entrada_para_no_limite(tmp_path):
    arq = _gravar(tmp_path, "honesto.zip", off.zip_bytes({"parte.xml": "A" * 5_000_000}))
    with zipfile.ZipFile(arq) as zf:
        with pytest.raises(ZipGrandeDemais):
            ler_entrada(zf, "parte.xml", 1000)
        assert len(ler_entrada(zf, "parte.xml", 10_000_000)) == 5_000_000


def test_zip_entradas_demais(tmp_path, monkeypatch):
    monkeypatch.setattr(zip_seguro, "MAX_ENTRADAS_ZIP", 5)
    entradas = {"[Content_Types].xml": off._content_types(), "word/document.xml": off.documento_xml(off.par("x"))}
    for i in range(8):
        entradas[f"customXml/item{i}.xml"] = "<x/>"
    arq = _gravar(tmp_path, "muitas.docx", off.zip_bytes(entradas))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("zip_com_entradas_demais")


def test_xml_entidade_externa_nao_resolvida(tmp_path):
    segredo = tmp_path / "segredo.txt"
    segredo.write_text("MARCADOR_SEGREDO_FICTICIO", encoding="utf-8")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<!DOCTYPE w:document [<!ENTITY x SYSTEM "file://{segredo}">]>'
        f'<w:document xmlns:w="{off.NS_W}"><w:body><w:p><w:r><w:t>&x;</w:t></w:r></w:p></w:body></w:document>'
    )
    arq = _gravar(tmp_path, "externa.docx", off.zip_bytes({
        "[Content_Types].xml": off._content_types(), "word/document.xml": xml,
    }))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("xml_proibido (")
    assert "MARCADOR_SEGREDO_FICTICIO" not in doc.model_dump_json()


def test_xml_bilhao_de_risadas(tmp_path):
    niveis = ['<!ENTITY lol "lol">']
    for n in range(1, 10):
        niveis.append(f'<!ENTITY lol{n} "' + f"&lol{n - 1};" * 10 + '">')
    xml = (
        '<?xml version="1.0"?>'
        f"<!DOCTYPE w:document [{''.join(niveis)}]>"
        f'<w:document xmlns:w="{off.NS_W}"><w:body><w:p><w:r><w:t>&lol9;</w:t></w:r></w:p></w:body></w:document>'
    )
    arq = _gravar(tmp_path, "risadas.docx", off.zip_bytes({
        "[Content_Types].xml": off._content_types(), "word/document.xml": xml,
    }))
    inicio = time.monotonic()
    doc = ler_office(arq, ConfigLeituraPdf())
    assert time.monotonic() - inicio < 5
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("xml_proibido (")


def test_macro_ignorada(tmp_path):
    arq = _gravar(tmp_path, "macro.docx", off.docx_bytes(
        off.par("Texto fictício com macro"), {"word/vbaProject.bin": b"\xd0\xcf\x11\xe0 MACRO_FICTICIA"},
    ))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok"
    assert "Texto fictício com macro" in _texto(doc)
    assert "MACRO_FICTICIA" not in _texto(doc)


def test_zip_que_nao_e_office(tmp_path):
    arq = _gravar(tmp_path, "comum.zip", off.zip_bytes({"leia.txt": "Texto fictício"}))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "formato_nao_suportado (zip)"
    assert doc.tipo_real == "zip"


def test_conferir_zip_motivos_diretos(tmp_path):
    ruim = _gravar(tmp_path, "ruim.docx", b"isto nao e um zip")
    assert conferir_zip(ruim, 10 * 1024 * 1024).startswith("zip_corrompido (")
    bom = _gravar(tmp_path, "bom.zip", off.zip_bytes({"a.txt": "x" * 2000}))
    assert conferir_zip(bom, 1000).startswith("zip_grande_demais (")
    assert conferir_zip(bom, 10_000) is None


def test_conversor_indisponivel(tmp_path):
    arq = _gravar(tmp_path, "antigo.doc", OLE2 + b"\x00" * 512)
    doc = ler_isolado(arq, ConfigLeituraPdf(soffice_bin="/nao/existe"), tipo="doc")
    assert doc.status == "nao_lido"
    assert doc.motivo == MOTIVO_SEM_CONVERSOR
    assert doc.motivo.startswith("conversor_indisponivel")
    assert doc.tipo_real == "doc"


def _script(pasta: Path, nome: str, corpo: str) -> Path:
    arq = pasta / nome
    arq.write_text("#!/bin/sh\n" + corpo + "\n", encoding="utf-8")
    arq.chmod(0o755)
    return arq


def test_conversor_falha(tmp_path):
    arq = _gravar(tmp_path, "antigo.doc", OLE2 + b"\x00" * 512)
    falso = _script(tmp_path, "soffice_falso", "exit 1")
    doc = ler_isolado(arq, ConfigLeituraPdf(soffice_bin=str(falso)), tipo="doc")
    assert doc.status == "nao_lido"
    assert doc.motivo == "conversao_falhou (código 1)"


def test_conversor_tempo(tmp_path):
    arq = _gravar(tmp_path, "antigo.doc", OLE2 + b"\x00" * 512)
    lento = _script(tmp_path, "soffice_lento", "sleep 30")
    inicio = time.monotonic()
    with pytest.raises(ConversaoFalhou) as erro:
        converter_para_pdf(arq, tmp_path / "trabalho", "doc", soffice_bin=str(lento), timeout=1)
    assert erro.value.motivo.startswith("tempo esgotado")
    assert time.monotonic() - inicio < 20


def test_conversor_perfil_temporario(tmp_path):
    registro = tmp_path / "registro.json"
    falso_py = tmp_path / "soffice_registro"
    falso_py.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        f"pathlib.Path({str(registro)!r}).write_text(json.dumps({{'args': args, 'env': dict(os.environ)}}))\n"
        "saida = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "entrada = pathlib.Path(args[-1])\n"
        "(saida / (entrada.stem + '.pdf')).write_bytes(b'%PDF-1.4 falso')\n",
        encoding="utf-8",
    )
    falso_py.chmod(0o755)
    arq = _gravar(tmp_path, "contrato_antigo.doc", OLE2 + b"\x00" * 512)
    pdf = converter_para_pdf(arq, tmp_path / "trabalho", "doc", soffice_bin=str(falso_py))
    assert pdf.is_file()

    registrado = json.loads(registro.read_text(encoding="utf-8"))
    args, env = registrado["args"], registrado["env"]
    perfil = next(a for a in args if a.startswith("-env:UserInstallation=file://"))
    perfil_dir = perfil.removeprefix("-env:UserInstallation=file://")
    assert "--headless" in args
    assert os.path.basename(perfil_dir).startswith("lo_perfil_")
    assert env["HOME"] != str(Path.home()) and os.path.basename(env["HOME"]).startswith("lo_home_")
    assert set(env) <= {"PATH", "HOME", "LANG"}
    assert args[-1].endswith("entrada.doc")
    assert "contrato_antigo" not in " ".join(args)
    assert not os.path.exists(perfil_dir)
    assert not os.path.exists(env["HOME"])


@sem_soffice
def test_odt_e_doc_com_libreoffice_real(tmp_path):
    odt = _gravar(tmp_path, "contrato.odt", off.odt_bytes("PALAVRA_FICTICIA_ODT"))
    doc = ler_isolado(odt, ConfigLeituraPdf(soffice_bin=SOFFICE), tipo="odt")
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "odt"
    assert "PALAVRA_FICTICIA_ODT" in _texto(doc)
    assert doc.metadados["convertido_por"] == "libreoffice"

    with tempfile.TemporaryDirectory(prefix="teste_doc_") as perfil, tempfile.TemporaryDirectory() as home:
        saida = tmp_path / "saida_doc"
        saida.mkdir()
        subprocess.run(
            [SOFFICE, f"-env:UserInstallation=file://{perfil}", "--headless", "--norestore",
             "--convert-to", "doc", "--outdir", str(saida), str(odt)],
            env={"PATH": os.environ.get("PATH", ""), "HOME": home, "LANG": "C.UTF-8"},
            capture_output=True, timeout=180, check=False,
        )
    doc_arq = saida / "contrato.doc"
    assert doc_arq.is_file()
    assert doc_arq.read_bytes()[:8] == OLE2
    doc2 = ler_isolado(doc_arq, ConfigLeituraPdf(soffice_bin=SOFFICE), tipo="doc")
    assert doc2.status == "ok", doc2.motivo
    assert doc2.tipo_real == "doc"
    assert "PALAVRA_FICTICIA_ODT" in _texto(doc2)
    assert doc2.metadados["convertido_por"] == "libreoffice"


def test_processo_isolado_docx_xlsx_pptx(tmp_path):
    arquivos = {
        "docx": _gravar(tmp_path, "a.docx", off.docx_bytes(off.par("Parágrafo fictício"))),
        "xlsx": _gravar(tmp_path, "b.xlsx", off.xlsx_bytes([("Planilha", [["Célula fictícia", 3]])])),
        "pptx": _gravar(tmp_path, "c.pptx", off.pptx_bytes([{"formas": off._sp_texto("Slide fictício")}])),
    }
    cfg = ConfigLeituraPdf()
    for tipo, arq in arquivos.items():
        assert processo.LEITORES[tipo] is ler_office
        via_processo = ler_isolado(arq, cfg, tipo)
        direto = ler_office(arq, cfg)
        assert via_processo.model_dump() == direto.model_dump(), tipo
        assert via_processo.status == "ok", tipo


def test_config_office(monkeypatch):
    padrao = Settings(_env_file=None)
    assert padrao.leitura_zip_max_mb == 200
    assert padrao.leitura_planilha_max_celulas == 200000
    assert padrao.soffice_bin == "soffice"

    monkeypatch.setenv("LEITURA_ZIP_MAX_MB", "50")
    monkeypatch.setenv("LEITURA_PLANILHA_MAX_CELULAS", "5000")
    monkeypatch.setenv("SOFFICE_BIN", "/opt/lo/soffice")
    cfg = config_leitura_pdf(Settings(_env_file=None))
    assert cfg.zip_max_mb == 50
    assert cfg.planilha_max_celulas == 5000
    assert cfg.soffice_bin == "/opt/lo/soffice"
    assert config_de_json(config_para_json(cfg)) == cfg

    monkeypatch.setenv("LEITURA_ZIP_MAX_MB", "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_metadados_sem_texto_office(tmp_path):
    palavra = "SEGREDO_OFFICE_FICTICIO"
    arquivos = [
        _gravar(tmp_path, "a.docx", off.docx_bytes(off.par(palavra), {"word/header1.xml": off.cabecalho_xml(palavra)})),
        _gravar(tmp_path, "b.xlsx", off.xlsx_bytes([("Resumo", [[palavra, "=A1*2"]])])),
        _gravar(tmp_path, "c.pptx", off.pptx_bytes([{"formas": off._sp_texto(palavra), "notas": palavra}])),
    ]
    for arq in arquivos:
        doc = ler_office(arq, ConfigLeituraPdf())
        assert palavra not in json.dumps(doc.metadados, ensure_ascii=False), arq.name
        assert palavra not in (doc.motivo or ""), arq.name


def test_xlsx_teto_minimo_linha_cortada_na_ultima_posicao_util_com_formula(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    for i in range(1, 31):
        ws.cell(row=i, column=1, value=f"linha fictícia {i}")
        ws.cell(row=i, column=3, value=f"=A{i}*2")
    ws["XFD1"].font = Font(bold=True)
    arq = tmp_path / "minimo_formula_no_fim.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    assert doc.status == "ok", (doc.status, doc.motivo, doc.metadados)
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 30}
    assert doc.paginas[0].texto.split("\n") == [f"linha fictícia {i}" for i in range(1, 31)]
    assert "planilha_truncada" not in doc.paginas[0].alertas


@pytest.mark.parametrize("coluna", [10_000, 10_001], ids=["no_limite", "um_alem"])
@pytest.mark.parametrize("tipo", ["formula", "valor"])
def test_xlsx_ultima_posicao_util_no_limite_do_teto_de_posicoes(tmp_path, coluna, tipo):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Limite"
    ws["A1"] = "x"
    if tipo == "formula":
        ws.cell(row=1, column=coluna, value="=1+1")
    else:
        ws.cell(row=1, column=coluna, value="y")
    arq = tmp_path / f"limite_{tipo}_{coluna}.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf(planilha_max_celulas=1000))
    if coluna == 10_000:
        assert doc.status == "ok", (doc.status, doc.motivo)
        assert doc.paginas[0].texto.startswith("x")
        if tipo == "formula":
            assert doc.metadados["formulas_sem_valor"] == {"Limite": 1}
        else:
            assert doc.paginas[0].texto.endswith("y")
    else:
        assert get_column_letter(coluna) == "NTQ"
        assert doc.status == "nao_lido", (doc.status, doc.motivo)
        assert doc.motivo == "planilha_truncada: 1"


def test_dividir_linha_de_8_mb_sem_quebra_em_menos_de_1_segundo():
    sem_espaco = "A" * 8_000_000
    inicio = time.perf_counter()
    partes = dividir_em_partes(sem_espaco)
    assert time.perf_counter() - inicio < 1.0
    assert "".join(partes) == sem_espaco
    assert all(len(p) <= TAMANHO_PARTE for p in partes)

    com_espacos = "palavra " * 1_000_000
    inicio = time.perf_counter()
    partes = dividir_em_partes(com_espacos)
    assert time.perf_counter() - inicio < 1.0
    assert "".join(partes) == com_espacos
    assert all(len(p) <= TAMANHO_PARTE for p in partes)


def _cortar_linha_anterior(linha: str, tamanho: int) -> list[str]:
    pedacos: list[str] = []
    resto = linha
    while len(resto) > tamanho:
        corte = resto.rfind(" ", 0, tamanho) + 1
        if corte <= 0:
            corte = tamanho
        pedacos.append(resto[:corte])
        resto = resto[corte:]
    pedacos.append(resto)
    return pedacos


def test_cortar_linha_igual_a_versao_anterior():
    sorteio = random.Random(20260305)
    for _ in range(300):
        tamanho = sorteio.randint(1, 12)
        linha = "".join(sorteio.choice("ab  ") for _ in range(sorteio.randint(0, 60)))
        assert _cortar_linha(linha, tamanho) == _cortar_linha_anterior(linha, tamanho), (linha, tamanho)


def test_xlsx_tabela_de_dados_sem_cache_gera_alerta(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Folha"
    ws["A1"] = "antes"
    ws["B2"] = DataTableFormula(ref="B2:B3", r1="A1")
    ws["A3"] = "depois"
    arq = tmp_path / "tabela_dados.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo)
    assert doc.metadados["formulas_sem_valor"] == {"Folha": 1}
    assert "formulas_sem_valor" in doc.paginas[0].alertas
    assert _linhas(doc.paginas[0]) == ["antes", "depois"]


def test_tabela_de_dados_sem_cache_ocupa_posicao_util():
    tabela = DataTableFormula(ref="D1:D2", r1="A1")
    linhas_valores = [(None, None, None, None)] * 5
    linhas_formulas = [(None, None, None, tabela)] * 5
    linhas, sem_cache, truncada = _planilha(
        _PlanilhaFalsa(linhas_valores), _PlanilhaFalsa(linhas_formulas), max_celulas=1
    )
    assert truncada is True
    assert linhas == []
    assert sem_cache == 2
