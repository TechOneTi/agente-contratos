import os
import struct
import subprocess
import sys
import time
import unicodedata
import zlib
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.leitura import ocr as m
from app.leitura.ocr import (
    ConfigOCR,
    ErroOCR,
    OCRDesligado,
    OCRIndisponivel,
    ResultadoOCR,
    _reconstruir_tsv,
    config_ocr,
    girar_png,
    limpar_cache_idiomas,
    ocr_imagem,
)

TEXTO_PT = "CLÁUSULA QUINTA – DO REAJUSTE … IPCA … 10/12/2026"
PALAVRAS_CHAVE = ["CLAUSULA QUINTA", "REAJUSTE", "IPCA", "10/12/2026"]
CABECALHO_TSV = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
)
LANGS_PADRAO = ("por", "eng", "osd")
BACKEND = str(Path(__file__).resolve().parent.parent)


@pytest.fixture(autouse=True)
def cache_limpo():
    limpar_cache_idiomas()
    yield
    limpar_cache_idiomas()


def _normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


def _png_texto(texto: str = TEXTO_PT) -> bytes:
    doc = pymupdf.open()
    try:
        pagina = doc.new_page(width=595, height=842)
        pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 300), texto, fontname="helv", fontsize=14)
        return pagina.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).tobytes("png")
    finally:
        doc.close()


def _png_branca() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 300, 300), False)
    pix.clear_with(255)
    return pix.tobytes("png")


def _config(**kwargs) -> ConfigOCR:
    return ConfigOCR(**kwargs)


def _falso(tmp_path: Path, corpo: str, langs=LANGS_PADRAO, registro: Path | None = None) -> str:
    partes = ["#!/bin/sh"]
    if registro is not None:
        partes.append(f'echo "$*" >> "{registro}"')
    partes += [
        'if [ "$1" = "--list-langs" ]; then',
        '  echo "List of available languages (%d):"' % len(langs),
        *[f'  echo "{lang}"' for lang in langs],
        "  exit 0",
        "fi",
        corpo,
    ]
    caminho = tmp_path / "tesseract_falso"
    caminho.write_text("\n".join(partes) + "\n", encoding="utf-8")
    caminho.chmod(0o755)
    return str(caminho)


def _saida_vazia(tmp_path: Path) -> Path:
    arquivo = tmp_path / "saida.tsv"
    arquivo.write_text(CABECALHO_TSV, encoding="utf-8")
    return arquivo


def _arquivo_tsv(tmp_path: Path, nome: str, conf: str, texto: str) -> Path:
    arquivo = tmp_path / f"{nome}.tsv"
    arquivo.write_text(CABECALHO_TSV + _linha("5", "1", "1", "1", "1", conf, texto) + "\n", encoding="utf-8")
    return arquivo


def _linha(nivel: str, bloco: str, par: str, linha: str, palavra: str, conf: str, texto: str) -> str:
    return "\t".join([nivel, "1", bloco, par, linha, palavra, "0", "0", "10", "10", conf, texto])


def test_ocr_texto_portugues_com_acentos():
    resultado = ocr_imagem(_png_texto(), _config())
    texto = _normalizar(resultado.texto)
    for palavra in PALAVRAS_CHAVE:
        assert palavra in texto, (palavra, texto)
    assert resultado.confianca_media > 60
    assert resultado.estrategia == "psm1_osd"
    assert resultado.palavras > 0


def test_com_osd_uma_passada_psm1(tmp_path):
    registro = tmp_path / "chamadas.txt"
    boa = _arquivo_tsv(tmp_path, "boa", "95", "TEXTO")
    falso = _falso(tmp_path, f'cat "{boa}"\nexit 0', registro=registro)
    resultado = ocr_imagem(_png_texto(), _config(tesseract_bin=falso))
    assert resultado.estrategia == "psm1_osd"
    chamadas_de_ocr = [linha for linha in registro.read_text(encoding="utf-8").splitlines() if linha != "--list-langs"]
    assert chamadas_de_ocr == ["stdin stdout -l por+eng --psm 1 tsv"]


def test_ocr_imagem_girada_90_com_osd():
    girada = girar_png(_png_texto(), 90)
    resultado = ocr_imagem(girada, _config())
    texto = _normalizar(resultado.texto)
    for palavra in PALAVRAS_CHAVE:
        assert palavra in texto, (palavra, texto)
    assert resultado.confianca_media > 60
    assert resultado.estrategia == "psm1_osd"


