import time

import pytest

from app.ai.detectores import detectar, detectar_texto


def _do(achados, campo):
    return [c for c in achados if c.campo == campo]


@pytest.mark.parametrize("texto, iso", [
    ("O contrato vigorará até 29/02/2024.", "2024-02-29"),
    ("O contrato vigorará até 29 de fevereiro de 2028.", "2028-02-29"),
    ("VIGORARÁ ATÉ 31/12/2026.", "2026-12-31"),
    ("O contrato vigorará até 1/1/2027.", "2027-01-01"),
])
def test_datas_validas_viram_iso(texto, iso):
    achados = _do(detectar_texto(texto), "vigencia")
    assert [(c.valor, c.data, c.forca) for c in achados] == [("data_fim", iso, "forte")]


@pytest.mark.parametrize("texto", [
    "O contrato vigorará até 29/02/2026.",
    "O contrato vigorará até 30 de fevereiro de 2026.",
    "O contrato vigorará até 32 de dezembro de 2026.",
    "O contrato vigorará até 31/12/26.",
    "O contrato vigorará até 00/01/2026.",
])
def test_datas_invalidas_nao_viram_data_fim(texto):
    assert _do(detectar_texto(texto), "vigencia") == []


@pytest.mark.parametrize("texto, meses", [
    ("O contrato terá prazo de dezoito meses.", 18),
    ("O contrato terá prazo de quarenta e oito meses.", 48),
    ("O contrato terá prazo de um ano.", 12),
    ("O contrato terá prazo de três anos.", 36),
    ("O contrato terá prazo de dez anos.", 120),
])
def test_prazo_por_extenso_converte_para_meses(texto, meses):
    achados = _do(detectar_texto(texto), "vigencia")
    assert [(c.valor, c.meses, c.forca) for c in achados] == [("prazo_meses", meses, "forte")]


def test_percentual_de_multa_com_reajuste_perto_fica_fraca():
    achados = _do(detectar_texto("Em caso de reajuste, multa de 2% ao mês sobre o valor."), "indice")
    assert [(c.valor, c.forca) for c in achados] == [("percentual_fixo", "fraca")]


def test_multa_sem_palavra_de_reajuste_nao_acha_indice():
    assert _do(detectar_texto("Em caso de atraso, multa de 2% ao ano sobre o valor."), "indice") == []


def test_percentual_anual_com_reajuste_antes_e_forte():
    achados = _do(detectar_texto("O reajuste anual de 5% será aplicado."), "indice")
    assert [(c.valor, c.forca, c.percentual) for c in achados] == [("percentual_fixo", "forte", 5.0)]


def test_nao_haverá_reajuste_nao_gera_sem_reajuste_em_frase_afirmativa():
    assert _do(detectar_texto("Haverá reajuste anual pelo IPCA."), "sem_reajuste") == []


def test_documento_fora_do_padrao_vai_depois_dos_numerados():
    paginas = {"anexo": {1: "Reajuste pelo IPCA."}, "D2": {1: "Reajuste pelo IGP-M."}}
    assert [c.documento for c in detectar(paginas)] == ["D2", "anexo"]


def test_detectar_nao_altera_o_dicionario_de_entrada():
    paginas = {"D1": {1: "Reajuste pelo IPCA e sigilo bancário."}}
    copia = {"D1": {1: paginas["D1"][1]}}
    detectar(paginas)
    assert paginas == copia


def test_candidato_guarda_documento_e_pagina_no_ponto_certo():
    paginas = {"D1": {1: "Sem nada."}, "D3": {2: "Lei 13.709/2018."}}
    achados = detectar(paginas)
    assert [(c.documento, c.pagina, c.campo) for c in achados] == [("D3", 2, "lgpd")]


@pytest.mark.parametrize("texto", [
    "valid" * 2000,
    "renova" * 6000,
], ids=["valid-10k", "renova-36k"])
def test_palavra_longa_sem_espaco_nao_estoura_o_tempo(texto):
    inicio = time.perf_counter()
    detectar_texto(texto)
    duracao = time.perf_counter() - inicio
    assert duracao < 2.0, f"{duracao:.1f}s para {len(texto)} caracteres"


def test_sigilo_bancario_nao_apaga_forca_forte_de_confidencialidade():
    texto = "As partes manterão sigilo bancário e confidencialidade das informações."
    achados = _do(detectar_texto(texto), "confidencialidade")
    assert any(c.forca == "forte" for c in achados), [(c.forca, texto[c.inicio:c.fim]) for c in achados]
    assert any(c.forca == "fraca" and texto[c.inicio:c.fim] == "sigilo bancário" for c in achados)


@pytest.mark.xfail(strict=True, reason="Negação não é tratada: 'Não há cláusula de confidencialidade' vira forte sim.")
def test_negacao_de_clausula_de_confidencialidade_nao_e_forte_sim():
    achados = _do(detectar_texto("Não há cláusula de confidencialidade neste contrato."), "confidencialidade")
    assert not any(c.forca == "forte" for c in achados)


def test_vigencia_de_inicio_a_fim_acha_data_fim():
    achados = _do(detectar_texto("Vigência de 01/01/2026 a 31/12/2026."), "vigencia")
    fins = [(c.valor, c.data, c.forca) for c in achados if c.valor == "data_fim"]
    assert ("data_fim", "2026-12-31", "forte") in fins
    assert len(fins) == 1


def test_vigencia_de_12_meses_sem_a_palavra_prazo_acha_prazo():
    achados = _do(detectar_texto("A vigência do contrato é de 12 meses."), "vigencia")
    assert [(c.valor, c.meses, c.forca) for c in achados] == [("prazo_meses", 12, "forte")]


def test_a_partir_do_dia_acha_inicio_de_referencia():
    achados = _do(detectar_texto("O contrato vigorará a partir do dia 01/03/2026."), "vigencia")
    assert [(c.valor, c.data) for c in achados] == [("inicio_referencia", "2026-03-01")]


def test_numero_13709_sem_lei_nao_e_lgpd_forte():
    achados = _do(detectar_texto("Processo 13709/2026 em tramitação."), "lgpd")
    assert not any(c.forca == "forte" for c in achados)


@pytest.mark.xfail(strict=True, reason="'IPCA E' sem hífen (OCR ou digitação) é lido como IPCA, não IPCA-E.")
def test_ipca_e_sem_hifen_e_ipca_e():
    achados = _do(detectar_texto("O reajuste será pelo IPCA E."), "indice")
    assert [c.valor for c in achados] == ["IPCA-E"]


@pytest.mark.xfail(strict=True, reason="'nenhum reajuste' não é negação na regra ('não haverá reajuste' exato).")
def test_nao_havera_nenhum_reajuste_e_sem_reajuste():
    achados = _do(detectar_texto("Não haverá nenhum reajuste no período."), "sem_reajuste")
    assert [c.forca for c in achados] == ["forte"]


def test_nome_por_extenso_do_ipca_e_com_sigla_ipca_e_nao_gera_ipca():
    texto = "Índice Nacional de Preços ao Consumidor Amplo (IPCA-E)."
    valores = {c.valor for c in _do(detectar_texto(texto), "indice")}
    assert valores == {"IPCA-E"}, valores
