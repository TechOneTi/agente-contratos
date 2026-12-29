from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import defaultdict

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, select

from app.ai import claude_login
from app.ai.analisar import (
    MOTIVO_SEM_ANEXO, MOTIVO_SEM_DOWNLOAD, ErroAnalise, ErroLimiteUso, analisar_contrato, resultado_sem_ia,
)
from app.ai.esquema import PROMPT_VERSAO
from app.config import Settings, get_settings
from app.db import sessao
from app.jobs.gerenciador import MAX_PAUSAS_POR_CONTRATO, Progresso
from app.leitura.despachante import LEITURA_VERSAO
from app.pdf_text import STATUS_COM_TEXTO
from app.texto import plural
from app.models import Analise, Anexo, Contrato, PaginaAnexo, agora_utc

CAMPOS_ANALISE = (
    "indice_reajuste", "trecho_reajuste", "periodicidade_reajuste", "tem_clausula_confidencialidade",
    "trecho_confidencialidade", "menciona_lgpd", "trecho_lgpd", "data_fim_vigencia_pdf",
    "divergencia_vigencia", "resumo", "confianca", "precisa_revisao", "modelo_usado", "raw_json",
    "prompt_versao", "leitura_versao", "hash_documentos",
    "status_indice", "status_confidencialidade", "status_lgpd", "status_vigencia", "vigencia_tipo",
    "vigencia_calculada", "cobertura", "motivos_cobertura", "contrato_principal_presente", "resultado_v2",
    "pendencia_documentacao", "motivos_revisao",
)
CAMPOS_JSON_ANALISE = ("motivos_cobertura", "resultado_v2", "motivos_revisao")

MOTIVOS_DESATUALIZADO = ("prompt", "leitura", "documentos")


class ParametrosAnalise(BaseModel):
    somente_nao_analisados: bool = True
    ids: list[int] | None = Field(default=None, max_length=10_000)
    limite: int | None = Field(default=None, ge=1, le=100_000)
    somente_desatualizados: bool = False

    @model_validator(mode="after")
    def _criterios_compativeis(self):
        if self.somente_desatualizados and self.somente_nao_analisados:
            raise ValueError(
                "Para reanalisar só os desatualizados, desmarque \"somente_nao_analisados\" "
                "(são critérios diferentes: um pede os sem análise, o outro os desatualizados)."
            )
        return self


class ContratoNaoEncontrado(ErroAnalise):
    pass


class MotorIndisponivel(Exception):
    pass


def verificar_motor(settings: Settings) -> None:
    if settings.ai_mode == "cli":
        if not claude_login.conexao(settings).conectado():
            raise MotorIndisponivel("Claude não conectado. Conecte o Claude em Configurações.")
    elif settings.ai_mode == "api":
        if not settings.anthropic_api_key.get_secret_value():
            raise MotorIndisponivel("Modo api sem ANTHROPIC_API_KEY no .env.")
    elif settings.ai_mode == "mock" and not settings.oracle_mock:
        raise MotorIndisponivel("AI_MODE=mock só pode ser usado com ORACLE_MOCK=true (dados fictícios).")


def concorrencia(settings: Settings) -> int:
    return 1 if settings.ai_mode == "cli" else settings.ai_concorrencia


def _chave_recencia(a: Anexo):
    return (a.oracle_creation_date or "", a.attached_document_id)


def _paginas_baixa_confianca(s, anexos: list[Anexo], limite: float) -> dict[int, int]:
    ids = [a.attached_document_id for a in anexos if a.duplicado_de is None]
    if not ids:
        return {}
    linhas = s.execute(
        select(PaginaAnexo.attached_document_id, func.count())
        .where(PaginaAnexo.attached_document_id.in_(ids), PaginaAnexo.confianca_ocr.is_not(None),
               PaginaAnexo.confianca_ocr < limite)
        .group_by(PaginaAnexo.attached_document_id)
    ).all()
    return {attached_id: total for attached_id, total in linhas}


