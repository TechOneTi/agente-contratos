from __future__ import annotations

import base64
import json
import random
import tempfile
from email.message import EmailMessage
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.leitura import email as modulo_email
from app.leitura import pdf as modulo_pdf
from app.leitura import processo
from app.leitura.email import ler_anexo_padrao, ler_email, nome_seguro
from app.leitura.html_texto import html_para_texto
from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.ocr import ConfigOCR, ResultadoOCR
from app.leitura.pdf import ConfigLeituraPdf, config_leitura_pdf
from app.leitura.processo import config_de_json, config_para_json, ler_isolado
from tests import msg_sinteticos as msg
from tests import pdfs_sinteticos as sint

DATA = "Tue, 01 Dec 2026 10:00:00 +0000"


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
    import unicodedata

    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(sem_acento.upper().split())


def _eml_base(assunto: str = "Assunto fictício", corpo: str = "Corpo fictício.") -> EmailMessage:
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Cc"] = "copia@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = assunto
    email.set_content(corpo)
    return email


def _png_tamanho(largura: int, altura: int, rgb: tuple[int, int, int] = (200, 40, 40)) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, largura, altura), False)
    pix.set_rect(pix.irect, rgb)
    return pix.tobytes("png")


def _pdf_com_texto(texto: str) -> bytes:
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_textbox(pymupdf.Rect(50, 50, 545, 800), texto, fontsize=10, fontname="helv")
    dados = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dados


def _ler(tmp_path: Path, dados: bytes, config: ConfigLeituraPdf | None = None, nome: str = "mensagem.eml", **kw):
    return ler_email(_gravar(tmp_path, nome, dados), config or ConfigLeituraPdf(), **kw)


def _cadeia(total: int) -> EmailMessage:
    atual = None
    for nivel in reversed(range(total)):
        email = _eml_base(assunto=f"Nível {nivel} fictício", corpo=f"Corpo do nível {nivel}.")
        if atual is not None:
            email.add_attachment(atual, filename=f"nivel{nivel + 1}.eml")
        atual = email
    return atual


def test_eml_corpo_texto(tmp_path):
    doc = _ler(tmp_path, bytes(_eml_base()))
    assert doc.tipo_real == "eml"
    assert doc.status == "ok", doc.motivo
    assert len(doc.paginas) == 1
    pagina = doc.paginas[0]
    assert pagina.origem == "email"
    assert pagina.subdocumento is None
    assert pagina.numero == 1
    for trecho in (
        "De: remetente@exemplo.com",
        "Para: destino@exemplo.com",
        "Cc: copia@exemplo.com",
        f"Data: {DATA}",
        "Assunto: Assunto fictício",
        "Corpo fictício.",
    ):
        assert trecho in pagina.texto, trecho
    assert doc.metadados["mensagens"] == 1


def test_eml_cabecalho_rfc2047_decodificado(tmp_path):
    assunto = base64.b64encode("Ação fictícia".encode("utf-8")).decode("ascii")
    bruto = (
        "From: remetente@exemplo.com\r\n"
        "To: destino@exemplo.com\r\n"
        f"Date: {DATA}\r\n"
        f"Subject: =?utf-8?b?{assunto}?=\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        "Corpo fictício.\r\n"
    ).encode("utf-8")
    doc = _ler(tmp_path, bruto)
    assert doc.status == "ok", doc.motivo
    assert "Assunto: Ação fictícia" in doc.paginas[0].texto


def test_eml_historico_citado_mantido(tmp_path):
    corpo = (
        "Resposta fictícia.\n\n"
        "> Linha citada fictícia\n\n"
        "-----Original Message-----\n"
        "De: alguém fictício\n"
    )
    doc = _ler(tmp_path, bytes(_eml_base(corpo=corpo)))
    assert "> Linha citada fictícia" in doc.paginas[0].texto
    assert "-----Original Message-----" in doc.paginas[0].texto


def test_eml_charset_invalido_nao_derruba(tmp_path):
    bruto = (
        "From: remetente@exemplo.com\n"
        "To: destino@exemplo.com\n"
        f"Date: {DATA}\n"
        "Subject: Assunto fictício\n"
        "Content-Type: text/plain; charset=x-inexistente\n"
        "Content-Transfer-Encoding: 8bit\n"
        "\n"
        "Corpo fictício com acento: ção.\n"
    ).encode("utf-8")
    doc = _ler(tmp_path, bruto)
    assert doc.status == "ok", doc.motivo
    assert "Corpo fict" in doc.paginas[0].texto


def test_eml_so_html_convertido(tmp_path):
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = "Assunto fictício"
    email.set_content(
        "<html><head><title>TITULO-ESCONDIDO</title><style>p{color:red}</style></head>"
        "<body><script>var segredo=1;</script><p>Texto visível fictício</p>"
        "<div>Segunda linha fictícia</div></body></html>",
        subtype="html",
    )
    doc = _ler(tmp_path, bytes(email))
    texto = doc.paginas[0].texto
    assert "Texto visível fictício" in texto
    assert "Segunda linha fictícia" in texto
    for proibido in ("TITULO-ESCONDIDO", "var segredo", "color:red", "<p>", "<div"):
        assert proibido not in texto, proibido


