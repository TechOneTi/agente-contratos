from __future__ import annotations

import argparse
import dataclasses
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

import app.db as banco_db
from app.config import Settings
from app.dados import backend_no_ar
from app.db import init_db, sessao
from app.jobs.leitura_anexo import LeituraAnexo, ler_anexo
from app.leitura.despachante import LEITURA_VERSAO
from app.leitura.modelo import resumo_leitura
from app.leitura.pdf import ConfigLeituraPdf, config_leitura_pdf
from app.models import Anexo
from app.pdf_text import STATUS_COBERTURA_INCOMPLETA

OBS_ERRO_INTERNO = "erro_interno"


class FalhaDeCopia(Exception):
    pass


def config_da_reextracao(sem_ocr: bool = False) -> ConfigLeituraPdf:
    config = config_leitura_pdf(Settings(_env_file=None))
    if sem_ocr:
        config = dataclasses.replace(config, ocr=dataclasses.replace(config.ocr, ativo=False))
    return config


def _ids_a_reler(forcar: bool, somente_nao_lidos: bool) -> list[int]:
    with sessao() as s:
        consulta = select(Anexo.attached_document_id).where(Anexo.download_status == "baixado")
        if somente_nao_lidos:
            consulta = consulta.where(
                (Anexo.texto_status.is_(None)) | (Anexo.texto_status.in_(STATUS_COBERTURA_INCOMPLETA))
            )
        elif not forcar:
            consulta = consulta.where((Anexo.leitura_versao.is_(None)) | (Anexo.leitura_versao < LEITURA_VERSAO))
        return list(s.scalars(consulta.order_by(Anexo.attached_document_id)))


def _antes_do_anexo(doc_id: int) -> tuple[int, str | None]:
    with sessao() as s:
        anexo = s.get(Anexo, doc_id)
        return anexo.agreement_header_id, anexo.texto_status


def _linha(doc_id: int, contrato: int, antes: str | None, leitura: LeituraAnexo) -> dict:
    doc = leitura.doc
    if doc is not None:
        resumo = resumo_leitura(doc)
        tipo, origem, ocr = doc.tipo_real, resumo.leitura_origem, resumo.paginas_ocr
    elif leitura.duplicado_de is not None:
        with sessao() as s:
            original = s.get(Anexo, leitura.duplicado_de)
            tipo, origem, ocr = original.tipo_real, original.leitura_origem, original.paginas_ocr or 0
    else:
        tipo, origem, ocr = None, None, None
    obs = []
    if leitura.duplicado_de is not None:
        obs.append(f"reaproveitado do anexo {leitura.duplicado_de}")
    if doc is not None:
        obs.extend(doc.metadados.get("divergencias", []))
        if doc.status != "ok" and doc.motivo:
            obs.append(doc.motivo)
    elif leitura.resultado.erro:
        obs.append(leitura.resultado.erro)
    return {
        "anexo": doc_id,
        "contrato": contrato,
        "tipo_real": tipo,
        "antes": antes,
        "depois": leitura.resultado.status,
        "paginas": leitura.resultado.paginas,
        "caracteres": len(leitura.resultado.texto),
        "origem": origem,
        "paginas_ocr": ocr,
        "duplicado_de": leitura.duplicado_de,
        "obs": "; ".join(obs),
    }


def _linha_de_erro_interno(doc_id: int, contrato: int, antes: str | None, erro: Exception) -> dict:
    return {
        "anexo": doc_id,
        "contrato": contrato,
        "tipo_real": None,
        "antes": antes,
        "depois": "erro",
        "paginas": None,
        "caracteres": 0,
        "origem": None,
        "paginas_ocr": None,
        "duplicado_de": None,
        "obs": f"{OBS_ERRO_INTERNO} ({type(erro).__name__})",
    }


def reextrair(
    simular: bool = False,
    *,
    forcar: bool = False,
    somente_nao_lidos: bool = False,
    sem_ocr: bool = False,
    config: ConfigLeituraPdf | None = None,
) -> list[dict]:
    if forcar and somente_nao_lidos:
        raise ValueError("--forcar e --somente-nao-lidos não podem ser usados juntos")
    configuracao = config or config_da_reextracao(sem_ocr)
    resultados = []
    for doc_id in _ids_a_reler(forcar, somente_nao_lidos):
        contrato, antes = _antes_do_anexo(doc_id)
        try:
            leitura = ler_anexo(doc_id, configuracao, gravar=not simular)
            resultados.append(_linha(doc_id, contrato, antes, leitura))
        except MemoryError:
            raise
        except Exception as erro:
            resultados.append(_linha_de_erro_interno(doc_id, contrato, antes, erro))
    return resultados


def _msg_falha_backup(erro: Exception) -> str:
    return f"Não foi possível fazer o backup do banco ({type(erro).__name__}); nada foi gravado."


def _copiar_arquivos_do_banco(origem: Path, destino: Path) -> None:
    shutil.copyfile(origem, destino)
    wal = Path(f"{origem}-wal")
    if wal.exists():
        shutil.copyfile(wal, Path(f"{destino}-wal"))


