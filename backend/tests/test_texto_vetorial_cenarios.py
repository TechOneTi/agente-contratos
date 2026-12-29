from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select

from app.db import init_db, sessao
from app.jobs.leitura_anexo import ler_anexo
from app.leitura import pdf as modulo_pdf
from app.leitura.local import LEITORES_LOCAIS
from app.leitura.modelo import resumo_leitura
from app.leitura.ocr import ConfigOCR, ErroOCR, OCRIndisponivel, ResultadoOCR
from app.leitura.pdf import (
    ALERTA_OCR_NAO_FEITO,
    CODIGO_ERRO_OCR,
    CODIGO_OCR_INDISPONIVEL,
    CODIGO_TEMPO_ESGOTADO,
    ConfigLeituraPdf,
    ler_pdf,
    montar_documento,
)
from app.leitura.modelo import PaginaLida
from app.leitura.pdf_qualidade import (
    ALERTA_PAGINA_VAZIA,
    MIN_DESENHOS_VETORIAIS,
    MOTIVO_DESENHO_VETORIAL,
    analisar_pagina,
)
from app.models import Anexo, Contrato, PaginaAnexo
from tests import pdfs_sinteticos as sint

TEXTO_VETORIAL = (
    "CLAUSULA SEGUNDA - VIGENCIA. Texto ficticio convertido em contorno para o teste."
)
TEXTO_NATIVO = "CLAUSULA PRIMEIRA - OBJETO. Texto ficticio com caracteres nativos suficientes para uma pagina inteira."


def _ocr_falso(texto: str, palavras: int):
    def falso(png, config):
        return ResultadoOCR(texto=texto, confianca_media=90.0, palavras=palavras,
                            palavras_baixa_confianca=0, estrategia="falso")

    return falso


def _com_ocr() -> ConfigLeituraPdf:
    return ConfigLeituraPdf(ocr=ConfigOCR(ativo=True))


def _pdf_com_linhas_e_texto(n_chars: int, n_linhas: int) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_text((50, 100), "A" * n_chars, fontsize=6, fontname="helv")
    for i in range(n_linhas):
        y = 200 + i * 5
        pagina.draw_line((50, y), (500, y))
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _decisao(dados: bytes):
    with pymupdf.open(stream=dados, filetype="pdf") as doc:
        return analisar_pagina(doc, doc[0])


class _PaginaContada:
    def __init__(self, pagina: pymupdf.Page):
        self._pagina = pagina
        self.chamadas_cdrawings = 0

    def get_cdrawings(self, *args, **kwargs):
        self.chamadas_cdrawings += 1
        return self._pagina.get_cdrawings(*args, **kwargs)

    def __getattr__(self, nome):
        return getattr(self._pagina, nome)


@pytest.mark.parametrize(("n_chars", "decisao_esperada"), [(99, "ocr"), (100, "nativo")])
def test_fronteira_do_portao_de_caracteres_com_desenhos(n_chars, decisao_esperada):
    dec = _decisao(_pdf_com_linhas_e_texto(n_chars, n_linhas=60))
    assert dec.caracteres == n_chars
    assert dec.decisao == decisao_esperada
    if decisao_esperada == "nativo":
        assert dec.desenhos_vetoriais == 0, "o portão fechado não conta desenhos"
        assert MOTIVO_DESENHO_VETORIAL not in dec.motivos
    else:
        assert MOTIVO_DESENHO_VETORIAL in dec.motivos


def test_portao_de_desenhos_nao_chama_get_cdrawings_com_texto_normal(tmp_path):
    with pymupdf.open(stream=_pdf_com_linhas_e_texto(150, n_linhas=200), filetype="pdf") as doc:
        envelope = _PaginaContada(doc[0])
        analisar_pagina(doc, envelope)
    assert envelope.chamadas_cdrawings == 0


def test_portao_de_desenhos_chama_get_cdrawings_uma_vez_com_pouco_texto():
    with pymupdf.open(stream=_pdf_com_linhas_e_texto(40, n_linhas=60), filetype="pdf") as doc:
        envelope = _PaginaContada(doc[0])
        dec = analisar_pagina(doc, envelope)
    assert envelope.chamadas_cdrawings == 1
    assert dec.decisao == "ocr"


