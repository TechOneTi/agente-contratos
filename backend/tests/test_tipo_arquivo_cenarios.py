import io
import sqlite3
import warnings
import zipfile
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app import db as db_mod
from app.ai.prompt import montar_mensagem
from app.ai.analisar import analisar_contrato
from app.config import Settings
from app.db import init_db, sessao
from app.jobs.carga_contratos import _remover_documentos_antigos
from app.jobs.gerenciador import Progresso
from app.dados import apagar_contrato
from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.tipo import BYTES_INICIO, TIPOS_REAIS, detectar_tipo
from app.models import Anexo, Contrato, PaginaAnexo
from app.pdf_text import STATUS_PARCIAL
from app.ai import analisar as modulo
from sqlalchemy import inspect


def zip_bytes(entradas: dict[str, bytes], comentario: bytes = b"") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nome, dados in entradas.items():
            zf.writestr(nome, dados)
        zf.comment = comentario
    return buf.getvalue()


DOCX = {"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w>sintetico</w>"}
ODT = {"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": b"<x/>"}


def test_odt_com_offset_do_diretorio_corrompido_nao_levanta_excecao(tmp_path):
    base = bytearray(zip_bytes(ODT))
    base[len(base) - 22 + 16] = 0x7F
    caminho = tmp_path / "corrompido.odt"
    caminho.write_bytes(bytes(base))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert detectar_tipo(caminho) == "zip"


@pytest.mark.parametrize("entradas", [DOCX, ODT], ids=["docx", "odt"])
def test_zip_com_eocd_adulterado_nunca_levanta_excecao(tmp_path, entradas):
    base = zip_bytes(entradas)
    inicio_eocd = len(base) - 22
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for pos in range(inicio_eocd, len(base)):
            for valor in (0x00, 0x01, 0x7F, 0x80, 0xFF):
                dados = bytearray(base)
                dados[pos] = valor
                caminho = tmp_path / f"adulterado-{pos}-{valor}.zip"
                caminho.write_bytes(bytes(dados))
                resultado = detectar_tipo(caminho)
                assert resultado in TIPOS_REAIS, (pos, valor, resultado)


def test_docx_com_comentario_de_64k_continua_docx(tmp_path):
    caminho = tmp_path / "comentario.docx"
    caminho.write_bytes(zip_bytes(DOCX, comentario=b"c" * 65535))
    assert detectar_tipo(caminho) == "docx"


def test_diretorio_no_lugar_do_arquivo_propaga_oserror(tmp_path):
    with pytest.raises(OSError):
        detectar_tipo(tmp_path)


def test_eml_com_cabecalho_cortado_no_limite_de_leitura_ainda_e_eml(tmp_path):
    prefixo = b"From: remetente@exemplo.test\r\nDate: Mon, 30 Nov 2026 10:00:00 +0000\r\nX-Preenchimento: "
    enchimento = BYTES_INICIO - 2 - len(prefixo) - 2
    dados = prefixo + b"a" * enchimento + b"\r\nSubject: oi\r\n\r\ncorpo sintetico\r\n"
    assert dados.index(b"Subject") == BYTES_INICIO - 2
    caminho = tmp_path / "cabecalho-longo.eml"
    caminho.write_bytes(dados)
    assert detectar_tipo(caminho) == "eml"


def test_eml_com_cabecalho_cortado_no_meio_do_valor_continua_eml(tmp_path):
    prefixo = b"From: remetente@exemplo.test\r\nSubject: oi\r\nX-Preenchimento: "
    dados = prefixo + b"a" * (BYTES_INICIO * 2)
    caminho = tmp_path / "corte-no-valor.eml"
    caminho.write_bytes(dados)
    assert detectar_tipo(caminho) == "eml"


def test_arquivo_de_um_byte_e_texto(tmp_path):
    caminho = tmp_path / "um.txt"
    caminho.write_bytes(b"a")
    assert detectar_tipo(caminho) == "texto"


def test_truncado_pela_metade_do_png_nao_e_png(tmp_path):
    caminho = tmp_path / "cortado.png"
    caminho.write_bytes(b"\x89PNG")
    assert detectar_tipo(caminho) != "png"


def test_status_parcial_exige_motivo_nao_vazio_de_espacos():
    with pytest.raises(ValidationError) as erro:
        DocumentoLido(tipo_real="pdf", status="parcial", motivo="   ", paginas=[PaginaLida(numero=1, origem="nativo", texto="x")])
    assert "status 'parcial' exige o motivo" in str(erro.value)


def test_confianca_negativa_e_recusada():
    with pytest.raises(ValidationError):
        PaginaLida(numero=1, origem="ocr", texto="x", confianca_ocr=-0.1)


def test_nao_lido_com_paginas_e_motivo_e_aceito():
    doc = DocumentoLido(tipo_real="pdf", status="nao_lido", motivo="protegido", paginas=[PaginaLida(numero=1, origem="nativo", texto="x")])
    assert len(doc.paginas) == 1


