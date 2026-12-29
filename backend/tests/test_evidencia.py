import unicodedata

import pytest

from app.ai.evidencia import (
    TAMANHO_MINIMO_APROXIMADO, PaginaTexto, normalizar_com_posicoes, paginas_do_mapa, verificar,
)
from app.ai.prompt import montar_mensagem

CONTRATO = {"agreement_header_id": 1, "agreement_number": "SINT-EV", "supplier": "Fornecedor Sintético",
            "procurement_bu": "BU", "description": "Serviço sintético", "end_date": "2027-08-31"}

TRECHO_IPCA = "Os preços serão reajustados anualmente pelo IPCA acumulado nos últimos doze meses."
PAGINA_OCR_IPCA = ("Abertura sintética. Os preços serão reajus tados anual mente pelo | PCA acumulado nos últimos "
                   "dQze mesQs. Fim.")
PAGINA_NATIVA_MESMO_ERRO = PAGINA_OCR_IPCA


def pag(texto: str, ocr: bool = False) -> PaginaTexto:
    return PaginaTexto(texto=texto, ocr=ocr)


def base_da(caractere: str, sem_acento: bool) -> str:
    forma = unicodedata.normalize("NFKC", caractere).lower()
    if not sem_acento:
        return forma
    return "".join(d for d in unicodedata.normalize("NFD", forma) if not unicodedata.combining(d))


def test_igual_na_pagina_citada():
    texto = "Abertura sintética. " + TRECHO_IPCA + " Fim da página."
    paginas = {"D1": {1: pag(texto)}}
    r = verificar(TRECHO_IPCA, "D1", 1, paginas)
    assert r.verificada and r.score == 100 and r.motivo == "exato"
    assert r.documento_encontrado == "D1" and r.paginas_encontradas == (1,)
    assert not r.pagina_corrigida and not r.documento_corrigido
    assert (r.inicio, r.fim) == (texto.find(TRECHO_IPCA), texto.find(TRECHO_IPCA) + len(TRECHO_IPCA))


def test_quebras_de_linha_e_espacos():
    pagina = "Abertura.\n\nOs preços serão  reajustados\n\nanualmente   pelo IPCA acumulado nos últimos doze meses.\n"
    r = verificar(TRECHO_IPCA, "D1", 1, {"D1": {1: pag(pagina)}})
    assert r.verificada and r.motivo == "exato" and r.score == 100


def test_hifenizado():
    pagina = "Abertura. Os preços serão reaj-\nustados anualmente pelo IPCA acumulado nos últimos doze meses."
    r = verificar(TRECHO_IPCA, "D1", 1, {"D1": {1: pag(pagina)}})
    assert r.verificada and r.motivo == "exato"


