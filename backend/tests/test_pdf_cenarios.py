from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest

from app.leitura import pdf as modulo_pdf
from app.leitura import processo
from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import ConfigLeituraPdf, ler_pdf
from app.leitura.processo import ler_isolado
from app.pdf_text import MENSAGEM_MEMORIA, extrair_texto_isolado, resultado_de_documento
from tests import pdfs_sinteticos as sint

BACKEND = Path(__file__).resolve().parent.parent


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _ocr_ligado(**kwargs) -> ConfigLeituraPdf:
    return ConfigLeituraPdf(ocr=ConfigOCR(ativo=True, **kwargs))


def _ocr_falso(texto: str = "TEXTO LIDO", confianca: float = 90.0):
    def falso(png, config):
        return ResultadoOCR(texto=texto, confianca_media=confianca, palavras=3, palavras_baixa_confianca=0,
                            estrategia="falso")

    return falso


class Relogio:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def mupdf_com_avisos_restaurados():
    yield
    pymupdf.TOOLS.mupdf_display_errors(True)
    pymupdf.TOOLS.mupdf_display_warnings(True)


PDF_ZERO_PAGINAS = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
)


def test_pdf_zero_paginas_vira_sem_paginas(tmp_path):
    arq = _gravar(tmp_path, "zero.pdf", PDF_ZERO_PAGINAS)
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "sem_paginas"
    assert doc.metadados["paginas_total"] == 0
    r = resultado_de_documento(doc)
    assert (r.status, r.erro, r.paginas) == ("vazio_precisa_ocr", None, 0)


def test_arquivo_vazio_e_inexistente_nao_lidos(tmp_path):
    vazio = _gravar(tmp_path, "vazio.pdf", b"")
    for caminho in (vazio, tmp_path / "nao_existe.pdf"):
        doc = ler_pdf(caminho, ConfigLeituraPdf())
        assert doc.status == "nao_lido", caminho.name
        assert doc.motivo.startswith("erro_ao_abrir ("), doc.motivo
        assert doc.paginas == []
        r = resultado_de_documento(doc)
        assert r.status == "erro" and r.erro == doc.motivo
        assert str(caminho) not in doc.motivo


def test_isolado_arquivo_inexistente_vira_nao_lido(tmp_path):
    doc = ler_isolado(tmp_path / "nao_existe.pdf", ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("erro_ao_abrir (")


def test_limite_de_2001_paginas_no_documento(tmp_path):
    doc_pdf = pymupdf.open()
    for i in range(2001):
        doc_pdf.new_page(width=200, height=200).insert_text((20, 50), f"Pagina {i + 1}")
    arq = tmp_path / "2001.pdf"
    doc_pdf.save(str(arq))
    doc_pdf.close()
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "parcial"
    assert len(doc.paginas) == 2000
    assert doc.paginas[-1].numero == 2000
    assert doc.motivo == "páginas além do limite de 2000 não avaliadas"
    assert doc.metadados["paginas_total"] == 2001
    assert doc.metadados["limite_paginas_atingido"] is True


def test_erro_ao_renderizar_pagina_nao_vaza_e_nao_derruba(tmp_path, monkeypatch):
    chamadas = []
    original = modulo_pdf._renderizar

    def quebra_a_primeira(pagina, dpi):
        chamadas.append(1)
        if len(chamadas) == 1:
            raise RuntimeError("SEGREDO-PIXMAP-FICTICIO")
        return original(pagina, dpi)

    monkeypatch.setattr(modulo_pdf, "_renderizar", quebra_a_primeira)
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso())
    arq = _gravar(tmp_path, "esc2.pdf", sint.pdf_escaneado(2))
    doc = ler_pdf(arq, _ocr_ligado())
    assert doc.status == "parcial"
    assert [p.numero for p in doc.paginas] == [2]
    assert doc.motivo == "1 de 2 páginas não lidas (erro_na_pagina: 1)"
    assert "SEGREDO" not in doc.para_json()


