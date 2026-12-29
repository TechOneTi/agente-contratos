from app.ai.evidencia import PaginaTexto, verificar

CTX_A = "Abertura sintética do contrato, com as partes identificadas de forma genérica. "
CTX_B = " Cláusula final sintética sobre o prazo de entrega dos produtos e sobre a forma de pagamento acordada."
FRASE = "O reajuste anual dos preços será calculado pelo {} acumulado nos doze meses anteriores ao aniversário do contrato."


def pag(texto: str, ocr: bool = False) -> PaginaTexto:
    return PaginaTexto(texto=texto, ocr=ocr)


def conferir(trecho: str, pagina: str, ocr: bool = False):
    return verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr)}})


def test_t15t3_separador_unicode_ou_sublinhado_no_indice_recusado():
    trecho = FRASE.format("IPCA")
    for separador in ("‑", "‐", "−", "_"):
        pagina = CTX_A + FRASE.format("IPCA" + separador + "E") + CTX_B
        for ocr in (False, True):
            r = conferir(trecho, pagina, ocr)
            assert not r.verificada and r.motivo == "indice_diferente", (repr(separador), ocr, r.motivo, r.score)


def test_t15t3_ipc_com_barra_fipe_nao_e_ipc():
    casos = [("IPC", "IPC/FIPE"), ("INCC", "INCC/DI")]
    for trecho_indice, pagina_indice in casos:
        for ocr in (False, True):
            r = conferir(FRASE.format(trecho_indice), CTX_A + FRASE.format(pagina_indice) + CTX_B, ocr)
            assert not r.verificada and r.motivo == "indice_diferente", (trecho_indice, pagina_indice, ocr, r.motivo)


def test_t15t3_percentual_sem_sinal_recusado():
    trecho = "O reajuste anual será de 5% sobre o valor vigente, aplicado a cada aniversário do contrato firmado."
    pagina = trecho.replace("de 5% sobre", "de 5 sobre")
    for ocr in (False, True):
        r = conferir(trecho, CTX_A + pagina + CTX_B, ocr)
        assert not r.verificada and r.motivo == "numero_diferente", (ocr, r.motivo, r.score)
        r_inverso = conferir(pagina, CTX_A + trecho + CTX_B, ocr)
        assert not r_inverso.verificada, (ocr, r_inverso.motivo, r_inverso.score)


def test_t15t3_pagina_unica_com_letra_perdida_pelo_ocr_aceita():
    trecho = "Cláusula 5. Os preços serão reajustados anualmente pelo IPCA acumulado nos últimos doze meses."
    pagina = trecho.replace("reajustados", "reajstados")
    assert len(pagina) == len(trecho) - 1
    r_nativo = conferir(trecho, pagina, False)
    assert not r_nativo.verificada and r_nativo.motivo == "nao_encontrado", (r_nativo.motivo, r_nativo.score)
    r_ocr = conferir(trecho, pagina, True)
    assert r_ocr.verificada and r_ocr.motivo == "aproximado", (r_ocr.motivo, r_ocr.score)


def test_t15t3_controle_pares_de_indice_com_traco_ascii_recusados():
    formas = {"IPCA": "IPCA", "IPCA-E": "IPCA-E", "IPCA-15": "IPCA-15", "INPC": "INPC", "IPC": "IPC",
              "IGP-M": "IGP-M", "IGP-DI": "IGP-DI", "INCC": "INCC", "INCC-M": "INCC-M", "INCC-DI": "INCC-DI",
              "IPC-FIPE": "IPC-FIPE"}
    nomes = {"IPCA": "ipca", "IPCA-E": "ipcae", "IPCA-15": "ipca15", "INPC": "inpc", "IPC": "ipc", "IGP-M": "igpm",
             "IGP-DI": "igpdi", "INCC": "incc", "INCC-M": "inccm", "INCC-DI": "inccdi", "IPC-FIPE": "ipcfipe"}
    for a in formas:
        for b in formas:
            for sep_b in ("-", "–"):
                pagina_b = FRASE.format(b.replace("-", sep_b))
                trecho = FRASE.format(a)
                for ocr in (False, True):
                    r = conferir(trecho, CTX_A + pagina_b + CTX_B, ocr)
                    if nomes[a] == nomes[b]:
                        assert r.verificada, (a, b, sep_b, ocr, r.motivo)
                    else:
                        assert not r.verificada, (a, b, sep_b, ocr, r.motivo, r.score)


def test_t15t3_controle_inpc_e_ipc_e_igp_m_fgv_igual_a_igp_m():
    r = conferir(FRASE.format("IGP-M"), CTX_A + FRASE.format("IGP-M/FGV") + CTX_B)
    assert r.verificada, (r.motivo, r.score)
    r = conferir(FRASE.format("INPC"), CTX_A + FRASE.format("IPC") + CTX_B)
    assert not r.verificada and r.motivo == "indice_diferente", (r.motivo, r.score)


def test_t15t3_controle_ruido_de_ocr_em_pagina_maior_que_o_trecho_aceito():
    trecho = FRASE.format("IPCA")
    pagina = CTX_A + FRASE.format("| PCA").replace("reajuste", "reaj-\nuste").replace("calculado", "calcuado") + CTX_B
    r = conferir(trecho, pagina, ocr=True)
    assert r.verificada, (r.motivo, r.score)
