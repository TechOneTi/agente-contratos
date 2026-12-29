from app.ai.evidencia import PaginaTexto, verificar

T_BORDA = "Os preços serão reajustados pelo IPCA"
PAGINA_IPCA_E = "Abertura sintética. Os preços serão reajustados pelo IPCA-E acumulado no período de doze meses."

CTX_A = "Cabeçalho sintético do contrato número um, com as partes identificadas de forma genérica. "
CTX_B = " Cláusula final sintética sobre o prazo de entrega dos produtos e sobre a forma de pagamento acordada."
T_LONGO = ("O reajuste anual dos preços será calculado pelo IPCA acumulado nos doze meses anteriores ao aniversário "
           "do contrato, aplicado a partir do mês seguinte ao da assinatura do termo aditivo vigente.")


def pag(texto: str, ocr: bool = False) -> PaginaTexto:
    return PaginaTexto(texto=texto, ocr=ocr)


def test_t15t2_truncado_antes_de_ipca_e_recusado():
    r = verificar(T_BORDA, "D1", 1, {"D1": {1: pag(PAGINA_IPCA_E)}})
    assert not r.verificada, (r.motivo, r.score, r.inicio, r.fim)
    assert r.motivo == "indice_diferente"


def test_t15t2_truncado_antes_de_ipca_15_recusado():
    pagina = PAGINA_IPCA_E.replace("IPCA-E", "IPCA-15")
    r = verificar(T_BORDA, "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada, (r.motivo, r.score, r.inicio, r.fim)
    assert r.motivo == "indice_diferente"


def test_t15t2_numero_truncado_antes_de_faixa_recusado():
    r = verificar("O prazo será de 5", "D1", 1, {"D1": {1: pag("Abertura. O prazo será de 5-6 meses, conforme a tabela.")}})
    assert not r.verificada, (r.motivo, r.score, r.inicio, r.fim)
    assert r.motivo == "numero_diferente"


def test_t15t2_hifen_de_quebra_nao_apaga_ipca_e():
    trecho = "Os preços serão reajustados anualmente pelo IPCA acumulado no período de doze meses."
    pagina = "Abertura. Os preços serão reajustados anualmente pelo IPCA-\nE acumulado no período de doze meses."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada, (r.motivo, r.score)
    assert r.motivo == "indice_diferente"


def test_t15t2_cauda_inventada_com_pagina_continuando_recusada():
    trecho = T_LONGO + " Ver anexo."
    pagina = CTX_A + T_LONGO + CTX_B
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=False)}})
    assert not r.verificada and r.motivo == "nao_encontrado", (r.motivo, r.score, r.inicio, r.fim)


def test_t15t2_controle_inpc_x_ipca_recusado_em_nativo_e_ocr():
    casos = [
        ("O reajuste será pelo INPC acumulado nos últimos doze meses do contrato.",
         "Abertura. O reajuste será pelo IPCA acumulado nos últimos doze meses do contrato."),
        ("O reajuste será pelo IPCA acumulado nos últimos doze meses do contrato.",
         "Abertura. O reajuste será pelo INPC acumulado nos últimos doze meses do contrato."),
    ]
    for trecho, pagina in casos:
        for ocr in (False, True):
            r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
            assert not r.verificada and r.motivo == "indice_diferente", (trecho, ocr, r.motivo, r.score)


def test_t15t2_controle_r_mil_x_r_11_mil_recusado_nos_dois_sentidos():
    trecho_a = "O valor mensal será de R$ 1.500,00 pago no quinto dia útil do mês seguinte."
    trecho_b = "O valor mensal será de R$ 11.500,00 pago no quinto dia útil do mês seguinte."
    for ocr in (False, True):
        r = verificar(trecho_a, "D1", 1, {"D1": {1: pag("Abertura. " + trecho_b, ocr)}})
        assert not r.verificada and r.motivo == "numero_diferente", (ocr, r.motivo, r.score)
        r = verificar(trecho_b, "D1", 1, {"D1": {1: pag("Abertura. " + trecho_a, ocr)}})
        assert not r.verificada and r.motivo == "numero_diferente", (ocr, r.motivo, r.score)


def test_t15t2_controle_numero_em_junção_de_paginas_recusado():
    pagina_1 = "Abertura sintética sobre o objeto do contrato."
    pagina_2 = "Cláusula de reajuste sintética que trata do valor de 15% sobre o contrato firmado."
    trecho = ("Abertura sintética sobre o objeto do contrato. Cláusula de reajuste sintética que trata do valor "
              "de 5% sobre o contrato firmado.")
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina_1), 2: pag(pagina_2)}})
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


def test_t15t2_controle_frase_inteira_com_hifen_de_linha_aceita():
    trecho = "Os preços serão reajustados pelo IPCA-E acumulado no período de doze meses."
    pagina = "Abertura. Os preços serão reajustados pelo IPCA-\nE acumulado no período de doze meses."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina)}})
    assert r.verificada and r.motivo == "exato", (r.motivo, r.score)


def test_t15t2_controle_trecho_vazio_e_curto_parecido():
    assert verificar("", "D1", 1, {"D1": {1: pag("Texto sintético.")}}).motivo == "trecho_vazio"
    assert verificar("   ", "D1", 1, {"D1": {1: pag("Texto sintético.")}}).motivo == "trecho_vazio"
    r = verificar("IGP-DI anual", "D1", 1, {"D1": {1: pag("Reajuste pelo IGP-M anual, sintético.")}})
    assert not r.verificada and r.motivo == "curto_sem_igualdade"


def test_t15t2_controle_documento_sem_texto_enviado_nao_quebra():
    r = verificar("Cláusula sintética sobre o objeto do contrato firmado.", "D7", 2,
                  {"D1": {1: pag("Outra cláusula sintética sem relação.")}})
    assert not r.verificada and r.motivo == "nao_encontrado" and r.documento_encontrado is None
