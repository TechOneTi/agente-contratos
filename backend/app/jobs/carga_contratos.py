from __future__ import annotations

import asyncio
import os
from pathlib import Path

from sqlalchemy import select

from app.config import Settings
from app.contratos_ec import dados_contrato_ec, dados_documento_ec
from app.db import sessao
from app.jobs.carga import (
    Extracao,
    ParametrosCarga,
    _anexos_do_contrato,
    _baixar_se_preciso,
    _extrair_se_preciso,
    _upsert_anexo,
)
from app.jobs.gerenciador import Progresso
from app.leitura.pdf import config_leitura_pdf
from app.models import Anexo, Contrato, agora_utc
from app.oracle_client import OracleClient, OracleErro, normalizar_contrato_ec, versoes_atuais
from app.texto import plural

MAX_PAGINAS_LISTA = 1000

_ERROS_DE_LINHA = (ValueError, TypeError, ArithmeticError)


def _dados_da_linha(item: dict) -> dict:
    return dados_contrato_ec(normalizar_contrato_ec(item))


def _passa_filtros_ec(item: dict, p: ParametrosCarga) -> bool:
    if p.status:
        alvo = {s.casefold() for s in p.status}
        valores = {str(item.get("StsCode") or "").casefold(), str(item.get("Status") or "").casefold()}
        if not (alvo & valores):
            return False
    if p.procurement_bu and str(item.get("OrgName") or "").casefold() != p.procurement_bu.casefold():
        return False
    if p.somente_com_principal and not str(item.get("PCDFileName") or "").strip():
        return False
    return True


async def _listar_linhas(client: OracleClient, prog: Progresso, filtros: dict, tamanho_pagina: int) -> list[dict]:
    linhas: list[dict] = []
    offset = 0
    for pagina_numero in range(1, MAX_PAGINAS_LISTA + 1):
        if prog.cancelado:
            return linhas
        prog.etapa(f"Etapa 1 de 4: listando contratos no Oracle (página {pagina_numero})")
        pagina = await client.listar_contratos_ec(offset=offset, limit=tamanho_pagina, filtros=filtros)
        itens = pagina.get("items") or []
        linhas.extend(itens)
        if not pagina.get("hasMore") or not itens:
            return linhas
        offset += len(itens)
    raise OracleErro(
        f"Lista de contratos grande demais (mais de {MAX_PAGINAS_LISTA} páginas): "
        "use o filtro de número ou fale com o suporte."
    )


async def _selecionar_contratos(
    client: OracleClient, prog: Progresso, p: ParametrosCarga, settings: Settings,
) -> list[tuple[dict, dict]]:
    filtros = {"BuyOrSell": settings.contratos_intencao, "ContractNumber": p.numero}
    linhas = await _listar_linhas(client, prog, filtros, settings.oracle_tamanho_pagina)
    if prog.cancelado:
        return []

    validas: list[dict] = []
    ignoradas = 0
    for item in linhas:
        try:
            _dados_da_linha(item)
        except _ERROS_DE_LINHA:
            ignoradas += 1
            continue
        validas.append(item)

    atuais = versoes_atuais(validas)
    selecionados = [(item, _dados_da_linha(item)) for item in atuais if _passa_filtros_ec(item, p)]
    if p.limite_contratos:
        selecionados = selecionados[: p.limite_contratos]

    prog.log(
        f"{len(linhas)} linhas (versões) lidas no Oracle, {len(atuais)} contratos distintos, "
        f"{len(selecionados)} selecionados"
    )
    if ignoradas:
        prog.log(plural(ignoradas, "linha ignorada (campo inválido)", "linhas ignoradas (campo inválido)"))
    return selecionados


def _gravar_contrato_ec(dados: dict) -> bool:
    dados = dict(dados)
    dados.pop("has_attachments", None)
    with sessao() as s:
        contrato = s.get(Contrato, dados["agreement_header_id"])
        if contrato is None:
            contrato = Contrato(agreement_header_id=dados["agreement_header_id"], has_attachments=False)
            s.add(contrato)
        elif contrato.origem is None:
            return False
        for campo, valor in dados.items():
            setattr(contrato, campo, valor)
        contrato.synced_at = agora_utc()
    return True


def _gravar_documentos(
    prog: Progresso, rotulo: str, agreement_id: int, versao: int | None, documentos: list[dict], pdf_dir: Path,
) -> tuple[list[int], set[int]]:
    gravados: list[int] = []
    vistos: set[int] = set()
    principais = 0
    for doc in documentos:
        if doc.get("attached_document_id") is not None:
            vistos.add(doc["attached_document_id"])
        try:
            dados = dados_documento_ec(doc, agreement_id, versao)
        except ValueError as e:
            prog.log(f"  {rotulo}: documento ignorado ({e})")
            continue
        _upsert_anexo(dados, pdf_dir)
        gravados.append(dados["attached_document_id"])
        if dados["categoria"] == "principal":
            principais += 1

    if principais == 0:
        prog.log(f"{rotulo}: sem documento principal")
    elif principais > 1:
        prog.log(f"{rotulo}: {principais} documentos principais (todos gravados)")
    return gravados, vistos


def apagar_arquivo_da_pasta(caminho: str, pdf_dir: Path) -> bool:
    if not caminho:
        return False
    arquivo = Path(os.path.normpath(caminho))
    if not arquivo.is_absolute():
        return False
    bases = {Path(os.path.normpath(pdf_dir.absolute())), pdf_dir.resolve()}
    if not any(arquivo.is_relative_to(base) for base in bases):
        return False
    if arquivo.is_symlink():
        return False
    if not arquivo.resolve().is_relative_to(pdf_dir.resolve()):
        return False
    arquivo.unlink(missing_ok=True)
    return True


