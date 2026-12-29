import json
import subprocess
from types import SimpleNamespace

import pytest

from app.ai import analisar as modulo
from app.ai.analisar import ErroAnalise, analisar_contrato, cli_tem_json_schema
from app.ai.esquema import ESQUEMA_V2, validar_contexto, validar_resposta_v2
from app.ai.prompt import INSTRUCOES, montar_mensagem
from app.config import Settings, get_settings

TEXTO_SEGREDO = "CLAUSULA-SECRETA-X14-NAO-PODE-IR-PARA-LOG"

CONTRATO = {
    "agreement_header_id": 1, "agreement_number": "C-1", "supplier": "Fornecedor X",
    "procurement_bu": "BU", "description": "Serviços", "start_date": "2025-01-01", "end_date": "2026-12-10",
}
ANEXOS = [
    {"file_name": "aditivo.pdf", "data": "2026-01-01", "texto_status": "ok",
     "texto": "Fica prorrogada a vigência até 10/12/2026. " + TEXTO_SEGREDO},
    {"file_name": "contrato.pdf", "data": "2025-01-01", "texto_status": "ok",
     "texto": "Os preços serão reajustados anualmente pela variação do IPCA/IBGE. "
              "As partes manterão sigilo sobre as informações. Cumprirão a Lei 13.709/2018 (LGPD)."},
]
RESPOSTA_OK = {
    "documentos": [{"id": "D1", "tipo": "aditivo", "data_documento": "2026-01-01", "numero_aditivo": "1"},
                   {"id": "D2", "tipo": "contrato", "data_documento": "2025-01-01", "numero_aditivo": None}],
    "reajuste": {"achados": [{"indice": "IPCA", "papel": "principal", "periodicidade": "anual", "documento": "D2",
                              "pagina": 1, "trecho": "Os preços serão reajustados anualmente pela variação do IPCA/IBGE."}],
                 "sem_reajuste": None},
    "confidencialidade": {"achados": [{"documento": "D2", "pagina": 1,
                                       "trecho": "As partes manterão sigilo sobre as informações."}]},
    "lgpd": {"achados": [{"documento": "D2", "pagina": 1, "trecho": "Cumprirão a Lei 13.709/2018 (LGPD)."}]},
    "vigencia": {"achados": [{"tipo": "data_fim", "data_fim": "2026-12-10", "prazo_meses": None,
                              "inicio_referencia": None, "documento": "D1", "pagina": 1,
                              "trecho": "Fica prorrogada a vigência até 10/12/2026."}]},
    "resumo": "Prestação de serviços.",
    "confianca": "alta",
    "observacoes": None,
}


def texto(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)


@pytest.fixture
def ia(monkeypatch, tmp_path):
    def aplicar(**valores):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-login"))
        monkeypatch.setenv("AI_MOCK_ATRASO", "0")
        for k, v in valores.items():
            monkeypatch.setenv(k.upper(), str(v))
        get_settings.cache_clear()
        cli_tem_json_schema.cache_clear()
        return get_settings()

    yield aplicar
    get_settings.cache_clear()
    cli_tem_json_schema.cache_clear()


class FakeCli:
    def __init__(self, *saidas, ajuda="", erro_ajuda=None):
        self.saidas = list(saidas)
        self.ajuda = ajuda
        self.erro_ajuda = erro_ajuda
        self.chamadas = []
        self.pedidos_de_ajuda = 0

    def __call__(self, cmd, **kw):
        if cmd[1:] == ["--help"]:
            self.pedidos_de_ajuda += 1
            if self.erro_ajuda is not None:
                raise self.erro_ajuda
            return SimpleNamespace(stdout=self.ajuda, stderr="", returncode=0)
        self.chamadas.append({"cmd": cmd, **kw})
        return SimpleNamespace(stdout=self.saidas.pop(0), stderr="", returncode=0)


