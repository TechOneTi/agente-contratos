import importlib.metadata
import importlib.util
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verificar_ambiente.sh"
CONFERIDOR = Path(__file__).resolve().parents[2] / "scripts" / "conferir_dependencias.py"
REAL = sys.executable


def _carregar_aux():
    spec = importlib.util.spec_from_file_location("conferir_extras", CONFERIDOR)
    modulo = importlib.util.module_from_spec(spec)
    sys.modules["conferir_extras"] = modulo
    spec.loader.exec_module(modulo)
    return modulo


aux = _carregar_aux()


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
    padrao = {"VENV_PYTHON": REAL}
    ambiente = dict(os.environ, **{**padrao, **env})
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=tmp_path,
        timeout=120,
        capture_output=True,
        text=True,
        env=ambiente,
    )


def saida_resultado(saida: str) -> str:
    return saida.strip().splitlines()[-1]


def _linhas_de_status(saida: str, item: str) -> list[str]:
    return re.findall(rf"^(?:OK|FALTA|AVISO)\s+{re.escape(item)}:.*$", saida, re.M)


def _python_com_versao(pasta: Path, versao: tuple[int, int, int]) -> Path:
    tupla = f'{versao[0]}, {versao[1]}, {versao[2]}, "final", 0'
    corpo = (
        'if [ "$2" = "-c" ]; then\n'
        f"  exec \"{REAL}\" -I -c 'import sys; sys.version_info = ({tupla}); exec(sys.argv[1])' \"$3\"\n"
        "fi\n"
        f'exec "{REAL}" "$@"\n'
    )
    return _falso(pasta, "python-versao", corpo)


def _python_sem_packaging(pasta: Path) -> Path:
    corpo = (
        f'if [ "$2" = "-c" ]; then exec "{REAL}" -I "$@"; fi\n'
        f"exec \"{REAL}\" -I -c 'import sys; sys.modules[\"packaging\"] = None; sys.argv = sys.argv[1:]; "
        "import runpy; runpy.run_path(sys.argv[0], run_name=\"__main__\")' \"${@:2}\"\n"
    )
    return _falso(pasta, "python-sem-packaging", corpo)


def _python_conferidor_quebra(pasta: Path, codigo: int) -> Path:
    corpo = f'if [ "$2" = "-c" ]; then exec "{REAL}" -I "$@"; fi\nexit {codigo}\n'
    return _falso(pasta, "python-conferidor-quebra", corpo)