def _principal_da_versao_atual(principais: list[Anexo]) -> tuple[int | None, bool]:
    if not principais:
        return None, True
    maior = max(p.versao_contrato or 0 for p in principais)
    atuais = [p for p in principais if (p.versao_contrato or 0) == maior]
    lido = any(
        p.download_status == "baixado" and p.texto_status in STATUS_COM_TEXTO and (p.texto_extraido or "").strip()
        for p in atuais
    )
    return maior, lido


def dados_para_analise(agreement_id: int) -> tuple[dict, list[dict]]:
    limite = get_settings().ocr_confianca_minima
    with sessao() as s:
        c = s.get(Contrato, agreement_id)
        if c is None:
            raise ContratoNaoEncontrado("Contrato não encontrado.")
        contrato = {
            "agreement_header_id": c.agreement_header_id,
            "agreement_number": c.agreement_number,
            "supplier": c.supplier,
            "procurement_bu": c.procurement_bu,
            "description": c.description,
            "start_date": c.start_date,
            "end_date": c.end_date,
        }
        anexos = s.scalars(
            select(Anexo).where(Anexo.agreement_header_id == agreement_id, Anexo.download_status == "baixado")
        ).all()
        anexos = sorted(anexos, key=_chave_recencia, reverse=True)
        baixa = _paginas_baixa_confianca(s, anexos, limite)
        contrato["anexos_nao_baixados"] = s.scalar(
            select(func.count()).select_from(Anexo).where(
                Anexo.agreement_header_id == agreement_id, Anexo.download_status.in_(("erro", "pendente")))
        ) or 0
        principais = s.scalars(
            select(Anexo).where(Anexo.agreement_header_id == agreement_id, Anexo.categoria == "principal")
        ).all()
        contrato["principal_atual_versao"], contrato["principal_atual_lido"] = _principal_da_versao_atual(principais)
        lista = [
            {
                "attached_document_id": a.attached_document_id,
                "file_name": a.file_name,
                "data": (a.oracle_creation_date or "")[:10] or None,
                "texto": a.texto_extraido or "",
                "texto_status": a.texto_status,
                "categoria": a.categoria,
                "versao_contrato": a.versao_contrato,
                "tipo_real": a.tipo_real,
                "leitura_origem": a.leitura_origem,
                "confianca_ocr_media": a.confianca_ocr_media,
                "hash_sha256": a.hash_sha256,
                "leitura_versao": a.leitura_versao,
                "paginas_baixa_confianca": baixa.get(a.attached_document_id, 0),
            }
            for a in anexos
        ]
    return contrato, lista


def versoes_dos_documentos(anexos: list[dict]) -> tuple[int | None, str | None]:
    if not anexos:
        return None, None
    versoes = [a.get("leitura_versao") for a in anexos]
    leitura = None if any(v is None for v in versoes) else min(versoes)
    pares = sorted(f"{a['attached_document_id']}:{a.get('hash_sha256') or ''}" for a in anexos)
    return leitura, hashlib.sha256("\n".join(pares).encode("utf-8")).hexdigest()


_FORMATO_VERSAO = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){0,5}")


def _partes_versao(texto: str | None) -> tuple[int, ...] | None:
    if not texto or not _FORMATO_VERSAO.fullmatch(texto.strip()):
        return None
    partes = [int(p) for p in texto.strip().split(".")]
    while len(partes) > 1 and partes[-1] == 0:
        partes.pop()
    return tuple(partes)


def versao_desatualizada(salva: str | None, atual: str) -> bool:
    partes_salva = _partes_versao(salva)
    if partes_salva is None:
        return True
    return partes_salva < _partes_versao(atual)


