import io
import struct
import warnings
import zipfile

import pytest

from app.leitura import tipo as mod
from app.leitura.tipo import BYTES_INICIO, TIPOS_REAIS, detectar_tipo, divergencias_tipo

OLE2 = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 504


def zip_bytes(entradas: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for nome, dados in entradas.items():
            zf.writestr(nome, dados)
    return buf.getvalue()


def eocd(entradas: int, cd_size: int = 100) -> bytes:
    return b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, entradas, entradas, cd_size, 0, 0)


def bmp(cabecalho_dib: int = 40) -> bytes:
    return b"BM" + b"\x00" * 12 + cabecalho_dib.to_bytes(4, "little") + b"\x00" * 40


CASOS = [
    ("pdf", "contrato.pdf", b"%PDF-1.4\n1 0 obj\n<< >>\nendobj\n%%EOF", "pdf"),
    ("pdf-com-lixo-antes", "contrato.pdf", b"x" * 300 + b"%PDF-1.7\n%%EOF", "pdf"),
    ("docx", "contrato.docx", zip_bytes({"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w/>"}), "docx"),
    ("xlsx", "planilha.xlsx", zip_bytes({"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<w/>"}), "xlsx"),
    ("pptx", "slides.pptx", zip_bytes({"[Content_Types].xml": b"<Types/>", "ppt/presentation.xml": b"<p/>"}), "pptx"),
    ("odt", "texto.odt", zip_bytes({"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": b"<x/>"}), "odt"),
    ("ods", "planilha.ods", zip_bytes({"mimetype": b"application/vnd.oasis.opendocument.spreadsheet", "content.xml": b"<x/>"}), "ods"),
    ("odp", "slides.odp", zip_bytes({"mimetype": b"application/vnd.oasis.opendocument.presentation"}), "odp"),
    ("zip-comum", "anexos.zip", zip_bytes({"a.txt": b"abc", "b.txt": b"def"}), "zip"),
    ("doc", "contrato.doc", OLE2, "doc"),
    ("xls", "planilha.xls", OLE2, "xls"),
    ("ppt", "slides.ppt", OLE2, "ppt"),
    ("msg", "email.msg", OLE2, "msg"),
    ("ole2-sem-extensao", "arquivo", OLE2, "ole2"),
    ("png", "foto.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 50, "png"),
    ("jpeg", "foto.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 50, "jpeg"),
    ("gif", "foto.gif", b"GIF89a" + b"\x00" * 50, "gif"),
    ("tiff-ii", "scan.tif", b"II*\x00" + b"\x00" * 50, "tiff"),
    ("tiff-mm", "scan.tiff", b"MM\x00*" + b"\x00" * 50, "tiff"),
    ("bmp", "imagem.bmp", bmp(40), "bmp"),
    ("webp", "foto.webp", b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 50, "webp"),
    ("heic", "foto.heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 50, "heic"),
    ("eml", "mensagem.eml", b"From: remetente@exemplo.test\r\nSubject: teste\r\n\r\ncorpo", "eml"),
    ("html", "pagina.html", b"<!DOCTYPE html>\n<html><body>conteudo</body></html>", "html"),
    ("xhtml-com-xml", "pagina.htm", b'<?xml version="1.0"?>\n<html xmlns="http://www.w3.org/1999/xhtml"></html>', "html"),
    ("rtf", "contrato.rtf", b"{\\rtf1\\ansi Texto de exemplo.}", "rtf"),
    ("texto-utf8-acento", "notas.txt", "Prestação de serviços, sem dados reais.".encode("utf-8"), "texto"),
    ("texto-cp1252", "notas.txt", "Prestação de serviços, sem dados reais.".encode("cp1252"), "texto"),
    ("texto-utf16-bom", "notas.txt", "Contrato de exemplo, sem dados reais.".encode("utf-16"), "texto"),
    ("vazio", "vazio.pdf", b"", "vazio"),
    ("desconhecido", "dados.bin", bytes([0, 1, 2, 3, 250, 251, 0, 7]) * 50, "desconhecido"),
]


def gravar(pasta, nome, dados) -> str:
    caminho = pasta / nome
    caminho.write_bytes(dados)
    return caminho


@pytest.mark.parametrize("nome, dados, esperado", [(n, d, e) for _, n, d, e in CASOS], ids=[c[0] for c in CASOS])
def test_tipo_por_assinatura(tmp_path, nome, dados, esperado):
    assert detectar_tipo(gravar(tmp_path, nome, dados)) == esperado


def dados_do_caso(id_caso: str) -> bytes:
    return next(dados for id_, _, dados, _ in CASOS if id_ == id_caso)


def test_extensao_errada_vence_o_conteudo(tmp_path):
    assert detectar_tipo(gravar(tmp_path, "contrato.png", dados_do_caso("pdf"))) == "pdf"
    assert detectar_tipo(gravar(tmp_path, "contrato.pdf", dados_do_caso("png"))) == "png"
    assert detectar_tipo(gravar(tmp_path, "contrato.zip", dados_do_caso("docx"))) == "docx"


def test_ole2_desempate_por_content_type(tmp_path):
    caminho = gravar(tmp_path, "arquivo", OLE2)
    assert detectar_tipo(caminho, content_type="application/vnd.ms-outlook") == "msg"
    assert detectar_tipo(caminho) == "ole2"


def test_ole2_desempate_pelo_nome_informado(tmp_path):
    caminho = gravar(tmp_path, "baixado.bin", OLE2)
    assert detectar_tipo(caminho, nome="Proposta.xls") == "xls"


def test_bm_em_texto_nao_vira_bmp(tmp_path):
    assert detectar_tipo(gravar(tmp_path, "bmw.txt", "BMW Serviços de manutenção de frota.".encode("utf-8"))) == "texto"


def test_eml_exige_dois_cabecalhos(tmp_path):
    so_um = gravar(tmp_path, "um.eml", b"Subject: so um\r\n\r\ncorpo")
    assert detectar_tipo(so_um) == "texto"
    dois = gravar(tmp_path, "dois.eml", b"From: a@exemplo.test\r\nSubject: oi\r\n\r\ncorpo")
    assert detectar_tipo(dois) == "eml"
    mbox = gravar(tmp_path, "mbox.eml", b"From MAILER-DAEMON Sat Jan 1\r\nFrom: a@exemplo.test\r\nSubject: oi\r\n\r\ncorpo")
    assert detectar_tipo(mbox) == "eml"


def test_zip_corrompido_vira_zip(tmp_path):
    assert detectar_tipo(gravar(tmp_path, "ruim.zip", b"PK\x03\x04" + b"lixo" * 100)) == "zip"


@pytest.mark.parametrize("entradas, cd_size", [(60_000, 100), (10, 8 * 1024 * 1024 + 1)])
def test_zip_com_diretorio_grande_nao_abre(tmp_path, monkeypatch, entradas, cd_size):
    def proibido(*a, **k):
        raise AssertionError("o ZIP não deveria ser aberto: diretório grande demais")

    monkeypatch.setattr(zipfile, "ZipFile", proibido)
    dados = b"PK\x03\x04" + b"\x00" * 100 + eocd(entradas, cd_size)
    assert detectar_tipo(gravar(tmp_path, "bomba.zip", dados)) == "zip"


def test_zip_com_entradas_demais_nao_abre(tmp_path, monkeypatch):
    def proibido(*a, **k):
        raise AssertionError("zipfile.ZipFile não deveria ser chamado")

    monkeypatch.setattr(zipfile, "ZipFile", proibido)
    dados = b"PK\x03\x04" + b"\x00" * 100 + eocd(60_000)
    assert detectar_tipo(gravar(tmp_path, "bomba.zip", dados)) == "zip"


def test_le_so_o_comeco(tmp_path, monkeypatch):
    lidos = []
    real_open = open

    class Espiao:
        def __init__(self, arquivo):
            self._arquivo = arquivo

        def read(self, n=-1):
            lidos.append(n)
            return self._arquivo.read(n)

        def __enter__(self):
            self._arquivo.__enter__()
            return self

        def __exit__(self, *exc):
            return self._arquivo.__exit__(*exc)

        def __getattr__(self, nome):
            return getattr(self._arquivo, nome)

    monkeypatch.setattr(mod, "open", lambda *a, **k: Espiao(real_open(*a, **k)), raising=False)
    caminho = tmp_path / "grande.txt"
    caminho.write_bytes(b"Clausula de exemplo sem dados reais.\n" * (5 * 1024 * 1024 // 36))
    assert detectar_tipo(caminho) == "texto"
    assert lidos, "o detector deveria ler o arquivo"
    assert all(0 < n <= BYTES_INICIO for n in lidos), f"leituras fora do limite: {lidos}"


def test_arquivo_inexistente_propaga_oserror(tmp_path):
    with pytest.raises(FileNotFoundError):
        detectar_tipo(tmp_path / "nao-existe.pdf")


def test_todos_os_tipos_devolvidos_estao_em_tipos_reais(tmp_path):
    assert len(TIPOS_REAIS) == 26
    for i, (_, nome, dados, _) in enumerate(CASOS):
        resultado = detectar_tipo(gravar(tmp_path, f"{i}-{nome}", dados))
        assert resultado in TIPOS_REAIS, resultado


@pytest.mark.parametrize("tipo_real, nome, content_type, esperado", [
    ("pdf", "x.png", "image/png", [
        "extensão '.png' indica png, mas o conteúdo é pdf",
        "content-type 'image/png' indica png, mas o conteúdo é pdf",
    ]),
    ("pdf", "x.pdf", "application/pdf", []),
    ("pdf", "x", "application/octet-stream", []),
    ("pdf", "X.PDF", "application/pdf; charset=binary", []),
    ("html", "a.txt", "text/plain", ["content-type 'text/plain' indica texto, mas o conteúdo é html"]),
    ("pdf", None, None, []),
    ("pdf", "x.dat", "binary/octet-stream", []),
])
def test_divergencias(tipo_real, nome, content_type, esperado):
    assert divergencias_tipo(tipo_real, nome, content_type) == esperado


def test_divergencia_nao_traz_conteudo_do_arquivo():
    mensagens = divergencias_tipo("desconhecido", "contrato.pdf", None)
    assert mensagens == ["extensão '.pdf' indica pdf, mas o conteúdo é desconhecido"]
    ambos = divergencias_tipo("desconhecido", "contrato.pdf", "application/pdf")
    assert ambos == [
        "extensão '.pdf' indica pdf, mas o conteúdo é desconhecido",
        "content-type 'application/pdf' indica pdf, mas o conteúdo é desconhecido",
    ]


def test_odt_com_offset_do_diretorio_adulterado_vira_zip(tmp_path):
    base = bytearray(zip_bytes({"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": b"<x/>"}))
    base[len(base) - 22 + 16] = 0x7F
    caminho = gravar(tmp_path, "adulterado.odt", bytes(base))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert detectar_tipo(caminho) == "zip"


def test_erro_de_e_s_dentro_do_zip_vira_zip(tmp_path, monkeypatch):
    caminho = gravar(tmp_path, "valido.odt", zip_bytes({"mimetype": b"application/vnd.oasis.opendocument.text"}))

    def falha(self, nome, *a, **k):
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(zipfile.ZipFile, "open", falha)
    assert detectar_tipo(caminho) == "zip"


def test_erro_de_e_s_na_abertura_do_arquivo_continua_propagando(tmp_path):
    with pytest.raises(OSError):
        detectar_tipo(tmp_path / "pasta-que-nao-existe" / "x.zip")


def test_corte_no_nome_do_terceiro_cabecalho_ainda_e_eml(tmp_path):
    head = b"From: remetente@exemplo.test\r\nSubject: oi\r\n"
    k = BYTES_INICIO - 4 - len(head) - len(b"X-Pad: ")
    dados = head + b"X-Pad: " + b"a" * k + b"\r\nDate: 2020\r\n\r\ncorpo sintetico"
    assert dados.index(b"Date") == BYTES_INICIO - 2
    assert detectar_tipo(gravar(tmp_path, "corte-no-nome.eml", dados)) == "eml"


def test_ultima_linha_completa_no_limite_nao_e_descartada(tmp_path):
    inicio = b"From: remetente@exemplo.test\r\nX-Pad: "
    final = b"\r\nSubject: oi\r\n"
    k = BYTES_INICIO - len(inicio) - len(final)
    dados = inicio + b"a" * k + final + b"\r\ncorpo sintetico"
    assert dados[:BYTES_INICIO].endswith(b"Subject: oi\r\n")
    assert detectar_tipo(gravar(tmp_path, "linha-inteira.eml", dados)) == "eml"


@pytest.mark.parametrize("nome, content_type", [
    ("x.pdf", "application/pdf"),
    ("x.png", None),
    (None, "image/png"),
    ("", None),
])
def test_arquivo_vazio_nao_gera_divergencia(nome, content_type):
    assert divergencias_tipo("vazio", nome, content_type) == []


def test_extensao_com_espaco_no_fim_do_nome_e_reconhecida():
    assert divergencias_tipo("pdf", "contrato.png ", None) == ["extensão '.png' indica png, mas o conteúdo é pdf"]
    assert divergencias_tipo("pdf", "  contrato.pdf\t", None) == []
    assert divergencias_tipo("pdf", "   ", None) == []


def eml_com_corte_no_limite(tmp_path, nome, antes: bytes, cabecalho_com_corte: bytes, depois: bytes) -> str:
    k = BYTES_INICIO - len(antes) - len(b"X-Pad: ") - len(b"\r\n") - len(cabecalho_com_corte)
    assert k >= 0
    dados = antes + b"X-Pad: " + b"a" * k + b"\r\n" + cabecalho_com_corte + depois
    assert dados[:BYTES_INICIO].endswith(cabecalho_com_corte)
    return gravar(tmp_path, nome, dados)


DE = b"From: remetente@exemplo.test\r\n"
DE_E_DATA = DE + b"Date: 2020\r\n"
DE_E_ASSUNTO = DE + b"Subject: oi\r\n"


@pytest.mark.parametrize("antes, corte, depois, esperado", [
    (DE, b"Subject: aaaa", b"aaaa\r\n\r\ncorpo", "eml"),
    (DE, b"Received: from mx.exemplo.test by ", b"xxxx\r\n\r\ncorpo", "eml"),
    (DE, b"Subject:", b" oi\r\n\r\ncorpo", "eml"),
    (DE_E_DATA, b"Su", b"bject: oi\r\n\r\ncorpo", "eml"),
    (DE_E_DATA, b"Subject", b": oi\r\n\r\ncorpo", "eml"),
    (DE_E_ASSUNTO, b"Da", b"te: 2020\r\n\r\ncorpo", "eml"),
    (DE, b"Su", b"bject: oi\r\n\r\ncorpo", "texto"),
], ids=[
    "valor-subject", "valor-received", "dois-pontos-sem-valor", "nome-su-com-date",
    "nome-completo-sem-dois-pontos", "nome-da-com-subject", "nome-su-so-um-tipico",
])
def test_corte_no_cabecalho_segue_a_regra_dos_dois_cabecalhos(tmp_path, antes, corte, depois, esperado):
    caminho = eml_com_corte_no_limite(tmp_path, "corte.eml", antes, corte, depois)
    assert detectar_tipo(caminho) == esperado


def test_arquivo_que_nao_esta_cortado_nao_perde_a_ultima_linha(tmp_path):
    dados = DE_E_DATA + b"Subject"
    assert len(dados) < BYTES_INICIO
    assert detectar_tipo(gravar(tmp_path, "curto.eml", dados)) == "texto"


@pytest.mark.parametrize("nome", ["Proposta.xls", "Proposta.xls ", "  Proposta.xls\t", "Proposta.xls\n"])
def test_nome_com_espaco_desempata_ole2_como_sem_espaco(tmp_path, nome):
    caminho = gravar(tmp_path, "baixado.bin", OLE2)
    assert detectar_tipo(caminho, nome=nome) == "xls"


def test_nome_com_espaco_com_content_type_e_extensao_coerentes(tmp_path):
    caminho = gravar(tmp_path, "baixado.bin", OLE2)
    tipo = detectar_tipo(caminho, nome="Proposta.xls ", content_type="application/vnd.ms-excel")
    assert tipo == "xls"
    assert divergencias_tipo(tipo, "Proposta.xls ", "application/vnd.ms-excel") == []


def test_msg_com_espaco_no_fim_desempata_pela_extensao(tmp_path):
    caminho = gravar(tmp_path, "baixado.bin", OLE2)
    assert detectar_tipo(caminho, nome="Ata.msg ", content_type="application/msword") == "msg"


@pytest.mark.parametrize("cortes", range(1, 8), ids=lambda n: f"nome-{n}-letras")
def test_corte_em_qualquer_letra_do_nome_do_cabecalho_ainda_e_eml(tmp_path, cortes):
    nome = b"Subject"[:cortes]
    caminho = eml_com_corte_no_limite(tmp_path, f"nome-{cortes}.eml", DE_E_DATA, nome, b"Subject: oi\r\n\r\ncorpo"[cortes:])
    assert detectar_tipo(caminho) == "eml"


@pytest.mark.parametrize("tamanho_valor", range(0, 12), ids=lambda n: f"valor-{n}-caracteres")
def test_corte_em_qualquer_ponto_do_valor_do_segundo_cabecalho_e_eml(tmp_path, tamanho_valor):
    linha = b"Subject: " + b"valor-longo-x" * 2 + b"\r\n\r\ncorpo"
    corte = b"Subject: " + linha[len(b"Subject: "):len(b"Subject: ") + tamanho_valor]
    caminho = eml_com_corte_no_limite(tmp_path, f"valor-{tamanho_valor}.eml", DE, corte, linha[len(corte):])
    assert detectar_tipo(caminho) == "eml"
