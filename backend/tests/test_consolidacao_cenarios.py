import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.ai import analisar as modulo
from app.ai.consolidacao import DocInfo, INDICES_CAMPO_ANTIGO, colunas_antigas, consolidar, somar_meses
from app.ai.detectores import Candidato, detectar
from app.ai.esquema import RespostaV2
from app.config import Settings
from app.db import sessao
from app.jobs import analise as job
from app.models import Analise, Anexo, Contrato

BACKEND = Path(__file__).resolve().parent.parent
TRECHO = "Trecho sintético sobre o reajuste acordado entre as partes."
MARCA = "TRECHO-SENTINELA-X17-XYZ"
TEXTO_SEM_REAJUSTE = "Cláusula sintética sobre o objeto do contrato, sem assunto de preço."


def _resp(documentos=(), reajuste=(), sem_reajuste=None, confidencialidade=(), lgpd=(), vigencia=()):
    return RespostaV2.model_validate({
        "documentos": [dict(d) for d in documentos],
        "reajuste": {"achados": [dict(a) for a in reajuste], "sem_reajuste": sem_reajuste},
        "confidencialidade": {"achados": [dict(a) for a in confidencialidade]},
        "lgpd": {"achados": [dict(a) for a in lgpd]},
        "vigencia": {"achados": [dict(a) for a in vigencia]},
        "resumo": "Resumo sintético.",
        "confianca": "alta",
        "observacoes": None,
    })


def _doc(id_, tipo, data=None):
    return {"id": id_, "tipo": tipo, "data_documento": data}


def _ach(indice, documento="D1", pagina=2, trecho=TRECHO, papel="principal"):
    return {"indice": indice, "papel": papel, "periodicidade": "anual", "documento": documento, "pagina": pagina,
            "trecho": trecho}


def _cit(documento="D1", pagina=2, trecho=TRECHO):
    return {"documento": documento, "pagina": pagina, "trecho": trecho}


def _vig(tipo, documento="D1", pagina=3, data_fim=None, prazo_meses=None, inicio_referencia=None, trecho=TRECHO):
    return {"tipo": tipo, "data_fim": data_fim, "prazo_meses": prazo_meses, "inicio_referencia": inicio_referencia,
            "documento": documento, "pagina": pagina, "trecho": trecho}


def _ev(caminho, documento="D1", pagina=2, verificada=True):
    return {
        "caminho": caminho, "documento": documento, "pagina": pagina, "verificada": verificada,
        "score": 100.0 if verificada else 40.0,
        "documento_encontrado": documento if verificada else None,
        "paginas_encontradas": [pagina] if verificada else [],
        "pagina_corrigida": False, "documento_corrigido": False,
        "inicio": 0 if verificada else None, "fim": 10 if verificada else None,
        "motivo": "exato" if verificada else "nao_encontrado",
    }


def _info(rotulo, categoria=None, versao=None, data=None, texto="ok", situacao="enviado", atual=False, baixa=0):
    return DocInfo(rotulo=rotulo, attached_document_id=int(rotulo[1:]) * 100, categoria=categoria,
                   versao_contrato=versao, data_anexo=data, texto_status=texto, situacao=situacao,
                   principal_atual=atual, paginas_baixa_confianca=baixa)


def _principal(rotulo="D1", versao=1, data=None, **kw):
    return _info(rotulo, categoria="principal", versao=versao, data=data, atual=True, **kw)


def _rodar(resp, evidencias=(), docs=None, candidatos=(), inicio_erp=None):
    docs = docs if docs is not None else {"D1": _principal()}
    return consolidar(resp, list(evidencias), docs, list(candidatos), inicio_erp)


def _cand(campo, valor, forca, documento="D1", pagina=2, inicio=0):
    return Candidato(campo=campo, valor=valor, forca=forca, documento=documento, pagina=pagina, inicio=inicio,
                     fim=inicio + 10)


CASOS_NAO_VERIFICADOS = {
    "reajuste": (lambda: _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA")]),
                 ["reajuste.achados[0]"]),
    "sem_reajuste": (lambda: _resp(documentos=[_doc("D1", "contrato")], sem_reajuste=_cit()),
                     ["reajuste.sem_reajuste"]),
    "confidencialidade": (lambda: _resp(documentos=[_doc("D1", "contrato")], confidencialidade=[_cit()]),
                          ["confidencialidade.achados[0]"]),
    "lgpd": (lambda: _resp(documentos=[_doc("D1", "contrato")], lgpd=[_cit()]), ["lgpd.achados[0]"]),
    "vigencia": (lambda: _resp(documentos=[_doc("D1", "contrato")],
                               vigencia=[_vig("data_fim", data_fim="2026-12-31")]),
                 ["vigencia.achados[0]"]),
}


