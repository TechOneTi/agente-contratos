from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.pdf_text import eh_pdf
from app.sonda_pdf import sondar_pdf_isolado

VERSAO_DIAGNOSTICO = 1
VAZIO = "(vazio)"
COLUNAS_OPCIONAIS = ("categoria", "leitura_origem", "confianca_ocr_media", "paginas_baixa_confianca")
COLUNAS_LEITURA_NOVA = ("leitura_origem", "confianca_ocr_media", "paginas_baixa_confianca")
TABELAS_OBRIGATORIAS = ("contratos", "anexos", "analises")
TAMANHO_BLOCO_SHA256 = 1024 * 1024
EXTENSOES_CONHECIDAS = frozenset({
    "pdf", "doc", "docx", "xls", "xlsx", "xlsm", "ppt", "pptx", "odt", "ods", "rtf", "txt", "csv", "html", "htm",
    "xml", "eml", "msg", "zip", "rar", "7z", "png", "jpg", "jpeg", "gif", "tif", "tiff", "bmp", "webp", "heic",
})

ROTULOS_ANEXO = {
    "anexo": "Anexo",
    "contrato": "Contrato",
    "numero": "Número",
    "categoria": "Categoria",
    "content_type": "Tipo",
    "extensao": "Extensão",
    "download_status": "Download",
    "texto_status": "Status do texto",
    "paginas": "Páginas",
    "caracteres": "Caracteres",
    "type3_sem_tounicode": "Type 3 sem ToUnicode",
    "prop_legivel": "Legível",
    "prop_palavras_comuns": "Palavras comuns",
    "erro_sonda": "Erro da sonda",
    "leitura_origem": "Origem da leitura",
    "confianca_ocr_media": "Confiança OCR (média)",
    "paginas_baixa_confianca": "Páginas com baixa confiança",
}


class ErroDiagnostico(Exception):
    pass


def _erro_de_abertura(erro: BaseException) -> ErroDiagnostico:
    return ErroDiagnostico(
        f"não foi possível abrir o banco ({type(erro).__name__}). Confira o caminho, a permissão de leitura e se o "
        "arquivo é um banco SQLite íntegro que não está sendo gravado por outro programa."
    )


def abrir_somente_leitura(db: Path) -> sqlite3.Connection:
    try:
        return sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    except (OSError, sqlite3.Error) as erro:
        raise _erro_de_abertura(erro) from None