def test_ocr_imagem_girada_sem_osd_tenta_rotacoes(monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: frozenset({"por", "eng"}))
    girada = girar_png(_png_texto(), 90)
    resultado = ocr_imagem(girada, _config(confianca_minima=95))
    texto = _normalizar(resultado.texto)
    for palavra in PALAVRAS_CHAVE:
        assert palavra in texto, (palavra, texto)
    assert resultado.estrategia.startswith("rotacao_"), resultado.estrategia


def test_pagina_branca_sem_palavras():
    resultado = ocr_imagem(_png_branca(), _config())
    assert resultado.texto == ""
    assert resultado.palavras == 0
    assert resultado.confianca_media == 0.0
    assert resultado.palavras_baixa_confianca == 0


def test_reconstrucao_do_tsv():
    saida = CABECALHO_TSV + "\n".join([
        _linha("1", "0", "0", "0", "0", "-1", ""),
        _linha("5", "1", "1", "1", "1", "90", "CLÁUSULA"),
        _linha("5", "1", "1", "1", "1", "80", "QUINTA"),
        _linha("5", "1", "1", "2", "1", "50", "DO"),
        _linha("5", "1", "1", "2", "2", "70", "REAJUSTE"),
        _linha("5", "1", "1", "2", "3", "-1", "lixo"),
        _linha("5", "1", "1", "2", "4", "95", ""),
        _linha("5", "2", "1", "1", "1", "100", "IPCA"),
        _linha("5", "2", "1", "1", "2", "60", "10/12/2026"),
    ]) + "\n"
    resultado = _reconstruir_tsv(saida, confianca_minima=65)
    assert resultado.texto == "CLÁUSULA QUINTA\nDO REAJUSTE\n\nIPCA 10/12/2026"
    assert resultado.palavras == 6
    assert resultado.confianca_media == 75.0
    assert resultado.palavras_baixa_confianca == 2


