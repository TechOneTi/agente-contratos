from __future__ import annotations

import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.jobs.carga import registrar_resultado_extracao
from app.leitura import pdf as modulo_pdf
from app.leitura import processo
from app.leitura.modelo import ALERTA_BAIXA_CONFIANCA, DocumentoLido, PaginaLida, texto_com_marcadores
from app.leitura.ocr import ConfigOCR, ErroOCR, OCRIndisponivel, ResultadoOCR
from app.leitura.pdf import ConfigLeituraPdf, config_leitura_pdf, ler_pdf
from app.leitura.processo import ler_isolado
from app.pdf_text import ResultadoTexto, extrair_texto_isolado, resultado_de_documento
from tests import pdfs_sinteticos as sint

BACKEND = Path(__file__).resolve().parent.parent
FIXTURE_TYPE3 = Path(__file__).parent / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def com_ocr(**kwargs) -> ConfigLeituraPdf:
    return ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), **kwargs)


def resultado_falso(texto: str = "TEXTO LIDO", confianca: float = 90.0, palavras: int = 3) -> ResultadoOCR:
    return ResultadoOCR(
        texto=texto, confianca_media=confianca, palavras=palavras, palavras_baixa_confianca=0, estrategia="falso"
    )


def ocr_falso(texto: str = "TEXTO LIDO", confianca: float = 90.0, palavras: int = 3):
    def falso(png, config):
        return resultado_falso(texto, confianca, palavras)

    return falso


def normalizar(texto: str) -> str:
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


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


def test_escaneado_vira_ocr(tmp_path):
    arq = _gravar(tmp_path, "escaneado.pdf", sint.pdf_escaneado(2))
    doc = ler_pdf(arq, com_ocr())
    assert doc.status == "ok", doc.motivo
    assert [p.origem for p in doc.paginas] == ["ocr", "ocr"]
    assert all(p.confianca_ocr is not None and p.confianca_ocr > 0 for p in doc.paginas)
    texto = normalizar(" ".join(p.texto for p in doc.paginas))
    assert "REAJUSTE" in texto and "CONFIDENCIALIDADE" in texto


def test_texto_normal_nao_chama_ocr(tmp_path, monkeypatch):
    chamadas = []

    def contador(png, config):
        chamadas.append(png)
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", contador)
    arq = _gravar(tmp_path, "texto.pdf", sint.pdf_texto(3))
    doc = ler_pdf(arq, com_ocr())
    assert chamadas == []
    assert [p.origem for p in doc.paginas] == ["nativo", "nativo", "nativo"]
    assert doc.status == "ok" and doc.motivo is None


def test_misto_tem_nativo_e_ocr(tmp_path):
    arq = _gravar(tmp_path, "misto.pdf", sint.pdf_misto())
    doc = ler_pdf(arq, com_ocr())
    assert [p.origem for p in doc.paginas] == ["nativo", "ocr"]
    assert doc.status == "ok", doc.motivo


def test_senha_so_de_dono_e_lido(tmp_path):
    arq = _gravar(tmp_path, "dono.pdf", sint.pdf_senha_dono())
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "ok", doc.motivo
    assert [p.origem for p in doc.paginas] == ["nativo"]
    assert "REAJUSTE" in normalizar(doc.paginas[0].texto)


def test_senha_de_usuario_nao_lido(tmp_path):
    arq = _gravar(tmp_path, "usuario.pdf", sint.pdf_senha_usuario())
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "protegido_por_senha"
    assert doc.paginas == []
    compat = resultado_de_documento(doc)
    assert compat.status == "erro" and compat.erro == "PDF protegido por senha."


def test_corrompido_nao_lido(tmp_path):
    arq = _gravar(tmp_path, "corrompido.pdf", b"isto nao e um pdf, so bytes sem estrutura")
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("erro_ao_abrir")
    assert doc.paginas == []


