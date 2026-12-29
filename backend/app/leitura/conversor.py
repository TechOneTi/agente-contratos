from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

TIPOS_LEGADOS = ("doc", "xls", "ppt", "odt", "ods", "odp")
CONVERSOR_TIMEOUT_SEGUNDOS = 300
CONVERSOR_MEMORIA_MB = 4096
_MB = 1024 * 1024


class ConversorIndisponivel(Exception):
    pass


class ConversaoFalhou(Exception):
    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


def converter_para_pdf(
    caminho: Path,
    pasta: Path,
    tipo: str,
    soffice_bin: str = "soffice",
    timeout: float = CONVERSOR_TIMEOUT_SEGUNDOS,
    memoria_mb: int = CONVERSOR_MEMORIA_MB,
) -> Path:
    if tipo not in TIPOS_LEGADOS:
        raise ValueError(f"tipo sem conversão para PDF: {tipo!r}")
    binario = shutil.which(soffice_bin)
    if binario is None:
        raise ConversorIndisponivel(soffice_bin)
    pasta = Path(pasta)
    pasta_entrada = pasta / "entrada"
    pasta_saida = pasta / "saida"
    pasta_entrada.mkdir(parents=True, exist_ok=True)
    pasta_saida.mkdir(parents=True, exist_ok=True)
    entrada = pasta_entrada / f"entrada.{tipo}"
    try:
        shutil.copyfile(caminho, entrada)
    except OSError as erro:
        raise ConversaoFalhou(f"copia_falhou ({type(erro).__name__})") from None

    with tempfile.TemporaryDirectory(prefix="lo_perfil_") as perfil, tempfile.TemporaryDirectory(prefix="lo_home_") as home:
        comando = [
            binario,
            f"-env:UserInstallation=file://{perfil}",
            "--headless", "--norestore", "--nolockcheck",
            "--convert-to", "pdf",
            "--outdir", str(pasta_saida),
            str(entrada),
        ]
        ambiente = {"PATH": os.environ.get("PATH", ""), "HOME": home, "LANG": "C.UTF-8"}
        _executar(comando, ambiente, timeout, memoria_mb)

    pdf = pasta_saida / f"{entrada.stem}.pdf"
    if not pdf.is_file() or pdf.stat().st_size == 0:
        raise ConversaoFalhou("nenhum PDF gerado")
    return pdf


def _executar(comando: list[str], ambiente: dict[str, str], timeout: float, memoria_mb: int) -> None:
    try:
        processo = subprocess.Popen(
            comando,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=ambiente,
            start_new_session=True,
            preexec_fn=_limitar_memoria(memoria_mb),
        )
    except OSError as erro:
        raise ConversaoFalhou(f"nao_executou ({type(erro).__name__})") from None
    try:
        processo.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _matar_grupo(processo)
        raise ConversaoFalhou(f"tempo esgotado (passou de {int(timeout)} s)") from None
    except BaseException:
        _matar_grupo(processo)
        raise
    if processo.returncode != 0:
        raise ConversaoFalhou(f"código {processo.returncode}")


def _matar_grupo(processo: subprocess.Popen) -> None:
    try:
        os.killpg(processo.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    processo.communicate()


def _limitar_memoria(memoria_mb: int):
    pedido = memoria_mb * _MB

    def limitar() -> None:
        import resource

        _, rigido = resource.getrlimit(resource.RLIMIT_AS)
        limite = pedido if rigido == resource.RLIM_INFINITY else min(pedido, rigido)
        resource.setrlimit(resource.RLIMIT_AS, (limite, limite))

    return limitar
