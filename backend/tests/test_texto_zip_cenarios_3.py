from __future__ import annotations

import io
import zipfile
from email.message import EmailMessage
from pathlib import Path

from app.leitura.arquivo_zip import ler_zip
from app.leitura.email import ler_email
from app.leitura.office import ler_office
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import ler_isolado
from app.leitura.zip_seguro import MB
from tests import office_sinteticos as off

DATA = "Tue, 01 Dec 2026 10:00:00 +0000"
MIME_DOCX = ("application", "vnd.openxmlformats-officedocument.wordprocessingml.document")


def _cfg(**kwargs) -> ConfigLeituraPdf:
    return ConfigLeituraPdf(**kwargs)


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _docx(n: int) -> bytes:
    return off.docx_bytes(off.par("a" * n))


def _tamanho_document_xml(n: int) -> int:
    return len(off.documento_xml(off.par("a" * n)).encode("utf-8"))


def _zip(entradas: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nome, dados in entradas:
            zf.writestr(nome, dados)
    return buf.getvalue()


def _eml(*anexos: tuple[str, bytes, str, str]) -> bytes:
    mensagem = EmailMessage()
    mensagem["From"] = "origem@exemplo.invalid"
    mensagem["To"] = "destino@exemplo.invalid"
    mensagem["Subject"] = "Assunto fictício"
    mensagem["Date"] = DATA
    mensagem.set_content("Corpo fictício.")
    for nome, dados, maintype, subtype in anexos:
        mensagem.add_attachment(dados, maintype=maintype, subtype=subtype, filename=nome)
    return bytes(mensagem)


def _por_nome(doc, chave: str) -> dict:
    return {registro["nome"]: registro for registro in doc.metadados[chave]}


def test_office_restante_exato_aceita_e_um_byte_a_menos_recusa(tmp_path):
    arq = _gravar(tmp_path, "contrato.docx", _docx(5000))
    with zipfile.ZipFile(arq) as zf:
        declarado = sum(info.file_size for info in zf.infolist())
    aceito = ler_office(arq, _cfg(zip_bytes_restantes=declarado))
    assert aceito.status == "ok", aceito.motivo
    recusado = ler_office(arq, _cfg(zip_bytes_restantes=declarado - 1))
    assert recusado.status == "nao_lido"
    assert recusado.motivo.startswith("zip_grande_demais")
    assert recusado.metadados["bytes_descompactados"] == 0


def test_office_com_restante_zero_recusa_docx_xlsx_e_pptx(tmp_path):
    arquivos = {
        "a.docx": _docx(100),
        "a.xlsx": off.xlsx_bytes([("Dados", [["Texto fictício", 1]])]),
        "a.pptx": off.pptx_bytes([{"formas": off._sp_texto("Texto fictício."), "oculto": False, "notas": None}]),
    }
    for nome, dados in arquivos.items():
        doc = ler_office(_gravar(tmp_path, nome, dados), _cfg(zip_bytes_restantes=0))
        assert doc.status == "nao_lido", nome
        assert doc.motivo.startswith("zip_grande_demais"), (nome, doc.motivo)
        assert doc.metadados["bytes_descompactados"] == 0, nome


def test_zip_com_orcamento_quase_zerado_recusa_o_docx(tmp_path):
    def stored(nome: str, dados: bytes) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr(nome, dados)
        return buf.getvalue()

    cabecalho = len(stored("grande.txt", b""))
    tamanho = (MB - cabecalho) // 2
    interno = stored("grande.txt", b"x" * tamanho)
    assert len(interno) == cabecalho + tamanho
    arq = _gravar(tmp_path, "pai.zip", _zip([("interno.zip", interno), ("contrato.docx", _docx(100))]))
    doc = ler_zip(arq, _cfg(zip_max_mb=1))
    entradas = _por_nome(doc, "entradas")
    assert entradas["interno.zip > grande.txt"]["status"] == "ok", entradas
    assert "contrato.docx" not in entradas
    assert any(item["nome"] == "contrato.docx" and item["motivo"].startswith("limite_de_bytes")
               for item in doc.metadados["excedentes"]), doc.metadados["excedentes"]
    assert doc.status == "parcial"
    assert MB - 1 <= doc.metadados["bytes_descompactados"] <= MB


def test_docx_em_zip_interno_gasta_o_orcamento_do_zip_pai(tmp_path):
    interno = _zip([("a.docx", _docx(600_000))])
    arq = _gravar(tmp_path, "pai.zip", _zip([("interno.zip", interno), ("b.docx", _docx(600_000))]))
    doc = ler_zip(arq, _cfg(zip_max_mb=1))
    entradas = _por_nome(doc, "entradas")
    assert entradas["interno.zip > a.docx"]["status"] == "ok", entradas
    assert entradas["b.docx"]["status"] == "nao_lido"
    assert entradas["b.docx"]["motivo"].startswith("zip_grande_demais")
    assert doc.status == "parcial"
    assert doc.metadados["bytes_descompactados"] <= MB


def test_docx_dentro_de_eml_dentro_de_zip_gasta_o_que_sobrou(tmp_path):
    def eml_com_docx(n: int) -> bytes:
        return _eml(("contrato.docx", _docx(n), *MIME_DOCX))

    arq = _gravar(tmp_path, "pai_1.zip", _zip([
        ("a.txt", b"x" * 600_000),
        ("mensagem.eml", eml_com_docx(600_000)),
    ]))
    doc = ler_zip(arq, _cfg(zip_max_mb=1))
    entradas = _por_nome(doc, "entradas")
    assert entradas["a.txt"]["status"] == "ok"
    assert entradas["mensagem.eml"]["status"] == "parcial", entradas["mensagem.eml"]
    assert "zip_grande_demais" in entradas["mensagem.eml"]["motivo"], entradas["mensagem.eml"]
    assert not any("contrato.docx" in pagina.subdocumento for pagina in doc.paginas)
    assert doc.status == "parcial"
    assert doc.metadados["bytes_descompactados"] <= MB

    arq2 = _gravar(tmp_path, "pai_2.zip", _zip([
        ("a.txt", b"x" * 600_000),
        ("mensagem.eml", eml_com_docx(300_000)),
    ]))
    doc2 = ler_zip(arq2, _cfg(zip_max_mb=1))
    assert doc2.status == "ok", doc2.motivo
    assert any("contrato.docx" in pagina.subdocumento for pagina in doc2.paginas)


def test_eml_de_fora_com_zip_de_docx_recusa_o_docx_direto_seguinte(tmp_path):
    pacote = _zip([("um.docx", _docx(600_000)), ("dois.docx", _docx(600_000))])
    arq = _gravar(tmp_path, "mensagem.eml", _eml(
        ("pacote.zip", pacote, "application", "zip"),
        ("direto.docx", _docx(600_000), *MIME_DOCX),
    ))
    doc = ler_email(arq, _cfg(zip_max_mb=1))
    anexos = _por_nome(doc, "anexos")
    assert anexos["pacote.zip"]["status"] == "parcial", anexos["pacote.zip"]
    assert anexos["direto.docx"]["status"] == "nao_lido", anexos["direto.docx"]
    assert anexos["direto.docx"]["motivo"].startswith("zip_grande_demais")
    assert doc.status == "parcial"
    assert 600_000 <= doc.metadados["bytes_descompactados"] <= MB


def test_docx_direto_no_eml_informa_o_bytes_exatos_e_recusa_o_que_nao_cabe(tmp_path):
    arq = _gravar(tmp_path, "mensagem.eml", _eml(
        ("a.docx", _docx(300_000), *MIME_DOCX),
        ("b.docx", _docx(200_000), *MIME_DOCX),
        ("c.docx", _docx(600_000), *MIME_DOCX),
    ))
    doc = ler_email(arq, _cfg(zip_max_mb=1))
    anexos = _por_nome(doc, "anexos")
    assert anexos["a.docx"]["status"] == "ok", anexos["a.docx"]
    assert anexos["b.docx"]["status"] == "ok", anexos["b.docx"]
    assert anexos["c.docx"]["status"] == "nao_lido"
    esperado = _tamanho_document_xml(300_000) + _tamanho_document_xml(200_000)
    assert doc.metadados["bytes_descompactados"] == esperado
    assert doc.status == "parcial"


def test_office_corrompido_no_meio_do_zip_deixa_o_pai_parcial(tmp_path):
    dtd = (
        '<?xml version="1.0"?><!DOCTYPE w:document [<!ENTITY x "y">]>'
        f'<w:document xmlns:w="{off.NS_W}"><w:body><w:p><w:r><w:t>&x;</w:t></w:r></w:p></w:body></w:document>'
    )
    docx_dtd = off.zip_bytes({"[Content_Types].xml": off._content_types(), "word/document.xml": dtd})
    docx_quebrado = off.zip_bytes({
        "[Content_Types].xml": off._content_types(),
        "word/document.xml": "<w:document><w:body>",
    })
    arq = _gravar(tmp_path, "pai.zip", _zip([
        ("bom.docx", _docx(200)),
        ("dtd.docx", docx_dtd),
        ("quebrado.docx", docx_quebrado),
        ("nota.txt", "Texto fictício."),
    ]))
    doc = ler_zip(arq, _cfg(zip_max_mb=1))
    entradas = _por_nome(doc, "entradas")
    assert entradas["bom.docx"]["status"] == "ok", entradas["bom.docx"]
    assert entradas["dtd.docx"]["status"] == "nao_lido"
    assert entradas["dtd.docx"]["motivo"].startswith("xml_proibido"), entradas["dtd.docx"]
    assert entradas["quebrado.docx"]["status"] == "nao_lido"
    assert entradas["quebrado.docx"]["motivo"].startswith("xml_invalido"), entradas["quebrado.docx"]
    assert entradas["nota.txt"]["status"] == "ok"
    assert doc.status == "parcial"
    subdocumentos = [pagina.subdocumento for pagina in doc.paginas]
    assert any(s.startswith("bom.docx") for s in subdocumentos)
    assert any(s.startswith("nota.txt") for s in subdocumentos)
    assert doc.metadados["bytes_descompactados"] >= _tamanho_document_xml(200)


def test_processo_isolado_docx_informa_bytes_mesmo_recusado(tmp_path):
    arq = _gravar(tmp_path, "contrato.docx", _docx(5000))
    recusado = ler_isolado(arq, _cfg(zip_bytes_restantes=10), tipo="docx")
    assert recusado.status == "nao_lido"
    assert recusado.motivo.startswith("zip_grande_demais")
    assert recusado.metadados.get("bytes_descompactados") == 0
    aceito = ler_isolado(arq, _cfg(), tipo="docx")
    assert aceito.status == "ok", aceito.motivo
    assert aceito.metadados["bytes_descompactados"] == _tamanho_document_xml(5000)


def test_subdocumento_office_com_acento_e_caminho_saneado(tmp_path):
    arq = _gravar(tmp_path, "pai.zip", _zip([
        ("Contratos Ação/Aditivo 1.docx", _docx(50)),
        ("../../fora_r3.docx", _docx(50)),
    ]))
    doc = ler_zip(arq, _cfg(zip_max_mb=1))
    assert doc.status == "ok", doc.motivo
    subdocumentos = [pagina.subdocumento for pagina in doc.paginas]
    assert "Contratos Ação/Aditivo 1.docx > parte 1" in subdocumentos, subdocumentos
    assert all(".." not in s for s in subdocumentos), subdocumentos
    assert not (tmp_path.parent / "fora_r3.docx").exists()


def test_arquivo_falso_com_cara_de_docx_no_zip_nao_derruba_o_zip(tmp_path):
    falso = b"PK\x03\x04" + b"\x00" * 40 + b"lixo sintetico"
    arq = _gravar(tmp_path, "pai.zip", _zip([("falso.docx", falso), ("nota.txt", "Texto fictício.")]))
    doc = ler_zip(arq, _cfg(zip_max_mb=1))
    entradas = _por_nome(doc, "entradas")
    assert entradas["falso.docx"]["status"] == "nao_lido", entradas["falso.docx"]
    assert entradas["nota.txt"]["status"] == "ok"
    assert doc.status == "parcial"
