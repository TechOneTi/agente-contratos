import ast
import dataclasses
import pathlib
import time

import pytest

from app.ai.detectores import CAMPOS, FORCAS, Candidato, dobrar, detectar, detectar_texto
from app.ai.esquema import INDICES, TIPOS_VIGENCIA

CASOS = [
    ("Os valores serão reajustados anualmente pelo IPCA/IBGE.", "indice", "IPCA", "forte"),
    ("Os valores serão reajustados pelo | PCA acumulado no período.", "indice", "IPCA", "forte"),
    ("Os valores serão reajustados pelo lPCA acumulado.", "indice", "IPCA", "forte"),
    ("Os valores serão reajustados pelo 1PCA acumulado.", "indice", "IPCA", "forte"),
    ("O reajuste dar-se-á pelo Índice Nacional de Preços ao Consumidor Amplo.", "indice", "IPCA", "forte"),
    ("O reajuste dar-se-á pelo Índice Nacional de Preços ao Consumidor (INPC).", "indice", "INPC", "forte"),
    ("O reajuste dar-se-á pelo Índice Nacional de Preços ao Consumidor, sem o termo Amplo.", "indice", "INPC",
     "forte"),
    ("O reajuste dar-se-á pelo IPCA-E.", "indice", "IPCA-E", "forte"),
    ("O reajuste dar-se-á pelo IPCA-15.", "indice", "IPCA-15", "forte"),
    ("O reajuste dar-se-á pelo IPCA 15.", "indice", "IPCA-15", "forte"),
    ("O reajuste dar-se-á pelo IGP-M/FGV.", "indice", "IGP-M", "forte"),
    ("O reajuste dar-se-á pelo IGPM.", "indice", "IGP-M", "forte"),
    ("O reajuste dar-se-á pelo IGP M.", "indice", "IGP-M", "forte"),
    ("O reajuste dar-se-á pelo Índice Geral de Preços do Mercado.", "indice", "IGP-M", "forte"),
    ("O reajuste dar-se-á pelo IGP-DI.", "indice", "IGP-DI", "forte"),
    ("O reajuste dar-se-á pelo INCC-DI.", "indice", "INCC", "forte"),
    ("O reajuste dar-se-á pelo INCC-M.", "indice", "INCC", "forte"),
    ("O reajuste dar-se-á pelo IPC-FIPE.", "indice", "IPC-FIPE", "forte"),
    ("O reajuste dar-se-á pelo IPC da FIPE.", "indice", "IPC-FIPE", "forte"),
    ("O reajuste de 5% ao ano será aplicado.", "indice", "percentual_fixo", "forte"),
    ("A multa de 2% sobre o valor é devida.", "indice", None, None),
    ("Tabela de valores: IPCA 0,35 em janeiro.", "indice", "IPCA", "fraca"),
    ("Não haverá reajuste no período.", "sem_reajuste", "sem_reajuste", "forte"),
    ("Os preços fixos e irreajustáveis durante a vigência.", "sem_reajuste", "sem_reajuste", "forte"),
    ("Os valores não serão reajustados.", "sem_reajuste", "sem_reajuste", "forte"),
    ("As partes manterão sigilo sobre as informações trocadas.", "confidencialidade", "sim", "forte"),
    ("As partes firmam Acordo de Confidencialidade (NDA).", "confidencialidade", "sim", "forte"),
    ("Fica vedado à Contratada não divulgar a terceiros as informações.", "confidencialidade", "sim", "forte"),
    ("Documento marcado como CONFIDENCIAL.", "confidencialidade", "sim", "fraca"),
    ("Fica respeitado o sigilo bancário do fornecedor.", "confidencialidade", "sim", "fraca"),
    ("Fica vedada a quebra de sigilo fiscal.", "confidencialidade", "sim", "fraca"),
    ("As partes manterão o sigilo bancário das contas.", "confidencialidade", "sim", "fraca"),
    ("Cláusula Décima – Da Confidencialidade.", "confidencialidade", "sim", "forte"),
    ("As informações confidenciais serão protegidas.", "confidencialidade", "sim", "forte"),
    ("Aplica-se a Lei nº 13.709/2018.", "lgpd", "sim", "forte"),
    ("Os dados serão tratados conforme a LGPD.", "lgpd", "sim", "forte"),
    ("Aplica-se a Lei Geral de Proteção de Dados.", "lgpd", "sim", "forte"),
    ("O fornecedor cumprirá a regra sobre dados pessoais.", "lgpd", "sim", "fraca"),
    ("O valor de R$ 13.709,00 é devido.", "lgpd", None, None),
    ("O contrato vigorará até 31/12/2026.", "vigencia", "data_fim", "forte"),
    ("A vigência se estende até 31 de dezembro de 2026.", "vigencia", "data_fim", "forte"),
    ("O contrato vigorará até 1º de janeiro de 2027.", "vigencia", "data_fim", "forte"),
    ("O contrato vigorará até 31/02/2026.", "vigencia", None, None),
    ("O prazo de vigência é de 12 (doze) meses.", "vigencia", "prazo_meses", "forte"),
    ("O contrato terá prazo de doze meses.", "vigencia", "prazo_meses", "forte"),
    ("O contrato terá prazo de 2 (dois) anos.", "vigencia", "prazo_meses", "forte"),
    ("Para entrega, o prazo de 3 meses para entrega do material.", "vigencia", "prazo_meses", "fraca"),
    ("O contrato vigora por prazo indeterminado.", "vigencia", "indeterminada", "forte"),
    ("O contrato será renovado automaticamente.", "vigencia", "renovacao_automatica", "forte"),
    ("A renovação automática ocorrerá anualmente.", "vigencia", "renovacao_automatica", "forte"),
    ("O contrato será prorrogado automaticamente.", "vigencia", "renovacao_automatica", "forte"),
    ("O contrato vigora a partir de 01/03/2026.", "vigencia", "inicio_referencia", "fraca"),
    ("Índice Nacional de Preços ao Consumidor Amplo (IPCA-E).", "indice", "IPCA-E", "forte"),
    ("Índice Nacional de Preços ao Consumidor Amplo (IPCA-15).", "indice", "IPCA-15", "forte"),
    ("A vigência do contrato é de 12 meses.", "vigencia", "prazo_meses", "forte"),
    ("A vigência é de cinco anos.", "vigencia", "prazo_meses", "forte"),
    ("O contrato vigora a partir do dia 01/03/2026.", "vigencia", "inicio_referencia", "fraca"),
    ("Conforme a Lei nº 13.709, de 2018.", "lgpd", "sim", "forte"),
    ("Processo nº 13709/2026 em tramitação.", "lgpd", "sim", "fraca"),
    ("O fornecedor entregará os produtos.", "indice", None, None),
    ("O fornecedor entregará os produtos.", "vigencia", None, None),
]

