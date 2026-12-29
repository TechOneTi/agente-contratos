from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf

from app.leitura.conversor import TIPOS_LEGADOS, ConversaoFalhou, ConversorIndisponivel, converter_para_pdf
from app.leitura.local import LEITORES_LOCAIS
from app.leitura.modelo import DocumentoLido
from app.leitura.ocr import ConfigOCR
from app.leitura.pdf import ConfigLeituraPdf
from app.pdf_text import MENSAGEM_MEMORIA

LEITORES = LEITORES_LOCAIS
MARGEM_SEGUNDOS = 60.0
MOTIVO_TEMPO = "tempo_esgotado"
MENSAGEM_FALHA = "processo de leitura falhou (código {codigo})"
MENSAGEM_RESPOSTA = "processo de leitura devolveu resposta inválida"
MOTIVO_SEM_CONVERSOR = "conversor_indisponivel (instale o LibreOffice: sudo apt install libreoffice-core)"


def config_para_json(config: ConfigLeituraPdf) -> str:
    return json.dumps(dataclasses.asdict(config))


def config_de_json(texto: str) -> ConfigLeituraPdf:
    dados = json.loads(texto)
    return ConfigLeituraPdf(**{**dados, "ocr": ConfigOCR(**dados["ocr"])})


def prazo_do_processo(config: ConfigLeituraPdf, timeout: float | None = None) -> float:
    return config.prazo_segundos + MARGEM_SEGUNDOS if timeout is None else timeout


def executar_filho(tipo: str, caminho: str, config_json: str) -> str:
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        doc = LEITORES[tipo](caminho, config_de_json(config_json))
    except MemoryError:
        raise
    except Exception as erro:
        doc = DocumentoLido(tipo_real=tipo, status="nao_lido", motivo=f"erro_interno ({type(erro).__name__})")
    return doc.para_json()


def _falha(tipo: str, motivo: str) -> DocumentoLido:
    return DocumentoLido(tipo_real=tipo, status="nao_lido", motivo=motivo)


def _limitador_de_memoria(memoria_mb: int):
    pedido = memoria_mb * 1024 * 1024

    def limitar():
        import resource

        _, rigido = resource.getrlimit(resource.RLIMIT_AS)
        limite = pedido if rigido == resource.RLIM_INFINITY else min(pedido, rigido)
        resource.setrlimit(resource.RLIMIT_AS, (limite, limite))

    return limitar


def _ler_legado(caminho: str | Path, config: ConfigLeituraPdf, tipo: str, timeout: float | None) -> DocumentoLido:
    with tempfile.TemporaryDirectory(prefix="legado_") as pasta:
        try:
            pdf = converter_para_pdf(Path(caminho), Path(pasta), tipo, soffice_bin=config.soffice_bin)
        except ConversorIndisponivel:
            return _falha(tipo, MOTIVO_SEM_CONVERSOR)
        except ConversaoFalhou as erro:
            return _falha(tipo, f"conversao_falhou ({erro.motivo})")
        doc = ler_isolado(pdf, config, "pdf", timeout)
    dados = doc.model_dump()
    dados["tipo_real"] = tipo
    dados["metadados"] = {**doc.metadados, "convertido_por": "libreoffice"}
    return DocumentoLido.model_validate(dados)


def ler_isolado(caminho: str | Path, config: ConfigLeituraPdf, tipo: str = "pdf",
                timeout: float | None = None) -> DocumentoLido:
    if tipo in TIPOS_LEGADOS:
        return _ler_legado(caminho, config, tipo, timeout)
    prazo = prazo_do_processo(config, timeout)
    pasta_backend = Path(__file__).resolve().parents[2]
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(pasta_backend), "LANG": "C.UTF-8"}
    if "TESSDATA_PREFIX" in os.environ:
        env["TESSDATA_PREFIX"] = os.environ["TESSDATA_PREFIX"]
    try:
        r = subprocess.run(
            [sys.executable, "-m", "app.leitura.processo", tipo, str(caminho)],
            input=config_para_json(config).encode("utf-8"),
            capture_output=True,
            timeout=prazo,
            cwd=pasta_backend,
            env=env,
            preexec_fn=_limitador_de_memoria(config.memoria_mb),
        )
    except subprocess.TimeoutExpired:
        return _falha(tipo, f"{MOTIVO_TEMPO} (passou de {int(prazo)} s)")
    if r.returncode < 0 or b"MemoryError" in r.stderr:
        return _falha(tipo, MENSAGEM_MEMORIA.format(mb=config.memoria_mb))
    if r.returncode != 0:
        return _falha(tipo, MENSAGEM_FALHA.format(codigo=r.returncode))
    try:
        return DocumentoLido.de_json(r.stdout)
    except ValueError:
        return _falha(tipo, MENSAGEM_RESPOSTA)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in LEITORES:
        sys.stderr.write("uso: python -m app.leitura.processo <tipo> <caminho> (config JSON na entrada)\n")
        sys.exit(2)
    try:
        saida = executar_filho(sys.argv[1], sys.argv[2], sys.stdin.buffer.read().decode("utf-8"))
    except MemoryError:
        sys.stderr.write("MemoryError\n")
        sys.exit(1)
    sys.stdout.buffer.write(saida.encode("utf-8"))
    sys.stdout.flush()
