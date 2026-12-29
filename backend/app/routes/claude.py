from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.ai import claude_login
from app.config import get_settings
from app.seguranca import exigir_mesma_origem

router = APIRouter(prefix="/api/claude", tags=["claude"])


class CodigoLogin(BaseModel):
    codigo: str = Field(min_length=1, max_length=500)

    def __repr__(self) -> str:
        return "CodigoLogin(codigo=***)"

    __str__ = __repr__


def _conexao():
    return claude_login.conexao(get_settings())


@router.get("/status")
def status():
    s = get_settings()
    return {**_conexao().status(), "ai_mode": s.ai_mode, "pasta_login": str(s.claude_config_path)}


@router.post("/login/iniciar", dependencies=[Depends(exigir_mesma_origem)])
def iniciar_login():
    try:
        return _conexao().iniciar_login()
    except claude_login.ErroLogin as e:
        raise HTTPException(400, str(e))


@router.post("/login/codigo", dependencies=[Depends(exigir_mesma_origem)])
def concluir_login(corpo: CodigoLogin):
    try:
        return _conexao().concluir_login(corpo.codigo)
    except claude_login.ErroLogin as e:
        raise HTTPException(400, str(e))


@router.post("/login/cancelar", dependencies=[Depends(exigir_mesma_origem)])
def cancelar_login():
    _conexao().cancelar()
    return _conexao().status()


@router.post("/logout", dependencies=[Depends(exigir_mesma_origem)])
def logout():
    try:
        return _conexao().logout()
    except claude_login.ErroLogin as e:
        raise HTTPException(400, str(e))
