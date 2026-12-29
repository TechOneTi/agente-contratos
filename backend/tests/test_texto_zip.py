from __future__ import annotations

import csv
import io
import json
import struct
import tempfile
import warnings
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest

from app.leitura import arquivo_zip as modulo_zip
from app.leitura import processo
from app.leitura import texto as texto_mod
from app.leitura.email import ler_email
from app.leitura.local import LEITORES_LOCAIS, ler_local
from app.leitura.office import ler_office
from app.leitura.modelo import DocumentoLido
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import ler_isolado
from app.leitura.texto import RtfInvalido, decodificar_texto, ler_texto, rtf_para_texto
from app.leitura.arquivo_zip import caminho_interno_seguro, ler_zip
from app.leitura.zip_seguro import MB, ler_entrada, orcamento_restante
from tests import office_sinteticos as off
from tests import pdfs_sinteticos as sint

DATA = "Tue, 01 Dec 2026 10:00:00 +0000"
OLE2 = bytes.fromhex("D0CF11E0A1B11AE1")


def _gravar(tmp_path: Path, nome: str, dados: bytes | str) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados.encode("utf-8") if isinstance(dados, str) else dados)
    return arq


def _config(**kwargs) -> ConfigLeituraPdf:
    return ConfigLeituraPdf(**kwargs)


def _zip_com_entradas(entradas: dict[str, bytes | str], ordem: list[str] | None = None) -> bytes:
    return off.zip_bytes(entradas, ordem)


def _marcar_cifrada(dados: bytes, nome: str) -> bytes:
    bruto = bytearray(dados)
    alvo = nome.encode("utf-8")
    pos = bruto.find(b"PK\x03\x04")
    while pos >= 0:
        tamanho = struct.unpack_from("<H", bruto, pos + 26)[0]
        if bytes(bruto[pos + 30:pos + 30 + tamanho]) == alvo:
            bruto[pos + 6] |= 1
            break
        pos = bruto.find(b"PK\x03\x04", pos + 4)
    pos = bruto.find(b"PK\x01\x02")
    while pos >= 0:
        tamanho = struct.unpack_from("<H", bruto, pos + 28)[0]
        if bytes(bruto[pos + 46:pos + 46 + tamanho]) == alvo:
            bruto[pos + 8] |= 1
            break
        pos = bruto.find(b"PK\x01\x02", pos + 4)
    return bytes(bruto)


def _cadeia_zips(niveis: int) -> bytes:
    atual: bytes | None = None
    for nivel in reversed(range(niveis)):
        entradas: dict[str, bytes | str] = {f"nivel{nivel}.txt": f"Texto fictício do nível {nivel}."}
        if atual is not None:
            entradas[f"z{nivel + 1}.zip"] = atual
        atual = _zip_com_entradas(entradas, list(entradas))
    assert atual is not None
    return atual


def _eml_base() -> EmailMessage:
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = "Assunto fictício"
    email.set_content("Corpo fictício.")
    return email


def test_txt_utf8_cp1252_latin1_utf16(tmp_path):
    frase = "CLÁUSULA PRIMEIRA fictícia"
    casos = {
        "utf8.txt": (frase.encode("utf-8"), "utf-8"),
        "cp1252.txt": (frase.encode("cp1252"), "cp1252"),
        "latin1.txt": (b"CL\xc1USULA PRIMEIRA fict\xedcia\x81", "latin-1"),
        "utf16.txt": (frase.encode("utf-16"), "utf-16"),
    }
    for nome, (dados, esperada) in casos.items():
        doc = ler_texto(_gravar(tmp_path, nome, dados), _config())
        assert doc.status == "ok", (nome, doc.motivo)
        assert doc.tipo_real == "texto"
        assert doc.metadados["codificacao"] == esperada, nome
        texto = doc.paginas[0].texto
        assert "CLÁUSULA PRIMEIRA" in texto, nome
        assert "fictícia" in texto, nome
        assert "\x81" not in texto


def test_txt_bom_utf8_sai_sem_o_bom(tmp_path):
    doc = ler_texto(_gravar(tmp_path, "bom.txt", b"\xef\xbb\xbfCL\xc3\x81USULA fict\xc3\xadcia"), _config())
    assert doc.metadados["codificacao"] == "utf-8"
    assert doc.paginas[0].texto == "CLÁUSULA fictícia"