def test_limite_de_paginas_ocr_vira_parcial(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso())
    arq = _gravar(tmp_path, "escaneado3.pdf", sint.pdf_escaneado(3))
    doc = ler_pdf(arq, com_ocr(max_paginas_ocr=1))
    assert doc.status == "parcial"
    assert [p.numero for p in doc.paginas] == [1]
    assert "limite_ocr: 2" in doc.motivo
    assert doc.metadados["limite_paginas_atingido"] is False


def test_ocr_desligado_mantem_status_antigos(tmp_path):
    escaneado = _gravar(tmp_path, "escaneado.pdf", sint.pdf_escaneado(1))
    doc = ler_pdf(escaneado, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "ocr_desligado"
    assert resultado_de_documento(doc).status == "vazio_precisa_ocr"
    assert extrair_texto_isolado(escaneado).status == "vazio_precisa_ocr"

    type3 = ler_pdf(FIXTURE_TYPE3, ConfigLeituraPdf())
    assert resultado_de_documento(type3).status == "ilegivel_precisa_ocr"
    assert extrair_texto_isolado(FIXTURE_TYPE3).status == "ilegivel_precisa_ocr"


def test_baixa_confianca_vira_parcial(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso(confianca=40.0))
    arq = _gravar(tmp_path, "escaneado1.pdf", sint.pdf_escaneado(1))
    doc = ler_pdf(arq, com_ocr())
    assert doc.status == "parcial"
    assert doc.paginas[0].origem == "ocr"
    assert ALERTA_BAIXA_CONFIANCA in doc.paginas[0].alertas
    assert "páginas com baixa confiança" in doc.motivo


def test_ocr_indisponivel_nao_repete(tmp_path, monkeypatch):
    chamadas = []

    def indisponivel(png, config):
        chamadas.append(1)
        raise OCRIndisponivel("Tesseract ausente (teste)")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", indisponivel)
    arq = _gravar(tmp_path, "escaneado3.pdf", sint.pdf_escaneado(3))
    doc = ler_pdf(arq, com_ocr())
    assert len(chamadas) == 1
    assert doc.status == "nao_lido"
    assert [item["codigo"] for item in doc.metadados["paginas_nao_lidas"]] == ["ocr_indisponivel"] * 3
    assert "ocr_indisponivel: 3" in doc.motivo


def test_erro_ocr_numa_pagina_nao_derruba_as_outras(tmp_path, monkeypatch):
    def um_falha(png, config):
        if not getattr(um_falha, "falhou", False):
            um_falha.falhou = True
            raise ErroOCR("OCR falhou (teste)")
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", um_falha)
    arq = _gravar(tmp_path, "escaneado2.pdf", sint.pdf_escaneado(2))
    doc = ler_pdf(arq, com_ocr())
    assert doc.status == "parcial"
    assert [p.numero for p in doc.paginas] == [2]
    assert "erro_ocr: 1" in doc.motivo


def test_ocr_sem_palavras_marca_alerta(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_falso(texto="", confianca=0.0, palavras=0))
    arq = _gravar(tmp_path, "escaneado1.pdf", sint.pdf_escaneado(1))
    doc = ler_pdf(arq, com_ocr())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("sem_texto") and doc.paginas == []


def test_excecao_por_pagina_vira_parcial(tmp_path, monkeypatch):
    original = modulo_pdf.analisar_pagina

    def falso(doc, pagina):
        if pagina.number == 1:
            raise RuntimeError("TRECHO-SECRETO-FICTICIO")
        return original(doc, pagina)

    monkeypatch.setattr(modulo_pdf, "analisar_pagina", falso)
    arq = _gravar(tmp_path, "texto3.pdf", sint.pdf_texto(3))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert [p.numero for p in doc.paginas] == [1, 3]
    assert doc.status == "parcial"
    assert doc.motivo == "1 de 3 páginas não lidas (erro_na_pagina: 1)"
    assert "TRECHO" not in doc.motivo and "RuntimeError" not in doc.motivo
    assert doc.metadados["paginas_nao_lidas"] == [{"numero": 2, "codigo": "erro_na_pagina", "motivos_decisao": []}]


def test_prazo_esgotado(tmp_path, monkeypatch):
    relogio = Relogio()

    def ocr_que_gasta_tempo(png, config):
        relogio.t += 200.0
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_que_gasta_tempo)
    arq = _gravar(tmp_path, "escaneado3.pdf", sint.pdf_escaneado(3))
    config = ConfigLeituraPdf(ocr=ConfigOCR(ativo=True, timeout_pagina=90.0), prazo_segundos=300.0)
    doc = ler_pdf(arq, config, relogio=relogio)
    assert [p.numero for p in doc.paginas] == [1]
    assert doc.status == "parcial"
    assert [item["codigo"] for item in doc.metadados["paginas_nao_lidas"]] == ["tempo_esgotado", "tempo_esgotado"]
    assert "tempo_esgotado: 2" in doc.motivo


