from app.ai.evidencia import PaginaTexto, verificar

CTX_A = "Abertura sintética do contrato, com as partes identificadas de forma genérica. "
CTX_B = " Cláusula final sintética sobre o prazo de entrega dos produtos e sobre a forma de pagamento acordada."
FRASE = "O reajuste anual dos preços será calculado pelo {} acumulado nos doze meses anteriores ao aniversário do contrato."


def conferir(trecho: str, pagina: str, ocr: bool = False):
    return verificar(trecho, "D1", 1, {"D1": {1: PaginaTexto(texto=pagina, ocr=ocr)}})


def test_t15t4_indice_combinado_no_mesmo_token_trocado_recusado():
    for sep in ("/", "-", ","):
        trecho = FRASE.format("IPCA" + sep + "IGP-M")
        pagina = CTX_A + FRASE.format("IPCA" + sep + "IGP-DI") + CTX_B
        for ocr in (False, True):
            r = conferir(trecho, pagina, ocr)
            assert not r.verificada and r.motivo == "indice_diferente", (sep, ocr, r.motivo, r.score)


def test_t15t4_indice_combinado_no_mesmo_token_recusado_no_sentido_contrario():
    trecho = FRASE.format("IPCA/IGP-DI")
    pagina = CTX_A + FRASE.format("IPCA/IGP-M") + CTX_B
    for ocr in (False, True):
        r = conferir(trecho, pagina, ocr)
        assert not r.verificada and r.motivo == "indice_diferente", (ocr, r.motivo, r.score)


def test_t15t4_sinal_negativo_recusado():
    trecho = FRASE.format("5%")
    for pagina_num in ("-5%", "−5%"):
        for ocr in (False, True):
            r = conferir(trecho, CTX_A + FRASE.format(pagina_num) + CTX_B, ocr)
            assert not r.verificada and r.motivo == "numero_diferente", (pagina_num, ocr, r.motivo, r.score)


def test_t15t4_fronteira_moeda_por_extenso_recusada():
    trecho = FRASE.format("valor de 1.500,00 reais")
    pagina = CTX_A + FRASE.format("valor de 1.500,00 dólares") + CTX_B
    for ocr in (False, True):
        r = conferir(trecho, pagina, ocr)
        assert not r.verificada, (ocr, r.motivo, r.score)


def test_t15t4_fronteira_unidade_por_extenso_recusada_em_ocr():
    trecho = FRASE.format("prazo de 12 semanas")
    pagina = CTX_A + FRASE.format("prazo de 12 trimestres") + CTX_B
    r = conferir(trecho, pagina, ocr=True)
    assert not r.verificada, (r.motivo, r.score)


def test_t15t4_fronteira_indices_fora_da_lista_recusados():
    trecho = FRASE.format("IGP-OG")
    pagina = CTX_A + FRASE.format("IGP-S") + CTX_B
    for ocr in (False, True):
        r = conferir(trecho, pagina, ocr)
        assert not r.verificada, (ocr, r.motivo, r.score)


def test_t15t4_controle_frase_de_80_caracteres_com_uma_letra_a_menos_aceita():
    trecho = "O reajuste anual será calculado pelo IPCA acumulado nos meses anteriores ao reaj"
    assert len(trecho) == 80, len(trecho)
    pagina = trecho.replace("calculado", "calculad", 1)
    r = conferir(trecho, pagina, ocr=True)
    assert r.verificada and r.motivo == "aproximado", (r.motivo, r.score)


def test_t15t4_controle_percentual_com_espaco_antes_do_sinal_aceito():
    for ocr in (False, True):
        r = conferir(FRASE.format("5%"), CTX_A + FRASE.format("5 %") + CTX_B, ocr)
        assert r.verificada, (ocr, r.motivo, r.score)


def test_t15t4_controle_indice_combinado_igual_aceito():
    trecho = FRASE.format("IPCA/IGP-M")
    for ocr in (False, True):
        r = conferir(trecho, CTX_A + trecho + CTX_B, ocr)
        assert r.verificada, (ocr, r.motivo, r.score)


def test_t15t4_controle_ipca_15_com_travessao_e_espacos_aceito():
    r = conferir(FRASE.format("IPCA-15"), CTX_A + FRASE.format("IPCA – 15") + CTX_B)
    assert r.verificada, (r.motivo, r.score)


def test_t15t4_controle_sinal_negativo_igual_aceito():
    trecho = FRASE.format("-5%")
    r = conferir(trecho, CTX_A + trecho + CTX_B)
    assert r.verificada, (r.motivo, r.score)
