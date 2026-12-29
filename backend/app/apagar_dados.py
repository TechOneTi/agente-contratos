from __future__ import annotations

import argparse
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apaga os dados locais de um contrato ou todos os dados. Sem --confirmar, só mostra o que seria apagado.", formatter_class=argparse.RawDescriptionHelpFormatter)
    alvo = parser.add_mutually_exclusive_group(required=True)
    alvo.add_argument("--contrato", type=int, help="AgreementHeaderId do contrato a apagar")
    alvo.add_argument("--tudo", action="store_true", help="apaga o banco e as pastas de contrato")
    parser.add_argument("--data-dir", help="pasta de dados (padrão: DATA_DIR do .env)")
    parser.add_argument("--db", help="caminho do banco (padrão: o do .env)")
    parser.add_argument("--pdfs", help="pasta dos PDFs (padrão: a do .env)")
    parser.add_argument("--porta", type=int, default=8000, help="porta do backend a conferir (0 = não conferir)")
    parser.add_argument("--confirmar", action="store_true", help="apaga de verdade (sem isto, só mostra)")
    args = parser.parse_args(argv)

    from app.dados import AreaProibida, apagar_contrato, apagar_tudo, backend_no_ar, validar_area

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

    if args.tudo:
        if not args.confirmar:
            print("Seria apagado: o banco e as pastas de contrato dos PDFs. Rode de novo com --confirmar.")
            return 0
        print(f"Apagado: {apagar_tudo(pdf_dir, db_file, data_dir)}")
        return 0

    if not db_file.is_file():
        print("Banco não encontrado.")
        return 1
    if not args.confirmar:
        print(f"Seria apagado: contrato {args.contrato} (banco, logs de jobs e {pdf_dir / str(args.contrato)}). "
              "Rode de novo com --confirmar.")
        return 0
    from app.db import init_db

    init_db(db_file)
    print(f"Apagado: {apagar_contrato(args.contrato, pdf_dir)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
