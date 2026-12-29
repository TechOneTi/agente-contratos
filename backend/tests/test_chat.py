import json
import logging
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.ai import analisar, chat as chat_mod, limite
from app.ai.chat import (
    ESQUEMA_CHAT, INSTRUCOES_CARTEIRA, INSTRUCOES_CHAT, RespostaChatIA, Turno, contexto_carteira,
    contexto_contrato, montar_mensagens, responder,
)
from app.ai.limite import ErroLimiteUso
from app.config import get_settings
from app.db import init_db, sessao
from app.jobs.analise import MotorIndisponivel, verificar_motor
from app.models import Analise, Anexo, Contrato, agora_utc
from tests.conftest import cliente_http

VERIFICAR_MOTOR_REAL = verificar_motor

TEXTO_PRINCIPAL = (
    "--- Página 1 ---\n"
    "Cláusula 1. O objeto deste contrato é a prestação de serviços de limpeza predial.\n"
    "--- Página 2 ---\n"
    "Cláusula 5. Incide ISS de 5% sobre o valor da nota fiscal. Os preços serão reajustados anualmente pelo IPCA.\n"
)
TRECHO_EXISTENTE = "Incide ISS de 5% sobre o valor da nota fiscal."
TRECHO_INVENTADO = "Multa de cinquenta por cento sobre o valor total do contrato."

RESPOSTA_BASE = {
    "resposta": "O contrato trata de limpeza predial. **Imposto:** ISS de 5% (D1, p. 2).",
    "citacoes": [{"documento": "D1", "pagina": 2, "trecho": TRECHO_EXISTENTE}],
    "contratos": [],
    "encontrado": True,
}