def test_dpi_reduzido_em_pagina_enorme(tmp_path, monkeypatch):
    pixels_entregues = []

    def captura(png, config):
        pixels_entregues.append(png)
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", captura)
    doc_pdf = pymupdf.open()
    pagina = doc_pdf.new_page(width=5000, height=5000)
    pagina.insert_image(pagina.rect, stream=sint._png_cor((200, 200, 200)), keep_proportion=False)
    arq = tmp_path / "enorme.pdf"
    doc_pdf.save(str(arq))
    doc_pdf.close()

    doc = ler_pdf(arq, com_ocr())
    assert doc.status == "ok", doc.motivo
    assert "dpi_reduzido" in doc.paginas[0].alertas
    assert len(pixels_entregues) == 1
    imagem = pymupdf.Pixmap(pixels_entregues[0])
    assert imagem.width * imagem.height <= modulo_pdf.MAX_PIXELS_GIRAR


def test_limite_de_paginas_documento(tmp_path):
    arq = _gravar(tmp_path, "texto3.pdf", sint.pdf_texto(3))
    doc = ler_pdf(arq, ConfigLeituraPdf(max_paginas=2))
    assert [p.numero for p in doc.paginas] == [1, 2]
    assert doc.status == "parcial"
    assert doc.motivo == "páginas além do limite de 2 não avaliadas"
    assert doc.metadados["limite_paginas_atingido"] is True
    assert doc.metadados["paginas_total"] == 3


def _pdf_formulario_com_valores_no_texto(valores_no_texto: bool) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    texto = sint.TEXTO_CONTRATO + (f" Envelope {sint.CAMPO_ENVELOPE[1]}." if valores_no_texto else "")
    sint._texto(pagina, texto)
    sint.adicionar_campo(pagina, sint.CAMPO_ENVELOPE[0], pymupdf.PDF_WIDGET_TYPE_TEXT,
                         sint.CAMPO_ENVELOPE[1], (50, 90, 300, 110))
    sint.adicionar_campo(pagina, sint.CAMPO_TESTEMUNHA[0], pymupdf.PDF_WIDGET_TYPE_TEXT,
                         "Testemunha Ficticia B", (50, 120, 300, 140))
    sint.adicionar_campo(pagina, sint.CAMPO_ACEITE, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "Yes", (50, 150, 62, 162))
    sint._sem_aparencia_desenhada(pagina)
    return sint._pdf_bytes(doc)


def test_deduplicacao_do_formulario(tmp_path):
    arq = _gravar(tmp_path, "formulario.pdf", _pdf_formulario_com_valores_no_texto(valores_no_texto=True))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    pagina = doc.paginas[0]
    assert pagina.origem == "nativo"
    assert f"{sint.CAMPO_ENVELOPE[0]}:" not in pagina.texto
    assert "Testemunha 1: Testemunha Ficticia B" in pagina.texto
    assert "Aceite: marcado" in pagina.texto
    assert "campos_formulario" in pagina.alertas


