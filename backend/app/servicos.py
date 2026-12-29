from app.config import Settings
from app.oracle_client import OracleClient


def criar_cliente_oracle(settings: Settings) -> OracleClient:
    return OracleClient.a_partir_de_settings(settings)
