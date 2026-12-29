from pathlib import Path

import pytest

from app.leitura import ocr as m
from app.leitura.ocr import ConfigOCR, ErroOCR, limpar_cache_idiomas, ocr_imagem

CABECALHO_TSV = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
LANGS = ("por", "eng", "osd")
SEM_OSD = frozenset({"por", "eng"})
PSM1 = "stdin stdout -l por+eng --psm 1 tsv"
PSM3 = "stdin stdout -l por+eng --psm 3 tsv"


@pytest.fixture(autouse=True)
def cache_limpo():
    limpar_cache_idiomas()
    yield
    limpar_cache_idiomas()


def _png_branca(lado: int = 300) -> bytes:
    import pymupdf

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


def _tsv_arquivo(diretorio: Path, nome: str, conf: str, texto: str) -> Path:
    arquivo = diretorio / f"{nome}.tsv"
    linha = "\t".join(["5", "1", "1", "1", "1", "1", "0", "0", "10", "10", conf, texto])
    with open(arquivo, "w", encoding="utf-8", newline="") as f:
        f.write(CABECALHO_TSV + linha + "\n")
    return arquivo


def _chamadas(registro: Path) -> list[str]:
    if not registro.exists():
        return []
    return [linha for linha in registro.read_text(encoding="utf-8").splitlines() if linha != "--list-langs"]


@pytest.mark.parametrize(
    "texto",
    [
        "a\rb",
        "X" * 140_000,
    ],
    ids=["retorno_de_carro", "campo_gigante"],
)
def test_saida_corrompida_do_tsv_vira_erro_ocr(tmp_path, texto):
    arquivo = _tsv_arquivo(tmp_path, "corrompida", "90", texto)
    falso = _falso(tmp_path, f'cat "{arquivo}"\nexit 0')
    with pytest.raises(ErroOCR, match="saída inválida"):
        ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso))


def test_releitura_com_saida_corrompida_fica_com_o_psm1(tmp_path):
    registro = tmp_path / "chamadas.txt"
    ruido = _tsv_arquivo(tmp_path, "ruido", "68", "RUIDO")
    corrompida = _tsv_arquivo(tmp_path, "corrompida", "93", "BOA\rPALAVRA")
    corpo = f'case "$*" in\n  *"--psm 1"*) cat "{ruido}" ;;\n  *) cat "{corrompida}" ;;\nesac\nexit 0'
    falso = _falso(tmp_path, corpo, registro=registro)
    resultado = ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso, confianca_minima=70))
    assert resultado.texto == "RUIDO"
    assert resultado.estrategia == "psm1_osd"
    assert _chamadas(registro) == [PSM1, PSM3]


def test_rotacao_com_saida_corrompida_para_e_fica_com_a_primeira(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: SEM_OSD)
    registro = tmp_path / "chamadas.txt"
    primeira = _tsv_arquivo(tmp_path, "primeira", "40", "PRIMEIRA")
    corrompida = _tsv_arquivo(tmp_path, "corrompida", "90", "X\rY")
    contador = tmp_path / "contador"
    corpo = (
        f'n=$(cat "{contador}" 2>/dev/null || echo 0)\n'
        "n=$((n + 1))\n"
        f'echo "$n" > "{contador}"\n'
        f'if [ "$n" -eq 1 ]; then cat "{primeira}"; else cat "{corrompida}"; fi\n'
        "exit 0"
    )
    falso = _falso(tmp_path, corpo, langs=("por", "eng"), registro=registro)
    resultado = ocr_imagem(_png_branca(), ConfigOCR(tesseract_bin=falso, confianca_minima=60))
    assert resultado.texto == "PRIMEIRA"
    assert resultado.estrategia == "psm3"
    assert len(_chamadas(registro)) == 2
