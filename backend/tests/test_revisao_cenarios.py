import itertools
import json
import logging
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.ai import analisar as modulo
from app.ai.analisar import MOTIVO_SEM_TEXTO, analisar_contrato, pos_processar
from app.ai.consolidacao import CampoConsolidado, Consolidado, regra_revisao
from app.ai.esquema import validar_resposta_v2
from app.ai.prompt import montar_mensagem
from app.config import Settings
from app.db import init_db, sessao
from app.jobs import analise as job
from app.models import Analise, Anexo, Contrato, agora_utc
from tests.conftest import cliente_http

CAMPOS = ("reajuste", "confidencialidade", "lgpd", "vigencia")
CHAVE = {
    "reajuste": "auto_confirmar_indice", "confidencialidade": "auto_confirmar_confidencialidade",
    "lgpd": "auto_confirmar_lgpd", "vigencia": "auto_confirmar_vigencia",
}
CHAVES = tuple(CHAVE.values())
TODAS_LIGADAS = {chave: True for chave in CHAVES}
STATUS = ("ausente", "confirmado", "indeterminado", "conflito")

TRECHO_IPCA = "Os preços serão reajustados anualmente pelo IPCA."
SIGILO = "As partes manterão sigilo das informações sintéticas."
LGPD = "As partes cumprirão a Lei Geral de Proteção de Dados sintética."
VIGENCIA = "A vigência do contrato sintético termina em 31/08/2027."
PRAZO = "O prazo de vigência sintético é de 24 meses."
NEUTRO = "Texto sintético de abertura, sem cláusulas relevantes para o teste."
SENTINELA = "FRASE-SENTINELA-19-XQZ"
TRECHO_INVENTADO = f"Cláusula inventada {SENTINELA} não existe no texto do anexo."

CONTRATO = {
    "agreement_header_id": 1, "agreement_number": "T19T-PIPE", "supplier": "Fornecedor Sintético",
    "procurement_bu": "BU", "description": "Serviço sintético", "start_date": "2025-01-01",
    "end_date": "2027-08-31",
}


def _campo(status: str) -> CampoConsolidado:
    motivos = ["motivo sintético"] if status == "conflito" else []
    valor = "IPCA" if status == "confirmado" else None
    return CampoConsolidado(status, valor, None, None, None, motivos)


def _consolidado(estados, cobertura: str, calculada: bool) -> Consolidado:
    reajuste, conf, lgpd, vig = (_campo(e) for e in estados)
    return Consolidado(
        reajuste=reajuste, confidencialidade=conf, lgpd=lgpd, vigencia=vig,
        vigencia_tipo="data_fim" if vig.status == "confirmado" else None,
        vigencia_calculada=calculada, periodicidade=None, cobertura=cobertura,
        motivos_cobertura=["motivo de cobertura sintético"] if cobertura == "incompleta" else [],
        contrato_principal_presente=True,
    )


def _oraculo(estados, cobertura: str, calculada: bool, confianca: str | None, ligadas: dict) -> tuple[bool, bool]:
    motivos = 0
    pendencia = False
    for campo, estado in zip(CAMPOS, estados):
        if estado == "conflito":
            motivos += 1
        elif estado == "indeterminado":
            pendencia = True
        elif estado == "confirmado":
            if campo == "vigencia" and calculada:
                motivos += 1
            elif cobertura == "incompleta":
                motivos += 1
            elif not ligadas[CHAVE[campo]]:
                motivos += 1
    if pendencia:
        motivos += 1
    if confianca == "baixa":
        motivos += 1
    return motivos > 0, pendencia


def _combinacoes_de_chaves():
    for valores in itertools.product((False, True), repeat=len(CHAVES)):
        yield dict(zip(CHAVES, valores))


def test_oraculo_de_todas_as_combinacoes_bate_com_a_regra():
    configuracoes = [(ligadas, Settings(_env_file=None, **ligadas)) for ligadas in _combinacoes_de_chaves()]
    casos = 0
    for estados in itertools.product(STATUS, repeat=len(CAMPOS)):
        for cobertura, calculada, confianca in itertools.product(
                ("completa", "incompleta"), (False, True), (None, "alta", "baixa")):
            cons = _consolidado(estados, cobertura, calculada)
            for ligadas, settings in configuracoes:
                esperado = _oraculo(estados, cobertura, calculada, confianca, ligadas)
                precisa, pendencia, motivos = regra_revisao(cons, settings, confianca=confianca)
                assert (precisa, pendencia) == esperado, (estados, cobertura, calculada, confianca, ligadas)
                assert precisa == bool(motivos), (estados, cobertura, ligadas)
                assert pendencia is False or precisa is True
                assert ("pendência de documentação" in motivos) == pendencia
                casos += 1
    assert casos == 256 * 2 * 2 * 3 * 16


