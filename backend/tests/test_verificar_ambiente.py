import importlib.metadata
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verificar_ambiente.sh"
CONFERIDOR = Path(__file__).resolve().parents[2] / "scripts" / "conferir_dependencias.py"


def _falso(pasta: Path, nome: str, corpo: str) -> Path:
    arq = pasta / nome
    arq.write_text("#!/bin/bash\n" + corpo, encoding="utf-8")
    arq.chmod(0o755)
    return arq


def _tesseract(pasta: Path, versao: str = "5.3.0", idiomas=("eng", "osd", "por")) -> Path:
    corpo = (
        'case "$1" in\n'
        f'  --version) echo "tesseract {versao}"; echo " leptonica-1.82.0"; exit 0 ;;\n'
        f"  --list-langs) echo 'List of available languages in \"/falso/tessdata/\" ({len(idiomas)}):'; "
        f"printf '%s\\n' {' '.join(idiomas)}; exit 0 ;;\n"
        "esac\n"
        "exit 1\n"
    )
    return _falso(pasta, "tesseract", corpo)


def _rodar(tmp_path: Path, **env) -> subprocess.CompletedProcess:
    if "REQUIREMENTS_TXT" not in env:
        req = tmp_path / "requirements.txt"
        req.write_text(f"pytest=={importlib.metadata.version('pytest')}\n", encoding="utf-8")
        env["REQUIREMENTS_TXT"] = str(req)
    if "TESSERACT_BIN" not in env:
        env["TESSERACT_BIN"] = str(_tesseract(tmp_path))
    if "CLAUDE_BIN" not in env:
        env["CLAUDE_BIN"] = str(_falso(tmp_path, "claude", 'echo "9.9.9 (Claude Code)"\nexit 0\n'))
    if "SOFFICE_BIN" not in env:
        env["SOFFICE_BIN"] = str(_falso(tmp_path, "soffice", f'touch "{tmp_path}/soffice_executado"\n'))
    padrao = {"VENV_PYTHON": sys.executable}
    ambiente = dict(os.environ, **{**padrao, **env})
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=tmp_path,
        timeout=120,
        capture_output=True,
        text=True,
        env=ambiente,
    )


def _linha(saida: str, item: str) -> str:
    achadas = re.findall(rf"^(?:OK|FALTA|AVISO)\s+{re.escape(item)}:.*$", saida, re.M)
    assert len(achadas) == 1, f"{item!r}: esperava 1 linha de status, veio {len(achadas)}\n{saida}"
    return achadas[0]


def _status(saida: str, item: str) -> str:
    return _linha(saida, item).split()[0]


def test_ambiente_completo_sai_zero(tmp_path):
    r = _rodar(tmp_path)
    saida = r.stdout
    assert r.returncode == 0, saida + r.stderr
    assert _status(saida, "Python do venv") == "OK"
    assert _status(saida, "Dependências do backend") == "OK"
    assert _status(saida, "Tesseract") == "OK"
    assert "5.3.0" in _linha(saida, "Tesseract")
    assert _status(saida, "Idioma do OCR por") == "OK"
    assert _status(saida, "Idioma do OCR eng") == "OK"
    assert _status(saida, "Idioma do OCR osd") == "OK"
    assert _status(saida, "Claude Code") == "OK"
    assert "9.9.9" in _linha(saida, "Claude Code")
    assert _status(saida, "LibreOffice") == "OK"
    assert saida.strip().splitlines()[-1].startswith("Resultado: ambiente pronto")
    assert not (tmp_path / "soffice_executado").exists(), "o soffice não pode ser executado pelo script"


def test_tesseract_inexistente_sai_com_erro_e_mostra_instalacao(tmp_path):
    r = _rodar(tmp_path, TESSERACT_BIN="/caminho/inexistente")
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    assert _status(saida, "Tesseract") == "FALTA"
    assert "/caminho/inexistente" in _linha(saida, "Tesseract")
    assert "sudo apt install tesseract-ocr tesseract-ocr-por" in saida
    assert _status(saida, "Idioma do OCR por") == "FALTA"
    assert _status(saida, "Idioma do OCR eng") == "FALTA"
    assert "faltando" in saida.strip().splitlines()[-1]