def envelope(resultado: str, **extra) -> str:
    e = {"type": "result", "subtype": "success", "is_error": False, "result": resultado,
         "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 10}}}
    e.update(extra)
    return json.dumps(e)


AJUDA_COM_SCHEMA = "Usage: claude [options]\n  --json-schema <schema>  Saída estruturada (JSON Schema)\n"
AJUDA_SEM_SCHEMA = "Usage: claude [options]\n  --model <modelo>\n"


def test_cli_usa_json_schema_quando_anunciado(ia, monkeypatch):
    ia(ai_mode="cli")
    fake = FakeCli(envelope("", structured_output=RESPOSTA_OK), ajuda=AJUDA_COM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)

    r = analisar_contrato(CONTRATO, ANEXOS)

    cmd = fake.chamadas[0]["cmd"]
    assert "--json-schema" in cmd
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == ESQUEMA_V2
    assert r["indice_reajuste"] == "IPCA" and r["precisa_revisao"] is True
    assert json.loads(r["raw_json"]) == RESPOSTA_OK
    assert r["prompt_versao"] == "2.1"


def test_cli_sem_json_schema_usa_caminho_antigo(ia, monkeypatch):
    ia(ai_mode="cli")
    fake = FakeCli(envelope(texto(RESPOSTA_OK), structured_output={"ignorado": True}), ajuda=AJUDA_SEM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)

    r = analisar_contrato(CONTRATO, ANEXOS)

    assert "--json-schema" not in fake.chamadas[0]["cmd"]
    assert r["indice_reajuste"] == "IPCA"


def test_cli_json_schema_sem_structured_output_cai_no_result(ia, monkeypatch):
    ia(ai_mode="cli")
    fake = FakeCli(envelope(texto(RESPOSTA_OK)), ajuda=AJUDA_COM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)

    r = analisar_contrato(CONTRATO, ANEXOS)

    assert "--json-schema" in fake.chamadas[0]["cmd"]
    assert r["indice_reajuste"] == "IPCA" and json.loads(r["raw_json"]) == RESPOSTA_OK


@pytest.mark.parametrize("erro", [subprocess.TimeoutExpired("claude", 15), OSError("sem permissão")])
def test_cli_help_falha_nao_derruba(ia, monkeypatch, erro):
    ia(ai_mode="cli")
    fake = FakeCli(envelope(texto(RESPOSTA_OK)), erro_ajuda=erro)
    monkeypatch.setattr(subprocess, "run", fake)

    assert cli_tem_json_schema("claude") is False
    r = analisar_contrato(CONTRATO, ANEXOS)

    assert "--json-schema" not in fake.chamadas[0]["cmd"]
    assert r["indice_reajuste"] == "IPCA"


def test_cli_help_so_e_perguntado_uma_vez_por_processo(ia, monkeypatch):
    ia(ai_mode="cli")
    fake = FakeCli(envelope(texto(RESPOSTA_OK)), envelope(texto(RESPOSTA_OK)), ajuda=AJUDA_COM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)
    analisar_contrato(CONTRATO, ANEXOS)
    analisar_contrato(CONTRATO, ANEXOS)
    assert fake.pedidos_de_ajuda == 1 and len(fake.chamadas) == 2


def test_cli_resposta_com_contexto_invalido_faz_retry(ia, monkeypatch):
    ia(ai_mode="cli")
    errada = json.loads(json.dumps(RESPOSTA_OK))
    errada["reajuste"]["achados"][0]["documento"] = "D9"
    fake = FakeCli(envelope(texto(errada)), envelope(texto(RESPOSTA_OK)), ajuda=AJUDA_COM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)

    r = analisar_contrato(CONTRATO, ANEXOS)

    assert len(fake.chamadas) == 2
    segundo = fake.chamadas[1]["input"]
    assert "SUA RESPOSTA ANTERIOR" in segundo and "reajuste.achados[0].documento: D9 não existe" in segundo
    assert any("pedida correção" in a for a in r["avisos"]) and r["indice_reajuste"] == "IPCA"


def test_cli_envelope_sem_resultado_vira_erro(ia, monkeypatch):
    ia(ai_mode="cli")
    fake = FakeCli(json.dumps({"type": "result", "subtype": "success", "is_error": False}), ajuda=AJUDA_SEM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(ErroAnalise, match="sem o campo 'result'"):
        analisar_contrato(CONTRATO, ANEXOS)


class FakeAnthropic:
    def __init__(self, *textos, stop_reason="end_turn"):
        self.textos = list(textos)
        self.chamadas = []
        self.stop_reason = stop_reason
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.chamadas.append(kw)
        return SimpleNamespace(
            content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=self.textos.pop(0))],
            stop_reason=self.stop_reason, model=kw["model"],
        )