def test_deduplicacao_sem_linhas_restantes(tmp_path):
    doc_pdf = pymupdf.open()
    pagina = doc_pdf.new_page()
    sint._texto(pagina, sint.TEXTO_CONTRATO + f" Envelope {sint.CAMPO_ENVELOPE[1]}.")
    sint.adicionar_campo(pagina, sint.CAMPO_ENVELOPE[0], pymupdf.PDF_WIDGET_TYPE_TEXT,
                         sint.CAMPO_ENVELOPE[1], (50, 90, 300, 110))
    sint._sem_aparencia_desenhada(pagina)
    arq = _gravar(tmp_path, "so_no_texto.pdf", sint._pdf_bytes(doc_pdf))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    pagina_lida = doc.paginas[0]
    assert pagina_lida.origem == "nativo"
    assert "[Campos do formulário]" not in pagina_lida.texto
    assert "campos_formulario" not in pagina_lida.alertas


def _pdf_campo_com_valor_curto(valor_campo: str, texto_extra: str) -> bytes:
    doc_pdf = pymupdf.open()
    pagina = doc_pdf.new_page()
    sint._texto(pagina, sint.TEXTO_CONTRATO + texto_extra)
    sint.adicionar_campo(pagina, sint.CAMPO_ENVELOPE[0], pymupdf.PDF_WIDGET_TYPE_TEXT, valor_campo,
                         (50, 90, 300, 110))
    sint._sem_aparencia_desenhada(pagina)
    return sint._pdf_bytes(doc_pdf)


def test_deduplicacao_valor_curto_nao_some(tmp_path):
    arq = _gravar(tmp_path, "valor_curto.pdf", _pdf_campo_com_valor_curto("2", " Pagina 2 de 5."))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    pagina = doc.paginas[0]
    assert "2" in pagina.texto
    assert f"{sint.CAMPO_ENVELOPE[0]}: 2" in pagina.texto
    assert "campos_formulario" in pagina.alertas


def test_deduplicacao_valor_longo_no_texto_some(tmp_path):
    arq = _gravar(tmp_path, "valor_longo.pdf",
                  _pdf_campo_com_valor_curto("ENV-0001", " Envelope ENV-0001."))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    pagina = doc.paginas[0]
    assert f"{sint.CAMPO_ENVELOPE[0]}:" not in pagina.texto
    assert "[Campos do formulário]" not in pagina.texto


def test_marcadores(tmp_path):
    doc = DocumentoLido(tipo_real="pdf", status="ok", paginas=[
        PaginaLida(numero=1, origem="nativo", texto="Texto um."),
        PaginaLida(numero=2, origem="ocr", texto="Texto dois.", confianca_ocr=91.4),
        PaginaLida(numero=3, origem="formulario", texto="[Campos do formulário]"),
        PaginaLida(numero=4, origem="nativo", texto="Aba", subdocumento="Aba 1"),
        PaginaLida(numero=5, origem="email", texto="corpo", subdocumento="Mensagem A"),
        PaginaLida(numero=6, origem="office", texto="planilha"),
        PaginaLida(numero=7, origem="texto", texto="txt"),
    ])
    assert texto_com_marcadores(doc) == (
        "--- Página 1 (texto nativo) ---\nTexto um.\n\n"
        "--- Página 2 (OCR, confiança 91%) ---\nTexto dois.\n\n"
        "--- Página 3 (campos do formulário) ---\n[Campos do formulário]\n\n"
        "--- Página 4 (texto nativo — Aba 1) ---\nAba\n\n"
        "--- Página 5 (e-mail — Mensagem A) ---\ncorpo\n\n"
        "--- Página 6 (documento Office) ---\nplanilha\n\n"
        "--- Página 7 (texto) ---\ntxt"
    )


def test_marcadores_regex_ia():
    from app.ai.analisar import _frases

    doc = DocumentoLido(tipo_real="pdf", status="ok", paginas=[
        PaginaLida(numero=1, origem="ocr", texto="Reajuste pelo IPCA.", confianca_ocr=80.0),
        PaginaLida(numero=2, origem="nativo", texto="Vigência de doze meses."),
    ])
    frases = _frases(texto_com_marcadores(doc))
    assert frases and all("---" not in frase for frase in frases)


