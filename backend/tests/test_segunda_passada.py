import ast
import json
import logging
import re
import asyncio
from datetime import date
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.ai import analisar as modulo
from app.ai import segunda_passada as sp
from app.ai.analisar import ErroAnalise, _chamar_mock, analisar_contrato, pos_processar
from app.ai.consolidacao import CampoConsolidado, consolidar, docs_do_contexto
from app.ai.detectores import Candidato, detectar
from app.ai.esquema import RespostaV2
from app.ai.evidencia import paginas_do_mapa
from app.ai.limite import ErroLimiteUso
from app.ai.prompt import montar_mensagem
from app.config import Settings
from app.jobs import analise as job

CONTRATO = {"agreement_number": "SINT-18", "supplier": "Fornecedor Sintético", "description": "Serviço sintético",
            "start_date": "2025-01-01", "end_date": "2027-12-31"}
SIGILO = "As partes manterão sigilo sobre as informações sintéticas."
SEM_REAJUSTE = "Os preços deste contrato são fixos e irreajustáveis durante toda a vigência."
LGPD = "Cumprirão a Lei Geral de Proteção de Dados nas operações sintéticas."
IPCA = "Os preços serão reajustados anualmente pelo IPCA acumulado nos últimos doze meses."
BANCARIO = "As partes respeitam o sigilo bancário das contas sintéticas."
PRAZO = "O prazo de vigência é de 12 meses."
ENCHIMENTO = "Cláusula sintética de apoio, sem termo relevante nenhum. " * 25


def _ajustes(**campos):
    base = {"ai_mode": "mock", "ai_mock_atraso": 0, "ai_mock_falhas": False}
    return Settings(_env_file=None, **{**base, **campos})


def _anexos(*textos, categorias=None):
    cats = categorias or (["principal"] + ["suporte"] * (len(textos) - 1))
    return [{"attached_document_id": 100 + i, "file_name": f"sintetico{i}.pdf", "categoria": cat,
             "versao_contrato": 1 if cat == "principal" else None, "data": "2025-01-01T00:00:00",
             "texto": texto, "texto_status": "ok"}
            for i, (texto, cat) in enumerate(zip(textos, cats))]


def _mundo(*textos, categorias=None):
    anexos = _anexos(*textos, categorias=categorias)
    _, _, mapa = montar_mensagem(CONTRATO, anexos, 100_000)
    return anexos, mapa, paginas_do_mapa(mapa)


def _detectar(paginas):
    return detectar({rotulo: {n: p.texto for n, p in por.items()} for rotulo, por in paginas.items()})


def _resp(documentos=None, reajuste=(), sem_reajuste=None, confidencialidade=(), lgpd=(), vigencia=()):
    return {
        "documentos": list(documentos or [{"id": "D1", "tipo": "contrato", "data_documento": None,
                                           "numero_aditivo": None}]),
        "reajuste": {"achados": list(reajuste), "sem_reajuste": sem_reajuste},
        "confidencialidade": {"achados": list(confidencialidade)},
        "lgpd": {"achados": list(lgpd)},
        "vigencia": {"achados": list(vigencia)},
        "resumo": "Resumo sintético.", "confianca": "alta", "observacoes": None,
    }


def _cons(resp_dict, anexos, mapa, paginas, nao_baixados=0):
    resp = RespostaV2.model_validate(resp_dict)
    candidatos = _detectar(paginas)
    cons = consolidar(resp, [], docs_do_contexto(mapa, anexos), candidatos, "2025-01-01",
                      anexos_nao_baixados=nao_baixados)
    return resp, cons, candidatos


def _seg(decisao, valor=None, motivo=None, documento="D1", pagina=1, trecho=None, prazo=None):
    evidencia = None if trecho is None else {"documento": documento, "pagina": pagina, "trecho": trecho}
    return json.dumps({"decisao": decisao, "valor": valor, "motivo": motivo, "evidencia": evidencia,
                       "valor_prazo_meses": prazo}, ensure_ascii=False)


class Falso:
    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.recebidas = []

    def __call__(self, sistema, mensagens):
        self.recebidas.append((sistema, [dict(m) for m in mensagens]))
        resposta = self.respostas[min(len(self.recebidas) - 1, len(self.respostas) - 1)]
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta, "falso:teste"

    @property
    def chamadas(self):
        return len(self.recebidas)


def _evidencia(caminho, documento="D1", pagina=1, verificada=True):
    return {"caminho": caminho, "documento": documento, "pagina": pagina, "verificada": verificada,
            "score": 100.0 if verificada else 40.0,
            "documento_encontrado": documento if verificada else None,
            "paginas_encontradas": [pagina] if verificada else [],
            "pagina_corrigida": False, "documento_corrigido": False,
            "inicio": 0 if verificada else None, "fim": 10 if verificada else None,
            "motivo": "exato" if verificada else "nao_encontrado"}


def _itens_do_bloco(pedido):
    m = re.search(r"<trechos-([0-9a-f]+)>\n(.*)\n</trechos-\1>", pedido, re.DOTALL)
    corpo = m.group(2)
    return [(d, int(p), t.strip()) for d, p, t in re.findall(
        r"^\[(D\d+) p\.(\d+)\]\n(.*?)(?=\n\n\[D\d+ p\.\d+\]\n|\Z)", corpo, re.DOTALL | re.MULTILINE)]


def _usuario(chamada):
    return chamada[1][0]["content"]


def test_sem_conflito_nenhuma_chamada():
    anexos, mapa, paginas = _mundo("Contrato sintético sem cláusulas relevantes.")
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("incerto"))
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert chamar.chamadas == 0
    assert resumo == {"chamadas": 0, "resolvidos": 0, "campos": []}
    assert avisos == []
    assert novo.para_dict() == cons.para_dict()


