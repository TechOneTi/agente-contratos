from __future__ import annotations

import csv
import io
import stat
import warnings
import zipfile
from email.message import EmailMessage
from pathlib import Path

from app.leitura import arquivo_zip as modulo_zip
from app.leitura import texto as texto_mod
from app.leitura.email import ler_email
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.texto import ler_texto, rtf_para_texto
from app.leitura.zip_seguro import MB
from app.leitura.arquivo_zip import ler_zip
from tests import office_sinteticos as off

DATA = "Tue, 01 Dec 2026 10:00:00 +0000"


def _gravar(tmp_path: Path, nome: str, dados: bytes | str) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados.encode("utf-8") if isinstance(dados, str) else dados)
    return arq


def _zip(entradas: dict[str, bytes | str]) -> bytes:
    return off.zip_bytes(entradas, list(entradas))


def _eml_com_anexo(nome: str, dados: bytes, subtype: str, maintype: str = "application") -> bytes:
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = "Assunto fictício"
    email.set_content("Corpo fictício.")
    email.add_attachment(dados, maintype=maintype, subtype=subtype, filename=nome)
    return bytes(email)


def test_zip_nomes_duplicados_leem_cada_entrada(tmp_path):
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        warnings.simplefilter("ignore", UserWarning)
        zf.writestr("a.txt", "PRIMEIRO conteúdo fictício.")
        zf.writestr("a.txt", "SEGUNDO conteúdo fictício.")
    doc = ler_zip(_gravar(tmp_path, "dup.zip", buffer.getvalue()), ConfigLeituraPdf())
    textos = [pagina.texto for pagina in doc.paginas]
    assert any("PRIMEIRO" in texto for texto in textos), textos
    assert any("SEGUNDO" in texto for texto in textos), textos


def test_zip_symlink_nao_le_o_alvo(tmp_path):
    alvo = _gravar(tmp_path, "alvo_fora.txt", "CONTEUDO_DO_ALVO_FICTICIO")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo("link.txt")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, str(alvo))
    doc = ler_zip(_gravar(tmp_path, "link.zip", buffer.getvalue()), ConfigLeituraPdf())
    assert doc.status in ("ok", "parcial", "nao_lido")
    assert all("CONTEUDO_DO_ALVO" not in pagina.texto for pagina in doc.paginas)


def test_zip_eml_zip_respeita_a_profundidade_do_zip(tmp_path):
    atual = _zip({"nivel5.txt": "Texto fictício profundo do nível cinco."})
    for nivel in reversed(range(1, 5)):
        eml = _eml_com_anexo(f"z{nivel + 1}.zip", atual, subtype="zip")
        atual = _zip({f"m{nivel}.eml": eml})
    doc = ler_zip(_gravar(tmp_path, "cadeia.zip", atual), ConfigLeituraPdf())
    textos = " ".join(pagina.texto for pagina in doc.paginas)
    assert "profundo do nível cinco" not in textos, "o nível 5 foi lido: a profundidade de ZIP foi reiniciada pelo e-mail"
    assert doc.status == "parcial"


def test_email_zips_anexados_somam_o_orcamento_de_descompactacao(tmp_path, monkeypatch):
    lidos: list[int] = []
    original = modulo_zip.ler_entrada

    def contar(zf, nome, limite):
        dados = original(zf, nome, limite)
        lidos.append(len(dados))
        return dados

    monkeypatch.setattr(modulo_zip, "ler_entrada", contar)
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = "Assunto fictício"
    email.set_content("Corpo fictício.")
    for i in range(3):
        email.add_attachment(_zip({f"grande{i}.txt": "a" * 600_000}), maintype="application", subtype="zip",
                             filename=f"lote{i}.zip")
    doc = ler_email(_gravar(tmp_path, "lotes.eml", bytes(email)), ConfigLeituraPdf(zip_max_mb=1))
    assert sum(lidos) <= 1 * MB, f"{sum(lidos)} bytes descompactados num e-mail com limite de 1 MB"
    assert doc.status == "parcial"


def test_email_zip_corrompido_nao_derruba_o_email(tmp_path):
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = "Assunto fictício"
    email.set_content("Corpo fictício.")
    email.add_attachment(b"PK\x03\x04" + "lixo fictício".encode("utf-8") * 40, maintype="application", subtype="zip",
                         filename="ruim.zip")
    email.add_attachment("Anexo fictício em texto.".encode("utf-8"), maintype="text", subtype="plain",
                         filename="bom.txt")
    doc = ler_email(_gravar(tmp_path, "ruim.eml", bytes(email)), ConfigLeituraPdf())
    registros = {r["nome"]: r for r in doc.metadados["anexos"]}
    assert registros["ruim.zip"]["status"] == "nao_lido"
    assert registros["bom.txt"]["status"] == "ok"
    assert doc.status == "parcial"


def test_zip_interno_declarado_grande_demais_e_recusado(tmp_path):
    interno = _zip({"grande.txt": b"a" * (2 * MB)})
    externo = _zip({"interno.zip": interno, "leve.txt": "Texto fictício leve."})
    doc = ler_zip(_gravar(tmp_path, "pai.zip", externo), ConfigLeituraPdf(zip_max_mb=1))
    assert doc.status == "parcial"
    registros = {r["nome"]: r for r in doc.metadados["entradas"]}
    assert registros["interno.zip"]["status"] == "nao_lido"
    assert registros["interno.zip"]["motivo"].startswith("zip_grande_demais")
    assert any("leve" in pagina.texto for pagina in doc.paginas)