def test_chaves_desligadas_nada_confirmado_conflito_ou_indeterminado_sai_sem_revisao():
    desligadas = Settings(_env_file=None)
    for estados in itertools.product(STATUS, repeat=len(CAMPOS)):
        if not any(e in ("confirmado", "conflito", "indeterminado") for e in estados):
            continue
        for cobertura, calculada in itertools.product(("completa", "incompleta"), (False, True)):
            precisa, _, _ = regra_revisao(_consolidado(estados, cobertura, calculada), desligadas)
            assert precisa is True, (estados, cobertura, calculada)


def test_chaves_desligadas_cobertura_incompleta_com_campo_lido_pede_revisao():
    desligadas = Settings(_env_file=None)
    for estados in itertools.product(STATUS, repeat=len(CAMPOS)):
        if all(e == "ausente" for e in estados):
            continue
        precisa, _, _ = regra_revisao(_consolidado(estados, "incompleta", False), desligadas)
        assert precisa is True, estados


def test_confirmado_com_cobertura_incompleta_nunca_sai_mesmo_com_todas_ligadas():
    ligadas = Settings(_env_file=None, **TODAS_LIGADAS)
    for estados in itertools.product(("confirmado", "ausente"), repeat=len(CAMPOS)):
        if "confirmado" not in estados:
            continue
        precisa, _, motivos = regra_revisao(_consolidado(estados, "incompleta", False), ligadas)
        assert precisa is True
        for nome, estado in zip(("indice", "confidencialidade", "lgpd", "vigencia"), estados):
            if estado == "confirmado":
                assert f"{nome}: cobertura de leitura incompleta" in motivos


def test_incompleta_sem_nenhum_campo_nao_ausente_documentado():
    desligadas = Settings(_env_file=None)
    precisa, pendencia, motivos = regra_revisao(_consolidado(("ausente",) * 4, "incompleta", False), desligadas)
    assert (precisa, pendencia, motivos) == (False, False, [])


def test_vigencia_calculada_nunca_sai_com_chaves_ligadas():
    ligadas = Settings(_env_file=None, **TODAS_LIGADAS)
    precisa, _, motivos = regra_revisao(
        _consolidado(("confirmado", "confirmado", "confirmado", "confirmado"), "completa", True), ligadas)
    assert precisa is True and motivos == ["vigencia: data calculada a partir de prazo"]


def test_variaveis_de_ambiente_ligam_cada_chave(monkeypatch):
    for chave_env, campo in (("AUTO_CONFIRMAR_INDICE", "auto_confirmar_indice"),
                             ("AUTO_CONFIRMAR_CONFIDENCIALIDADE", "auto_confirmar_confidencialidade"),
                             ("AUTO_CONFIRMAR_LGPD", "auto_confirmar_lgpd"),
                             ("AUTO_CONFIRMAR_VIGENCIA", "auto_confirmar_vigencia")):
        monkeypatch.setenv(chave_env, "true")
        assert getattr(Settings(_env_file=None), campo) is True, chave_env
        monkeypatch.delenv(chave_env)
        assert getattr(Settings(_env_file=None), campo) is False, chave_env


def test_variavel_invalida_de_auto_confirmacao_nao_passa(monkeypatch):
    monkeypatch.setenv("AUTO_CONFIRMAR_LGPD", "talvez")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_documentacao_cita_as_quatro_chaves():
    raiz = Path(__file__).resolve().parents[2]
    exemplo = (raiz / ".env.example").read_text(encoding="utf-8")
    readme = (raiz / "README.md").read_text(encoding="utf-8")
    for chave in ("AUTO_CONFIRMAR_INDICE", "AUTO_CONFIRMAR_CONFIDENCIALIDADE", "AUTO_CONFIRMAR_LGPD",
                  "AUTO_CONFIRMAR_VIGENCIA"):
        linha = next(ln for ln in exemplo.splitlines() if chave in ln)
        assert linha.lstrip().startswith("#"), f"{chave} deveria estar comentada no .env.example"
        assert chave in readme