def test_ocr_com_excecao_nao_prevista_vira_erro_ocr_sem_conteudo(tmp_path, monkeypatch):
    def explode(png, config):
        raise ValueError("CONTEUDO-SECRETO-FICTICIO")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", explode)
    arq = _gravar(tmp_path, "esc2.pdf", sint.pdf_escaneado(2))
    doc = ler_pdf(arq, _ocr_ligado())
    assert doc.status == "nao_lido"
    assert doc.motivo == "2 de 2 páginas não lidas (erro_ocr: 2)"
    dados = doc.para_json()
    assert "CONTEUDO-SECRETO" not in dados and "ValueError" not in dados


def test_ocr_real_sem_tesseract_marca_indisponivel_sem_repetir(tmp_path):
    arq = _gravar(tmp_path, "esc3.pdf", sint.pdf_escaneado(3))
    config = ConfigLeituraPdf(ocr=ConfigOCR(ativo=True, tesseract_bin="/caminho/que/nao/existe/tesseract"))
    doc = ler_pdf(arq, config)
    assert doc.status == "nao_lido"
    assert [i["codigo"] for i in doc.metadados["paginas_nao_lidas"]] == ["ocr_indisponivel"] * 3
    assert "ocr_indisponivel: 3" in doc.motivo
    assert "/caminho/que/nao/existe" not in doc.motivo


def test_ocr_real_com_idioma_ausente_vira_indisponivel(tmp_path):
    arq = _gravar(tmp_path, "esc1.pdf", sint.pdf_escaneado(1))
    doc = ler_pdf(arq, _ocr_ligado(idiomas="idioma-inexistente-ficticio"))
    assert doc.status == "nao_lido"
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "ocr_indisponivel"


def test_ocr_real_com_tempo_estourado_vira_erro_ocr(tmp_path):
    arq = _gravar(tmp_path, "esc2.pdf", sint.pdf_escaneado(2))
    doc = ler_pdf(arq, _ocr_ligado(timeout_pagina=0.001))
    assert doc.status == "nao_lido"
    assert doc.motivo == "2 de 2 páginas não lidas (erro_ocr: 2)"


def test_prazo_exatamente_no_limite_permite_o_ocr(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso())
    arq = _gravar(tmp_path, "esc1.pdf", sint.pdf_escaneado(1))
    no_limite = ConfigLeituraPdf(ocr=ConfigOCR(ativo=True, timeout_pagina=90.0), prazo_segundos=190.0)
    assert ler_pdf(arq, no_limite, relogio=Relogio()).status == "ok"
    logo_abaixo = ConfigLeituraPdf(ocr=ConfigOCR(ativo=True, timeout_pagina=90.0), prazo_segundos=189.999)
    doc = ler_pdf(arq, logo_abaixo, relogio=Relogio())
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "tempo_esgotado"


def test_prazo_nao_limita_pagina_nativa(tmp_path):
    relogio = Relogio()
    relogio.t = 10_000.0
    arq = _gravar(tmp_path, "texto2.pdf", sint.pdf_texto(2))
    doc = ler_pdf(arq, ConfigLeituraPdf(prazo_segundos=1.0), relogio=relogio)
    assert doc.status == "ok" and len(doc.paginas) == 2


def _roda_filho(stdin: bytes, caminho: Path) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(BACKEND), "LANG": "C.UTF-8"}
    return subprocess.run(
        [sys.executable, "-m", "app.leitura.processo", "pdf", str(caminho)],
        input=stdin, capture_output=True, cwd=BACKEND, timeout=120, env=env,
    )


