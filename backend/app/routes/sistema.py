import logging

from fastapi import APIRouter

from app import servicos
from app.config import get_settings
from app.oracle_client import OracleErro

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["sistema"])


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/config")
def config():
    s = get_settings()
    return {
        "oracle_mock": s.oracle_mock,
        "oracle_base_url": s.oracle_url_efetiva,
        "oracle_usuario_configurado": bool(s.oracle_credenciais[0]),
        "oracle_senha_configurada": bool(s.oracle_credenciais[1]),
        "oracle_concorrencia": s.oracle_concorrencia,
        "ai_mode": s.ai_mode,
        "anthropic_model": s.anthropic_model,
        "anthropic_chave_configurada": bool(s.anthropic_api_key.get_secret_value()),
        "ai_simulado": s.ai_mode == "mock",
        "ai_concorrencia": 1 if s.ai_mode == "cli" else s.ai_concorrencia,
        "ai_max_caracteres": s.ai_max_caracteres,
        "claude_config_dir": str(s.claude_config_path),
        "pdf_dir": str(s.pdf_dir_path),
        "db_path": str(s.db_file_path),
    }


@router.post("/oracle/teste-conexao")
async def teste_conexao():
    s = get_settings()
    if not s.oracle_configurado:
        return {
            "ok": False,
            "mensagem": "Conexão não configurada: preencha ORACLE_BASE_URL, ORACLE_USER e ORACLE_PASSWORD no .env.",
        }
    client = servicos.criar_cliente_oracle(s)
    try:
        resultado = await client.testar_conexao()
        total = resultado.get("total_contratos")
        msg = "Conexão com o Oracle OK."
        if total is not None:
            msg += f" {total} contratos disponíveis."
        return {"ok": True, "mensagem": msg, **resultado}
    except OracleErro as e:
        return {"ok": False, "mensagem": str(e)}
    except Exception:
        log.exception("Erro inesperado no teste de conexão")
        return {"ok": False, "mensagem": "Erro inesperado ao testar a conexão. Veja o log do backend."}
    finally:
        await client.fechar()