def test_pagina_vazia_com_muitos_desenhos_vai_para_ocr_e_nao_e_vazia():
    dec = _decisao(_pdf_com_linhas_e_texto(0, n_linhas=MIN_DESENHOS_VETORIAIS + 10))
    assert dec.decisao == "ocr"
    assert ALERTA_PAGINA_VAZIA not in dec.alertas


def _pdf_misto_vetorial_e_texto() -> bytes:
    doc = pymupdf.open(stream=sint.pdf_texto_vetorial(TEXTO_VETORIAL), filetype="pdf")
    pagina = doc.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), TEXTO_NATIVO * 2, fontsize=10, fontname="helv")
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def test_pdf_misto_vetorial_e_texto_com_ocr_sai_ok_e_origem_misto(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso("VIGENCIA " + TEXTO_NATIVO, palavras=20))
    arq = _gravar(tmp_path, "misto.pdf", _pdf_misto_vetorial_e_texto())
    doc = ler_pdf(arq, _com_ocr())
    assert [p.origem for p in doc.paginas] == ["ocr", "nativo"]
    assert doc.status == "ok", doc.motivo
    assert resumo_leitura(doc).leitura_origem == "misto"


def test_pdf_misto_vetorial_e_texto_sem_ocr_nao_e_ok(tmp_path):
    arq = _gravar(tmp_path, "misto_sem_ocr.pdf", _pdf_misto_vetorial_e_texto())
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "parcial", doc.status
    assert [p.origem for p in doc.paginas] == ["nativo"]
    assert doc.metadados["paginas_nao_lidas"][0]["codigo"] == "ocr_desligado"


def test_pdf_vetorial_com_ocr_sem_palavras_e_nao_lido(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso("", palavras=0))
    arq = _gravar(tmp_path, "vetorial_sem_palavra.pdf", sint.pdf_texto_vetorial(TEXTO_VETORIAL))
    doc = ler_pdf(arq, _com_ocr())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("sem_texto")
    assert doc.paginas == []


def test_pdf_com_pagina_vazia_e_formulario_continua_ok(tmp_path):
    formulario = pymupdf.open(stream=sint.pdf_formulario(com_texto=False), filetype="pdf")
    formulario.new_page(0)
    arq = _gravar(tmp_path, "branco_e_formulario.pdf", formulario.tobytes())
    formulario.close()
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "ok", doc.motivo
    origens = [p.origem for p in doc.paginas]
    assert "formulario" in origens or "nativo" in origens
    assert any("[Campos do formulário]" in p.texto for p in doc.paginas)


def test_montar_documento_so_formulario_e_ok():
    pagina = PaginaLida(numero=1, origem="formulario", texto="[Campos do formulário]\nEnvelope: FICTICIO-1")
    doc = montar_documento("pdf", [pagina], [], 1, False, 10)
    assert doc.status == "ok"


@pytest.fixture
def banco(tmp_path):
    init_db(tmp_path / "vetorial_teste.db")
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="FIC-1", has_attachments=True))
    return tmp_path


def _anexo_no_banco(tmp_path: Path, nome: str, dados: bytes, doc_id: int = 1) -> None:
    arq = _gravar(tmp_path, nome, dados)
    with sessao() as s:
        s.add(Anexo(attached_document_id=doc_id, agreement_header_id=1, file_name=nome, datatype_code="FILE",
                    download_status="baixado", file_length=len(dados), local_path=str(arq)))


def _leitor(tipo: str):
    def ler(caminho, nome, content_type, config):
        return LEITORES_LOCAIS[tipo](Path(caminho), config)

    return ler


def _linha(doc_id: int) -> Anexo:
    with sessao() as s:
        return s.get(Anexo, doc_id)


def _paginas(doc_id: int) -> list[PaginaAnexo]:
    with sessao() as s:
        return list(s.scalars(select(PaginaAnexo).where(PaginaAnexo.attached_document_id == doc_id)))


def test_ler_anexo_pdf_vetorial_sem_palavra_grava_sem_excecao(banco, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso("", palavras=0))
    _anexo_no_banco(banco, "vetorial.pdf", sint.pdf_texto_vetorial(TEXTO_VETORIAL))
    ler_anexo(1, _com_ocr(), gravar=True, ler=_leitor("pdf"))
    linha = _linha(1)
    assert linha.texto_status != "ok"
    assert (linha.leitura_motivo or "").startswith("sem_texto")
    assert linha.leitura_versao == 2
    assert _paginas(1) == []


