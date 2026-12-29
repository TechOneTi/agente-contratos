from __future__ import annotations

import argparse
import csv
import io
import os
import re
import sqlite3
import stat
import sys
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.contratos_ec import CATEGORIAS_DOCUMENTO, ORIGEM_CONTRATO
from app.csv_seguro import celula_segura
from app.diagnostico_leitura import ErroDiagnostico, abrir_somente_leitura

ARQUIVO_CONTRATOS = "contratos.csv"
ARQUIVO_ANEXOS = "anexos.csv"
COLUNAS_CONTRATOS = ["Origem", "ContratoId", "Versao", "Numero", "contrato_principal_presente", "indice_reajuste",
    "indice_detalhe", "periodicidade", "confidencialidade", "lgpd", "vigencia_tipo", "data_fim_vigencia",
    "evidencias", "quem_conferiu", "conferido_em", "observacao"]
COLUNAS_ANEXOS = ["AttachedDocumentId", "Origem", "ContratoId", "Versao", "Numero", "categoria_oracle", "arquivo",
    "tipo_documento", "data_documento", "legivel_para_humano", "observacao"]

INDICES = ("IPCA", "IGP-M", "INPC", "INCC", "outro", "sem_reajuste", "nao_encontrado")
PERIODICIDADES = ("anual", "outro")
PRESENCA = ("sim", "ausente", "indeterminado")
VIGENCIA_TIPOS = ("data", "indeterminada", "renovacao_automatica", "nao_encontrada")
TIPOS_DOCUMENTO = ("contrato", "aditivo", "distrato", "proposta", "email", "notificacao", "planilha", "ata",
                   "nota_fiscal", "outro")
SIM_NAO = ("sim", "nao")

MAX_CURTO = 100
MAX_LONGO = 2000
MAX_ID = 2**63 - 1
MAX_BYTES_CSV = 50 * 1024 * 1024

RESPOSTA_CONTRATO = ("contrato_principal_presente", "indice_reajuste", "indice_detalhe", "periodicidade",
    "confidencialidade", "lgpd", "vigencia_tipo", "data_fim_vigencia", "evidencias", "conferido_em")
OBRIGATORIAS_CONTRATO = ("contrato_principal_presente", "indice_reajuste", "confidencialidade", "lgpd",
    "vigencia_tipo", "evidencias", "conferido_em")
RESPOSTA_ANEXO = ("data_documento", "legivel_para_humano")

_SEM_REAJUSTE = ("sem_reajuste", "nao_encontrado")

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_BOM = "﻿"


class ErroGabarito(Exception):
    pass


class ChaveContrato(BaseModel):
    origem: str
    contrato_id: int
    versao: int | None
    numero: str | None


class LinhaContrato(BaseModel):
    linha: int
    chave: ChaveContrato
    conferido: bool
    contrato_principal_presente: Literal["sim", "nao"] | None
    indice_reajuste: str | None
    indice_detalhe: str | None
    periodicidade: str | None
    confidencialidade: str | None
    lgpd: str | None
    vigencia_tipo: str | None
    data_fim_vigencia: date | None
    evidencias: str | None
    quem_conferiu: str | None
    conferido_em: date | None
    observacao: str | None


class LinhaAnexo(BaseModel):
    linha: int
    attached_document_id: int
    chave: ChaveContrato
    conferido: bool
    categoria_oracle: str | None
    tipo_documento: str | None
    data_documento: date | None
    legivel_para_humano: Literal["sim", "nao"] | None
    observacao: str | None


@dataclass
class ResultadoValidacao:
    contratos: list[LinhaContrato]
    anexos: list[LinhaAnexo]
    erros: list[str]

    @property
    def ok(self) -> bool:
        return not self.erros


@dataclass(frozen=True)
class _ContratoBanco:
    origem: str | None
    versao: int | None
    numero: str | None


@dataclass(frozen=True)
class _AnexoBanco:
    contrato_id: int
    status: str
    categoria: str | None
    arquivo: str | None


def normalizar(v: str | None) -> str:
    texto = (v or "").strip().lstrip("'").strip()
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[\s_]+", " ", texto.lower()).strip()


_RE_DATA_ISO = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_RE_DATA_BR = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})")
_MSG_DATA = "data inválida: use AAAA-MM-DD (ex.: 2026-03-31) ou DD/MM/AAAA, e uma data que existe no calendário"