def test_eml_plain_e_html_usa_plain(tmp_path):
    email = _eml_base(corpo="Texto puro fictício.")
    email.add_alternative("<html><body><p>Versão HTML fictícia</p></body></html>", subtype="html")
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "ok", doc.motivo
    assert "Texto puro fictício." in doc.paginas[0].texto
    assert "Versão HTML" not in doc.paginas[0].texto
    assert doc.metadados["anexos"] == []


def test_eml_pdf_anexado_subdocumento(tmp_path):
    email = _eml_base()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="proposta.pdf")
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "ok", doc.motivo
    assert [p.numero for p in doc.paginas] == [1, 2]
    pdf = doc.paginas[1]
    assert pdf.origem == "nativo"
    assert pdf.subdocumento == "proposta.pdf"
    assert "REAJUSTE" in normalizar(pdf.texto)
    registro = doc.metadados["anexos"][0]
    assert registro["nome"] == "proposta.pdf"
    assert registro["status"] == "ok"
    assert registro["profundidade"] == 1


def test_eml_png_anexado_passa_por_ocr(tmp_path):
    email = _eml_base()
    email.add_attachment(sint.png_texto(), maintype="image", subtype="png", filename="print.png")
    doc = _ler(tmp_path, bytes(email), com_ocr())
    assert doc.status == "ok", doc.motivo
    pagina = doc.paginas[1]
    assert pagina.origem == "ocr"
    assert pagina.subdocumento == "print.png"
    assert "REAJUSTE" in normalizar(pagina.texto)
    assert pagina.confianca_ocr is not None


def test_eml_logo_pequeno_ignorado(tmp_path, monkeypatch):
    chamadas: list[int] = []

    def contador(png, config):
        chamadas.append(1)
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", contador)
    email = _eml_base()
    email.add_attachment(_png_tamanho(50, 50), maintype="image", subtype="png", filename="logo.png")
    doc = _ler(tmp_path, bytes(email), com_ocr())
    assert doc.status == "ok", doc.motivo
    assert len(doc.paginas) == 1
    assert len(doc.metadados["ignorados"]) == 1
    ignorado = doc.metadados["ignorados"][0]
    assert ignorado["nome"] == "logo.png"
    assert ignorado["motivo"].startswith("imagem_pequena (")
    assert "50x50 px" in ignorado["motivo"]
    assert chamadas == []
    assert doc.metadados["anexos"] == []


def test_eml_imagem_abaixo_do_minimo_de_bytes_ignorada(tmp_path, monkeypatch):
    chamadas: list[int] = []

    def contador(png, config):
        chamadas.append(1)
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", contador)
    png = _png_tamanho(300, 300)
    assert len(png) < 20000
    email = _eml_base()
    email.add_attachment(png, maintype="image", subtype="png", filename="assinatura.png")
    doc = _ler(tmp_path, bytes(email), com_ocr())
    assert doc.status == "ok", doc.motivo
    assert len(doc.metadados["ignorados"]) == 1
    assert doc.metadados["ignorados"][0]["motivo"].startswith("imagem_pequena (")
    assert chamadas == []
    doc = _ler(tmp_path, bytes(email), com_ocr(imagem_min_bytes=0))
    assert doc.status == "ok", doc.motivo
    assert [p.origem for p in doc.paginas] == ["email", "ocr"]
    assert chamadas == [1]


def test_eml_dentro_de_eml_ate_o_limite(tmp_path):
    doc = _ler(tmp_path, bytes(_cadeia(5)), ConfigLeituraPdf(email_max_profundidade=3))
    assert [p.origem for p in doc.paginas] == ["email"] * 4
    assert [p.numero for p in doc.paginas] == [1, 2, 3, 4]
    assert [p.subdocumento for p in doc.paginas] == [
        None,
        "nivel1.eml",
        "nivel1.eml > nivel2.eml",
        "nivel1.eml > nivel2.eml > nivel3.eml",
    ]
    assert doc.metadados["excedentes"] == [
        {"nome": "nivel1.eml > nivel2.eml > nivel3.eml > nivel4.eml", "motivo": "profundidade_maxima (3)"}
    ]
    assert doc.status == "parcial"
    assert "profundidade_maxima: 1" in doc.motivo


def test_eml_profundidade_zero_nao_le_anexada(tmp_path):
    doc = _ler(tmp_path, bytes(_cadeia(2)), ConfigLeituraPdf(email_max_profundidade=0))
    assert len(doc.paginas) == 1
    assert doc.metadados["excedentes"] == [{"nome": "nivel1.eml", "motivo": "profundidade_maxima (0)"}]
    assert doc.status == "parcial"


