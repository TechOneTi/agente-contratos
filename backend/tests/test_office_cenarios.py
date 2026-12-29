from __future__ import annotations

import datetime
import io
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import openpyxl
import pymupdf
import pytest

from app.leitura.conversor import ConversaoFalhou, converter_para_pdf
from app.leitura.modelo import DocumentoLido
from app.leitura.office import dividir_em_partes, ler_office
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import ler_isolado
from tests import office_sinteticos as off

MARCA = "TROCAR_TESTE"
MARCADOR_SEGREDO = "MARCADOR_TESTE_SEGREDO_FICTICIO"
TAMANHO_PARTE = 3000
PREFIXOS_MOTIVO_CONHECIDOS = (
    "zip_", "xml_", "formato_nao_suportado", "parte_ausente", "sem_texto", "erro_ao_abrir",
    "planilha_truncada", "conversor_indisponivel", "conversao_falhou", "tempo_esgotado",
    "processo de leitura", "erro_interno",
)


def _gravar(pasta: Path, nome: str, dados: bytes) -> Path:
    arq = pasta / nome
    arq.write_bytes(dados)
    return arq


def _script(pasta: Path, nome: str, corpo: str) -> Path:
    arq = pasta / nome
    arq.write_text("#!/bin/sh\n" + corpo + "\n", encoding="utf-8")
    arq.chmod(0o755)
    return arq


def _entradas(dados: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(dados)) as zf:
        return {nome: zf.read(nome) for nome in zf.namelist()}


def _bases() -> dict[str, bytes]:
    docx = off.docx_bytes(off.par(MARCA), {
        "word/header1.xml": off.cabecalho_xml(MARCA),
        "word/footer1.xml": off.rodape_xml(MARCA),
        "word/footnotes.xml": off.notas_xml(MARCA),
    })
    pptx = off.pptx_bytes([{"formas": off._sp_texto(MARCA), "notas": MARCA}])
    xlsx = off.xlsx_bytes([(MARCA, [[MARCA, 1]])])
    return {"docx": docx, "pptx": pptx, "xlsx": xlsx}


_BASES = _bases()
_XML_COM_MARCA = {
    nome: [parte for parte, dados in _entradas(base).items() if parte.endswith(".xml") and MARCA.encode() in dados]
    for nome, base in _BASES.items()
}
_TODOS_XML = {nome: [p for p in _entradas(base) if p.endswith((".xml", ".rels"))] for nome, base in _BASES.items()}


def _injetar_dtd(dados: bytes, declaracao: str, trocar_por: str | None) -> bytes:
    texto = dados.decode("utf-8")
    if trocar_por is not None:
        texto = texto.replace(MARCA, trocar_por)
    m = re.match(r"(<\?xml[^>]*\?>)", texto)
    decl = m.group(1) if m else ""
    return (decl + f"<!DOCTYPE raiz [{declaracao}]>" + texto[len(decl):]).encode("utf-8")


def _reescrever(base: bytes, parte: str, dados: bytes) -> bytes:
    entradas = _entradas(base)
    entradas[parte] = dados
    return off.zip_bytes(entradas)


@pytest.mark.parametrize(
    "tipo,parte",
    [(t, p) for t in _XML_COM_MARCA for p in _XML_COM_MARCA[t]],
)
def test_entidade_externa_em_cada_parte_nao_resolve(tmp_path, tipo, parte):
    segredo = tmp_path / "segredo.txt"
    segredo.write_text(MARCADOR_SEGREDO, encoding="utf-8")
    original = _entradas(_BASES[tipo])[parte]
    xml = _injetar_dtd(original, f'<!ENTITY x SYSTEM "file://{segredo}">', "&x;")
    arq = _gravar(tmp_path, f"ent.{tipo}", _reescrever(_BASES[tipo], parte, xml))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert MARCADOR_SEGREDO not in doc.model_dump_json()
    assert doc.status == "nao_lido", f"{parte} deveria ser recusada, saiu {doc.status}"
    assert doc.motivo.startswith("xml_proibido ("), doc.motivo