DETALHES = [
    ("O reajuste de 5% ao ano será aplicado.", "indice", "percentual_fixo", "percentual", 5.0),
    ("O reajuste de 4,5% ao ano será aplicado.", "indice", "percentual_fixo", "percentual", 4.5),
    ("O reajuste de 5% será aplicado.", "indice", "percentual_fixo", "forca", "fraca"),
    ("O reajuste de 4,5% ao ano será aplicado.", "indice", "percentual_fixo", "forca", "forte"),
    ("O valor será corrigido pelo IGP-M.", "indice", "IGP-M", "forca", "forte"),
    ("Tabela 4, coluna Índice Nacional de Preços ao Consumidor Amplo, valores em reais.", "indice", "IPCA", "forca",
     "fraca"),
    ("O contrato vigorará até 31.12.2026.", "vigencia", "data_fim", "data", "2026-12-31"),
    ("O contrato vigorará até 31-12-2026.", "vigencia", "data_fim", "data", "2026-12-31"),
    ("O contrato vigorará até o dia 31/12/2026.", "vigencia", "data_fim", "data", "2026-12-31"),
    ("A vigência se estende até primeiro de janeiro de 2027.", "vigencia", "data_fim", "data", "2027-01-01"),
    ("O contrato vigorará até 1o de janeiro de 2027.", "vigencia", "data_fim", "data", "2027-01-01"),
    ("O contrato vigorará até 1° de janeiro de 2027.", "vigencia", "data_fim", "data", "2027-01-01"),
    ("Os valores valem a partir de 01/03/2026.", "vigencia", "inicio_referencia", "data", "2026-03-01"),
    ("O contrato terá prazo de doze meses.", "vigencia", "prazo_meses", "meses", 12),
    ("O contrato terá prazo de 2 (dois) anos.", "vigencia", "prazo_meses", "meses", 24),
    ("O contrato terá prazo de trinta e seis meses.", "vigencia", "prazo_meses", "meses", 36),
    ("O contrato terá prazo de sessenta meses.", "vigencia", "prazo_meses", "meses", 60),
    ("O contrato terá prazo de vinte e quatro meses.", "vigencia", "prazo_meses", "meses", 24),
    ("O contrato terá prazo de 36 meses.", "vigencia", "prazo_meses", "meses", 36),
    ("O prazo de 3 meses para entrega.", "vigencia", "prazo_meses", "forca", "fraca"),
    ("O prazo de vigência de 3 meses.", "vigencia", "prazo_meses", "forca", "forte"),
    ("Vigência de 01/01/2026 a 31/12/2026.", "vigencia", "data_fim", "data", "2026-12-31"),
    ("Vigência de 01/01/2026 a 31/12/2026.", "vigencia", "data_fim", "forca", "forte"),
    ("Vigência de 01/01/2026 a 31/12/2026.", "vigencia", "inicio_referencia", "data", "2026-01-01"),
    ("Vigência de 01/01/2026 a 31/12/2026.", "vigencia", "inicio_referencia", "forca", "fraca"),
    ("A vigência do contrato é de 12 meses.", "vigencia", "prazo_meses", "meses", 12),
    ("O contrato vigora a partir do dia 01/03/2026.", "vigencia", "inicio_referencia", "data", "2026-03-01"),
    ("Índice Nacional de Preços ao Consumidor Amplo (IPCA-E).", "indice", "IPCA-E", "forca", "forte"),
]

