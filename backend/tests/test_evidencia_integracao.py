import json
import re

from app.ai import analisar as modulo
from app.ai.analisar import analisar_contrato, pos_processar
from app.ai.esquema import validar_resposta_v2
from app.ai.prompt import montar_mensagem
from app.config import Settings

AUTO_LIGADAS = Settings(
    _env_file=None, auto_confirmar_indice=True, auto_confirmar_confidencialidade=True,
    auto_confirmar_lgpd=True, auto_confirmar_vigencia=True)

SEGREDO = "SEGREDO-XYZ"
CONTRATO = {"agreement_header_id": 1, "agreement_number": "SINT-I", "supplier": "Fornecedor Sintético",
            "procurement_bu": "BU", "description": "Serviço sintético", "start_date": "2025-01-01",
            "end_date": "2027-08-31"}
TRECHO_IPCA = "Os preços serão reajustados anualmente pelo IPCA acumulado nos últimos doze meses."
TRECHO_PERCENTUAL = ("O reajuste anual será de 5% sobre o valor vigente, aplicado a cada aniversário do contrato "
                     "firmado entre as partes e conforme o índice acordado.")
PAGINA_OCR_IPCA = ("Abertura sintética. Os preços serão reajus tados anual mente pelo | PCA acumulado nos últimos "
                   "dQze mesQs. Fim.")
SIGILO = "As partes manterão sigilo sobre as informações sintéticas."
CHAVES_EVIDENCIA = {"caminho", "documento", "pagina", "verificada", "score", "documento_encontrado",
                    "paginas_encontradas", "pagina_corrigida", "documento_corrigido", "inicio", "fim", "motivo"}


def _anexo(nome: str, texto: str, **campos) -> dict:
    return {"attached_document_id": None, "file_name": nome, "data": None, "texto": texto, "texto_status": "ok",
            **campos}


def _resposta(achados_reajuste: list[dict]) -> str:
    obj = {
        "documentos": [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None}],
        "reajuste": {"achados": achados_reajuste, "sem_reajuste": None},
        "confidencialidade": {"achados": [{"documento": "D1", "pagina": 1, "trecho": SIGILO}]},
        "lgpd": {"achados": []},
        "vigencia": {"achados": []},
        "resumo": "Resumo sintético.",
        "confianca": "alta",
        "observacoes": None,
    }
    return json.dumps(obj, ensure_ascii=False)


def _achado(trecho: str, documento: str = "D1", pagina: int = 1) -> dict:
    return {"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": documento,
            "pagina": pagina, "trecho": trecho}


def _pos(anexos: list[dict], achados: list[dict], settings: Settings | None = None):
    _, _, mapa = montar_mensagem(CONTRATO, anexos, 100_000, codigo="ab12")
    resp = validar_resposta_v2(_resposta(achados))
    return pos_processar(resp, CONTRATO, anexos, mapa, settings or Settings(_env_file=None))


def _anexo_ocr() -> dict:
    return _anexo("ocr.pdf", "--- Página 1 (OCR, confiança 87%) ---\n" + PAGINA_OCR_IPCA + " " + SIGILO,
                  leitura_origem="ocr", hash_sha256="h-ocr")


def test_pos_processar_trecho_com_erro_de_ocr_nao_marca_revisao():
    dados, avisos = _pos([_anexo_ocr()], [_achado(TRECHO_IPCA)], AUTO_LIGADAS)
    assert avisos == [], avisos
    assert dados["precisa_revisao"] is False
    assert dados["evidencias"][0]["verificada"] is True and dados["evidencias"][0]["motivo"] == "aproximado"