def test_tesseract_antigo_e_falta(tmp_path):
    r = _rodar(tmp_path, TESSERACT_BIN=str(_tesseract(tmp_path, versao="3.05.02")))
    assert r.returncode != 0
    assert _status(r.stdout, "Tesseract") == "FALTA"
    assert "3.05.02" in _linha(r.stdout, "Tesseract")


def test_versao_do_tesseract_nao_reconhecida_e_falta(tmp_path):
    estranho = _falso(tmp_path, "tesseract-estranho", 'echo "algo estranho"\nexit 0\n')
    r = _rodar(tmp_path, TESSERACT_BIN=str(estranho))
    assert r.returncode != 0
    assert _status(r.stdout, "Tesseract") == "FALTA"


@pytest.mark.parametrize(
    "idiomas, faltante, instrucao, outro",
    [
        (("eng", "osd"), "Idioma do OCR por", "tesseract-ocr-por", "Idioma do OCR eng"),
        (("osd", "por"), "Idioma do OCR eng", "tesseract-ocr-eng", "Idioma do OCR por"),
    ],
)
def test_sem_idioma_obrigatorio_e_falta(tmp_path, idiomas, faltante, instrucao, outro):
    r = _rodar(tmp_path, TESSERACT_BIN=str(_tesseract(tmp_path, idiomas=idiomas)))
    assert r.returncode != 0
    assert _status(r.stdout, faltante) == "FALTA"
    assert instrucao in r.stdout
    assert _status(r.stdout, outro) == "OK"


def test_sem_osd_claude_e_libreoffice_so_avisam(tmp_path):
    r = _rodar(
        tmp_path,
        TESSERACT_BIN=str(_tesseract(tmp_path, idiomas=("eng", "por"))),
        CLAUDE_BIN="/inexistente/claude",
        SOFFICE_BIN="/inexistente/soffice",
    )
    saida = r.stdout
    assert r.returncode == 0, saida + r.stderr
    assert _status(saida, "Idioma do OCR osd") == "AVISO"
    assert _status(saida, "Claude Code") == "AVISO"
    assert _status(saida, "LibreOffice") == "AVISO"
    assert saida.strip().splitlines()[-1].startswith("Resultado: ambiente pronto (")


def test_python_do_venv_inexistente_e_falta(tmp_path):
    r = _rodar(tmp_path, VENV_PYTHON="/inexistente/python")
    saida = r.stdout
    assert r.returncode != 0
    assert _status(saida, "Python do venv") == "FALTA"
    assert _status(saida, "Dependências do backend") == "FALTA"
    assert "npm run setup" in saida


def test_python_do_venv_antigo_e_falta(tmp_path):
    antigo = _falso(tmp_path, "python-antigo", "echo 3.10.0\nexit 1\n")
    r = _rodar(tmp_path, VENV_PYTHON=str(antigo))
    assert r.returncode != 0
    assert _status(r.stdout, "Python do venv") == "FALTA"
    assert "3.10.0" in _linha(r.stdout, "Python do venv")


def test_dependencia_com_versao_diferente_e_falta(tmp_path):
    req = tmp_path / "req-falso.txt"
    req.write_text("pytest==0.0.1\n", encoding="utf-8")
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    assert r.returncode != 0
    assert _status(r.stdout, "Dependências do backend") == "FALTA"
    assert "npm run setup" in r.stdout


def test_scripts_nao_citam_a_configuracao_da_aplicacao():
    assert ".env" not in SCRIPT.read_text(encoding="utf-8")
    assert ".env" not in CONFERIDOR.read_text(encoding="utf-8")


@pytest.mark.skipif(os.geteuid() == 0, reason="root lê arquivo sem permissão: o teste não provaria nada")
def test_requirements_sem_permissao_da_falta_sem_traceback(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text(f"pytest=={importlib.metadata.version('pytest')}\n", encoding="utf-8")
    req.chmod(0o000)
    try:
        r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    finally:
        req.chmod(0o600)
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    assert "FALTA  Dependências do backend: requirements.txt sem permissão de leitura" in saida
    assert "       → confira a permissão de leitura" in saida
    assert "Traceback" not in saida + r.stderr
    assert "o conferidor falhou" not in saida
    assert saida.strip().splitlines()[-1].startswith("Resultado: 1 item(ns) obrigatório(s) faltando")
