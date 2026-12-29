from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path

from app.leitura import arquivo_zip as modulo_zip
from app.leitura import office as modulo_office
from app.leitura.arquivo_zip import ler_zip
from app.leitura.email import ler_email
from app.leitura.local import ler_local
from app.leitura.pdf import ConfigLeituraPdf
from app.leitura.processo import ler_isolado
from app.leitura.texto import ler_texto, rtf_para_texto
from app.leitura.zip_seguro import MB
from tests import office_sinteticos as off

DATA = "Tue, 01 Dec 2026 10:00:00 +0000"
DOCX = "vnd.openxmlformats-officedocument.wordprocessingml.document"


def _gravar(tmp_path: Path, nome: str, dados: bytes | str) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados.encode("utf-8") if isinstance(dados, str) else dados)
    return arq


def _zip(entradas: dict[str, bytes | str]) -> bytes:
    return off.zip_bytes(entradas, list(entradas))


def _eml(*anexos: tuple[str, bytes, str, str]) -> bytes:
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = "Assunto fictício"
    email.set_content("Corpo fictício.")
    for nome, dados, maintype, subtype in anexos:
        email.add_attachment(dados, maintype=maintype, subtype=subtype, filename=nome)
    return bytes(email)


def _anexo_zip(nome: str, dados: bytes) -> tuple[str, bytes, str, str]:
    return (nome, dados, "application", "zip")


def _anexo_eml(nome: str, dados: bytes) -> tuple[str, bytes, str, str]:
    return (nome, dados, "message", "rfc822")


def _cadeia_zip_eml(camadas: list[str], miolo: bytes) -> bytes:
    atual = miolo
    for indice, camada in reversed(list(enumerate(camadas))):
        if camada == "zip":
            atual = _zip({f"c{indice}.zip": atual, f"c{indice}.txt": f"Texto fictício da camada {indice}."})
        else:
            atual = _zip({f"e{indice}.eml": _eml(("interno.zip", atual, "application", "zip"))})
    return atual


def test_docx_dentro_de_zip_gasta_o_orcamento_do_zip(tmp_path, monkeypatch):
    lidos: list[int] = []
    original = modulo_office.ler_entrada

    def contar(zf, entrada, limite):
        dados = original(zf, entrada, limite)
        lidos.append(len(dados))
        return dados

    monkeypatch.setattr(modulo_office, "ler_entrada", contar)
    docs = {f"d{i}.docx": off.docx_bytes(off.par("a" * 600_000)) for i in range(3)}
    doc = ler_zip(_gravar(tmp_path, "lote.zip", _zip(docs)), ConfigLeituraPdf(zip_max_mb=1))
    assert sum(lidos) <= 1 * MB, f"{sum(lidos)} bytes descompactados de .docx num ZIP com limite de 1 MB"
    assert doc.status == "parcial"


def test_docx_anexado_ao_email_gasta_o_orcamento_do_email(tmp_path, monkeypatch):
    lidos: list[int] = []
    original = modulo_office.ler_entrada

    def contar(zf, entrada, limite):
        dados = original(zf, entrada, limite)
        lidos.append(len(dados))
        return dados

    monkeypatch.setattr(modulo_office, "ler_entrada", contar)
    anexos = [(f"d{i}.docx", off.docx_bytes(off.par("a" * 600_000)), "application", DOCX) for i in range(3)]
    doc = ler_email(_gravar(tmp_path, "docs.eml", _eml(*anexos)), ConfigLeituraPdf(zip_max_mb=1))
    assert sum(lidos) <= 1 * MB, f"{sum(lidos)} bytes descompactados de .docx num e-mail com limite de 1 MB"
    assert doc.status == "parcial"


def test_zip_eml_zip_e_txt_somam_o_orcamento_do_zip(tmp_path, monkeypatch):
    lidos: list[int] = []
    original = modulo_zip.ler_entrada

    def contar(zf, entrada, limite):
        dados = original(zf, entrada, limite)
        lidos.append(len(dados))
        return dados

    monkeypatch.setattr(modulo_zip, "ler_entrada", contar)
    interno = _zip({"x.txt": "b" * 600_000})
    eml = _eml(_anexo_zip("interno.zip", interno))
    zipado = _zip({"m.eml": eml, "y.txt": "c" * 600_000})
    doc = ler_zip(_gravar(tmp_path, "misto.zip", zipado), ConfigLeituraPdf(zip_max_mb=1))
    assert sum(lidos) <= 1 * MB, f"{sum(lidos)} bytes descompactados passaram do orçamento de 1 MB"
    textos = " ".join(pagina.texto for pagina in doc.paginas)
    assert "ccccc" not in textos, "y.txt foi lido depois de o e-mail gastar o orçamento do ZIP"
    assert doc.status == "parcial"