def test_eml_subdocumento_aninhado(tmp_path):
    interna = _eml_base(assunto="Encaminhada fictícia")
    interna.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="proposta.pdf")
    externa = _eml_base()
    externa.add_attachment(interna, filename="encaminhada.eml")
    doc = _ler(tmp_path, bytes(externa))
    assert doc.status == "ok", doc.motivo
    assert [p.subdocumento for p in doc.paginas] == [None, "encaminhada.eml", "encaminhada.eml > proposta.pdf"]
    assert [p.numero for p in doc.paginas] == [1, 2, 3]


def test_eml_malformado_nao_lido(tmp_path):
    dados = random.Random(20261203).randbytes(3000)
    doc = _ler(tmp_path, dados)
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("email_malformado")
    assert doc.paginas == []


def test_eml_sem_cabecalho_e_sem_corpo_nao_lido(tmp_path):
    doc = _ler(tmp_path, b"\n")
    assert doc.status == "nao_lido"
    assert doc.motivo == "email_malformado (sem cabeçalho)"


def test_eml_cabecalho_minimo_e_lido(tmp_path):
    doc = _ler(tmp_path, b"Subject: Assunto ficticio\n\nCorpo ficticio.\n")
    assert doc.status == "ok", doc.motivo
    assert "Assunto: Assunto ficticio" in doc.paginas[0].texto
    assert "Corpo ficticio." in doc.paginas[0].texto


def test_eml_anexo_parcial_codigo(tmp_path):
    def leitor(caminho, nome, config):
        if nome == "a.pdf":
            return DocumentoLido(
                tipo_real="pdf",
                status="parcial",
                motivo="1 de 2 páginas não lidas (ocr_desligado: 1)",
                paginas=[PaginaLida(numero=1, origem="nativo", texto="Página lida fictícia")],
            )
        return modulo_email.ler_anexo_padrao(caminho, nome, config)

    email = _eml_base()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="a.pdf")
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="b.pdf")
    doc = _ler(tmp_path, bytes(email), leitor_anexo=leitor)
    assert doc.status == "parcial"
    assert doc.metadados["anexos"][0]["status"] == "parcial"
    assert doc.metadados["anexos"][1]["status"] == "ok"
    assert doc.motivo == "1 de 2 anexos não lidos por completo (leitura_parcial: 1)"


def test_eml_anexo_nao_suportado_parcial(tmp_path):
    email = _eml_base()
    email.add_attachment(
        b"\x00\x01\x02\x03\x04\x05binario\x00",
        maintype="application",
        subtype="octet-stream",
        filename="anexo.bin",
    )
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "parcial"
    assert len(doc.paginas) == 1
    registro = doc.metadados["anexos"][0]
    assert registro["status"] == "nao_lido"
    assert registro["motivo"] == "formato_nao_suportado (desconhecido)"
    assert "1 de 1 anexos não lidos por completo (formato_nao_suportado: 1)" in doc.motivo


def test_eml_erro_interno_do_leitor_nao_vaza_mensagem(tmp_path):
    email = _eml_base()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="a.pdf")

    def leitor_quebrado(caminho, nome, config):
        raise ValueError("conteúdo fictício que não pode aparecer")

    doc = _ler(tmp_path, bytes(email), leitor_anexo=leitor_quebrado)
    assert doc.status == "parcial"
    assert doc.metadados["anexos"][0]["motivo"] == "erro_interno (ValueError)"
    assert "conteúdo fictício" not in json.dumps(doc.metadados, ensure_ascii=False)
    assert "conteúdo fictício" not in doc.motivo


def test_eml_memoria_sobe(tmp_path):
    email = _eml_base()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="a.pdf")

    def sem_memoria(caminho, nome, config):
        raise MemoryError()

    with pytest.raises(MemoryError):
        _ler(tmp_path, bytes(email), leitor_anexo=sem_memoria)


def test_eml_leitor_anexo_injetado(tmp_path):
    chamadas = []

    def leitor(caminho, nome, config):
        chamadas.append((caminho, nome, config))
        assert caminho.exists()
        return DocumentoLido(
            tipo_real="texto",
            status="ok",
            paginas=[PaginaLida(numero=1, origem="texto", texto="Texto falso fictício", subdocumento="interno")],
        )

    email = _eml_base()
    email.add_attachment("Anexo de texto fictício".encode("utf-8"), maintype="text", subtype="plain", filename="anexo.txt")
    doc = _ler(tmp_path, bytes(email), ConfigLeituraPdf(), leitor_anexo=leitor)
    assert len(chamadas) == 1
    caminho, nome, config = chamadas[0]
    assert nome == "anexo.txt"
    assert isinstance(config, ConfigLeituraPdf)
    assert caminho.suffix == ".txt"
    assert caminho.name != "anexo.txt"
    assert doc.paginas[1].subdocumento == "anexo.txt > interno"


