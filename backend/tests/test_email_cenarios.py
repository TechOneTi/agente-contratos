from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from email.message import EmailMessage
from pathlib import Path

import pytest

from app.leitura import email as modulo_email
from app.leitura import pdf as modulo_pdf
from app.leitura.email import ler_email
from app.leitura.html_texto import html_para_texto
from app.leitura.ocr import ConfigOCR
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import config_para_json, ler_isolado
from tests import msg_sinteticos as msg
from tests import pdfs_sinteticos as sint

BACKEND = Path(__file__).resolve().parents[1]
DATA = "Tue, 01 Dec 2026 10:00:00 +0000"


def _eml(assunto: str = "Assunto fictício", corpo: str = "Corpo fictício.") -> EmailMessage:
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = assunto
    email.set_content(corpo)
    return email


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _ler(tmp_path: Path, dados: bytes, config: ConfigLeituraPdf | None = None, nome: str = "m.eml", **kw):
    return ler_email(_gravar(tmp_path, nome, dados), config or ConfigLeituraPdf(), **kw)


def _contador_ocr(monkeypatch, texto: str = "TEXTO LIDO fictício"):
    chamadas: list[int] = []

    def falso(png, config):
        from app.leitura.ocr import ResultadoOCR

        chamadas.append(1)
        return ResultadoOCR(texto=texto, confianca_media=90.0, palavras=3, palavras_baixa_confianca=0, estrategia="x")

    monkeypatch.setattr(modulo_pdf, "ocr_imagem", falso)
    return chamadas


def test_probe_eml_sem_cabecalho_com_corpo_nao_lido(tmp_path):
    doc = _ler(tmp_path, b"Corpo sem cabecalho nenhum, so texto solto.\n")
    assert doc.status == "nao_lido"
    assert doc.motivo == "email_malformado (sem cabeçalho)"
    assert doc.paginas == []


def test_probe_eml_so_cc_sem_outros_cabecalhos_nao_lido(tmp_path):
    doc = _ler(tmp_path, b"Cc: alguem@exemplo.com\n\n")
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("email_malformado")


def test_probe_orcamento_ocr_com_imagens(tmp_path, monkeypatch):
    chamadas = _contador_ocr(monkeypatch)
    email = _eml()
    email.add_attachment(sint.png_texto(), maintype="image", subtype="png", filename="um.png")
    email.add_attachment(sint.png_texto(), maintype="image", subtype="png", filename="dois.png")
    doc = _ler(tmp_path, bytes(email), ConfigLeituraPdf(ocr=ConfigOCR(ativo=True), max_paginas_ocr=1))
    assert len(chamadas) == 1, f"OCR chamado {len(chamadas)} vezes com orçamento de 1 página"
    assert doc.status == "parcial"


def test_probe_prazo_zerado_nao_derruba(tmp_path):
    instantes = iter([0.0] + [10_000.0] * 100)
    email = _eml()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="a.pdf")
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="b.pdf")
    doc = _ler(
        tmp_path,
        bytes(email),
        ConfigLeituraPdf(prazo_segundos=5.0),
        relogio=lambda: next(instantes),
    )
    assert doc.status in ("ok", "parcial"), (doc.status, doc.motivo)
    assert len(doc.metadados["anexos"]) == 2


def test_probe_memoria_sobe_e_apaga_temporarios(tmp_path, monkeypatch):
    pasta_tmp = tmp_path / "tmp_do_sistema"
    pasta_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(pasta_tmp))
    email = _eml()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="a.pdf")

    def sem_memoria(caminho, nome, config):
        assert caminho.exists()
        raise MemoryError()

    with pytest.raises(MemoryError):
        _ler(tmp_path, bytes(email), leitor_anexo=sem_memoria)
    assert list(pasta_tmp.iterdir()) == []