def test_timeout_do_binario_falso(tmp_path):
    pid_arquivo = tmp_path / "pid"
    falso = _falso(tmp_path, f'echo $$ > "{pid_arquivo}"\nexec sleep 30')
    inicio = time.monotonic()
    with pytest.raises(ErroOCR, match="passou de 1 s"):
        ocr_imagem(_png_texto(), _config(tesseract_bin=falso, timeout_pagina=1))
    assert time.monotonic() - inicio < 10
    pid = int(pid_arquivo.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_binario_inexistente():
    with pytest.raises(OCRIndisponivel, match="apt install tesseract-ocr"):
        ocr_imagem(_png_texto(), _config(tesseract_bin="/nao/existe/tesseract"))


def test_idioma_ausente(tmp_path):
    registro = tmp_path / "chamadas.txt"
    falso = _falso(tmp_path, 'echo "chamada de OCR" >> "%s"\nexit 0' % registro, langs=("eng",), registro=registro)
    with pytest.raises(OCRIndisponivel, match="tesseract-ocr-por"):
        ocr_imagem(_png_texto(), _config(tesseract_bin=falso, idiomas="por+eng"))
    assert registro.read_text(encoding="utf-8").splitlines() == ["--list-langs"]


def test_ocr_desligado_nao_chama_binario(monkeypatch):
    def proibido(*_a, **_k):
        raise AssertionError("o binário não pode ser chamado com OCR desligado")

    monkeypatch.setattr(m.subprocess, "run", proibido)
    monkeypatch.setattr(m.subprocess, "Popen", proibido)
    with pytest.raises(OCRDesligado, match="OCR_ATIVO=false"):
        ocr_imagem(_png_texto(), _config(ativo=False))
    assert issubclass(OCRDesligado, OCRIndisponivel)


def test_codigo_de_saida_diferente_de_zero(tmp_path):
    falso = _falso(tmp_path, "exit 3")
    with pytest.raises(ErroOCR) as info:
        ocr_imagem(_png_texto(), _config(tesseract_bin=falso))
    assert str(info.value) == "Tesseract falhou (código 3)."


def test_saida_invalida(tmp_path):
    falso = _falso(tmp_path, 'echo "isto não é um TSV"\nexit 0')
    with pytest.raises(ErroOCR, match="saída inválida"):
        ocr_imagem(_png_texto(), _config(tesseract_bin=falso))


def test_morte_por_sinal_vira_erro_de_memoria(tmp_path):
    falso = _falso(tmp_path, "kill -9 $$")
    with pytest.raises(ErroOCR) as info:
        ocr_imagem(_png_texto(), _config(tesseract_bin=falso))
    assert str(info.value) == "OCR sem memória (limite de 1536 MB)."


def test_ambiente_minimo(tmp_path, monkeypatch):
    monkeypatch.setenv("SEGREDO_SENTINELA_OCR", "nao_pode_vazar")
    monkeypatch.setenv("TESSDATA_PREFIX", "/dados/tessdata-teste")
    registro_env = tmp_path / "env.txt"
    falso = _falso(tmp_path, f'env > "{registro_env}"\ncat "{_saida_vazia(tmp_path)}"\nexit 0')
    ocr_imagem(_png_texto(), _config(tesseract_bin=falso))
    variaveis = {}
    for linha in registro_env.read_text(encoding="utf-8").splitlines():
        chave, _, valor = linha.partition("=")
        variaveis[chave] = valor
    for ruido in ("PWD", "OLDPWD", "SHLVL", "_"):
        variaveis.pop(ruido, None)
    assert set(variaveis) == {"PATH", "LANG", "OMP_THREAD_LIMIT", "TESSDATA_PREFIX"}
    assert variaveis["LANG"] == "C.UTF-8"
    assert variaveis["OMP_THREAD_LIMIT"] == "1"
    assert variaveis["TESSDATA_PREFIX"] == "/dados/tessdata-teste"
    assert "SEGREDO_SENTINELA_OCR" not in variaveis


def test_ambiente_limite_de_memoria_aplicado(tmp_path):
    arquivo_limite = tmp_path / "limite.txt"
    falso = _falso(tmp_path, f'ulimit -v > "{arquivo_limite}"\ncat "{_saida_vazia(tmp_path)}"\nexit 0')
    ocr_imagem(_png_texto(), _config(tesseract_bin=falso, memoria_mb=1536))
    assert int(arquivo_limite.read_text().strip()) == 1536 * 1024


def test_config_ocr_de_settings():
    settings = Settings(
        _env_file=None,
        ocr_ativo=False,
        ocr_idiomas="por",
        ocr_dpi=200,
        ocr_timeout_pagina_segundos=45,
        ocr_confianca_minima=70,
        tesseract_bin="/x/tesseract",
        extracao_memoria_mb=1024,
    )
    assert config_ocr(settings) == ConfigOCR(
        ativo=False, idiomas="por", dpi=200, timeout_pagina=45, confianca_minima=70,
        tesseract_bin="/x/tesseract", memoria_mb=1024,
    )
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ocr_idiomas="por;rm")


def test_padroes_do_ocr_seguem_o_tarefas():
    settings = Settings(_env_file=None)
    assert settings.ocr_timeout_pagina_segundos == 90
    assert settings.ocr_confianca_minima == 70
    assert ConfigOCR().timeout_pagina == 90
    assert ConfigOCR().confianca_minima == 70


def test_girar_png():
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 300, 120), False)
    pix.clear_with(255)
    png = pix.tobytes("png")
    girada = pymupdf.Pixmap(girar_png(png, 90))
    assert abs(girada.width - 120) <= 2
    assert abs(girada.height - 300) <= 2
    with pytest.raises(ValueError):
        girar_png(png, 45)


def test_resultado_e_tipos_publicos():
    resultado = ResultadoOCR(texto="a", confianca_media=1.0, palavras=1, palavras_baixa_confianca=0, estrategia="psm3")
    assert resultado.estrategia == "psm3"
    assert issubclass(ErroOCR, Exception)


def _chamadas(registro: Path) -> list[str]:
    if not registro.exists():
        return []
    return [linha for linha in registro.read_text(encoding="utf-8").splitlines() if linha != "--list-langs"]


