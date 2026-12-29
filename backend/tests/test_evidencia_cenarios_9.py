import pytest

from app.ai.evidencia import PaginaTexto, verificar

PRE = "Cláusula sintética da prestação de serviços. "
POS = " conforme a tabela anexa ao contrato sintético vigente, sem alteração."


def _verificar(trecho: str, pagina: str, ocr: bool):
    return verificar(trecho, "D1", 1, {"D1": {1: PaginaTexto(texto=pagina, ocr=ocr)}})


def _par(trecho_base: str, trecho_alterado: str):
    return (f"o reajuste {trecho_base} sobre o valor contratado conforme a cláusula sintética vigente",
            PRE + f"o reajuste {trecho_alterado} sobre o valor contratado conforme a cláusula sintética vigente" + POS)


@pytest.mark.parametrize("ocr", [False, True], ids=["nativo", "ocr"])
@pytest.mark.parametrize("base,alterado", [
    ("2.DO REAJUSTE", "3.DO REAJUSTE"),
    ("12.DO REAJUSTE", "2.DO REAJUSTE"),
    ("2.DO REAJUSTE", "12.DO REAJUSTE"),
    ("2.DO REAJUSTE", "22.DO REAJUSTE"),
    ("1.pagamento", "2.pagamento"),
    ("2.Do", "3.Do"),
    ("2DO REAJUSTE", "3DO REAJUSTE"),
])
def test_recusa_numero_colado_alterado(base, alterado, ocr):
    trecho, pagina = _par(base, alterado)
    r = _verificar(trecho, pagina, ocr)
    assert not r.verificada, (base, alterado, r.motivo, r.score)


@pytest.mark.parametrize("ocr", [False, True], ids=["nativo", "ocr"])
@pytest.mark.parametrize("base,alterado", [
    ("12.MESES", "13.MESES"),
    ("12.MESES", "21.MESES"),
    ("5.DIAS", "6.DIAS"),
    ("5.DIAS", "50.DIAS"),
    ("12-meses", "13-meses"),
    ("3.dias úteis", "3.dias corridos"),
])
def test_recusa_numero_com_unidade_alterado(base, alterado, ocr):
    trecho, pagina = _par(base, alterado)
    r = _verificar(trecho, pagina, ocr)
    assert not r.verificada, (base, alterado, r.motivo, r.score)


@pytest.mark.parametrize("ocr", [False, True], ids=["nativo", "ocr"])
@pytest.mark.parametrize("base,alterado", [
    ("valor de 1.000 reais por mês", "valor de 1.001 reais por mês"),
    ("multa de R$5.000,00 pela rescisão", "multa de R$5.500,00 pela rescisão"),
    ("multa de R$5.000 pela rescisão", "multa de R$5.500 pela rescisão"),
    ("conforme cláusula 2.1 do contrato", "conforme cláusula 2.2 do contrato"),
    ("contrato CT-2024 de serviços técnicos", "contrato CT-2025 de serviços técnicos"),
    ("prazo de 12-meses corridos", "prazo de 13-meses corridos"),
    ("conforme art. 5º do contrato", "conforme art. 6º do contrato"),
    ("reajuste pelo IGP-M do mês anterior", "reajuste pelo IPCA do mês anterior"),
    ("reajuste IGP-M/FGV do mês anterior", "reajuste IPCA/IBGE do mês anterior"),
])
def test_recusa_termos_criticos_alterados(base, alterado, ocr):
    trecho, pagina = _par(base, alterado)
    r = _verificar(trecho, pagina, ocr)
    assert not r.verificada, (base, alterado, r.motivo, r.score)