def test_rtf_unicode_gigante_nao_levanta_excecao(tmp_path):
    barra = chr(92)
    casos = {
        "digitos.rtf": "{\\rtf1 a" + barra + "u" + "9" * 5000 + " b}",
        "uc_gigante.rtf": "{\\rtf1" + barra + "uc" + "9" * 5000 + " " + barra + "u65 x}",
        "overflow_17.rtf": "{\\rtf1 a" + barra + "u" + "9" * 17 + "b}",
    }
    for nome, rtf in casos.items():
        arq = _gravar(tmp_path, nome, rtf)
        doc = ler_texto(arq, ConfigLeituraPdf())
        assert doc.status in ("ok", "nao_lido", "parcial"), nome


def test_rtf_grupos_sem_fechar_leem_o_que_tem(tmp_path):
    assert rtf_para_texto(r"{\rtf1 Texto sem fechar\par Segunda") .strip() == "Texto sem fechar\nSegunda"
    doc = ler_texto(_gravar(tmp_path, "aberto.rtf", r"{\rtf1 Texto sem fechar\par {\b negrito"), ConfigLeituraPdf())
    assert doc.status == "ok"
    assert "Texto sem fechar" in doc.paginas[0].texto


def test_rtf_limite_de_profundidade_e_exato(tmp_path):
    assert rtf_para_texto("{" * 500 + "ok" + "}" * 500) == "ok"
    try:
        rtf_para_texto("{" * 501)
    except Exception as erro:
        assert type(erro).__name__ == "RtfInvalido"
    else:
        raise AssertionError("501 grupos deveriam ser recusados")


def test_rtf_destino_de_cabecalho_e_pict_nao_vira_texto():
    assert rtf_para_texto(r"{\rtf1{\pict\wmetafile8 0123456789abcdef}Texto\par}").strip() == "Texto"


def test_csv_ponto_e_virgula_com_decimal_brasileiro(tmp_path):
    corpo = (
        "Item;Valor;Descrição\n"
        "1;1.234,56;Serviço, com vírgulas, muitas\n"
        "2;789,00;Outro item, aqui\n"
        "3;10,00;Mais uma, linha\n"
    )
    doc = ler_texto(_gravar(tmp_path, "br.csv", corpo), ConfigLeituraPdf())
    assert doc.metadados["delimitador"] == ";"
    assert "1 | 1.234,56 | Serviço, com vírgulas, muitas" in doc.paginas[0].texto


def test_csv_campo_entre_aspas_com_separador_dentro(tmp_path):
    corpo = 'Item;Texto\n1;"Cláusula; com ponto e vírgula"\n2;"Outra"\n'
    doc = ler_texto(_gravar(tmp_path, "aspas.csv", corpo), ConfigLeituraPdf())
    assert doc.metadados["delimitador"] == ";"
    assert "1 | Cláusula; com ponto e vírgula" in doc.paginas[0].texto


def test_csv_uma_coluna_nao_quebra(tmp_path):
    doc = ler_texto(_gravar(tmp_path, "uma.csv", "Linha um\nLinha dois\n"), ConfigLeituraPdf())
    assert doc.status == "ok"
    assert doc.paginas[0].texto == "Linha um\nLinha dois"


def test_texto_arquivo_inexistente_nao_levanta(tmp_path):
    doc = ler_texto(tmp_path / "nao_existe.txt", ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo.startswith("erro_ao_abrir")


def test_motivos_nao_carregam_texto_do_arquivo(tmp_path):
    palavra = "TEXTOSECRETOFICTICIO"
    doc = ler_zip(
        _gravar(tmp_path, "mot.zip", _zip({f"{palavra}.bin": b"\x00" * 10, "ok.txt": f"Conteúdo {palavra}."})),
        ConfigLeituraPdf(),
    )
    assert palavra not in (doc.motivo or "")


def test_utf16_com_bom_passa_pelo_despachante_local(tmp_path):
    from app.leitura.local import ler_local

    arq = _gravar(tmp_path, "u16.txt", "CLÁUSULA fictícia em UTF-16.".encode("utf-16"))
    doc = ler_local(arq, ConfigLeituraPdf(), nome="u16.txt")
    assert doc.status == "ok", doc.motivo
    assert doc.tipo_real == "texto"
    assert "CLÁUSULA fictícia em UTF-16." in doc.paginas[0].texto


def test_zip_prazo_chega_ao_leitor_de_cada_entrada(tmp_path):
    recebidos: list[float] = []

    def leitor(caminho, nome, config):
        recebidos.append(config.prazo_segundos)
        from app.leitura.modelo import DocumentoLido, PaginaLida

        return DocumentoLido(tipo_real="texto", status="ok", paginas=[PaginaLida(numero=1, origem="texto",
                                                                              texto="x", subdocumento="p")])

    relogio_valores = iter([0.0, 5.0, 100.0, 100.0, 100.0])

    def relogio():
        return next(relogio_valores, 100.0)

    arq = _gravar(tmp_path, "prazo.zip", _zip({"a.txt": "a", "b.txt": "b"}))
    ler_zip(arq, ConfigLeituraPdf(prazo_segundos=10.0), relogio=relogio, leitor_entrada=leitor)
    assert len(recebidos) == 2
    assert recebidos[0] == 5.0
    assert recebidos[1] == 0.0