def ler_data(v: str) -> date:
    texto = (v or "").strip()
    try:
        m = _RE_DATA_ISO.fullmatch(texto)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _RE_DATA_BR.fullmatch(texto)
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        pass
    raise ValueError(_MSG_DATA)


def _mapa(canonicos: tuple[str, ...], sinonimos: tuple[tuple[str, str], ...] = ()) -> dict[str, str]:
    mapa = {normalizar(c): c for c in canonicos}
    mapa.update({normalizar(s): c for s, c in sinonimos})
    return mapa


_MAPA_INDICE = _mapa(INDICES, (("igpm", "IGP-M"), ("igp m", "IGP-M"), ("nao tem reajuste", "sem_reajuste"),
                               ("nenhum", "nao_encontrado")))
_MAPA_PERIODICIDADE = _mapa(PERIODICIDADES)
_MAPA_PRESENCA = _mapa(PRESENCA, (("tem", "sim"), ("nao tem", "ausente"), ("nao", "ausente"),
                                  ("nao encontrado", "ausente"), ("indeterminada", "indeterminado")))
_MAPA_VIGENCIA = _mapa(VIGENCIA_TIPOS, (("renovacao automatica", "renovacao_automatica"),
                                        ("indeterminado", "indeterminada"), ("nao encontrado", "nao_encontrada")))
_MAPA_SIM_NAO = _mapa(SIM_NAO, (("s", "sim"), ("n", "nao")))
_MAPA_TIPO = _mapa(TIPOS_DOCUMENTO, (("e-mail", "email"), ("e mail", "email")))
_MAPA_CATEGORIA = _mapa(CATEGORIAS_DOCUMENTO)


def _limpa(celula: str) -> str:
    s = celula.strip()
    if s.startswith("'"):
        s = s[1:].strip()
    return s


def _celula_modelo(valor: str) -> str:
    if valor.startswith("'"):
        valor = "'" + valor
    return celula_segura(valor)


def _caminho(valor: str, descricao: str) -> Path:
    if not valor.strip():
        raise ErroGabarito(f"caminho vazio para {descricao}: informe o caminho (ex.: data/avaliacao/ ou "
                           "data/contratos.db). Nada foi gravado nem lido.")
    return Path(valor)


def _ler_id(valor: str) -> int | None:
    if not re.fullmatch(r"[0-9]{1,19}", valor):
        return None
    n = int(valor)
    return n if n <= MAX_ID else None


def _erro(arquivo: str, linha: int, coluna: str | None, motivo: str) -> str:
    if coluna is None:
        return f"{arquivo} linha {linha}: {motivo}"
    return f"{arquivo} linha {linha}, coluna {coluna}: {motivo}"


