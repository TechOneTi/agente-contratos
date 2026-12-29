import json
import random
import time

from app.ai.analisar import pos_processar
from app.ai.esquema import validar_resposta_v2
from app.ai.evidencia import PaginaTexto, verificar
from app.ai.prompt import montar_mensagem
from app.config import Settings

SEGREDO = "SEGREDO-XYZ"


def pag(texto: str, ocr: bool = False) -> PaginaTexto:
    return PaginaTexto(texto=texto, ocr=ocr)


TRECHO_5 = "5% pelo IPCA acumulado nos últimos doze meses."


def test_numero_no_inicio_do_trecho_exato_recusado():
    pagina = "Cláusula 4. O reajuste de 15% pelo IPCA acumulado nos últimos doze meses."
    r = verificar(TRECHO_5, "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada, (r.motivo, r.score)
    assert r.motivo == "numero_diferente"


def test_numero_no_inicio_do_trecho_aproximado_recusado():
    trecho = ("5% ao ano pelo índice IPCA acumulado nos doze meses anteriores ao reajuste, conforme a clausxla terceira "
              "do contrato")
    pagina = ("15% ao ano pelo índice IPCA acumulado nos doze meses anteriores ao reajuste, conforme a cláusula terceira "
              "do contrato")
    r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=False)}})
    assert not r.verificada, (r.motivo, r.score)
    assert r.motivo == "numero_diferente"


def test_fuzz_numero_com_um_digito_a_mais_nunca_e_aceito():
    rnd = random.Random(11)
    base = ("{n}% ao ano pelo índice IPCA acumulado nos doze meses anteriores ao reajuste, conforme a cláusula terceira "
            "do contrato")
    aceitos = []
    for _ in range(400):
        n = rnd.choice(["2", "5", "7", "9", "25", "57"])
        trecho_lista = list(base.format(n=n))
        for _ in range(rnd.randint(1, 3)):
            i = rnd.randrange(20, len(trecho_lista))
            if trecho_lista[i].isalpha():
                trecho_lista[i] = "x"
        trecho = "".join(trecho_lista)
        pagina = base.format(n="1" + n)
        r = verificar(trecho, "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
        if r.verificada:
            aceitos.append((n, r.motivo, round(r.score, 1)))
    assert aceitos == [], f"{len(aceitos)} de 400 aceitos com número diferente: {aceitos[:3]}"


def test_trecho_que_corta_palavra_nao_e_exato():
    pagina = "Os preços serão reajustados pelo IPCA-E acumulado no período de doze meses."
    r = verificar("Os preços serão reajustados pelo IPCA acumulado no período", "D1", 1, {"D1": {1: pag(pagina)}})
    assert not r.verificada, (r.motivo, r.score)


def test_trecho_completado_alem_do_corte_nao_e_aceito_em_ocr():
    texto_enviado = "O preço será reajustado anualmente pelo IPCA acumulado nos últimos"
    pagina = "Cláusula de preços sem relação com o reajuste. " * 60 + texto_enviado
    r = verificar(texto_enviado + " doze meses.", "D1", 1, {"D1": {1: pag(pagina, ocr=True)}})
    assert not r.verificada, (r.motivo, r.score)


def test_controle_posicoes_com_acento_hifen_e_cf():
    texto = "Cabeçalho\n\nO reajuste é reaj-\nustado pelo índice​ de preço (IPCA) aplicável."
    r = verificar("reajustado pelo índice de preço (IPCA)", "D1", 1, {"D1": {1: pag(texto)}})
    assert r.verificada and r.inicio is not None
    assert texto[r.inicio:r.fim] == "reaj-\nustado pelo índice​ de preço (IPCA)"


def test_controle_documento_inexistente_no_citado_vai_para_o_outro():
    r = verificar("Os preços serão reajustados pelo IPCA acumulado nos últimos doze meses.", "D9", 1,
                  {"D1": {1: pag("Abertura. Os preços serão reajustados pelo IPCA acumulado nos últimos doze meses.")}})
    assert r.verificada and r.documento_corrigido and r.documento_encontrado == "D1"


def test_controle_pagina_vizinha_com_hifen_entre_paginas():
    paginas = {"D1": {1: pag("o reajuste será reaj-"), 2: pag("ustado anualmente pelo IPCA acumulado do período")}}
    r = verificar("o reajuste será reajustado anualmente pelo IPCA", "D1", 1, paginas)
    assert r.verificada and r.paginas_encontradas == (1, 2)


def test_controle_desempenho_contrato_grande():
    rnd = random.Random(1)
    palavras = ["contrato", "reajuste", "índice", "IPCA", "pagamento", "vigência", "cláusula", "prazo", "multa", "ação"]
    paginas = {"D1": {n: pag(" ".join(rnd.choice(palavras) for _ in range(400))) for n in range(1, 61)}}
    paginas["D2"] = {1: pag("texto de outro documento sem relação")}
    inicio = time.monotonic()
    r = verificar("cláusula de reajuste pela variação do índice nacional de preços ao consumidor amplo acumulada",
                  "D1", 30, paginas)
    assert not r.verificada and r.motivo == "nao_encontrado"
    assert time.monotonic() - inicio < 10


def test_controle_segredo_nao_vaza_em_aviso_nem_evidencias():
    texto_contrato = "Cláusula 4. O reajuste de 15% pelo IPCA acumulado nos últimos doze meses. Fim."
    contrato = {"agreement_header_id": 1, "agreement_number": "SINT-T", "supplier": "Fornecedor Sintético",
                "procurement_bu": "BU", "description": "Serviço sintético", "end_date": "2027-08-31"}
    anexos = [{"attached_document_id": None, "file_name": "a.pdf", "data": None, "texto": texto_contrato,
               "texto_status": "ok"}]
    _, _, mapa = montar_mensagem(contrato, anexos, 100_000, codigo="ab12")
    obj = {
        "documentos": [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None}],
        "reajuste": {"achados": [
            {"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": "D1", "pagina": 1,
             "trecho": "5% pelo IPCA acumulado nos últimos doze meses. " + SEGREDO},
            {"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": "D1", "pagina": 1,
             "trecho": "Trecho inventado sem relação com o contrato " + SEGREDO},
        ], "sem_reajuste": None},
        "confidencialidade": {"achados": []}, "lgpd": {"achados": []}, "vigencia": {"achados": []},
        "resumo": "Resumo sintético.", "confianca": "alta", "observacoes": None,
    }
    resp = validar_resposta_v2(json.dumps(obj, ensure_ascii=False))
    dados, avisos = pos_processar(resp, contrato, anexos, mapa, Settings(_env_file=None))
    assert SEGREDO not in json.dumps(avisos, ensure_ascii=False)
    assert SEGREDO not in json.dumps(dados["evidencias"], ensure_ascii=False)
    assert dados["precisa_revisao"] is True