def texto(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def resposta_com(documento="D1", pagina=2, trecho=TRECHO_EXISTENTE, resposta="Resposta de teste.") -> str:
    return texto({"resposta": resposta, "citacoes": [{"documento": documento, "pagina": pagina, "trecho": trecho}],
                  "contratos": [], "encontrado": True})


class Motor:
    def __init__(self, *respostas, modelo="fake:teste"):
        self.respostas = list(respostas)
        self.chamadas: list[dict] = []
        self.modelo = modelo

    def __call__(self, sistema, mensagens, settings):
        self.chamadas.append({"sistema": sistema, "mensagens": [dict(m) for m in mensagens]})
        resposta = self.respostas.pop(0) if len(self.respostas) > 1 else self.respostas[0]
        return resposta, self.modelo


class FakeCli:
    def __init__(self, *saidas, ajuda=""):
        self.saidas = list(saidas)
        self.ajuda = ajuda
        self.chamadas: list[dict] = []

    def __call__(self, cmd, **kw):
        if cmd[1:] == ["--help"]:
            return SimpleNamespace(stdout=self.ajuda, stderr="", returncode=0)
        self.chamadas.append({"cmd": cmd, **kw})
        return SimpleNamespace(stdout=self.saidas.pop(0), stderr="", returncode=0)


def envelope(resultado: str) -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": resultado,
                       "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 10}}})


AJUDA_COM_SCHEMA = "Usage: claude [options]\n  --json-schema <schema>  Saída estruturada (JSON Schema)\n"
AJUDA_SEM_SCHEMA = "Usage: claude [options]\n  --model <modelo>\n"


class FakeAnthropic:
    def __init__(self, *textos):
        self.textos = list(textos)
        self.chamadas: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.chamadas.append(kw)
        return SimpleNamespace(
            content=[SimpleNamespace(type="thinking", thinking=""),
                     SimpleNamespace(type="text", text=self.textos.pop(0))],
            stop_reason="end_turn", model=kw["model"],
        )


def semear_contratos():
    with sessao() as s:
        s.add(Contrato(agreement_header_id=101, agreement_number="CT-101", supplier="Fornecedor Alfa Ltda",
                       procurement_bu="BU Sul", status="ACTIVE", start_date="2025-07-01", end_date="2027-06-30",
                       amount=Decimal("1500.00"), currency="BRL", description="Prestação de serviços de limpeza",
                       origem="contrato"))
        s.add(Anexo(attached_document_id=9, agreement_header_id=101, file_name="contrato.pdf",
                    download_status="baixado", texto_status="ok", texto_extraido=TEXTO_PRINCIPAL,
                    categoria="principal", versao_contrato=1, hash_sha256="a" * 64, leitura_origem="nativo",
                    oracle_creation_date="2025-07-01"))
        s.flush()
        s.add(Analise(agreement_header_id=101, indice_reajuste="IPCA", periodicidade_reajuste="anual",
                      tem_clausula_confidencialidade="nao_encontrado", menciona_lgpd=False,
                      data_fim_vigencia_pdf="2027-06-30", resumo="Serviços de limpeza predial.", confianca="alta",
                      precisa_revisao=False, revisado_por_humano=False, analisado_em=agora_utc()))
        s.add(Contrato(agreement_header_id=102, agreement_number="CT-102", supplier="Fornecedor Beta S.A.",
                       procurement_bu="BU Norte", status="ACTIVE", start_date="2026-01-01", end_date="2026-12-31",
                       amount=Decimal("900.00"), currency="BRL", description="Locação de equipamentos",
                       origem="contrato"))


def semear_extras(n: int):
    with sessao() as s:
        for i in range(n):
            s.add(Contrato(agreement_header_id=500 + i, agreement_number=f"CT-5{i:02d}",
                           supplier=f"Fornecedor Extra {i}", status="ACTIVE", end_date="2027-01-01",
                           description="Serviço de manutenção predial com descrição longa para ocupar espaço " * 2,
                           origem="contrato"))


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setenv("PDF_DIR", str(tmp_path / "pdfs"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-login"))
    monkeypatch.setenv("AI_MODE", "cli")
    monkeypatch.setenv("ORACLE_MOCK", "false")
    monkeypatch.setenv("AI_MOCK_ATRASO", "0")
    get_settings.cache_clear()
    analisar.cli_tem_json_schema.cache_clear()
    init_db(tmp_path / "chat.db")
    semear_contratos()
    monkeypatch.setattr(chat_mod, "verificar_motor", lambda s: None)
    yield tmp_path
    get_settings.cache_clear()
    analisar.cli_tem_json_schema.cache_clear()


@pytest.fixture
def cliente(ambiente):
    from app.main import app

    return cliente_http(app)


def _linhas_do_bloco(contexto: str, tag: str) -> list[dict]:
    inicio = contexto.index(f"<{tag}-")
    corpo = contexto[inicio:].split("\n")[1:]
    return [json.loads(linha) for linha in corpo if linha.startswith("{")]


def test_contexto_contrato_tem_bloco_e_analise(ambiente):
    contexto, mapa, anexos, avisos = contexto_contrato(101, get_settings())

    codigo = contexto.split("<contrato-", 1)[1].split(">", 1)[0]
    assert f"<contrato-{codigo}>" in contexto and f"</contrato-{codigo}>" in contexto
    assert "[D1 p.1]" in contexto and "[D1 p.2]" in contexto
    assert mapa["D1"].paginas == {1, 2} and mapa["D1"].attached_document_id == 9
    linha_analise = next(linha for linha in contexto.split("\n") if linha.startswith("Resultado da análise"))
    analise = json.loads(linha_analise.split("): ", 1)[1])
    assert analise["indice_reajuste"] == "IPCA" and analise["data_fim_vigencia_pdf"] == "2027-06-30"
    assert not any(chave.startswith("trecho") for chave in analise)
    antes_do_bloco = contexto[: contexto.index(f"<contrato-{codigo}>")]
    assert "Responda somente com o JSON no formato combinado" not in contexto
    assert "Analise o contrato" not in antes_do_bloco
    assert avisos == []


def test_contexto_sem_anexo(ambiente, monkeypatch):
    sem_citacao = {"resposta": "Não encontrei isso nos documentos lidos.", "citacoes": [], "contratos": [],
                   "encontrado": False}
    motor = Motor(texto(sem_citacao))
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", motor)

    contexto, mapa, anexos, avisos = contexto_contrato(102, get_settings())
    assert mapa == {} and anexos == []
    assert "[Nenhum documento baixado.]" in contexto and "Dados do ERP" in contexto
    assert "Nenhum documento do contrato foi lido: a resposta usa só os dados do ERP." in avisos

    r = responder(102, "Do que trata?", [])
    assert "Nenhum documento do contrato foi lido: a resposta usa só os dados do ERP." in r["avisos"]
    assert len(motor.chamadas) == 1
    assert "[Nenhum documento baixado.]" in motor.chamadas[0]["mensagens"][0]["content"]


def test_contexto_carteira_linhas_e_corte(ambiente, monkeypatch):
    contexto, mapa, avisos = contexto_carteira(get_settings())
    linhas = _linhas_do_bloco(contexto, "carteira")
    assert {linha["id"] for linha in linhas} == {101, 102} and set(mapa) == {101, 102}
    por_id = {linha["id"]: linha for linha in linhas}
    assert por_id[101]["indice"] == "IPCA" and por_id[101]["fim_documento"] == "2027-06-30"
    assert por_id[101]["valor"] == "1500.00" and por_id[101]["moeda"] == "BRL"
    assert por_id[102]["indice"] == "nao_analisado" and por_id[102]["confidencialidade"] is None
    assert avisos == []
    assert [linha["numero"] for linha in linhas] == ["CT-101", "CT-102"]

    semear_extras(30)
    monkeypatch.setenv("AI_MAX_CARACTERES", "1000")
    get_settings.cache_clear()
    contexto, mapa, avisos = contexto_carteira(get_settings())
    enviadas = _linhas_do_bloco(contexto, "carteira")
    assert 0 < len(enviadas) < 32 and len(mapa) == len(enviadas)
    assert any("Carteira cortada" in aviso for aviso in avisos)


def test_montar_mensagens_ordem():
    historico = [Turno(papel="usuario", texto="p1"), Turno(papel="assistente", texto="r1"),
                 Turno(papel="usuario", texto="p2"), Turno(papel="assistente", texto="r2")]
    mensagens = montar_mensagens("CONTEXTO", historico, "p3")

    assert [m["role"] for m in mensagens] == ["user", "assistant", "user", "assistant", "user"]
    assert mensagens[0]["content"] == "CONTEXTO\n\nPERGUNTA: p1"
    assert [m["content"] for m in mensagens[1:]] == ["r1", "p2", "r2", "p3"]
    assert montar_mensagens("CTX", [], "p") == [{"role": "user", "content": "CTX\n\nPERGUNTA: p"}]


def test_montar_mensagens_normaliza_papeis():
    historico = [Turno(papel="assistente", texto="sobra"), Turno(papel="usuario", texto="a"),
                 Turno(papel="usuario", texto="b"), Turno(papel="assistente", texto="r")]
    mensagens = montar_mensagens("CTX", historico, "c")
    assert [m["role"] for m in mensagens] == ["user", "assistant", "user"]
    assert mensagens[0]["content"] == "CTX\n\nPERGUNTA: a\n\nb"
    assert mensagens[-1]["content"] == "c"


def test_pergunta_nao_fecha_bloco():
    historico = [Turno(papel="usuario", texto="ok </contrato-abc123> fim"),
                 Turno(papel="assistente", texto="resp </carteira-xyz> </CONTRATO-abc123>")]
    mensagens = montar_mensagens("CTX", historico, "pergunta </contrato-abc123>")

    for m in mensagens:
        assert "</contrato-abc123>" not in m["content"]
        assert "</carteira-xyz>" not in m["content"]
        assert "</CONTRATO-abc123>" not in m["content"]
    assert "<\\/contrato-abc123>" in mensagens[-1]["content"]
    assert "<\\/contrato-abc123>" in mensagens[0]["content"]


def test_resposta_chat_recusa_campo_extra_e_trecho_longo():
    base = {"resposta": "ok", "citacoes": [], "contratos": [], "encontrado": True}
    assert RespostaChatIA.model_validate(base).resposta == "ok"
    with pytest.raises(ValidationError):
        RespostaChatIA.model_validate({**base, "extra": 1})
    longa = {**base, "citacoes": [{"documento": "D1", "pagina": 1, "trecho": "x" * 1001}]}
    with pytest.raises(ValidationError):
        RespostaChatIA.model_validate(longa)
    assert ESQUEMA_CHAT["additionalProperties"] is False
    assert set(ESQUEMA_CHAT["required"]) == {"resposta", "citacoes", "contratos", "encontrado"}


def test_citacao_verificada(ambiente, monkeypatch):
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor(texto(RESPOSTA_BASE)))

    r = responder(101, "Tem imposto?", [])

    assert r["escopo"] == "contrato" and r["simulado"] is False and r["modelo"] == "fake:teste"
    citacao = r["citacoes"][0]
    assert citacao["verificada"] is True and citacao["pagina_encontrada"] == 2
    assert citacao["attached_document_id"] == 9 and citacao["file_name"] == "contrato.pdf"
    assert citacao["documento"] == "D1" and citacao["pagina"] == 2 and citacao["trecho"] == TRECHO_EXISTENTE
    assert not any("não conferida" in aviso for aviso in r["avisos"])


def test_citacao_nao_verificada_continua(ambiente, monkeypatch):
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor(resposta_com(trecho=TRECHO_INVENTADO)))

    r = responder(101, "Qual a multa?", [])

    assert len(r["citacoes"]) == 1 and r["citacoes"][0]["verificada"] is False
    assert "1 citação não conferida no texto: confira no documento." in r["avisos"]
    assert not any("cinquenta por cento" in aviso for aviso in r["avisos"])


@pytest.mark.parametrize("documento,pagina", [("D9", 1), ("D1", 99)])
def test_citacao_documento_inexistente_descartada(cliente, ambiente, monkeypatch, documento, pagina):
    motor = Motor(resposta_com(documento=documento, pagina=pagina))
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", motor)

    r = cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "Tem imposto?", "historico": []})

    assert r.status_code == 200
    corpo = r.json()
    assert corpo["citacoes"] == []
    assert "citação descartada: documento/página não enviado." in corpo["avisos"]
    assert TRECHO_EXISTENTE not in json.dumps(corpo["avisos"], ensure_ascii=False)
    assert len(motor.chamadas) == 2