def test_eml_nome_com_barra_nao_escreve_fora(tmp_path, monkeypatch):
    pasta_tmp = tmp_path / "tmp_do_sistema"
    pasta_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(pasta_tmp))
    vistos = []

    def leitor(caminho, nome, config):
        vistos.append(caminho)
        return DocumentoLido(tipo_real="texto", status="ok", paginas=[PaginaLida(numero=1, origem="texto", texto="x")])

    email = _eml_base()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="../../fora.pdf")
    doc = _ler(tmp_path, bytes(email), leitor_anexo=leitor)
    assert doc.paginas[1].subdocumento == "fora.pdf"
    assert len(vistos) == 1
    assert vistos[0].name.startswith("anexo_")
    assert pasta_tmp in vistos[0].parents
    assert not (tmp_path / "fora.pdf").exists()
    assert not (tmp_path.parent / "fora.pdf").exists()


def test_eml_temporarios_apagados(tmp_path, monkeypatch):
    pasta_tmp = tmp_path / "tmp_do_sistema"
    pasta_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(pasta_tmp))
    email = _eml_base()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="proposta.pdf")
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "ok", doc.motivo
    assert list(pasta_tmp.iterdir()) == []


def test_eml_limite_de_anexos(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_email, "MAX_ANEXOS_POR_EMAIL", 2)
    email = _eml_base()
    for nome in ("a.pdf", "b.pdf", "c.pdf"):
        email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename=nome)
    doc = _ler(tmp_path, bytes(email))
    assert [p.subdocumento for p in doc.paginas] == [None, "a.pdf", "b.pdf"]
    assert doc.metadados["excedentes"] == [{"nome": "c.pdf", "motivo": "limite_de_anexos (2)"}]
    assert doc.status == "parcial"


def test_eml_limite_de_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_email, "MAX_BYTES_ANEXOS", 3000)
    email = _eml_base()
    email.add_attachment(b"A" * 2000, maintype="text", subtype="plain", filename="pequeno.txt")
    email.add_attachment(b"B" * 2000, maintype="text", subtype="plain", filename="grande.txt")
    doc = _ler(tmp_path, bytes(email))
    assert [registro["nome"] for registro in doc.metadados["anexos"]] == ["pequeno.txt"]
    assert doc.metadados["excedentes"][0]["nome"] == "grande.txt"
    assert doc.metadados["excedentes"][0]["motivo"].startswith("limite_de_bytes (")
    assert doc.status == "parcial"


def test_eml_orcamento_de_ocr_compartilhado(tmp_path, monkeypatch):
    chamadas: list[int] = []

    def contador(png, config):
        chamadas.append(1)
        return resultado_falso()

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", contador)
    email = _eml_base()
    email.add_attachment(sint.pdf_escaneado(), maintype="application", subtype="pdf", filename="scan1.pdf")
    email.add_attachment(sint.pdf_escaneado(), maintype="application", subtype="pdf", filename="scan2.pdf")
    doc = _ler(tmp_path, bytes(email), ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), max_paginas_ocr=1))
    assert len(chamadas) == 1
    primeiro, segundo = doc.metadados["anexos"]
    assert primeiro["status"] == "ok"
    assert segundo["status"] == "nao_lido"
    assert "limite_ocr" in segundo["motivo"]
    assert doc.status == "parcial"


def test_eml_estrutura_profunda_registrada(tmp_path, monkeypatch):
    pdf = base64.encodebytes(sint.pdf_texto()).decode("ascii")
    bruto = (
        "From: remetente@exemplo.com\n"
        "To: destino@exemplo.com\n"
        f"Date: {DATA}\n"
        "Subject: Assunto fictício\n"
        "MIME-Version: 1.0\n"
        'Content-Type: multipart/mixed; boundary="A"\n'
        "\n"
        "--A\n"
        'Content-Type: multipart/mixed; boundary="B"\n'
        "\n"
        "--B\n"
        'Content-Type: multipart/mixed; boundary="C"\n'
        "\n"
        "--C\n"
        "Content-Type: application/pdf\n"
        'Content-Disposition: attachment; filename="fundo.pdf"\n'
        "Content-Transfer-Encoding: base64\n"
        "\n"
        f"{pdf}\n"
        "--C--\n"
        "--B--\n"
        "--A--\n"
    ).encode("utf-8")
    doc = _ler(tmp_path, bruto)
    assert doc.status == "ok", doc.motivo
    assert doc.paginas[1].subdocumento == "fundo.pdf"
    monkeypatch.setattr(modulo_email, "MAX_NIVEIS_MULTIPART", 1)
    doc = _ler(tmp_path, bruto)
    assert doc.status == "parcial"
    assert doc.metadados["excedentes"] == [{"nome": "(mensagem principal)", "motivo": "estrutura_profunda (1)"}]
    assert len(doc.paginas) == 1