NEGATIVAS = [
    ("O contrato vigorará até 31 de fevereiro de 2026.", "vigencia"),
    ("O contrato vigorará até 13/13/2026.", "vigencia"),
    ("Multa de 5% ao ano.", "indice"),
    ("O reajuste foi aprovado. Em 5% ao ano.", "indice"),
    ("O reajuste de 100% ao ano.", "indice"),
    ("Cláusula sobre a multa de 10%.", "indice"),
]

OBRIGATORIAS = [
    "| PCA", "lPCA", "1PCA", "Consumidor Amplo", "(INPC)", "IPCA-E", "IPCA-15", "IPCA 15", "IGP-M/FGV", "IGPM",
    "IGP M", "Mercado", "IGP-DI", "INCC-DI", "INCC-M", "IPC-FIPE", "IPC da FIPE", "5% ao ano", "sobre o valor",
    "Tabela", "Não haverá reajuste", "irreajustáveis", "não serão reajustados", "sigilo sobre", "NDA",
    "não divulgar a terceiros", "CONFIDENCIAL", "sigilo bancário", "13.709", "LGPD", "Proteção de Dados",
    "dados pessoais", "31/12/2026", "31 de dezembro de 2026", "1º de janeiro de 2027", "31/02/2026", "(doze) meses",
    "doze meses", "2 (dois) anos", "3 meses", "indeterminado", "renovação automática", "prorrogado automaticamente",
    "01/03/2026", "O fornecedor entregará os produtos.",
]


