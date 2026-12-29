import importlib.metadata
import importlib.util
import sys
from pathlib import Path

import pytest

CAMINHO = Path(__file__).resolve().parents[2] / "scripts" / "conferir_dependencias.py"


def _carregar():
    spec = importlib.util.spec_from_file_location("conferir_dependencias", CAMINHO)
    modulo = importlib.util.module_from_spec(spec)
    sys.modules["conferir_dependencias"] = modulo
    spec.loader.exec_module(modulo)
    return modulo


cd = _carregar()

GRAFO = {
    "a": ["b>=1", "d; extra == 'x'", "f; extra == 'teste'", "h; python_version < '3'"],
    "b": ["c"],
    "c": [],
    "d": [],
    "f": [],
    "g": [],
    "h": [],
    "pip": [],
}


def test_ler_requirements_aceita_extras_comentarios_e_normaliza_nome():
    texto = "# c\n\nuvicorn[standard]==0.54.0\nPyYAML==6.0.3  # fim\nFoo_Bar.baz==1.0\n"
    reqs = cd.ler_requirements(texto)
    assert [r.nome for r in reqs] == ["uvicorn", "pyyaml", "foo-bar-baz"]
    assert reqs[0].extras == {"standard"}
    assert [r.versao for r in reqs] == ["0.54.0", "6.0.3", "1.0"]
    assert [r.linha for r in reqs] == [3, 4, 5]


@pytest.mark.parametrize("linha", ["httpx>=0.28", "httpx", "-r outro.txt"])
def test_ler_requirements_recusa_versao_nao_fixa(linha):
    with pytest.raises(ValueError, match="linha 2"):
        cd.ler_requirements(f"fastapi==1.0\n{linha}\n")


def test_conferir_versoes_aponta_ausente_e_versao_diferente():
    reqs = cd.ler_requirements("a==1.0\nb==2.0\nc==3.0\n")
    problemas = cd.conferir_versoes(reqs, {"a": "1.0", "b": "2.1"})
    assert problemas == ["b: instalado 2.1, requirements pede 2.0", "c: não instalado"]


def test_conferir_versoes_tudo_certo_devolve_lista_vazia():
    reqs = cd.ler_requirements("a==1.0\nb==2.0\n")
    assert cd.conferir_versoes(reqs, {"a": "1.0", "b": "2.0"}) == []


def test_fecho_respeita_extras_e_marcadores():
    reqs = cd.ler_requirements("a[x]==1\n")
    assert cd.fecho_dependencias(reqs, GRAFO) == {"a", "b", "c", "d"}


def test_dependencia_nao_instalada_nao_quebra_o_fecho():
    reqs = cd.ler_requirements("a==1\n")
    assert cd.fecho_dependencias(reqs, {"a": ["zzz>=1"]}) == {"a"}


def test_pacotes_sobrando_ignora_ferramentas_do_venv():
    reqs = cd.ler_requirements("a[x]==1\n")
    instalados = {**GRAFO, "setuptools": [], "wheel": []}
    assert cd.pacotes_sobrando(reqs, instalados) == ["f", "g", "h"]


def test_indiretas_por_direta_exclui_pacotes_diretos():
    reqs = cd.ler_requirements("a[x]==1\nc==1\n")
    assert cd.indiretas_por_direta(reqs, GRAFO) == {"a": ["b", "d"], "c": []}


def test_main_requirements_sintetico_ok_e_versao_diferente(tmp_path, capsys):
    versao = importlib.metadata.version("pytest")
    arq = tmp_path / "requirements.txt"

    arq.write_text(f"pytest=={versao}\n", encoding="utf-8")
    assert cd.main([str(arq)]) == 0
    assert "OK     Dependências do backend:" in capsys.readouterr().out

    arq.write_text("pytest==0.0.1\n", encoding="utf-8")
    assert cd.main([str(arq)]) == 1
    saida = capsys.readouterr().out
    assert "FALTA" in saida
    assert "instalado" in saida
    assert "npm run setup" in saida


def test_main_requirements_invalido_ou_inexistente_e_falta(tmp_path, capsys):
    arq = tmp_path / "requirements.txt"
    arq.write_text("httpx>=1\n", encoding="utf-8")
    assert cd.main([str(arq)]) == 1
    assert "linha 1" in capsys.readouterr().out

    assert cd.main([str(tmp_path / "nao-existe.txt")]) == 1
    assert "não encontrado" in capsys.readouterr().out


def test_main_requirements_sem_utf8_e_falta(tmp_path, capsys):
    arq = tmp_path / "requirements.txt"
    arq.write_bytes(b"pytest==1.0\n\xff\xfe\n")
    assert cd.main([str(arq)]) == 1
    saida = capsys.readouterr().out
    linhas_falta = [linha for linha in saida.splitlines() if linha.startswith("FALTA")]
    assert len(linhas_falta) == 1, saida
    assert "não está em UTF-8" in linhas_falta[0]
    assert "       → salve o requirements.txt em UTF-8" in saida.splitlines()
    assert "codec" not in saida
    assert "Traceback" not in saida


def test_main_requirements_com_erro_de_leitura_e_falta(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("pytest==1.0\n", encoding="utf-8")

    def falhar(self, *args, **kwargs):
        raise OSError(5, "Erro de entrada e saída")

    monkeypatch.setattr(cd.Path, "read_text", falhar)
    assert cd.main([str(arq)]) == 1
    saida = capsys.readouterr().out
    linhas_falta = [linha for linha in saida.splitlines() if linha.startswith("FALTA")]
    assert len(linhas_falta) == 1, saida
    assert "não pôde ser lido" in linhas_falta[0]
    assert "OSError" in linhas_falta[0]
    assert "       → confira o arquivo" in saida
    assert "Traceback" not in saida


def test_main_pasta_pai_sem_permissao_de_busca_da_falta_sem_traceback(tmp_path, capsys, monkeypatch):
    arq = tmp_path / "requirements.txt"
    arq.write_text("pytest==1.0\n", encoding="utf-8")

    def negar(self, *args, **kwargs):
        raise PermissionError(13, "Permissão negada", str(self))

    monkeypatch.setattr(cd.Path, "is_file", negar)
    assert cd.main([str(arq)]) == 1
    saida = capsys.readouterr().out
    assert "FALTA  Dependências do backend: requirements.txt sem permissão de leitura" in saida
    assert "       → confira a permissão de leitura do arquivo" in saida
    assert "Traceback" not in saida


def test_main_requirements_sem_dependencias_e_falta(tmp_path, capsys):
    arq = tmp_path / "requirements.txt"
    arq.write_text("# só comentário\n\n", encoding="utf-8")
    assert cd.main([str(arq)]) == 1
    saida = capsys.readouterr().out
    linhas_falta = [linha for linha in saida.splitlines() if linha.startswith("FALTA")]
    assert len(linhas_falta) == 1, saida
    assert "sem nenhuma dependência fixada" in linhas_falta[0]
    assert "       → confira o requirements.txt" in saida
    assert "OK     Dependências do backend:" not in saida


def test_main_requirements_com_bom_e_aceito(tmp_path, capsys):
    versao = importlib.metadata.version("pytest")
    arq = tmp_path / "requirements.txt"
    arq.write_bytes(b"\xef\xbb\xbf" + f"pytest=={versao}\n".encode("utf-8"))
    assert cd.main([str(arq)]) == 0
    saida = capsys.readouterr().out
    assert "OK     Dependências do backend:" in saida
    assert "inválido" not in saida