def test_metadados_sem_corpo(tmp_path):
    email = _eml_base(corpo="PALAVRASECRETAUNICA corpo fictício.")
    email.add_attachment(
        _pdf_com_texto("CONTEUDOSECRETOUNICO texto fictício"),
        maintype="application",
        subtype="pdf",
        filename="proposta.pdf",
    )
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "ok", doc.motivo
    serial = json.dumps(doc.metadados, ensure_ascii=False)
    assert "PALAVRASECRETAUNICA" not in serial
    assert "CONTEUDOSECRETOUNICO" not in serial
    assert "proposta.pdf" in serial


def test_nome_seguro_basico():
    assert nome_seguro("../../fora.pdf", 1) == "fora.pdf"
    assert nome_seguro("C:\\pasta\\contrato.pdf", 1) == "contrato.pdf"
    assert nome_seguro("linha\nquebrada\x00.pdf", 1) == "linhaquebrada.pdf"
    assert nome_seguro("   ", 4, "application/pdf") == "anexo_4.pdf"
    assert nome_seguro(None, 2) == "anexo_2"
    assert nome_seguro(None, 3, mensagem=True) == "mensagem_3.eml"
    assert len(nome_seguro("x" * 300 + ".pdf", 1)) == 120


def test_processo_isolado_eml(tmp_path):
    email = _eml_base()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="proposta.pdf")
    arq = _gravar(tmp_path, "m.eml", bytes(email))
    config = ConfigLeituraPdf()
    isolado = ler_isolado(arq, config, tipo="eml")
    direto = ler_email(arq, config)
    assert isolado.status == direto.status == "ok"
    assert [p.texto for p in isolado.paginas] == [p.texto for p in direto.paginas]
    assert [p.subdocumento for p in isolado.paginas] == [None, "proposta.pdf"]


def test_processo_isolado_msg(tmp_path):
    dados = msg.gerar_msg(
        assunto="Assunto fictício",
        corpo="Corpo fictício do msg",
        de="remetente@exemplo.com",
        para="destino@exemplo.com",
        anexos=[{"nome": "proposta.pdf", "dados": sint.pdf_texto()}],
    )
    arq = _gravar(tmp_path, "m.msg", dados)
    config = ConfigLeituraPdf()
    isolado = ler_isolado(arq, config, tipo="msg")
    direto = ler_email(arq, config)
    assert isolado.tipo_real == direto.tipo_real == "msg"
    assert isolado.status == direto.status == "ok"
    assert [p.texto for p in isolado.paginas] == [p.texto for p in direto.paginas]


def test_leitores_eml_e_msg_no_processo_isolado():
    assert processo.LEITORES["eml"] is ler_email
    assert processo.LEITORES["msg"] is ler_email


def test_config_padroes_e_env(monkeypatch):
    padrao = Settings(_env_file=None)
    assert padrao.leitura_email_max_profundidade == 3
    assert padrao.leitura_imagem_min_bytes == 20000
    monkeypatch.setenv("LEITURA_EMAIL_MAX_PROFUNDIDADE", "1")
    ajustado = Settings(_env_file=None)
    assert ajustado.leitura_email_max_profundidade == 1
    assert config_leitura_pdf(ajustado).email_max_profundidade == 1
    assert config_leitura_pdf(padrao).imagem_min_bytes == 20000
    with pytest.raises(ValidationError):
        Settings(_env_file=None, leitura_email_max_profundidade=11)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, leitura_imagem_min_bytes=-1)


def test_config_json_ida_e_volta():
    config = ConfigLeituraPdf(email_max_profundidade=1, imagem_min_bytes=500)
    assert config_de_json(config_para_json(config)) == config
    dados = json.loads(config_para_json(config))
    assert dados["email_max_profundidade"] == 1
    assert dados["imagem_min_bytes"] == 500


def test_config_de_settings_chega_aos_campos_novos():
    config = config_leitura_pdf(Settings(_env_file=None, leitura_email_max_profundidade=2, leitura_imagem_min_bytes=900))
    assert config.email_max_profundidade == 2
    assert config.imagem_min_bytes == 900


