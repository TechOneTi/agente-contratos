from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import init_db, sessao
from app.dados import (
    PERM_ARQUIVO,
    AreaProibida,
    backend_no_ar,
    compactar_banco,
    criar_pasta_protegida,
    validar_area,
)

PREFIXO = "acordos-piloto-"
TABELAS_CONTAGEM = ("contratos", "anexos", "analises", "conferencias")


class FalhaNaCopia(Exception):
    pass


class FalhaNoArquivamento(Exception):
    pass


class BancoIlegivel(Exception):
    pass


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _compactar() -> str | None:
    try:
        compactar_banco()
    except (SQLAlchemyError, sqlite3.Error, OSError) as e:
        return type(e).__name__
    return None


def _tem_coluna(con: sqlite3.Connection, tabela: str, coluna: str) -> bool:
    return any(linha[1] == coluna for linha in con.execute(f"PRAGMA table_info({tabela})"))


def _subconsulta_acordos(con: sqlite3.Connection) -> str:
    if _tem_coluna(con, "contratos", "origem"):
        return "SELECT agreement_header_id FROM contratos WHERE origem IS NULL"
    return "SELECT agreement_header_id FROM contratos"


def _contagens(con: sqlite3.Connection) -> dict:
    return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABELAS_CONTAGEM}


def _pastas_de_acordo(pdf_dir: Path, ids: list[int]) -> list[Path]:
    pastas = []
    for agreement_id in ids:
        pasta = pdf_dir / str(agreement_id)
        if pasta.is_symlink():
            raise FalhaNaCopia("uma pasta de acordo é link simbólico; recusado para não seguir o link. Nada foi alterado")
        if pasta.is_dir():
            pastas.append(pasta)
    return pastas


def _gravar_copia(db_file: Path, copia: Path) -> None:
    origem = sqlite3.connect(db_file)
    try:
        destino = sqlite3.connect(copia)
        try:
            origem.backup(destino)
            destino.execute("PRAGMA journal_mode=DELETE")
        finally:
            destino.close()
    finally:
        origem.close()


def _conferir_copia(copia: Path, esperadas: dict) -> str | None:
    con = sqlite3.connect(copia)
    try:
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return "integrity_check da cópia não deu ok"
        if _contagens(con) != esperadas:
            return "contagens da cópia diferentes das do banco"
    finally:
        con.close()
    return None


def _apagar_copia(copia: Path) -> None:
    for sufixo in ("", "-wal", "-shm", "-journal"):
        arquivo = copia.parent / (copia.name + sufixo)
        if arquivo.is_file():
            arquivo.unlink()


def _copiar_e_conferir(db_file: Path, copia: Path, esperadas: dict) -> None:
    try:
        fd = os.open(copia, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PERM_ARQUIVO)
    except OSError as e:
        raise FalhaNaCopia(f"não deu para criar o arquivo da cópia (erro {type(e).__name__}). "
                           "Nada foi alterado") from None
    os.close(fd)
    try:
        _gravar_copia(db_file, copia)
        motivo = _conferir_copia(copia, esperadas)
    except (sqlite3.Error, OSError) as e:
        motivo = f"erro {type(e).__name__} ao copiar o banco"
    if motivo:
        try:
            _apagar_copia(copia)
            fim = "A cópia foi apagada e nada foi arquivado"
        except OSError as e:
            fim = (f"não deu para apagar a cópia (erro {type(e).__name__}): apague-a à mão em backups/. "
                   "Nada foi arquivado")
        raise FalhaNaCopia(f"{motivo}. {fim}")
    try:
        os.chmod(copia, PERM_ARQUIVO)
    except OSError as e:
        raise FalhaNaCopia(f"a cópia foi feita, mas não deu para pôr 0600 (erro {type(e).__name__}). "
                           "Nada foi apagado; a cópia continua em backups/") from None