def _ids(casos):
    return [f"{i:02d}-{c[1]}-{c[2] or 'nenhum'}" for i, c in enumerate(casos)]


def _do_campo(candidatos, campo):
    return [c for c in candidatos if c.campo == campo]


def test_tabela_tem_pelo_menos_45_casos():
    assert len(CASOS) >= 45, f"só {len(CASOS)} casos; o mínimo é 45"


def test_tabela_cobre_os_termos_obrigatorios():
    frases = [c[0] for c in CASOS] + [d[0] for d in DETALHES] + [n[0] for n in NEGATIVAS]
    faltando = [termo for termo in OBRIGATORIAS if not any(termo in frase for frase in frases)]
    assert faltando == [], f"termos obrigatórios sem frase de teste: {faltando}"


@pytest.mark.parametrize("frase, campo, valor, forca", CASOS, ids=_ids(CASOS))
def test_tabela_de_frases(frase, campo, valor, forca):
    do_campo = _do_campo(detectar_texto(frase), campo)
    if valor is None:
        assert do_campo == [], f"achou '{campo}' onde não devia: {[c.valor for c in do_campo]}"
        return
    assert do_campo, f"nenhum candidato em '{campo}'"
    assert {c.valor for c in do_campo} == {valor}, f"valores achados: {sorted({c.valor for c in do_campo})}"
    assert {c.forca for c in do_campo} == {forca}, f"forças achadas: {sorted({c.forca for c in do_campo})}"


@pytest.mark.parametrize("frase, campo, valor, atributo, esperado", DETALHES,
                         ids=[f"{i:02d}-{d[3]}" for i, d in enumerate(DETALHES)])
def test_detalhes_de_valor_e_forca(frase, campo, valor, atributo, esperado):
    do = [c for c in detectar_texto(frase) if c.campo == campo and c.valor == valor]
    assert len(do) == 1, f"{len(do)} candidatos '{campo}/{valor}'; a frase deve dar exatamente 1"
    assert getattr(do[0], atributo) == esperado


@pytest.mark.parametrize("frase, campo", NEGATIVAS, ids=[f"neg-{i:02d}" for i in range(len(NEGATIVAS))])
def test_negativas_nao_acham_no_campo(frase, campo):
    assert _do_campo(detectar_texto(frase), campo) == []


def test_frase_neutra_nao_acha_nada():
    assert detectar_texto("O fornecedor entregará os produtos.") == []


def test_valores_e_forcas_estao_nos_nomes_do_esquema():
    textos = [c[0] for c in CASOS] + [d[0] for d in DETALHES] + [n[0] for n in NEGATIVAS]
    valores_validos = {
        "indice": set(INDICES) - {"outro"},
        "sem_reajuste": {"sem_reajuste"},
        "confidencialidade": {"sim"},
        "lgpd": {"sim"},
        "vigencia": set(TIPOS_VIGENCIA) | {"inicio_referencia"},
    }
    for texto in textos:
        for c in detectar_texto(texto):
            assert c.campo in CAMPOS and c.forca in FORCAS
            assert c.valor in valores_validos[c.campo], (c.campo, c.valor)


def test_constantes_do_contrato():
    assert CAMPOS == ("indice", "sem_reajuste", "confidencialidade", "lgpd", "vigencia")
    assert FORCAS == ("forte", "fraca")


def test_dobrar_mantem_comprimento():
    textos = [
        "Índice Nacional de Preços ao Consumidor – Ç 😀 é",
        "áb́ć",
        "́̃̀",
        "x​y­z",
        "ﬁ ß İ Ǆ ẞ",
        "Ação — ÉÊ 😀👍🏽 ",
        "ç" * 1000,
        "",
    ]
    for texto in textos:
        assert len(dobrar(texto)) == len(texto), repr(texto)


def test_dobrar_tira_acento_e_maiuscula():
    assert dobrar("Índice, Preços, ÇÃO, é ÉÊ") == "indice, precos, cao, e ee"