def test_txt_longo_em_partes(tmp_path):
    texto = ("cláusula fictícia de exemplo " * 300)[:7000]
    doc = ler_texto(_gravar(tmp_path, "longo.txt", texto), _config())
    assert doc.status == "ok"
    assert len(doc.paginas) == 3
    assert {pagina.origem for pagina in doc.paginas} == {"texto"}
    assert [pagina.subdocumento for pagina in doc.paginas] == ["parte 1", "parte 2", "parte 3"]
    assert all(len(pagina.texto) <= 3000 for pagina in doc.paginas)


def test_txt_truncado(tmp_path, monkeypatch):
    monkeypatch.setattr(texto_mod, "MAX_BYTES_TEXTO", 100)
    arq = _gravar(tmp_path, "grande.txt", "parágrafo fictício " * 40)
    doc = ler_texto(arq, _config())
    assert doc.status == "parcial"
    assert doc.motivo == "texto_truncado (100 bytes)"
    assert "texto_truncado" in doc.paginas[-1].alertas
    assert all("texto_truncado" not in pagina.alertas for pagina in doc.paginas[:-1])


def test_txt_truncado_nao_quebra_caractere_utf8(tmp_path, monkeypatch):
    monkeypatch.setattr(texto_mod, "MAX_BYTES_TEXTO", 3)
    doc = ler_texto(_gravar(tmp_path, "corte.txt", "CLÁUSULA"), _config())
    assert doc.status == "parcial"
    assert doc.metadados["codificacao"] == "utf-8"
    assert doc.paginas[0].texto == "CL"


def test_txt_vazio_ou_so_espacos(tmp_path):
    vazio = ler_local(_gravar(tmp_path, "vazio.txt", b""), _config())
    assert vazio.status == "nao_lido"
    assert vazio.motivo == "arquivo_vazio"
    espacos = ler_texto(_gravar(tmp_path, "espacos.txt", "   \n\t  \r\n "), _config())
    assert espacos.status == "nao_lido"
    assert espacos.motivo == "sem_texto"
    assert espacos.paginas == []


def test_html_para_texto_no_leitor(tmp_path):
    html = (
        "<html><head><title>Título fictício</title><style>p{color:red}</style></head><body>"
        "<script>var segredo = 1;</script>"
        "<p>Texto visível fictício.</p>\n<p>Segunda linha\nquebrada.</p>"
        "</body></html>"
    )
    doc = ler_texto(_gravar(tmp_path, "pagina.html", html), _config())
    assert doc.status == "ok"
    assert doc.tipo_real == "html"
    texto = doc.paginas[0].texto
    assert "Texto visível fictício." in texto
    assert "Segunda linha quebrada." in texto
    assert "segredo" not in texto
    assert "color" not in texto
    assert "Título fictício" not in texto


def test_csv_ponto_e_virgula_e_virgula_e_tsv(tmp_path):
    cabecalho = ["Item", "Descrição", "Valor"]
    linhas = [["1", "Serviço fictício", "100"], ["2", "Outro item", "200"]]
    casos = {
        "pontoevirgula.csv": (";", ";"),
        "virgula.csv": (",", ","),
        "tabulacao.tsv": ("\t", "\t"),
    }
    for nome, (separador, esperado) in casos.items():
        corpo = "\n".join(separador.join(linha) for linha in [cabecalho, *linhas]) + "\n"
        doc = ler_texto(_gravar(tmp_path, nome, corpo), _config())
        assert doc.status == "ok", (nome, doc.motivo)
        assert doc.tipo_real == "texto"
        texto = doc.paginas[0].texto
        assert "1 | Serviço fictício | 100" in texto, nome
        assert "2 | Outro item | 200" in texto, nome
        assert doc.metadados["delimitador"] == esperado, nome
        assert not csv_invalido(doc)


def csv_invalido(doc: DocumentoLido) -> bool:
    return any("csv_invalido" in pagina.alertas for pagina in doc.paginas)


def test_csv_celulas_com_espacos_e_vazias_no_fim(tmp_path):
    corpo = "  nome   fictício ;valor\n\nx ;  y  ;;\n"
    doc = ler_texto(_gravar(tmp_path, "sujo.csv", corpo), _config())
    assert doc.paginas[0].texto == "nome fictício | valor\nx | y"