def nao_lido_com(paginas_nao_lidas: list[dict], motivo: str = "1 de 1 páginas não lidas") -> DocumentoLido:
    return DocumentoLido(tipo_real="pdf", status="nao_lido", motivo=motivo, metadados={
        "paginas_total": 1, "paginas_lidas": 0, "paginas_ocr": 0,
        "paginas_nao_lidas": paginas_nao_lidas, "limite_paginas_atingido": False,
    })


def test_compat_tabela():
    ok = DocumentoLido(tipo_real="pdf", status="ok", paginas=[PaginaLida(numero=1, origem="nativo", texto="abc")],
                       metadados={"paginas_total": 4})
    r = resultado_de_documento(ok)
    assert (r.status, r.erro, r.paginas, r.texto) == ("ok", None, 4, "--- Página 1 (texto nativo) ---\nabc")
    parcial = DocumentoLido(tipo_real="pdf", status="parcial", motivo="x",
                            paginas=[PaginaLida(numero=1, origem="nativo", texto="abc")])
    assert resultado_de_documento(parcial).status == "parcial"
    assert resultado_de_documento(parcial).erro is None

    senha = DocumentoLido(tipo_real="pdf", status="nao_lido", motivo="protegido_por_senha")
    assert resultado_de_documento(senha).status == "erro"
    assert resultado_de_documento(senha).erro == "PDF protegido por senha."
    for motivo in ("erro_ao_abrir (RuntimeError)", "erro_interno (KeyError)", "tempo_esgotado (passou de 5 s)"):
        r = resultado_de_documento(DocumentoLido(tipo_real="pdf", status="nao_lido", motivo=motivo))
        assert (r.status, r.erro) == ("erro", motivo)

    sem = DocumentoLido(tipo_real="pdf", status="nao_lido", motivo="sem_paginas", metadados={"paginas_total": 0})
    r = resultado_de_documento(sem)
    assert (r.status, r.erro, r.paginas) == ("vazio_precisa_ocr", None, 0)

    for motivo_decisao in ("fonte_type3_sem_unicode", "caracteres_invalidos", "camada_invisivel_ilegivel",
                           "texto_ilegivel"):
        doc = nao_lido_com([{"numero": 1, "codigo": "erro_na_pagina", "motivos_decisao": [motivo_decisao]}])
        r = resultado_de_documento(doc)
        assert (r.status, r.erro, r.paginas) == ("ilegivel_precisa_ocr", None, 1)
    doc = nao_lido_com([{"numero": 1, "codigo": "ocr_desligado", "motivos_decisao": ["pagina_escaneada"]}])
    assert resultado_de_documento(doc).status == "vazio_precisa_ocr"

    longo = DocumentoLido(tipo_real="pdf", status="ok", paginas=[PaginaLida(numero=1, origem="nativo", texto="a" * 500)],
                          metadados={"paginas_total": 1})
    cortado = resultado_de_documento(longo, max_caracteres=50)
    completo = texto_com_marcadores(longo)
    assert cortado.texto == completo[:50] + "\n[... texto cortado ...]"


def test_compat_texto_sem_corte_quando_cabe():
    doc = DocumentoLido(tipo_real="pdf", status="ok", paginas=[PaginaLida(numero=1, origem="nativo", texto="curto")],
                        metadados={"paginas_total": 1})
    assert "cortado" not in resultado_de_documento(doc).texto