def test_email_zip_eml_zip_e_outro_zip_respeitam_o_orcamento(tmp_path):
    z2 = _zip({"dois.txt": "d" * 600_000})
    e2 = _eml(_anexo_zip("z2.zip", z2))
    z1 = _zip({"e2.eml": e2})
    z3 = _zip({"tres.txt": "t" * 600_000})
    doc = ler_email(
        _gravar(tmp_path, "fora.eml", _eml(_anexo_zip("z1.zip", z1), _anexo_zip("z3.zip", z3))),
        ConfigLeituraPdf(zip_max_mb=1),
    )
    textos = " ".join(pagina.texto for pagina in doc.paginas)
    assert "ttttt" not in textos, "Z3 foi lido: o e-mail devolveu ou não contou o que Z1/E2/Z2 gastaram"
    assert doc.status == "parcial"


def test_bytes_descompactados_do_email_conta_o_que_o_zip_leu(tmp_path):
    doc = ler_email(
        _gravar(tmp_path, "um_zip.eml", _eml(_anexo_zip("z.zip", _zip({"a.txt": "a" * 600_000})))),
        ConfigLeituraPdf(zip_max_mb=1),
    )
    assert doc.metadados["bytes_descompactados"] == 600_000


def test_orcamento_passado_aos_leitores_nunca_negativo_nem_cresce(tmp_path):
    recebidos: list[int | None] = []

    def leitor(caminho, nome, config):
        recebidos.append(config.zip_bytes_restantes)
        return ler_local(caminho, config, nome=nome)

    doc = ler_email(
        _gravar(tmp_path, "tres.eml", _eml(
            _anexo_zip("a.zip", _zip({"a.txt": "a" * 300_000})),
            _anexo_zip("b.zip", _zip({"b.txt": "b" * 300_000})),
            _anexo_zip("c.zip", _zip({"c.txt": "c" * 300_000})),
        )),
        ConfigLeituraPdf(zip_max_mb=1),
        leitor_anexo=leitor,
    )
    valores = [v for v in recebidos if v is not None]
    assert len(valores) == 3, f"esperava 3 anexos com orçamento, recebi {valores}"
    assert all(v >= 0 for v in valores), f"orçamento negativo: {valores}"
    assert all(b <= a for a, b in zip(valores, valores[1:])), f"orçamento cresceu entre anexos: {valores}"
    assert doc.metadados["bytes_descompactados"] == 900_000


def test_profundidade_pelo_email_dentro_do_limite_le_o_texto(tmp_path):
    interno = _zip({"profa.txt": "PROFA fictício dentro do limite."})
    e = _eml(_anexo_zip("z3.zip", interno))
    z2 = _zip({"e.eml": e})
    z1 = _zip({"z2.zip": z2})
    z0 = _zip({"z1.zip": z1})
    doc = ler_zip(_gravar(tmp_path, "ok.zip", z0), ConfigLeituraPdf())
    textos = " ".join(pagina.texto for pagina in doc.paginas)
    assert "PROFA" in textos, "texto no limite de profundidade não foi lido"


def test_profundidade_pelo_email_igual_a_do_zip_puro(tmp_path):
    puro = _zip({"profb.txt": "PROFB fictício."})
    for nivel in reversed(range(4)):
        puro = _zip({f"nivel{nivel}.zip": puro})
    doc_puro = ler_zip(_gravar(tmp_path, "puro.zip", puro), ConfigLeituraPdf())
    assert "PROFB" not in " ".join(p.texto for p in doc_puro.paginas)

    interno = _zip({"profc.txt": "PROFC fictício."})
    e = _eml(_anexo_zip("z4.zip", interno))
    atual = _zip({"e.eml": e})
    for nivel in reversed(range(3)):
        atual = _zip({f"nivel{nivel}.zip": atual})
    doc_eml = ler_zip(_gravar(tmp_path, "eml.zip", atual), ConfigLeituraPdf())
    assert "PROFC" not in " ".join(p.texto for p in doc_eml.paginas), (
        "ZIP de profundidade 4 dentro de e-mail foi lido: a profundidade foi reiniciada"
    )
    assert doc_eml.status == "parcial"


def test_profundidade_zip_dentro_de_zip_dentro_de_eml_e_excedente(tmp_path):
    z4 = _zip({"profd.txt": "PROFD fictício fundo."})
    z3 = _zip({"z4.zip": z4})
    e = _eml(_anexo_zip("z3.zip", z3))
    z2 = _zip({"e.eml": e})
    z1 = _zip({"z2.zip": z2})
    z0 = _zip({"z1.zip": z1})
    doc = ler_zip(_gravar(tmp_path, "fundo.zip", z0), ConfigLeituraPdf())
    assert "PROFD" not in " ".join(p.texto for p in doc.paginas)
    assert doc.status == "parcial"