def test_csv_invalido_cai_para_texto(tmp_path, monkeypatch):
    def leitor_quebrado(*args, **kwargs):
        raise csv.Error("erro forçado pelo teste")

    monkeypatch.setattr(texto_mod.csv, "reader", leitor_quebrado)
    corpo = "Item;Descrição\n1;Serviço fictício\n"
    doc = ler_texto(_gravar(tmp_path, "quebrado.csv", corpo), _config())
    assert doc.status == "ok"
    assert csv_invalido(doc)
    assert "Item;Descrição" in doc.paginas[0].texto


RTF_SIMPLES = (
    r"{\rtf1\ansi\ansicpg1252{\fonttbl{\f0 Arial;}}{\*\generator Gerador Exemplo;}"
    r"\f0\fs24 CL\'c1USULA PRIMEIRA\par Pre\u231?\'e3o fict\'edcia.\par}"
)


def test_rtf_simples(tmp_path):
    assert rtf_para_texto(RTF_SIMPLES).strip() == "CLÁUSULA PRIMEIRA\nPreção fictícia."
    doc = ler_texto(_gravar(tmp_path, "contrato.rtf", RTF_SIMPLES), _config())
    assert doc.status == "ok"
    assert doc.tipo_real == "rtf"
    texto = doc.paginas[0].texto
    assert "Arial" not in texto
    assert "Gerador" not in texto
    assert "CLÁUSULA PRIMEIRA" in texto


def test_rtf_tabela_e_tab():
    rtf = r"{\rtf1\ansi Item\tab Valor\par\trowd Linha\'20um\cell Dois\cell\row Segunda\cell Terceira\cell\row}"
    texto = rtf_para_texto(rtf).strip()
    assert texto.splitlines() == ["Item\tValor", "Linha um | Dois", "Segunda | Terceira"]


def test_rtf_profundidade(tmp_path):
    arq = _gravar(tmp_path, "fundo.rtf", b"{\\rtf1 " + b"{" * 1000)
    doc = ler_texto(arq, _config())
    assert doc.status == "nao_lido"
    assert doc.motivo == "rtf_invalido (profundidade)"
    with pytest.raises(RtfInvalido):
        rtf_para_texto("{" * 1000)


def test_rtf_controles_e_destinos():
    assert rtf_para_texto(r"a\~b\-c\_d") == "a bc-d"
    assert rtf_para_texto(r"\{ \} \\") == "{ } \\"
    assert rtf_para_texto(r"{\*\foo bar}ok") == "ok"
    assert rtf_para_texto(r"{\rtf1{\header Cabeçalho fictício\par}Corpo\par}").startswith("Cabeçalho fictício")
    assert rtf_para_texto(r"{\rtf1\uc2\u8364xyz}") == "€z"


def test_decodificar_texto_truncado_e_bom_utf16():
    assert decodificar_texto("á".encode("utf-8")[:1], truncado=True) == ("", "utf-8")
    assert decodificar_texto("ok".encode("utf-16"))[0] == "ok"


def test_zip_entradas_viram_subdocumentos(tmp_path):
    arq = _gravar(
        tmp_path,
        "pacote.zip",
        _zip_com_entradas(
            {
                "contrato.pdf": sint.pdf_texto(),
                "notas/anexo.txt": "Anexo fictício em texto.",
                "proposta.docx": off.docx_bytes(off.par("Parágrafo fictício da proposta.")),
            },
            ["contrato.pdf", "notas/anexo.txt", "proposta.docx"],
        ),
    )
    doc = ler_zip(arq, _config())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "zip"
    subdocumentos = [pagina.subdocumento for pagina in doc.paginas]
    assert subdocumentos[0] == "contrato.pdf"
    assert "notas/anexo.txt > parte 1" in subdocumentos
    assert "proposta.docx > parte 1" in subdocumentos
    assert [pagina.numero for pagina in doc.paginas] == list(range(1, len(doc.paginas) + 1))
    assert [registro["status"] for registro in doc.metadados["entradas"]] == ["ok", "ok", "ok"]


def test_zip_dentro_de_zip_ate_o_limite(tmp_path):
    arq = _gravar(tmp_path, "cinco.zip", _cadeia_zips(5))
    doc = ler_zip(arq, _config())
    assert doc.status == "parcial"
    assert doc.metadados["excedentes"] == [
        {"nome": "z1.zip > z2.zip > z3.zip > z4.zip", "motivo": "profundidade_maxima (3)"}
    ]
    subdocumentos = [pagina.subdocumento for pagina in doc.paginas]
    assert "z1.zip > z2.zip > z3.zip > nivel3.txt > parte 1" in subdocumentos
    assert not any("nivel4.txt" in sub for sub in subdocumentos)
    assert "1 itens não lidos por limite (profundidade_maxima: 1)" in doc.motivo