def test_conflito_de_outro_tipo_nao_chama():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp = RespostaV2.model_validate(_resp(confidencialidade=[{"documento": "D1", "pagina": 1,
                                                              "trecho": "Trecho inventado que não existe."}]))
    ev = [_evidencia("confidencialidade.achados[0]", verificada=False)]
    cands = _detectar(paginas)
    cons = consolidar(resp, ev, docs_do_contexto(mapa, anexos), cands, "2025-01-01")
    assert cons.confidencialidade.status == "conflito"
    assert "evidência não conferida" in cons.confidencialidade.motivos[0]
    anexos, mapa, paginas = _mundo(IPCA, "Os preços serão reajustados pelo IGP-M acumulado nos últimos doze meses.",
                                   categorias=["principal", "suporte"])
    resp = RespostaV2.model_validate(_resp(
        documentos=[{"id": "D1", "tipo": "contrato", "data_documento": "2025-03-01", "numero_aditivo": None},
                    {"id": "D2", "tipo": "aditivo", "data_documento": "2025-03-01", "numero_aditivo": None}],
        reajuste=[{"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": "D1",
                   "pagina": 1, "trecho": IPCA},
                  {"indice": "IGP-M", "papel": "principal", "periodicidade": "anual", "documento": "D2",
                   "pagina": 1, "trecho": "Os preços serão reajustados pelo IGP-M acumulado nos últimos doze meses."}]))
    ev = [_evidencia("reajuste.achados[0]", "D1"), _evidencia("reajuste.achados[1]", "D2")]
    cands = _detectar(paginas)
    cons = consolidar(resp, ev, docs_do_contexto(mapa, anexos), cands, "2025-01-01")
    assert cons.reajuste.status == "conflito"
    assert "documentos contraditórios" in cons.reajuste.motivos[0]
    anexos, mapa, paginas = _mundo(f"{IPCA} {SEM_REAJUSTE}")
    resp = RespostaV2.model_validate(_resp(sem_reajuste={"documento": "D1", "pagina": 1, "trecho": SEM_REAJUSTE}))
    ev = [_evidencia("reajuste.sem_reajuste")]
    cands = _detectar(paginas)
    cons = consolidar(resp, ev, docs_do_contexto(mapa, anexos), cands, "2025-01-01")
    assert cons.reajuste.status == "conflito"
    assert cons.reajuste.motivos[0].startswith("detector encontrou índice (IPCA)")
    chamar = Falso(_seg("incerto"))
    _novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert chamar.chamadas == 0
    assert resumo["chamadas"] == 0


def test_resolve_para_confirmado_com_evidencia_verificada():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    assert cons.confidencialidade.status == "conflito"
    chamar = Falso(_seg("confirmado", "sim", documento="D1", pagina=1, trecho=SIGILO))
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert chamar.chamadas == 1
    assert novo.confidencialidade.status == "confirmado"
    assert novo.confidencialidade.caminho == "segunda_passada.confidencialidade"
    assert (novo.confidencialidade.documento, novo.confidencialidade.pagina) == ("D1", 1)
    assert novo.confidencialidade.motivos == [sp.MOTIVO_CONFIRMADO]
    assert resumo["resolvidos"] == 1
    assert resumo["campos"][0] == {"campo": "confidencialidade", "decisao": "confirmado",
                                   "motivo": sp.MOTIVO_CONFIRMADO, "verificada": True, "documento": "D1",
                                   "pagina": 1}
    assert avisos == []


def test_confirmado_sem_evidencia_verificada_mantem_conflito():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("confirmado", "sim", trecho="Trecho inventado que não existe no texto enviado."))
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert novo.confidencialidade.status == "conflito"
    assert novo.confidencialidade.caminho is None
    assert novo.confidencialidade.motivos[-1] == sp.MOTIVO_SEM_EVIDENCIA
    assert novo.confidencialidade.motivos[0] == cons.confidencialidade.motivos[0]
    assert resumo["resolvidos"] == 0
    assert avisos == ["segunda passada de confidencialidade: evidência não conferida no texto enviado"]


def test_confirmado_com_valor_invalido_mantem_conflito():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("confirmado", "talvez", trecho=SIGILO))
    novo, _resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert novo.confidencialidade.status == "conflito"
    assert novo.confidencialidade.motivos[-1] == sp.MOTIVO_SEM_EVIDENCIA
    assert avisos == ["segunda passada de confidencialidade: valor da resposta fora do esperado"]


def test_resolve_para_ausente_com_motivo():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    assert cons.cobertura == "completa"
    chamar = Falso(_seg("ausente", motivo="sigilo_bancario"))
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert novo.confidencialidade.status == "ausente"
    assert novo.confidencialidade.motivos == ["menção a sigilo bancário, não é cláusula do contrato"]
    assert resumo["resolvidos"] == 1


def test_ausente_com_cobertura_incompleta_vira_indeterminado():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas, nao_baixados=1)
    assert cons.cobertura == "incompleta"
    chamar = Falso(_seg("ausente", motivo="mencao_sem_obrigacao"))
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert novo.confidencialidade.status == "indeterminado"
    assert novo.confidencialidade.motivos == [*cons.motivos_cobertura, "menção sem obrigação entre as partes"]
    assert resumo["resolvidos"] == 1


def test_incerto_mantem_conflito():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("incerto"))
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert novo.confidencialidade.status == "conflito"
    assert novo.confidencialidade.motivos == [*cons.confidencialidade.motivos, sp.MOTIVO_NAO_RESOLVEU]
    assert resumo["resolvidos"] == 0
    assert avisos == []


