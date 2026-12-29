import time

import pytest

from app.ai.detectores import dobrar, detectar, detectar_texto


def _do(texto, campo):
    return [c for c in detectar_texto(texto) if c.campo == campo]


def test_intervalo_de_a_ate_b_acha_inicio_e_fim_nas_posicoes_certas():
    texto = "A vigência é de 01/03/2026 até 31/12/2026."
    vig = _do(texto, "vigencia")
    inicio = [c for c in vig if c.valor == "inicio_referencia"]
    fim = [c for c in vig if c.valor == "data_fim"]
    assert [(c.data, c.forca) for c in inicio] == [("2026-03-01", "fraca")]
    assert [(c.data, c.forca) for c in fim] == [("2026-12-31", "forte")]
    assert texto[inicio[0].inicio:inicio[0].fim] == "01/03/2026"
    assert texto[fim[0].inicio:fim[0].fim] == "31/12/2026"
    assert inicio[0].fim <= fim[0].inicio


def test_intervalo_de_a_ate_b_por_extenso():
    vig = _do("Vigência de 1º de março de 2026 até 31 de dezembro de 2026.", "vigencia")
    assert sorted((c.valor, c.data) for c in vig) == [("data_fim", "2026-12-31"),
                                                      ("inicio_referencia", "2026-03-01")]


def test_intervalo_com_inicio_invalido_mantem_so_o_fim():
    vig = _do("Vigência de 31/02/2026 até 31/12/2026.", "vigencia")
    assert [(c.valor, c.data) for c in vig] == [("data_fim", "2026-12-31")]


def test_intervalo_com_fim_invalido_mantem_so_o_inicio():
    vig = _do("Vigência de 01/03/2026 até 31/02/2027.", "vigencia")
    assert [(c.valor, c.data) for c in vig] == [("inicio_referencia", "2026-03-01")]


def test_intervalo_com_a_em_vez_de_ate_nao_confunde_com_a_partir():
    vig = _do("A vigência de 01/03/2026 a partir de 31/12/2026 segue.", "vigencia")
    assert "data_fim" not in [c.valor for c in vig]


@pytest.mark.parametrize("frase", [
    "O prazo de entrega é até 31/03/2026.",
    "O prazo de pagamento é até 30/06/2026.",
    "O prazo de execução até 31/03/2026 será cumprido.",
])
def test_prazo_que_nao_e_vigencia_nao_vira_data_fim(frase):
    assert [c for c in _do(frase, "vigencia") if c.valor == "data_fim"] == []


def test_prazo_de_vigencia_com_quebra_de_linha_e_espacos_e_data_fim():
    achados = [c for c in _do("O prazo de\n   vigência   é   até   31/12/2026.", "vigencia") if c.valor == "data_fim"]
    assert [(c.data, c.forca) for c in achados] == [("2026-12-31", "forte")]


def test_prazo_de_entrega_e_vigencia_na_mesma_frase_acha_so_a_vigencia():
    achados = [c for c in _do("O prazo de entrega é até 31/03/2026, e a vigência é até 31/12/2026.", "vigencia")
               if c.valor == "data_fim"]
    assert [c.data for c in achados] == ["2026-12-31"]


@pytest.mark.parametrize("frase", [
    "O prazo contratual é até 31/12/2026.",
    "O prazo do contrato é até 31/12/2026.",
    "O prazo de vigência é até 31/12/2026.",
])
def test_prazo_contratual_ou_do_contrato_ate_data_e_data_fim(frase):
    achados = [c for c in _do(frase, "vigencia") if c.valor == "data_fim"]
    assert [(c.data, c.forca) for c in achados] == [("2026-12-31", "forte")]