def test_zip_caminho_com_pontos_nao_escreve_fora(tmp_path, monkeypatch):
    marcadores = ["marcador_t10_fora.txt", "marcador_t10_abs.txt", "marcador_t10_b.txt"]
    pastas = [tmp_path.parent, tmp_path, Path(tempfile.gettempdir()), Path.cwd()]

    def procurar() -> list[str]:
        return [str(p) for pasta in pastas for marcador in marcadores for p in pasta.glob(marcador)]

    antes = procurar()
    arq = _gravar(
        tmp_path,
        "perigoso.zip",
        _zip_com_entradas(
            {
                "../marcador_t10_fora.txt": "Texto fictício um.",
                "/marcador_t10_abs.txt": "Texto fictício dois.",
                "a/../../marcador_t10_b.txt": "Texto fictício três.",
            }
        ),
    )
    doc = ler_zip(arq, _config())
    assert procurar() == antes
    assert doc.status == "ok", doc.motivo
    subdocumentos = [pagina.subdocumento for pagina in doc.paginas]
    assert subdocumentos == [
        "marcador_t10_fora.txt > parte 1",
        "marcador_t10_abs.txt > parte 1",
        "a/marcador_t10_b.txt > parte 1",
    ]
    assert all(".." not in sub and not sub.startswith("/") for sub in subdocumentos)


def test_zip_bomb(tmp_path, monkeypatch):
    arq = _gravar(tmp_path, "bomba.zip", _zip_com_entradas({"grande.txt": b"a" * (2 * 1024 * 1024)}))
    doc = ler_zip(arq, _config(zip_max_mb=1))
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("zip_grande_demais")

    monkeypatch.setattr(modulo_zip, "conferir_zip", lambda *args, **kwargs: None)
    arq2 = _gravar(
        tmp_path,
        "bomba2.zip",
        _zip_com_entradas({"pequeno.txt": b"b" * 100, "grande.txt": b"a" * (2 * 1024 * 1024)}, ["pequeno.txt", "grande.txt"]),
    )
    doc2 = ler_zip(arq2, _config(zip_max_mb=1))
    assert doc2.status == "parcial"
    assert doc2.metadados["excedentes"] == [{"nome": "grande.txt", "motivo": "limite_de_bytes (1 MB)"}]
    assert len(doc2.paginas) == 1


def test_zip_com_senha(tmp_path):
    dados = _marcar_cifrada(
        _zip_com_entradas({"secreto.txt": "Texto fictício cifrado.", "ok.txt": "Texto fictício livre."}, ["secreto.txt", "ok.txt"]),
        "secreto.txt",
    )
    doc = ler_zip(_gravar(tmp_path, "senha.zip", dados), _config())
    assert doc.status == "parcial"
    registros = {registro["nome"]: registro for registro in doc.metadados["entradas"]}
    assert registros["secreto.txt"]["motivo"] == "zip_com_senha"
    assert registros["secreto.txt"]["status"] == "nao_lido"
    assert registros["ok.txt"]["status"] == "ok"
    assert doc.motivo == "1 de 2 entradas não lidas por completo (zip_com_senha: 1)"


def test_zip_ignora_macosx(tmp_path):
    arq = _gravar(
        tmp_path,
        "mac.zip",
        _zip_com_entradas(
            {
                "__MACOSX/x": "lixo do sistema",
                ".DS_Store": "lixo do sistema",
                "Thumbs.db": "lixo do sistema",
                "real.txt": "Texto fictício útil.",
            },
            ["__MACOSX/x", ".DS_Store", "Thumbs.db", "real.txt"],
        ),
    )
    doc = ler_zip(arq, _config())
    assert doc.status == "ok", doc.motivo
    assert [item["nome"] for item in doc.metadados["ignorados"]] == ["__MACOSX/x", ".DS_Store", "Thumbs.db"]
    assert len(doc.metadados["entradas"]) == 1


def test_zip_corrompido(tmp_path):
    arq = _gravar(tmp_path, "ruim.zip", b"PK\x03\x04" + "lixo fictício".encode("utf-8") * 50)
    doc = ler_zip(arq, _config())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("zip_corrompido")


