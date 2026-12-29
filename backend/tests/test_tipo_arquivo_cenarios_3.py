import pytest

from app.leitura.tipo import BYTES_INICIO, detectar_tipo

DE = b"From: remetente@exemplo.test\r\n"
DE_E_ASSUNTO = DE + b"Subject: oi\r\n"


def gravar(pasta, nome: str, dados: bytes):
    caminho = pasta / nome
    caminho.write_bytes(dados)
    return caminho


def bloco_cortado(cabecalhos: bytes, cauda: bytes) -> bytes:
    k = BYTES_INICIO - len(cabecalhos) - len(b"X-Pad: ") - len(cauda)
    assert k >= 0
    return cabecalhos + b"X-Pad: " + b"a" * k + cauda


@pytest.mark.parametrize("prefixo", [b"  ", b"\t"], ids=["espaco", "tab"])
def test_corte_em_linha_de_continuacao_nao_derruba_eml(tmp_path, prefixo):
    cabecalhos = DE_E_ASSUNTO + b"X-Longo: inicio\r\n"
    dados = bloco_cortado(cabecalhos, prefixo + b"continuacao cortada no limite")
    assert dados[:BYTES_INICIO].endswith(b"continuacao cortada no limite")
    assert detectar_tipo(gravar(tmp_path, "cont.eml", dados)) == "eml"


def test_continuacao_com_ponto_e_virgula_cortada_e_eml(tmp_path):
    dados = bloco_cortado(DE_E_ASSUNTO, b"\tvalor; sem fim")
    assert detectar_tipo(gravar(tmp_path, "cont2.eml", dados)) == "eml"


def test_texto_nota_longo_sem_quebra_e_texto(tmp_path):
    dados = b"Nota: " + "Clausula de exemplo sem dados reais. ".encode("utf-8") * 400
    assert len(dados) > BYTES_INICIO
    assert detectar_tipo(gravar(tmp_path, "nota.txt", dados)) == "texto"


def test_texto_nota_longo_com_quebras_e_texto(tmp_path):
    linha = "Nota: clausula de exemplo sem dados reais, linha longa para ocupar o limite.\n"
    dados = (linha * 200).encode("utf-8")
    assert len(dados) > BYTES_INICIO
    assert detectar_tipo(gravar(tmp_path, "nota2.txt", dados)) == "texto"


def test_linha_de_texto_cortada_nao_vira_eml_so_por_tamanho(tmp_path):
    corpo_sem_quebra = b"Lorem ipsum dolor sit amet, texto comum sem quebra de linha " * 200
    dados_curtos = DE_E_ASSUNTO + corpo_sem_quebra[:1000]
    assert detectar_tipo(gravar(tmp_path, "curto.txt", dados_curtos)) == "texto"
    dados_longos = DE_E_ASSUNTO + corpo_sem_quebra
    assert len(dados_longos) > BYTES_INICIO
    assert detectar_tipo(gravar(tmp_path, "longo.txt", dados_longos)) == "texto"


def test_observacao_nome_so_com_espacos_nao_cai_no_caminho(tmp_path):
    from app.leitura.tipo import divergencias_tipo
    ole2 = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 504
    caminho = gravar(tmp_path, "Proposta.xls", ole2)
    resultado = detectar_tipo(caminho, nome="   ")
    assert resultado in {"ole2", "xls"}
    assert divergencias_tipo(resultado, "   ", None) == []