def test_aviso_numero_diferente_sem_numeros():
    texto = "Abertura sintética. " + TRECHO_PERCENTUAL.replace("de 5%", "de 15%") + " " + SIGILO
    dados, avisos = _pos([_anexo("c.pdf", texto)], [_achado(TRECHO_PERCENTUAL)])
    assert len(avisos) == 1, avisos
    assert avisos[0] == "reajuste.achados[0]: número do trecho não bate com o texto enviado (D1 p.1)", avisos
    assert "5%" not in avisos[0] and "15%" not in avisos[0] and "reajuste anual" not in avisos[0]
    assert dados["precisa_revisao"] is True
    assert dados["evidencias"][0]["motivo"] == "numero_diferente"


def test_pos_processar_trecho_inventado_marca_revisao():
    inventado = "Reajuste inventado sem nenhuma correspondência no texto sintético."
    dados, avisos = _pos([_anexo("c.pdf", "Cláusula sintética sem índice. " + SIGILO)], [_achado(inventado)])
    padrao = r"reajuste\.achados\[0\]: trecho não encontrado no texto enviado \(D1 p\.1; nota \d+\.\d\)"
    assert any(re.fullmatch(padrao, a) for a in avisos), avisos
    assert dados["precisa_revisao"] is True
    assert not any(inventado in a for a in avisos)


def test_pos_processar_pagina_corrigida_avisa_sem_revisao():
    texto = (f"--- Página 1 (texto nativo) ---\nAbertura sintética sem reajuste. {SIGILO}\n\n"
             f"--- Página 2 (texto nativo) ---\nAbertura. {TRECHO_IPCA}")
    dados, avisos = _pos([_anexo("c.pdf", texto, leitura_origem="nativo", hash_sha256="h1")],
                         [_achado(TRECHO_IPCA, pagina=1)], AUTO_LIGADAS)
    assert avisos == ["reajuste.achados[0]: página corrigida de 1 para 2 em D1"], avisos
    assert dados["precisa_revisao"] is False
    assert dados["evidencias"][0]["pagina_corrigida"] is True


def test_pos_processar_documento_corrigido_avisa_sem_revisao():
    principal = _anexo("p.pdf", "Cláusula sintética sobre o objeto. " + SIGILO, categoria="principal",
                       versao_contrato=1, hash_sha256="hp")
    aditivo = _anexo("a.pdf", "--- Página 1 (texto nativo) ---\nAbertura. " + TRECHO_IPCA, categoria="contrato",
                     hash_sha256="ha", leitura_origem="nativo")
    dados, avisos = _pos([principal, aditivo], [_achado(TRECHO_IPCA, documento="D1", pagina=1)], AUTO_LIGADAS)
    assert avisos == ["reajuste.achados[0]: trecho citado em D1 p.1 está em D2 p.1"], avisos
    assert dados["precisa_revisao"] is False
    assert dados["evidencias"][0]["documento_corrigido"] is True


def test_avisos_nao_contem_trecho():
    verificado = f"Cláusula com {SEGREDO} sobre o reajuste pelo IPCA."
    anexo = _anexo("c.pdf", verificado + " " + SIGILO)
    dados, avisos = _pos([anexo], [_achado(f"Trecho inventado com {SEGREDO} no meio."),
                                   _achado(verificado, pagina=1)])
    assert any("não encontrado" in a for a in avisos)
    assert not any(SEGREDO in a for a in avisos)
    assert SEGREDO not in json.dumps(dados["evidencias"], ensure_ascii=False)


def test_limiares_vem_da_configuracao():
    nativo = _anexo("n.pdf", "--- Página 1 (texto nativo) ---\n" + PAGINA_OCR_IPCA + " " + SIGILO,
                    leitura_origem="nativo", hash_sha256="hn")
    ocr_exigente = Settings(_env_file=None, evidencia_limiar_ocr=99)
    dados, avisos = _pos([_anexo_ocr()], [_achado(TRECHO_IPCA)], ocr_exigente)
    assert dados["precisa_revisao"] is True and any("não encontrado" in a for a in avisos)
    assert _pos([_anexo_ocr()], [_achado(TRECHO_IPCA)], AUTO_LIGADAS)[0]["precisa_revisao"] is False
    nativo_frouxo = Settings(_env_file=None, evidencia_limiar_nativo=90)
    assert _pos([nativo], [_achado(TRECHO_IPCA)], nativo_frouxo)[0]["precisa_revisao"] is True
    assert _pos([nativo], [_achado(TRECHO_IPCA)])[0]["precisa_revisao"] is True


