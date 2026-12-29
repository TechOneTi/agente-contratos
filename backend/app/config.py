from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
RAIZ_DIR = BACKEND_DIR.parent

MOCK_ORACLE_URL_PADRAO = "http://127.0.0.1:8001/fscmRestApi/resources/11.13.18.05"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(RAIZ_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    oracle_base_url: str = ""
    oracle_user: str = ""
    oracle_password: SecretStr = SecretStr("")
    oracle_timeout_segundos: float = 60.0
    oracle_max_tentativas: int = Field(default=3, ge=1, le=10)
    oracle_concorrencia: int = Field(default=4, ge=1, le=32)
    oracle_tamanho_pagina: int = Field(default=100, ge=1, le=500)
    max_download_mb: int = Field(default=100, ge=1, le=10_000)
    extracao_memoria_mb: int = Field(default=1536, ge=256, le=65_536)
    extracao_concorrencia: int = Field(default=1, ge=1, le=8)

    ocr_ativo: bool = True
    ocr_idiomas: str = Field(default="por+eng", pattern=r"^[a-z_]{3,}(\+[a-z_]{3,})*$")
    ocr_dpi: int = Field(default=300, ge=72, le=600)
    ocr_timeout_pagina_segundos: float = Field(default=90.0, ge=5, le=600)
    ocr_confianca_minima: float = Field(default=70.0, ge=0, le=100)
    tesseract_bin: str = "tesseract"
    ocr_max_paginas_por_documento: int = Field(default=200, ge=1, le=2000)
    leitura_timeout_max_segundos: float = Field(default=1800.0, ge=60, le=7200)
    leitura_email_max_profundidade: int = Field(default=3, ge=0, le=10)
    leitura_imagem_min_bytes: int = Field(default=20000, ge=0, le=10_000_000)
    leitura_zip_max_mb: int = Field(default=200, ge=1, le=10_000)
    leitura_planilha_max_celulas: int = Field(default=200_000, ge=1000, le=5_000_000)
    soffice_bin: str = "soffice"

    oracle_mock: bool = False
    oracle_mock_url: str = MOCK_ORACLE_URL_PADRAO

    fonte_contratos: Literal["contratos", "acordos"] = "contratos"
    contratos_intencao: str = Field(default="B", max_length=10)

    ai_mode: Literal["cli", "api", "mock"] = "cli"
    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_model: str = "claude-sonnet-5-5"
    claude_config_dir: str = "./.claude-login"
    claude_bin: str = "claude"
    ai_cli_sem_configuracoes: bool = True
    ai_timeout_segundos: float = Field(default=300.0, ge=10, le=3600)
    ai_max_caracteres: int = Field(default=150_000, ge=1_000, le=3_000_000)
    ai_concorrencia: int = Field(default=3, ge=1, le=16)
    ai_max_tokens: int = Field(default=16_000, ge=1_024, le=64_000)
    ai_mock_atraso: float = Field(default=1.0, ge=0, le=30)
    ai_mock_falhas: bool = True
    evidencia_limiar_nativo: float = Field(default=95.0, ge=50, le=100)
    evidencia_limiar_ocr: float = Field(default=88.0, ge=50, le=100)
    ai_segunda_passada_max: int = Field(default=2, ge=0, le=4)
    auto_confirmar_indice: bool = False
    auto_confirmar_confidencialidade: bool = False
    auto_confirmar_lgpd: bool = False
    auto_confirmar_vigencia: bool = False

    origens_permitidas: str = "http://localhost:5173,http://127.0.0.1:5173"
    hosts_permitidos: str = "127.0.0.1,localhost"
    api_docs: bool = False
    fuso_horario: str = "America/Sao_Paulo"

    data_dir: str = "./data"
    pdf_dir: str = ""
    db_path: str = ""

    job_log_linhas: int = 200

    def _resolver(self, caminho: str) -> Path:
        p = Path(caminho)
        return p if p.is_absolute() else (BACKEND_DIR / p).resolve()

    @property
    def data_dir_path(self) -> Path:
        return self._resolver(self.data_dir)

    @property
    def pdf_dir_path(self) -> Path:
        if self.oracle_mock:
            return self.data_dir_path / "mock" / "pdfs"
        return self._resolver(self.pdf_dir) if self.pdf_dir else self.data_dir_path / "pdfs"

    @property
    def db_file_path(self) -> Path:
        if self.oracle_mock:
            return self.data_dir_path / "mock" / "contratos.db"
        return self._resolver(self.db_path) if self.db_path else self.data_dir_path / "contratos.db"

    @property
    def claude_config_path(self) -> Path:
        return self._resolver(self.claude_config_dir)

    @property
    def lista_origens(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.origens_permitidas.split(",") if o.strip()]

    @property
    def lista_hosts(self) -> list[str]:
        return [h.strip().lower() for h in self.hosts_permitidos.split(",") if h.strip()]

    @property
    def oracle_url_efetiva(self) -> str:
        return (self.oracle_mock_url if self.oracle_mock else self.oracle_base_url).rstrip("/")

    @property
    def oracle_credenciais(self) -> tuple[str, str]:
        if self.oracle_mock:
            return ("mock", "mock")
        return (self.oracle_user, self.oracle_password.get_secret_value())

    @property
    def oracle_configurado(self) -> bool:
        usuario, senha = self.oracle_credenciais
        return bool(self.oracle_url_efetiva and usuario and senha)


@lru_cache
def get_settings() -> Settings:
    return Settings()