def _anexo(nome: str, texto: str, **campos) -> dict:
    return {"attached_document_id": None, "file_name": nome, "data": None, "texto": texto, "texto_status": "ok",
            "leitura_origem": "nativo", **campos}


def _pagina(texto: str) -> str:
    return "--- Página 1 (texto nativo) ---\n" + texto


def _achado_reajuste(trecho: str, indice: str = "IPCA") -> dict:
    return {"indice": indice, "papel": "principal", "periodicidade": "anual", "documento": "D1", "pagina": 1,
            "trecho": trecho}


def _resposta(reajuste=(), confidencialidade=(), lgpd=(), vigencia=(), documentos=None, confianca="alta") -> str:
    documentos = documentos or [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None}]
    return json.dumps({
        "documentos": documentos,
        "reajuste": {"achados": list(reajuste), "sem_reajuste": None},
        "confidencialidade": {"achados": list(confidencialidade)},
        "lgpd": {"achados": list(lgpd)},
        "vigencia": {"achados": list(vigencia)},
        "resumo": "Resumo sintético para o teste.", "confianca": confianca, "observacoes": None,
    }, ensure_ascii=False)


def _trecho_d1(trecho: str) -> dict:
    return {"documento": "D1", "pagina": 1, "trecho": trecho}


def _vigencia_data_fim(trecho: str = VIGENCIA) -> dict:
    return {"tipo": "data_fim", "data_fim": "2027-08-31", "prazo_meses": None, "inicio_referencia": None,
            "documento": "D1", "pagina": 1, "trecho": trecho}


def _vigencia_prazo(trecho: str = PRAZO) -> dict:
    return {"tipo": "prazo_meses", "data_fim": None, "prazo_meses": 24, "inicio_referencia": None,
            "documento": "D1", "pagina": 1, "trecho": trecho}


def _pos(texto_resposta: str, anexos: list[dict], settings: Settings, contrato: dict | None = None):
    contrato = contrato or CONTRATO
    _, _, mapa = montar_mensagem(contrato, anexos, 100_000, codigo="ab12")
    resp = validar_resposta_v2(texto_resposta)
    return pos_processar(resp, contrato, anexos, mapa, settings)


def _principal(texto: str, **campos) -> dict:
    return _anexo("principal-sintetico.pdf", _pagina(texto), categoria="principal", versao_contrato=1,
                  hash_sha256="h-principal", **campos)


SEM_CHAVES = Settings(_env_file=None)
COM_CHAVES = Settings(_env_file=None, **TODAS_LIGADAS)


def test_controle_todos_confirmados_com_cobertura_completa_e_chaves_ligadas_sai_sem_revisao():
    texto = " ".join((TRECHO_IPCA, SIGILO, LGPD, VIGENCIA))
    dados, avisos = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)],
                                   confidencialidade=[_trecho_d1(SIGILO)], lgpd=[_trecho_d1(LGPD)],
                                   vigencia=[_vigencia_data_fim()]),
                         [_principal(texto)], COM_CHAVES)
    assert dados["status_indice"] == dados["status_lgpd"] == "confirmado"
    assert dados["precisa_revisao"] is False and dados["pendencia_documentacao"] is False
    assert dados["motivos_revisao"] == []
    assert avisos == []


def test_todos_confirmados_com_chaves_desligadas_pedem_revisao_pelo_pipeline():
    texto = " ".join((TRECHO_IPCA, SIGILO, LGPD, VIGENCIA))
    dados, _ = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)], confidencialidade=[_trecho_d1(SIGILO)],
                              lgpd=[_trecho_d1(LGPD)], vigencia=[_vigencia_data_fim()]),
                    [_principal(texto)], SEM_CHAVES)
    assert dados["precisa_revisao"] is True
    assert dados["motivos_revisao"] == [
        "indice: confirmação automática desligada", "confidencialidade: confirmação automática desligada",
        "lgpd: confirmação automática desligada", "vigencia: confirmação automática desligada",
    ]


def test_nada_encontrado_com_cobertura_completa_nao_pede_revisao_mesmo_sem_chaves():
    dados, avisos = _pos(_resposta(), [_principal(NEUTRO)], SEM_CHAVES)
    assert dados["status_indice"] == dados["status_confidencialidade"] == "ausente"
    assert dados["status_lgpd"] == dados["status_vigencia"] == "ausente"
    assert dados["precisa_revisao"] is False and dados["pendencia_documentacao"] is False
    assert avisos == []