def _popular(db_file, com_paginas: bool) -> None:
    init_db(db_file)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="A-1", supplier="F1", amount=Decimal("1.00")))
        s.add(Contrato(agreement_header_id=2, agreement_number="A-2", supplier="F2", amount=Decimal("1.00"),
                       origem="contrato"))
        s.flush()
        s.add(Anexo(attached_document_id=11, agreement_header_id=1, file_name="x.pdf", datatype_code="FILE",
                    texto_status="ok", texto_extraido="Texto sintético."))
        s.add(Anexo(attached_document_id=12, agreement_header_id=1, file_name="y.pdf", datatype_code="FILE",
                    texto_status="erro"))
        s.add(Anexo(attached_document_id=13, agreement_header_id=2, file_name="z.pdf", datatype_code="FILE",
                    texto_status="ok", texto_extraido="Outro sintético."))
        s.flush()
        if com_paginas:
            s.add(PaginaAnexo(attached_document_id=11, numero=1, origem="nativo", texto="um", caracteres=2))
            s.add(PaginaAnexo(attached_document_id=11, numero=2, origem="ocr", texto="dois", caracteres=4,
                              confianca_ocr=55.0, alertas='["baixa_confianca"]'))
            s.add(PaginaAnexo(attached_document_id=13, numero=1, origem="nativo", texto="tres", caracteres=4))
    db_mod._engine.dispose()


def _contar_paginas(db_file) -> dict:
    con = sqlite3.connect(db_file)
    try:
        return dict(con.execute("SELECT attached_document_id, COUNT(*) FROM paginas_anexo GROUP BY 1").fetchall())
    finally:
        con.close()


def test_migracao_com_paginas_gravadas_mantem_paginas(tmp_path):
    db_file = tmp_path / "migracao" / "contratos.db"
    _popular(db_file, com_paginas=True)
    con = sqlite3.connect(db_file)
    for coluna in ["tipo_real", "hash_sha256", "leitura_origem", "leitura_motivo", "leitura_versao",
                   "paginas_ocr", "paginas_baixa_confianca", "confianca_ocr_media", "duplicado_de"]:
        con.execute(f"ALTER TABLE anexos DROP COLUMN {coluna}")
    con.commit()
    con.close()
    antes = _contar_paginas(db_file)
    assert antes == {11: 2, 13: 1}

    init_db(db_file)
    colunas = {c["name"] for c in inspect(db_mod._engine).get_columns("anexos")}
    assert "leitura_origem" in colunas and "duplicado_de" in colunas
    assert _contar_paginas(db_file) == antes

    with sessao() as s:
        s.delete(s.get(Anexo, 11))
    db_mod._engine.dispose()
    assert _contar_paginas(db_file) == {13: 1}


def test_apagar_contrato_real_apaga_paginas(tmp_path, monkeypatch):
    db_file = tmp_path / "apagar" / "contratos.db"
    _popular(db_file, com_paginas=True)
    init_db(db_file)
    monkeypatch.setattr("app.dados.anonimizar_logs", lambda termos: 0)
    apagar_contrato(1, tmp_path / "pdfs")
    db_mod._engine.dispose()
    assert _contar_paginas(db_file) == {13: 1}


def test_remover_documentos_antigos_real_apaga_paginas(tmp_path):
    db_file = tmp_path / "carga" / "contratos.db"
    _popular(db_file, com_paginas=True)
    init_db(db_file)
    removidos = _remover_documentos_antigos(Progresso(0), 1, set(), tmp_path / "pdfs")
    db_mod._engine.dispose()
    assert removidos == 2
    assert _contar_paginas(db_file) == {13: 1}


def test_parcial_chega_ao_texto_da_mensagem_da_ia():
    anexos = [
        {"file_name": "parcial.pdf", "data": None, "texto": "TRECHO_PARCIAL_UNICO_91827", "texto_status": STATUS_PARCIAL},
        {"file_name": "erro.pdf", "data": None, "texto": "", "texto_status": "erro"},
    ]
    contrato = {"agreement_number": "C-1", "agreement_header_id": 1}
    mensagem, _, _ = montar_mensagem(contrato, anexos, 100_000)
    assert "TRECHO_PARCIAL_UNICO_91827" in mensagem
    assert "NÃO LIDO" in mensagem


CONTRATO = {"agreement_header_id": 1, "agreement_number": "C-1", "supplier": "F", "procurement_bu": "BU",
            "description": "d", "start_date": "2025-01-01", "end_date": "2026-12-10"}


@pytest.fixture
def ia_mock(monkeypatch, tmp_path):
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0,
                       claude_config_dir=str(tmp_path / "claude-login"))
    monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
    return ajustes


def test_aviso_de_parcial_tem_texto_exato(ia_mock):
    anexos = [{"file_name": "contrato.pdf", "data": None, "texto": "Texto sintético com sigilo.", "texto_status": STATUS_PARCIAL}]
    r = analisar_contrato(CONTRATO, anexos)
    assert "1 anexo lido parcialmente: contrato.pdf" in r["avisos"]


def test_parcial_e_erro_geram_os_dois_avisos(ia_mock):
    anexos = [
        {"file_name": "a.pdf", "data": None, "texto": "Texto sintético.", "texto_status": STATUS_PARCIAL},
        {"file_name": "b.pdf", "data": None, "texto": "", "texto_status": "erro"},
    ]
    r = analisar_contrato(CONTRATO, anexos)
    assert any("anexo não lido: b.pdf (erro)" in a for a in r["avisos"]), r["avisos"]
    assert any("1 anexo lido parcialmente: a.pdf" in a for a in r["avisos"]), r["avisos"]
    assert r["ia_chamada"] is True
    assert r["precisa_revisao"] is True