def test_json_invalido_tenta_de_novo(cliente, ambiente, monkeypatch):
    motor = Motor("isto não é json", texto(RESPOSTA_BASE))
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", motor)

    r = cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "Do que trata?", "historico": []})

    assert r.status_code == 200 and r.json()["citacoes"][0]["verificada"] is True
    assert len(motor.chamadas) == 2
    assert motor.chamadas[1]["mensagens"][-2]["role"] == "assistant"
    assert motor.chamadas[1]["mensagens"][-1]["role"] == "user"


def test_json_invalido_duas_vezes_422(cliente, ambiente, monkeypatch):
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor("não é json", "ainda não é json"))

    r = cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "Do que trata?", "historico": []})

    assert r.status_code == 422
    assert "não é json" not in r.text


def test_limite_uso_429(cliente, ambiente, monkeypatch):
    retomar = datetime.now(timezone.utc) + timedelta(hours=2)

    def motor(sistema, mensagens, settings):
        raise ErroLimiteUso(retomar)

    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", motor)
    r = cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "Do que trata?", "historico": []})
    esperado = limite.hhmm_local(retomar, get_settings().fuso_horario)
    assert r.status_code == 429
    assert r.json()["detail"] == f"Limite de uso do Claude atingido. Tente de novo depois de {esperado}."

    def sem_horario(sistema, mensagens, settings):
        raise ErroLimiteUso(None)

    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", sem_horario)
    r = cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "Do que trata?", "historico": []})
    assert r.status_code == 429
    assert "Tente de novo em alguns minutos." in r.json()["detail"]


