import pytest

from app.leitura.tipo import BYTES_INICIO, detectar_tipo, divergencias_tipo

DE = b"From: remetente@exemplo.test\r\n"
DE_E_DATA = DE + b"Date: 2020\r\n"
DE_E_ASSUNTO = DE + b"Subject: oi\r\n"
OLE2 = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 504


def gravar(pasta, nome: str, dados: bytes):
    caminho = pasta / nome
    caminho.write_bytes(dados)
    return caminho


@pytest.mark.parametrize("corpo", [b"A" * 9000, b"0f" * 4500], ids=["letras", "hex"])
def test_token_longo_sem_espaco_nao_vira_eml_so_por_tamanho(tmp_path, corpo):
    curto = gravar(tmp_path, "curto.txt", DE_E_ASSUNTO + corpo[:100])
    assert detectar_tipo(curto) == "texto"
    longo = gravar(tmp_path, "longo.txt", DE_E_ASSUNTO + corpo)
    assert len(DE_E_ASSUNTO + corpo) > BYTES_INICIO
    assert detectar_tipo(longo) == "texto"


@pytest.mark.parametrize("cortes", [1, 2, 4, 7], ids=lambda n: f"nome-{n}-letras")
def test_nome_incompleto_no_limite_com_dois_tipicos_ainda_e_eml(tmp_path, cortes):
    nome_completo = b"Subject: oi\r\n\r\ncorpo"
    cauda_cortada = nome_completo[:cortes]
    antes = DE_E_DATA
    pad = b"X-Pad: "
    k = BYTES_INICIO - len(antes) - len(pad) - len(b"\r\n") - len(cauda_cortada)
    dados = antes + pad + b"a" * k + b"\r\n" + cauda_cortada + nome_completo[cortes:]
    assert dados[:BYTES_INICIO].endswith(cauda_cortada)
    assert detectar_tipo(gravar(tmp_path, "nome.eml", dados)) == "eml"


@pytest.mark.parametrize("nome", ["   ", " \t ", "  "], ids=["espacos", "tab", "nbsp"])
def test_nome_so_com_espacos_cai_no_nome_do_caminho(tmp_path, nome):
    caminho = gravar(tmp_path, "Proposta.xls", OLE2)
    assert detectar_tipo(caminho, nome=nome) == "xls"
    assert divergencias_tipo("xls", nome, None) == []


def test_nome_so_com_espacos_e_caminho_sem_extensao_continua_ole2(tmp_path):
    caminho = gravar(tmp_path, "baixado.bin", OLE2)
    assert detectar_tipo(caminho, nome="   ") == "ole2"


@pytest.mark.parametrize("nome", ["Ata.msg", "Ata.msg ", " Ata.msg\r\n"], ids=["limpo", "espaco", "crlf"])
def test_msg_com_espaco_desempata_como_msg(tmp_path, nome):
    caminho = gravar(tmp_path, "baixado.bin", OLE2)
    assert detectar_tipo(caminho, nome=nome, content_type="application/msword") == "msg"
    assert divergencias_tipo("msg", nome, "application/msword") == ["content-type 'application/msword' indica doc, mas o conteúdo é msg"]