@pytest.mark.parametrize("campo", list(CASOS_NAO_VERIFICADOS))
def test_evidencia_nao_verificada_nunca_confirma(campo):
    fabrica, caminhos = CASOS_NAO_VERIFICADOS[campo]
    cons = _rodar(fabrica(), [_ev(c, verificada=False) for c in caminhos])
    campo_cons = cons.reajuste if campo == "sem_reajuste" else getattr(cons, campo)
    assert campo_cons.status == "conflito"
    assert campo_cons.valor is None
    assert campo_cons.motivos and "não conferida" in campo_cons.motivos[0]
    assert cons.vigencia_tipo is None and cons.vigencia_calculada is False
    cols = colunas_antigas(cons, fabrica(), None)
    assert cols["indice_reajuste"] == "nao_encontrado"
    assert cols["tem_clausula_confidencialidade"] == "nao_encontrado"
    assert cols["menciona_lgpd"] is False
    assert cols["data_fim_vigencia_pdf"] is None
    assert cons.exige_revisao() is True


def test_evidencia_nao_verificada_da_mesma_data_nao_cria_contradicao():
    docs = {"D1": _principal("D1", versao=1, data="2025-03-01"), "D2": _info("D2", data="2025-03-01")}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo")],
                 reajuste=[_ach("IPCA", "D1", 2), _ach("IGP-M", "D2", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 2, verificada=False)],
                  docs)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"
    assert cons.reajuste.documento == "D1"


def _docs_incompletos():
    d2 = lambda **kw: _info("D2", **kw)  # noqa: E731
    return {
        "principal_parcial": ({"D1": _principal(texto="parcial")}, [_doc("D1", "contrato")]),
        "principal_nao_lido": ({"D1": _principal(situacao="nao_lido", texto="nao_suportado")},
                               [_doc("D1", "contrato")]),
        "aditivo_nao_lido": ({"D1": _principal(), "D2": d2(texto="erro", situacao="nao_lido")},
                             [_doc("D1", "contrato"), _doc("D2", "aditivo")]),
        "aditivo_cortado": ({"D1": _principal(), "D2": d2(situacao="cortado")},
                            [_doc("D1", "contrato"), _doc("D2", "aditivo")]),
        "aditivo_omitido": ({"D1": _principal(), "D2": d2(situacao="omitido")},
                            [_doc("D1", "contrato"), _doc("D2", "aditivo")]),
        "baixa_confianca_ocr": ({"D1": _principal(baixa=3)}, [_doc("D1", "contrato")]),
        "sem_contrato_principal": ({"D1": _info("D1", categoria="suporte")}, [_doc("D1", "proposta")]),
    }


@pytest.mark.parametrize("cenario", list(_docs_incompletos()))
def test_cobertura_incompleta_nunca_vira_ausente(cenario):
    docs, documentos = _docs_incompletos()[cenario]
    cons = _rodar(_resp(documentos=documentos), [], docs)
    assert cons.cobertura == "incompleta"
    assert cons.motivos_cobertura, "cobertura incompleta sem motivo"
    for campo in (cons.reajuste, cons.confidencialidade, cons.lgpd, cons.vigencia):
        assert campo.status == "indeterminado", f"{cenario}: status {campo.status} sem cobertura completa"
    assert cons.exige_revisao() is True
    cols = colunas_antigas(cons, _resp(documentos=documentos), None)
    assert cols["tem_clausula_confidencialidade"] == "nao_encontrado"
    assert cols["menciona_lgpd"] is False


def test_sem_contrato_principal_marca_presente_falso():
    docs, documentos = _docs_incompletos()["sem_contrato_principal"]
    cons = _rodar(_resp(documentos=documentos), [], docs)
    assert cons.contrato_principal_presente is False
    assert "contrato principal não anexado" in cons.motivos_cobertura


def test_tudo_lido_e_sem_achado_vira_ausente_nos_quatro_campos():
    docs = {"D1": _principal(), "D2": _info("D2", texto="ok")}
    cons = _rodar(_resp(documentos=[_doc("D1", "contrato"), _doc("D2", "proposta")]), [], docs)
    assert cons.cobertura == "completa" and cons.motivos_cobertura == []
    assert [c.status for c in cons.campos()] == ["ausente"] * 4
    assert cons.exige_revisao() is False


