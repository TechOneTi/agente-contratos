import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import pymupdf
import pytest

from app.leitura import ocr as m
from app.leitura.ocr import (
    ConfigOCR,
    ErroOCR,
    ResultadoOCR,
    limpar_cache_idiomas,
    ocr_imagem,
)

BACKEND = str(Path(__file__).resolve().parent.parent)
CABECALHO_TSV = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
LANGS = ("por", "eng", "osd")
SEM_OSD = frozenset({"por", "eng"})
TEXTO_LONGO = "CLÁUSULA QUINTA – DO REAJUSTE … IPCA … 10/12/2026 " * 6
PALAVRAS_LONGO = ["REAJUSTE", "IPCA", "10/12/2026"]


@pytest.fixture(autouse=True)
def cache_limpo():
    limpar_cache_idiomas()
    yield
    limpar_cache_idiomas()


def _normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


def _png_pagina(texto: str, fonte: int = 14, rect=(50, 50, 545, 300)) -> bytes:
    doc = pymupdf.open()
    try:
        pagina = doc.new_page(width=595, height=842)
        pagina.insert_textbox(pymupdf.Rect(*rect), texto, fontname="helv", fontsize=fonte)
        return pagina.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).tobytes("png")
    finally:
        doc.close()


def _png_branca(lado: int = 300) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, lado, lado), False)
    pix.clear_with(255)
    return pix.tobytes("png")


def _falso(diretorio: Path, corpo: str, langs=LANGS, registro: Path | None = None) -> str:
    partes = ["#!/bin/sh"]
    if registro is not None:
        partes.append(f'echo "$*" >> "{registro}"')
    partes += [
        'if [ "$1" = "--list-langs" ]; then',
        f'  echo "List of available languages ({len(langs)}):"',
        *[f'  echo "{lang}"' for lang in langs],
        "  exit 0",
        "fi",
        corpo,
    ]
    caminho = diretorio / "tesseract_falso"
    caminho.write_text("\n".join(partes) + "\n", encoding="utf-8")
    caminho.chmod(0o755)
    return str(caminho)


def _linha_tsv(conf: str, texto: str) -> str:
    return CABECALHO_TSV + "\t".join(["5", "1", "1", "1", "1", "1", "0", "0", "10", "10", conf, texto]) + "\n"


def _chamadas(registro: Path) -> list[str]:
    if not registro.exists():
        return []
    return [linha for linha in registro.read_text(encoding="utf-8").splitlines() if linha != "--list-langs"]


def test_sem_osd_primeira_passada_boa_nao_gira(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: SEM_OSD)
    registro = tmp_path / "chamadas.txt"
    bom = tmp_path / "bom.tsv"
    bom.write_text(_linha_tsv("90", "BOM"), encoding="utf-8")
    falso = _falso(tmp_path, f'cat "{bom}"\nexit 0', langs=("por", "eng"), registro=registro)
    resultado = ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso, confianca_minima=70))
    assert resultado.estrategia == "psm3"
    assert resultado.texto == "BOM"
    assert len(_chamadas(registro)) == 1


def test_sem_osd_primeira_rotacao_falha_fica_com_a_primeira_passada(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: SEM_OSD)
    registro = tmp_path / "chamadas.txt"
    ruido = tmp_path / "ruido.tsv"
    ruido.write_text(_linha_tsv("40", "RUIDO"), encoding="utf-8")
    contador = tmp_path / "contador"
    corpo = (
        f'n=$(cat "{contador}" 2>/dev/null || echo 0)\n'
        "n=$((n + 1))\n"
        f'echo "$n" > "{contador}"\n'
        'if [ "$n" -eq 1 ]; then cat "%s"; exit 0; fi\n'
        "exit 2"
    ) % ruido
    falso = _falso(tmp_path, corpo, langs=("por", "eng"), registro=registro)
    resultado = ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso, confianca_minima=60))
    assert resultado.texto == "RUIDO"
    assert resultado.estrategia == "psm3"
    assert len(_chamadas(registro)) == 2


def test_sem_osd_rotacao_270_vence_e_e_reportada(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: SEM_OSD)
    registro = tmp_path / "chamadas.txt"
    arquivos = {}
    for nome, conf, texto in (("a", "40", "RUIDO"), ("b", "45", "R90"), ("c", "50", "R180"), ("d", "80", "R270")):
        arquivos[nome] = tmp_path / f"{nome}.tsv"
        arquivos[nome].write_text(_linha_tsv(conf, texto), encoding="utf-8")
    contador = tmp_path / "contador"
    corpo = (
        f'n=$(cat "{contador}" 2>/dev/null || echo 0)\n'
        "n=$((n + 1))\n"
        f'echo "$n" > "{contador}"\n'
        'case "$n" in\n'
        f'  1) cat "{arquivos["a"]}" ;;\n'
        f'  2) cat "{arquivos["b"]}" ;;\n'
        f'  3) cat "{arquivos["c"]}" ;;\n'
        f'  *) cat "{arquivos["d"]}" ;;\n'
        "esac\n"
        "exit 0"
    )
    falso = _falso(tmp_path, corpo, langs=("por", "eng"), registro=registro)
    resultado = ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso, confianca_minima=60))
    assert resultado.texto == "R270"
    assert resultado.estrategia == "rotacao_270"
    assert resultado.confianca_media == 80.0
    assert len(_chamadas(registro)) == 4