def test_ler_anexo_imagem_sem_palavra_grava_sem_excecao(banco, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso("", palavras=0))
    _anexo_no_banco(banco, "pagina.png", sint.png_texto())
    ler_anexo(1, _com_ocr(), gravar=True, ler=_leitor("png"))
    linha = _linha(1)
    assert linha.texto_status != "ok"
    assert (linha.leitura_motivo or "").startswith("sem_texto")
    assert _paginas(1) == []


def test_ler_anexo_pdf_so_pagina_vazia_grava_sem_excecao(banco):
    _anexo_no_banco(banco, "branco.pdf", sint.pdf_pagina_em_branco())
    ler_anexo(1, ConfigLeituraPdf(), gravar=True, ler=_leitor("pdf"))
    linha = _linha(1)
    assert linha.texto_status != "ok"
    assert (linha.leitura_motivo or "").startswith("sem_texto")
    assert _paginas(1) == []


def test_probe_texto_nativo_curto_com_grade_nao_se_perde_sem_ocr(tmp_path):
    arq = _gravar(tmp_path, "titulo_com_grade.pdf", _pdf_com_linhas_e_texto(40, n_linhas=80))
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status in ("ok", "parcial")
    assert any("A" * 40 in p.texto for p in doc.paginas)


def test_probe_motivo_cita_pagina_nao_lida_quando_ha_branco(tmp_path):
    doc_src = pymupdf.open(stream=sint.pdf_texto_vetorial(TEXTO_VETORIAL), filetype="pdf")
    doc_src.new_page()
    arq = _gravar(tmp_path, "vetorial_e_branco.pdf", doc_src.tobytes())
    doc_src.close()
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert "não lidas" in doc.motivo or "ocr_desligado" in doc.motivo


TEXTO_CURTO_R2 = "CLAUSULA PRIMEIRA - VIGENCIA DO CONTRATO"
FIXTURE_TYPE3 = Path(__file__).parent / "fixtures" / "leitura" / "type3_sem_tounicode.pdf"


def _ocr_que_levanta(erro: BaseException):
    def falso(png, config):
        raise erro

    return falso


def _pagina_curta_com_grade_real() -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 80), TEXTO_CURTO_R2, fontsize=10, fontname="helv")
    for i in range(80):
        pagina.draw_line((50, 100 + i * 5), (500, 100 + i * 5))
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


@pytest.mark.parametrize(
    ("erro_do_ocr", "codigo_esperado"),
    [
        pytest.param(OCRIndisponivel("tesseract ausente"), CODIGO_OCR_INDISPONIVEL, id="indisponivel"),
        pytest.param(ErroOCR("falha de passada"), CODIGO_ERRO_OCR, id="erro_ocr"),
        pytest.param(RuntimeError("falha inesperada"), CODIGO_ERRO_OCR, id="excecao_generica"),
    ],
)
def test_todo_codigo_de_ocr_falho_guarda_nativo(tmp_path, monkeypatch, erro_do_ocr, codigo_esperado):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_que_levanta(erro_do_ocr))
    arq = _gravar(tmp_path, "r2_falha_ocr.pdf", _pagina_curta_com_grade_real())
    doc = ler_pdf(arq, _com_ocr())
    assert doc.status == "parcial", doc.status
    assert doc.paginas[0].origem == "nativo"
    assert TEXTO_CURTO_R2 in doc.paginas[0].texto
    assert ALERTA_OCR_NAO_FEITO in doc.paginas[0].alertas
    assert [item["codigo"] for item in doc.metadados["paginas_nao_lidas"]] == [codigo_esperado]


def test_tempo_esgotado_guarda_nativo(tmp_path):
    arq = _gravar(tmp_path, "r2_tempo.pdf", _pagina_curta_com_grade_real())
    config = ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), prazo_segundos=1.0)
    doc = ler_pdf(arq, config, relogio=lambda: 0.0)
    assert doc.status == "parcial", doc.status
    assert doc.paginas[0].origem == "nativo" and ALERTA_OCR_NAO_FEITO in doc.paginas[0].alertas
    assert [item["codigo"] for item in doc.metadados["paginas_nao_lidas"]] == [CODIGO_TEMPO_ESGOTADO]


def test_type3_com_ocr_indisponivel_nao_guarda_lixo(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_que_levanta(OCRIndisponivel("tesseract ausente")))
    doc = ler_pdf(FIXTURE_TYPE3, _com_ocr())
    assert doc.status == "nao_lido", doc.status
    assert doc.paginas == []
    assert "ocr_indisponivel" in doc.motivo


