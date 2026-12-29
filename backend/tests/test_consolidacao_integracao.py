import json

import pytest
from sqlalchemy import select

from app.ai import analisar as modulo
from app.config import Settings
from app.db import sessao
from app.jobs import analise as job
from app.models import Analise, Anexo, Contrato, PaginaAnexo
from tests.conftest import cliente_http

TRECHO_IPCA = "Os preços serão reajustados anualmente pelo IPCA acumulado nos últimos doze meses."
TRECHO_IGPM = "Os preços serão reajustados anualmente pelo IGP-M acumulado nos últimos doze meses."
SIGILO = "As partes manterão sigilo sobre as informações sintéticas."
COLUNAS_NOVAS = (
    "status_indice", "status_confidencialidade", "status_lgpd", "status_vigencia", "vigencia_tipo",
    "vigencia_calculada", "cobertura", "motivos_cobertura", "contrato_principal_presente", "resultado_v2",
)
CHAVES_API = {
    "status_indice", "status_confidencialidade", "status_lgpd", "status_vigencia", "vigencia_tipo",
    "vigencia_calculada", "cobertura", "motivos_cobertura", "contrato_principal_presente",
}


class MotorFalso:
    def __init__(self):
        self.texto = "{}"
        self.chamadas = 0

    def __call__(self, sistema, mensagens, settings):
        self.chamadas += 1
        return self.texto, "falso:teste"


@pytest.fixture
def motor(monkeypatch, settings):
    falso = MotorFalso()
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False, oracle_mock=True,
                       claude_config_dir=str(settings.claude_config_path), ocr_confianca_minima=70.0)
    monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
    monkeypatch.setattr(job, "get_settings", lambda: ajustes)
    monkeypatch.setattr(modulo, "_chamar_modelo", falso)
    return falso


def _resposta(documentos, reajuste=(), confidencialidade=(), vigencia=(), lgpd=(), sem_reajuste=None):
    obj = {
        "documentos": list(documentos),
        "reajuste": {"achados": list(reajuste), "sem_reajuste": sem_reajuste},
        "confidencialidade": {"achados": list(confidencialidade)},
        "lgpd": {"achados": list(lgpd)},
        "vigencia": {"achados": list(vigencia)},
        "resumo": "Resumo sintético para o teste.",
        "confianca": "alta",
        "observacoes": None,
    }
    return json.dumps(obj, ensure_ascii=False)


def _doc(id_, tipo, data=None):
    return {"id": id_, "tipo": tipo, "data_documento": data, "numero_aditivo": None}


def _indice(indice, documento="D1", pagina=1, trecho=TRECHO_IPCA):
    return {"indice": indice, "papel": "principal", "periodicidade": "anual", "documento": documento,
            "pagina": pagina, "trecho": trecho}


def _contrato(agreement_id: int, com_anexos: bool = True) -> Contrato:
    return Contrato(agreement_header_id=agreement_id, agreement_number=f"SINT-17-{agreement_id}",
                    start_date="2025-01-01", end_date="2027-08-31", has_attachments=com_anexos)


def _anexo(id_: int, agreement_id: int, texto: str, categoria: str | None, versao: int | None = None,
           data: str = "2025-01-10", hash_: str | None = None, leitura_origem: str = "nativo",
           duplicado_de: int | None = None) -> Anexo:
    return Anexo(attached_document_id=id_, agreement_header_id=agreement_id, file_name=f"sintetico-{id_}.pdf",
                 download_status="baixado", texto_status="ok", texto_extraido=texto, oracle_creation_date=data,
                 categoria=categoria, versao_contrato=versao, tipo_real="pdf", leitura_origem=leitura_origem,
                 hash_sha256=hash_ or f"h-{id_}", duplicado_de=duplicado_de)


def _pagina1(texto: str) -> str:
    return "--- Página 1 (texto nativo) ---\n" + texto


def _analisar(agreement_id: int) -> Analise:
    job.analisar_e_gravar(agreement_id)
    with sessao() as s:
        return s.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).one()


@pytest.fixture
def cliente(settings):
    from app.main import app

    return cliente_http(app)


def test_grava_status_cobertura_e_colunas_antigas(settings, motor):
    with sessao() as s:
        s.add(_contrato(1))
        s.add(_anexo(10, 1, _pagina1(TRECHO_IPCA + " " + SIGILO), "principal", versao=1))
    motor.texto = _resposta(
        [_doc("D1", "contrato", "2025-01-10")],
        reajuste=[_indice("IPCA")],
        confidencialidade=[{"documento": "D1", "pagina": 1, "trecho": SIGILO}],
    )

    a = _analisar(1)

    assert motor.chamadas == 1
    assert a.status_indice == "confirmado" and a.indice_reajuste == "IPCA"
    assert a.status_confidencialidade == "confirmado" and a.tem_clausula_confidencialidade == "sim"
    assert a.status_lgpd == "ausente" and a.menciona_lgpd is False
    assert a.status_vigencia == "ausente"
    assert a.cobertura == "completa" and json.loads(a.motivos_cobertura) == []
    assert a.contrato_principal_presente is True
    assert a.precisa_revisao is True and a.pendencia_documentacao is False
    dados = json.loads(a.resultado_v2)
    assert dados["reajuste"]["valor"] == "IPCA" and dados["reajuste"]["status"] == "confirmado"
    assert TRECHO_IPCA not in a.resultado_v2 and SIGILO not in a.resultado_v2