def desatualizados() -> dict:
    with sessao() as s:
        analises = s.execute(
            select(Analise.agreement_header_id, Analise.prompt_versao, Analise.leitura_versao,
                   Analise.hash_documentos, Analise.revisado_por_humano)
            .where(Analise.analisado_em.is_not(None))
            .order_by(Analise.agreement_header_id)
        ).all()
        baixados: dict[int, list[dict]] = defaultdict(list)
        for contrato_id, doc_id, hash_sha256, leitura in s.execute(
            select(Anexo.agreement_header_id, Anexo.attached_document_id, Anexo.hash_sha256, Anexo.leitura_versao)
            .where(Anexo.download_status == "baixado")
        ):
            baixados[contrato_id].append(
                {"attached_document_id": doc_id, "hash_sha256": hash_sha256, "leitura_versao": leitura}
            )
    ids: list[int] = []
    revisados_fora = 0
    por_motivo = {m: 0 for m in MOTIVOS_DESATUALIZADO}
    for contrato_id, prompt, leitura, hash_salvo, revisado in analises:
        leitura_atual, hash_atual = versoes_dos_documentos(baixados.get(contrato_id, []))
        motivos = []
        if versao_desatualizada(prompt, PROMPT_VERSAO):
            motivos.append("prompt")
        if leitura_atual == LEITURA_VERSAO and (leitura is None or leitura < leitura_atual):
            motivos.append("leitura")
        if hash_salvo is None or hash_salvo != hash_atual:
            motivos.append("documentos")
        if not motivos:
            continue
        if revisado:
            revisados_fora += 1
            continue
        ids.append(contrato_id)
        for motivo in motivos:
            por_motivo[motivo] += 1
    return {"ids": ids, "por_motivo": por_motivo, "revisados_fora": revisados_fora}


def texto_motivos(por_motivo: dict) -> str:
    return " · ".join(f"{m}: {por_motivo.get(m, 0)}" for m in MOTIVOS_DESATUALIZADO)


ROTULO_CONFIANCA = {"alta": "alta", "media": "média", "baixa": "baixa"}


def _valor_coluna(campo: str, valor):
    if campo in CAMPOS_JSON_ANALISE and valor is not None:
        return json.dumps(valor, ensure_ascii=False)
    return valor


def gravar_analise(agreement_id: int, resultado: dict) -> None:
    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).first()
        if a is None:
            a = Analise(agreement_header_id=agreement_id)
            s.add(a)
        a.avisos = json.dumps(resultado.get("avisos") or [], ensure_ascii=False)
        a.ultimo_erro = None
        a.ultimo_erro_em = None
        a.processado_em = agora_utc()
        if resultado.get("ia_chamada") is False:
            for campo in CAMPOS_ANALISE:
                setattr(a, campo, None)
            a.evidencias = None
            a.precisa_revisao = True
            a.pendencia_documentacao = resultado.get("pendencia_documentacao")
            a.motivos_revisao = _valor_coluna("motivos_revisao", resultado.get("motivos_revisao"))
            a.analisado_em = None
            a.motivo_sem_analise = resultado.get("motivo_sem_analise")
        else:
            for campo in CAMPOS_ANALISE:
                setattr(a, campo, _valor_coluna(campo, resultado.get(campo)))
            evidencias = resultado.get("evidencias")
            a.evidencias = json.dumps(evidencias, ensure_ascii=False) if evidencias is not None else None
            a.analisado_em = agora_utc()
            a.motivo_sem_analise = None
        a.revisado_por_humano = False
        a.revisado_em = None


def gravar_erro(agreement_id: int, mensagem: str) -> None:
    with sessao() as s:
        a = s.scalars(select(Analise).where(Analise.agreement_header_id == agreement_id)).first()
        if a is None:
            a = Analise(agreement_header_id=agreement_id, revisado_por_humano=False)
            s.add(a)
        a.ultimo_erro = mensagem[:1000]
        a.ultimo_erro_em = agora_utc()


