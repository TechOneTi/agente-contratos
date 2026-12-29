from __future__ import annotations

import os
import re
import shutil
import socket
from pathlib import Path

from sqlalchemy import delete, select, text

PERM_PASTA = 0o700
PERM_ARQUIVO = 0o600
NOME_TRAVA = ".backend.lock"
LINHA_REMOVIDA = "[linha removida: citava um contrato apagado]"


class AreaProibida(Exception):
    pass


def criar_pasta_protegida(pasta: Path) -> Path:
    pasta.mkdir(parents=True, exist_ok=True, mode=PERM_PASTA)
    os.chmod(pasta, PERM_PASTA)
    return pasta


def proteger(pdf_dir: Path, db_file: Path) -> None:
    criar_pasta_protegida(db_file.parent)
    criar_pasta_protegida(pdf_dir)
    for arq in db_file.parent.glob(db_file.name + "*"):
        if arq.is_file():
            os.chmod(arq, PERM_ARQUIVO)
    for raiz, pastas, arquivos in os.walk(pdf_dir):
        for p in pastas:
            os.chmod(os.path.join(raiz, p), PERM_PASTA)
        for a in arquivos:
            os.chmod(os.path.join(raiz, a), PERM_ARQUIVO)


def caminho_trava(db_file: Path) -> Path:
    return db_file.parent / NOME_TRAVA


def criar_trava(db_file: Path) -> None:
    trava = caminho_trava(db_file)
    trava.write_text(str(os.getpid()), encoding="utf-8")
    os.chmod(trava, PERM_ARQUIVO)


def remover_trava(db_file: Path) -> None:
    trava = caminho_trava(db_file)
    try:
        if trava.read_text(encoding="utf-8").strip() == str(os.getpid()):
            trava.unlink()
    except OSError:
        pass


def _processo_vivo(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def backend_no_ar(db_file: Path, porta: int | None = 8000) -> str | None:
    trava = caminho_trava(db_file)
    if trava.is_file():
        try:
            pid = int(trava.read_text(encoding="utf-8").strip())
        except ValueError:
            pid = -1
        if pid > 0 and _processo_vivo(pid):
            return f"o backend está no ar (processo {pid}, trava {trava})"
    if porta:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", porta)) == 0:
                return f"há um servidor respondendo em 127.0.0.1:{porta}"
    return None


def validar_area(data_dir: Path, *caminhos: Path) -> Path:
    data_dir = data_dir.resolve()
    home = Path.home().resolve()
    if data_dir == Path(data_dir.anchor) or data_dir == home or home.is_relative_to(data_dir):
        raise AreaProibida(f"DATA_DIR perigoso demais para apagar: {data_dir}")
    if (data_dir / "backend").exists() or (data_dir / "app").is_dir() or (data_dir / ".git").exists():
        raise AreaProibida(f"DATA_DIR parece ser uma pasta do projeto (tem backend/, app/ ou .git): {data_dir}")
    for c in caminhos:
        c = c.resolve()
        if not c.is_relative_to(data_dir) or c == data_dir:
            raise AreaProibida(f"{c} está fora de DATA_DIR ({data_dir})")
        if (c / "backend").exists():
            raise AreaProibida(f"{c} contém uma pasta backend/: recusado")
    return data_dir


def compactar_banco() -> None:
    from app import db

    with db._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as con:
        con.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        con.exec_driver_sql("VACUUM")
        con.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")


def anonimizar_logs(termos: list[str]) -> int:
    from app.db import sessao
    from app.models import Job

    termos = [t for t in termos if t and len(t) >= 3]
    if not termos:
        return 0
    partes = [rf"(?<!\d){re.escape(t)}(?!\d)" if t.isdigit() else re.escape(t) for t in termos]
    padrao = re.compile("|".join(partes), re.IGNORECASE)
    trocadas = 0
    with sessao() as s:
        for job in s.scalars(select(Job).where(Job.log.is_not(None))):
            linhas = job.log.split("\n")
            novas = []
            for linha in linhas:
                if padrao.search(linha):
                    novas.append(linha[: linha.find("]") + 1] + " " + LINHA_REMOVIDA if linha.startswith("[") else LINHA_REMOVIDA)
                    trocadas += 1
                else:
                    novas.append(linha)
            if novas != linhas:
                job.log = "\n".join(novas)
    return trocadas


def apagar_contrato(agreement_id: int, pdf_dir: Path) -> dict:
    from app.db import sessao
    from app.models import Analise, Anexo, Conferencia, Contrato

    with sessao() as s:
        contrato = s.get(Contrato, agreement_id)
        existia = contrato is not None
        termos = [str(agreement_id)]
        if contrato and contrato.agreement_number:
            termos.append(contrato.agreement_number)
        for a in s.scalars(select(Anexo).where(Anexo.agreement_header_id == agreement_id)):
            termos += [str(a.attached_document_id), a.file_name or ""]
        n_anexos = s.execute(delete(Anexo).where(Anexo.agreement_header_id == agreement_id)).rowcount
        s.execute(delete(Analise).where(Analise.agreement_header_id == agreement_id))
        s.execute(delete(Conferencia).where(Conferencia.agreement_header_id == agreement_id))
        s.execute(delete(Contrato).where(Contrato.agreement_header_id == agreement_id))
    linhas_log = anonimizar_logs(termos)
    pasta = (pdf_dir / str(int(agreement_id))).resolve()
    pdfs_apagados = False
    if pasta.is_relative_to(pdf_dir.resolve()) and pasta.is_dir():
        shutil.rmtree(pasta)
        pdfs_apagados = True
    compactar_banco()
    return {"contrato_existia": existia, "anexos_apagados": n_anexos, "pasta_pdfs_apagada": pdfs_apagados,
            "linhas_de_log_anonimizadas": linhas_log}


def apagar_tudo(pdf_dir: Path, db_file: Path, data_dir: Path) -> dict:
    validar_area(data_dir, pdf_dir, db_file)
    arquivos_db = [db_file.parent / (db_file.name + suf) for suf in ("", "-wal", "-shm", "-journal")]
    arquivos_db = [a for a in arquivos_db if a.is_file()]
    for a in arquivos_db:
        a.unlink()
    pastas, pdfs = 0, 0
    if pdf_dir.is_dir():
        for item in pdf_dir.iterdir():
            if item.is_dir() and not item.is_symlink() and item.name.isdigit():
                pdfs += sum(len(f) for _, _, f in os.walk(item))
                shutil.rmtree(item)
                pastas += 1
    return {"arquivos_banco_apagados": len(arquivos_db), "pastas_de_contrato_apagadas": pastas,
            "arquivos_pdf_apagados": pdfs}