def test_marca_combinante_solta_vira_espaco():
    assert dobrar("á") == "a "
    assert dobrar("́") == " "


def test_posicoes_no_texto_original():
    texto = "Os preços serão reajustados pelo Índice Nacional de Preços ao Consumidor Amplo, conforme a Cláusula 5ª."
    indices = _do_campo(detectar_texto(texto), "indice")
    assert len(indices) == 1
    assert texto[indices[0].inicio:indices[0].fim] == "Índice Nacional de Preços ao Consumidor Amplo"


def test_posicao_do_ocr_e_do_percentual_no_texto_original():
    texto = "Os valores serão reajustados pelo | PCA acumulado. Outro reajuste de 5% ao ano."
    indices = {c.valor: c for c in detectar_texto(texto) if c.campo == "indice"}
    assert texto[indices["IPCA"].inicio:indices["IPCA"].fim] == "| PCA"
    assert texto[indices["percentual_fixo"].inicio:indices["percentual_fixo"].fim] == "5%"
    assert indices["percentual_fixo"].inicio == texto.index("5%")


def test_posicao_da_data_no_texto_original():
    texto = "Este contrato é válido. O contrato vigorará até 31 de dezembro de 2026, salvo acordo."
    vigencia = _do_campo(detectar_texto(texto), "vigencia")
    assert len(vigencia) == 1
    trecho = texto[vigencia[0].inicio:vigencia[0].fim]
    assert trecho.startswith("vigorará") and trecho.endswith("2026")


def test_posicao_do_trecho_com_quebra_de_linha_no_texto_original():
    texto = "Os valores serão reajustados pelo IPCA-\nE acumulado."
    indices = _do_campo(detectar_texto(texto), "indice")
    assert [texto[c.inicio:c.fim] for c in indices] == ["IPCA-\nE"]


def test_posicoes_validas_em_todas_as_frases():
    for frase, *_ in CASOS + DETALHES:
        for c in detectar_texto(frase):
            assert 0 <= c.inicio < c.fim <= len(frase), frase
            assert dobrar(frase)[c.inicio:c.fim] == dobrar(frase[c.inicio:c.fim]), frase


def test_detectar_ordena_documento_pagina_posicao():
    paginas = {
        "D10": {2: "Reajuste pelo IPCA.", 1: "O contrato vigorará até 31/12/2026."},
        "D2": {3: "Reajuste pelo IGP-M.", 1: "Reajuste pelo IPCA e IPCA-E."},
    }
    achados = detectar(paginas)
    assert [(c.documento, c.pagina) for c in achados] == [("D2", 1), ("D2", 1), ("D2", 3), ("D10", 1), ("D10", 2)]
    da_pagina = [c.inicio for c in achados if (c.documento, c.pagina) == ("D2", 1)]
    assert da_pagina == sorted(da_pagina)


def test_varias_ocorrencias_na_mesma_pagina():
    texto = "Cláusula 4: reajuste pelo IPCA. Cláusula 9: reajuste pelo IPCA novamente."
    indices = _do_campo(detectar_texto(texto), "indice")
    assert len(indices) == 2
    assert {c.valor for c in indices} == {"IPCA"}
    assert indices[0].inicio < indices[1].inicio


@pytest.mark.parametrize("texto, valor", [
    ("reajuste pelo IPCA-E", "IPCA-E"),
    ("reajuste pelo IPCA-15", "IPCA-15"),
    ("reajuste pelo Índice Nacional de Preços ao Consumidor Amplo Especial", "IPCA-E"),
])
def test_sem_sobreposicao_no_mesmo_campo(texto, valor):
    indices = _do_campo(detectar_texto(texto), "indice")
    assert len(indices) == 1
    assert indices[0].valor == valor


