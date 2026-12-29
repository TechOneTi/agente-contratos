from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import pymupdf

from app.pdf_text import MAX_PAGINAS, MEMORIA_EXTRACAO_MB, medir_legibilidade

TIMEOUT_SONDA_SEGUNDOS = 60.0


@dataclass
class SondaPdf:
    paginas: int | None
    fontes_type3_sem_tounicode: int | None
    prop_legivel: float | None
    prop_palavras_comuns: float | None
    erro: str | None = None


def _com_erro(motivo: str) -> SondaPdf:
    return SondaPdf(None, None, None, None, motivo)


def sondar_pdf(caminho: Path | str, max_paginas: int = MAX_PAGINAS) -> SondaPdf:
    try:
        with pymupdf.open(str(caminho)) as doc:
            if doc.needs_pass:
                return SondaPdf(doc.page_count, None, None, None, "PDF protegido por senha.")
            brutos: list[str] = []
            xrefs_type3: set[int] = set()
            for numero, pagina in enumerate(doc, start=1):
                if numero > max_paginas:
                    break
                brutos.append(pagina.get_text("text"))
                for xref, _ext, tipo, *_ in pagina.get_fonts(full=True):
                    if tipo == "Type3":
                        xrefs_type3.add(xref)
            sem_tounicode = sum(1 for xref in xrefs_type3 if doc.xref_get_key(xref, "ToUnicode")[0] == "null")
            paginas = doc.page_count
    except MemoryError:
        return _com_erro("Sem memória para ler o PDF.")
    except Exception as e:
        return _com_erro(f"Não foi possível ler o PDF ({type(e).__name__}).")

    texto_bruto = "".join(brutos)
    if not texto_bruto:
        return SondaPdf(paginas, sem_tounicode, None, None, None)
    prop_legivel, prop_comuns, _n_palavras = medir_legibilidade(texto_bruto)
    return SondaPdf(paginas, sem_tounicode, prop_legivel, prop_comuns, None)


def sondar_pdf_isolado(
    caminho: Path | str,
    timeout: float = TIMEOUT_SONDA_SEGUNDOS,
    memoria_mb: int = MEMORIA_EXTRACAO_MB,
) -> SondaPdf:
    pasta_backend = Path(__file__).resolve().parent.parent
    limite = memoria_mb * 1024 * 1024
    caminho_absoluto = str(Path(caminho).resolve())

    def limitar_memoria():
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (limite, limite))

    try:
        r = subprocess.run(
            [sys.executable, "-m", "app.sonda_pdf", caminho_absoluto],
            cwd=pasta_backend,
            capture_output=True,
            timeout=timeout,
            env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(pasta_backend), "LANG": "C.UTF-8"},
            preexec_fn=limitar_memoria,
        )
    except subprocess.TimeoutExpired:
        return _com_erro(f"Sonda passou de {timeout:g} s.")
    except OSError:
        return _com_erro("Sonda não pôde ser iniciada.")
    if r.returncode != 0:
        return _com_erro(f"Sonda falhou (código {r.returncode}).")
    try:
        return SondaPdf(**json.loads(r.stdout.decode("utf-8")))
    except (ValueError, TypeError):
        return _com_erro("Sonda devolveu resposta inválida.")


if __name__ == "__main__":
    resultado = sondar_pdf(sys.argv[1])
    sys.stdout.buffer.write(json.dumps(asdict(resultado), ensure_ascii=False).encode("utf-8"))