def test_principal_de_versao_anterior_vence_proposta():
    docs = {"D1": _info("D1", categoria="principal", versao=1, data="2024-01-01"),
            "D2": _principal("D2", versao=2, data="2024-06-01"), "D3": _info("D3", data="2026-01-01")}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "contrato"), _doc("D3", "proposta", "2026-01-01")],
                 reajuste=[_ach("IPCA", "D1", 2), _ach("IGP-M", "D3", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D3", 2)], docs)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"
    assert cons.reajuste.documento == "D1"


def test_mesma_data_efetiva_mista_IA_e_anexo_conflita():
    docs = {"D1": _principal("D1", versao=1, data="2025-03-01"), "D2": _info("D2", data="2024-01-01")}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo", "2025-03-01")],
                 reajuste=[_ach("IPCA", "D1", 2), _ach("IGP-M", "D2", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 2)], docs)
    assert cons.reajuste.status == "conflito"
    assert any("documentos contraditórios (D1, D2)" == m for m in cons.reajuste.motivos)


def test_documentos_com_datas_diferentes_nao_conflitam():
    docs = {"D1": _principal("D1", versao=1, data="2025-03-01"), "D2": _info("D2", data="2025-03-02")}
    resp = _resp(documentos=[_doc("D1", "contrato"), _doc("D2", "aditivo")],
                 reajuste=[_ach("IPCA", "D1", 2), _ach("IGP-M", "D2", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2), _ev("reajuste.achados[1]", "D2", 2)], docs)
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IGP-M"


@pytest.mark.parametrize("texto, ia, achado_detector", [
    ("Os preços serão reajustados anualmente pelo IPCA-E acumulado no período.", "IPCA", "IPCA-E"),
    ("Os preços serão reajustados anualmente pelo IGP-M acumulado no período.", "IPCA", "IGP-M"),
    ("Os preços serão reajustados anualmente pelo IPCA acumulado no período.", "IGP-M", "IPCA"),
    ("Os preços serão reajustados anualmente pelo INPC acumulado no período.", "IPCA", "INPC"),
])
def test_detector_real_contradiz_indice_da_IA_no_mesmo_lugar(texto, ia, achado_detector):
    cands = detectar({"D1": {2: texto}})
    assert any(c.campo == "indice" and c.valor == achado_detector and c.forca == "forte" for c in cands), cands
    resp = _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach(ia, "D1", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2)], candidatos=cands)
    assert cons.reajuste.status == "conflito"
    assert f"detector encontrou outro índice ({achado_detector}) em D1 p.2" in cons.reajuste.motivos


def test_indice_verificado_contra_sem_reajuste_forte_no_mesmo_lugar_conflita():
    cands = detectar({"D1": {2: "Não haverá reajuste de preços durante o primeiro ano de vigência do contrato."}})
    assert any(c.campo == "sem_reajuste" and c.forca == "forte" and c.pagina == 2 for c in cands), cands
    resp = _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA", "D1", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2)], candidatos=cands)
    assert cons.reajuste.status == "conflito"


def test_detector_forte_de_outro_indice_em_outra_pagina_nao_conflita():
    resp = _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA", "D1", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2)], candidatos=[_cand("indice", "IGP-M", "forte", "D1", 5)])
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"


def test_detector_fraco_de_outro_indice_nunca_conflita():
    resp = _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA", "D1", 2)])
    cons = _rodar(resp, [_ev("reajuste.achados[0]", "D1", 2)], candidatos=[_cand("indice", "IGP-M", "fraca", "D1", 2)])
    assert cons.reajuste.status == "confirmado" and cons.reajuste.valor == "IPCA"


def test_sem_reajuste_verificado_contra_indice_forte_conflita():
    resp = _resp(documentos=[_doc("D1", "contrato")], sem_reajuste=_cit("D1", 2))
    cons = _rodar(resp, [_ev("reajuste.sem_reajuste", "D1", 2)],
                  candidatos=[_cand("indice", "IPCA", "forte", "D1", 3)])
    assert cons.reajuste.status == "conflito"