def test_sem_acento_em_ocr():
    pagina = ("Abertura. Os precos serao reajustados anualmente pelo IPCA acumulado nos ultimos doze meses.")
    r = verificar(TRECHO_IPCA, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert r.verificada and r.score == 100 and r.motivo == "aproximado"


def test_pca_de_ocr():
    r = verificar(TRECHO_IPCA, "D1", 1, {"D1": {1: pag(PAGINA_OCR_IPCA, ocr=True)}})
    assert r.verificada and r.motivo == "aproximado"
    assert 88 <= r.score < 100


def test_mesmo_erro_em_pagina_nativa_recusado_se_abaixo_de_95():
    paginas = {"D1": {1: pag(PAGINA_NATIVA_MESMO_ERRO, ocr=False)}}
    r = verificar(TRECHO_IPCA, "D1", 1, paginas)
    assert not r.verificada and r.motivo == "nao_encontrado"
    assert 88 <= r.score < 95, r.score
    assert verificar(TRECHO_IPCA, "D1", 1, {"D1": {1: pag(PAGINA_NATIVA_MESMO_ERRO, ocr=True)}}).verificada


TRECHO_PERCENTUAL = ("O reajuste anual será de 5% sobre o valor vigente, aplicado a cada aniversário do contrato "
                     "firmado entre as partes e conforme o índice acordado.")


def test_percentual_trocado_recusado():
    pagina = "Abertura sintética. " + TRECHO_PERCENTUAL.replace("de 5%", "de 15%") + " Fim da página."
    r = verificar(TRECHO_PERCENTUAL, "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada and r.motivo == "numero_diferente"
    assert r.score >= 95 and r.paginas_encontradas == ()


def test_data_trocada_recusada():
    trecho = "Fica prorrogada a vigência até 31/12/2026, conforme o termo aditivo firmado entre as partes."
    pagina = "Abertura sintética. " + trecho.replace("2026", "2028")
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada and r.motivo == "numero_diferente"


def test_numero_igual_com_erro_de_letra_aceito():
    pagina = ("Abertura sintética. " + TRECHO_PERCENTUAL.replace("aplicado", "aplicadQ")
              .replace("conforme", "confQrme") + " Fim da página.")
    r = verificar(TRECHO_PERCENTUAL, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert r.verificada and r.motivo == "aproximado"


def test_numero_certo_em_outra_pagina_vence():
    paginas = {"D1": {1: pag("Abertura. " + TRECHO_PERCENTUAL.replace("de 5%", "de 15%")),
                      2: pag("Abertura. " + TRECHO_PERCENTUAL + " Fim.")}}
    r = verificar(TRECHO_PERCENTUAL, "D1", 1, paginas)
    assert r.verificada and r.pagina_corrigida and r.paginas_encontradas == (2,)


def test_pagina_errada_corrigida():
    paginas = {"D1": {3: pag("Cláusula terceira sintética sobre o pagamento mensal."),
                      5: pag("Abertura. " + TRECHO_IPCA + " Fim.")}}
    r = verificar(TRECHO_IPCA, "D1", 3, paginas)
    assert r.verificada and r.pagina_corrigida and not r.documento_corrigido
    assert r.paginas_encontradas == (5,) and r.documento_encontrado == "D1"


def test_documento_errado_corrigido():
    paginas = {"D1": {1: pag("Cláusula primeira sintética sobre o objeto do contrato.")},
               "D2": {1: pag("Abertura. " + TRECHO_IPCA)}}
    r = verificar(TRECHO_IPCA, "D1", 1, paginas)
    assert r.verificada and r.documento_corrigido and not r.pagina_corrigida
    assert r.documento_encontrado == "D2" and r.paginas_encontradas == (1,)


def test_pagina_citada_vence_outra_pagina_igual():
    paginas = {"D1": {2: pag("Abertura. " + TRECHO_IPCA), 7: pag("Outra página. " + TRECHO_IPCA)}}
    r = verificar(TRECHO_IPCA, "D1", 7, paginas)
    assert r.verificada and r.paginas_encontradas == (7,)
    assert not r.pagina_corrigida and not r.documento_corrigido


def test_trecho_inventado_recusado():
    inventado = "A contratada responderá integralmente por danos causados a terceiros durante a execução."
    paginas = {"D1": {1: pag("Abertura. " + TRECHO_IPCA + " Fim.")}}
    r = verificar(inventado, "D1", 1, paginas)
    assert not r.verificada and r.motivo == "nao_encontrado"
    assert r.score < 95 and r.paginas_encontradas == () and r.inicio is None


def test_trecho_curto_parecido_recusado():
    trecho = "IGP-DI anual"
    assert len(trecho) < TAMANHO_MINIMO_APROXIMADO
    paginas = {"D1": {1: pag("Os preços são reajustados pelo IGP-M anual conforme a lei.")}}
    r = verificar(trecho, "D1", 1, paginas)
    assert not r.verificada and r.motivo == "curto_sem_igualdade" and r.score == 0


def test_trecho_curto_igual_aceito():
    paginas = {"D1": {1: pag("Os preços são reajustados pelo IPCA. Prazo sintético.")}}
    r = verificar("pelo IPCA.", "D1", 1, paginas)
    assert r.verificada and r.motivo == "exato" and r.score == 100


def test_trecho_longo():
    frases = [f"Cláusula {n} sintética trata do prazo, do objeto e das obrigações da parte número {n}."
              for n in range(1, 60)]
    trecho = " ".join(frases)[:900]
    pagina = trecho[:300] + "Q" + trecho[301:500] + "Q" + trecho[501:700] + "Q" + trecho[701:]
    assert len(pagina) == len(trecho) and pagina != trecho
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert r.verificada and r.motivo == "aproximado" and r.score >= 88


def test_trecho_entre_duas_paginas():
    pagina_3 = "Abertura sintética. Os preços serão reajustados anualmente pelo IPCA acumulado"
    pagina_4 = "nos últimos doze meses. Demais cláusulas sintéticas."
    paginas = {"D1": {3: pag(pagina_3), 4: pag(pagina_4)}}
    r = verificar(TRECHO_IPCA, "D1", 3, paginas)
    assert r.verificada and r.paginas_encontradas == (3, 4)
    assert not r.pagina_corrigida
    assert r.inicio == pagina_3.find("Os preços")
    assert r.fim == pagina_4.find("meses.") + len("meses.")


def test_pagina_menor_que_trecho_nao_da_nota_falsa():
    pedaco = TRECHO_IPCA[:40]
    trecho_longo = TRECHO_IPCA + " " + TRECHO_IPCA
    r = verificar(trecho_longo, "D1", 1, {"D1": {1: pag(pedaco)}})
    assert not r.verificada and r.score < 95


def test_caractere_de_formato_e_aspas_ignorados():
    trecho = "As partes “acordam” o objeto sintéti­co."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag("As partes acordam o objeto sintético.")}})
    assert r.verificada and r.motivo == "exato"


def test_trecho_vazio():
    r = verificar("   ", "D1", 1, {"D1": {1: pag("Qualquer texto sintético.")}})
    assert not r.verificada and r.motivo == "trecho_vazio" and r.paginas_encontradas == ()


def test_normalizar_com_posicoes_mapeia_de_volta():
    texto = "Reajuste  pelo​ índice\nreaj-\nustado “IPCA”,\tcom ação."
    norm, pos = normalizar_com_posicoes(texto)
    assert norm == "reajuste pelo índice reajustado ipca, com ação."
    assert len(pos) == len(norm)
    for i, p in enumerate(pos):
        caractere = texto[p]
        if caractere.isspace():
            assert norm[i] == " "
        else:
            assert norm[i] in base_da(caractere, sem_acento=False)
    norm_sa, pos_sa = normalizar_com_posicoes(texto, sem_acento=True)
    assert norm_sa == "reajuste pelo indice reajustado ipca, com acao."
    assert len(pos_sa) == len(norm_sa)
    for i, p in enumerate(pos_sa):
        caractere = texto[p]
        if not caractere.isspace():
            assert norm_sa[i] in base_da(caractere, sem_acento=True)