def test_probe_stdout_do_filho_so_json_msg_complexo(tmp_path):
    dados = msg.gerar_msg(
        assunto="Assunto fictício",
        corpo="Corpo fictício",
        anexos=[
            {
                "nome": "encaminhada.msg",
                "mensagem": {
                    "assunto": "Embutida fictícia",
                    "corpo": "Corpo embutido fictício",
                    "de": "a@exemplo.com",
                    "para": "b@exemplo.com",
                    "anexos": [{"nome": "x.pdf", "dados": sint.pdf_texto()}],
                },
            },
            {"nome": "lixo.bin", "dados": b"\x00" * 50},
            {"nome": "proposta.pdf", "dados": sint.pdf_texto()},
        ],
    )
    arq = _gravar(tmp_path, "m.msg", dados)
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(BACKEND), "LANG": "C.UTF-8"}
    r = subprocess.run(
        [sys.executable, "-m", "app.leitura.processo", "msg", str(arq)],
        input=config_para_json(ConfigLeituraPdf()).encode("utf-8"),
        capture_output=True,
        cwd=BACKEND,
        env=env,
        timeout=300,
    )
    assert r.returncode == 0, r.stderr[-500:]
    doc = json.loads(r.stdout.decode("utf-8"))
    assert doc["status"] in ("ok", "parcial")
    assert [p["origem"] for p in doc["paginas"]][:2] == ["email", "email"]


def test_probe_msg_pelo_pai_nao_vira_resposta_invalida(tmp_path):
    dados = msg.gerar_msg(
        anexos=[{"nome": "encaminhada.msg", "mensagem": {"assunto": "E", "corpo": "C", "de": "a@exemplo.com", "para": "b@exemplo.com", "anexos": []}}]
    )
    doc = ler_isolado(_gravar(tmp_path, "m.msg", dados), ConfigLeituraPdf(), tipo="msg")
    assert "resposta inválida" not in (doc.motivo or "")
    assert doc.status == "ok", doc.motivo


def test_probe_nome_com_acento_preservado_no_subdocumento(tmp_path):
    email = _eml()
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="proposta_reajuste_ção.pdf")
    doc = _ler(tmp_path, bytes(email))
    assert doc.paginas[1].subdocumento == "proposta_reajuste_ção.pdf"


def test_probe_nome_rfc2231_com_traversal(tmp_path):
    email = _eml()
    email.add_attachment(
        sint.pdf_texto(), maintype="application", subtype="pdf", filename="../../../etc/passwd.pdf"
    )
    doc = _ler(tmp_path, bytes(email))
    assert doc.paginas[1].subdocumento == "passwd.pdf"


def test_probe_msg_nome_com_traversal_nao_escreve_fora(tmp_path, monkeypatch):
    pasta_tmp = tmp_path / "tmp_do_sistema"
    pasta_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(pasta_tmp))
    dados = msg.gerar_msg(anexos=[{"nome": "../../fora.pdf", "dados": sint.pdf_texto()}])
    doc = _ler(tmp_path, dados, nome="m.msg")
    assert doc.paginas[1].subdocumento == "fora.pdf"
    assert not (tmp_path / "fora.pdf").exists()
    assert list(pasta_tmp.iterdir()) == []


def test_probe_numeracao_crescente_com_aninhados_e_ignorados(tmp_path, monkeypatch):
    _contador_ocr(monkeypatch)
    interna = _eml(assunto="Interna fictícia", corpo="Interna fictícia")
    interna.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="p1.pdf")
    interna.add_attachment(_png_50(), maintype="image", subtype="png", filename="logo.png")
    interna.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="p2.pdf")
    externa = _eml()
    externa.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="antes.pdf")
    externa.add_attachment(interna, filename="interna.eml")
    externa.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="depois.pdf")
    doc = _ler(tmp_path, bytes(externa), ConfigLeituraPdf(ocr=ConfigOCR(ativo=True)))
    assert doc.status == "ok", doc.motivo
    numeros = [p.numero for p in doc.paginas]
    assert numeros == list(range(1, len(numeros) + 1))
    assert [p.subdocumento for p in doc.paginas] == [
        None,
        "antes.pdf",
        "interna.eml",
        "interna.eml > p1.pdf",
        "interna.eml > p2.pdf",
        "depois.pdf",
    ]
    assert [r["nome"] for r in doc.metadados["ignorados"]] == ["interna.eml > logo.png"]