@pytest.mark.parametrize("texto", [
    "igp" + " " * 40000 + "x",
    "igp" + " " * 20000 + "-" + " " * 20000 + "di",
    "indice geral de precos" + " " * 40000 + "x",
    "indice geral de precos" + " " * 20000 + "do" + " " * 20000 + "x",
    "indice nacional de precos ao consumidor" + " " * 40000 + "x",
    "indice nacional de precos ao consumidor" + " " * 20000 + "amplo" + " " * 20000 + "x",
    "incc" + " " * 20000 + "-" + " " * 20000 + "x",
    "ipca" + " " * 20000 + "-" + " " * 20000 + "x",
    "ipca" + " " * 20000 + "15" + " " * 20000 + "x",
    "reajuste 5" + " " * 40000 + "x",
    "reajuste 5" + " " * 40000 + "%",
    "nao" + " " * 40000 + "havera reajuste",
    "nao" + " " * 20000 + "serao" + " " * 20000 + "reajustados",
    "sem" + " " * 40000 + "reajuste",
    "precos" + " " * 20000 + "fixos" + " " * 20000 + "x",
    "manter" + " " * 40000 + "x",
    "obrig" + " " * 40000 + "x",
    "nao divulgar" + " " * 40000 + "x",
    "clausula" + " " * 40000 + "x",
    "vigencia" + " " * 20000 + "ate" + " " * 20000 + "x",
    "vigencia de" + " " * 20000 + "01/03/2026" + " " * 20000 + "x",
    "termino" + " " * 20000 + "em" + " " * 20000 + "x",
    "prazo" + " " * 20000 + "12" + " " * 20000 + "meses",
    "prazo de 12" + " " * 40000 + "(" + " " * 40000 + "x",
    "lei" + " " * 40000 + "13.709" + " " * 40000 + "x",
    "a partir de" + " " * 40000 + "x",
    "vigencia" + " " * 40000 + "e" + " " * 40000 + "x",
    "sigilo" + " " * 40000 + "bancario" + " " * 40000 + "x",
])
def test_espacos_longos_nao_passam_de_um_segundo(texto):
    inicio = time.perf_counter()
    detectar_texto(texto)
    duracao = time.perf_counter() - inicio
    assert duracao < 1.0, f"{duracao:.2f}s para {len(texto)} caracteres"


@pytest.mark.parametrize("palavra", [
    "vigorar", "encerr", "valid", "renova", "prorroga", "obrig", "confidencia", "termino", "prazo", "vigencia",
    "automaticamente renovado", "indice nacional de precos ao consumidor", "dados pessoais", "a partir de",
])
def test_palavra_chave_repetida_20k_nao_passa_de_um_segundo(palavra):
    texto = palavra * (20000 // len(palavra))
    inicio = time.perf_counter()
    detectar_texto(texto)
    duracao = time.perf_counter() - inicio
    assert duracao < 1.0, f"{duracao:.2f}s para {len(texto)} caracteres de '{palavra}' repetido"


def test_misturas_longas_sem_ponto_nao_passam_de_um_segundo():
    texto = ("vigencia de 01/03/2026 ate 01/03/2027 prazo de 12 meses reajuste de 5% ao ano lei 13.709 "
             "manterao sigilo bancario obrigacao de sigilo a partir de 01/03/2026 ") * 300
    inicio = time.perf_counter()
    detectar_texto(texto)
    assert time.perf_counter() - inicio < 1.0


def test_ipca_com_tres_espacos_no_separador_e_ipca_e():
    achados = _do("O reajuste será pelo IPCA   -   E.", "indice")
    assert [c.valor for c in achados] == ["IPCA-E"]


def test_igp_m_com_quebra_de_linha_e_igp_m():
    achados = _do("O reajuste será pelo IGP\nM, conforme a tabela.", "indice")
    assert [c.valor for c in achados] == ["IGP-M"]


def test_valor_monetario_13709_nao_e_lgpd():
    assert _do("Valor de R$ 13.709,00 pago em parcela única.", "lgpd") == []


def test_numero_13709_sem_lei_por_perto_e_fraca():
    achados = _do("Os dados seguem o número 13.709 do acervo.", "lgpd")
    assert [(c.valor, c.forca) for c in achados] == [("sim", "fraca")]


def test_indice_com_reajuste_perto_e_forte_e_longe_e_fraca():
    perto = _do("Reajuste anual pelo IPCA segue a tabela.", "indice")
    longe = _do("Reajuste." + " z" * 200 + " IPCA segue a tabela.", "indice")
    assert [c.forca for c in perto] == ["forte"]
    assert [c.forca for c in longe] == ["fraca"]


def test_sigilo_bancario_gera_um_so_candidato():
    achados = _do("Fica respeitado o sigilo bancário do fornecedor.", "confidencialidade")
    assert [(c.valor, c.forca) for c in achados] == [("sim", "fraca")]


def test_posicao_com_acento_antes_do_indice_aponta_para_o_texto_original():
    texto = "Cláusula de reajuste: índice é o IPCA, conforme a Lei."
    achados = _do(texto, "indice")
    assert [texto[c.inicio:c.fim] for c in achados] == ["IPCA"]


def test_dobrar_mantem_comprimento_em_caracteres_raros():
    for texto in ["İstanbul ß ẞ ﬁ ǅ 😀 ç é́", "́inicio", "Ǹpca ÀÉÎÕÜ", "x​IPCA", "1º 1° 1o"]:
        assert len(dobrar(texto)) == len(texto), texto


def test_entrada_so_com_espacos_ou_paginas_vazias_devolvem_vazio():
    assert detectar_texto("   \n\t  ") == []
    assert detectar({"D1": {1: ""}, "D2": {}}) == []
