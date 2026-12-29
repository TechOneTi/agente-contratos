import json

import pytest
from sqlalchemy import select

from app.ai import analisar as modulo
from app.ai.analisar import MOTIVO_SEM_ANEXO
from app.ai.consolidacao import CampoConsolidado, Consolidado, regra_revisao
from app.config import Settings
from app.db import sessao
from app.jobs import analise as job
from app.models import Analise, Anexo, Contrato, PaginaAnexo, agora_utc
from tests.conftest import cliente_http

CHAVES = ("auto_confirmar_indice", "auto_confirmar_confidencialidade", "auto_confirmar_lgpd",
          "auto_confirmar_vigencia")
TRECHO = "Trecho sintético sobre o índice de reajuste acordado."
TRECHO_FALSO = "Cláusula sintética inventada que não existe no texto do anexo."
SIGILO = "As partes manterão sigilo sobre as informações sintéticas."


def _ajustes(*ligadas: str) -> Settings:
    return Settings(_env_file=None, **{chave: True for chave in ligadas})


def _ausente() -> CampoConsolidado:
    return CampoConsolidado("ausente", None, None, None, None, [])


def _confirmado(valor: str = "IPCA") -> CampoConsolidado:
    return CampoConsolidado("confirmado", valor, "reajuste.achados[0]", "D1", 2, [])


def _indeterminado(*motivos: str) -> CampoConsolidado:
    return CampoConsolidado("indeterminado", None, None, None, None, list(motivos))


def _conflito(*motivos: str) -> CampoConsolidado:
    return CampoConsolidado("conflito", None, "reajuste.achados[0]", "D1", 2, list(motivos))


def _cons(reajuste=None, confidencialidade=None, lgpd=None, vigencia=None, *, calculada: bool = False,
          cobertura: str = "completa", motivos_cobertura=()) -> Consolidado:
    vigencia = vigencia if vigencia is not None else _ausente()
    return Consolidado(
        reajuste=reajuste if reajuste is not None else _ausente(),
        confidencialidade=confidencialidade if confidencialidade is not None else _ausente(),
        lgpd=lgpd if lgpd is not None else _ausente(),
        vigencia=vigencia,
        vigencia_tipo="data_fim" if vigencia.status == "confirmado" else None,
        vigencia_calculada=calculada,
        periodicidade=None,
        cobertura=cobertura,
        motivos_cobertura=list(motivos_cobertura),
        contrato_principal_presente=True,
    )


def _tudo_confirmado(**sobrescritos) -> Consolidado:
    campos = dict(reajuste=_confirmado("IPCA"), confidencialidade=_confirmado("sim"), lgpd=_confirmado("sim"),
                  vigencia=_confirmado("2027-08-31"))
    campos.update(sobrescritos)
    return _cons(**campos)


def test_chaves_padrao_desligadas():
    s = Settings(_env_file=None)
    assert all(getattr(s, chave) is False for chave in CHAVES)


def test_tudo_desligado_tudo_confirmado_vai_para_revisao():
    precisa, pendencia, motivos = regra_revisao(_tudo_confirmado(), _ajustes())

    assert precisa is True and pendencia is False
    assert motivos == [
        "indice: confirmação automática desligada",
        "confidencialidade: confirmação automática desligada",
        "lgpd: confirmação automática desligada",
        "vigencia: confirmação automática desligada",
    ]


def test_liga_uma_chave_so_aquele_campo_sai():
    precisa, pendencia, motivos = regra_revisao(_tudo_confirmado(), _ajustes("auto_confirmar_indice"))

    assert precisa is True and pendencia is False
    assert motivos == [
        "confidencialidade: confirmação automática desligada",
        "lgpd: confirmação automática desligada",
        "vigencia: confirmação automática desligada",
    ]


def test_todas_ligadas_confirmados_sem_revisao():
    assert regra_revisao(_tudo_confirmado(), _ajustes(*CHAVES)) == (False, False, [])


