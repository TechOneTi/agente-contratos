import pytest

from app.ai.evidencia import PaginaTexto, verificar


def pag(texto: str, ocr: bool = False) -> PaginaTexto:
    return PaginaTexto(texto=texto, ocr=ocr)


def _par(trecho: str, pagina_texto: str, ocr: bool):
    return verificar(trecho, "D1", 1, {"D1": {1: pag(pagina_texto, ocr=ocr)}})


@pytest.mark.parametrize("trecho,pagina", [
    ("pagamento", "O pagamentos será feito em dia útil."),
    ("agamento", "O pagamento será feito em dia útil."),
    ("gamento", "O pagamento será feito em dia útil."),
    ("reajuste", "Aplica-se os reajustes anuais ao contrato."),
])
def test_falha_palavra_cortada_em_nativo_recusada(trecho, pagina):
    r = _par(trecho, "Cláusula sintética. " + pagina, ocr=False)
    assert not r.verificada, (trecho, r.motivo, r.score)
    assert r.motivo == "nao_encontrado", (trecho, r.motivo, r.score)


def test_controle_palavra_inteira_em_nativo_aceita():
    r = _par("pagamento", "Cláusula sintética. O pagamento será feito em dia útil.", ocr=False)
    assert r.verificada and r.motivo == "exato", (r.motivo, r.score)


def test_controle_trecho_de_palavras_inteiras_em_nativo_aceita():
    r = _par("O pagamento será feito", "Cláusula sintética. O pagamento será feito em dia útil.", ocr=False)
    assert r.verificada and r.motivo == "exato", (r.motivo, r.score)


@pytest.mark.parametrize("trecho,pagina", [
    ("reajuste mensal conforme o índice acordado entre as partes",
     "reajuste mental| conforme o índice acordado entre as partes"),
    ("pagamento todo mes conforme o acordo firmado entre as partes",
     "pagamento todo mesa| conforme o acordo firmado entre as partes"),
    ("reajuste pelo prazo de doze mes após a notificação formal",
     "reajuste pelo prazo de doze me! após a notificação formal"),
])
def test_falha_troca_de_critica_com_pipe_colado_recusada_em_ocr(trecho, pagina):
    r = _par(trecho, "Cláusula sintética. " + pagina, ocr=True)
    assert not r.verificada, (trecho[:30], r.motivo, r.score)
    assert r.motivo == "numero_diferente", (r.motivo, r.score)


def test_controle_troca_de_critica_sem_ruido_recusada_em_ocr():
    r = _par("reajuste mensal conforme o índice acordado entre as partes",
             "Cláusula sintética. reajuste mental conforme o índice acordado entre as partes", ocr=True)
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


def test_controle_pipe_em_outra_palavra_nao_libera_a_troca_em_ocr():
    r = _par("reajuste mensal conforme o índice acordado entre as partes",
             "Cláusula sintética. reajuste mental conforme o |ndice acordado entre as partes", ocr=True)
    assert not r.verificada and r.motivo == "numero_diferente", (r.motivo, r.score)


@pytest.mark.parametrize("trecho,pagina", [
    ("O prazo de pré-aviso é de 30 dias para a parte contratante.",
     "O prazo de pré-\naviso é de 30 dias para a parte contratante."),
    ("O ex-contratado responde pelo prazo de entrega previsto.",
     "O ex-\ncontratado responde pelo prazo de entrega previsto."),
])
def test_falha_trecho_com_hifen_de_composta_quebrada_aceito_em_nativo(trecho, pagina):
    r = _par(trecho, "Cláusula sintética. " + pagina, ocr=False)
    assert r.verificada, (trecho[:30], r.motivo, r.score)


def test_controle_mesmo_hifen_de_composta_quebrada_aceito_em_ocr():
    r = _par("O prazo de pré-aviso é de 30 dias para a parte contratante.",
             "Cláusula sintética. O prazo de pré-\naviso é de 30 dias para a parte contratante.", ocr=True)
    assert r.verificada, (r.motivo, r.score)


def test_controle_hifen_de_quebra_entre_minusculas_nativo_aceito():
    r = _par("O valor será reajustado pelo índice oficial acordado entre as partes.",
             "Cláusula sintética. O valor será reajus-\ntado pelo índice oficial acordado entre as partes.", ocr=False)
    assert r.verificada, (r.motivo, r.score)
