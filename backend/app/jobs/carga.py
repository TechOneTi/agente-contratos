from __future__ import annotations

import asyncio
import dataclasses
import re
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from app.config import Settings
from app.db import sessao
from app.jobs.gerenciador import Progresso
from app.jobs.leitura_anexo import (
    COLUNAS_DE_LEITURA,
    apagar_paginas,
    calcular_hash,
    ler_anexo,
    limpar_leitura,
    mensagem_de_status,
    registrar_leitura,
)
from app.leitura.despachante import LEITURA_VERSAO
from app.leitura.pdf import ConfigLeituraPdf, config_leitura_pdf
from app.models import Anexo, Contrato, agora_utc
from app.oracle_client import OracleClient, OracleErro, normalizar_contrato
from app.pdf_text import ResultadoTexto
from app.texto import plural


class ParametrosCarga(BaseModel):
    limite_contratos: int | None = Field(default=None, ge=1, le=100_000)
    somente_com_anexo: bool = True
    somente_com_principal: bool = True
    numero: str | None = Field(default=None, max_length=100)
    status: list[str] = Field(default_factory=list, max_length=50)
    procurement_bu: str | None = Field(default=None, max_length=240)

    @field_validator("numero", mode="before")
    @classmethod
    def _limpar_numero(cls, v):
        if v is None or not isinstance(v, str):
            return v
        return v.strip() or None

    @field_validator("status")
    @classmethod
    def _limpar_status(cls, v: list[str]) -> list[str]:
        limpos = [s.strip() for s in v if s and s.strip()]
        if any(len(s) > 80 for s in limpos):
            raise ValueError("status muito longo")
        return limpos

    @field_validator("procurement_bu")
    @classmethod
    def _limpar_bu(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None


_CARACTERES_INVALIDOS = re.compile(r"[^\w.\- ()]+", re.UNICODE)


def nome_arquivo_seguro(nome: str | None) -> str:
    nome = Path((nome or "arquivo").replace("\\", "/")).name
    nome = _CARACTERES_INVALIDOS.sub("_", nome).strip(" .")
    return (nome or "arquivo")[:150]


def caminho_destino(pdf_dir: Path, agreement_id: int, doc_id: int, file_name: str | None) -> Path:
    destino = (pdf_dir / str(int(agreement_id)) / f"{int(doc_id)}_{nome_arquivo_seguro(file_name)}").resolve()
    if not destino.is_relative_to(pdf_dir.resolve()):
        raise ValueError("Caminho de destino fora da pasta de PDFs.")
    return destino


def _passa_filtros(dados: dict, p: ParametrosCarga) -> bool:
    if p.somente_com_anexo and not dados["has_attachments"]:
        return False
    if p.status:
        alvo = {s.lower() for s in p.status}
        valores = {(dados.get("status") or "").lower(), (dados.get("status_code") or "").lower()}
        if not (alvo & valores):
            return False
    if p.procurement_bu and (dados.get("procurement_bu") or "").lower() != p.procurement_bu.lower():
        return False
    return True


def _upsert_contrato(dados: dict) -> None:
    with sessao() as s:
        contrato = s.get(Contrato, dados["agreement_header_id"])
        if contrato is None:
            contrato = Contrato(agreement_header_id=dados["agreement_header_id"])
            s.add(contrato)
        for campo, valor in dados.items():
            setattr(contrato, campo, valor)
        contrato.synced_at = agora_utc()


def _upsert_anexo(dados: dict, pdf_dir: Path | None = None) -> None:
    eh_arquivo = (dados.get("datatype_code") or "").upper() == "FILE"
    with sessao() as s:
        anexo = s.get(Anexo, dados["attached_document_id"])
        if anexo is None:
            anexo = Anexo(**dados, download_status="pendente" if eh_arquivo else "ignorado", alterado_em=agora_utc())
            s.add(anexo)
            return
        mudou = (
            anexo.file_length != dados.get("file_length")
            or anexo.oracle_last_update != dados.get("oracle_last_update")
        )
        for campo, valor in dados.items():
            setattr(anexo, campo, valor)
        if not eh_arquivo:
            anexo.download_status = "ignorado"
        elif mudou:
            if pdf_dir is not None:
                from app.jobs.carga_contratos import apagar_arquivo_da_pasta

                if anexo.local_path:
                    apagar_arquivo_da_pasta(anexo.local_path, pdf_dir)
                anexo.local_path = None
            anexo.download_status = "pendente"
            limpar_leitura(s, anexo)
            anexo.alterado_em = agora_utc()


async def _etapa_listar_contratos(client: OracleClient, prog: Progresso, p: ParametrosCarga, tamanho_pagina: int) -> list[int]:
    prog.etapa("Etapa 1 de 4: listando contratos no Oracle")
    selecionados: list[int] = []
    offset = 0
    while not prog.cancelado:
        pagina = await client.listar_contratos(offset=offset, limit=tamanho_pagina)
        itens = pagina.get("items") or []
        total_oracle = pagina.get("totalResults")
        novos = 0
        for item in itens:
            dados = normalizar_contrato(item)
            if not _passa_filtros(dados, p):
                continue
            _upsert_contrato(dados)
            selecionados.append(dados["agreement_header_id"])
            novos += 1
            if p.limite_contratos and len(selecionados) >= p.limite_contratos:
                break
        prog.log(
            f"Página offset={offset}: {plural(len(itens), 'contrato lido', 'contratos lidos')}, "
            f"{plural(novos, 'selecionado')}"
            + (f" (total no Oracle: {total_oracle})" if total_oracle is not None else "")
        )
        prog.etapa(f"Etapa 1 de 4: listando contratos no Oracle ({len(selecionados)} selecionados)")
        if p.limite_contratos and len(selecionados) >= p.limite_contratos:
            break
        if not pagina.get("hasMore") or not itens:
            break
        offset += len(itens)
    return selecionados


def _anexos_do_contrato(agreement_id: int) -> list[Anexo]:
    with sessao() as s:
        return list(s.query(Anexo).filter(Anexo.agreement_header_id == agreement_id).order_by(Anexo.attached_document_id))


def _atualizar_anexo(doc_id: int, **campos) -> None:
    with sessao() as s:
        anexo = s.get(Anexo, doc_id)
        mudou = any(getattr(anexo, k) != v for k, v in campos.items() if k in ("download_status", "texto_status"))
        for k, v in campos.items():
            setattr(anexo, k, v)
        if mudou:
            anexo.alterado_em = agora_utc()


async def _baixar_se_preciso(client: OracleClient, prog: Progresso, anexo: Anexo, pdf_dir: Path, sem: asyncio.Semaphore) -> str:
    rotulo = f"anexo {anexo.attached_document_id} (contrato {anexo.agreement_header_id})"
    try:
        destino = caminho_destino(pdf_dir, anexo.agreement_header_id, anexo.attached_document_id, anexo.file_name)
    except ValueError as e:
        _atualizar_anexo(anexo.attached_document_id, download_status="erro", download_error=str(e))
        prog.log(f"  {rotulo}: erro - {e}")
        return "erro"

    tamanho_ok = destino.exists() and (
        anexo.file_length is None or destino.stat().st_size == anexo.file_length
    )
    if tamanho_ok and (anexo.download_status == "baixado" or anexo.file_length is not None):
        if anexo.download_status != "baixado":
            _atualizar_anexo(anexo.attached_document_id, download_status="baixado", download_error=None, local_path=str(destino))
        prog.log(f"  {rotulo}: já baixado, mantido")
        return "ja_existia"

    if not anexo.file_contents_url:
        _atualizar_anexo(anexo.attached_document_id, download_status="erro", download_error="Anexo sem link FileContents.")
        prog.log(f"  {rotulo}: erro - sem link FileContents")
        return "erro"

    try:
        async with sem:
            if prog.cancelado:
                return "erro"
            tamanho = await client.baixar_arquivo(anexo.file_contents_url, destino, anexo.file_length)
    except OracleErro as e:
        _atualizar_anexo(anexo.attached_document_id, download_status="erro", download_error=str(e))
        prog.log(f"  {rotulo}: erro no download - {e}")
        return "erro"

    hash_sha256 = await asyncio.to_thread(calcular_hash, destino)
    with sessao() as s:
        apagar_paginas(s, anexo.attached_document_id)
    leitura_zerada = {campo: None for campo in COLUNAS_DE_LEITURA if campo != "hash_sha256"}
    _atualizar_anexo(
        anexo.attached_document_id,
        download_status="baixado",
        download_error=None,
        local_path=str(destino),
        hash_sha256=hash_sha256,
        **leitura_zerada,
    )
    prog.log(f"  {rotulo}: baixado ({tamanho} bytes)")
    return "baixado"


@dataclass
class Extracao:
    sem: asyncio.Semaphore
    memoria_mb: int = 1536
    leitura: ConfigLeituraPdf = field(default_factory=ConfigLeituraPdf)


async def _extrair_se_preciso(prog: Progresso, doc_id: int, agreement_id: int, extracao: Extracao | None = None) -> bool:
    with sessao() as s:
        anexo = s.get(Anexo, doc_id)
        if anexo.download_status != "baixado":
            return True
        if anexo.texto_status is not None and anexo.leitura_versao == LEITURA_VERSAO:
            return True
        content_type = anexo.content_type

    rotulo = f"anexo {doc_id} (contrato {agreement_id})"
    extracao = extracao or Extracao(asyncio.Semaphore(1))
    config = dataclasses.replace(extracao.leitura, memoria_mb=extracao.memoria_mb)
    async with extracao.sem:
        leitura = await asyncio.to_thread(ler_anexo, doc_id, config)
    return registrar_leitura(prog.log, rotulo, leitura, content_type)


def registrar_resultado_extracao(registrar, rotulo: str, resultado: ResultadoTexto, content_type: str | None) -> bool:
    if resultado.status == "ok":
        mensagem = f"texto extraído ({plural(resultado.paginas or 0, 'página')})"
    elif resultado.status == "parcial":
        mensagem = (
            f"leitura parcial ({plural(resultado.paginas or 0, 'página')}): páginas sem ler ou com baixa confiança "
            "de OCR - entra na revisão"
        )
    else:
        mensagem = mensagem_de_status(resultado, content_type)
    if mensagem is None:
        registrar(f"  {rotulo}: erro na extração - {resultado.erro}")
        return False
    registrar(f"  {rotulo}: {mensagem}")
    return True


async def _processar_contrato(
    client: OracleClient, prog: Progresso, agreement_id: int, pdf_dir: Path,
    sem_contratos: asyncio.Semaphore, sem_downloads: asyncio.Semaphore, extracao: Extracao,
) -> None:
    async with sem_contratos:
        if prog.cancelado:
            return
        try:
            with sessao() as s:
                contrato = s.get(Contrato, agreement_id)
                tem_anexo = contrato.has_attachments
                numero = contrato.agreement_number
            rotulo = f"Contrato {agreement_id} ({numero})"

            if not tem_anexo:
                prog.log(f"{rotulo}: sem anexos no Oracle")
                prog.item_ok()
                return

            anexos_oracle = await client.listar_anexos(agreement_id)
            for dados in anexos_oracle:
                _upsert_anexo(dados)
            arquivos = [a for a in anexos_oracle if (a.get("datatype_code") or "").upper() == "FILE"]
            prog.log(f"{rotulo}: {plural(len(anexos_oracle), 'anexo')} ({plural(len(arquivos), 'arquivo')})")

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
                    f"Etapas 2 a 4 de 4: anexos, downloads e texto "
                    f"({prog.processados} de {prog.total} contratos)"
                )