def test_paginas_do_mapa_separa_pelos_rotulos():
    texto_a = ("--- Página 1 (texto nativo) ---\nPrimeira página nativa.\n\n"
               "--- Página 2 (OCR, confiança 87%) ---\nSegunda página lida por OCR.")
    anexos = [
        {"attached_document_id": 1, "file_name": "a.pdf", "data": None, "texto_status": "ok", "texto": texto_a,
         "categoria": "principal", "versao_contrato": 1, "hash_sha256": "ha", "leitura_origem": "misto"},
        {"attached_document_id": 2, "file_name": "b.pdf", "data": None, "texto_status": "ok",
         "texto": "Texto sem marcador de página.", "categoria": "contrato", "hash_sha256": "hb",
         "leitura_origem": "ocr"},
    ]
    _, _, mapa = montar_mensagem(CONTRATO, anexos, 100_000, codigo="ab12")
    paginas = paginas_do_mapa(mapa)
    assert sorted(paginas["D1"]) == [1, 2]
    assert paginas["D1"][1] == pag("Primeira página nativa.", ocr=False)
    assert paginas["D1"][2] == pag("Segunda página lida por OCR.", ocr=True)
    assert paginas["D2"] == {1: pag("Texto sem marcador de página.", ocr=True)}
    assert all("[D" not in p.texto for documento in paginas.values() for p in documento.values())


def test_paginas_do_mapa_respeita_o_corte():
    pagina_1 = "Primeira página sintética sobre o objeto."
    pagina_2 = "Segunda página sintética que a IA nunca recebeu."
    texto = (f"--- Página 1 (texto nativo) ---\n{pagina_1}\n\n"
             f"--- Página 2 (texto nativo) ---\n{pagina_2}")
    anexo = {"attached_document_id": 1, "file_name": "a.pdf", "data": None, "texto_status": "ok", "texto": texto,
             "categoria": "principal", "versao_contrato": 1, "hash_sha256": "ha", "leitura_origem": "nativo"}
    _, info, mapa = montar_mensagem(CONTRATO, [anexo], texto.index("--- Página 2"), codigo="ab12")
    assert info.houve_corte
    paginas = paginas_do_mapa(mapa)
    assert sorted(paginas["D1"]) == [1]
    r = verificar(pagina_2, "D1", 2, paginas)
    assert not r.verificada


def test_indice_vizinho_recusado():
    casos = [
        ("Os preços serão reajustados anualmente pelo IPCA acumulado no período.",
         "Os preços serão reajustados anualmente pelo IPCA-E acumulado no período."),
        ("Os preços serão reajustados anualmente pelo IGP-M acumulado no período.",
         "Os preços serão reajustados anualmente pelo IGP-DI acumulado no período."),
    ]
    for trecho, pagina in casos:
        r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina)}})
        assert not r.verificada, (trecho, r.motivo, r.score)
        assert r.motivo == "indice_diferente", (trecho, r.motivo, r.score)