def test_conflito_entre_documentos_pede_revisao_e_aparece_na_api(settings, motor, cliente):
    with sessao() as s:
        s.add(_contrato(2))
        s.add(_anexo(20, 2, _pagina1(TRECHO_IPCA), "principal", versao=1))
        s.add(_anexo(21, 2, _pagina1("Aditivo sintético. " + TRECHO_IGPM), "contrato", data="2025-03-01"))
    motor.texto = _resposta(
        [_doc("D1", "contrato", "2025-03-01"), _doc("D2", "aditivo", "2025-03-01")],
        reajuste=[_indice("IPCA", "D1", 1), _indice("IGP-M", "D2", 1, TRECHO_IGPM)],
    )

    a = _analisar(2)

    assert a.status_indice == "conflito" and a.indice_reajuste == "nao_encontrado"
    assert a.precisa_revisao is True
    assert any("documentos contraditórios" in m for m in json.loads(a.resultado_v2)["reajuste"]["motivos"])

    r = cliente.get("/api/contratos/2")
    assert r.status_code == 200
    analise = r.json()["analise"]
    assert analise["status_indice"] == "conflito"
    assert analise["precisa_revisao"] is True
    assert any("documentos contraditórios" in m for m in analise["resultado_v2"]["reajuste"]["motivos"])


def test_sem_ia_colunas_novas_ficam_nulas(settings, motor, cliente):
    with sessao() as s:
        s.add(_contrato(3, com_anexos=False))
    with sessao() as s:
        s.add(Analise(agreement_header_id=3, status_indice="confirmado", cobertura="completa",
                      motivos_cobertura='["x"]', resultado_v2='{"x": 1}', contrato_principal_presente=True))

    a = _analisar(3)

    assert motor.chamadas == 0
    assert a.analisado_em is None and a.precisa_revisao is True
    for campo in COLUNAS_NOVAS:
        assert getattr(a, campo) is None, campo

    analise = cliente.get("/api/contratos/3").json()["analise"]
    assert analise["analisado"] is False
    for campo in CHAVES_API | {"resultado_v2"}:
        assert campo in analise and analise[campo] is None, campo


def test_api_detalhe_tem_as_chaves_e_a_lista_nao_tem_resultado_v2(settings, motor, cliente):
    with sessao() as s:
        s.add(_contrato(4))
        s.add(_anexo(40, 4, _pagina1(TRECHO_IPCA), "principal", versao=1))
    motor.texto = _resposta([_doc("D1", "contrato")], reajuste=[_indice("IPCA")])
    _analisar(4)

    detalhe = cliente.get("/api/contratos/4").json()["analise"]
    assert CHAVES_API | {"resultado_v2"} <= set(detalhe)
    assert detalhe["resultado_v2"]["reajuste"]["valor"] == "IPCA"
    assert detalhe["motivos_cobertura"] == []

    lista = cliente.get("/api/contratos").json()
    linha = next(c for c in lista["itens"] if c["agreement_header_id"] == 4)
    assert CHAVES_API <= set(linha["analise"])
    assert "resultado_v2" not in linha["analise"]


def _paginas_ocr(attached_id: int, confiancas: list[float | None]):
    return [PaginaAnexo(attached_document_id=attached_id, numero=i, origem="ocr", texto="Página sintética.",
                        confianca_ocr=c, caracteres=16) for i, c in enumerate(confiancas, start=1)]


def test_dados_para_analise_conta_paginas_com_o_limite_configurado(settings, monkeypatch):
    texto = "--- Página 1 (OCR, confiança 65%) ---\n" + TRECHO_IPCA + "\n--- Página 2 (OCR, confiança 90%) ---\nSintética."
    with sessao() as s:
        s.add(_contrato(5))
        s.add(_anexo(50, 5, texto, "principal", versao=1, hash_="h-cinco", leitura_origem="ocr"))
        s.add(_anexo(51, 5, texto, "contrato", hash_="h-cinco", duplicado_de=50))
    with sessao() as s:
        s.add_all(_paginas_ocr(50, [65.0, 90.0, None]))
        s.add_all(_paginas_ocr(51, [10.0, 10.0]))

    monkeypatch.setattr(job, "get_settings", lambda: Settings(_env_file=None, ocr_confianca_minima=70.0))
    _, anexos = job.dados_para_analise(5)
    por_id = {a["attached_document_id"]: a for a in anexos}
    assert por_id[50]["paginas_baixa_confianca"] == 1
    assert por_id[51]["paginas_baixa_confianca"] == 0

    monkeypatch.setattr(job, "get_settings", lambda: Settings(_env_file=None, ocr_confianca_minima=95.0))
    _, anexos = job.dados_para_analise(5)
    assert {a["attached_document_id"]: a["paginas_baixa_confianca"] for a in anexos}[50] == 2


def test_paginas_de_baixa_confianca_entram_na_cobertura(settings, motor, monkeypatch):
    texto = "--- Página 1 (OCR, confiança 65%) ---\n" + TRECHO_IPCA + "\n--- Página 2 (OCR, confiança 90%) ---\nSintética."
    with sessao() as s:
        s.add(_contrato(6))
        s.add(_anexo(60, 6, texto, "principal", versao=1, leitura_origem="ocr"))
    with sessao() as s:
        s.add_all(_paginas_ocr(60, [65.0, 90.0]))
    motor.texto = _resposta([_doc("D1", "contrato")], reajuste=[_indice("IPCA")])

    a = _analisar(6)

    assert a.cobertura == "incompleta"
    assert json.loads(a.motivos_cobertura) == ["1 página com baixa confiança de OCR"]
    assert a.status_indice == "confirmado"
    assert a.status_lgpd == "indeterminado"
    assert a.precisa_revisao is True