def _plural(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _checar_cabecalho(nome: str, cabecalho: list[str], colunas: list[str]) -> None:
    faltam = [c for c in colunas if c not in cabecalho]
    sobram = [c for c in cabecalho if c not in colunas]
    repetidas = len(set(cabecalho)) != len(cabecalho)
    if faltam or sobram or repetidas:
        partes = []
        if faltam:
            partes.append(f"faltam {_plural(len(faltam), 'coluna', 'colunas')} do modelo: {', '.join(faltam)}")
        if sobram:
            partes.append(f"há {_plural(len(sobram), 'coluna não reconhecida', 'colunas não reconhecidas')}")
        if repetidas:
            partes.append("há colunas repetidas")
        raise ErroGabarito(f"{nome}: cabeçalho diferente do modelo ({'; '.join(partes)}). Não troque, acrescente "
                           "nem apague colunas: gere o modelo de novo com o comando 'modelo'.")


def _ler_bytes_sem_seguir_link(caminho: Path, nome: str) -> bytes:
    try:
        modo = os.lstat(caminho).st_mode
    except FileNotFoundError:
        raise ErroGabarito(f"{nome} não encontrado em {caminho.parent}. Gere o modelo com 'modelo' ou confira a pasta."
                           ) from None
    except OSError as e:
        raise ErroGabarito(f"{nome} não pode ser lido ({type(e).__name__}). Confira a permissão do arquivo.") from None
    if stat.S_ISLNK(modo):
        raise ErroGabarito(f"{nome} é um link simbólico. Troque o link pelo arquivo de verdade: a validação não segue "
                           "links, para não ler arquivo fora da pasta.")
    if not stat.S_ISREG(modo):
        raise ErroGabarito(f"{nome} não é um arquivo comum (é pasta ou outro tipo especial). Gere o modelo de novo "
                           "com 'modelo'.")
    try:
        fd = os.open(caminho, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK)
    except OSError as e:
        raise ErroGabarito(f"{nome} não pode ser aberto ({type(e).__name__}). Confira se não é link e a permissão do "
                           "arquivo.") from None
    with os.fdopen(fd, "rb") as f:
        estado = os.fstat(f.fileno())
        if not stat.S_ISREG(estado.st_mode):
            raise ErroGabarito(f"{nome} não é um arquivo comum. Gere o modelo de novo com 'modelo'.")
        if estado.st_size > MAX_BYTES_CSV:
            raise _grande_demais(nome)
        try:
            dados = f.read(MAX_BYTES_CSV + 1)
        except OSError as e:
            raise ErroGabarito(f"{nome} não pode ser lido ({type(e).__name__}). Confira a permissão do arquivo."
                               ) from None
    if len(dados) > MAX_BYTES_CSV:
        raise _grande_demais(nome)
    return dados


def _grande_demais(nome: str) -> ErroGabarito:
    limite = f"{MAX_BYTES_CSV / (1024 * 1024):g} MB"
    return ErroGabarito(f"{nome}: arquivo grande demais para um gabarito (passa de {limite}). Um gabarito tem uma linha "
                        "por contrato ou documento: confira se o arquivo não foi inflado por outra coisa.")


def _ler_csv(pasta: Path, nome: str, colunas: list[str], erros: list[str]) -> list[tuple[int, dict[str, str]]]:
    bruto = _ler_bytes_sem_seguir_link(pasta / nome, nome)
    try:
        texto = bruto.decode("utf-8")
    except UnicodeDecodeError:
        raise ErroGabarito(f"{nome} não está em UTF-8. Salve de novo como CSV UTF-8 (no LibreOffice: "
                           "\"Texto CSV\", codificação UTF-8, separador ponto e vírgula).") from None
    while texto.startswith(_BOM):
        texto = texto[len(_BOM):]
    if not texto.strip():
        raise ErroGabarito(f"{nome} está vazio: falta o cabeçalho. Gere o modelo de novo com 'modelo'.")
    primeira = texto.splitlines()[0]
    if not primeira.strip():
        raise ErroGabarito(f"{nome}: a primeira linha precisa ser o cabeçalho, mas está em branco. Apague as linhas "
                           "vazias antes do cabeçalho (ou gere o modelo de novo).")
    if ";" not in primeira:
        raise ErroGabarito(f"{nome}: o separador não é ponto e vírgula (;). Salve como \"CSV separado por ponto e "
                           "vírgula\" (ou CSV UTF-8 com ';').")

    leitor = csv.reader(io.StringIO(texto, newline=""), delimiter=";", strict=True)
    try:
        cabecalho = [c.strip() for c in next(leitor)]
    except csv.Error:
        raise ErroGabarito(f"{nome}: cabeçalho malformado (aspas). Gere o modelo de novo com 'modelo'.") from None
    _checar_cabecalho(nome, cabecalho, colunas)

    registros: list[tuple[int, dict[str, str]]] = []
    while True:
        inicio = leitor.line_num
        try:
            celulas = next(leitor)
        except StopIteration:
            break
        except csv.Error:
            raise ErroGabarito(f"{nome} malformado perto da linha {inicio + 1} (aspas não fechadas ou fora de lugar). "
                               "Confira as aspas dessa linha. Nada foi validado.") from None
        linha = inicio + 1
        celulas = [_limpa(c) for c in celulas]
        if not any(celulas):
            continue
        if len(celulas) != len(cabecalho):
            erros.append(_erro(nome, linha, None, f"tem {len(celulas)} colunas e o cabeçalho tem {len(cabecalho)}: "
                                                  "confira os ';' e as aspas dessa linha"))
            continue
        registros.append((linha, dict(zip(cabecalho, celulas))))
    return registros


def _abrir_banco(db: Path) -> sqlite3.Connection:
    try:
        existe = db.is_file()
    except OSError:
        raise ErroGabarito("o banco não pode ser acessado. Confira o caminho do --db e a permissão de leitura.") from None
    if not existe:
        raise ErroGabarito(f"banco não encontrado: {db}. Confira o caminho do --db (ex.: data/contratos.db, a partir "
                           "da pasta backend/).")
    try:
        con = abrir_somente_leitura(db)
    except ErroDiagnostico as e:
        raise ErroGabarito(str(e)) from None
    try:
        tabelas = {linha[0] for linha in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        con.close()
        raise ErroGabarito(f"{db} não é um banco SQLite legível. Confira o caminho do --db.") from None
    faltam = [t for t in ("contratos", "anexos") if t not in tabelas]
    if faltam:
        con.close()
        raise ErroGabarito(f"o banco não tem as tabelas {', '.join(faltam)}: confira se é o banco do agente "
                           "(data/contratos.db).")
    return con


def _ler_banco(con: sqlite3.Connection) -> tuple[dict[int, _ContratoBanco], dict[int, _AnexoBanco]]:
    try:
        linhas_contratos = con.execute(
            "SELECT agreement_header_id, origem, revision_number, agreement_number FROM contratos").fetchall()
        linhas_anexos = con.execute(
            "SELECT attached_document_id, agreement_header_id, download_status, categoria, file_name FROM anexos"
        ).fetchall()
    except sqlite3.Error:
        raise ErroGabarito("não foi possível ler as tabelas contratos e anexos (esquema diferente do atual?). "
                           "Confira se o banco está atualizado.") from None

    def texto_ou_nulo(v) -> bool:
        return v is None or type(v) is str

    def inteiro(v) -> bool:
        return type(v) is int

    versoes_ruins = sum(1 for _cid, _origem, versao, _numero in linhas_contratos
                        if versao is not None and (not inteiro(versao) or versao < 0))
    if versoes_ruins:
        raise ErroGabarito(f"o banco tem {_plural(versoes_ruins, 'contrato', 'contratos')} com versão fora do "
                           "formato (precisa ser um número inteiro); nada foi gravado. Confira o banco.")
    ruins_contratos = sum(
        1 for cid, origem, _versao, numero in linhas_contratos
        if not inteiro(cid) or not texto_ou_nulo(origem) or not texto_ou_nulo(numero)
    )
    ruins_anexos = sum(
        1 for aid, cid, status, categoria, arquivo in linhas_anexos
        if not inteiro(aid) or not inteiro(cid) or not all(texto_ou_nulo(v) for v in (status, categoria, arquivo))
    )
    if ruins_contratos or ruins_anexos:
        partes = []
        if ruins_contratos:
            partes.append(_plural(ruins_contratos, "contrato", "contratos"))
        if ruins_anexos:
            partes.append(_plural(ruins_anexos, "documento", "documentos"))
        raise ErroGabarito(f"o banco tem {' e '.join(partes)} com valor fora do tipo esperado (ID que não é número "
                           "inteiro, ou texto gravado como binário); nada foi gravado. Confira o banco.")

    contratos = {
        cid: _ContratoBanco(origem=origem, versao=versao, numero=_limpa(numero or "") or None)
        for cid, origem, versao, numero in linhas_contratos
    }
    anexos = {
        aid: _AnexoBanco(contrato_id=cid, status=status, categoria=categoria, arquivo=arquivo)
        for aid, cid, status, categoria, arquivo in linhas_anexos
    }
    return contratos, anexos


def _id_no_formato(n: int) -> bool:
    return 1 <= n <= MAX_ID


def _checar_destino(pasta: Path) -> None:
    if pasta.is_symlink():
        raise ErroGabarito(f"{pasta} é um link simbólico. Aponte para a pasta de verdade: o modelo não segue links.")
    if pasta.exists() and not pasta.is_dir():
        raise ErroGabarito(f"{pasta} existe e não é uma pasta. Escolha outro --pasta.")
    if not pasta.parent.exists():
        raise ErroGabarito(f"a pasta de cima de {pasta} não existe. Crie-a primeiro: só a última parte é criada.")


def _gravar_csv(caminho: Path, colunas: list[str], linhas: list[dict[str, str]]) -> None:
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            escritor = csv.writer(f, delimiter=";", lineterminator="\r\n")
            escritor.writerow(colunas)
            for linha in linhas:
                escritor.writerow([celula_segura(linha.get(c, "")) for c in colunas])
    except BaseException:
        caminho.unlink(missing_ok=True)
        raise


def gerar_modelo(db: Path, pasta: Path) -> tuple[int, int]:
    _checar_destino(pasta)
    for nome in (ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS):
        if (pasta / nome).exists() or (pasta / nome).is_symlink():
            raise ErroGabarito(f"{nome} já existe em {pasta}: o modelo não sobrescreve gabarito preenchido. Use outra "
                               "pasta (--pasta) ou mova o arquivo antes de gerar de novo.")

    con = _abrir_banco(db)
    try:
        contratos_banco, anexos_banco = _ler_banco(con)
    finally:
        con.close()

    contratos = sorted(
        ((cid, c) for cid, c in contratos_banco.items() if c.origem == ORIGEM_CONTRATO),
        key=lambda item: (item[1].numero or "", item[0]),
    )
    ids = {cid for cid, _ in contratos}
    anexos = sorted(
        ((aid, a) for aid, a in anexos_banco.items() if a.status == "baixado" and a.contrato_id in ids),
        key=lambda item: (contratos_banco[item[1].contrato_id].numero or "", item[0]),
    )

    ruins_contratos = sum(1 for cid, _ in contratos if not _id_no_formato(cid))
    ruins_documentos = sum(1 for aid, _ in anexos if not _id_no_formato(aid))
    if ruins_contratos or ruins_documentos:
        partes = []
        if ruins_contratos:
            partes.append(_plural(ruins_contratos, "contrato", "contratos"))
        if ruins_documentos:
            partes.append(_plural(ruins_documentos, "documento", "documentos"))
        raise ErroGabarito(f"o banco tem {' e '.join(partes)} com ID fora do formato esperado (de 1 a {MAX_ID}); "
                           "nada foi gravado. Confira o banco: o ID é o Id do Enterprise Contracts (ou do documento), "
                           "um número positivo.")

    linhas_contratos = []
    for cid, c in contratos:
        linhas_contratos.append({
            "Origem": ORIGEM_CONTRATO, "ContratoId": str(cid),
            "Versao": "" if c.versao is None else str(c.versao), "Numero": _celula_modelo(c.numero or ""),
        })
    linhas_anexos = []
    for aid, a in anexos:
        c = contratos_banco[a.contrato_id]
        linhas_anexos.append({
            "AttachedDocumentId": str(aid), "Origem": ORIGEM_CONTRATO, "ContratoId": str(a.contrato_id),
            "Versao": "" if c.versao is None else str(c.versao), "Numero": _celula_modelo(c.numero or ""),
            "categoria_oracle": _MAPA_CATEGORIA.get(normalizar(a.categoria), ""), "arquivo": a.arquivo or "",
        })

    try:
        if not pasta.exists():
            pasta.mkdir(mode=0o700)
        _gravar_csv(pasta / ARQUIVO_CONTRATOS, COLUNAS_CONTRATOS, linhas_contratos)
        try:
            _gravar_csv(pasta / ARQUIVO_ANEXOS, COLUNAS_ANEXOS, linhas_anexos)
        except BaseException:
            (pasta / ARQUIVO_CONTRATOS).unlink(missing_ok=True)
            raise
    except FileExistsError:
        raise ErroGabarito(f"um dos arquivos apareceu em {pasta} durante a gravação. Nada ficou gravado: confira a "
                           "pasta e rode de novo.") from None
    except OSError as e:
        raise ErroGabarito(f"não foi possível gravar o modelo em {pasta} ({type(e).__name__}). Confira a permissão "
                           "da pasta.") from None
    return len(linhas_contratos), len(linhas_anexos)


def _dominio(valor: str, mapa: dict[str, str], valores: tuple[str, ...], coluna: str, erro, opcional: bool = False):
    if not valor:
        return None
    canonico = mapa.get(normalizar(valor))
    if canonico is None:
        aceitos = ", ".join(valores) + (" ou deixe vazio" if opcional else "")
        erro(coluna, f"valor fora do domínio: use {aceitos}")
        return None
    return canonico


def _data(valor: str, coluna: str, erro) -> date | None:
    if not valor:
        return None
    try:
        return ler_data(valor)
    except ValueError as e:
        erro(coluna, str(e))
        return None


def _tamanho(valor: str, coluna: str, maximo: int, erro) -> None:
    if len(valor) > maximo:
        erro(coluna, f"passa de {maximo} caracteres ({len(valor)}): encurte")


def _checar_chave(c: dict[str, str], ref: _ContratoBanco, erro) -> None:
    if normalizar(c["Origem"]) != ORIGEM_CONTRATO:
        erro("Origem", f'use "{ORIGEM_CONTRATO}": só o Enterprise Contracts entra no gabarito')
    if ref.origem != ORIGEM_CONTRATO:
        erro("Origem", "o contrato no banco não é do Enterprise Contracts (acordo antigo): fica fora do gabarito")
    esperada_versao = "" if ref.versao is None else str(ref.versao)
    if c["Versao"] != esperada_versao:
        if ref.versao is None:
            erro("Versao", "o banco não tem versão para este contrato: deixe vazio")
        else:
            erro("Versao", f"o banco tem a versão {ref.versao}: reconfira (o gabarito vale para a versão carregada)")
    esperado_numero = ref.numero or ""
    if c["Numero"] != esperado_numero:
        if esperado_numero:
            erro("Numero", f"o banco tem o número {esperado_numero}: reconfira")
        else:
            erro("Numero", "o banco não tem número para este contrato: deixe vazio")


def _resposta_contrato(c: dict[str, str], linha: int, erros: list[str], hoje: date) -> dict:
    def erro(coluna: str, motivo: str) -> None:
        erros.append(_erro(ARQUIVO_CONTRATOS, linha, coluna, motivo))

    quem = c["quem_conferiu"]
    conferido = bool(quem)
    _tamanho(quem, "quem_conferiu", MAX_CURTO, erro)

    principal = _dominio(c["contrato_principal_presente"], _MAPA_SIM_NAO, SIM_NAO, "contrato_principal_presente", erro)
    indice = _dominio(c["indice_reajuste"], _MAPA_INDICE, INDICES, "indice_reajuste", erro)
    detalhe = c["indice_detalhe"]
    _tamanho(detalhe, "indice_detalhe", MAX_CURTO, erro)
    if detalhe and indice in _SEM_REAJUSTE:
        erro("indice_detalhe", "vazio quando indice_reajuste é sem_reajuste ou nao_encontrado: apague a célula")
    periodicidade = _dominio(c["periodicidade"], _MAPA_PERIODICIDADE, PERIODICIDADES, "periodicidade", erro,
                             opcional=True)
    if periodicidade and indice in _SEM_REAJUSTE:
        erro("periodicidade", "vazia quando indice_reajuste é sem_reajuste ou nao_encontrado: apague a célula")
    confidencialidade = _dominio(c["confidencialidade"], _MAPA_PRESENCA, PRESENCA, "confidencialidade", erro)
    lgpd = _dominio(c["lgpd"], _MAPA_PRESENCA, PRESENCA, "lgpd", erro)
    vigencia = _dominio(c["vigencia_tipo"], _MAPA_VIGENCIA, VIGENCIA_TIPOS, "vigencia_tipo", erro)
    data_fim = _data(c["data_fim_vigencia"], "data_fim_vigencia", erro)
    if vigencia == "data" and not c["data_fim_vigencia"]:
        erro("data_fim_vigencia", "obrigatória quando vigencia_tipo é data")
    if vigencia and vigencia != "data" and c["data_fim_vigencia"]:
        erro("data_fim_vigencia", "vazia quando vigencia_tipo não é data: apague a célula")
    _tamanho(c["evidencias"], "evidencias", MAX_LONGO, erro)
    conferido_em = _data(c["conferido_em"], "conferido_em", erro)
    if conferido_em and conferido_em > hoje:
        erro("conferido_em", "não pode ser depois de hoje")
    _tamanho(c["observacao"], "observacao", MAX_LONGO, erro)

    if principal != "sim":
        if confidencialidade == "ausente":
            erro("confidencialidade", "ausente exige contrato_principal_presente=sim: sem o contrato principal não dá "
                                      "para afirmar ausência; use indeterminado")
        if lgpd == "ausente":
            erro("lgpd", "ausente exige contrato_principal_presente=sim: sem o contrato principal não dá para "
                         "afirmar ausência; use indeterminado")

    if conferido:
        for coluna in OBRIGATORIAS_CONTRATO:
            if not c[coluna]:
                erro(coluna, "obrigatório quando a linha está conferida (quem_conferiu preenchido)")
    else:
        preenchidas = [coluna for coluna in RESPOSTA_CONTRATO if c[coluna]]
        if preenchidas:
            erro("quem_conferiu", f"há resposta em {', '.join(preenchidas)} mas quem_conferiu está vazio: preencha "
                                  "quem_conferiu ou apague essas células")

    return {
        "conferido": conferido, "quem_conferiu": quem or None,
        "contrato_principal_presente": principal, "indice_reajuste": indice, "indice_detalhe": detalhe or None,
        "periodicidade": periodicidade, "confidencialidade": confidencialidade, "lgpd": lgpd,
        "vigencia_tipo": vigencia, "data_fim_vigencia": data_fim, "evidencias": c["evidencias"] or None,
        "conferido_em": conferido_em, "observacao": c["observacao"] or None,
    }


def _validar_contratos(brutos, banco: dict[int, _ContratoBanco], hoje: date, erros: list[str]):
    arquivo = ARQUIVO_CONTRATOS
    vistos: dict[int, int] = {}
    ids_presentes: set[int] = set()
    validas: list[LinhaContrato] = []
    for linha, c in brutos:
        n0 = len(erros)

        def erro(coluna: str | None, motivo: str, _linha=linha) -> None:
            erros.append(_erro(arquivo, _linha, coluna, motivo))

        cid = _ler_id(c["ContratoId"])
        if cid is None:
            erro("ContratoId", "obrigatório: Id do contrato, só dígitos (até 19)" if not c["ContratoId"]
                 else "número inválido: só dígitos, até 19, e no máximo 9223372036854775807")
            continue
        if cid in vistos:
            erro("ContratoId", f"contrato repetido (já está na linha {vistos[cid]})")
        else:
            vistos[cid] = linha
        ids_presentes.add(cid)
        ref = banco.get(cid)
        if ref is None:
            erro("ContratoId", "não existe no banco: confira o Id e o --db")
            continue
        _checar_chave(c, ref, erro)
        valores = _resposta_contrato(c, linha, erros, hoje)
        if len(erros) == n0:
            validas.append(LinhaContrato(
                linha=linha, chave=ChaveContrato(origem=ORIGEM_CONTRATO, contrato_id=cid, versao=ref.versao,
                                                 numero=ref.numero or None),
                **valores))
    return validas, ids_presentes


def _resposta_anexo(c: dict[str, str], linha: int, erros: list[str]) -> dict:
    def erro(coluna: str, motivo: str) -> None:
        erros.append(_erro(ARQUIVO_ANEXOS, linha, coluna, motivo))

    categoria = _dominio(c["categoria_oracle"], _MAPA_CATEGORIA, CATEGORIAS_DOCUMENTO, "categoria_oracle", erro,
                         opcional=True)
    tipo = _dominio(c["tipo_documento"], _MAPA_TIPO, TIPOS_DOCUMENTO, "tipo_documento", erro)
    data_doc = _data(c["data_documento"], "data_documento", erro)
    legivel = _dominio(c["legivel_para_humano"], _MAPA_SIM_NAO, SIM_NAO, "legivel_para_humano", erro)
    _tamanho(c["observacao"], "observacao", MAX_LONGO, erro)

    conferido = bool(c["tipo_documento"])
    if conferido:
        if not c["legivel_para_humano"]:
            erro("legivel_para_humano", "obrigatório quando tipo_documento está preenchido")
    else:
        preenchidas = [coluna for coluna in RESPOSTA_ANEXO if c[coluna]]
        if preenchidas:
            erro("tipo_documento", f"há resposta em {', '.join(preenchidas)} mas tipo_documento está vazio: preencha "
                                   "tipo_documento ou apague essas células")
    return {
        "conferido": conferido, "categoria_oracle": categoria, "tipo_documento": tipo, "data_documento": data_doc,
        "legivel_para_humano": legivel, "observacao": c["observacao"] or None,
    }


def _validar_anexos(brutos, banco_anexos: dict[int, _AnexoBanco], banco_contratos: dict[int, _ContratoBanco],
                    ids_contratos: set[int], erros: list[str]) -> list[LinhaAnexo]:
    arquivo = ARQUIVO_ANEXOS
    vistos: dict[int, int] = {}
    validas: list[LinhaAnexo] = []
    for linha, c in brutos:
        n0 = len(erros)

        def erro(coluna: str | None, motivo: str, _linha=linha) -> None:
            erros.append(_erro(arquivo, _linha, coluna, motivo))

        aid = _ler_id(c["AttachedDocumentId"])
        if aid is None:
            erro("AttachedDocumentId", "obrigatório: id do documento, só dígitos (até 19)" if not c["AttachedDocumentId"]
                 else "número inválido: só dígitos, até 19, e no máximo 9223372036854775807")
            continue
        if aid in vistos:
            erro("AttachedDocumentId", f"documento repetido (já está na linha {vistos[aid]})")
        else:
            vistos[aid] = linha
        anexo = banco_anexos.get(aid)
        if anexo is None:
            erro("AttachedDocumentId", "não existe no banco: confira o id e o --db")
            continue
        if anexo.status != "baixado":
            erro("AttachedDocumentId", f"documento não baixado no banco (status {anexo.status}): fica fora do gabarito")
            continue
        ref = banco_contratos.get(anexo.contrato_id)
        if ref is None:
            erro("AttachedDocumentId", "o contrato deste documento não existe no banco")
            continue
        cid_arquivo = _ler_id(c["ContratoId"])
        if cid_arquivo != anexo.contrato_id:
            erro("ContratoId", "não é o contrato deste documento no banco: confira o Id")
        elif anexo.contrato_id not in ids_contratos:
            erro("ContratoId", "o contrato deste documento não tem linha em contratos.csv: inclua a linha do contrato")
        _checar_chave(c, ref, erro)
        valores = _resposta_anexo(c, linha, erros)
        if len(erros) == n0:
            validas.append(LinhaAnexo(
                linha=linha, attached_document_id=aid,
                chave=ChaveContrato(origem=ORIGEM_CONTRATO, contrato_id=anexo.contrato_id, versao=ref.versao,
                                    numero=ref.numero or None),
                **valores))
    return validas


def validar_pasta(pasta: Path, db: Path, hoje: date | None = None) -> ResultadoValidacao:
    if pasta.is_symlink():
        raise ErroGabarito(f"{pasta} é um link simbólico. Aponte para a pasta de verdade: a validação não segue links.")
    if not pasta.is_dir():
        raise ErroGabarito(f"{pasta} não é uma pasta. Confira o caminho (ex.: data/avaliacao/).")
    hoje = hoje or date.today()
    erros: list[str] = []
    brutos_contratos = _ler_csv(pasta, ARQUIVO_CONTRATOS, COLUNAS_CONTRATOS, erros)
    brutos_anexos = _ler_csv(pasta, ARQUIVO_ANEXOS, COLUNAS_ANEXOS, erros)

    con = _abrir_banco(db)
    try:
        contratos_banco, anexos_banco = _ler_banco(con)
    finally:
        con.close()

    contratos, ids_contratos = _validar_contratos(brutos_contratos, contratos_banco, hoje, erros)
    anexos = _validar_anexos(brutos_anexos, anexos_banco, contratos_banco, ids_contratos, erros)
    return ResultadoValidacao(contratos=contratos, anexos=anexos, erros=erros)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.avaliacao.gabarito",
                                description="Gabarito da avaliação: gera o modelo a partir do banco e valida a pasta "
                                            "preenchida (tudo ou nada).")
    sub = p.add_subparsers(dest="comando", required=True)
    m = sub.add_parser("modelo", help="gera contratos.csv e anexos.csv com IDs e números (nunca sobrescreve)")
    m.add_argument("--db", required=True, help="banco SQLite, ex.: data/contratos.db")
    m.add_argument("--pasta", required=True, help="pasta de destino, ex.: data/avaliacao/")
    v = sub.add_parser("validar", help="confere a pasta preenchida contra o banco")
    v.add_argument("pasta", help="pasta com contratos.csv e anexos.csv")
    v.add_argument("--db", required=True, help="banco SQLite, ex.: data/contratos.db")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.comando == "modelo":
            db = _caminho(args.db, "o banco (--db)")
            pasta = _caminho(args.pasta, "a pasta do modelo")
            n_contratos, n_documentos = gerar_modelo(db, pasta)
        else:
            db = _caminho(args.db, "o banco (--db)")
            pasta = _caminho(args.pasta, "a pasta a validar")
            resultado = validar_pasta(pasta, db)
    except ErroGabarito as e:
        print(str(e), file=sys.stderr)
        return 2
    except OSError as e:
        print(f"não foi possível usar o caminho informado ({e.strerror or type(e).__name__}): confira a pasta e o "
              "banco (--db).", file=sys.stderr)
        return 2
    if args.comando == "modelo":
        print(f"Modelo gravado em {args.pasta}: {n_contratos} contratos, {n_documentos} documentos.")
        return 0
    if not resultado.ok:
        for erro in resultado.erros:
            print(erro)
        n = len(resultado.erros)
        print(f"Gabarito recusado: {n} {'erro' if n == 1 else 'erros'}.")
        return 1
    contratos_conferidos = sum(1 for c in resultado.contratos if c.conferido)
    anexos_conferidos = sum(1 for a in resultado.anexos if a.conferido)
    print(f"Gabarito válido: {len(resultado.contratos)} contratos ({contratos_conferidos} conferidos, "
          f"{len(resultado.contratos) - contratos_conferidos} pendentes), {len(resultado.anexos)} documentos "
          f"({anexos_conferidos} conferidos, {len(resultado.anexos) - anexos_conferidos} pendentes).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