def test_intervalos_do_mesmo_campo_nunca_se_cruzam():
    texto = ("reajuste pelo IPCA-E, depois IPCA-15, IPCA, INPC e IGP-DI; reajuste pelo IGP-M/FGV ou IGP M, "
             "INCC-DI, IPC da FIPE, sem reajuste e preços fixos e irreajustáveis; confidencial, sigilo bancário, "
             "manterão sigilo sobre dados pessoais e LGPD; vigorará até 31/12/2026 e prazo de 3 anos.")
    achados = detectar_texto(texto)
    for campo in CAMPOS:
        intervalos = sorted((c.inicio, c.fim) for c in _do_campo(achados, campo))
        for (_, fim_a), (inicio_b, _) in zip(intervalos, intervalos[1:]):
            assert fim_a <= inicio_b, f"sobreposição no campo {campo}"


def test_sobreposicao_entre_campos_nao_descarta():
    achados = detectar_texto("Cláusula de confidencialidade e dados pessoais do contratado.")
    assert {(c.campo, c.forca) for c in achados} == {("confidencialidade", "forte"), ("lgpd", "fraca")}


def test_lei_geral_nao_gera_protecao_de_dados_fraca_sobreposta():
    lgpd = _do_campo(detectar_texto("Aplica-se a Lei Geral de Proteção de Dados."), "lgpd")
    assert [(c.valor, c.forca) for c in lgpd] == [("sim", "forte")]


def test_sigilo_bancario_nao_rebaixa_obrigacao_vizinha():
    texto = "As partes manterão sigilo bancário e manterão sigilo sobre as informações do projeto."
    achados = _do_campo(detectar_texto(texto), "confidencialidade")
    assert sorted(c.forca for c in achados) == ["forte", "fraca"]
    fraca = [c for c in achados if c.forca == "fraca"][0]
    forte = [c for c in achados if c.forca == "forte"][0]
    assert texto[fraca.inicio:fraca.fim] == "sigilo bancário"
    assert texto[forte.inicio:forte.fim].endswith("manterão sigilo")
    assert forte.inicio < fraca.inicio < fraca.fim <= forte.fim


def test_sigilo_bancario_nunca_vira_forte():
    for texto in ("A Contratada tem obrigação de sigilo bancário.",
                  "As partes manterão o sigilo bancário das contas.",
                  "O sigilo fiscal do contribuinte é garantido por lei."):
        achados = _do_campo(detectar_texto(texto), "confidencialidade")
        assert achados, texto
        assert {c.forca for c in achados} == {"fraca"}, texto


def test_janela_de_reajuste_de_150_caracteres_antes_e_depois():
    perto = "reajuste " + "palavra " * 10 + "IPCA."
    longe = "reajuste " + "palavra " * 25 + "IPCA."
    depois_perto = "IPCA " + "palavra " * 10 + "reajuste."
    depois_longe = "IPCA " + "palavra " * 25 + "reajuste."
    assert _do_campo(detectar_texto(perto), "indice")[0].forca == "forte"
    assert _do_campo(detectar_texto(longe), "indice")[0].forca == "fraca"
    assert _do_campo(detectar_texto(depois_perto), "indice")[0].forca == "forte"
    assert _do_campo(detectar_texto(depois_longe), "indice")[0].forca == "fraca"


def test_percentual_nao_atravessa_ponto_nem_paragrafo():
    assert _do_campo(detectar_texto("O reajuste foi aprovado. Em 5% ao ano."), "indice") == []
    assert _do_campo(detectar_texto("reajuste\n\n de 5% ao ano"), "indice") == []


def test_sem_reajuste_e_sempre_forte_mesmo_sem_contexto():
    achados = detectar_texto("Não haverá reajuste.")
    assert [(c.valor, c.forca) for c in achados] == [("sem_reajuste", "forte")]


def test_pagina_e_documento_entram_nos_candidatos():
    achados = detectar_texto("Reajuste pelo IPCA.", "D7", 4)
    assert achados and achados[0].documento == "D7" and achados[0].pagina == 4


def test_candidato_e_imutavel():
    candidato = detectar_texto("Reajuste pelo IPCA.")[0]
    assert isinstance(candidato, Candidato)
    with pytest.raises(dataclasses.FrozenInstanceError):
        candidato.valor = "IGP-M"