def test_type3_em_pdf_misto_nao_vaza_e_pagina_normal_fica(tmp_path):
    doc_origem = pymupdf.open(FIXTURE_TYPE3)
    total_fixture = doc_origem.page_count
    pagina = doc_origem.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), TEXTO_NATIVO * 2, fontsize=10, fontname="helv")
    arq = _gravar(tmp_path, "r2_type3_misto.pdf", doc_origem.tobytes())
    doc_origem.close()
    doc = ler_pdf(arq, ConfigLeituraPdf())
    numeros_lidos = [p.numero for p in doc.paginas]
    assert numeros_lidos == [total_fixture + 1], numeros_lidos
    assert doc.status == "parcial", doc.status
    assert all(p.origem == "nativo" and ALERTA_OCR_NAO_FEITO not in p.alertas for p in doc.paginas)
    assert [item["numero"] for item in doc.metadados["paginas_nao_lidas"]] == list(range(1, total_fixture + 1))


@pytest.fixture
def banco_r2(tmp_path):
    init_db(tmp_path / "vetorial_teste_r2.db")
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="FIC-2", has_attachments=True))
    return tmp_path


def test_pdf_so_em_branco_grava_status_erro(banco_r2):
    _anexo_no_banco(banco_r2, "r2_branco.pdf", sint.pdf_pagina_em_branco())
    ler_anexo(1, ConfigLeituraPdf(), gravar=True, ler=_leitor("pdf"))
    linha = _linha(1)
    assert linha.texto_status == "erro", linha.texto_status
    assert (linha.leitura_motivo or "").startswith("sem_texto")


def test_ocr_que_nao_acha_palavra_grava_status_erro(banco_r2, monkeypatch):
    monkeypatch.setattr(modulo_pdf, "ocr_imagem", _ocr_falso("", palavras=0))
    _anexo_no_banco(banco_r2, "r2_vetorial_vazio.pdf", sint.pdf_texto_vetorial(TEXTO_VETORIAL))
    ler_anexo(1, _com_ocr(), gravar=True, ler=_leitor("pdf"))
    linha = _linha(1)
    assert linha.texto_status == "erro", linha.texto_status
    assert (linha.leitura_motivo or "").startswith("sem_texto")


def test_misto_branco_e_vetorial_sem_ocr_grava_vazio_precisa_ocr(banco_r2):
    pagina_em_branco = pymupdf.open(stream=sint.pdf_texto_vetorial(TEXTO_VETORIAL), filetype="pdf")
    pagina_em_branco.new_page()
    dados = pagina_em_branco.tobytes()
    pagina_em_branco.close()
    _anexo_no_banco(banco_r2, "r2_misto.pdf", dados)
    ler_anexo(1, ConfigLeituraPdf(), gravar=True, ler=_leitor("pdf"))
    linha = _linha(1)
    assert linha.texto_status == "vazio_precisa_ocr", linha.texto_status


def test_titulo_vetorial_curto_nao_vira_pagina_vazia_em_documento_ok(tmp_path):
    doc_origem = pymupdf.open()
    pagina = doc_origem.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), sint.TEXTO_CONTRATO, fontsize=10, fontname="helv")
    titulo = pymupdf.open(stream=sint.pdf_texto_vetorial("CONTRATO 123/2024"), filetype="pdf")
    doc_origem.insert_pdf(titulo)
    titulo.close()
    arq = _gravar(tmp_path, "r2_titulo_curto.pdf", doc_origem.tobytes())
    doc_origem.close()
    doc = ler_pdf(arq, ConfigLeituraPdf())
    assert doc.status != "ok", doc.status