def test_api_manda_output_config_e_le_texto(ia, monkeypatch):
    ia(ai_mode="api", anthropic_api_key="sk-teste")
    fake = FakeAnthropic(texto(RESPOSTA_OK))
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda s: fake)

    r = analisar_contrato(CONTRATO, ANEXOS)

    kw = fake.chamadas[0]
    assert kw["output_config"] == {"format": {"type": "json_schema", "schema": ESQUEMA_V2}}
    assert "tool_choice" not in kw and "tools" not in kw
    assert kw["system"] == INSTRUCOES
    assert r["indice_reajuste"] == "IPCA" and r["modelo_usado"] == "api:claude-sonnet-5-5"


def test_api_max_tokens_vira_erro(ia, monkeypatch):
    ia(ai_mode="api", anthropic_api_key="sk-teste")
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic",
                        lambda s: FakeAnthropic(texto(RESPOSTA_OK), stop_reason="max_tokens"))
    with pytest.raises(ErroAnalise, match="AI_MAX_TOKENS"):
        analisar_contrato(CONTRATO, ANEXOS)


def test_api_resposta_com_contexto_invalido_faz_retry(ia, monkeypatch):
    ia(ai_mode="api", anthropic_api_key="sk-teste")
    errada = json.loads(json.dumps(RESPOSTA_OK))
    errada["vigencia"]["achados"][0]["pagina"] = 7
    fake = FakeAnthropic(texto(errada), texto(RESPOSTA_OK))
    monkeypatch.setattr(modulo, "_criar_cliente_anthropic", lambda s: fake)

    r = analisar_contrato(CONTRATO, ANEXOS)

    assert len(fake.chamadas) == 2
    assert [m["role"] for m in fake.chamadas[1]["messages"]] == ["user", "assistant", "user"]
    assert any("página 7 não foi enviada para D1" in a for a in r["avisos"])


def test_mock_v2_aponta_documento_e_pagina():
    anexos = [
        {"file_name": "aditivo.pdf", "texto_status": "ok", "texto": "Texto sem índice algum."},
        {"file_name": "contrato.pdf", "texto_status": "ok",
         "texto": "--- Página 1 (texto nativo) ---\nCláusula de objeto sintética.\n\n"
                  "--- Página 2 (texto nativo) ---\nOs preços serão reajustados anualmente pelo IPCA."},
    ]
    msg, _, mapa = montar_mensagem(CONTRATO, anexos, 100_000, codigo="abc123")
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False)

    bruto, modelo = modulo._chamar_mock(INSTRUCOES, [{"role": "user", "content": msg}], ajustes)

    resp = validar_resposta_v2(bruto)
    validar_contexto(resp, {r: d.paginas for r, d in mapa.items()})
    achado = resp.reajuste.achados[0]
    assert (achado.indice, achado.documento, achado.pagina) == ("IPCA", "D2", 2)
    assert achado.trecho == "Os preços serão reajustados anualmente pelo IPCA."
    assert modelo == "mock:regras-simples"


def test_mock_separa_documentos_pelo_cabecalho_com_codigo():
    anexos = [
        {"file_name": "a.pdf", "texto_status": "ok", "texto": "Texto sem índice algum."},
        {"file_name": "b.pdf", "texto_status": "ok",
         "texto": "--- Página 1 (texto nativo) ---\nPrimeira sintética.\n\n"
                  "--- Página 2 (texto nativo) ---\nSegunda sintética."},
    ]
    msg, _, _ = montar_mensagem(CONTRATO, anexos, 100_000, codigo="ab12cd34")
    documentos = modulo._documentos_do_pedido(msg)
    assert [d[0] for d in documentos] == ["D1", "D2"]
    assert all(d[1].endswith("| código ab12cd34") for d in documentos), [d[1] for d in documentos]
    assert [pagina for pagina, _texto in documentos[1][3]] == [1, 2]


def test_mock_indices_ipca_e_familia_nao_se_confundem():
    anexos = [{"file_name": "c.pdf", "texto_status": "ok",
               "texto": "Reajuste pelo IPCA-E anualmente. Outro trecho sintético."}]
    msg, _, _ = montar_mensagem(CONTRATO, anexos, 100_000, codigo="abc123")
    ajustes = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False)
    bruto, _ = modulo._chamar_mock(INSTRUCOES, [{"role": "user", "content": msg}], ajustes)
    assert json.loads(bruto)["reajuste"]["achados"][0]["indice"] == "IPCA-E"


