import pytest

from app.leitura.tipo import BYTES_INICIO, detectar_tipo

DE = b"From: remetente@exemplo.test\r\n"
SUB = b"Subject: oi\r\n"
NOME_EXCHANGE = b"X-MS-Exchange-CrossTenant-OriginalAttributedTenantConnectingIp"


def gravar(pasta, nome: str, dados: bytes):
    caminho = pasta / nome
    caminho.write_bytes(dados)
    return caminho


def bloco_cortado(final: bytes, cabecalhos: bytes = DE + SUB) -> bytes:
    k = BYTES_INICIO - len(cabecalhos) - len(b"X-Pad: ") - len(b"\r\n") - len(final)
    assert k > 0
    dados = cabecalhos + b"X-Pad: " + b"a" * k + b"\r\n" + final
    assert len(dados) == BYTES_INICIO
    return dados


@pytest.mark.parametrize(
    ("tamanho", "esperado"),
    [(63, "eml"), (64, "eml"), (65, "texto"), (66, "texto")],
    ids=["63-eml", "64-eml", "65-texto", "66-texto"],
)
def test_fronteira_64_65_no_corte(tmp_path, tamanho, esperado):
    assert detectar_tipo(gravar(tmp_path, "f.txt", bloco_cortado(b"A" * tamanho))) == esperado


def test_fragmento_de_64_sem_corte_e_texto(tmp_path):
    dados = DE + SUB + b"A" * 64
    assert len(dados) < BYTES_INICIO
    assert detectar_tipo(gravar(tmp_path, "pequeno.txt", dados)) == "texto"


def test_linha_de_64_completa_com_quebra_no_corte_nao_e_descartada(tmp_path):
    assert detectar_tipo(gravar(tmp_path, "quebra.txt", bloco_cortado(b"B" * 64 + b"\n"))) == "texto"


def test_corte_entre_cr_e_lf_mantem_linha_completa(tmp_path):
    assert detectar_tipo(gravar(tmp_path, "cr.eml", bloco_cortado(b"Subject: fim\r"))) == "eml"
    assert detectar_tipo(gravar(tmp_path, "cr2.txt", bloco_cortado(b"Xyz\r"))) == "texto"


@pytest.mark.parametrize("cortar_em", [1, 30, 61], ids=["1-letra", "30-letras", "61-letras"])
def test_nome_real_cortado_no_meio_e_eml(tmp_path, cortar_em):
    assert detectar_tipo(gravar(tmp_path, "ex.eml", bloco_cortado(NOME_EXCHANGE[:cortar_em]))) == "eml"


def test_eml_com_muitos_received_cortado_no_nome_e_eml(tmp_path):
    cabecalhos = DE + SUB + b"Received: from relay.exemplo.test by mx.exemplo.test\r\n" * 150
    assert len(cabecalhos) < BYTES_INICIO
    assert detectar_tipo(gravar(tmp_path, "recv.eml", bloco_cortado(b"Recei", cabecalhos))) == "eml"


def test_cabecalho_com_valor_cortado_e_eml(tmp_path):
    assert detectar_tipo(gravar(tmp_path, "valor.eml", bloco_cortado(b"Subject: " + b"v" * 100))) == "eml"


@pytest.mark.parametrize("fragmento", ["Subj ect", "Subjéct", "Sub\tject"], ids=["espaco", "acento", "tab"])
def test_fragmento_com_espaco_ou_acento_no_corte_e_texto(tmp_path, fragmento):
    dados = bloco_cortado(fragmento.encode("utf-8"))
    assert detectar_tipo(gravar(tmp_path, "frag.txt", dados)) == "texto"


def test_um_cabecalho_tipico_com_corte_nao_e_eml(tmp_path):
    assert detectar_tipo(gravar(tmp_path, "um.txt", bloco_cortado(b"Xyz", SUB))) == "texto"