def test_trecho_completado_alem_do_corte_recusado():
    enviado = "O preço será reajustado anualmente pelo IPCA acumulado nos últimos"
    pagina = "Cláusula de preços sem relação com o reajuste. " * 60 + enviado
    r = verificar(enviado + " doze meses.", "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)
    r_sem_termo = verificar(enviado + " vários itens.", "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert not r_sem_termo.verificada and r_sem_termo.motivo == "nao_encontrado", (r_sem_termo.motivo, r_sem_termo.score)
    r_enviado = verificar(enviado, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert r_enviado.verificada and r_enviado.motivo == "exato", r_enviado.motivo


def test_ocr_que_perde_letras_ainda_aceito():
    trecho = "O reajuste anual será calculado pelo IPCA acumulado nos meses anteriores ao reajuste."
    assert 75 <= len(trecho) <= 85, len(trecho)
    pagina = "Cláusula sintética de abertura. " + trecho.replace("calculado", "calculad", 1) + " Fim do texto."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert r.verificada and r.motivo == "aproximado", (r.motivo, r.score)


def test_numero_cortado_no_fim_recusado():
    r = verificar("O reajuste anual será de 15", "D1", 1, {"D1": {1: pag("Cláusula 4. O reajuste anual será de 150% ao ano.")}})
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


def test_motivo_numero_vence_indice():
    trecho = "O reajuste de 5% pelo IPCA acumulado nos últimos doze meses."
    paginas = {"D1": {
        1: pag("Cláusula 1. O reajuste de 5% pelo IPCA-E acumulado nos últimos doze meses."),
        2: pag("Cláusula 2. O reajuste de 15% pelo IPCA acumulado nos últimos doze meses."),
    }}
    r = verificar(trecho, "D1", 1, paginas)
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


def test_conjuncao_ipca_e_nao_e_ipca_e():
    casos = [
        ("O reajuste será pelo IPCA-E e IGP-M acumulado nos últimos doze meses.",
         "O reajuste será pelo IPCA e IGP-M acumulado nos últimos doze meses."),
        ("O reajuste será pelo IPCA e IGP-M acumulado nos últimos doze meses.",
         "O reajuste será pelo IPCA-E e IGP-M acumulado nos últimos doze meses."),
    ]
    for trecho, pagina in casos:
        r = verificar(trecho, "D1", 1, {"D1": {1: pag("Abertura. " + pagina)}})
        assert not r.verificada, (trecho, r.motivo, r.score)
        assert r.motivo == "indice_diferente", (trecho, r.motivo, r.score)


T_FRASE_LONGA = ("O reajuste anual dos preços será calculado pelo IPCA acumulado nos doze meses anteriores ao aniversário "
                 "do contrato, aplicado a partir do mês seguinte ao da assinatura do termo aditivo vigente.")
T_CTX_A = "Cabeçalho sintético do contrato número um, com as partes identificadas de forma genérica. "
T_CTX_B = " Cláusula final sintética sobre o prazo de entrega dos produtos e sobre a forma de pagamento acordada."


def test_inpc_x_ipc_recusado():
    casos = [
        ("O reajuste será pelo INPC acumulado nos últimos doze meses do contrato.",
         "Abertura. O reajuste será pelo IPC acumulado nos últimos doze meses do contrato."),
        ("O reajuste será pelo IPC acumulado nos últimos doze meses do contrato.",
         "Abertura. O reajuste será pelo INPC acumulado nos últimos doze meses do contrato."),
    ]
    for trecho, pagina in casos:
        for ocr in (False, True):
            r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
            assert not r.verificada and r.motivo == "indice_diferente", (trecho, ocr, r.motivo, r.score)


def test_incc_x_incc_m_recusado():
    casos = [
        ("O reajuste será pelo INCC acumulado nos últimos doze meses do contrato.",
         "Abertura. O reajuste será pelo INCC-M acumulado nos últimos doze meses do contrato."),
        ("O reajuste será pelo INCC-M acumulado nos últimos doze meses do contrato.",
         "Abertura. O reajuste será pelo INCC acumulado nos últimos doze meses do contrato."),
    ]
    for trecho, pagina in casos:
        for ocr in (False, True):
            r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
            assert not r.verificada and r.motivo == "indice_diferente", (trecho, ocr, r.motivo, r.score)


def test_igp_m_fgv_igual_a_igp_m():
    r = verificar("IGP-M", "D1", 1, {"D1": {1: pag("Abertura. O reajuste será pelo IGP-M/FGV acumulado no período.")}})
    assert r.verificada and r.motivo == "exato", (r.motivo, r.score)
    trecho = "O reajuste anual será calculado pelo IGP-M acumulado nos doze meses anteriores ao reajuste."
    pagina = trecho.replace("IGP-M", "IGP-M/FGV")
    r_longo = verificar(trecho, "D1", 1, {"D1": {1: pag("Cláusula sintética. " + pagina)}})
    assert r_longo.verificada, (r_longo.motivo, r_longo.score)


def test_cauda_inventada_com_numero_recusada():
    trecho = T_FRASE_LONGA + " Prazo de 12 meses."
    pagina = T_CTX_A + T_FRASE_LONGA + T_CTX_B
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)
    r_nativo = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=False)}})
    assert not r_nativo.verificada and r_nativo.motivo == "nao_encontrado", (r_nativo.motivo, r_nativo.score)


def test_cauda_inventada_com_indice_recusada():
    trecho = T_FRASE_LONGA + " pelo IPCA."
    pagina = T_CTX_A + T_FRASE_LONGA + T_CTX_B
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada and r.motivo == "indice_diferente", (r.motivo, r.score)


def test_hifen_de_quebra_com_maiuscula_mantem_o_traco():
    assert normalizar_com_posicoes("IPCA-\nE acumulado")[0] == "ipca-e acumulado"
    assert normalizar_com_posicoes("2026-\n2027")[0] == "2026-2027"
    assert normalizar_com_posicoes("reaj-\nustados")[0] == "reajustados"


def test_ocr_pipe_na_borda_da_regiao_aceito():
    trecho = "IPCA acumulado nos últimos doze meses do contrato."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag("Abertura. | PCA acumulado nos últimos doze meses do contrato.")}})
    assert r.verificada and r.motivo == "aproximado", (r.motivo, r.score)
    trecho_pelo = "Os preços serão reajustados pelo IPCA acumulado nos últimos doze meses do contrato."
    sem_pipe = "Abertura sintética. Os preços serão reajustados pelo PCA acumulado nos últimos doze meses do contrato."
    r_sem = verificar(trecho_pelo, "D1", 1, {"D1": {1: pag(sem_pipe, ocr=True)}})
    assert not r_sem.verificada and r_sem.motivo == "indice_diferente", (r_sem.motivo, r_sem.score)


TABELA_FRASE = ("Cláusula sintética de reajuste: o valor do contrato será atualizado conforme {} e aplicado a cada "
                "aniversário, nos doze meses anteriores, pelo índice acordado entre as partes e registrado no termo "
                "aditivo vigente desde a assinatura do instrumento que rege esta relação sintética. As partes declaram "
                "conhecer a forma de cálculo prevista nesta cláusula e concordam com os critérios aqui descritos.")
TABELA_BASE = TABELA_FRASE.format("IPCA")
TABELA_FRASE_80 = "O reajuste anual será calculado pelo IPCA acumulado nos meses anteriores ao reajuste."


def _tabela(meio: str) -> str:
    return TABELA_FRASE.format(meio)


def _tabela_pagina(meio: str) -> str:
    return T_CTX_A + _tabela(meio) + T_CTX_B