@pytest.mark.parametrize(
    "tipo,parte",
    [(t, p) for t in _TODOS_XML for p in _TODOS_XML[t]],
)
def test_dtd_com_entidade_declarada_em_qualquer_parte_xml(tmp_path, tipo, parte):
    segredo = tmp_path / "segredo.txt"
    segredo.write_text(MARCADOR_SEGREDO, encoding="utf-8")
    original = _entradas(_BASES[tipo])[parte]
    xml = _injetar_dtd(original, f'<!ENTITY x SYSTEM "file://{segredo}">', None)
    arq = _gravar(tmp_path, f"decl.{tipo}", _reescrever(_BASES[tipo], parte, xml))
    doc = ler_office(arq, ConfigLeituraPdf())
    assert MARCADOR_SEGREDO not in doc.model_dump_json()
    assert doc.status in ("nao_lido", "ok", "parcial")


@pytest.mark.parametrize(
    "tipo,parte",
    [(t, p) for t in _XML_COM_MARCA for p in _XML_COM_MARCA[t]],
)
def test_bilhao_de_risadas_em_cada_parte_xml(tmp_path, tipo, parte):
    niveis = ['<!ENTITY lol "lol">']
    for n in range(1, 10):
        niveis.append(f'<!ENTITY lol{n} "' + f"&lol{n - 1};" * 10 + '">')
    original = _entradas(_BASES[tipo])[parte]
    xml = _injetar_dtd(original, "".join(niveis), "&lol9;")
    arq = _gravar(tmp_path, f"risadas.{tipo}", _reescrever(_BASES[tipo], parte, xml))
    inicio = time.monotonic()
    doc = ler_office(arq, ConfigLeituraPdf())
    assert time.monotonic() - inicio < 5, "expansão de entidades não pode travar"
    assert doc.status == "nao_lido", doc.status
    assert doc.motivo.startswith("xml_proibido ("), doc.motivo
    assert len(doc.model_dump_json()) < 10_000


def test_xlsx_com_tamanho_declarado_mentiroso_nao_le_o_excedente(tmp_path):
    entradas = _entradas(_BASES["xlsx"])
    planilha = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>' + ("A" * 3_000_000) + "</t></is></c></row>"
        "</sheetData></worksheet>"
    ).encode("utf-8")
    extras = {k: v for k, v in entradas.items() if k != "xl/worksheets/sheet1.xml"}
    arq_bytes = off.zip_com_tamanho_declarado("xl/worksheets/sheet1.xml", planilha, 10, extras=extras)
    arq = _gravar(tmp_path, "mente.xlsx", arq_bytes)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido", (doc.status, doc.motivo)
    assert doc.motivo.startswith("zip_"), doc.motivo
    assert "AAAAAAAAAA" not in doc.model_dump_json()


def _linha_aleatoria(rng: random.Random) -> str:
    tamanho = rng.choice([1, 5, 50, 500, 2999, 3000, 3001, 6500])
    alfabeto = "abcdefghij ÁÉÍÓÚçãõ-0123"
    chars = [rng.choice(alfabeto) for _ in range(tamanho)]
    linha = "".join(chars).strip()
    return linha or "x"


@pytest.mark.parametrize("semente", range(25))
def test_dividir_em_partes_propriedades(semente):
    rng = random.Random(semente)
    linhas = [_linha_aleatoria(rng) for _ in range(rng.randint(1, 30))]
    texto = "\n".join(linhas)
    partes = dividir_em_partes(texto)
    assert partes, "texto não vazio gera partes"
    assert all(len(p) <= TAMANHO_PARTE for p in partes)
    assert all(p and not p.startswith("\n") and not p.endswith("\n") for p in partes)
    assert "".join(partes).replace("\n", "") == texto.replace("\n", "")


def test_dividir_em_partes_texto_vazio_e_so_espacos():
    assert dividir_em_partes("") == []
    assert dividir_em_partes("   \n  \n") == []