def _copiar_banco(origem: Path, destino: Path) -> None:
    with closing(sqlite3.connect(f"{origem.as_uri()}?mode=ro", uri=True)) as fonte:
        with closing(sqlite3.connect(destino)) as alvo:
            fonte.backup(alvo)
            alvo.execute("PRAGMA journal_mode=DELETE")


def fazer_backup_antes_de_gravar(caminho: Path) -> Path:
    try:
        pasta = caminho.parent / "backups"
        pasta.mkdir(mode=0o700, exist_ok=True)
        momento = datetime.now().strftime("%Y%m%d-%H%M%S")
        destino = pasta / f"{caminho.stem}-antes-reextrair-{momento}.db"
        os.close(os.open(destino, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError as erro:
        raise FalhaDeCopia(_msg_falha_backup(erro)) from erro
    try:
        _copiar_banco(caminho, destino)
    except (OSError, sqlite3.Error) as erro:
        with suppress(OSError):
            destino.unlink()
        raise FalhaDeCopia(_msg_falha_backup(erro)) from erro
    return destino


@contextmanager
def banco_de_simulacao(caminho: Path) -> Iterator[None]:
    anterior = (banco_db._engine, banco_db._SessionLocal)
    with tempfile.TemporaryDirectory(prefix="reextrair-simular-") as pasta:
        copia = Path(pasta) / caminho.name
        try:
            _copiar_arquivos_do_banco(caminho, copia)
        except (OSError, sqlite3.Error) as erro:
            raise FalhaDeCopia(
                f"Não foi possível copiar o banco para simular ({type(erro).__name__}); "
                "o banco original não foi tocado."
            ) from erro
        try:
            init_db(copia)
            yield
        finally:
            usado = banco_db._engine
            banco_db._engine, banco_db._SessionLocal = anterior
            if usado is not None and usado is not anterior[0]:
                usado.dispose()


def _mostrar(linhas: list[dict], simular: bool) -> None:
    if not linhas:
        print("(nenhum anexo selecionado)")
        return
    for r in linhas:
        antes = r["antes"] or "-"
        print(
            f"anexo {r['anexo']} | contrato {r['contrato']} | {r['tipo_real'] or '-'} | {antes} -> {r['depois']}"
            f" | páginas={r['paginas'] if r['paginas'] is not None else '-'}"
            f" | origem={r['origem'] or '-'} | ocr={r['paginas_ocr'] if r['paginas_ocr'] is not None else '-'}"
            f" | {r['obs'] or '-'}"
        )
    print("Transições:")
    contagem = Counter((r["antes"] or "-", r["depois"]) for r in linhas)
    for (antes, depois), quantidade in sorted(contagem.items()):
        print(f"  {antes} -> {depois}: {quantidade}")
    if simular:
        print("(simulação: nada gravado)")
    elif any(not r["obs"].startswith(OBS_ERRO_INTERNO) for r in linhas):
        print("Gravado.")
    else:
        print("Nada foi gravado: todos os anexos selecionados deram erro interno (veja a obs).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Relê os anexos já baixados com a leitura atual, sem chamar o Oracle nem a IA.", formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True, help="caminho do banco SQLite (ex.: data/contratos.db)")
    parser.add_argument("--simular", action="store_true",
                        help="mostra as transições numa cópia do banco; o banco original não é tocado")
    parser.add_argument("--forcar", action="store_true", help="relê todos os anexos baixados")
    parser.add_argument("--somente-nao-lidos", action="store_true",
                        help="relê só os sem texto e os de cobertura incompleta (parcial, não lidos)")
    parser.add_argument("--sem-ocr", action="store_true", help="não roda o OCR (páginas de imagem ficam sem ler)")
    parser.add_argument("--porta", type=int, default=8000, help="porta do backend a conferir (0 = não conferir)")
    args = parser.parse_args(argv)
    if args.forcar and args.somente_nao_lidos:
        parser.error("--forcar e --somente-nao-lidos não podem ser usados juntos")

    caminho = Path(args.db).resolve()
    if not caminho.is_file():
        print(f"Banco não encontrado: {caminho}", file=sys.stderr)
        return 1
    motivo = backend_no_ar(caminho, args.porta or None)
    if motivo:
        print(f"Pare o backend antes de reextrair: {motivo}", file=sys.stderr)
        return 2

    opcoes = {"forcar": args.forcar, "somente_nao_lidos": args.somente_nao_lidos, "sem_ocr": args.sem_ocr}
    try:
        if args.simular:
            with banco_de_simulacao(caminho):
                linhas = reextrair(True, **opcoes)
        else:
            backup = fazer_backup_antes_de_gravar(caminho)
            print(f"Backup antes de gravar: {backup}")
            init_db(caminho)
            linhas = reextrair(False, **opcoes)
    except FalhaDeCopia as erro:
        print(erro, file=sys.stderr)
        return 1
    _mostrar(linhas, args.simular)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