def test_main_sem_packaging_da_falta_exata_e_codigo_1(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("a==1.0\n", encoding="utf-8")
    monkeypatch.setattr(aux, "Requirement", None)
    assert aux.main([str(arq)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "FALTA  Dependências do backend: pacote packaging ausente no venv",
        "       → rode: npm run setup",
    ]


def test_script_sem_packaging_no_venv_da_falta_e_sai_1(tmp_path):
    r = _rodar(tmp_path, VENV_PYTHON=str(_python_sem_packaging(tmp_path)))
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    assert "FALTA  Dependências do backend: pacote packaging ausente no venv" in saida
    assert "Traceback" not in saida
    assert saida.strip().splitlines()[-1].startswith("Resultado: 1 item(ns) obrigatório(s) faltando")


@pytest.mark.parametrize(
    "versao, status, texto",
    [
        ((3, 10, 9), "FALTA", "3.10.9"),
        ((3, 11, 0), "OK", "3.11.0"),
    ],
)
def test_limite_do_python_e_3_11(tmp_path, versao, status, texto):
    r = _rodar(tmp_path, VENV_PYTHON=str(_python_com_versao(tmp_path, versao)))
    linha = _linhas_de_status(r.stdout, "Python do venv")
    assert len(linha) == 1, r.stdout
    assert linha[0].split()[0] == status
    assert texto in linha[0]
    if status == "FALTA":
        assert "precisa de 3.11 ou mais" in linha[0]
        assert r.returncode == 1


@pytest.mark.parametrize("versao, status", [("4.0.0", "OK"), ("10.0.0", "OK"), ("3.99.0", "FALTA")])
def test_limite_de_versao_do_tesseract(tmp_path, versao, status):
    r = _rodar(tmp_path, TESSERACT_BIN=str(_tesseract(tmp_path, versao=versao)))
    linha = _linhas_de_status(r.stdout, "Tesseract")
    assert len(linha) == 1, r.stdout
    assert linha[0].split()[0] == status
    assert versao in linha[0]


def test_tesseract_que_responde_so_no_stderr_conta_como_ok(tmp_path):
    corpo = (
        'case "$1" in\n'
        '  --version) echo "tesseract 5.3.0" >&2; echo " leptonica-1.82.0" >&2; exit 0 ;;\n'
        "  --list-langs) printf 'List of available languages (3):\\neng\\nosd\\npor\\n'; exit 0 ;;\n"
        "esac\n"
        "exit 1\n"
    )
    so_stderr = _falso(tmp_path, "tesseract-stderr", corpo)
    r = _rodar(tmp_path, TESSERACT_BIN=str(so_stderr))
    assert _linhas_de_status(r.stdout, "Tesseract")[0].startswith("OK")
    assert "5.3.0" in _linhas_de_status(r.stdout, "Tesseract")[0]


def test_tesseract_sem_resposta_ao_version_e_falta(tmp_path):
    mudo = _falso(tmp_path, "tesseract-mudo", "exit 1\n")
    r = _rodar(tmp_path, TESSERACT_BIN=str(mudo))
    assert r.returncode == 1
    linha = _linhas_de_status(r.stdout, "Tesseract")
    assert len(linha) == 1 and linha[0].startswith("FALTA")
    assert "não respondeu ao --version" in linha[0]
    assert "sudo apt install tesseract-ocr tesseract-ocr-por" in r.stdout


def test_conferidor_que_quebra_sem_imprimir_vira_uma_falta_com_instrucao(tmp_path):
    r = _rodar(tmp_path, VENV_PYTHON=str(_python_conferidor_quebra(tmp_path, 3)))
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    assert _linhas_de_status(saida, "Dependências do backend") == [
        "FALTA  Dependências do backend: o conferidor falhou (código 3)"
    ]
    assert "       → rode: npm run setup" in saida
    assert saida.strip().splitlines()[-1].startswith("Resultado: 1 item(ns) obrigatório(s) faltando")


def test_requirements_inexistente_tem_instrucao_e_conta_uma_falta(tmp_path):
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(tmp_path / "nao-existe.txt"))
    saida = r.stdout
    assert r.returncode == 1
    assert "FALTA  Dependências do backend: requirements.txt não encontrado" in saida
    assert "       → confira o caminho do requirements.txt (variável REQUIREMENTS_TXT)" in saida
    assert saida.strip().splitlines()[-1].startswith("Resultado: 1 item(ns) obrigatório(s) faltando")


def test_dependencia_com_versao_diferente_conta_uma_falta_so(tmp_path):
    req = tmp_path / "req-falso.txt"
    req.write_text("pytest==0.0.1\n", encoding="utf-8")
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    assert r.returncode == 1
    assert saida_resultado(r.stdout) == "Resultado: 1 item(ns) obrigatório(s) faltando. Instale o indicado acima e rode de novo."


def test_sem_python_do_venv_nao_imprime_pacotes_sobrando(tmp_path):
    r = _rodar(tmp_path, VENV_PYTHON="/inexistente/python")
    assert "Pacotes sobrando" not in r.stdout


def test_formato_de_cada_linha_de_status_e_um_item_por_linha(tmp_path):
    r = _rodar(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    itens = [
        "Python do venv", "Dependências do backend", "Pacotes sobrando no venv", "Tesseract",
        "Idioma do OCR por", "Idioma do OCR eng", "Idioma do OCR osd", "Claude Code", "LibreOffice",
    ]
    for item in itens:
        assert len(_linhas_de_status(r.stdout, item)) == 1, item
    for linha in r.stdout.splitlines():
        m = re.match(r"^(OK|FALTA|AVISO)( *)(.*)$", linha)
        if m:
            assert linha[:7] == f"{m.group(1):<6} ", linha
        elif linha.startswith(" "):
            assert linha.startswith("       → "), linha
    assert r.stdout.strip().splitlines()[-1].startswith("Resultado: ambiente pronto")


def test_python_do_venv_que_trava_respeita_o_timeout(tmp_path):
    travado = _falso(tmp_path, "python-travado", "exec sleep 60\n")
    inicio = time.monotonic()
    r = _rodar(tmp_path, VENV_PYTHON=str(travado))
    duracao = time.monotonic() - inicio
    assert duracao < 40, f"o script ficou {duracao:.0f}s preso: falta o timeout"
    assert r.returncode == 1
    assert _linhas_de_status(r.stdout, "Python do venv")[0].startswith("FALTA")


def _venv_falso(monkeypatch, instalados, dependencias):
    monkeypatch.setattr(aux, "_ler_venv", lambda: (instalados, dependencias))


def test_main_detalhar_lista_indiretas_por_direta(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("a==1.0\nc==3.0\n", encoding="utf-8")
    _venv_falso(
        monkeypatch,
        {"a": "1.0", "b": "2.0", "c": "3.0"},
        {"a": ["b>=1"], "b": [], "c": []},
    )
    assert aux.main([str(arq), "--detalhar"]) == 0
    saida = capsys.readouterr().out
    assert "INFO   a 1.0 traz: b" in saida
    assert "INFO   c 3.0 traz: nada" in saida


def test_main_sobra_vira_aviso_com_instrucao_e_sai_0(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("a==1.0\n", encoding="utf-8")
    _venv_falso(monkeypatch, {"a": "1.0", "z": "9.0"}, {"a": [], "z": []})
    assert aux.main([str(arq)]) == 0
    saida = capsys.readouterr().out.splitlines()
    assert "AVISO  Pacotes sobrando no venv: z (não removidos)" in saida
    assert any(linha.startswith("       → não estão no requirements.txt") for linha in saida)
    assert "OK     Pacotes sobrando no venv: nenhum" not in saida


def test_main_conta_indiretas_do_fecho(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("a==1.0\n", encoding="utf-8")
    _venv_falso(monkeypatch, {"a": "1.0", "b": "2.0", "c": "3.0"}, {"a": ["b>=1"], "b": ["c"], "c": []})
    assert aux.main([str(arq)]) == 0
    assert "(+ 2 indireta(s))" in capsys.readouterr().out


def test_main_versao_errada_nao_imprime_linha_de_sobra(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("a==1.0\n", encoding="utf-8")
    _venv_falso(monkeypatch, {"a": "2.0", "z": "9.0"}, {"a": [], "z": []})
    assert aux.main([str(arq)]) == 1
    saida = capsys.readouterr().out
    assert "Pacotes sobrando" not in saida
    assert "AVISO" not in saida


def test_fecho_propaga_extras_declarados_por_dependencia():
    reqs = aux.ler_requirements("a==1\n")
    grafo = {"a": ["b[y]>=1"], "b": ["c; extra == 'y'"], "c": []}
    assert aux.fecho_dependencias(reqs, grafo) == {"a", "b", "c"}


def test_requirements_ilegivel_da_falta_sem_traceback(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("a==1.0\n", encoding="utf-8")

    def negar(self, *args, **kwargs):
        raise PermissionError(13, "Permissão negada", str(self))

    monkeypatch.setattr(aux.Path, "read_text", negar)
    assert aux.main([str(arq)]) == 1
    linhas = capsys.readouterr().out.splitlines()
    faltas = [linha for linha in linhas if linha.startswith("FALTA")]
    assert len(faltas) == 1 and faltas[0].startswith("FALTA  Dependências do backend: requirements.txt"), linhas
    assert any(linha.startswith("       → ") for linha in linhas)


@pytest.mark.skipif(os.geteuid() == 0, reason="root entra em pasta sem permissão: o teste não provaria nada")
def test_pasta_pai_sem_permissao_de_busca_da_falta_sem_traceback_no_script(tmp_path):
    pasta = tmp_path / "trancada"
    pasta.mkdir()
    req = pasta / "requirements.txt"
    req.write_text("pytest==1.0\n", encoding="utf-8")
    pasta.chmod(0o600)
    try:
        r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    finally:
        pasta.chmod(0o755)
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    linhas = _linhas_de_status(saida, "Dependências do backend")
    assert len(linhas) == 1, saida
    assert linhas[0].startswith("FALTA  Dependências do backend: requirements.txt sem permissão de leitura"), linhas[0]
    assert "       → confira a permissão de leitura do arquivo" in saida
    assert "Traceback" not in saida + r.stderr
    assert "o conferidor falhou" not in saida
    assert saida_resultado(saida).startswith("Resultado: 1 item(ns) obrigatório(s) faltando")


def test_requirements_fora_de_utf8_no_script_da_falta_sem_traceback(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_bytes(b"pytest==1.0\n\xff\xfe\n")
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    linhas = _linhas_de_status(saida, "Dependências do backend")
    assert len(linhas) == 1 and "não está em UTF-8" in linhas[0], saida
    assert "       → salve o requirements.txt em UTF-8" in saida
    assert "codec" not in saida + r.stderr
    assert "Traceback" not in saida + r.stderr
    assert saida_resultado(saida).startswith("Resultado: 1 item(ns) obrigatório(s) faltando")


def test_requirements_sem_nenhuma_dependencia_fixada_nao_pode_dar_ok(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("# sem dependências\n\n", encoding="utf-8")
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    linhas = _linhas_de_status(r.stdout, "Dependências do backend")
    assert len(linhas) == 1, r.stdout
    assert linhas[0].startswith("FALTA"), linhas[0]
    assert r.returncode == 1, r.stdout


def test_requirements_com_bom_utf8_e_linha_valida_nao_e_recusado(tmp_path):
    versao = importlib.metadata.version("pytest")
    req = tmp_path / "requirements.txt"
    req.write_bytes(b"\xef\xbb\xbf" + f"pytest=={versao}\n".encode("utf-8"))
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    linhas = _linhas_de_status(r.stdout, "Dependências do backend")
    assert len(linhas) == 1 and linhas[0].startswith("OK"), r.stdout
    assert r.returncode == 0, r.stdout


@pytest.mark.parametrize(
    "conteudo",
    [b"\xef\xbb\xbf", b"\xef\xbb\xbf# so comentario\n\n", b"   \n\t\n\n"],
    ids=["so_bom", "bom_e_comentarios", "so_espacos_e_linhas_em_branco"],
)
def test_requirements_sem_dependencia_com_bom_ou_espacos_da_falta_com_instrucao(tmp_path, conteudo):
    req = tmp_path / "requirements.txt"
    req.write_bytes(conteudo)
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    linhas = _linhas_de_status(saida, "Dependências do backend")
    assert len(linhas) == 1, saida
    assert linhas[0].startswith("FALTA  Dependências do backend: requirements.txt sem nenhuma dependência fixada"), linhas[0]
    assert "       → confira o requirements.txt (variável REQUIREMENTS_TXT)" in saida
    assert "OK     Dependências do backend" not in saida
    assert "Traceback" not in saida + r.stderr
    assert saida_resultado(saida).startswith("Resultado: 1 item(ns) obrigatório(s) faltando")


def test_requirements_com_bom_crlf_e_linha_valida_passa(tmp_path):
    versao = importlib.metadata.version("pytest")
    req = tmp_path / "requirements.txt"
    req.write_bytes(b"\xef\xbb\xbf" + f"pytest=={versao}\r\n# comentario\r\n\r\n".encode("utf-8"))
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    saida = r.stdout
    assert r.returncode == 0, saida + r.stderr
    linhas = _linhas_de_status(saida, "Dependências do backend")
    assert len(linhas) == 1 and linhas[0].startswith("OK"), saida
    assert "inválido" not in saida


def test_requirements_com_bom_e_linha_invalida_da_falta_com_instrucao(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_bytes(b"\xef\xbb\xbfhttpx>=1\n")
    r = _rodar(tmp_path, REQUIREMENTS_TXT=str(req))
    saida = r.stdout
    assert r.returncode == 1, saida + r.stderr
    linhas = _linhas_de_status(saida, "Dependências do backend")
    assert len(linhas) == 1 and "requirements.txt inválido (linha 1" in linhas[0], saida
    assert "       → corrija o requirements.txt" in saida
    assert "Traceback" not in saida + r.stderr