def analisar_e_gravar(agreement_id: int) -> dict:
    try:
        contrato, anexos = dados_para_analise(agreement_id)
        leitura, hash_documentos = versoes_dos_documentos(anexos)
        if not anexos:
            with sessao() as s:
                tem_anexo = s.get(Contrato, agreement_id).has_attachments
            resultado = resultado_sem_ia(MOTIVO_SEM_DOWNLOAD if tem_anexo else MOTIVO_SEM_ANEXO)
        else:
            resultado = analisar_contrato(contrato, anexos)
    except ContratoNaoEncontrado:
        raise
    except ErroLimiteUso:
        raise
    except ErroAnalise as e:
        gravar_erro(agreement_id, str(e))
        raise
    except Exception as e:
        gravar_erro(agreement_id, f"Erro inesperado na análise ({type(e).__name__}).")
        raise ErroAnalise(f"Erro inesperado na análise ({type(e).__name__}).") from e
    resultado = {**resultado, "leitura_versao": leitura, "hash_documentos": hash_documentos}
    gravar_analise(agreement_id, resultado)
    return resultado


def _pendentes():
    anexo_mudou = (
        select(Anexo.attached_document_id)
        .where(
            Anexo.agreement_header_id == Analise.agreement_header_id,
            Anexo.alterado_em.is_not(None),
            Anexo.alterado_em > Analise.processado_em,
        )
        .exists()
    )
    ja_resolvidos = select(Analise.agreement_header_id).where(
        or_(
            Analise.analisado_em.is_not(None),
            and_(Analise.motivo_sem_analise.is_not(None), Analise.processado_em.is_not(None), ~anexo_mudou),
        )
    )
    return Contrato.agreement_header_id.not_in(ja_resolvidos)


def ids_inexistentes(ids: list[int]) -> list[int]:
    with sessao() as s:
        existentes = set(s.scalars(select(Contrato.agreement_header_id).where(Contrato.agreement_header_id.in_(ids))))
    return [i for i in ids if i not in existentes]


def selecionar_contratos(p: ParametrosAnalise) -> list[int]:
    if p.somente_desatualizados:
        escolhidos = desatualizados()["ids"]
        if p.ids:
            pedidos = set(p.ids)
            escolhidos = [i for i in escolhidos if i in pedidos]
        return escolhidos[: p.limite] if p.limite else escolhidos
    with sessao() as s:
        consulta = select(Contrato.agreement_header_id).order_by(Contrato.agreement_header_id)
        if p.ids:
            consulta = consulta.where(Contrato.agreement_header_id.in_(p.ids))
        if p.somente_nao_analisados:
            consulta = consulta.where(_pendentes())
        if p.limite:
            consulta = consulta.limit(p.limite)
        return list(s.scalars(consulta))


def explicar_vazio(p: ParametrosAnalise) -> str:
    if p.somente_desatualizados:
        return "Nada a reanalisar: nenhuma análise desatualizada."
    with sessao() as s:
        total = s.scalar(select(func.count()).select_from(Contrato)) or 0
    if total == 0:
        return "Nada a analisar: nenhum contrato carregado. Rode uma carga primeiro."
    if p.ids and p.somente_nao_analisados:
        return ("Nada a analisar: os contratos informados já foram analisados (ou verificados sem IA). "
                "Desmarque \"Somente contratos ainda não analisados\" para analisar de novo.")
    if p.somente_nao_analisados:
        return ("Nada a analisar: todos os contratos já foram analisados. "
                "Desmarque \"Somente contratos ainda não analisados\" para analisar de novo.")
    return "Nada a analisar."