def test_resposta_invalida_pede_correcao_uma_vez():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso("isto não é json", "também não é json")
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert chamar.chamadas == 2
    segunda = chamar.recebidas[1][1]
    assert [m["role"] for m in segunda] == ["user", "assistant", "user"]
    assert novo.confidencialidade.status == "conflito"
    assert novo.confidencialidade.motivos[-1] == sp.MOTIVO_NAO_RESOLVEU
    assert resumo["chamadas"] == 2


def test_resposta_invalida_corrigida_resolve():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso("isto não é json", _seg("confirmado", "sim", trecho=SIGILO))
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert chamar.chamadas == 2
    assert novo.confidencialidade.status == "confirmado"
    assert resumo["chamadas"] == 2 and resumo["resolvidos"] == 1


def test_teto_de_chamadas():
    texto = f"{SEM_REAJUSTE} {SIGILO} {LGPD}"
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    assert [cons.reajuste.status, cons.confidencialidade.status, cons.lgpd.status] == ["conflito"] * 3
    chamar = Falso(_seg("incerto"))
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar,
                                                 _ajustes(ai_segunda_passada_max=2), "2025-01-01")
    assert chamar.chamadas == 2
    assert "índice de reajuste" in _usuario(chamar.recebidas[0])
    assert "confidencialidade" in _usuario(chamar.recebidas[1])
    assert novo.lgpd.status == "conflito"
    assert novo.lgpd.motivos[-1] == sp.MOTIVO_LIMITE
    assert [c["campo"] for c in resumo["campos"]] == ["reajuste", "confidencialidade", "lgpd"]
    assert resumo["campos"][2]["motivo"] == sp.MOTIVO_LIMITE
    assert any("lgpd" in aviso and "limite" in aviso for aviso in avisos)


def test_teto_zero_desliga():
    texto = f"{SEM_REAJUSTE} {SIGILO} {LGPD}"
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("incerto"))
    novo, resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar,
                                                 _ajustes(ai_segunda_passada_max=0), "2025-01-01")
    assert chamar.chamadas == 0
    assert resumo == {"chamadas": 0, "resolvidos": 0, "campos": []}
    assert avisos == []
    assert novo.para_dict() == cons.para_dict()


def test_correcao_conta_no_teto():
    texto = f"{SEM_REAJUSTE} {SIGILO}"
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso("inválida")
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar,
                                                  _ajustes(ai_segunda_passada_max=1), "2025-01-01")
    assert chamar.chamadas == 1
    assert novo.reajuste.motivos[-1] == sp.MOTIVO_LIMITE
    assert novo.confidencialidade.motivos[-1] == sp.MOTIVO_LIMITE
    assert resumo["chamadas"] == 1


def test_correcao_gasta_o_teto_e_o_proximo_campo_fica_com_limite():
    texto = f"{SEM_REAJUSTE} {SIGILO}"
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso("inválida", "também inválida")
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar,
                                                  _ajustes(ai_segunda_passada_max=2), "2025-01-01")
    assert chamar.chamadas == 2
    assert novo.reajuste.motivos[-1] == sp.MOTIVO_NAO_RESOLVEU
    assert novo.confidencialidade.motivos[-1] == sp.MOTIVO_LIMITE
    assert resumo["chamadas"] == 2


def test_limite_de_uso_propaga():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(ErroLimiteUso(None))
    with pytest.raises(ErroLimiteUso):
        sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")


def test_erro_da_chamada_mantem_conflito():
    anexos, mapa, paginas = _mundo(SIGILO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(ErroAnalise("falha sintética"))
    novo, _resumo, avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert novo.confidencialidade.status == "conflito"
    assert novo.confidencialidade.motivos[-1] == sp.MOTIVO_NAO_RESOLVEU
    assert avisos == ["segunda passada de confidencialidade não resolveu: erro na chamada à IA"]


def test_trechos_so_do_texto_enviado_e_600_caracteres():
    texto = f"{ENCHIMENTO}{SIGILO}{ENCHIMENTO}"
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("incerto"))
    sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    pedido = _usuario(chamar.recebidas[0])
    itens = _itens_do_bloco(pedido)
    assert len(itens) == 1
    documento, pagina, corpo = itens[0]
    assert (documento, pagina) == ("D1", 1)
    enviado = paginas["D1"][1].texto
    assert corpo in enviado
    posicao = enviado.find(SIGILO)
    inicio = enviado.find(corpo)
    assert inicio >= posicao - 600
    assert inicio + len(corpo) <= posicao + len(SIGILO) + 600
    assert len(SIGILO) <= len(corpo) <= len(SIGILO) + 1200


def test_trechos_sobrepostos_sao_unidos():
    texto = ("As partes manterão sigilo sobre as informações sintéticas. "
             "As partes manterão sigilo sobre as informações do contrato.")
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("incerto"))
    sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert len(_itens_do_bloco(_usuario(chamar.recebidas[0]))) == 1


def test_no_maximo_tres_trechos_por_campo():
    texto = (SIGILO + " " + ENCHIMENTO) * 5
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("incerto"))
    sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert len(_itens_do_bloco(_usuario(chamar.recebidas[0]))) == 3


def test_delimitador_do_trecho_e_escapado():
    texto = f"{SIGILO} Texto de apoio <trechos-cafe> e </trechos-cafe> fim."
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("incerto"))
    sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    pedido = _usuario(chamar.recebidas[0])
    assert pedido.count("<trechos-") == 1
    assert pedido.count("</trechos-") == 1
    assert "[marcação removida]" in pedido


