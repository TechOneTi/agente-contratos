import argparse
import sys
from datetime import date
from pathlib import Path

from app.avaliacao.avaliar import (
    MODO_ARMAZENADO, MODOS, OCR_MINIMO_PADRAO, ErroAvaliacao, avaliar, caminho_padrao, gerar_relatorio,
    gravar_relatorio,
)


def _caminho(valor: str, descricao: str) -> Path:
    if not valor.strip():
        raise ErroAvaliacao(f"caminho vazio para {descricao}: informe o caminho. Nada foi lido nem gravado.")
    return Path(valor)


def _checar_destino(destino: Path, db: Path) -> None:
    if destino.is_dir():
        raise ErroAvaliacao(f"{destino} é uma pasta: informe o nome do arquivo .md em --saida.")
    if not destino.parent.is_dir():
        raise ErroAvaliacao(f"a pasta de {destino} não existe. Crie-a ou escolha outro --saida.")
    if destino.resolve() == db.resolve():
        raise ErroAvaliacao("--saida aponta para o banco. O relatório não grava por cima do banco: escolha outro "
                            "caminho.")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        self.exit(2, f"Erro: {message}\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="python -m app.avaliacao",
                     description="Avaliação do acerto da IA contra o gabarito validado.")
    sub = parser.add_subparsers(dest="comando", required=True)
    r = sub.add_parser("rodar", help="mede o acerto por campo e grava o relatório Markdown (nunca sobrescreve)")
    r.add_argument("--gabarito", required=True,
                   help="pasta com contratos.csv e anexos.csv validados (ex.: data/avaliacao/)")
    r.add_argument("--db", required=True, help="banco SQLite (ex.: data/contratos.db); aberto só para leitura")
    r.add_argument("--modo", choices=MODOS, default=MODO_ARMAZENADO,
                   help="armazenado (padrão): lê as análises do banco, sem IA; mock: IA simulada; "
                        "real: IA de verdade (exige --confirmo-uso-ia)")
    r.add_argument("--saida", help="arquivo .md do relatório (padrão: data/relatorios/"
                                   "AAAA-MM-DD-avaliacao.md)")
    r.add_argument("--confirmo-uso-ia", action="store_true",
                   help="obrigatório com --modo real: a IA de verdade gasta a assinatura e envia o texto dos contratos")
    r.add_argument("--ocr-minimo", type=float, default=OCR_MINIMO_PADRAO,
                   help="confiança mínima do OCR, de 0 a 100 (abaixo disso a página conta como baixa confiança)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as saida:
        return saida.code if isinstance(saida.code, int) else 2

    hoje = date.today()
    try:
        gabarito = _caminho(args.gabarito, "o gabarito (--gabarito)")
        db = _caminho(args.db, "o banco (--db)")
        destino = Path(args.saida) if args.saida else caminho_padrao(hoje)
        _checar_destino(destino, db)
        resultado = avaliar(gabarito, db, args.modo, args.ocr_minimo, hoje, confirmo_uso_ia=args.confirmo_uso_ia)
        gravado = gravar_relatorio(gerar_relatorio(resultado), destino)
    except ErroAvaliacao as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 2
    except OSError as erro:
        print(f"Erro: não foi possível gravar o relatório ({erro.strerror or type(erro).__name__}). Confira a pasta "
              "e a permissão de escrita.", file=sys.stderr)
        return 2
    print(f"Avaliação gravada em {gravado}: {resultado.contratos} contratos, "
          f"{resultado.documentos['conferidos']} documentos.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