def test_somar_meses_casos_de_borda():
    assert somar_meses(date(2024, 2, 29), 12) == date(2025, 2, 28)
    assert somar_meses(date(2023, 8, 31), 6) == date(2024, 2, 29)
    assert somar_meses(date(2024, 11, 30), 3) == date(2025, 2, 28)
    assert somar_meses(date(2024, 1, 31), 13) == date(2025, 2, 28)
    assert somar_meses(date(2025, 12, 31), 2) == date(2026, 2, 28)
    assert somar_meses(date(2024, 12, 31), 1) == date(2025, 1, 31)
    assert somar_meses(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert somar_meses(date(2024, 3, 31), 1) == date(2024, 4, 30)
    assert somar_meses(date(2023, 1, 31), 0) == date(2023, 1, 31)


def _referencia(d: date, n: int) -> date:
    ano, mes = d.year, d.month
    for _ in range(n):
        ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
    proximo = date(ano + (mes // 12), mes % 12 + 1, 1)
    ultimo = (proximo - timedelta(days=1)).day
    return date(ano, mes, min(d.day, ultimo))


def test_somar_meses_bate_com_algoritmo_independente_em_todas_as_datas_de_teste():
    casos = 0
    for ano in (2023, 2024, 2025, 2026):
        for mes in range(1, 13):
            for dia in (1, 15, 28, 29, 30, 31):
                try:
                    inicio = date(ano, mes, dia)
                except ValueError:
                    continue
                for n in range(0, 61):
                    assert somar_meses(inicio, n) == _referencia(inicio, n), (inicio, n)
                    casos += 1
    assert casos > 5000


def test_prazo_com_inicio_do_achado_tem_precedencia_sobre_erp():
    resp = _resp(documentos=[_doc("D1", "contrato")],
                 vigencia=[_vig("prazo_meses", prazo_meses=12, inicio_referencia="2025-06-01")])
    cons = _rodar(resp, [_ev("vigencia.achados[0]", "D1", 3)], inicio_erp="2025-01-01")
    assert cons.vigencia.status == "confirmado" and cons.vigencia.valor == "2026-05-31"
    assert cons.vigencia_calculada is True and cons.vigencia_tipo == "prazo_meses"


@pytest.mark.parametrize("inicio_erp", ["15/01/2025", "", None])
def test_prazo_sem_data_de_inicio_valida_fica_sem_data_com_motivo(inicio_erp):
    resp = _resp(documentos=[_doc("D1", "contrato")], vigencia=[_vig("prazo_meses", prazo_meses=12)])
    cons = _rodar(resp, [_ev("vigencia.achados[0]", "D1", 3)], inicio_erp=inicio_erp)
    assert cons.vigencia.valor is None
    assert "prazo de 12 meses sem data de início" in cons.vigencia.motivos


@pytest.mark.parametrize("fim_erp, divergencia", [
    ("2026-12-31", False),
    ("2026-06-30", True),
    (None, True),
])
def test_divergencia_compara_com_data_consolidada(fim_erp, divergencia):
    resp = _resp(documentos=[_doc("D1", "contrato")], vigencia=[_vig("data_fim", data_fim="2026-12-31")])
    cons = _rodar(resp, [_ev("vigencia.achados[0]", "D1", 3)])
    assert colunas_antigas(cons, resp, fim_erp)["divergencia_vigencia"] is divergencia


def test_divergencia_sem_data_consolidada_e_falsa():
    resp = _resp(documentos=[_doc("D1", "contrato")], vigencia=[_vig("indeterminada")])
    cons = _rodar(resp, [_ev("vigencia.achados[0]", "D1", 3)])
    cols = colunas_antigas(cons, resp, "2026-06-30")
    assert cols["data_fim_vigencia_pdf"] is None and cols["divergencia_vigencia"] is False
    assert cons.vigencia_tipo == "indeterminada" and cons.vigencia.status == "confirmado"


def test_marca_do_trecho_nao_vaza_para_resultado_v2_nem_motivos():
    resp = _resp(documentos=[_doc("D1", "contrato")],
                 reajuste=[_ach("IPCA", "D1", 2, trecho=MARCA)],
                 confidencialidade=[_cit("D1", 3, trecho=MARCA)],
                 vigencia=[_vig("data_fim", data_fim="2026-12-31", trecho=MARCA)])
    evidencias = [_ev("reajuste.achados[0]", "D1", 2), _ev("confidencialidade.achados[0]", "D1", 3, verificada=False),
                  _ev("vigencia.achados[0]", "D1", 3)]
    cons = _rodar(resp, evidencias, docs={"D1": _principal(texto="parcial")})
    saida = json.dumps(cons.para_dict(), ensure_ascii=False)
    assert MARCA not in saida
    assert all(MARCA not in m for m in cons.motivos_cobertura)
    for campo in cons.campos():
        assert all(MARCA not in m for m in campo.motivos)
    assert MARCA in colunas_antigas(cons, resp, None)["trecho_reajuste"]


def test_colunas_antigas_sao_coerentes_com_os_status():
    cenarios = [
        (_rodar(_resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA")]), [_ev("reajuste.achados[0]")]),
         _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA")])),
        (_rodar(_resp(documentos=[_doc("D1", "contrato")], sem_reajuste=_cit()), [_ev("reajuste.sem_reajuste")]),
         _resp(documentos=[_doc("D1", "contrato")], sem_reajuste=_cit())),
        (_rodar(_resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA")]),
                [_ev("reajuste.achados[0]", verificada=False)]),
         _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("IPCA")])),
        (_rodar(_resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("percentual_fixo")]),
                [_ev("reajuste.achados[0]")]),
         _resp(documentos=[_doc("D1", "contrato")], reajuste=[_ach("percentual_fixo")])),
    ]
    for cons, resp in cenarios:
        cols = colunas_antigas(cons, resp, None)
        confirmado = cons.reajuste.status == "confirmado" and cons.reajuste.valor != "sem_reajuste"
        assert (cols["indice_reajuste"] != "nao_encontrado") == confirmado
        if confirmado and cons.reajuste.valor not in INDICES_CAMPO_ANTIGO:
            assert cols["indice_reajuste"] == "outro"
        assert (cols["tem_clausula_confidencialidade"] == "sim") == (cons.confidencialidade.status == "confirmado")
        assert cols["menciona_lgpd"] == (cons.lgpd.status == "confirmado")
        if cols["data_fim_vigencia_pdf"] is not None:
            assert cons.vigencia.status == "confirmado"


def test_consolidacao_nao_carrega_config_banco_rede_nem_jobs():
    codigo = (
        "import sys, app.ai.consolidacao\n"
        "proibidos = ['app.config', 'app.db', 'app.models', 'app.jobs', 'app.ai.analisar', 'sqlalchemy', 'httpx',"
        " 'requests', 'socket']\n"
        "print(','.join(m for m in proibidos if m in sys.modules))\n"
    )
    saida = subprocess.run([sys.executable, "-c", codigo], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert saida.returncode == 0, saida.stderr
    assert saida.stdout.strip() == "", f"consolidação importou: {saida.stdout.strip()}"


@pytest.fixture
def motor(monkeypatch, settings):
    chamadas = {"n": 0, "texto": "{}"}

    def falso(sistema, mensagens, cfg):
        chamadas["n"] += 1
        return chamadas["texto"], "falso:teste"

    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False, oracle_mock=True,
                       claude_config_dir=str(settings.claude_config_path), ocr_confianca_minima=70.0)
    monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
    monkeypatch.setattr(job, "get_settings", lambda: ajustes)
    monkeypatch.setattr(modulo, "_chamar_modelo", falso)
    return chamadas


def _contrato_sintetico(agreement_id):
    return Contrato(agreement_header_id=agreement_id, agreement_number=f"SINT-X17-{agreement_id}",
                    start_date="2025-01-01", end_date="2027-08-31", has_attachments=True)


def _anexo_sintetico(id_, agreement_id, categoria, texto, download="baixado", versao=None):
    return Anexo(attached_document_id=id_, agreement_header_id=agreement_id, file_name=f"sintetico-{id_}.pdf",
                 download_status=download, download_error=None if download == "baixado" else "falha sintética",
                 texto_status="ok" if download == "baixado" else None,
                 texto_extraido=texto if download == "baixado" else None, oracle_creation_date="2025-02-10",
                 categoria=categoria, versao_contrato=versao, tipo_real="pdf", leitura_origem="nativo",
                 hash_sha256=f"h-{id_}")


def _resposta_json(documentos):
    return json.dumps({
        "documentos": documentos,
        "reajuste": {"achados": [], "sem_reajuste": None},
        "confidencialidade": {"achados": []},
        "lgpd": {"achados": []},
        "vigencia": {"achados": []},
        "resumo": "Resumo sintético.",
        "confianca": "alta",
        "observacoes": None,
    }, ensure_ascii=False)


def test_anexo_com_download_falho_nao_vira_ausente(settings, motor):
    with sessao() as s:
        s.add(_contrato_sintetico(901))
        s.add(_anexo_sintetico(9001, 901, "principal", "--- Página 1 (texto nativo) ---\n" + TEXTO_SEM_REAJUSTE,
                               versao=1))
        s.add(_anexo_sintetico(9002, 901, "suporte", None, download="erro"))
    motor["texto"] = _resposta_json([_doc("D1", "contrato")])

    job.analisar_e_gravar(901)

    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == 901)).one()
    assert motor["n"] == 1
    assert a.status_indice != "ausente", "não dá para afirmar 'não tem reajuste' com um anexo não lido"
    assert a.cobertura == "incompleta"