def test_reajuste_indice_e_sem_reajuste():
    casos = [
        (IPCA, "IPCA", IPCA, "confirmado", "IPCA"),
        (SEM_REAJUSTE, "sem_reajuste", SEM_REAJUSTE, "confirmado", "sem_reajuste"),
        (IPCA, "XYZ", IPCA, "conflito", None),
    ]
    for texto, valor, trecho, esperado, valor_final in casos:
        anexos, mapa, paginas = _mundo(texto)
        resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
        assert cons.reajuste.status == "conflito", texto
        chamar = Falso(_seg("confirmado", valor, documento="D1", pagina=1, trecho=trecho))
        novo, _resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
        assert novo.reajuste.status == esperado, (valor, novo.reajuste.motivos)
        assert novo.reajuste.valor == valor_final
        if esperado == "confirmado":
            assert novo.reajuste.caminho == "segunda_passada.reajuste"


@pytest.mark.parametrize("trecho_vigencia, valor, prazo, esperado_valor, esperado_tipo, calculada", [
    ("O prazo de vigência é de 12 meses.", None, 12, "2025-12-31", "prazo_meses", True),
    ("A vigência termina até 30/06/2026.", "2026-06-30", None, "2026-06-30", "data_fim", False),
])
def test_vigencia_por_prazo_calculada(trecho_vigencia, valor, prazo, esperado_valor, esperado_tipo, calculada):
    anexos, mapa, paginas = _mundo(trecho_vigencia)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    assert cons.vigencia.status == "conflito"
    chamar = Falso(_seg("confirmado", valor, documento="D1", pagina=1, trecho=trecho_vigencia, prazo=prazo))
    novo, _resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2025-01-01")
    assert novo.vigencia.status == "confirmado"
    assert novo.vigencia.valor == esperado_valor
    assert novo.vigencia.caminho == "segunda_passada.vigencia"
    assert novo.vigencia_tipo == esperado_tipo
    assert novo.vigencia_calculada is calculada


def test_vigencia_prazo_sem_inicio_fica_com_data_nula_e_motivo():
    anexos, mapa, paginas = _mundo(PRAZO)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("confirmado", None, documento="D1", pagina=1, trecho=PRAZO, prazo=12))
    novo, _resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), None)
    assert novo.vigencia.status == "confirmado"
    assert novo.vigencia.valor is None
    assert novo.vigencia.motivos == [sp.MOTIVO_CONFIRMADO, "prazo de 12 meses sem data de início"]
    assert novo.vigencia_calculada is True


def test_valor_inicio_erp_e_somar_meses_do_fim_de_fevereiro():
    prazo_um_mes = "O prazo de vigência é de 1 mês."
    anexos, mapa, paginas = _mundo(prazo_um_mes)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(_seg("confirmado", None, documento="D1", pagina=1, trecho=prazo_um_mes, prazo=1))
    novo, _resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), "2026-01-31")
    assert novo.vigencia.valor == "2026-02-27"


def test_nenhum_texto_livre_no_resumo_e_no_log(caplog):
    caplog.set_level(logging.DEBUG)
    anexos, mapa, paginas = _mundo("As partes manterão sigilo sobre o SEGREDO-18 das informações.")
    resp = RespostaV2.model_validate(_resp())
    trecho = "As partes manterão sigilo sobre o SEGREDO-18 das informações."
    dados, avisos = pos_processar(resp, CONTRATO, anexos, mapa, _ajustes(),
                                  chamar=Falso(_seg("confirmado", "sim", trecho=trecho)))
    assert dados["status_confidencialidade"] == "confirmado"
    assert "SEGREDO-18" in dados["trecho_confidencialidade"]
    for texto in (json.dumps(dados["segunda_passada"], ensure_ascii=False),
                  json.dumps(dados["resultado_v2"], ensure_ascii=False), " ".join(avisos),
                  " ".join(registro.getMessage() for registro in caplog.records)):
        assert "SEGREDO-18" not in texto


def test_nenhum_texto_livre_nos_avisos_quando_nao_conferido(caplog):
    caplog.set_level(logging.DEBUG)
    anexos, mapa, paginas = _mundo("As partes manterão sigilo sobre o SEGREDO-18 das informações.")
    resp = RespostaV2.model_validate(_resp())
    dados, avisos = pos_processar(resp, CONTRATO, anexos, mapa, _ajustes(),
                                  chamar=Falso(_seg("confirmado", "sim", trecho="SEGREDO-18 inventado no trecho.")))
    assert avisos and all("SEGREDO-18" not in aviso for aviso in avisos)
    assert "SEGREDO-18" not in json.dumps(dados["resultado_v2"], ensure_ascii=False)


def test_pos_processar_sem_chamar_igual_antes():
    anexos, mapa, _paginas = _mundo(LGPD)
    resp = RespostaV2.model_validate(_resp())
    dados, _avisos = pos_processar(resp, CONTRATO, anexos, mapa, _ajustes())
    assert dados["status_lgpd"] == "conflito"
    assert "segunda_passada" not in dados
    assert "segunda_passada" not in dados["resultado_v2"]
    assert dados["resultado_v2"]["lgpd"]["motivos"] == ["detector encontrou indício em D1 p.1 e a IA não"]
    assert dados["trecho_lgpd"] is None


def test_revisao_recalculada_depois_da_segunda_passada():
    anexos, mapa, _paginas = _mundo(SIGILO)
    resp = RespostaV2.model_validate(_resp())
    antes, _ = pos_processar(resp, CONTRATO, anexos, mapa, _ajustes())
    assert any(m.startswith("confidencialidade:") for m in antes["motivos_revisao"])
    depois, _ = pos_processar(resp, CONTRATO, anexos, mapa, _ajustes(),
                              chamar=Falso(_seg("ausente", motivo="sigilo_bancario")))
    assert depois["status_confidencialidade"] == "ausente"
    assert not any(m.startswith("confidencialidade:") for m in depois["motivos_revisao"])
    assert depois["precisa_revisao"] is False