def _ia_mock(settings, monkeypatch):
    ia_mock = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False,
                       oracle_mock=True, claude_config_dir=str(settings.claude_config_path))
    monkeypatch.setattr(modulo, "get_settings", lambda: ia_mock)
    return ia_mock


def test_job_grava_evidencias(settings, monkeypatch):
    from app.db import sessao
    from app.jobs.analise import analisar_e_gravar
    from app.models import Analise, Anexo, Contrato

    _ia_mock(settings, monkeypatch)
    texto = ("--- Página 1 (OCR, confiança 87%) ---\n" + TRECHO_IPCA + " " + SIGILO
             + " Fica prorrogada a vigência até 31/12/2027. " + SEGREDO)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="C-1", end_date="2027-08-31", has_attachments=True))
        s.add(Anexo(attached_document_id=10, agreement_header_id=1, file_name="contrato.pdf",
                    download_status="baixado", texto_status="ok", texto_extraido=texto,
                    oracle_creation_date="2025-01-01", categoria="contrato", versao_contrato=1,
                    tipo_real="pdf", leitura_origem="ocr", hash_sha256="h-sintetico"))

    resultado = analisar_e_gravar(1)
    assert isinstance(resultado["evidencias"], list) and resultado["evidencias"]

    with sessao() as s:
        a = s.query(Analise).one()
        evidencias = json.loads(a.evidencias)
        assert isinstance(evidencias, list) and evidencias
        for ev in evidencias:
            assert set(ev) == CHAVES_EVIDENCIA
            assert ev["verificada"] is True and ev["paginas_encontradas"] == [1]
        assert SEGREDO not in a.evidencias and "trecho" not in a.evidencias
        assert SEGREDO not in (a.avisos or "")


def test_sem_ia_evidencias_nulo(settings, monkeypatch):
    from app.db import sessao
    from app.jobs.analise import analisar_e_gravar
    from app.models import Analise, Anexo, Contrato

    _ia_mock(settings, monkeypatch)
    sem_texto = _anexo("foto.pdf", "", texto_status="vazio_precisa_ocr")
    assert analisar_contrato(CONTRATO, [sem_texto])["evidencias"] is None

    with sessao() as s:
        s.add(Contrato(agreement_header_id=2, agreement_number="C-2", has_attachments=False))
    analisar_e_gravar(2)
    with sessao() as s:
        assert s.query(Analise).filter_by(agreement_header_id=2).one().evidencias is None
    with sessao() as s:
        s.add(Anexo(attached_document_id=20, agreement_header_id=3, file_name="foto.png",
                    download_status="baixado", texto_status="imagem_precisa_ocr", texto_extraido=""))
        s.add(Contrato(agreement_header_id=3, agreement_number="C-3", has_attachments=True))
    analisar_e_gravar(3)
    with sessao() as s:
        assert s.query(Analise).filter_by(agreement_header_id=3).one().evidencias is None


def test_aviso_indice_diferente_sem_texto():
    texto = "Abertura sintética. " + TRECHO_IPCA.replace("IPCA", "IPCA-E") + " " + SIGILO
    dados, avisos = _pos([_anexo("c.pdf", texto)], [_achado(TRECHO_IPCA)])
    assert avisos == ["reajuste.achados[0]: índice do trecho não bate com o texto enviado (D1 p.1)"], avisos
    assert "IPCA" not in avisos[0] and "doze meses" not in avisos[0]
    assert dados["precisa_revisao"] is True
    assert dados["evidencias"][0]["motivo"] == "indice_diferente"