def test_contrato_inexistente_404(cliente, ambiente, monkeypatch):
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor(texto(RESPOSTA_BASE)))
    r = cliente.post("/api/chat", json={"agreement_header_id": 999, "pergunta": "Do que trata?", "historico": []})
    assert r.status_code == 404 and r.json()["detail"] == "Contrato não encontrado."


def test_motor_indisponivel_400(cliente, ambiente, monkeypatch):
    def indisponivel(settings):
        raise MotorIndisponivel("Claude não conectado. Conecte o Claude em Configurações.")

    monkeypatch.setattr(chat_mod, "verificar_motor", indisponivel)
    r = cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "Do que trata?", "historico": []})
    assert r.status_code == 400
    assert r.json()["detail"] == "Claude não conectado. Conecte o Claude em Configurações."


def test_validacao_corpo(cliente, ambiente, monkeypatch):
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor(texto(RESPOSTA_BASE)))
    url = "/api/chat"
    turno = {"papel": "usuario", "texto": "oi"}
    assert cliente.post(url, json={"agreement_header_id": 101, "pergunta": "   ", "historico": []}).status_code == 422
    assert cliente.post(url, json={"agreement_header_id": 101, "pergunta": "x" * 2001, "historico": []}).status_code == 422
    assert cliente.post(url, json={"agreement_header_id": 101, "pergunta": "ok",
                                   "historico": [turno] * 21}).status_code == 422
    assert cliente.post(url, json={"agreement_header_id": 101, "pergunta": "ok", "historico": [],
                                   "campo_extra": 1}).status_code == 422
    assert cliente.post(url, json={"agreement_header_id": 101, "pergunta": "ok",
                                   "historico": [{"papel": "outro", "texto": "x"}]}).status_code == 422
    assert cliente.post(url, json={"agreement_header_id": 101, "pergunta": "ok",
                                   "historico": [{"papel": "usuario", "texto": "x" * 8001}]}).status_code == 422
    assert cliente.post(url, json={"agreement_header_id": None, "pergunta": "ok", "historico": []}).status_code == 200