def test_entrada_vazia():
    assert detectar({}) == []
    assert detectar({"D1": {}}) == []
    assert detectar({"D1": {1: ""}}) == []
    assert detectar_texto("") == []


def test_nao_explode_com_texto_grande():
    neutro = "Cláusula sintética sem termos de interesse, apenas palavras comuns. " * 3500
    texto = neutro + " reajuste pelo IPCA"
    inicio = time.perf_counter()
    achados = detectar({"D1": {1: texto}})
    duracao = time.perf_counter() - inicio
    assert duracao < 2.0, f"{duracao:.2f}s para {len(texto)} caracteres"
    assert [c.valor for c in achados if c.campo == "indice"] == ["IPCA"]


def test_nao_explode_com_repeticao_adversaria():
    texto = "prazo " * 40000 + "vigorar " * 20000 + "IPCA-" * 20000
    inicio = time.perf_counter()
    detectar_texto(texto)
    assert time.perf_counter() - inicio < 2.0


PROIBIDOS = ("app.db", "app.models", "app.ai.analisar", "app.ai.claude_login", "app.ai.evidencia", "app.jobs",
             "app.oracle_client", "httpx", "anthropic", "logging", "requests", "urllib", "http", "socket",
             "subprocess", "sqlite3", "sqlalchemy", "app.config")


def test_modulo_puro_sem_io_nem_log():
    fonte = pathlib.Path(detectores_arquivo()).read_text(encoding="utf-8")
    arvore = ast.parse(fonte)
    nomes = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            nomes += [alias.name for alias in no.names]
        elif isinstance(no, ast.ImportFrom) and no.module:
            nomes.append(no.module)
    for nome in nomes:
        for proibido in PROIBIDOS:
            assert not (nome == proibido or nome.startswith(proibido + ".")), nome
    assert "print(" not in fonte


def detectores_arquivo() -> str:
    import app.ai.detectores as modulo
    return modulo.__file__


def test_sigilo_bancario_dentro_de_obrigacao_sai_forte_e_fraca():
    texto = "As partes manterão sigilo bancário e confidencialidade das informações."
    achados = _do_campo(detectar_texto(texto), "confidencialidade")
    forte = [c for c in achados if c.forca == "forte"]
    fraca = [c for c in achados if c.forca == "fraca" and texto[c.inicio:c.fim] == "sigilo bancário"]
    assert len(forte) == 1 and len(fraca) == 1
    assert forte[0].inicio < fraca[0].inicio < fraca[0].fim <= forte[0].fim


def test_sigilo_bancario_sozinho_nao_vira_obrigacao_forte_com_mascara():
    achados = _do_campo(detectar_texto("As partes manterão o sigilo bancário das contas."), "confidencialidade")
    assert [c.forca for c in achados] == ["fraca"]


def test_intervalo_com_inicio_invalido_acha_so_o_fim():
    achados = _do_campo(detectar_texto("Vigência de 31/02/2026 a 31/12/2026."), "vigencia")
    assert [(c.valor, c.data, c.forca) for c in achados] == [("data_fim", "2026-12-31", "forte")]


def test_intervalo_nao_engole_data_de_outra_clausula():
    texto = "A vigência começa em 01/01/2026. Outra cláusula trata de 31/12/2030 em diante."
    achados = _do_campo(detectar_texto(texto), "vigencia")
    assert all(c.data != "2030-12-31" or c.valor != "data_fim" for c in achados)


def test_lei_13709_forte_so_com_lei_antes_ou_ano_depois():
    forte = _do_campo(detectar_texto("Aplica-se a Lei nº 13.709/2018."), "lgpd")
    fraca = _do_campo(detectar_texto("Processo nº 13709/2026 em tramitação."), "lgpd")
    depois = _do_campo(detectar_texto("Conforme 13.709/2018, sem a sigla."), "lgpd")
    sem_barra = _do_campo(detectar_texto("Conforme 13.709, de 2018, sem a sigla."), "lgpd")
    assert [c.forca for c in forte] == ["forte"]
    assert [c.forca for c in fraca] == ["fraca"]
    assert [c.forca for c in depois] == ["forte"]
    assert [c.forca for c in sem_barra] == ["fraca"]


