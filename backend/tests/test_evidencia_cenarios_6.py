import pytest

from app.ai.evidencia import PaginaTexto, ResultadoEvidencia, paginas_do_mapa, verificar

FRASE_BASE = ("Cláusula sintética de reajuste: o valor do contrato será atualizado conforme a variação do índice oficial "
              "apurado pelo órgão competente, observadas as condições gerais de contratação e as regras de vigência "
              "previstas nesta cláusula, sem prejuízo das demais obrigações pactuadas entre as partes nos termos da lei "
              "aplicável e do instrumento vigente.")


def pag(texto: str, ocr: bool = False) -> PaginaTexto:
    return PaginaTexto(texto=texto, ocr=ocr)


def _par(trecho: str, pagina_texto: str, ocr: bool):
    return verificar(trecho, "D1", 1, {"D1": {1: pag(pagina_texto, ocr=ocr)}})


@pytest.mark.parametrize("trecho,pagina", [
    ("O reajuste será pago sem juros no prazo acordado entre as partes contratantes.",
     "Cláusula sintética. O reajuste será pago sim juros no prazo acordado entre as partes contratantes."),
    ("O reajuste não será aplicado no prazo acordado entre as partes contratantes.",
     "Cláusula sintética. O reajuste mão será aplicado no prazo acordado entre as partes contratantes."),
    ("O reajuste nem será pago no prazo acordado entre as partes contratantes.",
     "Cláusula sintética. O reajuste em será pago no prazo acordado entre as partes contratantes."),
])
def test_negacao_trocada_por_palavra_vizinha_em_ocr_recusada(trecho, pagina):
    r = _par(trecho, pagina, ocr=True)
    assert not r.verificada, (trecho[:30], r.motivo, r.score)
    assert r.motivo == "numero_diferente", (r.motivo, r.score)


def test_periodicidade_trocada_por_palavra_real_vizinha_em_ocr_recusada():
    r = _par("Os preços sofrem reajuste mensal conforme o índice acordado entre as partes contratantes.",
             "Cláusula sintética. Os preços sofrem reajuste mental conforme o índice acordado entre as partes contratantes.",
             ocr=True)
    assert not r.verificada, (r.motivo, r.score)


def test_controle_negacao_igual_em_ocr_aceita():
    trecho = "O reajuste será pago sem juros no prazo acordado entre as partes contratantes."
    r = _par(trecho, "Cláusula sintética. " + trecho, ocr=True)
    assert r.verificada and r.motivo == "exato", (r.motivo, r.score)


def test_controle_negacao_trocada_em_nativo_recusada():
    trecho = "O reajuste será pago sem juros no prazo acordado entre as partes contratantes."
    r = _par(trecho, "Cláusula sintética. O reajuste será pago sim juros no prazo acordado entre as partes contratantes.",
             ocr=False)
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


def test_juncao_com_pagina_nativa_usa_igualdade_na_parte_nativa():
    p1_nativa = "Cláusula sintética sobre o objeto. O reajuste será sim"
    p2_ocr = "juros no prazo acordado entre as partes contratantes do contrato. Fim sintético da cláusula."
    trecho = "O reajuste será sem juros no prazo acordado entre as partes contratantes do contrato."
    paginas = {"D1": {1: pag(p1_nativa, ocr=False), 2: pag(p2_ocr, ocr=True)}}
    r = verificar(trecho, "D1", 1, paginas)
    assert not r.verificada, (r.motivo, r.score, r.paginas_encontradas)


def test_controle_juncao_com_texto_igual_aceita():
    p1 = "Cláusula sintética sobre o objeto. O reajuste será pago sem"
    p2 = "juros no prazo acordado entre as partes contratantes do contrato. Fim sintético da cláusula."
    trecho = "O reajuste será pago sem juros no prazo acordado entre as partes contratantes do contrato."
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(p1), 2: pag(p2, ocr=True)}})
    assert r.verificada and r.paginas_encontradas == (1, 2), (r.motivo, r.paginas_encontradas)


@pytest.mark.parametrize("trecho", ["...", "- - - -", ". . . . . ."])
def test_trecho_so_pontuacao_nao_e_evidencia_em_nativo(trecho):
    r = _par(trecho, f"Abertura sintética. {trecho} Fim da cláusula.", ocr=False)
    assert not r.verificada, (trecho, r.motivo, r.score)