def test_xlsx_formatacao_de_celulas(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Valores"
    ws.append([
        datetime.datetime(2026, 12, 1),
        datetime.datetime(2026, 12, 1, 14, 30),
        12.0,
        12.5,
        True,
        None,
        "linha um\nlinha dois",
    ])
    ws.append([None, None, None])
    ws.append(["fim", None, None])
    arq = tmp_path / "formatos.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", doc.motivo
    assert doc.paginas[0].texto.split("\n") == [
        "01/12/2026 | 01/12/2026 14:30 | 12 | 12.5 | VERDADEIRO |  | linha um linha dois",
        "fim",
    ]


def test_xlsx_so_planilha_vazia_nao_lido(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.title = "Vazia"
    arq = tmp_path / "vazia.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "sem_texto"
    assert doc.metadados["planilhas_vazias"] == ["Vazia"]


def _vivo(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            return f.read().split(")")[-1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def test_conversor_prazo_mata_os_netos(tmp_path):
    pidfile = tmp_path / "neto.pid"
    script = _script(tmp_path, "soffice_neto", f"sleep 300 &\necho $! > {pidfile}\nsleep 300")
    arq = _gravar(tmp_path, "antigo.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 512)
    inicio = time.monotonic()
    with pytest.raises(ConversaoFalhou) as erro:
        converter_para_pdf(arq, tmp_path / "trab", "doc", soffice_bin=str(script), timeout=2)
    assert time.monotonic() - inicio < 20
    assert erro.value.motivo.startswith("tempo esgotado")
    neto = int(pidfile.read_text().strip())
    for _ in range(20):
        if not _vivo(neto):
            break
        time.sleep(0.1)
    assert not _vivo(neto), "o processo neto do LibreOffice ficou vivo depois do prazo"


def test_conversor_stderr_nao_vaza_no_motivo(tmp_path):
    segredo = "CONTEUDO_STDERR_FICTICIO_NAO_PODE_VAZAR"
    script = _script(tmp_path, "soffice_barulhento", f"echo {segredo} 1>&2\necho {segredo}\nexit 3")
    arq = _gravar(tmp_path, "antigo.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 512)
    doc = ler_isolado(arq, ConfigLeituraPdf(soffice_bin=str(script)), tipo="doc")
    assert doc.status == "nao_lido"
    assert doc.motivo == "conversao_falhou (código 3)"
    assert segredo not in doc.model_dump_json()


@pytest.mark.parametrize("conteudo_pdf", [None, b""])
def test_conversor_sem_pdf_util(tmp_path, conteudo_pdf):
    if conteudo_pdf is None:
        corpo = "exit 0"
    else:
        corpo = 'printf "" > "$(echo "$@" | sed -n "s/.*--outdir \\([^ ]*\\).*/\\1/p")/entrada.pdf"'
    script = _script(tmp_path, "soffice_vazio", corpo)
    arq = _gravar(tmp_path, "antigo.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 512)
    with pytest.raises(ConversaoFalhou) as erro:
        converter_para_pdf(arq, tmp_path / "trab", "doc", soffice_bin=str(script))
    assert erro.value.motivo == "nenhum PDF gerado"


def _pdf_com_texto(caminho: Path, texto: str) -> Path:
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_text((72, 72), texto)
    doc.save(caminho)
    doc.close()
    return caminho


def test_legado_nao_deixa_pasta_temporaria_em_falha_nem_em_sucesso(tmp_path, monkeypatch):
    tmp_dir = tmp_path / "tmpdir"
    tmp_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_dir))
    arq = _gravar(tmp_path, "antigo.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 512)
    falha = _script(tmp_path, "soffice_falha", "exit 1")
    ler_isolado(arq, ConfigLeituraPdf(soffice_bin=str(falha)), tipo="doc")

    sample = _pdf_com_texto(tmp_path / "amostra.pdf", "TEXTO_FICTICIO_PDF_LEGADO")
    copia = _script(
        tmp_path, "soffice_copia",
        f'saida=$(echo "$@" | sed -n "s/.*--outdir \\([^ ]*\\) .*/\\1/p"); cp {sample} "$saida/entrada.pdf"',
    )
    doc = ler_isolado(arq, ConfigLeituraPdf(soffice_bin=str(copia)), tipo="doc")
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "doc"
    assert doc.metadados["convertido_por"] == "libreoffice"
    assert all(p.origem == "nativo" for p in doc.paginas), "a origem é a do PDF (nativo), não 'office'"
    assert "TEXTO_FICTICIO_PDF_LEGADO" in "\n".join(p.texto for p in doc.paginas)

    sobrou = [p.name for p in tmp_dir.iterdir() if p.name.startswith(("legado_", "lo_perfil_", "lo_home_"))]
    assert sobrou == [], f"pastas temporárias sobrando: {sobrou}"


@pytest.mark.parametrize("tipo", ["docx", "xlsx", "pptx"])
@pytest.mark.parametrize("modo", ["lixo_na_parte", "truncado", "zip_truncado_no_meio"])
def test_entrada_ruim_nao_levanta(tmp_path, tipo, modo):
    rng = random.Random(f"{tipo}-{modo}")
    base = _BASES[tipo]
    if modo == "truncado":
        dados = base[: len(base) // 2]
    elif modo == "zip_truncado_no_meio":
        dados = base[:-22]
    else:
        parte = _XML_COM_MARCA[tipo][0]
        lixo = bytes(rng.randrange(256) for _ in range(4096))
        dados = _reescrever(base, parte, lixo)
    arq = _gravar(tmp_path, f"ruim.{tipo}", dados)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert isinstance(doc, DocumentoLido)
    assert doc.status in ("nao_lido", "ok", "parcial")
    if doc.status == "nao_lido":
        assert doc.motivo.startswith(PREFIXOS_MOTIVO_CONHECIDOS), doc.motivo
        assert not doc.motivo.startswith("erro_interno"), f"erro não tratado: {doc.motivo}"


def test_xlsx_celula_formatada_longe_nao_corta_planilha_pequena(tmp_path):
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Resumo"
    for i in range(1, 31):
        ws.cell(row=i, column=1, value=f"linha fictícia {i}")
    ws["XFD1"].font = Font(bold=True)
    arq = tmp_path / "larga.xlsx"
    wb.save(arq)
    doc = ler_office(arq, ConfigLeituraPdf())
    assert doc.status == "ok", (doc.status, doc.motivo, doc.metadados)
    assert len(doc.paginas[0].texto.split("\n")) == 30
    assert "planilha_truncada" not in doc.paginas[0].alertas


def test_conversor_interrompido_nao_deixa_neto_vivo(tmp_path):
    pidfile = tmp_path / "neto_interrompido.pid"
    shfile = tmp_path / "sh_interrompido.pid"
    script = _script(
        tmp_path, "soffice_interrompido",
        f"echo $$ > {shfile}\nsleep 120 &\necho $! > {pidfile}\nsleep 120",
    )
    arq = _gravar(tmp_path, "antigo.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 512)
    codigo = (
        "import os, signal, sys, threading, pathlib\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "from app.leitura.conversor import converter_para_pdf\n"
        "threading.Timer(2, lambda: os.kill(os.getpid(), signal.SIGINT)).start()\n"
        "try:\n"
        f"    converter_para_pdf(pathlib.Path({str(arq)!r}), pathlib.Path({str(tmp_path / 'trab')!r}), 'doc',"
        f" soffice_bin={str(script)!r}, timeout=100)\n"
        "except KeyboardInterrupt:\n"
        "    pass\n"
    )
    subprocess.run([sys.executable, "-I", "-c", codigo], timeout=60, capture_output=True)
    neto = int(pidfile.read_text().strip())
    sh = int(shfile.read_text().strip())
    try:
        for _ in range(20):
            if not _vivo(neto):
                break
            time.sleep(0.1)
        assert not _vivo(neto), "o processo neto do LibreOffice ficou vivo depois da interrupção do pai"
    finally:
        for alvo in (neto, sh):
            try:
                os.killpg(alvo, 9)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                os.kill(alvo, 9)
            except ProcessLookupError:
                pass