TABELA_DE_REFERENCIA = [
    ("ipca_x_ipca_e", _tabela("IPCA"), _tabela_pagina("IPCA-E"), False, "indice_diferente"),
    ("ipca_x_ipca_traco_unicode_2011", _tabela("IPCA"), _tabela_pagina("IPCA‑E"), False, "indice_diferente"),
    ("ipca_x_ipca_menos_2212", _tabela("IPCA"), _tabela_pagina("IPCA−E"), False, "indice_diferente"),
    ("ipca_x_ipca_sublinhado", _tabela("IPCA"), _tabela_pagina("IPCA_E"), False, "indice_diferente"),
    ("ipca_e_x_ipca_e_travessao_com_espacos", _tabela("IPCA-E"), _tabela_pagina("IPCA – E"), False, "V"),
    ("ipc_x_ipc_fipe_e_ipc_fipe", _tabela("IPC"), _tabela_pagina("IPC/FIPE e IPC-FIPE"), False, "indice_diferente"),
    ("ipc_fipe_x_ipc_fipe_com_barra", _tabela("IPC-FIPE"), _tabela_pagina("IPC/FIPE"), False, "V"),
    ("incc_x_incc_di", _tabela("INCC"), _tabela_pagina("INCC/DI"), False, "indice_diferente"),
    ("igp_m_x_igp_m_fgv", _tabela("IGP-M"), _tabela_pagina("IGP-M/FGV"), False, "V"),
    ("igp_m_x_igp_m_com_espaco", _tabela("IGP-M"), _tabela_pagina("IGP M"), False, "V"),
    ("ipca_x_ipca_ibge", _tabela("IPCA"), _tabela_pagina("IPCA/IBGE"), False, "V"),
    ("ipca_x_pipe_pca_ocr", _tabela("IPCA"), _tabela_pagina("| PCA"), True, "V"),
    ("ipca_x_l_pca_ocr", _tabela("IPCA"), _tabela_pagina("l PCA"), True, "V"),
    ("ipca_x_1pca_ocr", _tabela("IPCA"), _tabela_pagina("1PCA"), True, "V"),
    ("ipca_x_i_pca_ocr", _tabela("IPCA"), _tabela_pagina("I PCA"), True, "V"),
    ("inpc_x_ipc", _tabela("INPC"), _tabela_pagina("IPC"), False, "indice_diferente"),
    ("5pct_x_5", _tabela("5%"), _tabela_pagina("5"), False, "numero_diferente"),
    ("5pct_x_15pct", _tabela("5%"), _tabela_pagina("15%"), False, "numero_diferente"),
    ("12_meses_x_12_anos", _tabela("12 meses"), _tabela_pagina("12 anos"), False, "numero_diferente"),
    ("12_meses_x_12_mes", _tabela("12 meses"), _tabela_pagina("12 mês"), False, "V"),
    ("reais_x_dolares", _tabela("R$ 1.500,00"), _tabela_pagina("US$ 1.500,00"), False, "numero_diferente"),
    ("reais_com_espaco_x_colado", _tabela("R$ 1.500,00"), _tabela_pagina("R$1.500,00"), False, "V"),
    ("data_trocada", _tabela("31/12/2026"), _tabela_pagina("31/12/2028"), False, "numero_diferente"),
    ("faixa_conjuncao_e", _tabela("5 a 10 dias"), _tabela_pagina("5 e 10 dias"), False, "nao_encontrado"),
    ("frase_80_letras_ocr_uma_a_menos", TABELA_FRASE_80, TABELA_FRASE_80.replace("calculado", "calculad", 1), True, "V"),
    ("frase_com_ver_anexo_na_pagina", TABELA_BASE, T_CTX_A + TABELA_BASE + " Ver anexo." + T_CTX_B, False, "V"),
    ("frase_pagina_termina_13_antes", TABELA_BASE, T_CTX_A + TABELA_BASE[:-13], False, "nao_encontrado"),
    ("ipca_igpm_x_ipca_igpdi", _tabela("IPCA/IGP-M"), _tabela_pagina("IPCA/IGP-DI"), False, "indice_diferente"),
    ("ipca_igpm_x_ipca_igpm_com_espacos", _tabela("IPCA/IGP-M"), _tabela_pagina("IPCA / IGP-M"), False, "V"),
    ("igp_m_fgv_x_igp_m", _tabela("IGP-M/FGV"), _tabela_pagina("IGP-M"), False, "V"),
    ("igp_m_x_igp_m_fgv", _tabela("IGP-M"), _tabela_pagina("IGP-M/FGV"), False, "V"),
    ("5pct_x_menos_5pct", _tabela("5%"), _tabela_pagina("-5%"), False, "numero_diferente"),
    ("100_reais_x_100_dolares", _tabela("100 reais"), _tabela_pagina("100 dólares"), False, "numero_diferente"),
    ("cinco_reais_x_cinco_dolares", _tabela("cinco reais"), _tabela_pagina("cinco dólares"), False, "numero_diferente"),
    ("duas_semanas_x_dois_trimestres", _tabela("duas semanas"), _tabela_pagina("dois trimestres"), False,
     "numero_diferente"),
    ("reajuste_anual_x_mensal", _tabela("reajuste anual"), _tabela_pagina("reajuste mensal"), False,
     "numero_diferente"),
    ("10_dias_uteis_x_corridos", _tabela("10 dias úteis"), _tabela_pagina("10 dias corridos"), False,
     "numero_diferente"),
    ("12_meses_x_12_MESES", _tabela("12 meses"), _tabela_pagina("12 MESES"), False, "V"),
    ("igp_og_x_igp_m", _tabela("IGP-OG"), _tabela_pagina("IGP-M"), False, "indice_diferente"),
    ("igp_10_x_igp_m", _tabela("IGP-10"), _tabela_pagina("IGP-M"), False, "indice_diferente"),
    ("igp_s_x_igp_s", _tabela("IGP-S"), _tabela_pagina("IGP-S"), False, "V"),
    ("ivar_x_igp_m", _tabela("IVAR"), _tabela_pagina("IGP-M"), False, "indice_diferente"),
    ("tecnica_especializada_x_igual", _tabela("técnica especializada"), _tabela_pagina("técnica especializada"), False,
     "V"),
    ("nativo_sera_reajustado_x_nao_sera", _tabela("será reajustado"), _tabela_pagina("não será reajustado"), False,
     "numero_diferente"),
    ("nativo_anualmente_x_mensalmente", _tabela("anualmente"), _tabela_pagina("mensalmente"), False,
     "numero_diferente"),
    ("nativo_data_por_extenso_mes_trocado", _tabela("31 de dezembro de 2026"), _tabela_pagina("31 de janeiro de 2026"),
     False, "numero_diferente"),
    ("nativo_moeda_igual", _tabela("R$ 100,00"), _tabela_pagina("R$ 100,00"), False, "V"),
    ("nativo_quebra_de_linha_e_espacos_duplos", _tabela("o valor é R$ 100,00 mensal"),
     _tabela_pagina("o valor  é\nR$ 100,00   mensal"), False, "V"),
    ("nativo_hifen_de_quebra", _tabela("reajustado"), _tabela_pagina("reajus-\ntado"), False, "V"),
    ("ocr_anualmente_x_anual_mente", _tabela("anualmente"), _tabela_pagina("anual mente"), True, "V"),
    ("ocr_anualmente_x_mensalmente", _tabela("anualmente"), _tabela_pagina("mensalmente"), True, "numero_diferente"),
    ("ocr_meses_x_mesQs", _tabela("meses"), _tabela_pagina("mesQs"), True, "V"),
    ("ocr_cinco_dias_x_dez_dias", _tabela("cinco dias"), _tabela_pagina("dez dias"), True, "numero_diferente"),
    ("ocr_sera_x_nao_sera", _tabela("será"), _tabela_pagina("não será"), True, "numero_diferente"),
    ("ocr_12_horas_x_12_minutos", _tabela("12 horas"), _tabela_pagina("12 minutos"), True, "numero_diferente"),
    ("ocr_a_a_x_a_m", _tabela("a.a."), _tabela_pagina("a.m."), True, "numero_diferente"),
]