def test_zip_sem_conteudo_lido(tmp_path):
    arq = _gravar(tmp_path, "so_pastas.zip", _zip_com_entradas({"__MACOSX/x": "lixo", ".DS_Store": "lixo"}))
    doc = ler_zip(arq, _config())
    assert doc.status == "nao_lido"
    assert doc.motivo == "zip_sem_conteudo_lido"


def test_caminho_interno_seguro():
    assert caminho_interno_seguro("../fora.txt") == "fora.txt"
    assert caminho_interno_seguro("/abs.txt") == "abs.txt"
    assert caminho_interno_seguro("a/../../b.txt") == "a/b.txt"
    assert caminho_interno_seguro("pasta\\..\\c.txt") == "pasta/c.txt"
    assert caminho_interno_seguro("x\x00\x07y.txt") == "xy.txt"
    assert len(caminho_interno_seguro("n" * 500)) == 200
    assert caminho_interno_seguro("../..") == "entrada"


def test_ler_local_despacha_por_tipo_real(tmp_path):
    doc = ler_local(_gravar(tmp_path, "disfarcado.txt", sint.pdf_texto()), _config())
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "pdf"
    assert doc.paginas[0].origem == "nativo"
    legado = ler_local(_gravar(tmp_path, "antigo.doc", OLE2 + b"\x00" * 64), _config())
    assert legado.status == "nao_lido"
    assert legado.motivo == "formato_nao_suportado (doc; conversão só no anexo principal)"


def test_ler_local_sem_leitor(tmp_path):
    binario = _gravar(tmp_path, "t.bin", b"\x00\x01\x02\x03\x04\x05binario\x00")
    doc = ler_local(binario, _config(), nome="t.bin")
    assert doc.status == "nao_lido"
    assert doc.motivo == "formato_nao_suportado (desconhecido)"
    assert doc.tipo_real == "desconhecido"


def test_ler_local_tabela_cobre_os_tipos_novos():
    for tipo in ("texto", "html", "rtf", "zip", "pdf", "docx", "eml", "png"):
        assert tipo in LEITORES_LOCAIS, tipo


def test_email_usa_ler_local(tmp_path):
    email = _eml_base()
    email.add_attachment("Anexo fictício em texto.".encode("utf-8"), maintype="text", subtype="plain",
                         filename="anexo.txt")
    email.add_attachment(
        off.docx_bytes(off.par("Parágrafo fictício do Word.")),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="proposta.docx",
    )
    arq = _gravar(tmp_path, "mensagem.eml", bytes(email))
    doc = ler_email(arq, _config())
    assert doc.status == "ok", doc.motivo
    registros = doc.metadados["anexos"]
    assert [(r["nome"], r["tipo_real"], r["status"]) for r in registros] == [
        ("anexo.txt", "texto", "ok"),
        ("proposta.docx", "docx", "ok"),
    ]
    subdocumentos = [pagina.subdocumento for pagina in doc.paginas[1:]]
    assert "anexo.txt > parte 1" in subdocumentos
    assert "proposta.docx > parte 1" in subdocumentos


def test_processo_isolado_texto_e_zip(tmp_path):
    txt = _gravar(tmp_path, "isolado.txt", "CLÁUSULA fictícia isolada.")
    html = _gravar(tmp_path, "isolado.html", "<p>Parágrafo fictício isolado.</p>")
    rtf = _gravar(tmp_path, "isolado.rtf", r"{\rtf1 Texto\par fictício isolado.}")
    zipado = _gravar(tmp_path, "isolado.zip", _zip_com_entradas({"a.txt": "Texto fictício do zip."}))
    config = _config()
    for caminho, tipo in ((txt, "texto"), (html, "html"), (rtf, "rtf"), (zipado, "zip")):
        direto = LEITORES_LOCAIS[tipo](caminho, config).model_dump()
        isolado = ler_isolado(caminho, config, tipo=tipo).model_dump()
        assert isolado == direto, tipo
    assert processo.LEITORES is LEITORES_LOCAIS
    assert processo.LEITORES["texto"] is texto_mod.ler_texto
    assert processo.LEITORES["zip"] is modulo_zip.ler_zip