def test_isolado_timeout_e_resposta_invalida(tmp_path, monkeypatch):
    arq = _gravar(tmp_path, "texto2.pdf", sint.pdf_texto(2))
    doc = ler_isolado(arq, ConfigLeituraPdf(), timeout=0.001)
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("tempo_esgotado")

    def filho_que_imprime_lixo(*args, **kwargs):
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=b"isto nao e JSON", stderr=b"")

    monkeypatch.setattr(processo.subprocess, "run", filho_que_imprime_lixo)
    doc = ler_isolado(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "processo de leitura devolveu resposta inválida"


def test_isolado_ida_e_volta(tmp_path):
    arq = _gravar(tmp_path, "texto2.pdf", sint.pdf_texto(2))
    config = ConfigLeituraPdf()
    isolado = ler_isolado(arq, config)
    assert isolado.status == "ok", isolado.motivo
    assert isolado == ler_pdf(arq, config)


def test_filho_silencia_mupdf_e_captura_excecao(tmp_path, monkeypatch):
    doc_pdf = pymupdf.open()
    pagina = doc_pdf.new_page()
    pagina.insert_text((50, 50), "texto de teste sintetico REAJUSTE", fontname="helv")
    xref = pagina.get_contents()[0]
    doc_pdf.update_stream(xref, doc_pdf.xref_stream(xref), compress=False)
    doc_pdf.xref_set_key(xref, "Filter", "/FiltroInexistenteFicticio")
    arq = tmp_path / "avisa.pdf"
    doc_pdf.save(str(arq))
    doc_pdf.close()

    config_json = processo.config_para_json(ConfigLeituraPdf())
    saida = subprocess.run(
        [sys.executable, "-m", "app.leitura.processo", "pdf", str(arq)],
        input=config_json.encode("utf-8"), capture_output=True, cwd=BACKEND, timeout=120,
        env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(BACKEND), "LANG": "C.UTF-8"},
    )
    assert saida.returncode == 0, saida.stderr[:300]
    assert b"warning" not in saida.stdout.lower() and b"MuPDF" not in saida.stdout
    assert b"warning" not in saida.stderr.lower() and b"error" not in saida.stderr.lower()
    lido = DocumentoLido.de_json(saida.stdout)
    assert lido.status == "ok"

    def leitor_quebrado(caminho, config):
        raise RuntimeError("MENSAGEM-SECRETA-FICTICIA")

    monkeypatch.setitem(processo.LEITORES, "pdf", leitor_quebrado)
    dados = processo.executar_filho("pdf", str(arq), config_json)
    forcado = DocumentoLido.de_json(dados)
    assert forcado.status == "nao_lido"
    assert forcado.motivo == "erro_interno (RuntimeError)"
    assert "MENSAGEM-SECRETA" not in dados


def test_compat_extrair_texto_isolado_timeout_mantem_mensagem(tmp_path):
    arq = _gravar(tmp_path, "texto1.pdf", sint.pdf_texto(1))
    r = extrair_texto_isolado(arq, timeout=0.001)
    assert r.status == "erro" and "interrompida" in r.erro


def test_extrair_texto_isolado_com_config_ocr(tmp_path):
    arq = _gravar(tmp_path, "escaneado1.pdf", sint.pdf_escaneado(1))
    assert extrair_texto_isolado(arq).status == "vazio_precisa_ocr"
    r = extrair_texto_isolado(arq, config=com_ocr())
    assert r.status == "ok", r.erro
    assert "--- Página 1 (OCR, confiança" in r.texto
    assert "REAJUSTE" in normalizar(r.texto)


def test_carga_registra_parcial():
    registros = []
    ok = registrar_resultado_extracao(
        registros.append, "anexo 1 (contrato 2)", ResultadoTexto("texto", 3, "parcial"), "application/pdf"
    )
    assert ok is True
    assert len(registros) == 1 and "leitura parcial" in registros[0]
    assert "3 páginas" in registros[0]


def test_settings_novos():
    s = Settings(_env_file=None)
    assert s.ocr_max_paginas_por_documento == 200
    assert s.leitura_timeout_max_segundos == 1800.0
    for valor in (0, 2001):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, ocr_max_paginas_por_documento=valor)
    for valor in (59.9, 7201):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, leitura_timeout_max_segundos=valor)
    assert Settings(_env_file=None, leitura_timeout_max_segundos=60).leitura_timeout_max_segundos == 60

    config = config_leitura_pdf(Settings(_env_file=None, ocr_max_paginas_por_documento=7,
                                         leitura_timeout_max_segundos=120, ocr_ativo=True))
    assert config.max_paginas_ocr == 7
    assert config.prazo_segundos == 120
    assert config.ocr.ativo is True
    assert config.memoria_mb == s.extracao_memoria_mb
    assert ConfigLeituraPdf().ocr.ativo is False