def _apagar_arquivo(caminho: str, pdf_dir: Path, prog: Progresso) -> None:
    try:
        if apagar_arquivo_da_pasta(caminho, pdf_dir):
            return
    except OSError as e:
        prog.log(f"  arquivo de documento removido não pôde ser apagado ({type(e).__name__})")
        return
    if caminho and os.path.islink(caminho):
        prog.log("  link simbólico não apagado")


def _remover_documentos_antigos(prog: Progresso, agreement_id: int, vistos: set[int], pdf_dir: Path) -> int:
    with sessao() as s:
        antigos = [
            a for a in s.scalars(select(Anexo).where(Anexo.agreement_header_id == agreement_id))
            if a.attached_document_id not in vistos
        ]
        caminhos = [a.local_path for a in antigos if a.local_path]
        for a in antigos:
            s.delete(a)
    for caminho in caminhos:
        _apagar_arquivo(caminho, pdf_dir, prog)
    return len(antigos)


def _definir_tem_anexos(agreement_id: int, tem: bool) -> None:
    with sessao() as s:
        s.get(Contrato, agreement_id).has_attachments = tem


async def _processar_contrato_ec(
    client: OracleClient, prog: Progresso, item: dict, dados: dict, pdf_dir: Path,
    sem_contratos: asyncio.Semaphore, sem_downloads: asyncio.Semaphore, extracao: Extracao,
) -> None:
    async with sem_contratos:
        if prog.cancelado:
            return
        agreement_id = dados["agreement_header_id"]
        rotulo = f"Contrato {agreement_id} ({dados['agreement_number']})"
        try:
            if not _gravar_contrato_ec(dados):
                prog.log(
                    f"Contrato {agreement_id}: o Id coincide com um acordo antigo no banco. "
                    "Rode app.arquivar_acordos antes."
                )
                prog.item_erro()
                return

            documentos = await client.listar_documentos_ec(item)
            gravados, vistos = _gravar_documentos(
                prog, rotulo, agreement_id, dados["revision_number"], documentos, pdf_dir,
            )
            _definir_tem_anexos(agreement_id, bool(gravados))
            removidos = _remover_documentos_antigos(prog, agreement_id, vistos, pdf_dir)
            if removidos:
                prog.log(
                    f"{rotulo}: "
                    + plural(removidos, "documento de versão anterior removido", "documentos de versão anterior removidos")
                )

            houve_erro = False
            interrompido = False
            for anexo in _anexos_do_contrato(agreement_id):
                if prog.cancelado:
                    interrompido = True
                    break
                if anexo.download_status == "ignorado":
                    continue
                if await _baixar_se_preciso(client, prog, anexo, pdf_dir, sem_downloads) == "erro":
                    houve_erro = True
                    continue
                if not await _extrair_se_preciso(prog, anexo.attached_document_id, agreement_id, extracao):
                    houve_erro = True

            if interrompido:
                prog.log(f"{rotulo}: interrompido pelo cancelamento (anexos restantes não processados)")
                return
            if houve_erro:
                prog.item_erro()
            else:
                prog.item_ok()
        except OracleErro as e:
            prog.log(f"Contrato {agreement_id}: erro - {e}")
            prog.item_erro()
        except Exception as e:
            prog.log(f"Contrato {agreement_id}: erro inesperado ({type(e).__name__})")
            prog.item_erro()
        finally:
            if not prog.cancelado:
                prog.etapa(
                    "Etapas 2 a 4 de 4: documentos, downloads e texto "
                    f"({prog.processados} de {prog.total} contratos)"
                )


async def executar_carga_contratos(prog: Progresso, parametros: dict, settings: Settings, client: OracleClient) -> None:
    try:
        p = ParametrosCarga(**parametros)
        pdf_dir = settings.pdf_dir_path
        pdf_dir.mkdir(parents=True, exist_ok=True)
        client.aviso = lambda msg: prog.log(f"Oracle: {msg}")
        prog.log(
            "Carga de contratos iniciada: "
            f"limite={p.limite_contratos or 'todos'}, intenção={settings.contratos_intencao or 'todas'}, "
            f"número={p.numero or 'todos'}, status={p.status or 'todos'}, BU={p.procurement_bu or 'todas'}, "
            f"somente_com_principal={p.somente_com_principal}"
        )

        selecionados = await _selecionar_contratos(client, prog, p, settings)
        if prog.cancelado:
            return
        prog.definir_total(len(selecionados))
        prog.log(f"{plural(len(selecionados), 'contrato selecionado', 'contratos selecionados')} para processar.")
        if not selecionados:
            return

        prog.etapa(f"Etapas 2 a 4 de 4: documentos, downloads e texto (0 de {len(selecionados)} contratos)")
        sem_contratos = asyncio.Semaphore(settings.oracle_concorrencia)
        sem_downloads = asyncio.Semaphore(settings.oracle_concorrencia)
        extracao = Extracao(
            asyncio.Semaphore(settings.extracao_concorrencia), settings.extracao_memoria_mb,
            leitura=config_leitura_pdf(settings),
        )
        pdf_dir = settings.pdf_dir_path
        await asyncio.gather(
            *(
                _processar_contrato_ec(client, prog, item, dados, pdf_dir, sem_contratos, sem_downloads, extracao)
                for item, dados in selecionados
            )
        )
    finally:
        await client.fechar()