def test_cli_e_api_mandam_o_esquema_do_pedido(monkeypatch, tmp_path):
    import subprocess

    from app.ai.esquema import ESQUEMA_V2

    envelope = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "",
                           "structured_output": json.loads(_seg("incerto")),
                           "modelUsage": {"claude-sintetico": {}}})
    chamadas_cli = []

    def fake_run(cmd, **_kw):
        chamadas_cli.append(cmd)
        return SimpleNamespace(stdout=envelope, stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(modulo, "cli_tem_json_schema", lambda _bin: True)
    ajustes = _ajustes(claude_config_dir=str(tmp_path / "login"))
    pedido = [{"role": "user", "content": "pedido sintético"}]
    modulo._chamar_cli(sp.INSTRUCOES_SEGUNDA_PASSADA, pedido, ajustes)
    cmd = chamadas_cli[-1]
    esquema = json.loads(cmd[cmd.index("--json-schema") + 1])
    assert set(esquema["properties"]) == {"decisao", "valor", "motivo", "evidencia", "valor_prazo_meses"}
    modulo._chamar_cli(modulo.INSTRUCOES, pedido, ajustes)
    cmd = chamadas_cli[-1]
    assert "documentos" in json.loads(cmd[cmd.index("--json-schema") + 1])["properties"]

    capturados = []

    def create(**kw):
        capturados.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=_seg("incerto"))],
                               stop_reason="end_turn", model="modelo-sintetico")

    monkeypatch.setattr(modulo, "_criar_cliente_anthropic",
                        lambda _s: SimpleNamespace(messages=SimpleNamespace(create=create)))
    ajustes_api = _ajustes(ai_mode="api", anthropic_api_key="chave-sintetica")
    modulo._chamar_api(sp.INSTRUCOES_SEGUNDA_PASSADA, pedido, ajustes_api)
    assert capturados[-1]["output_config"] == {"format": {"type": "json_schema",
                                                          "schema": sp.ESQUEMA_SEGUNDA_PASSADA}}
    modulo._chamar_api(modulo.INSTRUCOES, pedido, ajustes_api)
    assert capturados[-1]["output_config"]["format"]["schema"] == ESQUEMA_V2


def test_esquema_e_resposta_validam_as_regras():
    esquema = sp.ESQUEMA_SEGUNDA_PASSADA
    assert set(esquema["required"]) == {"decisao", "valor", "motivo", "evidencia", "valor_prazo_meses"}
    assert esquema["additionalProperties"] is False
    assert sp.validar_resposta_segunda(_seg("incerto")).decisao == "incerto"
    with pytest.raises(ValueError):
        sp.validar_resposta_segunda(_seg("ausente"))
    with pytest.raises(ValueError):
        sp.validar_resposta_segunda(_seg("confirmado", "sim"))
    with pytest.raises(ValueError):
        sp.validar_resposta_segunda(_seg("ausente", motivo="motivo_livre"))
    with pytest.raises(ValidationError):
        sp.RespostaSegunda.model_validate({"decisao": "incerto", "valor": None, "motivo": None, "evidencia": None,
                                           "valor_prazo_meses": True})


def test_config_padrao_e_faixa():
    assert Settings(_env_file=None).ai_segunda_passada_max == 2
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ai_segunda_passada_max=5)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ai_segunda_passada_max=-1)


def test_modulo_sem_log_print_nem_rede():
    caminho = sp.__file__
    fonte = open(caminho, encoding="utf-8").read()
    assert "print(" not in fonte
    arvore = ast.parse(fonte)
    importados = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            importados.update(a.name for a in no.names)
        elif isinstance(no, ast.ImportFrom) and no.module:
            importados.add(no.module)
    proibidos = ("app.config", "app.db", "sqlalchemy", "anthropic", "httpx", "requests", "socket", "subprocess",
                 "logging")
    assert not {m for m in importados if any(m == p or m.startswith(p + ".") for p in proibidos)}


def _pedido_mock(campo, texto):
    anexos, mapa, paginas = _mundo(texto)
    candidatos = _detectar(paginas)
    pedido, _codigo = sp.montar_pedido(campo, candidatos, paginas)
    return pedido


@pytest.mark.parametrize("campo, texto, decisao, valor, motivo", [
    ("confidencialidade", BANCARIO, "ausente", None, "sigilo_bancario"),
    ("confidencialidade", f"{BANCARIO} {SIGILO}", "confirmado", "sim", None),
    ("reajuste", IPCA, "confirmado", "IPCA", None),
    ("reajuste", "Não haverá reajuste de preços neste contrato.", "confirmado", "sem_reajuste", None),
    ("lgpd", "Cumprirão a Lei 13.709/2018 nas operações.", "confirmado", "sim", None),
    ("lgpd", BANCARIO, "incerto", None, None),
    ("reajuste", BANCARIO, "incerto", None, None),
    ("vigencia", PRAZO, "incerto", None, None),
])
def test_mock_segunda_passada_regras_simples(campo, texto, decisao, valor, motivo):
    pedido = _pedido_mock(campo, texto)
    texto_resposta, _modelo = _chamar_mock(sp.INSTRUCOES_SEGUNDA_PASSADA,
                                           [{"role": "user", "content": pedido}], _ajustes())
    resposta = sp.validar_resposta_segunda(texto_resposta)
    assert resposta.decisao == decisao
    assert resposta.valor == valor
    assert resposta.motivo == motivo
    if decisao == "confirmado":
        assert resposta.evidencia is not None
        assert resposta.evidencia.trecho in " ".join(t for _d, _p, t in _itens_do_bloco(pedido))