def test_psm1_com_erro_cai_na_reserva_psm3(tmp_path):
    registro = tmp_path / "chamadas.txt"
    bom = tmp_path / "bom.tsv"
    bom.write_text(CABECALHO_TSV + _linha("5", "1", "1", "1", "1", "95", "BOM") + "\n", encoding="utf-8")
    corpo = f'case "$*" in\n  *"--psm 1"*) exit 2 ;;\n  *) cat "{bom}"; exit 0 ;;\nesac'
    falso = _falso(tmp_path, corpo, registro=registro)
    resultado = ocr_imagem(_png_texto(), _config(tesseract_bin=falso))
    assert resultado.texto == "BOM"
    assert resultado.estrategia == "psm3"
    assert _chamadas(registro) == [
        "stdin stdout -l por+eng --psm 1 tsv",
        "stdin stdout -l por+eng --psm 3 tsv",
    ]


def test_psm1_timeout_nao_tem_reserva(tmp_path):
    registro = tmp_path / "chamadas.txt"
    corpo = 'case "$*" in\n  *"--psm 1"*) exec sleep 30 ;;\n  *) exit 0 ;;\nesac'
    falso = _falso(tmp_path, corpo, registro=registro)
    inicio = time.monotonic()
    with pytest.raises(ErroOCR, match="passou de 1 s"):
        ocr_imagem(_png_texto(), _config(tesseract_bin=falso, timeout_pagina=1))
    assert time.monotonic() - inicio < 10
    assert _chamadas(registro) == ["stdin stdout -l por+eng --psm 1 tsv"]


def test_psm1_e_reserva_falham_levanta_o_erro_da_psm1(tmp_path):
    registro = tmp_path / "chamadas.txt"
    corpo = 'case "$*" in\n  *"--psm 1"*) exit 2 ;;\n  *) exit 5 ;;\nesac'
    falso = _falso(tmp_path, corpo, registro=registro)
    with pytest.raises(ErroOCR) as info:
        ocr_imagem(_png_texto(), _config(tesseract_bin=falso))
    assert str(info.value) == "Tesseract falhou (código 2)."
    assert len(_chamadas(registro)) == 2


def test_sem_osd_erro_na_primeira_passada_continua_levantando(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: frozenset({"por", "eng"}))
    registro = tmp_path / "chamadas.txt"
    falso = _falso(tmp_path, "exit 2", langs=("por", "eng"), registro=registro)
    with pytest.raises(ErroOCR) as info:
        ocr_imagem(_png_branca(), _config(tesseract_bin=falso))
    assert str(info.value) == "Tesseract falhou (código 2)."
    assert _chamadas(registro) == ["stdin stdout -l por+eng --psm 3 tsv"]


def test_sem_osd_rotacao_que_falha_para_e_fica_com_a_melhor_leitura(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: frozenset({"por", "eng"}))
    registro = tmp_path / "chamadas.txt"
    ruido = tmp_path / "ruido.tsv"
    ruido.write_text(CABECALHO_TSV + _linha("5", "1", "1", "1", "1", "40", "RUIDO") + "\n", encoding="utf-8")
    melhor = tmp_path / "melhor.tsv"
    melhor.write_text(CABECALHO_TSV + _linha("5", "1", "1", "1", "1", "50", "MELHOR") + "\n", encoding="utf-8")
    contador = tmp_path / "contador"
    corpo = (
        f'n=$(cat "{contador}" 2>/dev/null || echo 0)\n'
        'n=$((n + 1))\n'
        f'echo "$n" > "{contador}"\n'
        'case "$n" in\n'
        f'  1) cat "{ruido}" ;;\n'
        f'  2) cat "{melhor}" ;;\n'
        '  *) exit 1 ;;\n'
        'esac\n'
        'exit 0'
    )
    falso = _falso(tmp_path, corpo, langs=("por", "eng"), registro=registro)
    resultado = ocr_imagem(_png_branca(), _config(tesseract_bin=falso, confianca_minima=60))
    assert resultado.texto == "MELHOR"
    assert resultado.estrategia == "rotacao_90"
    assert resultado.confianca_media == 50.0
    assert _chamadas(registro) == ["stdin stdout -l por+eng --psm 3 tsv"] * 3


def test_falha_ao_aplicar_limite_de_memoria_vira_erro_ocr(tmp_path, monkeypatch):
    def limite_recusado(_mb):
        def recusar():
            raise ValueError("limite recusado pelo sistema")

        return recusar

    monkeypatch.setattr(m, "_limitador_de_memoria", limite_recusado)
    falso = _falso(tmp_path, "exit 0")
    with pytest.raises(ErroOCR) as info:
        ocr_imagem(_png_branca(), _config(tesseract_bin=falso, memoria_mb=1536))
    assert str(info.value) == "Não foi possível aplicar o limite de memória do OCR (1536 MB)."


