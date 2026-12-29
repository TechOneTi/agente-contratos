from app.leitura.tipo import BYTES_INICIO, detectar_tipo, divergencias_tipo

OLE2 = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 504


def test_corte_no_valor_do_segundo_cabecalho_tipico_ainda_e_eml(tmp_path):
    dados = b"From: remetente@exemplo.test\r\nSubject: " + b"a" * (BYTES_INICIO * 2) + b"\r\n\r\ncorpo"
    caminho = tmp_path / "corte-no-valor-subject.eml"
    caminho.write_bytes(dados)
    assert detectar_tipo(caminho) == "eml"


def test_corte_no_valor_de_received_ainda_e_eml(tmp_path):
    dados = b"From: remetente@exemplo.test\r\nReceived: from mx.exemplo.test by " + b"x" * (BYTES_INICIO * 2) + b"\r\n\r\ncorpo"
    caminho = tmp_path / "corte-no-valor-received.eml"
    caminho.write_bytes(dados)
    assert detectar_tipo(caminho) == "eml"


def test_nome_com_espaco_no_fim_desempata_ole2_como_sem_espaco(tmp_path):
    caminho = tmp_path / "baixado.bin"
    caminho.write_bytes(OLE2)
    assert detectar_tipo(caminho, nome="Proposta.xls") == "xls"
    assert detectar_tipo(caminho, nome="Proposta.xls ") == "xls"