def test_probe_limite_de_anexos_conta_aninhados(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo_email, "MAX_ANEXOS_POR_EMAIL", 3)
    interna = _eml(corpo="Interna")
    interna.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="i1.pdf")
    interna.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="i2.pdf")
    externa = _eml()
    externa.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="e1.pdf")
    externa.add_attachment(interna, filename="interna.eml")
    externa.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="e2.pdf")
    doc = _ler(tmp_path, bytes(externa))
    assert doc.status == "parcial"
    assert [p.subdocumento for p in doc.paginas] == [None, "e1.pdf", "interna.eml", "interna.eml > i1.pdf"]
    nomes_excedidos = [e["nome"] for e in doc.metadados["excedentes"]]
    assert nomes_excedidos == ["interna.eml > i2.pdf", "e2.pdf"]
    assert all(e["motivo"] == "limite_de_anexos (3)" for e in doc.metadados["excedentes"])


def test_probe_mensagem_embutida_no_limite_de_profundidade_msg(tmp_path):
    dados = msg.gerar_msg(
        anexos=[
            {
                "nome": "nivel1.msg",
                "mensagem": {"assunto": "N1", "corpo": "C1", "de": "a@exemplo.com", "para": "b@exemplo.com", "anexos": []},
            }
        ]
    )
    doc = _ler(tmp_path, dados, ConfigLeituraPdf(email_max_profundidade=0), nome="m.msg")
    assert doc.status == "parcial"
    assert doc.metadados["excedentes"] == [{"nome": "nivel1.msg", "motivo": "profundidade_maxima (0)"}]
    assert [p.origem for p in doc.paginas] == ["email"]


def test_probe_anexo_vazio_deixa_parcial(tmp_path):
    email = _eml()
    email.add_attachment(b"", maintype="application", subtype="octet-stream", filename="vazio.bin")
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "parcial"
    assert doc.metadados["anexos"][0]["motivo"] == "anexo_vazio"


def test_probe_imagem_pequena_sem_dimensao_legivel(tmp_path):
    email = _eml()
    email.add_attachment(
        b"\x89PNG\r\n\x1a\n" + b"lixo" * 10, maintype="image", subtype="png", filename="quebrado.png"
    )
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "ok", doc.motivo
    assert doc.metadados["ignorados"][0]["motivo"].startswith("imagem_pequena (")
    assert "px" not in doc.metadados["ignorados"][0]["motivo"]


def test_probe_html_nbsp_e_style_dentro_de_celula():
    html = "<table><tr><td>A&nbsp;B</td><td><style>x{}</style>C</td></tr></table>"
    assert html_para_texto(html) == "A B | C"


def test_probe_html_tag_sem_fechar_dentro_de_script_nao_vaza():
    html = "<p>Visível</p><script>var a = '<p>' ;</script><p>Depois</p>"
    texto = html_para_texto(html)
    assert "Visível" in texto and "Depois" in texto
    assert "var a" not in texto


def test_probe_html_comentario_condicional_ignorado():
    html = "<!--[if mso]><p>SO-OUTLOOK</p><![endif]--><p>Corpo</p>"
    assert html_para_texto(html) == "Corpo"


def test_probe_metadados_msg_sem_corpo_nem_texto_de_anexo(tmp_path):
    dados = msg.gerar_msg(
        assunto="Assunto fictício",
        corpo="SEGREDOMSGCORPO fictício",
        anexos=[{"nome": "proposta.pdf", "dados": sint.pdf_texto()}],
    )
    doc = _ler(tmp_path, dados, nome="m.msg")
    assert doc.status == "ok", doc.motivo
    serial = json.dumps(doc.metadados, ensure_ascii=False)
    assert "SEGREDOMSGCORPO" not in serial
    assert "REAJUSTE" not in serial


def test_probe_msg_vazio_sem_cabecalho_nao_lido(tmp_path):
    dados = msg.gerar_msg(assunto="", corpo="", de="", para="")
    doc = _ler(tmp_path, dados, nome="m.msg")
    assert doc.status == "nao_lido"
    assert doc.motivo == "email_malformado (sem cabeçalho)"