@pytest.mark.parametrize("ocr", [False, True], ids=["nativo", "ocr"])
@pytest.mark.parametrize("base,alterado", [
    ("2.nao será aplicado", "2.sim será aplicado"),
    ("2.nao será aplicado", "3.nao será aplicado"),
    ("3.mensal", "3.anual"),
    ("3.mensal", "4.mensal"),
    ("2.semestral", "2.trimestral"),
    ("1.primeiro", "1.segundo"),
    ("2.anual", "2.bienal"),
    ("1.um", "1.dois"),
])
def test_recusa_negacao_e_palavra_critica_coladas(base, alterado, ocr):
    trecho, pagina = _par(base, alterado)
    r = _verificar(trecho, pagina, ocr)
    assert not r.verificada, (base, alterado, r.motivo, r.score)


@pytest.mark.parametrize("trecho_ocr", ["Z.DO REAJUSTE", "l.DO REAJUSTE", "S.DO REAJUSTE"])
def test_recusa_numero_colado_lido_como_letra_no_ocr(trecho_ocr):
    trecho, pagina = _par("2.DO REAJUSTE", trecho_ocr)
    r = _verificar(trecho, pagina, ocr=True)
    assert not r.verificada, (trecho_ocr, r.motivo, r.score)


def test_recusa_numero_nao_colado_alterado_junto_com_colado():
    trecho = "o reajuste 2.DO REAJUSTE de 5% ao ano sobre o valor contratado conforme a cláusula sintética"
    pagina = PRE + "o reajuste 2.DO REAJUSTE de 6% ao ano sobre o valor contratado conforme a cláusula sintética" + POS
    for ocr in (False, True):
        r = _verificar(trecho, pagina, ocr)
        assert not r.verificada, (ocr, r.motivo, r.score)


@pytest.mark.parametrize("ocr", [False, True], ids=["nativo", "ocr"])
@pytest.mark.parametrize("texto", [
    "2.DO REAJUSTE dos preços será anual",
    "1.pagamento devido na data acordada",
    "12.MESES após a assinatura do contrato",
    "R$5.000 de multa pela rescisão antecipada",
    "conforme cláusula 2.1 do contrato sintético",
    "contrato CT-2024 de serviços técnicos sintéticos",
    "conforme art. 5º do contrato sintético",
    "2.nao será aplicado conforme o contrato",
])
def test_controle_texto_identico_com_numero_colado_aceito(texto, ocr):
    pagina = PRE + "Texto " + texto + " final da cláusula." + POS
    r = _verificar(texto, pagina, ocr)
    assert r.verificada, (texto, r.motivo, r.score)


def test_controle_trecho_sem_numero_colado_aceito_nativo():
    pagina = PRE + "Título 2.DO REAJUSTE do contrato sintético, sem alteração." + POS
    r = _verificar("DO REAJUSTE do contrato sintético, sem alteração.", pagina, ocr=False)
    assert r.verificada, (r.motivo, r.score)


def test_controle_letras_coladas_alteradas_em_nativo_recusadas():
    trecho, pagina = _par("2.DO REAJUSTE", "2.DA REAJUSTE")
    r = _verificar(trecho, pagina, ocr=False)
    assert not r.verificada, (r.motivo, r.score)


def test_controle_numero_colado_ocr_com_outro_numero_recusado_mesmo_com_letras_iguais():
    trecho, pagina = _par("3.DO REAJUSTE", "2.DO REAJUSTE")
    r = _verificar(trecho, pagina, ocr=True)
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


def test_controle_motivo_numero_diferente_no_par_longo():
    trecho, pagina = _par("2.DO REAJUSTE", "3.DO REAJUSTE")
    r = _verificar(trecho, pagina, ocr=False)
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


@pytest.mark.parametrize("alterado", ["3.DA REAJUSTE", "12.DO REAJUSTE", "3.DO. REAJUSTE"])
def test_observacao_ocr_numero_colado_com_letra_tolerada_continua_recusando_numero(alterado):
    trecho, pagina = _par("2.DO REAJUSTE", alterado)
    r = _verificar(trecho, pagina, ocr=True)
    assert not r.verificada, (alterado, r.motivo, r.score)
