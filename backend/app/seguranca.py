from fastapi import HTTPException, Request
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings

METODOS_QUE_ALTERAM = {"POST", "PUT", "PATCH", "DELETE"}


def origem_permitida(origem: str | None) -> bool:
    return bool(origem) and origem.rstrip("/") in get_settings().lista_origens


class ChecagemOrigem:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in METODOS_QUE_ALTERAM and scope["path"].startswith("/api/"):
            origem = None
            for nome, valor in scope.get("headers") or []:
                if nome == b"origin":
                    origem = valor.decode("latin-1")
                    break
            if not origem_permitida(origem):
                resposta = JSONResponse({"detail": "Origem não permitida."}, status_code=403)
                await resposta(scope, receive, send)
                return
        await self.app(scope, receive, send)


class CabecalhosSeguranca:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def enviar(mensagem):
            if mensagem["type"] == "http.response.start":
                h = MutableHeaders(scope=mensagem)
                h.setdefault("X-Frame-Options", "DENY")
                h.setdefault("X-Content-Type-Options", "nosniff")
                h.setdefault("Referrer-Policy", "no-referrer")
                if "content-security-policy" not in h:
                    h["Content-Security-Policy"] = "frame-ancestors 'none'"
            await send(mensagem)

        await self.app(scope, receive, enviar)


def exigir_mesma_origem(request: Request) -> None:
    if not origem_permitida(request.headers.get("origin")):
        raise HTTPException(403, "Origem não permitida.")