def test_metadados_sem_conteudo_zip(tmp_path):
    palavra = "PALAVRASECRETAFICTICIA"
    dados = _marcar_cifrada(
        _zip_com_entradas({"com-texto.txt": f"Conteúdo {palavra} fictício.", "senha.txt": "x"},
                          ["com-texto.txt", "senha.txt"]),
        "senha.txt",
    )
    doc = ler_zip(_gravar(tmp_path, "meta.zip", dados), _config())
    assert doc.status == "parcial"
    assert palavra not in json.dumps(doc.metadados, ensure_ascii=False)
    assert palavra not in doc.motivo
    assert palavra in doc.paginas[0].texto


def _eml_base_com_anexos(anexos: list[tuple[str, bytes, str, str]]) -> bytes:
    email = _eml_base()
    for nome, dados, maintype, subtype in anexos:
        email.add_attachment(dados, maintype=maintype, subtype=subtype, filename=nome)
    return bytes(email)


def _eml_com_zip(nome: str, zip_dados: bytes) -> bytes:
    email = _eml_base()
    email.add_attachment(zip_dados, maintype="application", subtype="zip", filename=nome)
    return bytes(email)


def test_rtf_bin_pula_os_bytes_do_dado():
    payload = "{\\}}ab"
    assert len(payload) == 6
    rtf = "{\\rtf1 Antes\\bin6 " + payload + " Depois\\par}"
    assert rtf_para_texto(rtf).strip() == "Antes Depois"
    assert rtf_para_texto("{\\rtf1 A\\bin0 B}").strip() == "AB"


def test_rtf_bin_gigante_pula_ate_o_fim_do_grupo():
    rtf = "{\\rtf1 A{\\bin" + "9" * 5000 + " xxxx}B}"
    assert rtf_para_texto(rtf) == "AB"


def test_rtf_bin_maior_que_o_resto_encerra_o_texto():
    assert rtf_para_texto("{\\rtf1 A\\bin1000000 xyz}B}") == "A"


def test_rtf_unicode_invalido_vira_interrogacao():
    assert rtf_para_texto("a\\u55296?b") == "a?b"
    assert rtf_para_texto("a\\u1114112?b") == "a?b"
    assert rtf_para_texto("a\\u-99999999999?b") == "a?b"


def test_rtf_uc_gigante_e_ignorado():
    rtf = "{\\rtf1\\uc" + "9" * 5000 + " \\u65xy}"
    assert rtf_para_texto(rtf) == "Ay"


def test_ler_entrada_aceita_zipinfo_e_nome_repetido():
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        warnings.simplefilter("ignore", UserWarning)
        zf.writestr("a.txt", "PRIMEIRO fictício")
        zf.writestr("a.txt", "SEGUNDO fictício")
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as zf:
        primeira, segunda = zf.infolist()
        assert ler_entrada(zf, primeira, MB) == "PRIMEIRO fictício".encode("utf-8")
        assert ler_entrada(zf, segunda, MB) == "SEGUNDO fictício".encode("utf-8")
        assert ler_entrada(zf, "a.txt", MB) == "SEGUNDO fictício".encode("utf-8")


def test_config_zip_campos_novos_ida_e_volta_json():
    original = _config(zip_profundidade=2, zip_bytes_restantes=1234)
    assert processo.config_de_json(processo.config_para_json(original)) == original
    padrao = _config()
    assert padrao.zip_profundidade == 0
    assert padrao.zip_bytes_restantes is None
    assert processo.config_de_json(processo.config_para_json(padrao)) == padrao


def test_zip_profundidade_inicial_respeita_o_limite(tmp_path):
    arq = _gravar(tmp_path, "fundo.zip", _cadeia_zips(2))
    doc = ler_zip(arq, _config(zip_profundidade=3))
    assert doc.status == "parcial"
    assert doc.metadados["excedentes"] == [{"nome": "z1.zip", "motivo": "profundidade_maxima (3)"}]
    assert [p.subdocumento for p in doc.paginas] == ["nivel0.txt > parte 1"]
    acima = ler_zip(arq, _config(zip_profundidade=4))
    assert acima.status == "nao_lido"
    assert acima.motivo == "profundidade_maxima (3)"
    assert acima.paginas == []