def test_vigencia_calculada_nunca_auto():
    cons = _tudo_confirmado(vigencia=_confirmado("2027-08-31"), calculada=True)

    precisa, pendencia, motivos = regra_revisao(cons, _ajustes(*CHAVES))

    assert precisa is True and pendencia is False
    assert motivos == ["vigencia: data calculada a partir de prazo"]


def test_conflito_sempre_revisao():
    cons = _cons(reajuste=_conflito("documentos contraditórios (D1, D2)"), confidencialidade=_confirmado("sim"),
                 lgpd=_confirmado("sim"), vigencia=_confirmado("2027-08-31"))

    precisa, pendencia, motivos = regra_revisao(cons, _ajustes(*CHAVES))

    assert precisa is True and pendencia is False
    assert motivos == ["indice: documentos contraditórios (D1, D2)"]


def test_indeterminado_vira_pendencia_e_revisao():
    cons = _cons(reajuste=_confirmado("IPCA"), confidencialidade=_confirmado("sim"),
                 lgpd=_indeterminado("1 documento não lido"), vigencia=_confirmado("2027-08-31"),
                 cobertura="incompleta", motivos_cobertura=["1 documento não lido"])

    precisa, pendencia, motivos = regra_revisao(cons, _ajustes(*CHAVES))

    assert precisa is True and pendencia is True
    assert "pendência de documentação" in motivos
    assert "1 documento não lido" in motivos
    assert not any(m.startswith("lgpd:") for m in motivos)


def test_indeterminado_sozinho_so_gera_pendencia_e_revisao():
    cons = _cons(lgpd=_indeterminado("contrato principal não anexado"), cobertura="incompleta",
                 motivos_cobertura=["contrato principal não anexado"])

    precisa, pendencia, motivos = regra_revisao(cons, _ajustes(*CHAVES))

    assert precisa is True and pendencia is True
    assert motivos == ["pendência de documentação", "contrato principal não anexado"]


def test_ausente_nao_marca_nada():
    assert regra_revisao(_cons(), _ajustes()) == (False, False, [])


def test_confianca_baixa_revisao():
    assert regra_revisao(_cons(), _ajustes(), confianca="baixa") == (True, False, ["confiança baixa da IA"])
    assert regra_revisao(_cons(), _ajustes(), confianca="alta") == (False, False, [])


def test_confirmado_com_cobertura_incompleta_nunca_auto():
    cons = _cons(reajuste=_confirmado("IPCA"), cobertura="incompleta", motivos_cobertura=["contrato principal não anexado"])

    precisa, pendencia, motivos = regra_revisao(cons, _ajustes(*CHAVES))

    assert precisa is True and pendencia is False
    assert motivos == ["indice: cobertura de leitura incompleta"]


class MotorFalso:
    def __init__(self):
        self.texto = "{}"
        self.chamadas = 0

    def __call__(self, sistema, mensagens, settings):
        self.chamadas += 1
        return self.texto, "falso:teste"


@pytest.fixture
def motor_com(monkeypatch, settings):
    def ativar(**extra) -> MotorFalso:
        falso = MotorFalso()
        ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False, oracle_mock=True,
                           claude_config_dir=str(settings.claude_config_path), ocr_confianca_minima=70.0, **extra)
        monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
        monkeypatch.setattr(job, "get_settings", lambda: ajustes)
        monkeypatch.setattr(modulo, "_chamar_modelo", falso)
        return falso
    return ativar


def _resposta(documentos, reajuste=(), confidencialidade=()) -> str:
    return json.dumps({
        "documentos": list(documentos),
        "reajuste": {"achados": list(reajuste), "sem_reajuste": None},
        "confidencialidade": {"achados": list(confidencialidade)},
        "lgpd": {"achados": []},
        "vigencia": {"achados": []},
        "resumo": "Resumo sintético para o teste.",
        "confianca": "alta",
        "observacoes": None,
    }, ensure_ascii=False)


def _doc(id_, tipo="contrato", data=None):
    return {"id": id_, "tipo": tipo, "data_documento": data, "numero_aditivo": None}


def _achado(trecho, documento="D1", pagina=1, indice="IPCA"):
    return {"indice": indice, "papel": "principal", "periodicidade": "anual", "documento": documento,
            "pagina": pagina, "trecho": trecho}