def _mover_pastas(pastas: list[Path], destino: Path) -> list[tuple[Path, Path]]:
    try:
        criar_pasta_protegida(destino)
    except OSError as e:
        raise FalhaNaCopia(f"não deu para criar a pasta de arquivamento dos PDFs (erro {type(e).__name__}). "
                           "Nada foi apagado do banco nem movido; a cópia continua em backups/") from None
    movidas: list[tuple[Path, Path]] = []
    try:
        for pasta in pastas:
            alvo = destino / pasta.name
            shutil.move(str(pasta), str(alvo))
            movidas.append((alvo, pasta))
    except (OSError, shutil.Error) as e:
        falha_na_volta = _devolver_pastas(movidas)
        if falha_na_volta is None:
            fim = "As que já tinham saído voltaram"
        else:
            fim = f"Ao devolver algumas deu erro {falha_na_volta}: elas continuam em backups/"
        raise FalhaNaCopia(f"erro {type(e).__name__} ao mover as pastas de PDF. {fim}. Nada foi apagado do banco, "
                           "e a cópia continua em backups/") from None
    return movidas


def _devolver_pastas(movidas: list[tuple[Path, Path]]) -> str | None:
    for alvo, origem in reversed(movidas):
        try:
            shutil.move(str(alvo), str(origem))
        except (OSError, shutil.Error) as e:
            return type(e).__name__
    return None


def _apagar_acordos_no_banco() -> None:
    sub = "SELECT agreement_header_id FROM contratos WHERE origem IS NULL"
    with sessao() as s:
        s.execute(text(f"DELETE FROM analises WHERE agreement_header_id IN ({sub})"))
        s.execute(text(f"DELETE FROM conferencias WHERE agreement_header_id IN ({sub})"))
        s.execute(text(f"DELETE FROM anexos WHERE agreement_header_id IN ({sub})"))
        s.execute(text("DELETE FROM contratos WHERE origem IS NULL"))


def _preparar_banco(db_file: Path, com_copia: bool) -> None:
    try:
        init_db(db_file)
    except (SQLAlchemyError, sqlite3.Error, OSError) as e:
        fim = "; nada foi apagado e a cópia continua em backups/" if com_copia else "; nada foi apagado"
        raise FalhaNaCopia(f"erro {type(e).__name__} ao preparar o banco{fim}") from None


def _registrar_compactacao(resultado: dict) -> None:
    erro = _compactar()
    resultado.update(compactado=erro is None, erro_compactacao=erro)