async def executar_carga(prog: Progresso, parametros: dict, settings: Settings, client: OracleClient) -> None:
    p = ParametrosCarga(**parametros)
    pdf_dir = settings.pdf_dir_path
    pdf_dir.mkdir(parents=True, exist_ok=True)
    client.aviso = lambda msg: prog.log(f"Oracle: {msg}")
    try:
        prog.log(
            "Carga iniciada: "
            f"limite={p.limite_contratos or 'todos'}, somente_com_anexo={p.somente_com_anexo}, "
            f"status={p.status or 'todos'}, BU={p.procurement_bu or 'todas'}"
        )
        ids = await _etapa_listar_contratos(client, prog, p, settings.oracle_tamanho_pagina)
        prog.definir_total(len(ids))
        prog.log(f"{plural(len(ids), 'contrato selecionado', 'contratos selecionados')} para processar.")
        if prog.cancelado or not ids:
            return

        prog.etapa(f"Etapas 2 a 4 de 4: anexos, downloads e texto (0 de {len(ids)} contratos)")
        sem_contratos = asyncio.Semaphore(settings.oracle_concorrencia)
        sem_downloads = asyncio.Semaphore(settings.oracle_concorrencia)
        extracao = Extracao(
            asyncio.Semaphore(settings.extracao_concorrencia), settings.extracao_memoria_mb,
            leitura=config_leitura_pdf(settings),
        )
        await asyncio.gather(
            *(_processar_contrato(client, prog, cid, pdf_dir, sem_contratos, sem_downloads, extracao) for cid in ids)
        )
    finally:
        await client.fechar()