def test_ocr_sem_palavra_em_uma_pagina_mantem_alerta_e_doc_parcial(tmp_path, monkeypatch):
    chamadas = {"n": 0}

    def ocr_alternado(png, config):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            return ResultadoOCR(texto="", confianca_media=0.0, palavras=0, palavras_baixa_confianca=0, estrategia="f")
        return ResultadoOCR(texto=TEXTO_VETORIAL, confianca_media=90.0, palavras=20,
                            palavras_baixa_confianca=0, estrategia="f")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_alternado)
    doc_origem = pymupdf.open(stream=sint.pdf_texto_vetorial(TEXTO_VETORIAL), filetype="pdf")
    segunda = pymupdf.open(stream=sint.pdf_texto_vetorial(TEXTO_VETORIAL), filetype="pdf")
    doc_origem.insert_pdf(segunda)
    segunda.close()
    arq = _gravar(tmp_path, "r2_duas_vetoriais.pdf", doc_origem.tobytes())
    doc_origem.close()
    doc = ler_pdf(arq, _com_ocr())
    assert doc.status == "parcial", doc.status
    assert [p.numero for p in doc.paginas] == [1, 2]
    assert "ocr_sem_texto" in doc.paginas[0].alertas and doc.paginas[0].texto.strip() == ""
    assert "VIGENCIA" in doc.paginas[1].texto


FRASE_RESERVA_R3 = "1 páginas com OCR sem palavra (ficou o texto nativo)"


def test_pagina_de_reserva_sem_palavra_deixa_documento_parcial(tmp_path, monkeypatch):
    def ocr_vazio_real(png, config):
        return ResultadoOCR(texto="", confianca_media=0.0, palavras=0, palavras_baixa_confianca=0, estrategia="falso")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", ocr_vazio_real)
    arq = _gravar(tmp_path, "r3_reserva_sem_palavra.pdf", _pagina_curta_com_grade_real())
    doc = ler_pdf(arq, _com_ocr())
    assert doc.status == "parcial", doc.status
    assert len(doc.paginas) == 1 and doc.paginas[0].origem == "nativo"
    assert "ocr_sem_texto" in doc.paginas[0].alertas and ALERTA_OCR_NAO_FEITO not in doc.paginas[0].alertas
    assert TEXTO_CURTO_R2 in doc.paginas[0].texto
    assert FRASE_RESERVA_R3 in doc.motivo, doc.motivo


def test_montar_documento_pagina_de_reserva_nunca_e_ok():
    reserva = PaginaLida(numero=1, origem="nativo", texto=TEXTO_CURTO_R2, alertas=["ocr_sem_texto"])
    doc = montar_documento("pdf", [reserva], [], 1, False, 10)
    assert doc.status == "parcial", doc.status
    assert FRASE_RESERVA_R3 in doc.motivo, doc.motivo


def test_pagina_de_ocr_sem_palavra_nao_entra_na_frase():
    vazia_do_ocr = PaginaLida(numero=1, origem="ocr", texto="", confianca_ocr=95.0, alertas=["ocr_sem_texto"])
    com_texto = PaginaLida(numero=2, origem="ocr", texto="CLAUSULA SEGUNDA - VIGENCIA", confianca_ocr=95.0, alertas=[])
    doc = montar_documento("pdf", [vazia_do_ocr, com_texto], [], 2, False, 10)
    assert "ficou o texto nativo" not in (doc.motivo or "")


def _pdf_circulos(n: int) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    for i in range(n):
        pagina.draw_circle((60 + i * 40, 120), 15)
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def test_fronteira_das_curvas_7_fica_vazia_8_vai_para_ocr():
    from app.leitura.pdf_qualidade import MIN_DESENHOS_COM_CURVA

    assert MIN_DESENHOS_COM_CURVA == 8
    dec7 = _decisao(_pdf_circulos(MIN_DESENHOS_COM_CURVA - 1))
    assert dec7.decisao == "nativo", dec7.motivos
    assert dec7.desenhos_com_curva == MIN_DESENHOS_COM_CURVA - 1
    assert ALERTA_PAGINA_VAZIA in dec7.alertas
    dec8 = _decisao(_pdf_circulos(MIN_DESENHOS_COM_CURVA))
    assert dec8.decisao == "ocr", dec8.motivos
    assert dec8.desenhos_com_curva == MIN_DESENHOS_COM_CURVA
    assert ALERTA_PAGINA_VAZIA not in dec8.alertas


def test_erro_de_memoria_em_get_cdrawings_sobe_e_nao_e_engolido():
    class _PaginaSemMemoria:
        def __init__(self, pagina):
            self._pagina = pagina

        def get_cdrawings(self, *args, **kwargs):
            raise MemoryError()

        def __getattr__(self, nome):
            return getattr(self._pagina, nome)

    with pymupdf.open(stream=_pdf_com_linhas_e_texto(40, n_linhas=80), filetype="pdf") as doc:
        with pytest.raises(MemoryError):
            analisar_pagina(doc, _PaginaSemMemoria(doc[0]))
