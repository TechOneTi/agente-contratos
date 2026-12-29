import time
import unicodedata

import pytest

from app.ai.detectores import detectar_texto


def _do(achados, campo):
    return [c for c in achados if c.campo == campo]


PALAVRAS_CHAVE = [
    "valid", "vigorar", "vigencia", "vigente", "prazo", "termino", "encerr", "renova", "prorroga",
    "automaticamente renovad", "obrig", "manter", "confidencia", "sigilo", "clausula", "ipca", "igp", "incc",
    "indice nacional de precos ao consumidor", "indice geral de precos", "a partir de", "irreajustave", "reajust",
]


@pytest.mark.parametrize("palavra", PALAVRAS_CHAVE, ids=PALAVRAS_CHAVE)
def test_palavra_chave_repetida_sem_espaco_nao_estoura(palavra):
    texto = palavra * (10000 // len(palavra) + 1)
    inicio = time.perf_counter()
    detectar_texto(texto)
    duracao = time.perf_counter() - inicio
    assert duracao < 2.0, f"{duracao:.2f}s para {len(texto)} caracteres"


@pytest.mark.parametrize("palavra, espacos", [
    ("indice geral de precos", 20000),
    ("igp", 40000),
], ids=["indice-geral-20k-espacos", "igp-40k-espacos"])
def test_espacos_em_branco_longos_depois_de_palavra_chave_nao_estouram(palavra, espacos):
    texto = palavra + " " * espacos + "x"
    inicio = time.perf_counter()
    detectar_texto(texto)
    duracao = time.perf_counter() - inicio
    assert duracao < 2.0, f"{duracao:.2f}s para {espacos} espaços depois de '{palavra}'"


def test_vigencia_de_inicio_ate_fim_acha_inicio_e_fim():
    achados = _do(detectar_texto("Vigência de 01/01/2026 até 31/12/2026."), "vigencia")
    pares = sorted((c.valor, c.data, c.forca) for c in achados)
    assert ("data_fim", "2026-12-31", "forte") in pares, pares
    assert ("inicio_referencia", "2026-01-01", "fraca") in pares, pares


def test_vigencia_de_inicio_a_fim_continua_com_inicio_e_fim():
    achados = _do(detectar_texto("Vigência de 01/01/2026 a 31/12/2026."), "vigencia")
    pares = sorted((c.valor, c.data, c.forca) for c in achados)
    assert pares == [("data_fim", "2026-12-31", "forte"), ("inicio_referencia", "2026-01-01", "fraca")], pares


@pytest.mark.parametrize("frase", [
    "A vigência começa em 01/01/2026, com término em 31/12/2026.",
    "O início da vigência é em 01/01/2026 e o término é em 31/12/2026.",
    "O contrato tem início em 01/01/2026 e encerramento em 31/12/2026.",
    "A vigência começa a partir de 01/01/2026 com término em 31/12/2026.",
])
def test_so_o_termino_vira_data_fim_em_redacoes_com_inicio(frase):
    achados = _do(detectar_texto(frase), "vigencia")
    fins = [c.data for c in achados if c.valor == "data_fim"]
    assert fins == ["2026-12-31"], (frase, fins)


@pytest.mark.parametrize("frase", [
    "A vigência a partir de 01/03/2026 até 31/12/2026.",
    "A vigência inicia em 01/01/2026 e vai até 31/12/2026.",
    "A vigência começa em 01/01/2026 e vai até 31/12/2026.",
    "Este contrato será válido a partir de 01/03/2026, até 31/12/2026.",
])
def test_ate_marca_o_fim_mesmo_com_inicio_antes(frase):
    achados = _do(detectar_texto(frase), "vigencia")
    fins = [(c.data, c.forca) for c in achados if c.valor == "data_fim"]
    assert fins == [("2026-12-31", "forte")], (frase, fins)


@pytest.mark.xfail(strict=True, reason="Sigla sem hífen dentro do nome por extenso: 'Amplo (IPCA 15)' dá IPCA "
                                       "(fraca) além de IPCA-15. A regra só trata a sigla com hífen.")
def test_extenso_com_sigla_ipca_15_sem_hifen_so_da_ipca_15():
    achados = _do(detectar_texto("Índice Nacional de Preços ao Consumidor Amplo (IPCA 15)."), "indice")
    assert {c.valor for c in achados} == {"IPCA-15"}, [c.valor for c in achados]


@pytest.mark.xfail(strict=True, reason="OCR troca o 1 por l em 'IPCA-15' (IPCA-l5): vira IPCA forte. Risco de "
                                       "conflito falso na consolidação.")
def test_ipca_l5_de_ocr_nao_vira_ipca_forte():
    achados = _do(detectar_texto("Os valores serão reajustados pelo IPCA-l5."), "indice")
    assert not any(c.valor == "IPCA" and c.forca == "forte" for c in achados), [(c.valor, c.forca) for c in achados]


@pytest.mark.xfail(strict=True, reason="'termina em DATA' não é reconhecido (só 'término' e 'encerra').")
def test_termina_em_e_data_fim():
    achados = _do(detectar_texto("A vigência termina em 31/12/2026."), "vigencia")
    assert [c.data for c in achados if c.valor == "data_fim"] == ["2026-12-31"]


@pytest.mark.xfail(strict=True, reason="'vigorará de A a B' (sem a palavra 'vigência') não dá data de fim. A regra "
                                       "só cita 'vigencia'.")
def test_vigorar_de_a_a_b_acha_data_fim():
    achados = _do(detectar_texto("O contrato vigorará de 01/03/2026 a 28/02/2027."), "vigencia")
    assert [c.data for c in achados if c.valor == "data_fim"] == ["2027-02-28"]


@pytest.mark.xfail(strict=True, reason="Acento decomposto (NFD) quebra as palavras: dobrar() põe espaço no lugar da "
                                       "marca combinante. O chamador tem que passar o texto em NFC, como faz "
                                       "app/ai/evidencia.py.")
def test_nfd_nao_perde_negacao_de_reajuste():
    texto = unicodedata.normalize("NFD", "Não haverá reajuste no período.")
    achados = _do(detectar_texto(texto), "sem_reajuste")
    assert [(c.valor, c.forca) for c in achados] == [("sem_reajuste", "forte")]
