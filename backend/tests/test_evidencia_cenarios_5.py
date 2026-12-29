import pytest

from app.ai.evidencia import PaginaTexto, verificar

BASE_A = ("Cláusula sintética de reajuste: o valor do contrato será atualizado conforme a variação do índice oficial "
          "apurado pelo órgão competente, observadas as condições gerais de contratação e as regras de vigência "
          "previstas nesta cláusula, sem prejuízo das demais obrigações ")
BASE_B = " pactuadas entre as partes nos termos da lei aplicável e do instrumento vigente."


def _par(meio_trecho: str, meio_pagina: str, ocr: bool = False):
    trecho = BASE_A + meio_trecho + BASE_B
    pagina = BASE_A + meio_pagina + BASE_B
    return verificar(trecho, "D1", 1, {"D1": {1: PaginaTexto(texto=pagina, ocr=ocr)}}, 95.0, 88.0)


def _controle(meio: str) -> None:
    r = _par(meio, meio)
    assert r.verificada and r.motivo == "exato", (r.motivo, r.score)


@pytest.mark.parametrize("correto,errado", [
    ("anualmente", "mensalmente"),
    ("trimestralmente", "semestralmente"),
    ("diariamente", "semanalmente"),
    ("bimestralmente", "quinzenalmente"),
    ("a.a.", "a.m."),
    ("p.a.", "p.m."),
])
def test_t15t5_falha_periodicidade_por_adverbio_trocada_recusada(correto, errado):
    _controle(f"O reajuste será {correto} pelo índice oficial")
    r = _par(f"O reajuste será {correto} pelo índice oficial", f"O reajuste será {errado} pelo índice oficial")
    assert not r.verificada, (correto, errado, r.motivo, r.score)
    assert r.motivo == "numero_diferente", (correto, errado, r.motivo, r.score)


def test_t15t5_falha_data_por_extenso_com_mes_trocado_recusada():
    _controle("A vigência vai até 31 de dezembro de 2026")
    r = _par("A vigência vai até 31 de dezembro de 2026", "A vigência vai até 31 de janeiro de 2026")
    assert not r.verificada, (r.motivo, r.score)
    assert r.motivo == "numero_diferente", (r.motivo, r.score)


@pytest.mark.parametrize("correto,errado", [
    ("prazo de cinco dias úteis para pagamento", "prazo de dez dias úteis para pagamento"),
    ("pagamento em trinta dias da nota fiscal", "pagamento em sessenta dias da nota fiscal"),
    ("no primeiro ano de vigência do contrato", "no segundo ano de vigência do contrato"),
])
def test_t15t5_falha_numero_por_extenso_trocado_recusado(correto, errado):
    _controle(correto)
    r = _par(correto, errado)
    assert not r.verificada, (r.motivo, r.score)
    assert r.motivo == "numero_diferente", (r.motivo, r.score)


def test_t15t5_falha_simbolo_de_moeda_trocado_recusado():
    _controle("o valor mensal de $ 100,00 será pago")
    r = _par("o valor mensal de $ 100,00 será pago", "o valor mensal de £ 100,00 será pago")
    assert not r.verificada, (r.motivo, r.score)


def test_t15t5_falha_moeda_omitida_na_pagina_recusada():
    _controle("o valor mensal de $ 100,00 será pago")
    r = _par("o valor mensal de $ 100,00 será pago", "o valor mensal de 100,00 será pago")
    assert not r.verificada, (r.motivo, r.score)


def test_t15t5_falha_unidade_de_tempo_fora_da_lista_recusada():
    _controle("prazo de 12 horas para resposta")
    r = _par("prazo de 12 horas para resposta", "prazo de 12 minutos para resposta")
    assert not r.verificada, (r.motivo, r.score)


def test_t15t5_pendencia_indice_fora_da_lista_em_minuscula_recusado():
    _controle("o reajuste segue o índice igp-og oficial")
    r = _par("o reajuste segue o índice igp-og oficial", "o reajuste segue o índice igp-s oficial")
    assert not r.verificada, (r.motivo, r.score)


@pytest.mark.parametrize("trecho,pagina", [
    ("prazo de 12 meses para resposta", "prazo de 12 MESES para resposta"),
    ("reajuste pelo IGP-M", "reajuste pelo IGP-M/FGV"),
    ("reajuste pelo IPCA", "reajuste pelo IPCA/IBGE"),
    ("pagamento de R$ 100,00 por mês", "pagamento de R$100,00 por mês"),
])
def test_t15t5_controle_mesmo_termo_com_outra_forma_aceito(trecho, pagina):
    _controle(trecho)
    r = _par(trecho, pagina)
    assert r.verificada, (r.motivo, r.score)


def test_t15t5_controle_numero_igual_com_palavra_comum_diferente_recusado():
    _controle("o reajuste será feito pelo índice oficial")
    r = _par("o reajuste será feito pelo índice oficial", "o reajuste será efetuado pelo índice oficial")
    assert not r.verificada, (r.motivo, r.score)
