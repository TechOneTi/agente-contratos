import pytest

from app.ai.evidencia import PaginaTexto, verificar

S = "Cláusula sintética. "
L = " A parte contratante pagará o valor acordado na forma descrita nesta cláusula sintética."


def pag(texto: str, ocr: bool = False) -> PaginaTexto:
    return PaginaTexto(texto=texto, ocr=ocr)


def _na_pagina(trecho: str, pagina: str, ocr: bool = False):
    return verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})


@pytest.mark.parametrize("trecho,pagina", [
    ("DO REAJUSTE", "Cláusula sintética.\n2.DO REAJUSTE\nO valor será reajustado."),
    ("pagamento devido", "Cláusula sintética. 1.pagamento devido na data."),
    ("Do reajuste anual será aplicado", "Cláusula sintética. 3.Do reajuste anual será aplicado."),
])
def test_falha_numero_colado_a_palavra_nao_recusa_trecho_correto_nativo(trecho, pagina):
    r = _na_pagina(trecho, pagina, ocr=False)
    assert r.verificada, (trecho, r.motivo, r.score)


@pytest.mark.xfail(strict=True, reason="Limitação aceita (recusa conservadora: vai para revisão)")
@pytest.mark.parametrize("trecho,pagina", [
    ("Anna Ltda, com sede na cidade", "Cláusula sintética. contrato com Sant'Anna Ltda, com sede na cidade."),
    ("água limpa do rio sintético", "Cláusula sintética. a d'água limpa do rio sintético."),
    ("pagamento mensal devido", "Cláusula sintética. o termo“pagamento mensal devido”."),
])
def test_falha_apostrofo_e_aspas_coladas_sao_borda_nativo(trecho, pagina):
    r = _na_pagina(trecho, pagina, ocr=False)
    assert r.verificada, (trecho, r.motivo, r.score)


@pytest.mark.xfail(strict=True, reason="Limitação aceita (só OCR, diferença de uma letra de plural na borda)")
@pytest.mark.parametrize("trecho,pagina", [
    ("reajuste anual será aplicado pelo índice acordado",
     "Cláusula sintética. Os reajustes anual será aplicado pelo índice acordado."),
    ("pagamento será feito em dia útil pelo contratante",
     "Cláusula sintética. O pagamentos será feito em dia útil pelo contratante."),
])
def test_falha_ocorrencia_ocr_comeca_no_meio_da_palavra(trecho, pagina):
    r = _na_pagina(trecho, pagina, ocr=True)
    assert not r.verificada or not pagina[r.inicio - 1].isalnum(), (
        trecho[:30], r.motivo, r.inicio, pagina[max(0, (r.inicio or 1) - 4):(r.inicio or 0) + 4])


@pytest.mark.parametrize("trecho,pagina", [
    ("R$ 100,00 por mês", S + "O valor é R$ 100,00 por mês."),
    ("(R$ 100,00)", S + "Valor (R$ 100,00) mensal."),
    ("5% ao ano", S + "reajuste de 5% ao ano."),
    ("§ 2º do art. 5", S + "conforme § 2º do art. 5 do contrato."),
    ("§2º do art. 5", S + "conforme §2º do art. 5 do contrato."),
    ("2º do art. 5", S + "conforme § 2º do art. 5 do contrato."),
    ('"pagamento" mensal', S + 'o "pagamento" mensal é devido.'),
    ("“reajuste anual”", S + "o “reajuste anual” será aplicado."),
    ("(art. 5)", S + "conforme (art. 5) acima."),
    ("item 3)", S + "vide item 3) da cláusula."),
    ("- pagamento mensal", S + "- pagamento mensal devido."),
    ("2026/2027", S + "ano 2026/2027."),
    ("Sant'Anna Ltda", S + "contrato com Sant'Anna Ltda."),
    ("12345", S + "contrato nº 12345."),
    ("R$ 100,00", S + "valor R$\u00a0100,00."),
    ("pagamento", S + "pagamen\u00adto mensal"),
    ("1.500,00", S + "valor de 1.500,00."),
    ("aviso de 30 dias", S + "pré-aviso de 30 dias."),
    ("Do reajuste anual", S + "3. Do reajuste anual será aplicado."),
    ("reajuste", S + "cláusula reajuste: anual"),
    ("pagamento", S + "item 1. pagamento devido."),
])
def test_controle_fronteiras_legitimas_nativo_aceitas(trecho, pagina):
    r = _na_pagina(trecho, pagina, ocr=False)
    assert r.verificada, (trecho, r.motivo, r.score)