def test_mock_falha_simulada_vira_retry(ia, monkeypatch):
    ia(ai_mode="mock", ai_mock_falhas="true")
    anexos = [{"file_name": "c.pdf", "texto_status": "ok",
               "texto": "CLÁUSULA QUARTA - DO REAJUSTE. Reajuste anual pelo IGP-M/FGV. " * 20}]
    r = analisar_contrato(CONTRATO, anexos)
    assert r["indice_reajuste"] == "IGP-M"
    assert any("D99 não existe" in a for a in r["avisos"])
    assert any("pedida correção" in a for a in r["avisos"])


def test_trecho_no_documento_errado_gera_aviso():
    from app.ai.analisar import pos_processar

    msg, _, mapa = montar_mensagem(CONTRATO, ANEXOS, 100_000, codigo="abc123")
    resp = validar_resposta_v2(texto(RESPOSTA_OK))
    erro = json.loads(json.dumps(RESPOSTA_OK))
    erro["reajuste"]["achados"][0]["documento"] = "D1"
    _, avisos = pos_processar(validar_resposta_v2(texto(erro)), CONTRATO, ANEXOS, mapa)
    assert any(a == "reajuste.achados[0]: trecho citado em D1 p.1 está em D2 p.1" for a in avisos), avisos
    dados, avisos_ok = pos_processar(resp, CONTRATO, ANEXOS, mapa)
    assert avisos_ok == [] and dados["precisa_revisao"] is True


def test_aviso_nao_repete_o_texto_do_contrato():
    from app.ai.analisar import pos_processar

    msg, _, mapa = montar_mensagem(CONTRATO, ANEXOS, 100_000, codigo="abc123")
    erro = json.loads(json.dumps(RESPOSTA_OK))
    erro["reajuste"]["achados"][0]["trecho"] = "Texto inventado que não existe no contrato."
    _, avisos = pos_processar(validar_resposta_v2(texto(erro)), CONTRATO, ANEXOS, mapa)
    assert avisos and not any(TEXTO_SEGREDO in a for a in avisos)


def test_job_grava_campos_antigos_e_prompt_versao(settings, monkeypatch):
    from app.db import sessao
    from app.jobs.analise import analisar_e_gravar
    from app.models import Analise, Anexo, Contrato

    ia_mock = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, ai_mock_falhas=False,
                       oracle_mock=True, claude_config_dir=str(settings.claude_config_path))
    monkeypatch.setattr(modulo, "get_settings", lambda: ia_mock)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=1, agreement_number="C-1", end_date="2026-12-10", has_attachments=True))
        s.add(Anexo(attached_document_id=10, agreement_header_id=1, file_name="contrato.pdf",
                    download_status="baixado", texto_status="ok", texto_extraido=ANEXOS[1]["texto"],
                    oracle_creation_date="2025-01-01", categoria="contrato", versao_contrato=1,
                    tipo_real="pdf", leitura_origem="nativo", hash_sha256="h-sintetico"))

    analisar_e_gravar(1)

    with sessao() as s:
        a = s.query(Analise).one()
        assert a.prompt_versao == "2.1" and a.analisado_em is not None
        assert a.indice_reajuste == "IPCA" and a.tem_clausula_confidencialidade == "sim"
        assert a.menciona_lgpd is True and a.trecho_lgpd == "Cumprirão a Lei 13.709/2018 (LGPD)."
        assert a.data_fim_vigencia_pdf is None
        bruto = json.loads(a.raw_json)
        assert set(bruto) >= {"documentos", "reajuste", "confidencialidade", "lgpd", "vigencia", "resumo", "confianca"}
        assert TEXTO_SEGREDO not in (a.avisos or "")


def test_job_sem_ia_grava_prompt_versao_nulo(settings, monkeypatch):
    from app.db import sessao
    from app.jobs.analise import analisar_e_gravar
    from app.models import Analise, Anexo, Contrato

    ia_mock = Settings(_env_file=None, ai_mode="mock", ai_mock_atraso=0, oracle_mock=True,
                       claude_config_dir=str(settings.claude_config_path))
    monkeypatch.setattr(modulo, "get_settings", lambda: ia_mock)
    with sessao() as s:
        s.add(Contrato(agreement_header_id=2, agreement_number="C-2", has_attachments=True))
        s.add(Anexo(attached_document_id=20, agreement_header_id=2, file_name="foto.png",
                    download_status="baixado", texto_status="imagem_precisa_ocr", texto_extraido=""))

    analisar_e_gravar(2)

    with sessao() as s:
        a = s.query(Analise).one()
        assert a.prompt_versao is None and a.analisado_em is None and a.precisa_revisao is True