def test_psm1_falha_e_reserva_que_estoura_tempo_fica_em_ate_duas_passadas(tmp_path):
    registro = tmp_path / "chamadas.txt"
    corpo = 'case "$*" in\n  *"--psm 1"*) exit 2 ;;\n  *) exec sleep 30 ;;\nesac'
    falso = _falso(tmp_path, corpo, registro=registro)
    inicio = time.monotonic()
    with pytest.raises(ErroOCR) as info:
        ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso, timeout_pagina=1))
    assert time.monotonic() - inicio < 10
    assert str(info.value) == "Tesseract falhou (código 2)."
    assert _chamadas(registro) == [
        "stdin stdout -l por+eng --psm 1 tsv",
        "stdin stdout -l por+eng --psm 3 tsv",
    ]


def test_limite_do_pedido_menor_que_teto_do_sistema_usa_o_pedido(tmp_path):
    arquivo_limite = tmp_path / "limite.txt"
    falso = _falso(tmp_path, f'ulimit -v > "{arquivo_limite}"\nexit 0')
    codigo = (
        "import sys, resource\n"
        f"sys.path.insert(0, {BACKEND!r})\n"
        "from app.leitura.ocr import ConfigOCR, ocr_imagem\n"
        "resource.setrlimit(resource.RLIMIT_AS, (2000 * 1024 * 1024, 2000 * 1024 * 1024))\n"
        f"ocr_imagem(b'png', ConfigOCR(tesseract_bin={falso!r}, memoria_mb=1536))\n"
        "print('OK')\n"
    )
    r = subprocess.run([sys.executable, "-I", "-c", codigo], capture_output=True, text=True, timeout=300)
    assert arquivo_limite.exists(), r.stderr[-300:]
    assert int(arquivo_limite.read_text().strip()) == 1536 * 1024


def test_sem_osd_limite_de_memoria_recusado_nao_gira_a_imagem(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: SEM_OSD)
    chamadas_girar = []
    real_girar = m.girar_png
    monkeypatch.setattr(m, "girar_png", lambda png, graus: chamadas_girar.append(graus) or real_girar(png, graus))

    def limite_recusado(_mb):
        def recusar():
            raise ValueError("limite recusado")

        return recusar

    monkeypatch.setattr(m, "_limitador_de_memoria", limite_recusado)
    falso = _falso(tmp_path, "exit 0", langs=("por", "eng"))
    with pytest.raises(ErroOCR, match="limite de memória"):
        ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso, confianca_minima=60))
    assert chamadas_girar == []


def test_saida_com_colunas_a_mais_e_saida_invalida(tmp_path):
    linha_extra = "\t".join(["5", "1", "1", "1", "1", "1", "0", "0", "10", "10", "90", "X", "EXTRA"]) + "\n"
    falso = _falso(tmp_path, f'printf \'%s\' "{CABECALHO_TSV}{linha_extra}"\nexit 0')
    with pytest.raises(ErroOCR, match="saída inválida"):
        ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso))


def test_psm1_com_osd_releitura_psm3_le_pagina_longa():
    resultado = ocr_imagem(_png_pagina(TEXTO_LONGO, fonte=12, rect=(50, 50, 545, 400)), ConfigOCR())
    texto = _normalizar(resultado.texto)
    for palavra in PALAVRAS_LONGO:
        assert palavra in texto, (palavra, resultado.texto[:120], resultado.estrategia, resultado.confianca_media)


def test_rotacao_de_pagina_enorme_nao_estoura_memoria_do_processo_principal(tmp_path, monkeypatch):
    falso = _falso(tmp_path, f'cat "{tmp_path / "vazio.tsv"}"\nexit 0', langs=("por", "eng"))
    (tmp_path / "vazio.tsv").write_text(CABECALHO_TSV, encoding="utf-8")
    codigo = (
        "import resource, sys\n"
        f"sys.path.insert(0, {BACKEND!r})\n"
        "import pymupdf\n"
        "from app.leitura import ocr as m\n"
        "from app.leitura.ocr import ConfigOCR, ocr_imagem\n"
        "m.idiomas_instalados = lambda _b: frozenset({'por', 'eng'})\n"
        "pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 20000, 20000), False)\n"
        "pix.clear_with(255)\n"
        "png = pix.tobytes('png')\n"
        "del pix\n"
        "antes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
        f"ocr_imagem(png, ConfigOCR(tesseract_bin={falso!r}, confianca_minima=70))\n"
        "depois = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
        "print((depois - antes) // 1024)\n"
    )
    r = subprocess.run([sys.executable, "-I", "-c", codigo], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-300:]
    crescimento_mb = int(r.stdout.strip())
    assert crescimento_mb < 400, f"o processo que chama cresceu {crescimento_mb} MB ao girar uma página 20000 x 20000"