def _pagina1(texto: str) -> str:
    return "--- Página 1 (texto nativo) ---\n" + texto


def _contrato_com_principal(agreement_id: int, texto: str, com_anexos: bool = True) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=agreement_id, agreement_number=f"SINT-19-{agreement_id}",
                       start_date="2025-01-01", end_date="2027-08-31", has_attachments=com_anexos))
        s.flush()
        if com_anexos:
            s.add(Anexo(attached_document_id=agreement_id * 10, agreement_header_id=agreement_id,
                        file_name=f"sintetico-{agreement_id}.pdf", download_status="baixado", texto_status="ok",
                        texto_extraido=_pagina1(texto), oracle_creation_date="2025-01-10", categoria="principal",
                        versao_contrato=1, tipo_real="pdf", leitura_origem="nativo", hash_sha256=f"h-{agreement_id}"))


def _analisar(agreement_id: int) -> Analise:
    job.analisar_e_gravar(agreement_id)
    with sessao() as s:
        return s.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).one()


def test_sem_ia_revisao_e_pendencia(settings):
    _contrato_com_principal(90, "", com_anexos=False)

    a = _analisar(90)

    assert a.analisado_em is None and a.precisa_revisao is True
    assert a.pendencia_documentacao is True
    assert json.loads(a.motivos_revisao) == [MOTIVO_SEM_ANEXO]


def test_pos_processar_chave_ligada_tira_so_o_campo_confirmado(settings, motor_com):
    _contrato_com_principal(91, TRECHO + " " + SIGILO)
    texto = _resposta([_doc("D1", "contrato", "2025-01-10")], reajuste=[_achado(TRECHO)],
                      confidencialidade=[{"documento": "D1", "pagina": 1, "trecho": SIGILO}])

    motor = motor_com()
    motor.texto = texto
    a = _analisar(91)
    assert a.precisa_revisao is True and a.pendencia_documentacao is False
    motivos = json.loads(a.motivos_revisao)
    assert "indice: confirmação automática desligada" in motivos
    assert "confidencialidade: confirmação automática desligada" in motivos

    motor = motor_com(auto_confirmar_indice=True, auto_confirmar_confidencialidade=True)
    motor.texto = texto
    a = _analisar(91)
    assert a.precisa_revisao is False and a.pendencia_documentacao is False
    assert json.loads(a.motivos_revisao) == []


def test_pos_processar_pendencia_por_cobertura_grava_as_duas_colunas(settings, motor_com):
    with sessao() as s:
        s.add(Contrato(agreement_header_id=92, agreement_number="SINT-19-92", start_date="2025-01-01",
                       end_date="2027-08-31", has_attachments=True))
        s.flush()
        s.add(Anexo(attached_document_id=920, agreement_header_id=92, file_name="sintetico-92.pdf",
                    download_status="baixado", texto_status="ok",
                    texto_extraido="--- Página 1 (OCR, confiança 65%) ---\n" + TRECHO,
                    oracle_creation_date="2025-01-10", categoria="principal", versao_contrato=1, tipo_real="pdf",
                    leitura_origem="ocr", hash_sha256="h-92"))
    with sessao() as s:
        s.add(PaginaAnexo(attached_document_id=920, numero=1, origem="ocr", texto="Página sintética.",
                          confianca_ocr=65.0, caracteres=16))
    motor = motor_com()
    motor.texto = _resposta([_doc("D1", "contrato")], reajuste=[_achado(TRECHO)])

    a = _analisar(92)

    assert a.cobertura == "incompleta" and a.status_lgpd == "indeterminado"
    assert a.pendencia_documentacao is True and a.precisa_revisao is True
    motivos = json.loads(a.motivos_revisao)
    assert "pendência de documentação" in motivos
    assert "1 página com baixa confiança de OCR" in motivos