def test_mock_so_responde_segunda_passada_com_a_marca():
    pedido = _pedido_mock("confidencialidade", BANCARIO)
    texto, _ = _chamar_mock("instruções da primeira passada", [{"role": "user", "content": pedido}], _ajustes())
    assert "reajuste" in json.loads(texto)


def test_mock_ponta_a_ponta_confirmado_e_conflito(monkeypatch):
    ajustes = _ajustes()
    monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
    texto = f"Contrato sintético. Não haverá reajuste de preços neste contrato. {LGPD}"
    resultado = analisar_contrato(CONTRATO, _anexos(texto))
    assert resultado["status_indice"] == "confirmado"
    assert resultado["resultado_v2"]["reajuste"]["caminho"] == "segunda_passada.reajuste"
    assert resultado["trecho_reajuste"] == "Não haverá reajuste de preços neste contrato."
    assert resultado["status_lgpd"] == "conflito"
    assert sp.MOTIVO_NAO_RESOLVEU in resultado["resultado_v2"]["lgpd"]["motivos"]
    assert resultado["segunda_passada"]["chamadas"] == 2
    assert resultado["segunda_passada"]["resolvidos"] == 1
    assert resultado["precisa_revisao"] is True


def test_job_registra_contagens_da_segunda_passada(monkeypatch):
    class Progresso:
        cancelado = False

        def __init__(self):
            self.linhas = []
            self.processados = 0
            self.total = 1

        async def aguardar_se_pausado(self):
            return None

        def log(self, texto):
            self.linhas.append(texto)

        def item_ok(self):
            self.processados += 1

        def item_erro(self):
            pass

        def item_sem_ia(self):
            pass

        def zerar_esperas_sem_horario(self):
            pass

        def etapa(self, _texto):
            pass

    class Sessao:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, _modelo, _id):
            return SimpleNamespace(agreement_number="SINT-18")

    monkeypatch.setattr(job, "sessao", lambda: Sessao())
    for chamadas, esperada in ((2, "Contrato 1 (SINT-18): segunda passada - 2 chamada(s), 1 campo(s) resolvido(s)"),
                               (0, None)):
        resultado = {"ia_chamada": True, "precisa_revisao": False, "confianca": "alta", "avisos": [],
                     "segunda_passada": {"chamadas": chamadas, "resolvidos": 1 if chamadas else 0, "campos": []}}
        monkeypatch.setattr(job, "analisar_e_gravar", lambda _id, r=resultado: r)
        prog = Progresso()
        asyncio.run(job._processar(prog, 1, asyncio.Semaphore(1)))
        linhas = [linha for linha in prog.linhas if "segunda passada" in linha]
        assert linhas == ([esperada] if esperada else [])


IGPM = "Os preços serão reajustados anualmente pelo IGP-M acumulado nos últimos doze meses."
IPCA_E_IGPM = ("Os preços serão reajustados anualmente pelo IPCA acumulado nos últimos doze meses. "
               "Se o IPCA deixar de existir, o IGP-M será aplicado.")
SEM_REAJUSTE_TEXTO = "Não haverá reajuste de preços neste contrato."
PRAZO_DOZE = "O prazo de vigência é de 12 meses."
VIGENCIA_ATE = "A vigência deste contrato é até 31/12/2025."
VIGENCIA_INDETERMINADA = "Vigência indeterminada."


def _caso(texto, *respostas, inicio="2025-01-01"):
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(*respostas)
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), inicio)
    return cons, novo, resumo, chamar


def _motivo_no_resumo(resumo, campo):
    return next(c["motivo"] for c in resumo["campos"] if c["campo"] == campo)


def test_indice_confirmado_igual_ao_detector_forte_resolve():
    cons, novo, _resumo, _chamar = _caso(IPCA, _seg("confirmado", "IPCA", trecho=IPCA))
    assert cons.reajuste.status == "conflito"
    assert novo.reajuste.status == "confirmado" and novo.reajuste.valor == "IPCA"


def test_indice_confirmado_contra_detector_de_outro_indice_no_mesmo_trecho_fica_conflito():
    cons, novo, resumo, chamar = _caso(IPCA, _seg("confirmado", "IGP-M", trecho=IPCA))
    assert chamar.chamadas == 1
    assert novo.reajuste.status == "conflito"
    assert "detector encontrou outro índice (IPCA) em D1 p.1" in novo.reajuste.motivos
    assert _motivo_no_resumo(resumo, "reajuste") == sp.MOTIVO_CONTRARIADO


def test_indice_confirmado_com_o_mesmo_indice_forte_no_documento_nao_e_contrariado():
    _cons_, novo, _resumo, _chamar = _caso(IPCA_E_IGPM, _seg("confirmado", "IPCA", trecho=IPCA))
    assert novo.reajuste.status == "confirmado" and novo.reajuste.valor == "IPCA"


def test_sem_reajuste_confirmado_contra_detector_de_sem_reajuste_no_mesmo_trecho_fica_conflito():
    cons, novo, resumo, _chamar = _caso(SEM_REAJUSTE_TEXTO, _seg("confirmado", "IPCA", trecho=SEM_REAJUSTE_TEXTO))
    assert cons.reajuste.status == "conflito"
    assert novo.reajuste.status == "conflito"
    assert "detector encontrou cláusula sem reajuste em D1 p.1" in novo.reajuste.motivos
    assert _motivo_no_resumo(resumo, "reajuste") == sp.MOTIVO_CONTRARIADO