def test_tabela_frase_base_tem_tamanho_para_a_tabela():
    assert len(TABELA_BASE) > 330
    assert 13 > max(2, int(0.02 * len(TABELA_BASE)))


@pytest.mark.parametrize("caso,trecho,pagina,ocr,esperado", TABELA_DE_REFERENCIA,
                         ids=[linha[0] for linha in TABELA_DE_REFERENCIA])
def test_tabela_de_referencia(caso, trecho, pagina, ocr, esperado):
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
    if esperado == "V":
        assert r.verificada, (caso, r.motivo, r.score)
    else:
        assert not r.verificada and r.motivo == esperado, (caso, r.motivo, r.score)


@pytest.mark.parametrize("trecho_meio,pagina_meio,esperado", [
    ("IPCA-E", "IPCA - E", "V"),
    ("IPCA - E", "IPCA-E", "V"),
    ("IPCA – E", "IPCA-E", "V"),
    ("IPC - FIPE", "IPC-FIPE", "V"),
    ("IPCA - 15", "IPCA-15", "V"),
    ("IGP - DI", "IGP-DI", "V"),
    ("INCC - DI", "INCC-DI", "V"),
    ("IPCA", "IPCA - E", "indice_diferente"),
    ("INPC-E", "INPC - E", "indice_diferente"),
])
def test_traco_com_espacos_no_indice_e6(trecho_meio, pagina_meio, esperado):
    r = verificar(_tabela(trecho_meio), "D1", 1, {"D1": {1: pag(_tabela_pagina(pagina_meio))}})
    if esperado == "V":
        assert r.verificada, (trecho_meio, pagina_meio, r.motivo, r.score)
    else:
        assert not r.verificada and r.motivo == esperado, (trecho_meio, pagina_meio, r.motivo, r.score)


@pytest.mark.parametrize("trecho_meio,pagina_meio,esperado", [
    ("5", "6", "numero_diferente"),
    ("R$ 5", "5", "numero_diferente"),
    ("5 dias", "5", "numero_diferente"),
    ("R$ 5", "R$ 5", "V"),
])
def test_termo_numerico_opcional_e6(trecho_meio, pagina_meio, esperado):
    r = verificar(_tabela(trecho_meio), "D1", 1, {"D1": {1: pag(_tabela_pagina(pagina_meio))}})
    if esperado == "V":
        assert r.verificada, (trecho_meio, pagina_meio, r.motivo, r.score)
    else:
        assert not r.verificada and r.motivo == esperado, (trecho_meio, pagina_meio, r.motivo, r.score)