def _abrir_validado(db: Path) -> sqlite3.Connection:
    try:
        existe = db.is_file()
    except OSError as erro:
        raise _erro_de_abertura(erro) from None
    if not existe:
        raise ErroDiagnostico(
            f"Banco não encontrado: {db}. Confira o caminho do --db (ex.: data/contratos.db, "
            "a partir da pasta backend/)."
        )
    con = abrir_somente_leitura(db)
    try:
        tabelas = {linha[0] for linha in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError as e:
        con.close()
        if "not a database" in str(e):
            raise ErroDiagnostico(f"{db} não é um banco SQLite. Confira o caminho do --db.") from None
        raise _erro_de_abertura(e) from None
    faltam = [t for t in TABELAS_OBRIGATORIAS if t not in tabelas]
    if faltam:
        con.close()
        raise ErroDiagnostico(
            f"O banco não tem as tabelas {', '.join(faltam)}. Use o banco do app (data/contratos.db)."
        )
    return con


def _colunas(con: sqlite3.Connection, tabela: str) -> set[str]:
    return {linha[1] for linha in con.execute(f"PRAGMA table_info({tabela})")}


def _escalar(con: sqlite3.Connection, sql: str):
    return con.execute(sql).fetchone()[0]


def _contagens(con: sqlite3.Connection, sql: str) -> dict:
    return {chave: n for chave, n in con.execute(sql)}


def extensao_normalizada(file_name: str | None) -> str:
    if not file_name:
        return "-"
    nome = re.split(r"[\\/]", file_name)[-1]
    if "." not in nome:
        return "-"
    ext = re.sub(r"[^a-z0-9]", "", nome.rsplit(".", 1)[1].lower())
    if not ext:
        return "-"
    return ext if ext in EXTENSOES_CONHECIDAS else "outra"


def _arquivo_regular(local_path: str | None) -> Path | None:
    if not local_path:
        return None
    caminho = Path(local_path)
    try:
        if caminho.is_symlink() or not caminho.is_file():
            return None
    except OSError:
        return None
    return caminho


def _sha256(caminho: Path) -> str:
    h = hashlib.sha256()
    fd = os.open(caminho, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        for bloco in iter(lambda: f.read(TAMANHO_BLOCO_SHA256), b""):
            h.update(bloco)
    return h.hexdigest()


def coletar(db: Path, analisar_arquivos: bool = True) -> dict:
    db = Path(db).resolve()
    con = _abrir_validado(db)
    try:
        return _coletar(con, db, analisar_arquivos)
    finally:
        con.close()


def _coletar(con: sqlite3.Connection, db: Path, analisar_arquivos: bool) -> dict:
    colunas_anexos = _colunas(con, "anexos")
    colunas_contratos = _colunas(con, "contratos")
    opcionais = [c for c in COLUNAS_OPCIONAIS if c in colunas_anexos]
    tem_categoria = "categoria" in colunas_anexos
    leitura_presentes = [c for c in COLUNAS_LEITURA_NOVA if c in colunas_anexos]

    contratos_por_origem = None
    if "origem" in colunas_contratos:
        contratos_por_origem = _contagens(
            con, f"SELECT COALESCE(origem,'{VAZIO}'), COUNT(*) FROM contratos GROUP BY 1 ORDER BY 1")

    por_categoria = None
    if tem_categoria:
        por_categoria = {}
        for categoria, status, n in con.execute(
            f"SELECT COALESCE(categoria,'{VAZIO}'), COALESCE(texto_status,'{VAZIO}'), COUNT(*) "
            "FROM anexos GROUP BY 1, 2 ORDER BY 1, 2"
        ):
            por_categoria.setdefault(categoria, {})[status] = n

    paginas_caracteres = {
        status: {"anexos": n, "paginas": paginas, "caracteres": caracteres}
        for status, n, paginas, caracteres in con.execute(
            f"SELECT COALESCE(texto_status,'{VAZIO}'), COUNT(*), SUM(COALESCE(paginas,0)), "
            "SUM(COALESCE(LENGTH(texto_extraido),0)) FROM anexos GROUP BY 1 ORDER BY 1"
        )
    }

    ia = {
        "contratos_com_analise": _escalar(
            con, "SELECT COUNT(DISTINCT agreement_header_id) FROM analises WHERE analisado_em IS NOT NULL"),
        "contratos_com_motivo_sem_analise": _escalar(
            con, "SELECT COUNT(DISTINCT agreement_header_id) FROM analises WHERE motivo_sem_analise IS NOT NULL"),
        "contratos_sem_registro_de_analise": _escalar(
            con,
            "SELECT COUNT(*) FROM contratos k WHERE NOT EXISTS "
            "(SELECT 1 FROM analises a WHERE a.agreement_header_id = k.agreement_header_id)",
        ),
        "precisa_revisao": _escalar(con, "SELECT COUNT(*) FROM analises WHERE precisa_revisao = 1"),
    }

    colunas_sql = [
        "a.attached_document_id", "a.agreement_header_id", "k.agreement_number", "a.file_name",
        "a.content_type", "a.download_status", "a.local_path", "a.texto_status", "a.paginas",
        "COALESCE(LENGTH(a.texto_extraido),0)",
        "a.categoria" if tem_categoria else "NULL",
        *[f"a.{c}" for c in leitura_presentes],
    ]
    linhas = con.execute(
        f"SELECT {', '.join(colunas_sql)} FROM anexos a "
        "LEFT JOIN contratos k ON k.agreement_header_id = a.agreement_header_id "
        "ORDER BY k.agreement_number, a.attached_document_id"
    ).fetchall()
    anexos_brutos = [
        {
            "anexo": r[0], "contrato": r[1], "numero": r[2], "file_name": r[3], "content_type": r[4],
            "download_status": r[5], "local_path": r[6], "texto_status": r[7], "paginas": r[8],
            "caracteres": r[9], "categoria": r[10],
            **{c: r[11 + i] for i, c in enumerate(leitura_presentes)},
        }
        for r in linhas
    ]

    arquivos = None
    sondas: dict[int, object] = {}
    if analisar_arquivos:
        arquivos, sondas = _analisar_arquivos(anexos_brutos)

    anexos = [_linha_anexo(a, sondas.get(a["anexo"]), tem_categoria, leitura_presentes) for a in anexos_brutos]

    leitura_nova = None
    if leitura_presentes:
        leitura_nova = {
            "por_leitura_origem": _contagens(
                con, f"SELECT COALESCE(leitura_origem,'{VAZIO}'), COUNT(*) FROM anexos GROUP BY 1 ORDER BY 1")
            if "leitura_origem" in leitura_presentes else None,
            "confianca_ocr_media_media": _arredondar(
                _escalar(con, "SELECT AVG(confianca_ocr_media) FROM anexos"), 2)
            if "confianca_ocr_media" in leitura_presentes else None,
            "paginas_baixa_confianca_total": _escalar(
                con, "SELECT SUM(COALESCE(paginas_baixa_confianca,0)) FROM anexos")
            if "paginas_baixa_confianca" in leitura_presentes else None,
        }

    return {
        "versao": VERSAO_DIAGNOSTICO,
        "gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "banco": str(db),
        "arquivos_analisados": analisar_arquivos,
        "colunas_opcionais": opcionais,
        "contratos_total": _escalar(con, "SELECT COUNT(*) FROM contratos"),
        "contratos_por_origem": contratos_por_origem,
        "anexos_total": _escalar(con, "SELECT COUNT(*) FROM anexos"),
        "anexos_por_download_status": _contagens(
            con, f"SELECT COALESCE(download_status,'{VAZIO}'), COUNT(*) FROM anexos GROUP BY 1 ORDER BY 1"),
        "anexos_por_texto_status": _contagens(
            con, f"SELECT COALESCE(texto_status,'{VAZIO}'), COUNT(*) FROM anexos GROUP BY 1 ORDER BY 1"),
        "anexos_por_content_type": _contagens(
            con, f"SELECT COALESCE(content_type,'{VAZIO}'), COUNT(*) FROM anexos GROUP BY 1 ORDER BY 1"),
        "anexos_por_categoria_e_texto_status": por_categoria,
        "paginas_caracteres_por_texto_status": paginas_caracteres,
        "ia": ia,
        "arquivos": arquivos,
        "leitura_nova": leitura_nova,
        "anexos": anexos,
    }


def _analisar_arquivos(anexos_brutos: list[dict]) -> tuple[dict, dict[int, object]]:
    sem_arquivo = 0
    por_hash: dict[str, list[int]] = {}
    arquivos_locais: dict[int, Path] = {}
    for a in anexos_brutos:
        if a["download_status"] != "baixado":
            continue
        caminho = _arquivo_regular(a["local_path"])
        if caminho is None:
            sem_arquivo += 1
            continue
        try:
            digest = _sha256(caminho)
        except OSError:
            sem_arquivo += 1
            continue
        por_hash.setdefault(digest, []).append(a["anexo"])
        arquivos_locais[a["anexo"]] = caminho

    grupos = sorted((sorted(ids) for ids in por_hash.values() if len(ids) > 1), key=lambda g: g[0])
    arquivos = {
        "baixados_sem_arquivo_local": sem_arquivo,
        "duplicados_grupos": len(grupos),
        "duplicados_anexos": sum(len(g) for g in grupos),
        "duplicados": grupos,
    }

    sondas: dict[int, object] = {}
    for a in anexos_brutos:
        caminho = arquivos_locais.get(a["anexo"])
        if caminho is not None and eh_pdf(a["file_name"], a["content_type"]):
            sondas[a["anexo"]] = sondar_pdf_isolado(caminho)
    return arquivos, sondas


def _arredondar(valor, casas: int):
    return None if valor is None else round(valor, casas)


def _linha_anexo(a: dict, sonda, tem_categoria: bool, leitura_presentes: list[str]) -> dict:
    linha = {
        "anexo": a["anexo"],
        "contrato": a["contrato"],
        "numero": a["numero"],
        "categoria": a["categoria"] if tem_categoria else None,
        "content_type": a["content_type"],
        "extensao": extensao_normalizada(a["file_name"]),
        "download_status": a["download_status"],
        "texto_status": a["texto_status"],
        "paginas": a["paginas"],
        "caracteres": a["caracteres"],
        "type3_sem_tounicode": sonda.fontes_type3_sem_tounicode if sonda else None,
        "prop_legivel": _arredondar(sonda.prop_legivel, 3) if sonda else None,
        "prop_palavras_comuns": _arredondar(sonda.prop_palavras_comuns, 3) if sonda else None,
        "erro_sonda": sonda.erro if sonda else None,
    }
    for c in leitura_presentes:
        linha[c] = a[c]
    return linha


def _celula(valor) -> str:
    if valor is None:
        return "-"
    return str(valor).replace("|", "\\|").replace("\n", " ")


def _tabela(cabecalhos: list[str], linhas: list[list]) -> str:
    saida = ["| " + " | ".join(cabecalhos) + " |", "|" + "---|" * len(cabecalhos)]
    for linha in linhas:
        saida.append("| " + " | ".join(_celula(v) for v in linha) + " |")
    return "\n".join(saida)


def _pct(valor) -> str | None:
    return None if valor is None else f"{valor * 100:.1f}%".replace(".", ",")


def _dec(valor, casas: int = 1) -> str | None:
    return None if valor is None else f"{valor:.{casas}f}".replace(".", ",")


def _secao(titulo: str, corpo: str) -> str:
    return f"## {titulo}\n\n{corpo}\n"


def _tabela_contagens(cabecalhos: tuple[str, str], contagens: dict) -> str:
    if not contagens:
        return "_Nenhum registro._"
    return _tabela(list(cabecalhos), [[k, v] for k, v in contagens.items()])


def gerar_markdown(dados: dict) -> str:
    secoes = ["# Diagnóstico de leitura\n"]
    arquivos_analisados = dados["arquivos_analisados"]
    origem = [
        ["Gerado em (UTC)", dados["gerado_em"]],
        ["Banco", dados["banco"]],
        ["Versão do diagnóstico", dados["versao"]],
        ["Arquivos analisados (SHA-256 e PDFs)", "sim" if arquivos_analisados else "não (--sem-arquivos)"],
        ["Colunas opcionais presentes", ", ".join(dados["colunas_opcionais"]) or "nenhuma"],
    ]
    secoes.append(_secao("Origem", _tabela(["Item", "Valor"], origem)))

    totais = [["Contratos", dados["contratos_total"]], ["Anexos", dados["anexos_total"]]]
    corpo_totais = _tabela(["Item", "Quantidade"], totais)
    if dados["contratos_por_origem"] is not None:
        corpo_totais += "\n\n**Contratos por origem**\n\n" + _tabela_contagens(
            ("Origem do contrato", "Contratos"), dados["contratos_por_origem"])
    secoes.append(_secao("Totais", corpo_totais))

    secoes.append(_secao("Anexos por download", _tabela_contagens(
        ("Download", "Anexos"), dados["anexos_por_download_status"])))
    secoes.append(_secao("Anexos por status do texto", _tabela_contagens(
        ("Status do texto", "Anexos"), dados["anexos_por_texto_status"])))
    secoes.append(_secao("Anexos por tipo (content_type)", _tabela_contagens(
        ("Tipo", "Anexos"), dados["anexos_por_content_type"])))

    if dados["anexos_por_categoria_e_texto_status"] is not None:
        linhas = [[cat, status, n]
                  for cat, por_status in dados["anexos_por_categoria_e_texto_status"].items()
                  for status, n in por_status.items()]
        secoes.append(_secao("Por categoria", _tabela(["Categoria", "Status do texto", "Anexos"], linhas)))

    linhas = [[status, v["anexos"], v["paginas"], v["caracteres"]]
              for status, v in dados["paginas_caracteres_por_texto_status"].items()]
    secoes.append(_secao("Páginas e caracteres por status",
                         _tabela(["Status do texto", "Anexos", "Páginas", "Caracteres"], linhas)))

    ia = dados["ia"]
    secoes.append(_secao("IA", _tabela(["Item", "Contratos"], [
        ["Com análise", ia["contratos_com_analise"]],
        ["Com motivo para não analisar", ia["contratos_com_motivo_sem_analise"]],
        ["Sem nenhum registro de análise", ia["contratos_sem_registro_de_analise"]],
        ["Análises marcadas para revisão", ia["precisa_revisao"]],
    ])))

    if dados["arquivos"] is not None:
        arq = dados["arquivos"]
        corpo = _tabela(["Item", "Quantidade"], [
            ["Baixados sem arquivo local (ausente ou link)", arq["baixados_sem_arquivo_local"]],
            ["Grupos de duplicados (mesmo SHA-256)", arq["duplicados_grupos"]],
            ["Anexos em duplicados", arq["duplicados_anexos"]],
        ])
        if arq["duplicados"]:
            corpo += "\n\n" + _tabela(["Grupo", "Anexos (IDs)"], [
                [i, ", ".join(str(x) for x in grupo)] for i, grupo in enumerate(arq["duplicados"], start=1)])
        secoes.append(_secao("Arquivos e duplicados", corpo))

    if dados["leitura_nova"] is not None:
        nova = dados["leitura_nova"]
        linhas = []
        if nova["por_leitura_origem"] is not None:
            linhas += [[f"Origem {k}", n] for k, n in nova["por_leitura_origem"].items()]
        if nova["confianca_ocr_media_media"] is not None:
            linhas.append(["Confiança média do OCR (média dos anexos)", _dec(nova["confianca_ocr_media_media"], 1)])
        if nova["paginas_baixa_confianca_total"] is not None:
            linhas.append(["Páginas com baixa confiança (total)", nova["paginas_baixa_confianca_total"]])
        secoes.append(_secao("Leitura nova", _tabela(["Item", "Valor"], linhas)))

    colunas = ["anexo", "contrato", "numero"]
    if "categoria" in dados["colunas_opcionais"]:
        colunas.append("categoria")
    colunas += ["content_type", "extensao", "download_status", "texto_status", "paginas", "caracteres",
                "type3_sem_tounicode", "prop_legivel", "prop_palavras_comuns", "erro_sonda"]
    colunas += [c for c in COLUNAS_LEITURA_NOVA if c in dados["colunas_opcionais"]]
    linhas = []
    for a in dados["anexos"]:
        linha = []
        for c in colunas:
            valor = a[c]
            if c in ("prop_legivel", "prop_palavras_comuns"):
                valor = _pct(valor)
            elif c == "confianca_ocr_media":
                valor = _dec(valor, 1)
            linha.append(valor)
        linhas.append(linha)
    secoes.append(_secao("Por anexo", _tabela([ROTULOS_ANEXO[c] for c in colunas], linhas)
                         if linhas else "_Nenhum anexo._"))
    return "\n".join(secoes)


def _recusa_destinos(saida: str | None, json_: str | None, db: Path) -> str | None:
    banco = db.resolve()
    protegidos = [banco] + [banco.with_name(banco.name + sufixo) for sufixo in ("-wal", "-shm", "-journal")]
    for opcao, caminho in (("--saida", saida), ("--json", json_)):
        if caminho == "":
            return f"{opcao} está vazio. Informe o caminho de um arquivo (ex.: {opcao} dados.json)."
    destinos = [(opcao, Path(caminho)) for opcao, caminho in (("--saida", saida), ("--json", json_))
                if caminho is not None]
    try:
        for opcao, caminho in destinos:
            pasta = caminho.resolve().parent
            if not pasta.is_dir():
                return f"a pasta {pasta} não existe. Crie-a ou escolha outro caminho para --saida/--json."
            if caminho.is_symlink():
                return (f"{opcao} aponta para um link simbólico. "
                        "Use o caminho de um arquivo comum (o link não é seguido).")
            existe = caminho.exists()
            if existe and not caminho.is_file():
                return f"{opcao} já existe e não é um arquivo comum. Escolha outro caminho."
            alvo = caminho.resolve()
            for protegido in protegidos:
                if alvo == protegido or (existe and protegido.exists() and os.path.samefile(caminho, protegido)):
                    return (f"{opcao} aponta para o banco (ou para o -wal, -shm ou -journal dele). O diagnóstico "
                            "não grava por cima do banco: escolha outro caminho.")
        if len(destinos) == 2:
            (_, a), (_, b) = destinos
            if a.resolve() == b.resolve() or (a.exists() and b.exists() and os.path.samefile(a, b)):
                return "--saida e --json apontam para o mesmo arquivo. Use dois caminhos diferentes."
    except OSError as erro:
        return (f"não foi possível verificar o caminho de --saida/--json ({erro.strerror or type(erro).__name__}). "
                "Confira a pasta e a permissão.")
    return None


def _gravar_privado(caminho: Path, texto: str) -> None:
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(texto)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Diagnóstico de leitura dos anexos (somente leitura, sem texto de contrato).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Sem --saida nem --json, o Markdown sai no stdout. Com eles, grava os arquivos e mostra uma linha por arquivo.",
    )
    parser.add_argument("--db", required=True, help="caminho do banco SQLite (ex.: data/contratos.db)")
    parser.add_argument("--saida", help="grava o relatório em Markdown neste arquivo (permissão 0600)")
    parser.add_argument("--json", help="grava os dados em JSON neste arquivo (permissão 0600)")
    parser.add_argument("--sem-arquivos", action="store_true",
                        help="não calcula SHA-256 nem lê os PDFs (rápido; sem a seção de arquivos)")
    args = parser.parse_args(argv)

    db = Path(args.db)
    motivo = _recusa_destinos(args.saida, args.json, db)
    if motivo:
        print(f"Erro: {motivo}", file=sys.stderr)
        return 2

    try:
        _abrir_validado(db).close()
    except ErroDiagnostico as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1

    try:
        dados = coletar(db, analisar_arquivos=not args.sem_arquivos)
    except ErroDiagnostico as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    except sqlite3.Error as erro:
        print(f"Erro: não foi possível ler o banco ({type(erro).__name__}). Se o app estiver gravando, "
              "tente de novo.", file=sys.stderr)
        return 1

    if not args.saida and not args.json:
        sys.stdout.write(gerar_markdown(dados))
        return 0

    try:
        if args.saida:
            _gravar_privado(Path(args.saida), gerar_markdown(dados))
            print(f"Gravado: {Path(args.saida).resolve()}")
        if args.json:
            _gravar_privado(Path(args.json), json.dumps(dados, ensure_ascii=False, indent=2) + "\n")
            print(f"Gravado: {Path(args.json).resolve()}")
    except OSError as erro:
        print(f"Erro: não foi possível gravar o arquivo ({erro.strerror or type(erro).__name__}). "
              "Confira a pasta e a permissão de escrita.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