@pytest.mark.parametrize("trecho,pagina", [
    ("Os preços serão reajustados anualmente pelo índice acordado entre as partes.",
     "Cláusula sintética. Os preços serão reajustadoz anualmente pelo índice acordado entre as partes."),
    ("Os preços serão reajustados pelo índice acordado nos últimos doze meses do contrato.",
     "Cláusula sintética. Os preços serão reajustados pelo índice acordado nos últimos doze mesQs do contrato."),
    ("Os preços serão reajustados anualmente pelo índice acordado entre as partes.",
     "Cláusula sintética. Os preços serão reajustados anual mente pelo índice acordado entre as partes."),
])
def test_controle_erro_de_ocr_em_palavra_aceito(trecho, pagina):
    r = _par(trecho, pagina, ocr=True)
    assert r.verificada and r.motivo == "aproximado", (r.motivo, r.score)


def test_controle_erro_de_ocr_em_palavra_recusado_em_nativo():
    trecho = "Os preços serão reajustados anualmente pelo índice acordado entre as partes."
    r = _par(trecho, "Cláusula sintética. Os preços serão reajustadoz anualmente pelo índice acordado entre as partes.",
             ocr=False)
    assert not r.verificada and r.motivo == "nao_encontrado", (r.motivo, r.score)


@pytest.mark.parametrize("trecho", [None, "", " ", "\n\t", "\x00", "-", "...", "1", "é" * 5, "x" * 5000])
def test_entrada_estranha_nao_levanta_excecao(trecho):
    r = verificar(trecho, "D1", 1, {"D1": {1: pag("Cláusula sintética. Fim do texto sintético.")}})
    assert isinstance(r, ResultadoEvidencia)
    assert r.verificada in (True, False)


def test_documento_inexistente_busca_nos_outros_documentos():
    r = verificar("Cláusula sintética. Fim do texto sintético.", "D9", 1,
                  {"D1": {1: pag("Cláusula sintética. Fim do texto sintético.")}})
    assert r.verificada, "o trecho existe no D1: a busca cai para o outro documento (etapa 4)"
    assert r.documento_corrigido and r.documento_encontrado == "D1"


def test_sem_nenhum_texto_enviado_nao_verifica():
    r = verificar("Cláusula sintética sobre o objeto do contrato.", "D1", 1, {})
    assert not r.verificada and r.paginas_encontradas == () and r.inicio is None


def test_pagina_citada_inexistente_busca_nas_outras():
    paginas = {"D1": {2: pag("Abertura. " + FRASE_BASE + " Fim.")}}
    r = verificar(FRASE_BASE, "D1", 9, paginas)
    assert r.verificada and r.pagina_corrigida and r.paginas_encontradas == (2,)


def test_acento_decomposto_no_trecho_e_igual():
    import unicodedata
    trecho_nfd = unicodedata.normalize("NFD", "Os preços serão reajustados anualmente pelo índice acordado.")
    pagina_nfc = unicodedata.normalize("NFC", "Abertura. Os preços serão reajustados anualmente pelo índice acordado.")
    r = _par(trecho_nfd, pagina_nfc, ocr=False)
    assert r.verificada, (r.motivo, r.score)


def test_posicoes_batem_com_o_texto_da_pagina_em_ocr():
    trecho = "Os preços serão reajustados anualmente pelo índice acordado entre as partes contratantes."
    pagina = "Cláusula sintética. Os preços serão reajustadoz anualmente pelo índice acordado entre as partes contratantes. Fim."
    r = _par(trecho, pagina, ocr=True)
    assert r.verificada, (r.motivo, r.score)
    regiao = pagina[r.inicio:r.fim]
    assert regiao.startswith("Os preços") and regiao.endswith("contratantes.")


def test_paginas_do_mapa_documento_sem_marcador_e_vazio_ficam_de_fora():
    from app.ai.prompt import DocumentoPrompt
    mapa = {"D1": DocumentoPrompt(id="D1", attached_document_id=None, nome="a.pdf", texto=""),
            "D2": DocumentoPrompt(id="D2", attached_document_id=None, nome="b.pdf", texto="")}
    assert paginas_do_mapa(mapa) == {}
