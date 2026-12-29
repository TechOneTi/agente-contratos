import httpx
import pytest

from app.config import Settings
from app.db import init_db
from app.oracle_client import OracleClient
from mock_oracle.app import criar_app

BASE_TESTE = "http://oracle.test/fscmRestApi/resources/11.13.18.05"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings(tmp_path):
    s = Settings(
        _env_file=None,
        oracle_base_url=BASE_TESTE,
        oracle_user="usuario_teste",
        oracle_password="senha_teste",
        pdf_dir=str(tmp_path / "pdfs"),
        db_path=str(tmp_path / "teste.db"),
        oracle_concorrencia=2,
        claude_config_dir=str(tmp_path / "claude-login"),
        ocr_ativo=False,
    )
    init_db(s.db_file_path)
    return s


def cliente_para_app(app, settings, backoff_base=0.01, max_tentativas=3) -> OracleClient:
    usuario, senha = settings.oracle_credenciais
    return OracleClient(
        settings.oracle_url_efetiva, usuario, senha,
        max_tentativas=max_tentativas, backoff_base=backoff_base,
        transport=httpx.ASGITransport(app=app),
    )


@pytest.fixture
def mock_app():
    return criar_app(atraso=0.0, simular_falhas=False)


ORIGEM_TELA = "http://localhost:5173"


def cliente_http(app, com_origem: bool = True):
    from fastapi.testclient import TestClient

    cabecalhos = {"Origin": ORIGEM_TELA} if com_origem else {}
    return TestClient(app, base_url="http://127.0.0.1:8000", headers=cabecalhos)