def test_lei_13709_com_valor_em_reais_nao_acha():
    assert _do_campo(detectar_texto("O valor de R$ 13.709,00 é devido."), "lgpd") == []


def test_padroes_sem_quantificador_sem_limite():
    from app.ai.detectores import REGRAS

    proibidos = (r"\w*", r"\w+", r"[^.]*", r"[^.]+", r".*", r".+", r"[a-z]*", r"[a-z]+", r"[a-z ]+")
    for campo, regras in REGRAS.items():
        for regex, _regra, _mascarar in regras:
            for trecho in proibidos:
                assert trecho not in regex.pattern, (campo, trecho)


def test_palavra_longa_sem_espaco_regra_de_retrocesso():
    inicio = time.perf_counter()
    detectar_texto("valid" * 2000 + " renova" * 500)
    assert time.perf_counter() - inicio < 2.0


def test_comeca_em_nao_e_data_fim():
    assert _do_campo(detectar_texto("A vigência começa em 01/01/2026."), "vigencia") == []


def test_inicio_em_nao_e_data_fim():
    assert _do_campo(detectar_texto("O contrato terá início em 01/01/2026."), "vigencia") == []


def test_termino_em_e_data_fim_forte():
    achados = _do_campo(detectar_texto("O contrato tem vigência com término em 31/12/2026."), "vigencia")
    assert [(c.valor, c.data, c.forca) for c in achados if c.valor == "data_fim"] == [
        ("data_fim", "2026-12-31", "forte")]


def test_vigencia_de_a_ate_b_acha_inicio_e_fim():
    texto = "Vigência de 01/01/2026 até 31/12/2026."
    achados = _do_campo(detectar_texto(texto), "vigencia")
    assert sorted((c.valor, c.data, c.forca) for c in achados) == [
        ("data_fim", "2026-12-31", "forte"), ("inicio_referencia", "2026-01-01", "fraca")]
    inicio = [c for c in achados if c.valor == "inicio_referencia"][0]
    assert texto[inicio.inicio:inicio.fim] == "01/01/2026"


@pytest.mark.parametrize("texto", [
    "indice geral de precos" + " " * 20000 + "x",
    "igp" + " " * 40000,
    "indice nacional de precos ao consumidor" + " " * 40000 + "x",
    "ipca" + " " * 40000 + "x",
    "ipca -" + " " * 40000 + "x",
    "em 1" + " " * 40000 + "x",
], ids=["igp-geral-20k", "igp-40k", "consumidor-40k", "ipca-40k", "ipca-traco-40k", "data-1-40k"])
def test_espacos_longos_nao_retrocedem(texto):
    inicio = time.perf_counter()
    detectar_texto(texto)
    duracao = time.perf_counter() - inicio
    assert duracao < 2.0, f"{duracao:.2f}s"


def test_prazo_de_entrega_ate_data_nao_e_data_fim():
    achados = _do_campo(detectar_texto("O prazo de entrega é até 31/03/2026."), "vigencia")
    assert not any(c.valor == "data_fim" for c in achados), [(c.valor, c.data) for c in achados]


@pytest.mark.parametrize("frase", [
    "O prazo de vigência é até 31/12/2026.",
    "O prazo contratual é até 31/12/2026.",
    "O prazo do contrato vai até 31/12/2026.",
])
def test_prazo_de_vigencia_contratual_ou_do_contrato_ate_data_e_data_fim(frase):
    achados = _do_campo(detectar_texto(frase), "vigencia")
    assert [(c.valor, c.data, c.forca) for c in achados if c.valor == "data_fim"] == [
        ("data_fim", "2026-12-31", "forte")]