def test_trecho_so_pontuacao_recusado_em_ocr():
    trecho = ". " * 20
    pagina = "Cláusula sintética. " + ". " * 30 + "Fim."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert not r.verificada and r.motivo == "nao_encontrado", (r.motivo, r.score)


def _frase_e9(meio: str) -> str:
    return ("Cláusula sintética de reajuste: o valor do contrato " + meio + " conforme o índice acordado entre as partes "
            "contratantes, observadas as condições gerais de vigência.")


@pytest.mark.parametrize("trecho_meio,pagina_meio", [
    ("será pago sem juros", "será pago sim juros"),
    ("não será reajustado", "mão será reajustado"),
    ("nem será reajustado", "em será reajustado"),
    ("será pago sim juros", "será pago sem juros"),
])
def test_negacao_trocada_em_ocr_recusada(trecho_meio, pagina_meio):
    r = verificar(_frase_e9(trecho_meio), "D1", 1, {"D1": {1: pag(_frase_e9(pagina_meio), ocr=True)}})
    assert not r.verificada and r.motivo == "numero_diferente", (trecho_meio, r.motivo, r.score)


def test_negacao_igual_em_ocr_aceita():
    r = verificar(_frase_e9("será pago sem juros"), "D1", 1, {"D1": {1: pag(_frase_e9("será pago sem juros"), ocr=True)}})
    assert r.verificada and r.motivo == "exato", (r.motivo, r.score)


@pytest.mark.parametrize("trecho_meio,pagina_meio", [
    ("reajuste mensal", "reajuste mental"),
    ("reajuste mensal", "reajuste MENTAL"),
    ("reajuste anual", "reajuste anuel"),
])
def test_palavra_critica_trocada_sem_ruido_recusada_em_ocr(trecho_meio, pagina_meio):
    r = verificar(_frase_e9(trecho_meio), "D1", 1, {"D1": {1: pag(_frase_e9(pagina_meio), ocr=True)}})
    assert not r.verificada and r.motivo == "numero_diferente", (trecho_meio, r.motivo, r.score)


@pytest.mark.parametrize("trecho_meio,pagina_meio", [
    ("prazo de dez dias úteis", "prazo de dQz dias úteis"),
    ("reajuste mensal", "reajuste menSal"),
    ("doze meses", "doze mesQs"),
])
def test_palavra_critica_com_ruido_visivel_aceita_em_ocr(trecho_meio, pagina_meio):
    r = verificar(_frase_e9(trecho_meio), "D1", 1, {"D1": {1: pag(_frase_e9(pagina_meio), ocr=True)}})
    assert r.verificada, (trecho_meio, r.motivo, r.score)


JUNCAO_P1 = "Cláusula sintética sobre o objeto. Os preços serão reajustados anual mente pelo índice acordado"
JUNCAO_P2 = "entre as partes contratantes do contrato. Fim sintético da cláusula."
JUNCAO_TRECHO = ("Os preços serão reajustados anualmente pelo índice acordado entre as partes contratantes do contrato.")


@pytest.mark.parametrize("ocr_1,ocr_2", [(False, True), (True, False)])
def test_juncao_com_pagina_nativa_exige_igualdade(ocr_1, ocr_2):
    paginas = {"D1": {1: pag(JUNCAO_P1, ocr=ocr_1), 2: pag(JUNCAO_P2, ocr=ocr_2)}}
    r = verificar(JUNCAO_TRECHO, "D1", 1, paginas)
    assert not r.verificada, (ocr_1, ocr_2, r.motivo, r.score)


def test_juncao_so_de_ocr_usa_tolerancia():
    paginas = {"D1": {1: pag(JUNCAO_P1, ocr=True), 2: pag(JUNCAO_P2, ocr=True)}}
    r = verificar(JUNCAO_TRECHO, "D1", 1, paginas)
    assert r.verificada and r.paginas_encontradas == (1, 2), (r.motivo, r.paginas_encontradas)


@pytest.mark.parametrize("trecho", ["...", "- - - -", ". . . . . .", "•", "—  —", "* * *"])
@pytest.mark.parametrize("ocr", [False, True])
def test_trecho_sem_letra_nem_digito_nao_e_evidencia(trecho, ocr):
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(f"Abertura sintética. {trecho} Fim da cláusula.", ocr=ocr)}})
    assert not r.verificada and r.motivo == "nao_encontrado" and r.paginas_encontradas == (), (trecho, ocr, r.motivo)


@pytest.mark.parametrize("ocr", [False, True])
@pytest.mark.parametrize("trecho", [
    "agamento será feito em dia útil pelo contratante",
    "O pagamento será feito em dia útil pelo contratan",
])
def test_borda_de_palavra_cortada_recusada(trecho, ocr):
    pagina = "Cláusula sintética. O pagamento será feito em dia útil pelo contratante."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
    assert not r.verificada and r.motivo == "nao_encontrado", (trecho, ocr, r.motivo, r.score)


def test_borda_de_palavra_cortada_com_pagina_pluralizada_recusada():
    r = verificar(_frase_e9("pagamento"), "D1", 1, {"D1": {1: pag(_frase_e9("pagamentos"), ocr=False)}})
    assert not r.verificada and r.motivo == "nao_encontrado", (r.motivo, r.score)