def test_ler_anexo_padrao_pdf_e_nao_suportado(tmp_path):
    pdf = _gravar(tmp_path, "p.pdf", sint.pdf_texto())
    assert ler_anexo_padrao(pdf, "p.pdf", ConfigLeituraPdf()).status == "ok"
    texto = _gravar(tmp_path, "t.txt", "Texto fictício simples".encode("utf-8"))
    assert ler_anexo_padrao(texto, "t.txt", ConfigLeituraPdf()).status == "ok"
    binario = _gravar(tmp_path, "t.bin", b"\x00\x01\x02\x03\x04\x05binario\x00")
    doc = ler_anexo_padrao(binario, "t.bin", ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "formato_nao_suportado (desconhecido)"


def test_msg_corpo_e_cabecalhos(tmp_path):
    dados = msg.gerar_msg(
        assunto="Assunto fictício",
        corpo="Corpo fictício do msg",
        de="remetente@exemplo.com",
        para="destino@exemplo.com",
    )
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.tipo_real == "msg"
    assert doc.status == "ok", doc.motivo
    texto = doc.paginas[0].texto
    assert "De: remetente@exemplo.com" in texto
    assert "Para: destino@exemplo.com" in texto
    assert "Assunto: Assunto fictício" in texto
    assert "Corpo fictício do msg" in texto
    assert doc.paginas[0].origem == "email"


def test_msg_so_html(tmp_path):
    dados = msg.gerar_msg(
        corpo=None,
        corpo_html="<html><head><script>var x=1</script></head><body><p>Texto HTML fictício</p></body></html>",
    )
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.status == "ok", doc.motivo
    assert "Texto HTML fictício" in doc.paginas[0].texto
    assert "var x" not in doc.paginas[0].texto


def test_msg_pdf_anexado(tmp_path):
    dados = msg.gerar_msg(anexos=[{"nome": "proposta.pdf", "dados": sint.pdf_texto()}])
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.status == "ok", doc.motivo
    assert doc.paginas[1].origem == "nativo"
    assert doc.paginas[1].subdocumento == "proposta.pdf"


def test_msg_mensagem_embutida(tmp_path):
    dados = msg.gerar_msg(
        anexos=[
            {
                "nome": "encaminhada.msg",
                "mensagem": {
                    "assunto": "Embutida fictícia",
                    "corpo": "Corpo embutido fictício",
                    "de": "remetente@exemplo.com",
                    "para": "destino@exemplo.com",
                    "anexos": [],
                },
            }
        ],
    )
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.status == "ok", doc.motivo
    assert [p.origem for p in doc.paginas] == ["email", "email"]
    assert doc.paginas[1].subdocumento == "encaminhada.msg"
    assert "Corpo embutido fictício" in doc.paginas[1].texto
    assert doc.metadados["mensagens"] == 2
    assert doc.metadados["anexos"][0]["profundidade"] == 1


def test_msg_corrompido_nao_lido(tmp_path):
    dados = bytes.fromhex("D0CF11E0A1B11AE1") + random.Random(7).randbytes(4000)
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.tipo_real == "msg"
    assert doc.status == "nao_lido"
    assert doc.motivo == "email_malformado (OleFileError)"


def test_html_para_texto_ignora_script_style_head():
    html = (
        "<html><head><title>TITULO</title><style>p{color:red}</style></head>"
        "<body><script>alerta()</script><noscript>sem script</noscript>"
        "<p>Visível</p></body></html>"
    )
    texto = html_para_texto(html)
    assert texto == "Visível"


def test_html_para_texto_quebras_de_linha():
    html = "<p>Um</p><p>Dois</p>Linha<br>Depois<div>Divisão</div><ul><li>Item</li></ul>"
    assert html_para_texto(html) == "Um\n\nDois\nLinha\nDepois\nDivisão\n\nItem"
    assert html_para_texto("Linha<br/>Outra") == "Linha\nOutra"


def test_html_para_texto_tabela_com_separador():
    html = "<table><tr><td>Preço</td><td>Valor</td></tr><tr><th>1</th><th>100</th></tr></table>"
    assert html_para_texto(html) == "Preço | Valor\n1 | 100"


def test_html_para_texto_entidades_e_linha_em_branco_unica():
    html = "<p>Ação &amp; reajuste &ccedil;&atilde;o</p><p></p><p></p><p>Fim</p>"
    texto = html_para_texto(html)
    assert texto == "Ação & reajuste ção\n\nFim"


def test_html_para_texto_nao_busca_nada():
    html = '<p>Texto</p><img src="http://exemplo.invalido/x.png"><a href="http://exemplo.invalido">link</a>'
    texto = html_para_texto(html)
    assert "exemplo.invalido" not in texto
    assert "Texto" in texto and "link" in texto


def _falha_ao_gravar_o_primeiro(monkeypatch) -> None:
    original = Path.write_bytes

    def falha(self, dados):
        if self.name.startswith("anexo_001"):
            raise OSError(28, "sem espaço fictício")
        return original(self, dados)

    monkeypatch.setattr(Path, "write_bytes", falha)


def _eml_dois_pdfs() -> EmailMessage:
    email = _eml_base(corpo="Corpo principal fictício.")
    email.add_attachment(_pdf_com_texto("Anexo fictício A"), maintype="application", subtype="pdf", filename="a.pdf")
    email.add_attachment(_pdf_com_texto("Anexo fictício B"), maintype="application", subtype="pdf", filename="b.pdf")
    return email


def test_e3a_eml_falha_de_escrita_so_o_anexo_vira_erro_interno(tmp_path, monkeypatch):
    arq = _gravar(tmp_path, "mensagem.eml", bytes(_eml_dois_pdfs()))
    _falha_ao_gravar_o_primeiro(monkeypatch)
    doc = ler_email(arq, ConfigLeituraPdf())
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert doc.motivo == "1 de 2 anexos não lidos por completo (erro_interno: 1)"
    assert doc.metadados["anexos"][0] == {
        "nome": "a.pdf",
        "tipo_real": "desconhecido",
        "status": "nao_lido",
        "motivo": "erro_interno (OSError)",
        "paginas": 0,
        "profundidade": 1,
    }
    assert [p.numero for p in doc.paginas] == [1, 2]
    assert [p.subdocumento for p in doc.paginas] == [None, "b.pdf"]
    assert "Corpo principal fictício." in doc.paginas[0].texto


def test_e3a_eml_memoria_na_gravacao_sobe(tmp_path, monkeypatch):
    arq = _gravar(tmp_path, "mensagem.eml", bytes(_eml_dois_pdfs()))

    def sem_memoria(self, dados):
        raise MemoryError()

    monkeypatch.setattr(Path, "write_bytes", sem_memoria)
    with pytest.raises(MemoryError):
        ler_email(arq, ConfigLeituraPdf())


def test_e3a_eml_falha_na_deteccao_de_tipo_so_o_anexo(tmp_path, monkeypatch):
    arq = _gravar(tmp_path, "mensagem.eml", bytes(_eml_dois_pdfs()))
    original = modulo_email.detectar_tipo

    def detecta(caminho, nome, content_type=None):
        if caminho.name.startswith("anexo_001"):
            raise ValueError("tipo fictício")
        return original(caminho, nome, content_type)

    monkeypatch.setattr(modulo_email, "detectar_tipo", detecta)
    doc = ler_email(arq, ConfigLeituraPdf())
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert doc.metadados["anexos"][0]["motivo"] == "erro_interno (ValueError)"
    assert [p.subdocumento for p in doc.paginas] == [None, "b.pdf"]


def test_e3a_msg_falha_de_escrita_so_o_anexo_vira_erro_interno(tmp_path, monkeypatch):
    dados = msg.gerar_msg(
        corpo="Corpo principal fictício do msg",
        anexos=[
            {"nome": "a.pdf", "dados": _pdf_com_texto("Anexo fictício A")},
            {"nome": "b.pdf", "dados": _pdf_com_texto("Anexo fictício B")},
        ],
    )
    arq = _gravar(tmp_path, "mensagem.msg", dados)
    _falha_ao_gravar_o_primeiro(monkeypatch)
    doc = ler_email(arq, ConfigLeituraPdf())
    assert doc.tipo_real == "msg"
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert doc.metadados["anexos"][0]["motivo"] == "erro_interno (OSError)"
    assert [p.subdocumento for p in doc.paginas] == [None, "b.pdf"]
    assert "Corpo principal fictício do msg" in doc.paginas[0].texto


def test_e3b_eml_falha_ao_percorrer_partes_mantem_o_corpo(tmp_path, monkeypatch):
    def quebra(self, parte, nivel, saida):
        raise ValueError("estrutura fictícia")

    monkeypatch.setattr(modulo_email._MensagemEml, "_percorrer", quebra)
    doc = _ler(tmp_path, bytes(_eml_dois_pdfs()))
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert doc.motivo == "1 de 1 anexos não lidos por completo (anexos_ilegiveis: 1)"
    assert doc.metadados["anexos"] == [
        {
            "nome": "(anexos)",
            "tipo_real": "desconhecido",
            "status": "nao_lido",
            "motivo": "anexos_ilegiveis (ValueError)",
            "paginas": 0,
            "profundidade": 1,
        }
    ]
    assert [p.numero for p in doc.paginas] == [1]
    assert "Corpo principal fictício." in doc.paginas[0].texto


def test_e3b_eml_mensagem_anexada_com_erro_so_perde_os_anexos_dela(tmp_path, monkeypatch):
    original = modulo_email._MensagemEml._percorrer

    def quebra_na_interna(self, parte, nivel, saida):
        if str(self._msg.get("Subject")) == "Interna fictícia":
            raise ValueError("estrutura fictícia")
        return original(self, parte, nivel, saida)

    monkeypatch.setattr(modulo_email._MensagemEml, "_percorrer", quebra_na_interna)
    interna = _eml_base(assunto="Interna fictícia", corpo="Corpo interno fictício.")
    interna.add_attachment(_pdf_com_texto("Interno"), maintype="application", subtype="pdf", filename="i.pdf")
    externa = _eml_base(corpo="Corpo externo fictício.")
    externa.add_attachment(interna, filename="interna.eml")
    externa.add_attachment(_pdf_com_texto("Externo"), maintype="application", subtype="pdf", filename="externo.pdf")
    doc = _ler(tmp_path, bytes(externa))
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert [p.subdocumento for p in doc.paginas] == [None, "interna.eml", "externo.pdf"]
    assert "Corpo interno fictício." in doc.paginas[1].texto
    registros = [(r["nome"], r["profundidade"], r["motivo"]) for r in doc.metadados["anexos"] if r["status"] != "ok"]
    assert registros == [("(anexos)", 2, "anexos_ilegiveis (ValueError)")]


def test_e3b_memoria_na_listagem_do_eml_sobe(tmp_path, monkeypatch):
    def sem_memoria(self, parte, nivel, saida):
        raise MemoryError()

    monkeypatch.setattr(modulo_email._MensagemEml, "_percorrer", sem_memoria)
    with pytest.raises(MemoryError):
        _ler(tmp_path, bytes(_eml_dois_pdfs()))


def test_e3b_msg_falha_ao_listar_anexos_mantem_a_pagina(tmp_path, monkeypatch):
    from olefile.olefile import OleFileError

    def quebra(self):
        raise OleFileError("listagem fictícia")

    monkeypatch.setattr(modulo_email._MensagemMsg, "_pastas_de_anexo", quebra)
    dados = msg.gerar_msg(
        assunto="Assunto fictício",
        corpo="Corpo principal do msg fictício",
        anexos=[{"nome": "a.pdf", "dados": _pdf_com_texto("A")}],
    )
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert doc.metadados["anexos"] == [
        {
            "nome": "(anexos)",
            "tipo_real": "desconhecido",
            "status": "nao_lido",
            "motivo": "anexos_ilegiveis (OleFileError)",
            "paginas": 0,
            "profundidade": 1,
        }
    ]
    assert [p.numero for p in doc.paginas] == [1]
    assert "Assunto: Assunto fictício" in doc.paginas[0].texto
    assert "Corpo principal do msg fictício" in doc.paginas[0].texto


def test_e3b_msg_embutido_corrompido_so_perde_o_proprio_anexo(tmp_path, monkeypatch):
    from extract_msg.attachments import emb_msg_att
    from olefile.olefile import OleFileError

    original = emb_msg_att.openMsg

    def abre_com_defeito(caminho, *args, **kwargs):
        if "prefix" in kwargs and "__substg1.0_3701000D" in str(kwargs["prefix"]):
            raise OleFileError("embutida corrompida fictícia")
        return original(caminho, *args, **kwargs)

    monkeypatch.setattr(emb_msg_att, "openMsg", abre_com_defeito)
    dados = msg.gerar_msg(
        corpo="Corpo principal fictício",
        anexos=[
            {
                "nome": "embutida.msg",
                "mensagem": {"assunto": "E", "corpo": "C", "de": "a@exemplo.com", "para": "b@exemplo.com", "anexos": []},
            },
            {"nome": "proposta.pdf", "dados": _pdf_com_texto("Proposta fictícia")},
        ],
    )
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert "Corpo principal fictício" in doc.paginas[0].texto
    assert [p.subdocumento for p in doc.paginas] == [None, "proposta.pdf"]
    ruins = [(r["nome"], r["motivo"]) for r in doc.metadados["anexos"] if r["status"] != "ok"]
    assert ruins == [("anexo_1", "erro_interno (OleFileError)")]


def test_e3b_msg_embutida_com_listagem_falha_so_perde_os_anexos_dela(tmp_path, monkeypatch):
    from olefile.olefile import OleFileError

    original = modulo_email._MensagemMsg._pastas_de_anexo
    chamadas = []

    def quebra_na_segunda(self):
        chamadas.append(1)
        if len(chamadas) == 2:
            raise OleFileError("listagem fictícia")
        return original(self)

    monkeypatch.setattr(modulo_email._MensagemMsg, "_pastas_de_anexo", quebra_na_segunda)
    dados = msg.gerar_msg(
        corpo="Corpo principal fictício",
        anexos=[
            {
                "nome": "encaminhada.msg",
                "mensagem": {
                    "assunto": "Embutida fictícia",
                    "corpo": "Corpo embutido fictício",
                    "de": "a@exemplo.com",
                    "para": "b@exemplo.com",
                    "anexos": [{"nome": "x.pdf", "dados": _pdf_com_texto("X")}],
                },
            },
            {"nome": "proposta.pdf", "dados": _pdf_com_texto("Proposta fictícia")},
        ],
    )
    doc = _ler(tmp_path, dados, nome="mensagem.msg")
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert [p.subdocumento for p in doc.paginas] == [None, "encaminhada.msg", "proposta.pdf"]
    assert "Corpo embutido fictício" in doc.paginas[1].texto
    ruins = [(r["nome"], r["profundidade"], r["motivo"]) for r in doc.metadados["anexos"] if r["status"] != "ok"]
    assert ruins == [("(anexos)", 2, "anexos_ilegiveis (OleFileError)")]