def test_zip_eml_zip_ate_o_limite_de_profundidade_e_lido(tmp_path):
    atual = _zip_com_entradas({"fundo.txt": "Texto fictício do fundo."})
    for nivel in reversed(range(3)):
        atual = _zip_com_entradas({f"m{nivel}.eml": _eml_com_zip(f"z{nivel + 1}.zip", atual)})
    doc = ler_zip(_gravar(tmp_path, "cadeia.zip", atual), _config())
    assert doc.status == "ok", doc.motivo
    textos = " ".join(pagina.texto for pagina in doc.paginas)
    assert "Texto fictício do fundo." in textos


def test_zip_bytes_restantes_limita_e_informa_o_usado(tmp_path):
    arq = _gravar(tmp_path, "orc.zip", _zip_com_entradas({"a.txt": "a" * 300, "b.txt": "b" * 300}))
    doc = ler_zip(arq, _config(zip_bytes_restantes=700))
    assert doc.status == "ok"
    assert doc.metadados["bytes_descompactados"] == 600
    apertado = ler_zip(arq, _config(zip_bytes_restantes=500))
    assert apertado.status == "nao_lido"
    assert apertado.motivo.startswith("zip_grande_demais")


def test_zip_eml_zip_soma_o_orcamento_de_descompactacao(tmp_path):
    interno = _zip_com_entradas({"grande.txt": "a" * 600_000})
    arq = _gravar(tmp_path, "lote.zip", _zip_com_entradas({
        "um.eml": _eml_com_zip("um.zip", interno),
        "dois.eml": _eml_com_zip("dois.zip", interno),
    }))
    doc = ler_zip(arq, _config(zip_max_mb=1))
    usado = doc.metadados["bytes_descompactados"]
    assert 600_000 <= usado <= 1 * MB, usado
    subdocumentos = [pagina.subdocumento for pagina in doc.paginas]
    assert any(sub.startswith("um.eml > um.zip > grande.txt") for sub in subdocumentos), subdocumentos
    assert not any(sub.startswith("dois.eml > dois.zip") for sub in subdocumentos), subdocumentos
    assert doc.status == "parcial"


def test_email_informa_bytes_descompactados_dos_zips(tmp_path):
    arq = _gravar(tmp_path, "um_zip.eml", _eml_com_zip("grande.zip", _zip_com_entradas({"g.txt": "a" * 600_000})))
    doc = ler_email(arq, _config(zip_max_mb=1))
    assert doc.metadados["bytes_descompactados"] == 600_000


def _xlsx_com_textos_unicos(linhas: int) -> bytes:
    return off.xlsx_bytes([("Dados", [[f"{i:06d}" + "x" * 993] for i in range(linhas)])])


def test_orcamento_restante_nunca_negativo():
    assert orcamento_restante(1, -5) == 0
    assert orcamento_restante(1, 300) == 300
    assert orcamento_restante(1, None) == MB


def test_ler_office_recusa_docx_maior_que_o_restante(tmp_path):
    arq = _gravar(tmp_path, "grande.docx", off.docx_bytes(off.par("a" * 600_000)))
    doc = ler_office(arq, _config(zip_max_mb=1, zip_bytes_restantes=300_000))
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("zip_grande_demais")
    assert doc.metadados["bytes_descompactados"] == 0


def test_ler_office_restante_negativo_recusa_tudo(tmp_path):
    arq = _gravar(tmp_path, "pequeno.docx", off.docx_bytes(off.par("Texto fictício.")))
    doc = ler_office(arq, _config(zip_bytes_restantes=-5))
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("zip_grande_demais")


def test_ler_office_informa_bytes_descompactados_do_docx(tmp_path):
    corpo = off.documento_xml(off.par("Texto fictício."))
    arq = _gravar(tmp_path, "pequeno.docx", off.docx_bytes(off.par("Texto fictício.")))
    doc = ler_office(arq, _config())
    assert doc.status == "ok", doc.motivo
    assert doc.metadados["bytes_descompactados"] == len(corpo.encode("utf-8"))


def test_ler_office_informa_bytes_descompactados_do_xlsx_como_declarado(tmp_path):
    arq = _gravar(tmp_path, "planilha.xlsx", off.xlsx_bytes([("Dados", [["Texto fictício", 1]])]))
    doc = ler_office(arq, _config())
    assert doc.status == "ok", doc.motivo
    with zipfile.ZipFile(arq) as zf:
        declarado = sum(info.file_size for info in zf.infolist())
    assert doc.metadados["bytes_descompactados"] == declarado


