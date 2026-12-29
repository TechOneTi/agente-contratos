import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.ai import claude_login
from app.config import get_settings
from app.dados import criar_trava, proteger, remover_trava
from app.db import init_db
from app.jobs.gerenciador import marcar_interrompidos
from app.routes import analise, chat, claude, conferencia, contratos, jobs, sistema
from app.seguranca import CabecalhosSeguranca, ChecagemOrigem
from starlette.middleware.trustedhost import TrustedHostMiddleware

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("app")

os.umask(0o077)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_db(settings.db_file_path)
    proteger(settings.pdf_dir_path, settings.db_file_path)
    criar_trava(settings.db_file_path)
    marcar_interrompidos()
    claude_login.pasta_login(settings)
    if settings.oracle_mock:
        log.warning("ORACLE_MOCK ativo: usando o Oracle SIMULADO em %s", settings.oracle_url_efetiva)
    log.info("Modo de IA: %s", settings.ai_mode)
    if settings.ai_mode == "mock":
        log.warning("AI_MODE=mock: IA SIMULADA (regras simples, sem IA real), só para demonstração")
    yield
    claude_login.conexao(settings).cancelar()
    remover_trava(settings.db_file_path)


_docs = get_settings().api_docs
app = FastAPI(
    title="Agente de Análise de Contratos",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)
app.add_middleware(ChecagemOrigem)
app.add_middleware(CabecalhosSeguranca)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=get_settings().lista_hosts)
@app.exception_handler(OverflowError)
async def _numero_grande_demais(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse({"detail": "Número grande demais."}, status_code=400)


app.include_router(sistema.router)
app.include_router(jobs.router)
app.include_router(contratos.router)
app.include_router(analise.router)
app.include_router(claude.router)
app.include_router(conferencia.router)
app.include_router(chat.router)