def test_config_json_vai_e_volta_com_campos_nao_padrao():
    config = ConfigLeituraPdf(
        ocr=ConfigOCR(ativo=True, idiomas="por", dpi=400, timeout_pagina=12.5, confianca_minima=55.0,
                      tesseract_bin="/opt/tess", memoria_mb=777),
        max_paginas=7, max_paginas_ocr=3, prazo_segundos=123.5, memoria_mb=999,
    )
    assert processo.config_de_json(processo.config_para_json(config)) == config


def test_filho_com_config_invalida_devolve_erro_interno(tmp_path):
    arq = _gravar(tmp_path, "texto1.pdf", sint.pdf_texto(1))
    r = _roda_filho(b"isto nao e json", arq)
    assert r.returncode == 0
    doc = DocumentoLido.de_json(r.stdout)
    assert doc.status == "nao_lido"
    assert doc.motivo == "erro_interno (JSONDecodeError)"


def test_filho_sem_argumentos_mostra_uso():
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(BACKEND), "LANG": "C.UTF-8"}
    r = subprocess.run([sys.executable, "-m", "app.leitura.processo"], input=b"{}", capture_output=True,
                       cwd=BACKEND, timeout=60, env=env)
    assert r.returncode == 2
    assert b"uso:" in r.stderr and r.stdout == b""


def test_json_com_nul_e_caracteres_especiais_ida_e_volta(monkeypatch, tmp_path):
    texto = 'antes\x00depois linha "aspas" \\ barra ação 漢 \t fim'
    original = DocumentoLido(tipo_real="pdf", status="ok", paginas=[
        PaginaLida(numero=1, origem="nativo", texto=texto),
        PaginaLida(numero=2, origem="ocr", texto="OCR", confianca_ocr=0.0),
    ])
    monkeypatch.setitem(processo.LEITORES, "pdf", lambda caminho, config: original)
    dados = processo.executar_filho("pdf", str(tmp_path / "x.pdf"), processo.config_para_json(ConfigLeituraPdf()))
    assert DocumentoLido.de_json(dados) == original


def test_pai_mapeia_codigos_de_saida_e_memoria(tmp_path, monkeypatch):
    arq = tmp_path / "x.pdf"
    arq.write_bytes(b"%PDF-1.4")
    config = ConfigLeituraPdf(memoria_mb=1536)
    casos = [
        (subprocess.CompletedProcess([], -9, b"", b""), MENSAGEM_MEMORIA.format(mb=1536)),
        (subprocess.CompletedProcess([], 1, b"", b"Traceback ... MemoryError"), MENSAGEM_MEMORIA.format(mb=1536)),
        (subprocess.CompletedProcess([], 3, b"", b"qualquer"), "processo de leitura falhou (código 3)"),
        (subprocess.CompletedProcess([], 0, b"aviso do MuPDF\n{}", b""), "processo de leitura devolveu resposta inválida"),
    ]
    for resultado, esperado in casos:
        monkeypatch.setattr(processo.subprocess, "run", lambda *a, _r=resultado, **k: _r)
        doc = ler_isolado(arq, config)
        assert doc.status == "nao_lido"
        assert doc.motivo == esperado, (resultado.returncode, doc.motivo)


def test_prazo_do_pai_e_o_da_config_mais_a_folga(monkeypatch, tmp_path):
    assert processo.prazo_do_processo(ConfigLeituraPdf(prazo_segundos=100.0)) == 160.0
    assert processo.prazo_do_processo(ConfigLeituraPdf(prazo_segundos=100.0), timeout=5) == 5
    usados = []

    def fala_o_prazo(*args, **kwargs):
        usados.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(cmd="x", timeout=kwargs["timeout"])

    monkeypatch.setattr(processo.subprocess, "run", fala_o_prazo)
    doc = ler_isolado(tmp_path / "x.pdf", ConfigLeituraPdf(prazo_segundos=100.0))
    assert usados == [160.0]
    assert doc.motivo == "tempo_esgotado (passou de 160 s)"