@pytest.mark.parametrize("trecho,pagina", [
    ("pagamento será feito", S + "O pagamentos será feito."),
    ("gamento será feito em dia útil", S + "O pagamento será feito em dia útil."),
    ("agamento será feito em dia útil", S + "O pagamento será feito em dia útil."),
    ("será feito em dia útil pelo contrata", S + "O pagamento será feito em dia útil pelo contratante."),
    ("O reajuste será anual", S + "O reajuste não será anual."),
    ("pagamento sem juros", S + "pagamento com juros."),
    ("R$ 1.500,00", S + "valor R$ 1.500,01."),
    ("reajuste de 5%", S + "reajuste de 5,5%."),
    ("valor do contrato", S + "o valor de contrato é."),
    ("o pagamento mensal será", S + "o pagamento mensal e anual será."),
])
def test_controle_corte_e_alteracao_nativo_recusados(trecho, pagina):
    r = _na_pagina(trecho, pagina, ocr=False)
    assert not r.verificada, (trecho, r.motivo, r.score)


def test_controle_corte_no_comeco_de_pagina_seguinte_recusado_nativo():
    paginas = {"D1": {1: pag("Cláusula sintética. O pagamento"), 2: pag("deverá ser feito em dia útil.")}}
    r = verificar("agamento deverá ser feito em dia útil", "D1", 1, paginas)
    assert not r.verificada, (r.motivo, r.score)


def test_controle_juncao_com_simbolo_monetario_aceita_nativo():
    paginas = {"D1": {1: pag("Cláusula sintética. Valor R$"), 2: pag("100,00 por mês, conforme a tabela.")}}
    r = verificar("R$ 100,00 por mês", "D1", 1, paginas)
    assert r.verificada and r.paginas_encontradas == (1, 2), (r.motivo, r.paginas_encontradas)


@pytest.mark.parametrize("trecho_meio,pagina_meio,esperado", [
    ("doze mil reais no período", "doze mi| reais no período", True),
    ("doze meses após a data", "doze mesQs após a data", True),
    ("doze meses após a data", "doze mesqs após a data", False),
    ("doze meses após a data", "doze m|eses após a data", False),
    ("doze meses após a data", "doze mes|s após a data", False),
    ("doze meses após a data", "doze me! após a data", False),
    ("reajuste mensal conforme", "reajuste mental| conforme", False),
    ("doze meses após a data", "doze me5es após a data", False),
])
def test_controle_ruido_no_ponto_da_troca_em_ocr(trecho_meio, pagina_meio, esperado):
    r = _na_pagina(trecho_meio + L, "Cláusula sintética. " + pagina_meio + L, ocr=True)
    assert r.verificada is esperado, (trecho_meio, pagina_meio, r.motivo, r.score)


PAGINA_COMPOSTA = S + "O prazo de pré-\naviso é de 30 dias."


@pytest.mark.parametrize("trecho,pagina,esperado", [
    ("O prazo de préaviso é de 30 dias.", PAGINA_COMPOSTA, True),
    ("O prazo de pré-aviso é de 30 dias.", PAGINA_COMPOSTA, True),
    ("PRÉ-AVISO de 30 dias", S + "O PRÉ-\nAVISO de 30 dias.", True),
    ("2026-2027 ano", S + "ano 2026-\n2027 ano.", True),
    ("pré-aviso é de 30 dias", S + "pré-aviso é de 30 dias.", True),
    ("préaviso é de 30 dias", S + "pré-aviso é de 30 dias.", False),
    ("pré aviso é de 30 dias", PAGINA_COMPOSTA, False),
])
def test_controle_hifen_de_composta_nativo(trecho, pagina, esperado):
    r = _na_pagina(trecho, pagina, ocr=False)
    assert r.verificada is esperado, (trecho, r.motivo, r.score)


@pytest.mark.parametrize("trecho", [
    "O prazo de préaviso é de 30 dias.",
    "O prazo de pré-aviso é de 30 dias.",
])
def test_controle_hifen_de_composta_posicao_aponta_a_regiao(trecho):
    r = _na_pagina(trecho, PAGINA_COMPOSTA, ocr=False)
    assert r.verificada, (trecho, r.motivo)
    assert PAGINA_COMPOSTA[r.inicio:r.fim] == "O prazo de pré-\naviso é de 30 dias.", (r.inicio, r.fim)