def test_motivos_sem_trecho(settings, motor_com):
    _contrato_com_principal(93, TRECHO)
    motor = motor_com()
    motor.texto = _resposta([_doc("D1", "contrato")], reajuste=[_achado(TRECHO_FALSO)])

    a = _analisar(93)

    motivos = json.loads(a.motivos_revisao)
    assert a.status_indice == "conflito" and a.precisa_revisao is True
    assert motivos and all(TRECHO_FALSO not in m and TRECHO not in m for m in motivos)
    assert TRECHO_FALSO not in a.motivos_revisao and TRECHO_FALSO not in a.resultado_v2


@pytest.fixture
def cliente(settings):
    from app.main import app

    return cliente_http(app)


def _caso(agreement_id: int, numero: str, analisado: bool = True, **campos) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=agreement_id, agreement_number=numero, start_date="2025-01-01",
                       end_date="2027-08-31", has_attachments=True))
        s.flush()
        if analisado or campos:
            s.add(Analise(agreement_header_id=agreement_id, analisado_em=agora_utc() if analisado else None, **campos))


@pytest.fixture
def carteira(settings):
    _caso(9101, "CT19-0001", indice_reajuste="IPCA", status_indice="confirmado", status_confidencialidade="ausente",
          status_lgpd="ausente", status_vigencia="indeterminado", pendencia_documentacao=True, precisa_revisao=True,
          motivos_revisao=json.dumps(["pendência de documentação"]))
    _caso(9102, "CT19-0002", indice_reajuste="IPCA", status_indice="confirmado", status_confidencialidade="ausente",
          status_lgpd="ausente", status_vigencia="ausente", pendencia_documentacao=False, precisa_revisao=False,
          motivos_revisao="[]")
    _caso(9103, "CT19-0003", analisado=False)
    _caso(9104, "CT19-0004", indice_reajuste="IGP-M", status_indice="confirmado", status_confidencialidade="ausente",
          status_lgpd="ausente", status_vigencia="ausente", pendencia_documentacao=True, precisa_revisao=True,
          revisado_por_humano=True)
    _caso(9105, "CT19-0005", indice_reajuste="nao_encontrado", status_indice="conflito",
          status_confidencialidade="ausente", status_lgpd="conflito", status_vigencia="ausente",
          pendencia_documentacao=False, precisa_revisao=True)


def _numeros(cliente, **params) -> set[str]:
    return {c["agreement_number"] for c in cliente.get("/api/contratos", params=params).json()["itens"]}


def test_filtro_pendencia_documentacao(carteira, cliente):
    assert _numeros(cliente, pendencia_documentacao="true") == {"CT19-0001"}
    assert _numeros(cliente, pendencia_documentacao="false") == {"CT19-0002", "CT19-0003", "CT19-0004", "CT19-0005"}


def test_filtro_status_campo(carteira, cliente):
    assert _numeros(cliente, status_indice="conflito") == {"CT19-0005"}
    assert _numeros(cliente, status_indice="confirmado") == {"CT19-0001", "CT19-0002", "CT19-0004"}
    assert _numeros(cliente, status_vigencia="indeterminado") == {"CT19-0001"}
    assert _numeros(cliente, status_lgpd="conflito") == {"CT19-0005"}
    assert _numeros(cliente, status_confidencialidade="confirmado") == set()
    assert cliente.get("/api/contratos", params={"status_vigencia": "inventado"}).status_code == 422


def test_filtros_antigos_continuam(carteira, cliente):
    assert _numeros(cliente, precisa_revisao="true") == {"CT19-0001", "CT19-0005"}
    assert _numeros(cliente, indice="IPCA") == {"CT19-0001", "CT19-0002"}
    assert _numeros(cliente, indice="nao_encontrado") == {"CT19-0005"}


def test_dashboard_contadores_novos(carteira, cliente):
    cards = cliente.get("/api/dashboard").json()["cards"]

    assert cards["pendencia_documentacao"] == 1
    assert cards["conflitos"] == 1
    assert cards["precisam_revisao"] == 2


def test_api_detalhe_traz_pendencia_e_motivos(carteira, cliente):
    analise = cliente.get("/api/contratos/9101").json()["analise"]

    assert analise["pendencia_documentacao"] is True
    assert analise["motivos_revisao"] == ["pendência de documentação"]
    assert analise["precisa_revisao"] is True