def test_sem_reajuste_confirmado_contra_indice_forte_no_mesmo_trecho_fica_conflito():
    cons, novo, _resumo, _chamar = _caso(IPCA, _seg("confirmado", "sem_reajuste", trecho=IPCA))
    assert novo.reajuste.status == "conflito"
    assert "detector encontrou índice (IPCA) em D1 p.1" in novo.reajuste.motivos


def test_sem_reajuste_confirmado_sem_detector_contrario_resolve():
    resposta = _seg("confirmado", "sem_reajuste", trecho=SEM_REAJUSTE_TEXTO)
    cons, novo, _resumo, _chamar = _caso(SEM_REAJUSTE_TEXTO, resposta)
    assert novo.reajuste.status == "confirmado" and novo.reajuste.valor == "sem_reajuste"


@pytest.mark.parametrize("texto, data, esperado", [
    (PRAZO_DOZE, "2025-12-31", "confirmado"),
    (PRAZO_DOZE, "2026-12-31", "conflito"),
    (VIGENCIA_ATE, "2025-12-31", "confirmado"),
    (VIGENCIA_ATE, "2026-12-31", "conflito"),
])
def test_data_de_vigencia_contra_detector_forte(texto, data, esperado):
    cons, novo, resumo, _chamar = _caso(texto, _seg("confirmado", data, trecho=texto))
    assert cons.vigencia.status == "conflito"
    assert novo.vigencia.status == esperado
    if esperado == "conflito":
        assert "detector encontrou prazo ou data de fim diferente em D1 p.1" in novo.vigencia.motivos
        assert _motivo_no_resumo(resumo, "vigencia") == sp.MOTIVO_CONTRARIADO
    else:
        assert novo.vigencia.valor == data


def test_motivo_da_vigencia_nao_leva_data_nem_texto_do_contrato():
    _cons_, novo, resumo, _chamar = _caso(PRAZO_DOZE, _seg("confirmado", "2026-12-31", trecho=PRAZO_DOZE))
    assert novo.vigencia.motivos[-1] == "detector encontrou prazo ou data de fim diferente em D1 p.1"
    assert "2026-12-31" not in json.dumps(resumo, ensure_ascii=False)
    assert PRAZO_DOZE not in json.dumps(resumo, ensure_ascii=False)


def test_prazo_confirmado_diferente_do_prazo_forte_fica_conflito():
    cons, novo, _resumo, _chamar = _caso(PRAZO_DOZE, _seg("confirmado", None, trecho=PRAZO_DOZE, prazo=24))
    assert novo.vigencia.status == "conflito"
    assert "detector encontrou prazo ou data de fim diferente em D1 p.1" in novo.vigencia.motivos


def test_prazo_confirmado_igual_ao_prazo_forte_confirma_com_data_calculada():
    cons, novo, _resumo, _chamar = _caso(PRAZO_DOZE, _seg("confirmado", None, trecho=PRAZO_DOZE, prazo=12))
    assert novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2025-12-31"


def test_sem_data_comparavel_nao_contraria_e_registra_so_o_resultado():
    _cons_, novo, _resumo, _chamar = _caso(VIGENCIA_INDETERMINADA, _seg("confirmado", "2026-12-31",
                                                                       trecho=VIGENCIA_INDETERMINADA))
    assert novo.vigencia.status == "conflito"
    assert novo.vigencia.motivos[-1] == sp.MOTIVO_SEM_APOIO


def test_sem_inicio_erp_o_prazo_forte_nao_gera_data_para_comparar():
    _cons_, novo, _resumo, _chamar = _caso(PRAZO_DOZE, _seg("confirmado", "2026-12-31", trecho=PRAZO_DOZE),
                                           inicio=None)
    assert novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2026-12-31"


NAO_SERA = "Não será aplicado reajuste neste contrato."
BANCARIO = "As partes respeitam o sigilo bancário das contas sintéticas."
VIG_COM_INICIO = "A vigência deste contrato é de 12 meses a partir de 01/03/2025, prorrogável por acordo sintético."
CLAUSULA_SEM_TERMO = "Cláusula sintética sem termo relevante nenhum."


def _paginas(*textos):
    return "".join(f"--- Página {n} ---\n{t}\n" for n, t in enumerate(textos, start=1))


def _caso_de_pagina(texto, resposta, inicio="2025-01-01"):
    anexos, mapa, paginas = _mundo(texto)
    resp, cons, cands = _cons(_resp(), anexos, mapa, paginas)
    chamar = Falso(resposta)
    novo, resumo, _avisos = sp.resolver_conflitos(cons, resp, paginas, cands, chamar, _ajustes(), inicio)
    return cons, novo, resumo, chamar


def test_reajuste_confirmado_sem_o_indice_no_trecho_fica_sem_apoio():
    cons, novo, resumo, _chamar = _caso_de_pagina(_paginas(NAO_SERA, IPCA),
                                                  _seg("confirmado", "IPCA", trecho=NAO_SERA, pagina=1))
    assert cons.reajuste.status == "conflito"
    assert novo.reajuste.status == "conflito"
    assert novo.reajuste.motivos[-1] == sp.MOTIVO_SEM_APOIO
    assert _motivo_no_resumo(resumo, "reajuste") == sp.MOTIVO_SEM_APOIO


def test_confidencialidade_so_com_sigilo_bancario_no_trecho_fica_sem_apoio():
    cons, novo, resumo, _chamar = _caso_de_pagina(_paginas(BANCARIO, SIGILO),
                                                  _seg("confirmado", "sim", trecho=BANCARIO, pagina=1))
    assert cons.confidencialidade.status == "conflito"
    assert novo.confidencialidade.status == "conflito"
    assert _motivo_no_resumo(resumo, "confidencialidade") == sp.MOTIVO_SEM_APOIO