@pytest.mark.parametrize("ocr", [False, True])
def test_controle_palavra_inteira_nas_bordas_aceita(ocr):
    pagina = "Cláusula sintética. O pagamento será feito em dia útil pelo contratante."
    r = verificar("O pagamento será feito em dia útil pelo contratante", "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
    assert r.verificada, (ocr, r.motivo, r.score)


def test_corte_com_numero_diferente_mantem_o_motivo_de_numero():
    r = verificar("Prazo de pagamento em 5 dias úteis após a nota fiscal.", "D1", 1,
                  {"D1": {1: pag("Cláusula sintética. Prazo de pagamento em 15 dias úteis após a nota fiscal.")}})
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


@pytest.mark.parametrize("trecho_meio,pagina_meio", [
    ("reajuste mensal", "reajuste mental|"),
    ("pagamento de doze mes", "pagamento de doze mes|"),
    ("doze mes", "doze me!"),
    ("reajuste mensal", "reajuste men|al"),
    ("reajuste mensal", "reajuste |mental"),
    ("reajuste dias", "reajuste dia!"),
])
def test_troca_de_critica_sem_ruido_no_ponto_da_troca_recusada_em_ocr(trecho_meio, pagina_meio):
    r = verificar(_frase_e9(trecho_meio), "D1", 1, {"D1": {1: pag(_frase_e9(pagina_meio), ocr=True)}})
    assert not r.verificada and r.motivo == "numero_diferente", (trecho_meio, pagina_meio, r.motivo, r.score)


@pytest.mark.parametrize("trecho_meio,pagina_meio", [
    ("reajuste mil", "reajuste mi|"),
    ("doze meses", "doze mesQs"),
])
def test_troca_de_critica_com_ruido_no_ponto_da_troca_aceita_em_ocr(trecho_meio, pagina_meio):
    r = verificar(_frase_e9(trecho_meio), "D1", 1, {"D1": {1: pag(_frase_e9(pagina_meio), ocr=True)}})
    assert r.verificada, (trecho_meio, pagina_meio, r.motivo, r.score)


def test_hifen_de_composta_quebrada_em_nativo_aponta_a_regiao():
    pagina = "Cláusula sintética. O prazo de pré-\naviso é de 30 dias para a parte contratante."
    trecho = "O prazo de pré-aviso é de 30 dias para a parte contratante."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina)}})
    assert r.verificada, (r.motivo, r.score)
    assert pagina[r.inicio:r.fim] == "O prazo de pré-\naviso é de 30 dias para a parte contratante.", (r.inicio, r.fim)


def test_sem_quebra_de_linha_forma_sem_hifen_nao_casa_em_nativo():
    pagina = "Cláusula sintética. O prazo de pré-aviso é de 30 dias para a parte contratante."
    r = verificar("O prazo de préaviso é de 30 dias para a parte contratante.", "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada, (r.motivo, r.score)


@pytest.mark.parametrize("trecho,recusado", [
    ("A cláusula trata do reajuste anual e do pagamento contratu", True),
    ("A cláusula trata do reajuste anual e do pagamento contratuais", False),
])
def test_borda_na_juncao_de_paginas_nativas(trecho, recusado):
    paginas = {"D1": {1: pag("Cláusula sintética. A cláusula trata do reajuste anual e do pagamento"),
                      2: pag("contratuais dos contratos sintéticos. Fim da cláusula.")}}
    r = verificar(trecho, "D1", 1, paginas)
    if recusado:
        assert not r.verificada and r.motivo == "nao_encontrado", (r.motivo, r.score)
    else:
        assert r.verificada and r.paginas_encontradas == (1, 2), (r.motivo, r.paginas_encontradas)


@pytest.mark.parametrize("ocr", [False, True])
@pytest.mark.parametrize("trecho,pagina", [
    ("DO REAJUSTE", "Cláusula sintética. 2.DO REAJUSTE anual."),
    ("pagamento devido", "Cláusula sintética. 1.pagamento devido na data."),
    ("Do reajuste anual", "Cláusula sintética. 3.Do reajuste anual será aplicado."),
])
def test_trecho_sem_o_numero_colado_aceito(trecho, pagina, ocr):
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
    assert r.verificada, (trecho, ocr, r.motivo, r.score)


def test_controle_numero_colado_diferente_recusado_trecho_curto():
    r = verificar("2.DO REAJUSTE", "D1", 1, {"D1": {1: pag("Cláusula sintética. 3.DO REAJUSTE anual.")}})
    assert not r.verificada and r.motivo == "curto_sem_igualdade", (r.motivo, r.score)


@pytest.mark.parametrize("ocr", [False, True])
def test_controle_numero_colado_diferente_recusado_numero_diferente(ocr):
    trecho = "2.DO REAJUSTE anual do contrato"
    pagina = "Cláusula sintética. 3.DO REAJUSTE anual do contrato."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=ocr)}})
    assert not r.verificada and r.motivo == "numero_diferente", (ocr, r.motivo, r.score)


def test_numero_no_trecho_sem_numero_na_pagina_recusado():
    r = verificar("2.DO REAJUSTE anual do contrato", "D1", 1,
                  {"D1": {1: pag("Cláusula sintética. DO REAJUSTE anual do contrato.")}})
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


def test_termos_numericos_por_pedaco():
    from app.ai.evidencia import _spans_numericos

    texto = "12-meses 2.do 1.500,00"
    spans = _spans_numericos(texto, [False] * len(texto))
    assert [texto[ini:fim] for ini, fim in spans] == ["12-meses", "2", "1.500,00"], spans
