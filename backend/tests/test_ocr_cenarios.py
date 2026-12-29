import os
import subprocess
import sys
import time
from pathlib import Path

import pymupdf
import pytest

from app.leitura import ocr as m
from app.leitura.ocr import (
    ConfigOCR,
    ErroOCR,
    OCRIndisponivel,
    _reconstruir_tsv,
    girar_png,
    limpar_cache_idiomas,
    ocr_imagem,
)

BACKEND = str(Path(__file__).resolve().parent.parent)
TEXTO_PT = "CLÁUSULA QUINTA – DO REAJUSTE … IPCA … 10/12/2026"
PALAVRAS_CHAVE = ["CLAUSULA QUINTA", "REAJUSTE", "IPCA", "10/12/2026"]
SENTINELA = "TEXTO_SENTINELA_FICTICIO_OCR"
CABECALHO_TSV = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
LANGS = ("por", "eng", "osd")


@pytest.fixture(autouse=True)
def cache_limpo():
    limpar_cache_idiomas()
    yield
    limpar_cache_idiomas()


def _normalizar(texto: str) -> str:
    import unicodedata

    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


def _png_texto() -> bytes:
    doc = pymupdf.open()
    try:
        pagina = doc.new_page(width=595, height=842)
        pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 300), TEXTO_PT, fontname="helv", fontsize=14)
        return pagina.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).tobytes("png")
    finally:
        doc.close()


def _falso(caminho: Path, corpo: str, langs=LANGS) -> str:
    linhas = [f'echo "{lang}"' for lang in langs]
    script = "\n".join([
        "#!/bin/sh",
        'if [ "$1" = "--list-langs" ]; then',
        f'  echo "List of available languages ({len(langs)}):"',
        *[f"  {l}" for l in linhas],
        "  exit 0",
        "fi",
        corpo,
    ])
    caminho.write_text(script + "\n", encoding="utf-8")
    caminho.chmod(0o755)
    return str(caminho)


def _tsv(*palavras: tuple[str, str]) -> str:
    linhas = [CABECALHO_TSV]
    for i, (conf, texto) in enumerate(palavras, start=1):
        linhas.append("\t".join(["5", "1", "1", "1", "1", str(i), "0", "0", "10", "10", conf, texto]) + "\n")
    return "".join(linhas)


def test_girada_180_e_270_sem_osd_com_tesseract_real(monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: frozenset({"por", "eng"}))
    for graus in (180, 270):
        girada = girar_png(_png_texto(), graus)
        resultado = ocr_imagem(girada, ConfigOCR(confianca_minima=95))
        texto = _normalizar(resultado.texto)
        for palavra in PALAVRAS_CHAVE:
            assert palavra in texto, (graus, palavra, texto)
        assert resultado.confianca_media > 60, (graus, resultado.confianca_media)


def test_png_invalido_e_vazio_viram_erro_ocr_sem_texto():
    cabecalho_png = b"\x89PNG\r\n\x1a\n"
    for entrada in (b"", b"\x00\x01 lixo binario " * 100, _png_texto()[:3000], cabecalho_png):
        with pytest.raises(ErroOCR) as info:
            ocr_imagem(entrada, ConfigOCR())
        assert str(info.value) == "Tesseract falhou (código 1)."


def test_binario_sem_permissao_de_execucao(tmp_path):
    falso = tmp_path / "tesseract_sem_exec"
    falso.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    falso.chmod(0o644)
    with pytest.raises(OCRIndisponivel, match="sem permissão de execução"):
        ocr_imagem(_png_texto(), ConfigOCR(tesseract_bin=str(falso)))


def test_tesseract_bin_relativo_com_barra(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    _falso(tmp_path / "bin" / "tesseract_rel", f'cat "{tmp_path / "vazio.tsv"}"\nexit 0')
    (tmp_path / "vazio.tsv").write_text(CABECALHO_TSV, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    resultado = ocr_imagem(_png_texto(), ConfigOCR(tesseract_bin="bin/tesseract_rel"))
    assert resultado.palavras == 0


def test_idioma_repetido_com_tesseract_real():
    resultado = ocr_imagem(_png_texto(), ConfigOCR(idiomas="por+por"))
    assert resultado.palavras > 0


def test_imagem_enorme_com_arquivo_pequeno_nao_trava(tmp_path):
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 9000, 9000), False)
    pix.clear_with(255)
    inicio = time.monotonic()
    resultado = ocr_imagem(pix.tobytes("png"), ConfigOCR(timeout_pagina=90))
    assert resultado.palavras == 0
    assert time.monotonic() - inicio < 90