def test_isolado_eml_passa_orcamento_restante_ao_zip(tmp_path):
    eml = _gravar(tmp_path, "isolado.eml", _eml(_anexo_zip("grande.zip", _zip({"g.txt": "g" * 600_000}))))
    config = ConfigLeituraPdf(zip_max_mb=1, zip_bytes_restantes=300_000)
    isolado = ler_isolado(eml, config, tipo="eml")
    direto = ler_email(eml, config)
    assert isolado.status == direto.status
    assert isolado.motivo == direto.motivo
    assert isolado.metadados["anexos"] == direto.metadados["anexos"]
    assert isolado.metadados["anexos"][0]["status"] == "nao_lido", "o ZIP foi lido no filho com o orçamento cheio"


def test_isolado_eml_passa_profundidade_ao_zip(tmp_path):
    eml = _gravar(tmp_path, "fundo.eml", _eml(_anexo_zip("z.zip", _zip({"h.txt": "HHH fictício."}))))
    config = ConfigLeituraPdf(zip_profundidade=4)
    isolado = ler_isolado(eml, config, tipo="eml")
    direto = ler_email(eml, config)
    assert isolado.metadados["anexos"] == direto.metadados["anexos"]
    assert "HHH" not in " ".join(p.texto for p in isolado.paginas)
    assert isolado.metadados["anexos"][0]["status"] == "nao_lido"


def test_isolado_zip_bytes_descompactados_igual_ao_direto(tmp_path):
    zipado = _gravar(tmp_path, "orc.zip", _zip({"eml.eml": _eml(_anexo_zip("in.zip", _zip({"i.txt": "i" * 50_000}))),
                                                 "t.txt": "t" * 10_000}))
    config = ConfigLeituraPdf(zip_max_mb=1)
    isolado = ler_isolado(zipado, config, tipo="zip")
    direto = ler_zip(zipado, config)
    assert isolado.metadados["bytes_descompactados"] == direto.metadados["bytes_descompactados"]
    assert isolado.status == direto.status


def test_rtf_escapes_e_uc_dois_pulam_os_dois_caracteres():
    rtf = r"{\rtf1\ansi \uc2\u231 xyZ \{ch\} barra\\fim \~ nb\_hifen}"
    texto = rtf_para_texto(rtf)
    assert texto == "çZ {ch} barra\\fim   nb-hifen", repr(texto)


def test_rtf_destinos_cabecalho_e_objeto_fora_do_texto():
    rtf = (r"{\rtf1{\*\generator Fictício;}{\info{\title Título fictício}}"
           r"{\object\objdata 0000}{\header Cabeçalho fictício\par}Corpo fictício\par}")
    texto = rtf_para_texto(rtf)
    assert "Título" not in texto and "objdata" not in texto and "generator" not in texto
    assert "Cabeçalho fictício" in texto and "Corpo fictício" in texto


def test_rtf_sem_fechar_nao_levanta():
    assert "abc" in rtf_para_texto(r"{\rtf1 abc\par {grupo sem fechar")


def test_csv_campo_com_quebra_de_linha_entre_aspas(tmp_path):
    arq = _gravar(tmp_path, "quebra.csv", 'nome;obs\n"Fictício";"linha um\nlinha dois"\n')
    doc = ler_texto(arq, ConfigLeituraPdf())
    assert "linha um linha dois" in " ".join(p.texto for p in doc.paginas)


def test_zip_entrada_vazia_deixa_o_zip_parcial(tmp_path):
    doc = ler_zip(_gravar(tmp_path, "vazio.zip", _zip({"vazio.txt": "", "ok.txt": "Texto fictício OK."})),
                  ConfigLeituraPdf())
    registros = {r["nome"]: r for r in doc.metadados["entradas"]}
    assert registros["vazio.txt"]["motivo"] == "arquivo_vazio"
    assert doc.status == "parcial"
    assert "Texto fictício OK." in " ".join(p.texto for p in doc.paginas)


def test_zip_barra_invertida_e_pontos_nao_escrevem_fora(tmp_path):
    antes = set(tmp_path.parent.iterdir())
    zipado = _zip({"..\\fora_marcador.txt": "Texto fictício.", "../../marcador2.txt": "Outro fictício."})
    doc = ler_zip(_gravar(tmp_path, "barras.zip", zipado), ConfigLeituraPdf())
    assert set(tmp_path.parent.iterdir()) == antes
    for pagina in doc.paginas:
        assert ".." not in (pagina.subdocumento or "")


def test_zip_so_lixo_de_sistema_e_zip_sem_conteudo(tmp_path):
    doc = ler_zip(_gravar(tmp_path, "lixo.zip", _zip({"__MACOSX/._x": b"lixo", ".DS_Store": b"lixo"})),
                  ConfigLeituraPdf())
    assert doc.status == "nao_lido"
    assert doc.motivo == "zip_sem_conteudo_lido"