def arquivar_acordos(db_file: Path, pdf_dir: Path, data_dir: Path, confirmar: bool,
                     agora: datetime | None = None) -> dict:
    ro = None
    try:
        ro = sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True)
        sub = _subconsulta_acordos(ro)
        ids = [linha[0] for linha in ro.execute(sub)]
        esperadas = _contagens(ro)
        relacionados = {
            tabela: ro.execute(f"SELECT COUNT(*) FROM {tabela} WHERE agreement_header_id IN ({sub})").fetchone()[0]
            for tabela in ("anexos", "analises", "conferencias")
        }
    except sqlite3.Error as e:
        raise BancoIlegivel(type(e).__name__) from None
    finally:
        if ro is not None:
            ro.close()
    pastas = _pastas_de_acordo(pdf_dir, ids)

    resultado = {"acordos": len(ids), "anexos": relacionados["anexos"], "analises": relacionados["analises"],
                 "conferencias": relacionados["conferencias"], "pastas_pdf": len(pastas),
                 "copia": None, "pasta_pdfs": None, "arquivado": False,
                 "compactado": False, "erro_compactacao": None}
    if not confirmar:
        return resultado
    if not ids:
        _preparar_banco(db_file, com_copia=False)
        _registrar_compactacao(resultado)
        return resultado

    carimbo = (agora or _agora_utc()).astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    try:
        backups = criar_pasta_protegida(data_dir / "backups")
    except OSError as e:
        raise FalhaNaCopia(f"não deu para criar a pasta de arquivamento (erro {type(e).__name__}). "
                           "Nada foi alterado") from None
    copia = backups / f"{PREFIXO}{carimbo}.db"
    pasta_pdfs = backups / f"{PREFIXO}{carimbo}-pdfs"
    if copia.exists() or pasta_pdfs.exists():
        raise FalhaNaCopia("já existe um arquivamento com este carimbo de tempo. Espere um segundo e rode de novo. "
                           "Nada foi alterado")

    _copiar_e_conferir(db_file, copia, esperadas)

    _preparar_banco(db_file, com_copia=True)

    movidas = _mover_pastas(pastas, pasta_pdfs)

    try:
        _apagar_acordos_no_banco()
    except (SQLAlchemyError, sqlite3.Error) as e:
        falha_na_volta = _devolver_pastas(movidas)
        if falha_na_volta is None:
            fim = "Nada foi apagado do banco e as pastas de PDF voltaram; a cópia continua em backups/"
        else:
            fim = (f"Nada foi apagado do banco; ao devolver algumas pastas de PDF deu erro {falha_na_volta}, "
                   "e elas continuam em backups/ junto com a cópia")
        raise FalhaNoArquivamento(f"erro {type(e).__name__} ao apagar os acordos no banco. {fim}") from None

    resultado.update(copia=str(copia), pasta_pdfs=str(pasta_pdfs), arquivado=True)

    _registrar_compactacao(resultado)
    return resultado


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Arquiva e remove do banco os acordos de compra antigos. Sem --confirmar, só mostra o que seria arquivado.", formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", help="pasta de dados (padrão: DATA_DIR do .env)")
    parser.add_argument("--db", help="caminho do banco (padrão: o do .env)")
    parser.add_argument("--pdfs", help="pasta dos PDFs (padrão: a do .env)")
    parser.add_argument("--porta", type=int, default=8000, help="porta do backend a conferir (0 = não conferir)")
    parser.add_argument("--confirmar", action="store_true", help="arquiva de verdade (sem isto, só mostra)")
    args = parser.parse_args(argv)

    if args.db and args.pdfs and args.data_dir:
        data_dir, db_file, pdf_dir = (Path(x).resolve() for x in (args.data_dir, args.db, args.pdfs))
    else:
        from app.config import get_settings

        s = get_settings()
        data_dir = Path(args.data_dir).resolve() if args.data_dir else s.data_dir_path
        db_file = Path(args.db).resolve() if args.db else s.db_file_path
        pdf_dir = Path(args.pdfs).resolve() if args.pdfs else s.pdf_dir_path

    print(f"DATA_DIR: {data_dir}\nBanco:    {db_file}\nPDFs:     {pdf_dir}")
    try:
        validar_area(data_dir, db_file, pdf_dir)
    except AreaProibida as e:
        print(f"Recusado: {e}")
        return 2
    motivo = backend_no_ar(db_file, args.porta or None)
    if motivo:
        print(f"Recusado: {motivo}. Pare o servidor (Ctrl+C no npm run dev) e rode de novo.")
        return 3
    if not db_file.is_file():
        print("Banco não encontrado.")
        return 1

    try:
        r = arquivar_acordos(db_file, pdf_dir, data_dir, args.confirmar)
    except BancoIlegivel as e:
        print(f"Recusado: banco ilegível (erro {e}). Confira o caminho do --db. Nada foi alterado.")
        return 1
    except FalhaNaCopia as e:
        print(f"Recusado: {e}.")
        return 4
    except FalhaNoArquivamento as e:
        print(f"Erro: {e}.")
        return 5

    if r["acordos"] == 0:
        if not args.confirmar:
            print("Nada a arquivar: não há acordos no banco.")
            return 0
        if r["compactado"]:
            print("Nada a arquivar: não há acordos no banco. Banco compactado.")
            return 0
        print("Nada a arquivar: não há acordos no banco.")
        print(_aviso_compactacao(r))
        return 6
    contagem = (f"{r['acordos']} acordos, {r['anexos']} anexos, {r['analises']} análises, "
                f"{r['conferencias']} conferências e {r['pastas_pdf']} pastas de PDF")
    if not args.confirmar:
        print(f"Seria arquivado: {contagem}. Nada foi alterado. Rode de novo com --confirmar, com o backend parado.")
        return 0
    print(f"Arquivado: {contagem}.")
    print(f"Cópia do banco: {r['copia']}")
    print(f"PDFs dos acordos: {r['pasta_pdfs']}")
    if not r["compactado"]:
        print(_aviso_compactacao(r))
        return 6
    return 0


def _aviso_compactacao(r: dict) -> str:
    return (f"Aviso: o banco não foi compactado (erro {r['erro_compactacao']}); o que foi apagado pode continuar no "
            "arquivo. Rode de novo com --confirmar, com o backend parado: sem acordos, o comando só compacta.")


if __name__ == "__main__":
    raise SystemExit(main())