def test_ler_office_sempre_informa_bytes_descompactados(tmp_path):
    nao_office = _gravar(tmp_path, "nao_office.docx", _zip_com_entradas({"a.txt": "Texto fictício."}))
    for arq, status in (
        (_gravar(tmp_path, "ok.docx", off.docx_bytes(off.par("Texto fictício."))), "ok"),
        (nao_office, "nao_lido"),
    ):
        doc = ler_office(arq, _config())
        assert doc.status == status, doc.motivo
        assert "bytes_descompactados" in doc.metadados, doc.motivo
    recusado = ler_office(
        _gravar(tmp_path, "grande2.docx", off.docx_bytes(off.par("a" * 600_000))),
        _config(zip_max_mb=1, zip_bytes_restantes=10),
    )
    assert recusado.metadados["bytes_descompactados"] == 0


def test_xlsx_dentro_de_zip_gasta_o_orcamento_do_zip(tmp_path):
    planilha = _xlsx_com_textos_unicos(600)
    with zipfile.ZipFile(io.BytesIO(planilha)) as zf:
        declarado = sum(info.file_size for info in zf.infolist())
    assert declarado > 500_000, "a fixture precisa pesar no orçamento"
    arq = _gravar(tmp_path, "duas.zip", _zip_com_entradas({"a.xlsx": planilha, "b.xlsx": planilha}))
    doc = ler_zip(arq, _config(zip_max_mb=1))
    registros = {registro["nome"]: registro for registro in doc.metadados["entradas"]}
    assert registros["a.xlsx"]["status"] == "ok", registros["a.xlsx"]
    assert registros["b.xlsx"]["status"] == "nao_lido"
    assert registros["b.xlsx"]["motivo"].startswith("zip_grande_demais")
    assert doc.metadados["bytes_descompactados"] <= 1 * MB
    assert doc.status == "parcial"


def test_xlsx_anexado_ao_email_gasta_o_orcamento_do_email(tmp_path):
    planilha = _xlsx_com_textos_unicos(600)
    arq = _gravar(tmp_path, "duas_planilhas.eml", _eml_base_com_anexos([
        ("a.xlsx", planilha, "application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ("b.xlsx", planilha, "application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ]))
    doc = ler_email(arq, _config(zip_max_mb=1))
    anexos = {registro["nome"]: registro for registro in doc.metadados["anexos"]}
    assert anexos["a.xlsx"]["status"] == "ok", anexos["a.xlsx"]
    assert anexos["b.xlsx"]["status"] == "nao_lido"
    assert doc.metadados["bytes_descompactados"] <= 1 * MB


def test_zip_ignora_macosx_e_ds_store_em_qualquer_nivel(tmp_path):
    lixo = ["pasta/__MACOSX/._x.txt", "pasta/sub/.DS_Store", "pasta/__MACOSX/sub/y.txt"]
    arq = _gravar(tmp_path, "aninhado.zip", _zip_com_entradas(
        {**{nome: "lixo do sistema" for nome in lixo}, "pasta/real.txt": "Texto fictício útil."}
    ))
    doc = ler_zip(arq, _config())
    assert doc.status == "ok", doc.motivo
    assert set(item["nome"] for item in doc.metadados["ignorados"]) == set(lixo)
    assert [registro["nome"] for registro in doc.metadados["entradas"]] == ["pasta/real.txt"]


def test_pptx_dentro_de_zip_gasta_o_orcamento_do_zip(tmp_path):
    apresentacao = off.pptx_bytes([{"formas": off._sp_texto("a" * 600_000), "oculto": False, "notas": None}])
    with zipfile.ZipFile(io.BytesIO(apresentacao)) as zf:
        declarado = sum(info.file_size for info in zf.infolist())
    assert declarado > 500_000, "a fixture precisa pesar no orçamento"
    arq = _gravar(tmp_path, "dois_slides.zip", _zip_com_entradas({"a.pptx": apresentacao, "b.pptx": apresentacao}))
    doc = ler_zip(arq, _config(zip_max_mb=1))
    registros = {registro["nome"]: registro for registro in doc.metadados["entradas"]}
    assert registros["a.pptx"]["status"] == "ok", registros["a.pptx"]
    assert registros["b.pptx"]["status"] == "nao_lido"
    assert registros["b.pptx"]["motivo"].startswith("zip_grande_demais")
    assert doc.metadados["bytes_descompactados"] <= 1 * MB
    assert doc.status == "parcial"