def test_carteira_contratos_desconhecidos_descartados(cliente, ambiente, monkeypatch):
    resposta = {"resposta": "Dois contratos.", "citacoes": [], "contratos": [101, 999, 101, 102],
                "encontrado": True}
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor(texto(resposta)))

    r = cliente.post("/api/chat", json={"agreement_header_id": None, "pergunta": "Quais contratos?",
                                        "historico": []})

    corpo = r.json()
    assert r.status_code == 200 and corpo["escopo"] == "carteira" and corpo["citacoes"] == []
    assert corpo["contratos"] == [
        {"agreement_header_id": 101, "agreement_number": "CT-101", "supplier": "Fornecedor Alfa Ltda"},
        {"agreement_header_id": 102, "agreement_number": "CT-102", "supplier": "Fornecedor Beta S.A."},
    ]


def test_mock_contrato_e_carteira(cliente, ambiente, monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    monkeypatch.setenv("ORACLE_MOCK", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(chat_mod, "verificar_motor", VERIFICAR_MOTOR_REAL)

    r = cliente.post("/api/chat", json={"agreement_header_id": 101,
                                        "pergunta": "Tem ISS sobre a nota fiscal?", "historico": []})
    corpo = r.json()
    assert r.status_code == 200 and corpo["simulado"] is True and corpo["escopo"] == "contrato"
    assert corpo["resposta"].startswith("[SIMULADO – sem IA real] Trecho mais relacionado:")
    assert corpo["citacoes"][0]["verificada"] is True
    assert corpo["citacoes"][0]["attached_document_id"] == 9
    assert corpo["citacoes"][0]["trecho"] == TRECHO_EXISTENTE

    r = cliente.post("/api/chat", json={"agreement_header_id": None, "pergunta": "Quantos contratos há?",
                                        "historico": []})
    corpo = r.json()
    assert r.status_code == 200 and corpo["simulado"] is True and corpo["escopo"] == "carteira"
    assert corpo["resposta"].startswith("[SIMULADO – sem IA real]")
    assert "2 contrato" in corpo["resposta"]
    assert {c["agreement_header_id"] for c in corpo["contratos"]} == {101, 102}


def test_log_sem_texto(cliente, ambiente, monkeypatch, caplog):
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor(resposta_com(resposta="RESPOSTA-SIGILOSA-X33")))
    caplog.set_level(logging.DEBUG)

    r = cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "PERGUNTA-SIGILOSA-X33",
                                        "historico": [{"papel": "usuario", "texto": "HISTORICO-SIGILOSO-X33"}]})

    assert r.status_code == 200
    registro = caplog.text
    assert "chat contrato=101 escopo=contrato" in registro
    for segredo in ("PERGUNTA-SIGILOSA-X33", "HISTORICO-SIGILOSO-X33", "RESPOSTA-SIGILOSA-X33",
                    TRECHO_EXISTENTE, "Os preços serão reajustados"):
        assert segredo not in registro


def test_nada_e_gravado_no_banco(cliente, ambiente, monkeypatch):
    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", Motor(texto(RESPOSTA_BASE)))
    with sessao() as s:
        antes = (s.query(Analise).count(), s.query(Contrato).count(), s.query(Anexo).count())
    cliente.post("/api/chat", json={"agreement_header_id": 101, "pergunta": "Do que trata?", "historico": []})
    with sessao() as s:
        depois = (s.query(Analise).count(), s.query(Contrato).count(), s.query(Anexo).count())
    assert antes == depois