def test_vigencia_calculada_por_prazo_pede_revisao_com_todas_ligadas():
    dados, _ = _pos(_resposta(vigencia=[_vigencia_prazo()]), [_principal(PRAZO)], COM_CHAVES)
    assert dados["status_vigencia"] == "confirmado"
    assert dados["precisa_revisao"] is True
    assert dados["motivos_revisao"] == ["vigencia: data calculada a partir de prazo"]


def test_trecho_nao_verificado_vira_conflito_e_pede_revisao_com_todas_ligadas():
    dados, _ = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_INVENTADO)]),
                    [_principal(NEUTRO)], COM_CHAVES)
    assert dados["status_indice"] == "conflito" and dados["precisa_revisao"] is True
    assert dados["motivos_revisao"] == ["indice: evidência não conferida no texto (D1 p.1)"]


def test_sem_principal_com_chaves_ligadas_o_confirmado_continua_em_revisao():
    proposta = _anexo("proposta-sintetica.pdf", _pagina(TRECHO_IPCA), categoria=None, hash_sha256="h-prop")
    dados, _ = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)],
                              documentos=[{"id": "D1", "tipo": "proposta", "data_documento": None,
                                           "numero_aditivo": None}]),
                    [proposta], COM_CHAVES)
    assert dados["cobertura"] == "incompleta"
    assert dados["status_indice"] == "confirmado"
    assert dados["precisa_revisao"] is True
    motivos = dados["motivos_revisao"]
    assert "indice: cobertura de leitura incompleta" in motivos
    assert "contrato principal não anexado" in motivos


def test_anexo_nao_lido_com_chaves_ligadas_gera_pendencia_e_revisao():
    ilegivel = _anexo("digitalizado-sintetico.pdf", "", texto_status="ilegivel_precisa_ocr", categoria=None,
                      hash_sha256="h-ilegivel")
    dados, _ = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)], confidencialidade=[_trecho_d1(SIGILO)],
                              vigencia=[_vigencia_data_fim()]),
                    [_principal(" ".join((TRECHO_IPCA, SIGILO, VIGENCIA))), ilegivel], COM_CHAVES)
    assert dados["cobertura"] == "incompleta"
    assert dados["status_lgpd"] == "indeterminado"
    assert dados["precisa_revisao"] is True and dados["pendencia_documentacao"] is True
    motivos = dados["motivos_revisao"]
    assert "pendência de documentação" in motivos
    assert "1 documento não lido" in motivos
    assert "indice: cobertura de leitura incompleta" in motivos
    assert not any(m.startswith("lgpd:") for m in motivos)


def test_principal_atual_nao_baixado_bloqueia_confirmacao_mesmo_com_chaves_ligadas():
    contrato = dict(CONTRATO, principal_atual_versao=2, principal_atual_lido=False)
    anterior = _principal(" ".join((TRECHO_IPCA, SIGILO)))
    dados, _ = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)], confidencialidade=[_trecho_d1(SIGILO)]),
                    [anterior], COM_CHAVES, contrato=contrato)
    assert dados["status_indice"] == "indeterminado"
    assert dados["pendencia_documentacao"] is True and dados["precisa_revisao"] is True


def test_resposta_com_confianca_baixa_pede_revisao_mesmo_com_tudo_ligado():
    dados, _ = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)], confianca="baixa"),
                    [_principal(TRECHO_IPCA + " " + SIGILO)], COM_CHAVES)
    assert dados["precisa_revisao"] is True
    assert "confiança baixa da IA" in dados["motivos_revisao"]


def test_sem_texto_legivel_nao_chama_ia_e_grava_pendencia(monkeypatch, settings):
    chamadas = []
    monkeypatch.setattr(modulo, "get_settings", lambda: SEM_CHAVES)
    monkeypatch.setattr(modulo, "_chamar_modelo", lambda *a, **k: chamadas.append(1) or ("{}", "falso"))
    anexos = [_anexo("imagem-sintetica.png", "", texto_status="imagem_precisa_ocr", categoria=None)]

    r = analisar_contrato(CONTRATO, anexos)

    assert chamadas == []
    assert r["ia_chamada"] is False and r["precisa_revisao"] is True and r["pendencia_documentacao"] is True
    assert r["motivos_revisao"] == [MOTIVO_SEM_TEXTO]