def test_conf_decimal_e_aspas_no_tsv():
    saida = _tsv(("95.5", '"QUOTED"'), ("80", "IPCA"))
    resultado = _reconstruir_tsv(saida, confianca_minima=70)
    assert resultado.texto == '"QUOTED" IPCA'
    assert resultado.confianca_media == 87.8


def test_mensagens_de_erro_nao_carregam_texto_do_documento(tmp_path):
    casos = {
        "codigo_de_saida": (f'echo "{SENTINELA}" >&2\necho "{SENTINELA}"\nexit 2', "Tesseract falhou (código 2)."),
        "saida_invalida": (f'echo "não é TSV: {SENTINELA}"\nexit 0', "Tesseract devolveu uma saída inválida."),
        "memoria_no_stderr": (f'echo "{SENTINELA} bad_alloc" >&2\nexit 1', "OCR sem memória (limite de 1536 MB)."),
    }
    for nome, (corpo, esperado) in casos.items():
        falso = _falso(tmp_path / f"{nome}_falso", corpo)
        with pytest.raises(ErroOCR) as info:
            ocr_imagem(_png_texto(), ConfigOCR(tesseract_bin=falso))
        assert str(info.value) == esperado, nome
        assert SENTINELA not in str(info.value), nome


def test_timeout_nao_deixa_processo_zumbi(tmp_path):
    pid_arquivo = tmp_path / "pid"
    falso = _falso(tmp_path / "f", f'echo $$ > "{pid_arquivo}"\nexec sleep 30')
    with pytest.raises(ErroOCR):
        ocr_imagem(_png_texto(), ConfigOCR(tesseract_bin=falso, timeout_pagina=1))
    pid = int(pid_arquivo.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_limite_de_memoria_do_sistema_menor_que_o_pedido_nao_vaza_excecao_crua():
    codigo = (
        "import sys, resource\n"
        f"sys.path.insert(0, {BACKEND!r})\n"
        "import pymupdf\n"
        "from app.leitura.ocr import ConfigOCR, ocr_imagem\n"
        "png = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 300, 300), False).tobytes('png')\n"
        "resource.setrlimit(resource.RLIMIT_AS, (1000 * 1024 * 1024, 1000 * 1024 * 1024))\n"
        "try:\n"
        "    ocr_imagem(png, ConfigOCR(memoria_mb=1536))\n"
        "    print('OK')\n"
        "except ErroOCR:\n"
        "    print('ErroOCR')\n"
        "except Exception as e:\n"
        "    print('EXCECAO_CRUA ' + type(e).__name__)\n"
    )
    r = subprocess.run([sys.executable, "-I", "-c", codigo], capture_output=True, text=True, timeout=300)
    assert r.stdout.strip() in ("OK", "ErroOCR"), (r.stdout, r.stderr[-300:])


def test_passada_com_osd_que_falha_cai_na_reserva(tmp_path):
    falso = _falso(
        tmp_path / "f",
        f'case "$*" in *"--psm 1"*) echo "falha" >&2; exit 1;; *) cat "{tmp_path / "bom.tsv"}"; exit 0;; esac',
    )
    (tmp_path / "bom.tsv").write_text(_tsv(("95", "BOM")), encoding="utf-8")
    resultado = ocr_imagem(_png_texto(), ConfigOCR(tesseract_bin=falso))
    assert resultado.texto == "BOM"
    assert resultado.estrategia == "psm3"


def test_timeout_em_rotacao_nao_descarta_a_leitura_anterior(tmp_path):
    tsv_baixo = tmp_path / "baixo.tsv"
    tsv_baixo.write_text(_tsv(("40", "RUIDO")), encoding="utf-8")
    marca = tmp_path / "primeira_passada"
    falso = _falso(
        tmp_path / "f",
        f'if [ ! -f "{marca}" ]; then touch "{marca}"; cat "{tsv_baixo}"; exit 0; fi\nexec sleep 30',
        langs=("por", "eng"),
    )
    resultado = ocr_imagem(_png_texto(), ConfigOCR(tesseract_bin=falso, idiomas="por+eng", timeout_pagina=1))
    assert resultado.texto == "RUIDO"
    assert resultado.estrategia == "psm3"