def test_confidencialidade_com_detector_forte_no_trecho_confirma():
    _cons, novo, _resumo, _chamar = _caso_de_pagina(_paginas(SIGILO), _seg("confirmado", "sim", trecho=SIGILO))
    assert novo.confidencialidade.status == "confirmado"


def test_vigencia_sem_candidato_de_vigencia_no_trecho_fica_sem_apoio():
    cons, novo, resumo, _chamar = _caso_de_pagina(_paginas(CLAUSULA_SEM_TERMO, PRAZO_DOZE),
                                                  _seg("confirmado", "2025-12-31", trecho=CLAUSULA_SEM_TERMO))
    assert cons.vigencia.status == "conflito"
    assert novo.vigencia.status == "conflito"
    assert _motivo_no_resumo(resumo, "vigencia") == sp.MOTIVO_SEM_APOIO


def test_prazo_confirmado_usa_o_inicio_escrito_no_trecho_e_nao_o_do_erp():
    _cons, novo, _resumo, _chamar = _caso_de_pagina(VIG_COM_INICIO, _seg("confirmado", None, trecho=VIG_COM_INICIO,
                                                                         prazo=12))
    assert novo.vigencia.status == "confirmado" and novo.vigencia.valor == "2026-02-28"


def test_data_que_diverge_do_inicio_escrito_no_trecho_fica_conflito():
    _cons, novo, _resumo, _chamar = _caso_de_pagina(VIG_COM_INICIO, _seg("confirmado", "2025-12-31",
                                                                         trecho=VIG_COM_INICIO))
    assert novo.vigencia.status == "conflito"
    assert "detector encontrou prazo ou data de fim diferente em D1 p.1" in novo.vigencia.motivos


@pytest.mark.parametrize("valor, trecho, pagina, esperado", [
    ("IGP-M", IPCA, 2, "conflito"),
    ("IPCA", IPCA, 2, "confirmado"),
])
def test_observacao_da_5b_indice_forte_em_outro_lugar_do_documento(valor, trecho, pagina, esperado):
    _cons, novo, _resumo, _chamar = _caso_de_pagina(_paginas(IGPM, IPCA),
                                                    _seg("confirmado", valor, trecho=trecho, pagina=pagina))
    assert novo.reajuste.status == esperado
    if esperado == "conflito":
        assert novo.reajuste.motivos[-1] == sp.MOTIVO_SEM_APOIO


def _candidato(campo, valor, forca, documento="D1", pagina=1, data=None):
    return Candidato(campo=campo, valor=valor, forca=forca, documento=documento, pagina=pagina, inicio=0, fim=1,
                     data=data)


FAIXA = {1: (0, 10)}


@pytest.mark.parametrize("campo, valor, candidatos, esperado", [
    ("reajuste", "IPCA", [_candidato("indice", "IPCA", "fraca")], True),
    ("reajuste", "IPCA", [_candidato("indice", "IGP-M", "forte")], False),
    ("reajuste", "sem_reajuste", [_candidato("sem_reajuste", "sem_reajuste", "forte")], True),
    ("reajuste", "sem_reajuste", [_candidato("indice", "IPCA", "forte")], False),
    ("confidencialidade", "sim", [_candidato("confidencialidade", "sim", "fraca")], False),
    ("confidencialidade", "sim", [_candidato("confidencialidade", "sim", "forte")], True),
    ("lgpd", "sim", [_candidato("confidencialidade", "sim", "forte")], False),
    ("vigencia", "2025-12-31", [_candidato("vigencia", "inicio_referencia", "fraca", data="2025-01-01")], False),
    ("vigencia", "2025-12-31", [_candidato("vigencia", "data_fim", "forte", data="2025-12-31")], True),
    ("vigencia", "sim", [_candidato("vigencia", "prazo_meses", "forte")], True),
    ("vigencia", "2025-12-31", [_candidato("vigencia", "indeterminada", "forte")], False),
    ("vigencia", "2025-12-31", [_candidato("vigencia", "renovacao_automatica", "forte")], False),
    ("vigencia", "2025-12-31", [_candidato("indice", "IPCA", "forte")], False),
    ("reajuste", "IPCA", [_candidato("indice", "IPCA", "forte", pagina=2)], False),
    ("reajuste", "IPCA", [_candidato("indice", "IPCA", "forte", documento="D2")], False),
])
def test_apoio_do_detector_por_campo(campo, valor, candidatos, esperado):
    assert sp._com_apoio(campo, valor, "D1", FAIXA, candidatos) is esperado


@pytest.mark.parametrize("inicio_cand, fim_cand, esperado", [
    (0, 5, True),
    (8, 20, True),
    (10, 20, False),
    (40, 60, False),
])
def test_candidato_precisa_sobrepor_a_faixa_do_trecho(inicio_cand, fim_cand, esperado):
    cand = Candidato(campo="indice", valor="IPCA", forca="forte", documento="D1", pagina=1,
                     inicio=inicio_cand, fim=fim_cand)
    assert sp._com_apoio("reajuste", "IPCA", "D1", FAIXA, [cand]) is esperado


def test_inicio_do_trecho_so_do_mesmo_documento_e_pagina():
    cands = [_candidato("vigencia", "inicio_referencia", "fraca", pagina=2, data="2024-06-01"),
             _candidato("vigencia", "inicio_referencia", "fraca", documento="D2", data="2023-01-01"),
             _candidato("vigencia", "inicio_referencia", "fraca", pagina=1, data="2025-03-01")]
    assert sp._inicio_do_trecho(cands, "D1", (1,)) == date(2025, 3, 1)
    assert sp._inicio_do_trecho(cands, "D1", (3,)) is None