@pytest.fixture
def motor_falso(monkeypatch, settings):
    class Falso:
        def __init__(self):
            self.texto = "{}"
            self.chamadas = 0

        def __call__(self, sistema, mensagens, cfg):
            self.chamadas += 1
            return self.texto, "falso:teste"

    falso = Falso()
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False, oracle_mock=True,
                       claude_config_dir=str(settings.claude_config_path), ocr_confianca_minima=70.0)
    monkeypatch.setattr(modulo, "get_settings", lambda: ajustes)
    monkeypatch.setattr(job, "get_settings", lambda: ajustes)
    monkeypatch.setattr(modulo, "_chamar_modelo", falso)
    return falso


def _contrato(agreement_id: int, numero: str, com_anexo: bool, anexos: list[dict] | None = None) -> None:
    with sessao() as s:
        s.add(Contrato(agreement_header_id=agreement_id, agreement_number=numero, start_date="2025-01-01",
                       end_date="2027-08-31", has_attachments=com_anexo))
        s.flush()
        for i, anexo in enumerate(anexos or []):
            s.add(Anexo(attached_document_id=agreement_id * 10 + i, agreement_header_id=agreement_id,
                        file_name=anexo["file_name"], download_status="baixado", texto_status=anexo["texto_status"],
                        texto_extraido=anexo.get("texto"), oracle_creation_date="2025-01-10",
                        categoria=anexo.get("categoria"), versao_contrato=anexo.get("versao_contrato"),
                        tipo_real="pdf", leitura_origem="nativo", hash_sha256=f"h-{agreement_id}-{i}"))


def _rodar(motor: "object", agreement_id: int, texto_resposta: str) -> Analise:
    motor.texto = texto_resposta
    job.analisar_e_gravar(agreement_id)
    with sessao() as s:
        return s.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).one()


@pytest.fixture
def cliente(settings):
    from app.main import app

    return cliente_http(app)


def _numeros(cliente, **params) -> set[str]:
    return {c["agreement_number"] for c in cliente.get("/api/contratos", params=params).json()["itens"]}


@pytest.fixture
def carteira_revisao(settings, motor_falso):
    texto_a = " ".join((TRECHO_IPCA, SIGILO, LGPD, VIGENCIA))
    _contrato(9201, "T19T-9201", True, [{"file_name": "a.pdf", "texto_status": "ok", "texto": _pagina(texto_a),
                                         "categoria": "principal", "versao_contrato": 1}])
    _contrato(9202, "T19T-9202", True, [{"file_name": "b.pdf", "texto_status": "ok", "texto": _pagina(NEUTRO),
                                         "categoria": "principal", "versao_contrato": 1}])
    _contrato(9203, "T19T-9203", True, [
        {"file_name": "c.pdf", "texto_status": "ok", "texto": _pagina(TRECHO_IPCA + " " + SIGILO),
         "categoria": "principal", "versao_contrato": 1},
        {"file_name": "d.pdf", "texto_status": "ilegivel_precisa_ocr", "texto": None},
    ])
    _contrato(9204, "T19T-9204", False)

    _rodar(motor_falso, 9201, _resposta(
        reajuste=[_achado_reajuste(TRECHO_IPCA)], confidencialidade=[_trecho_d1(SIGILO)],
        lgpd=[_trecho_d1(LGPD)], vigencia=[_vigencia_data_fim()]))
    _rodar(motor_falso, 9202, _resposta())
    _rodar(motor_falso, 9203, _resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)],
                                        confidencialidade=[_trecho_d1(SIGILO)]))
    _rodar(motor_falso, 9204, "{}")


def test_api_nao_lista_sem_revisao_nenhum_campo_confirmado_ou_pendente(carteira_revisao, cliente):
    assert _numeros(cliente, precisa_revisao="false") == {"T19T-9202"}
    assert _numeros(cliente, precisa_revisao="false", status_indice="confirmado") == set()
    assert _numeros(cliente, precisa_revisao="false", status_vigencia="confirmado") == set()
    assert _numeros(cliente, precisa_revisao="false", pendencia_documentacao="true") == set()


def test_api_pendencia_e_status_pelo_pipeline(carteira_revisao, cliente):
    assert _numeros(cliente, pendencia_documentacao="true") == {"T19T-9203", "T19T-9204"}
    assert _numeros(cliente, status_confidencialidade="confirmado") == {"T19T-9201", "T19T-9203"}
    assert _numeros(cliente, status_indice="confirmado") == {"T19T-9201", "T19T-9203"}
    assert _numeros(cliente, status_lgpd="indeterminado") == {"T19T-9203"}