def test_stdout_com_aviso_antes_do_json_nao_e_aceito(monkeypatch, tmp_path):
    valido = DocumentoLido(tipo_real="pdf", status="nao_lido", motivo="x").para_json()
    monkeypatch.setattr(
        processo.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, ("aviso\n" + valido).encode(), b""),
    )
    doc = ler_isolado(tmp_path / "x.pdf", ConfigLeituraPdf())
    assert doc.motivo == "processo de leitura devolveu resposta inválida"


def test_extrair_isolado_respeita_max_paginas_e_marca_o_resto(tmp_path):
    arq = _gravar(tmp_path, "texto3.pdf", sint.pdf_texto(3))
    r = extrair_texto_isolado(arq, max_paginas=1)
    assert r.status == "parcial"
    assert r.paginas == 3
    assert "--- Página 1 (texto nativo) ---" in r.texto
    assert "--- Página 2" not in r.texto


def test_extrair_isolado_corta_em_max_caracteres_com_marca(tmp_path):
    arq = _gravar(tmp_path, "texto1.pdf", sint.pdf_texto(1))
    r = extrair_texto_isolado(arq, max_caracteres=40)
    assert r.status == "ok"
    assert r.texto.endswith("\n[... texto cortado ...]")
    assert len(r.texto) == 40 + len("\n[... texto cortado ...]")


def test_pdf_so_de_pagina_em_branco_nao_e_ok(tmp_path):
    arq = _gravar(tmp_path, "branco.pdf", sint.pdf_pagina_em_branco())
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("sem_texto")
    assert doc.paginas == []


@pytest.mark.xfail(
    strict=True,
    reason="A deduplicação casa o valor por SUBSTRING. Um campo cujo valor é parte "
           "de outro token do texto perde a linha do bloco (o esperado é 'aparece no texto').",
)
def test_dedup_nao_some_com_valor_que_e_parte_de_outro_token():
    from app.leitura.pdf import _bloco_sem_repeticao

    bloco = "[Campos do formulário]\nNumero: 1234567"
    assert _bloco_sem_repeticao(bloco, "Protocolo 12345678 registrado") == bloco


@pytest.mark.anyio
async def test_carga_ponta_a_ponta_com_ocr_ligado(settings, mock_app):
    from tests.test_carga import anexos_por_id, rodar_carga

    ligado = settings.model_copy(update={"ocr_ativo": True})
    job = await rodar_carga(ligado, mock_app)
    assert job.status == "concluido"
    anexo = anexos_por_id()[400000000021]
    assert anexo.texto_status in ("ok", "parcial"), anexo.texto_status
    assert "--- Página 1 (OCR, confiança" in (anexo.texto_extraido or "")
    assert "--- Página" not in (job.log or "") and "OCR, confiança" not in (job.log or "")


def test_filho_silencia_aviso_do_mupdf_que_de_fato_dispara(tmp_path):
    doc_pdf = pymupdf.open()
    for i in range(3):
        doc_pdf.new_page().insert_text((50, 50), f"Texto ficticio {i}")
    completo = doc_pdf.tobytes()
    doc_pdf.close()
    arq = _gravar(tmp_path, "truncado.pdf", completo[: len(completo) // 2])

    sem_silencio = subprocess.run(
        [sys.executable, "-c", f"import pymupdf; d=pymupdf.open(r'{arq}'); [d[i].get_text() for i in range(d.page_count)]"],
        capture_output=True, cwd=BACKEND, timeout=120,
    )
    assert b"MuPDF" in sem_silencio.stdout, "o controle deveria mostrar o aviso do MuPDF no stdout"

    r = _roda_filho(processo.config_para_json(ConfigLeituraPdf()).encode("utf-8"), arq)
    assert r.returncode == 0, r.stderr[-300:]
    assert b"MuPDF" not in r.stdout and b"warning" not in r.stderr.lower()
    doc = DocumentoLido.de_json(r.stdout)
    assert doc.status in ("ok", "parcial", "nao_lido")