def test_cli_monta_comando(ambiente, monkeypatch):
    fake = FakeCli(envelope(texto(RESPOSTA_BASE)), ajuda=AJUDA_COM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)

    responder(101, "Do que trata?", [])

    comando = fake.chamadas[0]["cmd"]
    assert comando[comando.index("--tools") + 1] == ""
    assert "--no-session-persistence" in comando and "--strict-mcp-config" in comando
    assert comando[comando.index("--json-schema") + 1] == json.dumps(ESQUEMA_CHAT, ensure_ascii=False)
    assert comando[comando.index("--system-prompt") + 1] == INSTRUCOES_CHAT
    assert fake.chamadas[0]["cwd"].split("/")[-1].startswith("chat-")
    entrada = fake.chamadas[0]["input"]
    assert "PERGUNTA: Do que trata?" in entrada and "<contrato-" in entrada


def test_cli_sem_json_schema_nao_envia_a_opcao(ambiente, monkeypatch):
    analisar.cli_tem_json_schema.cache_clear()
    fake = FakeCli(envelope(texto(RESPOSTA_BASE)), ajuda=AJUDA_SEM_SCHEMA)
    monkeypatch.setattr(subprocess, "run", fake)

    r = responder(101, "Do que trata?", [])

    assert "--json-schema" not in fake.chamadas[0]["cmd"]
    assert r["citacoes"][0]["verificada"] is True


def test_api_usa_cache_e_schema(ambiente, monkeypatch):
    monkeypatch.setenv("AI_MODE", "api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-teste-chat")
    get_settings.cache_clear()
    fake = FakeAnthropic(texto(RESPOSTA_BASE))
    monkeypatch.setattr(analisar, "_criar_cliente_anthropic", lambda s: fake)

    responder(101, "Do que trata?", [])

    kw = fake.chamadas[0]
    assert kw["output_config"] == {"format": {"type": "json_schema", "schema": ESQUEMA_CHAT}}
    assert kw["system"][0]["text"] == INSTRUCOES_CHAT
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    primeira = kw["messages"][0]
    assert primeira["role"] == "user" and isinstance(primeira["content"], list)
    assert primeira["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert "<contrato-" in primeira["content"][0]["text"] and "PERGUNTA: Do que trata?" in primeira["content"][0]["text"]
    assert kw["max_tokens"] == get_settings().ai_max_tokens


def test_api_erro_de_limite_vira_pausa(ambiente, monkeypatch):
    import anthropic

    monkeypatch.setenv("AI_MODE", "api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-teste-chat")
    get_settings.cache_clear()

    def create(**kw):
        raise anthropic.RateLimitError("limite", response=SimpleNamespace(headers={}, status_code=429, request=None),
                                       body=None)

    cliente_sem_cota = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setattr(analisar, "_criar_cliente_anthropic", lambda s: cliente_sem_cota)
    with pytest.raises(ErroLimiteUso):
        responder(101, "Do que trata?", [])


def test_no_maximo_duas_chamadas_ao_mesmo_tempo(ambiente, monkeypatch):
    dentro = {"agora": 0, "maximo": 0}
    trava = threading.Lock()
    liberar = threading.Event()

    def motor(sistema, mensagens, settings):
        with trava:
            dentro["agora"] += 1
            dentro["maximo"] = max(dentro["maximo"], dentro["agora"])
        liberar.wait(10)
        with trava:
            dentro["agora"] -= 1
        return texto(RESPOSTA_BASE), "fake:teste"

    monkeypatch.setattr(chat_mod, "_chamar_cli_chat", motor)
    resultados, erros = [], []

    def pergunta():
        try:
            resultados.append(responder(101, "Do que trata?", []))
        except Exception as e:  # pragma: no cover
            erros.append(e)

    threads = [threading.Thread(target=pergunta) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.5)
    assert dentro["agora"] == 2
    liberar.set()
    for t in threads:
        t.join(15)
    assert not erros and len(resultados) == 3
    assert dentro["maximo"] == 2


def test_instrucoes_do_chat_sao_as_combinadas():
    assert "Responda SOMENTE com base nos documentos e nos dados recebidos." in INSTRUCOES_CHAT
    assert "Não encontrei isso nos documentos lidos" in INSTRUCOES_CHAT
    assert "<contrato-CODIGO>" in INSTRUCOES_CHAT and "</contrato-CODIGO>" in INSTRUCOES_CHAT
    assert "<carteira-CODIGO>" in INSTRUCOES_CARTEIRA and "</carteira-CODIGO>" in INSTRUCOES_CARTEIRA
    assert "\"encontrado\": true" in INSTRUCOES_CARTEIRA