def test_dashboard_conta_certo_pelo_pipeline(carteira_revisao, cliente):
    cards = cliente.get("/api/dashboard").json()["cards"]

    assert cards["analisados"] == 3
    assert cards["pendencia_documentacao"] == 2
    assert cards["precisam_revisao"] == 3
    assert cards["conflitos"] == 0


def test_detalhe_do_contrato_com_pendencia_traz_motivos(carteira_revisao, cliente):
    analise = cliente.get("/api/contratos/9203").json()["analise"]

    assert analise["precisa_revisao"] is True and analise["pendencia_documentacao"] is True
    assert "pendência de documentação" in analise["motivos_revisao"]
    assert "1 documento não lido" in analise["motivos_revisao"]


def test_motivos_nao_levam_trecho_nem_aparecem_no_log(settings, motor_falso, caplog):
    caplog.set_level(logging.DEBUG)
    _contrato(9205, "T19T-9205", True, [{"file_name": "e.pdf", "texto_status": "ok",
                                         "texto": _pagina(NEUTRO + " " + SIGILO),
                                         "categoria": "principal", "versao_contrato": 1}])

    a = _rodar(motor_falso, 9205, _resposta(reajuste=[_achado_reajuste(TRECHO_INVENTADO)],
                                            confidencialidade=[_trecho_d1(SIGILO)]))

    assert a.status_indice == "conflito" and a.precisa_revisao is True
    for campo in (a.motivos_revisao, a.avisos, a.resultado_v2, a.evidencias, caplog.text):
        assert campo is None or SENTINELA not in campo
    assert SENTINELA not in caplog.text
    assert not any(SENTINELA in m for m in json.loads(a.motivos_revisao))


def test_filtros_novos_rejeitam_valor_invalido(carteira_revisao, cliente):
    assert cliente.get("/api/contratos", params={"pendencia_documentacao": "talvez"}).status_code == 422
    assert cliente.get("/api/contratos", params={"status_lgpd": "Confirmado"}).status_code == 422


def test_migracao_recria_colunas_novas_de_banco_antigo(settings):
    db = settings.db_file_path
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE analises DROP COLUMN pendencia_documentacao")
    con.execute("ALTER TABLE analises DROP COLUMN motivos_revisao")
    con.commit()
    con.close()

    init_db(db)

    con = sqlite3.connect(db)
    try:
        colunas = {linha[1] for linha in con.execute("PRAGMA table_info(analises)")}
    finally:
        con.close()
    assert {"pendencia_documentacao", "motivos_revisao"} <= colunas


def test_analise_antiga_sem_colunas_de_revisao_continua_legivel(settings, cliente):
    with sessao() as s:
        s.add(Contrato(agreement_header_id=9301, agreement_number="T19T-OLD", start_date="2025-01-01",
                       end_date="2027-08-31", has_attachments=True))
        s.flush()
        s.add(Analise(agreement_header_id=9301, analisado_em=agora_utc(), indice_reajuste="IPCA",
                      precisa_revisao=True, motivos_revisao="não é JSON"))

    detalhe = cliente.get("/api/contratos/9301").json()["analise"]

    assert detalhe["precisa_revisao"] is True
    assert detalhe["pendencia_documentacao"] is None and detalhe["motivos_revisao"] is None
    assert "T19T-OLD" in _numeros(cliente, precisa_revisao="true")
    assert "T19T-OLD" in _numeros(cliente, pendencia_documentacao="false")
    assert "T19T-OLD" not in _numeros(cliente, pendencia_documentacao="true")


@pytest.mark.parametrize("status", ["nao_suportado", "erro", "vazio_precisa_ocr", "parcial"])
def test_anexo_nao_lido_ou_parcial_tira_a_cobertura_mesmo_com_chaves_ligadas(status):
    extra = _anexo("outro-sintetico.pdf", _pagina(NEUTRO) if status == "parcial" else "", texto_status=status,
                   categoria=None, hash_sha256="h-outro")
    dados, _ = _pos(_resposta(reajuste=[_achado_reajuste(TRECHO_IPCA)]),
                    [_principal(TRECHO_IPCA), extra], COM_CHAVES)
    assert dados["cobertura"] == "incompleta", status
    assert dados["precisa_revisao"] is True, status
    assert "indice: cobertura de leitura incompleta" in dados["motivos_revisao"], status
