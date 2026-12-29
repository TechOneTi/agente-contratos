from __future__ import annotations

import argparse
import importlib.metadata
import re
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path

try:
    from packaging.requirements import InvalidRequirement, Requirement
except ImportError:
    Requirement = None
    InvalidRequirement = None

PADRAO_LINHA = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[([A-Za-z0-9._,\s-]*)\])?\s*==\s*([A-Za-z0-9][A-Za-z0-9.+!_-]*)\s*(?:#.*)?$"
)

FERRAMENTAS_DO_VENV = frozenset({"pip", "setuptools", "wheel"})


@dataclass(frozen=True)
class Requisito:
    nome: str
    extras: frozenset[str]
    versao: str
    linha: int


def canonico(nome: str) -> str:
    return re.sub(r"[-_.]+", "-", nome).lower()


def ler_requirements(texto: str) -> list[Requisito]:
    requisitos = []
    for n, linha in enumerate(texto.splitlines(), start=1):
        limpa = linha.strip()
        if not limpa or limpa.startswith("#"):
            continue
        m = PADRAO_LINHA.match(linha)
        if not m:
            raise ValueError(f"linha {n}: use nome==versão (versão fixa)")
        extras = m.group(2) or ""
        requisitos.append(
            Requisito(
                nome=canonico(m.group(1)),
                extras=frozenset(canonico(e.strip()) for e in extras.split(",") if e.strip()),
                versao=m.group(3),
                linha=n,
            )
        )
    return requisitos


def conferir_versoes(requisitos: list[Requisito], versoes: dict[str, str]) -> list[str]:
    problemas = []
    for r in requisitos:
        if r.nome not in versoes:
            problemas.append(f"{r.nome}: não instalado")
        elif versoes[r.nome] != r.versao:
            problemas.append(f"{r.nome}: instalado {versoes[r.nome]}, requirements pede {r.versao}")
    return problemas


def fecho_dependencias(requisitos: list[Requisito], dependencias: dict[str, list[str]]) -> set[str]:
    visitados: dict[str, frozenset[str]] = {}
    fila: deque[tuple[str, frozenset[str]]] = deque((r.nome, r.extras) for r in requisitos)
    while fila:
        nome, extras = fila.popleft()
        if nome not in dependencias:
            continue
        anteriores = visitados.get(nome, frozenset())
        if nome in visitados and extras <= anteriores:
            continue
        pedidos = anteriores | extras
        visitados[nome] = pedidos
        for texto in dependencias[nome] or []:
            try:
                req = Requirement(texto)
            except InvalidRequirement:
                continue
            if req.marker is None or any(req.marker.evaluate({"extra": e}) for e in pedidos | {""}):
                fila.append((canonico(req.name), frozenset(canonico(e) for e in req.extras)))
    return set(visitados)


def pacotes_sobrando(requisitos: list[Requisito], dependencias: dict[str, list[str]]) -> list[str]:
    fecho = fecho_dependencias(requisitos, dependencias)
    return sorted(n for n in dependencias if n not in fecho and n not in FERRAMENTAS_DO_VENV)


def indiretas_por_direta(requisitos: list[Requisito], dependencias: dict[str, list[str]]) -> dict[str, list[str]]:
    diretos = {r.nome for r in requisitos}
    return {r.nome: sorted(fecho_dependencias([r], dependencias) - diretos) for r in requisitos}


def _linha(status: str, texto: str) -> None:
    print(f"{status:<6} {texto}")


def _instrucao(texto: str) -> None:
    print(f"       → {texto}")


def _ler_venv() -> tuple[dict[str, str], dict[str, list[str]]]:
    instalados: dict[str, str] = {}
    dependencias: dict[str, list[str]] = {}
    for dist in importlib.metadata.distributions():
        nome = dist.metadata.get("Name")
        if not nome:
            continue
        chave = canonico(nome)
        if chave in instalados:
            continue
        instalados[chave] = dist.version
        dependencias[chave] = list(dist.requires or [])
    return instalados, dependencias


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Confere o venv contra o requirements.txt (versões fixadas e sobras).")
    p.add_argument("requirements", help="caminho do requirements.txt")
    p.add_argument("--detalhar", action="store_true", help="lista as indiretas de cada pacote direto")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if Requirement is None:
        _linha("FALTA", "Dependências do backend: pacote packaging ausente no venv")
        _instrucao("rode: npm run setup")
        return 1

    caminho = Path(args.requirements)
    try:
        if not caminho.is_file():
            _linha("FALTA", f"Dependências do backend: requirements.txt não encontrado ({caminho})")
            _instrucao("confira o caminho do requirements.txt (variável REQUIREMENTS_TXT)")
            return 1
        texto = caminho.read_text(encoding="utf-8-sig")
    except PermissionError:
        _linha("FALTA", f"Dependências do backend: requirements.txt sem permissão de leitura ({caminho})")
        _instrucao("confira a permissão de leitura do arquivo (variável REQUIREMENTS_TXT)")
        return 1
    except UnicodeDecodeError:
        _linha("FALTA", f"Dependências do backend: requirements.txt não está em UTF-8 ({caminho})")
        _instrucao("salve o requirements.txt em UTF-8")
        return 1
    except OSError as erro:
        _linha(
            "FALTA",
            f"Dependências do backend: requirements.txt não pôde ser lido ({caminho}: {type(erro).__name__})",
        )
        _instrucao("confira o arquivo (variável REQUIREMENTS_TXT)")
        return 1
    try:
        requisitos = ler_requirements(texto)
    except ValueError as erro:
        _linha("FALTA", f"Dependências do backend: requirements.txt inválido ({erro})")
        _instrucao("corrija o requirements.txt")
        return 1
    if not requisitos:
        _linha("FALTA", f"Dependências do backend: requirements.txt sem nenhuma dependência fixada ({caminho})")
        _instrucao("confira o requirements.txt (variável REQUIREMENTS_TXT)")
        return 1

    instalados, dependencias = _ler_venv()
    problemas = conferir_versoes(requisitos, instalados)
    if problemas:
        _linha("FALTA", "Dependências do backend: " + "; ".join(problemas))
        _instrucao("rode: npm run setup")
        return 1

    diretos = {r.nome for r in requisitos}
    indiretas = fecho_dependencias(requisitos, dependencias) - diretos
    _linha(
        "OK",
        f"Dependências do backend: {len(requisitos)} pacote(s) do requirements.txt nas versões fixadas "
        f"(+ {len(indiretas)} indireta(s))",
    )

    sobra = pacotes_sobrando(requisitos, dependencias)
    if sobra:
        _linha("AVISO", f"Pacotes sobrando no venv: {', '.join(sobra)} (não removidos)")
        _instrucao(
            "não estão no requirements.txt nem são exigidos por ele: decida se entram no requirements.txt "
            "ou saem do venv"
        )
    else:
        _linha("OK", "Pacotes sobrando no venv: nenhum")

    if args.detalhar:
        por_direta = indiretas_por_direta(requisitos, dependencias)
        for r in requisitos:
            lista = por_direta[r.nome]
            _linha("INFO", f"{r.nome} {instalados[r.nome]} traz: {', '.join(lista) if lista else 'nada'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