def _png_50() -> bytes:
    return _png_tamanho(50, 50)


def _png_tamanho(largura: int, altura: int) -> bytes:
    import pymupdf

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, largura, altura), False)
    pix.set_rect(pix.irect, (200, 40, 40))
    return pix.tobytes("png")


def test_probe_msg_embutido_corrompido_nao_derruba_os_outros(tmp_path, monkeypatch):
    from extract_msg.attachments import emb_msg_att
    from olefile.olefile import OleFileError

    original = emb_msg_att.openMsg

    def abre_com_defeito(caminho, *args, **kwargs):
        if "prefix" in kwargs and "__substg1.0_3701000D" in str(kwargs["prefix"]):
            raise OleFileError("embutida corrompida fictícia")
        return original(caminho, *args, **kwargs)

    monkeypatch.setattr(emb_msg_att, "openMsg", abre_com_defeito)
    dados = msg.gerar_msg(
        assunto="Assunto fictício",
        corpo="Corpo principal fictício",
        anexos=[
            {"nome": "embutida.msg", "mensagem": {"assunto": "E", "corpo": "C", "de": "a@exemplo.com", "para": "b@exemplo.com", "anexos": []}},
            {"nome": "proposta.pdf", "dados": sint.pdf_texto()},
        ],
    )
    doc = _ler(tmp_path, dados, nome="m.msg")
    assert "Corpo principal fictício" in (doc.paginas[0].texto if doc.paginas else "")
    assert any(p.subdocumento == "proposta.pdf" for p in doc.paginas), (doc.status, doc.motivo)


def test_probe_pdf_anexado_corrompido_nao_derruba(tmp_path):
    email = _eml()
    email.add_attachment(b"%PDF-1.4\n" + b"lixo ficticio " * 300, maintype="application", subtype="pdf", filename="ruim.pdf")
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="bom.pdf")
    doc = _ler(tmp_path, bytes(email))
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert any(p.subdocumento == "bom.pdf" for p in doc.paginas)
    assert any(r["nome"] == "ruim.pdf" and r["status"] == "nao_lido" for r in doc.metadados["anexos"])


def test_probe_png_grande_truncado_nao_derruba(tmp_path):
    png = _png_tamanho(400, 400)
    email = _eml()
    email.add_attachment(png[: len(png) // 2], maintype="image", subtype="png", filename="cortado.png")
    doc = _ler(tmp_path, bytes(email))
    assert doc.status in ("ok", "parcial"), (doc.status, doc.motivo)


def test_probe_rfc822_vazio_nao_derruba(tmp_path):
    bruto = (
        "From: remetente@exemplo.com\n"
        "Subject: Assunto fictício\n"
        f"Date: {DATA}\n"
        'Content-Type: multipart/mixed; boundary="B"\n'
        "\n"
        "--B\n"
        "Content-Type: text/plain; charset=utf-8\n"
        "\n"
        "Corpo fictício\n"
        "--B\n"
        "Content-Type: message/rfc822\n"
        "\n"
        "--B--\n"
    ).encode("utf-8")
    doc = _ler(tmp_path, bruto)
    assert doc.status in ("ok", "parcial"), (doc.status, doc.motivo)
    assert "Corpo fictício" in doc.paginas[0].texto


def test_probe_falha_de_escrita_em_um_anexo_nao_derruba_o_email(tmp_path, monkeypatch):
    original = Path.write_bytes

    def falha(self, dados):
        if self.name.startswith("anexo_001"):
            raise OSError(28, "sem espaço fictício")
        return original(self, dados)

    email = _eml(corpo="Corpo principal fictício")
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="a.pdf")
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="b.pdf")
    arq = _gravar(tmp_path, "m.eml", bytes(email))
    monkeypatch.setattr(Path, "write_bytes", falha)
    doc = ler_email(arq, ConfigLeituraPdf())
    assert doc.status != "nao_lido", (doc.status, doc.motivo)
    assert any(p.subdocumento == "b.pdf" for p in doc.paginas)