def test_limite_de_memoria_nao_pede_mais_que_o_sistema(tmp_path):
    arquivo_limite = tmp_path / "limite.txt"
    falso = _falso(tmp_path, f'ulimit -v > "{arquivo_limite}"\ncat "{_saida_vazia(tmp_path)}"\nexit 0')
    codigo = (
        "import sys, resource\n"
        f"sys.path.insert(0, {BACKEND!r})\n"
        "from app.leitura.ocr import ConfigOCR, ocr_imagem\n"
        "resource.setrlimit(resource.RLIMIT_AS, (800 * 1024 * 1024, 800 * 1024 * 1024))\n"
        f"ocr_imagem(b'png', ConfigOCR(tesseract_bin={falso!r}, memoria_mb=1536))\n"
        "print('OK')\n"
    )
    r = subprocess.run([sys.executable, "-I", "-c", codigo], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and r.stdout.strip() == "OK", r.stderr[-300:]
    assert int(arquivo_limite.read_text().strip()) == 800 * 1024


@pytest.mark.parametrize("conf", ["nan", "NaN", "inf", "-inf"])
def test_conf_nao_finita_no_tsv_e_saida_invalida(conf):
    saida = CABECALHO_TSV + _linha("5", "1", "1", "1", "1", conf, "IPCA") + "\n"
    with pytest.raises(ErroOCR, match="saída inválida"):
        _reconstruir_tsv(saida, confianca_minima=70)


def _chamadas_de_ocr(registro: Path) -> list[str]:
    return [linha for linha in registro.read_text(encoding="utf-8").splitlines() if linha != "--list-langs"]


PSM1 = "stdin stdout -l por+eng --psm 1 tsv"
PSM3 = "stdin stdout -l por+eng --psm 3 tsv"


def test_psm1_abaixo_do_minimo_com_osd_releitura_psm3_vence(tmp_path):
    registro = tmp_path / "chamadas.txt"
    ruido = _arquivo_tsv(tmp_path, "ruido", "68", "RUIDO")
    bom = _arquivo_tsv(tmp_path, "bom", "93", "BOM")
    corpo = f'case "$*" in\n  *"--psm 1"*) cat "{ruido}" ;;\n  *) cat "{bom}" ;;\nesac\nexit 0'
    falso = _falso(tmp_path, corpo, registro=registro)
    resultado = ocr_imagem(_png_branca(), _config(tesseract_bin=falso, confianca_minima=70))
    assert resultado.texto == "BOM"
    assert resultado.estrategia == "psm3"
    assert resultado.confianca_media == 93.0
    assert _chamadas_de_ocr(registro) == [PSM1, PSM3]


def test_psm1_acima_do_minimo_com_osd_nao_relê(tmp_path):
    registro = tmp_path / "chamadas.txt"
    boa = _arquivo_tsv(tmp_path, "boa", "95", "BOM")
    falso = _falso(tmp_path, f'cat "{boa}"\nexit 0', registro=registro)
    resultado = ocr_imagem(_png_branca(), _config(tesseract_bin=falso, confianca_minima=70))
    assert resultado.estrategia == "psm1_osd"
    assert resultado.texto == "BOM"
    assert _chamadas_de_ocr(registro) == [PSM1]


def test_releitura_psm3_com_erro_fica_com_o_psm1(tmp_path):
    registro = tmp_path / "chamadas.txt"
    ruido = _arquivo_tsv(tmp_path, "ruido", "40", "RUIDO")
    corpo = f'case "$*" in\n  *"--psm 1"*) cat "{ruido}" ;;\n  *) exit 2 ;;\nesac\nexit 0'
    falso = _falso(tmp_path, corpo, registro=registro)
    resultado = ocr_imagem(_png_branca(), _config(tesseract_bin=falso, confianca_minima=70))
    assert resultado.texto == "RUIDO"
    assert resultado.estrategia == "psm1_osd"
    assert _chamadas_de_ocr(registro) == [PSM1, PSM3]


def test_releitura_psm3_que_estoura_o_tempo_fica_com_o_psm1(tmp_path):
    ruido = _arquivo_tsv(tmp_path, "ruido", "40", "RUIDO")
    corpo = f'case "$*" in\n  *"--psm 1"*) cat "{ruido}" ;;\n  *) exec sleep 30 ;;\nesac\nexit 0'
    falso = _falso(tmp_path, corpo)
    inicio = time.monotonic()
    resultado = ocr_imagem(_png_branca(), _config(tesseract_bin=falso, timeout_pagina=1, confianca_minima=70))
    assert time.monotonic() - inicio < 10
    assert resultado.texto == "RUIDO"
    assert resultado.estrategia == "psm1_osd"


def test_empate_na_releitura_fica_com_o_psm1(tmp_path):
    registro = tmp_path / "chamadas.txt"
    primeiro = _arquivo_tsv(tmp_path, "primeiro", "60", "PRIMEIRO")
    segundo = _arquivo_tsv(tmp_path, "segundo", "60", "SEGUNDO")
    corpo = f'case "$*" in\n  *"--psm 1"*) cat "{primeiro}" ;;\n  *) cat "{segundo}" ;;\nesac\nexit 0'
    falso = _falso(tmp_path, corpo, registro=registro)
    resultado = ocr_imagem(_png_branca(), _config(tesseract_bin=falso, confianca_minima=70))
    assert resultado.texto == "PRIMEIRO"
    assert resultado.estrategia == "psm1_osd"
    assert _chamadas_de_ocr(registro) == [PSM1, PSM3]


def _png_cabecalho(largura: int, altura: int) -> bytes:
    def bloco(tipo: bytes, dados: bytes) -> bytes:
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados))

    ihdr = struct.pack(">II", largura, altura) + bytes([8, 0, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", ihdr) + bloco(b"IEND", b"")


def _proibido_decodificar(*_args, **_kwargs):
    raise AssertionError("a imagem foi decodificada antes de conferir o tamanho")


@pytest.mark.parametrize("graus", [90, 180, 270])
@pytest.mark.parametrize("largura,altura", [(60_000_001, 1), (20000, 20000)])
def test_girar_png_recusa_imagem_grande_pelo_cabecalho_sem_decodificar(monkeypatch, graus, largura, altura):
    monkeypatch.setattr(pymupdf, "Pixmap", _proibido_decodificar)
    with pytest.raises(ErroOCR, match="Imagem grande demais para girar") as info:
        girar_png(_png_cabecalho(largura, altura), graus)
    assert "60 MP" in str(info.value)


@pytest.mark.parametrize(
    "entrada",
    [
        b"",
        b"\x00\x01 lixo binario " * 10,
        b"\x89PNG\r\n\x1a\n",
        b"\xff\xd8\xff\xe0" + b"\x00" * 40,
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 4 + b"NOPE" + b"\x00" * 8,
    ],
)
def test_girar_png_recusa_o_que_nao_e_png(entrada):
    with pytest.raises(ErroOCR, match="não é um PNG válido"):
        girar_png(entrada, 90)


def test_sem_osd_imagem_grande_para_a_rotacao_fica_com_a_primeira_leitura(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "idiomas_instalados", lambda _bin: frozenset({"por", "eng"}))
    monkeypatch.setattr(pymupdf, "Pixmap", _proibido_decodificar)
    registro = tmp_path / "chamadas.txt"
    ruido = _arquivo_tsv(tmp_path, "ruido", "40", "RUIDO")
    falso = _falso(tmp_path, f'cat "{ruido}"\nexit 0', langs=("por", "eng"), registro=registro)
    resultado = ocr_imagem(_png_cabecalho(20000, 20000), _config(tesseract_bin=falso, confianca_minima=60))
    assert resultado.texto == "RUIDO"
    assert resultado.estrategia == "psm3"
    assert _chamadas_de_ocr(registro) == [PSM3]


def test_png_com_cabecalho_valido_e_dados_corrompidos_vira_erro_ocr():
    def bloco(tipo: bytes, dados: bytes) -> bytes:
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados))

    ihdr = struct.pack(">II", 4, 4) + bytes([8, 0, 0, 0, 0])
    png = b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", ihdr) + bloco(b"IDAT", b"dados-nao-zlib") + bloco(b"IEND", b"")
    with pytest.raises(ErroOCR, match="não é um PNG válido"):
        girar_png(png, 90)