async def _processar(prog: Progresso, agreement_id: int, sem: asyncio.Semaphore) -> None:
    async with sem:
        if prog.cancelado:
            return
        with sessao() as s:
            numero = s.get(Contrato, agreement_id).agreement_number
        rotulo = f"Contrato {agreement_id} ({numero})"
        pausas = 0
        while True:
            await prog.aguardar_se_pausado()
            if prog.cancelado:
                return
            try:
                resultado = await asyncio.to_thread(analisar_e_gravar, agreement_id)
            except ErroLimiteUso as e:
                pausas += 1
                if pausas > MAX_PAUSAS_POR_CONTRATO:
                    mensagem = (f"O Claude recusou por limite de uso {MAX_PAUSAS_POR_CONTRATO + 1} vezes seguidas; "
                                "analise este contrato de novo mais tarde.")
                    gravar_erro(agreement_id, mensagem)
                    prog.log(f"{rotulo}: erro - {mensagem}")
                    prog.item_erro()
                    return
                await prog.pausar_por_limite(e.retomar_em)
                continue
            except ErroAnalise as e:
                prog.zerar_esperas_sem_horario()
                prog.log(f"{rotulo}: erro - {e}")
                prog.item_erro()
            else:
                prog.zerar_esperas_sem_horario()
                for aviso in resultado.get("avisos") or []:
                    prog.log(f"  {rotulo}: aviso - {aviso}")
                if resultado.get("ia_chamada") is False:
                    prog.log(f"{rotulo}: {resultado['motivo_sem_analise']} - precisa revisão")
                    prog.item_sem_ia()
                else:
                    segunda = resultado.get("segunda_passada") or {}
                    if segunda.get("chamadas"):
                        prog.log(f"{rotulo}: segunda passada - {segunda['chamadas']} chamada(s), "
                                 f"{segunda['resolvidos']} campo(s) resolvido(s)")
                    revisao = " - precisa revisão" if resultado.get("precisa_revisao") else ""
                    confianca = ROTULO_CONFIANCA.get(resultado.get("confianca"), resultado.get("confianca"))
                    prog.log(f"{rotulo}: analisado (confiança {confianca}){revisao}")
                    prog.item_ok()
            finally:
                if not prog.cancelado:
                    prog.etapa(f"Analisando contratos ({prog.processados} de {prog.total})")
            return


async def executar_analise(prog: Progresso, parametros: dict, settings: Settings) -> None:
    p = ParametrosAnalise(**parametros)
    n = concorrencia(settings)
    prog.log(
        f"Análise iniciada: modo de IA={settings.ai_mode}, somente_nao_analisados={p.somente_nao_analisados}, "
        f"somente_desatualizados={p.somente_desatualizados}, "
        f"ids={len(p.ids) if p.ids else 'todos'}, limite={p.limite or 'sem limite'}, "
        f"contratos ao mesmo tempo={n}"
    )
    if settings.ai_mode == "mock":
        prog.log("ATENÇÃO: IA SIMULADA (regras simples, sem IA real). Resultados só para demonstração.")
    if p.somente_desatualizados:
        info = desatualizados()
        prog.log(f"Análises desatualizadas: {len(info['ids'])} ({texto_motivos(info['por_motivo'])}).")
        if info["revisados_fora"]:
            revisadas = plural(info["revisados_fora"], "revisada por pessoa, não incluída",
                               "revisadas por pessoa, não incluídas")
            prog.log(f"{revisadas} (a revisão humana não é apagada; reanalise pelos ids se quiser).")
    ids = selecionar_contratos(p)
    if p.ids:
        pulados = sorted(set(p.ids) - set(ids))
        if pulados and p.somente_desatualizados:
            texto = plural(len(pulados), "contrato informado não está desatualizado, pulado",
                           "contratos informados não estão desatualizados, pulados")
            prog.log(f"{texto}: {', '.join(map(str, pulados[:20]))}.")
        elif pulados:
            prog.log(f"{plural(len(pulados), 'contrato informado já analisado, pulado', 'contratos informados já analisados, pulados')}: "
                     f"{', '.join(map(str, pulados[:20]))}. Desmarque \"Somente não analisados\" para refazer.")
    prog.definir_total(len(ids))
    prog.log(f"{plural(len(ids), 'contrato selecionado', 'contratos selecionados')} para análise.")
    if not ids:
        motivo = explicar_vazio(p)
        prog.log(motivo)
        prog.resumo_final = motivo
        return
    prog.etapa(f"Analisando contratos (0 de {len(ids)})")
    sem = asyncio.Semaphore(n)
    await asyncio.gather(*(_processar(prog, cid, sem) for cid in ids))
