from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import TYPE_CHECKING, Callable, Protocol

from app.ai.esquema import INDICES_CAMPO_ANTIGO, RespostaV2
from app.ai.prompt import _principal_atual, ordenar_documentos
from app.pdf_text import STATUS_PARCIAL

if TYPE_CHECKING:
    from app.ai.detectores import Candidato
    from app.ai.prompt import DocumentoPrompt

STATUS = ("confirmado", "ausente", "indeterminado", "conflito")
CAMPOS = ("reajuste", "confidencialidade", "lgpd", "vigencia")
TIPOS_CONTRATUAIS = ("contrato", "aditivo", "distrato")
SITUACOES_LIDAS = ("enviado", "cortado")
PAPEL_ORDEM = {"principal": 0, "especifico": 1, "substituto": 2}
CAMINHO_SEM_REAJUSTE = "reajuste.sem_reajuste"
MOTIVO_SEM_PRINCIPAL = "contrato principal não anexado"
MOTIVO_RESUMO_ERP = "contrato assinado não anexado (só o resumo do ERP)"
MOTIVO_SO_ADITIVO = "contrato assinado não anexado"


@dataclass(frozen=True)
class DocInfo:
    rotulo: str
    attached_document_id: int | None
    categoria: str | None
    versao_contrato: int | None
    data_anexo: str | None
    texto_status: str | None
    situacao: str
    principal_atual: bool
    paginas_baixa_confianca: int = 0


@dataclass
class CampoConsolidado:
    status: str
    valor: str | None
    caminho: str | None
    documento: str | None
    pagina: int | None
    motivos: list[str] = field(default_factory=list)

    def para_dict(self) -> dict:
        return {"status": self.status, "valor": self.valor, "caminho": self.caminho, "documento": self.documento,
                "pagina": self.pagina, "motivos": list(self.motivos)}


@dataclass
class Consolidado:
    reajuste: CampoConsolidado
    confidencialidade: CampoConsolidado
    lgpd: CampoConsolidado
    vigencia: CampoConsolidado
    vigencia_tipo: str | None
    vigencia_calculada: bool
    periodicidade: str | None
    cobertura: str
    motivos_cobertura: list[str]
    contrato_principal_presente: bool
    documentos: dict[str, int | None] = field(default_factory=dict)

    def campos(self) -> tuple[CampoConsolidado, ...]:
        return (self.reajuste, self.confidencialidade, self.lgpd, self.vigencia)

    def exige_revisao(self) -> bool:
        return any(campo.status in ("conflito", "indeterminado") for campo in self.campos())

    def para_dict(self) -> dict:
        return {
            "reajuste": self.reajuste.para_dict(),
            "confidencialidade": self.confidencialidade.para_dict(),
            "lgpd": self.lgpd.para_dict(),
            "vigencia": self.vigencia.para_dict(),
            "vigencia_tipo": self.vigencia_tipo,
            "vigencia_calculada": self.vigencia_calculada,
            "periodicidade": self.periodicidade,
            "cobertura": self.cobertura,
            "motivos_cobertura": list(self.motivos_cobertura),
            "contrato_principal_presente": self.contrato_principal_presente,
            "documentos": dict(self.documentos),
        }


def _anexo_por_rotulo(rotulo: str, ordenados: list[dict]) -> dict:
    digitos = rotulo[1:]
    k = int(digitos) if digitos.isdigit() else 0
    return ordenados[k - 1] if 0 < k <= len(ordenados) else {}


def docs_do_contexto(mapa: dict[str, DocumentoPrompt], anexos: list[dict]) -> dict[str, DocInfo]:
    atual = _principal_atual(anexos)
    ordenados = ordenar_documentos(anexos)
    por_id: dict[object, dict] = {}
    for anexo in anexos:
        por_id.setdefault(anexo.get("attached_document_id"), anexo)
    saida: dict[str, DocInfo] = {}
    for rotulo, doc in mapa.items():
        anexo = por_id.get(doc.attached_document_id) if doc.attached_document_id is not None else None
        if anexo is None:
            anexo = _anexo_por_rotulo(rotulo, ordenados)
        saida[rotulo] = DocInfo(
            rotulo=rotulo,
            attached_document_id=doc.attached_document_id,
            categoria=anexo.get("categoria"),
            versao_contrato=anexo.get("versao_contrato"),
            data_anexo=(anexo.get("data") or "")[:10] or None,
            texto_status=anexo.get("texto_status"),
            situacao=doc.situacao,
            principal_atual=atual is not None and anexo is atual,
            paginas_baixa_confianca=int(anexo.get("paginas_baixa_confianca") or 0),
        )
    return saida


def _frase(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _nome_principal(versao: int | None) -> str:
    return f"contrato principal (versão {versao})" if versao else "contrato principal"


def _principal_nao_lido(docs: dict[str, DocInfo], versao: int | None,
                        lido: bool) -> tuple[str, int | None] | None:
    if versao is None:
        atuais = [d for d in docs.values() if d.principal_atual]
    else:
        atuais = [d for d in docs.values() if d.categoria == "principal" and (d.versao_contrato or 0) == versao]
    if atuais:
        if any(d.situacao in SITUACOES_LIDAS for d in atuais):
            return None
        return "não lido", versao if versao is not None else atuais[0].versao_contrato
    if versao is None or lido:
        return None
    return "não baixado", versao


def _contrato_presente(docs: dict[str, DocInfo], tipos: dict[str, str]) -> tuple[bool, str]:
    anexo_principal = any(d.categoria == "principal" for d in docs.values())
    classificados = [d for d in docs.values() if tipos.get(d.rotulo)]
    if not classificados:
        return anexo_principal, MOTIVO_SEM_PRINCIPAL
    if any(tipos.get(d.rotulo) == "contrato" for d in classificados):
        return True, ""
    if anexo_principal:
        return False, MOTIVO_RESUMO_ERP
    if any(tipos.get(d.rotulo) == "aditivo" for d in classificados):
        return False, MOTIVO_SO_ADITIVO
    return False, MOTIVO_SEM_PRINCIPAL


def cobertura(docs: dict[str, DocInfo], resp: RespostaV2, anexos_nao_baixados: int = 0,
              principal_atual_versao: int | None = None,
              principal_atual_lido: bool = True) -> tuple[str, list[str], bool]:
    tipos = {d.id: d.tipo for d in resp.documentos}
    motivos: list[str] = []

    principal_presente, motivo_sem_contrato = _contrato_presente(docs, tipos)
    if not principal_presente:
        motivos.append(motivo_sem_contrato)

    nao_lido = _principal_nao_lido(docs, principal_atual_versao, principal_atual_lido)
    anexo_principal = any(d.categoria == "principal" for d in docs.values())
    if nao_lido is not None and nao_lido[0] == "não lido":
        motivos.append("contrato principal não lido")
    elif nao_lido is not None and (anexo_principal or principal_presente):
        motivos.append(f"{_nome_principal(nao_lido[1])} não baixado")

    nao_lidos = sum(1 for d in docs.values() if d.situacao == "nao_lido")
    if nao_lidos:
        motivos.append(_frase(nao_lidos, "documento não lido", "documentos não lidos"))

    sem_texto = sum(1 for d in docs.values() if d.situacao == "sem_texto")
    if sem_texto:
        motivos.append(_frase(sem_texto, "documento sem texto", "documentos sem texto"))

    if anexos_nao_baixados:
        motivos.append(_frase(anexos_nao_baixados, "anexo não baixado", "anexos não baixados"))

    parciais = sum(1 for d in docs.values() if d.texto_status == STATUS_PARCIAL)
    if parciais:
        motivos.append(_frase(parciais, "documento lido parcialmente", "documentos lidos parcialmente"))

    cortados = sum(1 for d in docs.values() if d.situacao in ("cortado", "omitido"))
    if cortados:
        motivos.append(f"texto cortado por limite de tamanho ({_frase(cortados, 'documento', 'documentos')})")

    baixa = sum(d.paginas_baixa_confianca for d in docs.values())
    if baixa:
        motivos.append(_frase(baixa, "página com baixa confiança de OCR", "páginas com baixa confiança de OCR"))

    return ("completa" if not motivos else "incompleta"), motivos, principal_presente


@dataclass(frozen=True)
class _Item:
    campo: str
    rotulo: str
    pagina: int
    verificada: bool
    caminho: str
    achado: object
    sem_reajuste: bool = False
    paginas: tuple[int, ...] = ()


@dataclass(frozen=True)
class _Valor:
    valor: str | None
    chave: str
    motivos: tuple[str, ...] = ()
    tipo: str | None = None
    calculada: bool = False
    periodicidade: str | None = None


@dataclass(frozen=True)
class _Contexto:
    docs: dict[str, DocInfo]
    ia_tipo: dict[str, str]
    ia_data: dict[str, str]
    candidatos: list
    inicio: date | None
    versao_atual: int
    cobertura_completa: bool
    motivos_cobertura: list[str]
    versao_contrato: int | None = None
    bloqueio: str | None = None


def _achados(resp: RespostaV2) -> dict[str, tuple[str, object]]:
    saida: dict[str, tuple[str, object]] = {}
    for i, achado in enumerate(resp.reajuste.achados):
        saida[f"reajuste.achados[{i}]"] = ("reajuste", achado)
    if resp.reajuste.sem_reajuste is not None:
        saida[CAMINHO_SEM_REAJUSTE] = ("reajuste", resp.reajuste.sem_reajuste)
    for nome, lista in (("confidencialidade", resp.confidencialidade.achados), ("lgpd", resp.lgpd.achados),
                        ("vigencia", resp.vigencia.achados)):
        for i, achado in enumerate(lista):
            saida[f"{nome}.achados[{i}]"] = (nome, achado)
    return saida


def _itens(resp: RespostaV2, evidencias: list[dict]) -> dict[str, list[_Item]]:
    achados = _achados(resp)
    por_caminho: dict[str, dict] = {}
    for ev in evidencias:
        caminho = ev.get("caminho")
        if caminho not in achados or caminho in por_caminho:
            raise ValueError(f"evidência sem achado correspondente: {caminho}")
        por_caminho[caminho] = ev
    faltam = [caminho for caminho in achados if caminho not in por_caminho]
    if faltam:
        raise ValueError(f"achado sem evidência conferida: {faltam[0]}")

    saida: dict[str, list[_Item]] = {campo: [] for campo in CAMPOS}
    for caminho, (campo, achado) in achados.items():
        ev = por_caminho[caminho]
        verificada = bool(ev.get("verificada"))
        if verificada:
            rotulo = ev.get("documento_encontrado") or ev["documento"]
            paginas = tuple(ev.get("paginas_encontradas") or ()) or (ev["pagina"],)
            pagina = paginas[0]
        else:
            rotulo, pagina = ev["documento"], ev["pagina"]
            paginas = (pagina,)
        saida[campo].append(_Item(campo, rotulo, pagina, verificada, caminho, achado,
                                  sem_reajuste=caminho == CAMINHO_SEM_REAJUSTE, paginas=paginas))
    return saida


def _trecho(resp: RespostaV2, caminho: str | None) -> str | None:
    if not caminho:
        return None
    par = _achados(resp).get(caminho)
    return par[1].trecho if par else None


def _data_ou_none(texto: str | None) -> date | None:
    if not texto:
        return None
    try:
        return date.fromisoformat(texto[:10])
    except ValueError:
        return None


def somar_meses(inicio: date, meses: int) -> date:
    if meses < 0:
        raise ValueError("somar_meses não aceita meses negativos")
    total = inicio.month - 1 + meses
    ano, mes = inicio.year + total // 12, total % 12 + 1
    ultimo_dia = calendar.monthrange(ano, mes)[1]
    return date(ano, mes, min(inicio.day, ultimo_dia))


def _valor(item: _Item, ctx: _Contexto) -> _Valor:
    if item.campo == "reajuste":
        if item.sem_reajuste:
            return _Valor("sem_reajuste", "sem_reajuste")
        achado = item.achado
        return _Valor(achado.indice, achado.indice, periodicidade=achado.periodicidade)
    if item.campo in ("confidencialidade", "lgpd"):
        return _Valor("sim", "sim")
    achado = item.achado
    if achado.tipo == "data_fim":
        return _Valor(achado.data_fim, achado.data_fim, tipo=achado.tipo)
    if achado.tipo == "prazo_meses":
        inicio = _data_ou_none(achado.inicio_referencia) or ctx.inicio
        if inicio is None:
            motivo = f"prazo de {achado.prazo_meses} meses sem data de início"
            return _Valor(None, achado.tipo, (motivo,), tipo=achado.tipo, calculada=True)
        fim = somar_meses(inicio, achado.prazo_meses) - timedelta(days=1)
        return _Valor(fim.isoformat(), fim.isoformat(), tipo=achado.tipo, calculada=True)
    return _Valor(None, achado.tipo, tipo=achado.tipo)


def _ordem_doc(rotulo: str) -> tuple[int, str]:
    digitos = "".join(ch for ch in rotulo if ch.isdigit())
    return (int(digitos) if digitos else 0, rotulo)


def _versao_atual(docs: dict[str, DocInfo]) -> int:
    return max(((d.versao_contrato or 0) for d in docs.values() if d.categoria == "principal"), default=0)


def _camada(rotulo: str, ctx: _Contexto) -> int:
    doc = ctx.docs.get(rotulo)
    if doc is not None and doc.categoria == "principal":
        if doc.principal_atual and ctx.versao_contrato is None:
            return 0
        return 1 if (doc.versao_contrato or 0) < ctx.versao_atual else 0
    if ctx.ia_tipo.get(rotulo) in TIPOS_CONTRATUAIS:
        return 0
    return 2


def _bloqueada(item: _Item, ctx: _Contexto) -> bool:
    return ctx.bloqueio is not None and _camada(item.rotulo, ctx) >= 1


def _data_efetiva(rotulo: str, ctx: _Contexto) -> str:
    doc = ctx.docs.get(rotulo)
    return ctx.ia_data.get(rotulo) or (doc.data_anexo if doc else None) or ""


def _recencia(rotulo: str, ctx: _Contexto) -> tuple[str, int, int]:
    doc = ctx.docs.get(rotulo)
    versao = (doc.versao_contrato if doc else None) or 0
    attached = (doc.attached_document_id if doc else None) or 0
    return (_data_efetiva(rotulo, ctx), versao, attached)


def _escolher_primeiro(itens: list[_Item]) -> tuple[_Item, str | None]:
    return itens[0], None


def _escolher_reajuste(itens: list[_Item]) -> tuple[_Item, str | None]:
    achados = [i for i in itens if not i.sem_reajuste]
    sem = [i for i in itens if i.sem_reajuste]
    if achados:
        escolhido = min(achados, key=lambda i: PAPEL_ORDEM.get(i.achado.papel, len(PAPEL_ORDEM)))
        motivo = f"documento diz que há e que não há reajuste ({escolhido.rotulo})" if sem else None
        return escolhido, motivo
    return sem[0], None


def _outro_indice(item: _Item, ctx: _Contexto) -> str | None:
    indice = item.achado.indice
    indices = [c for c in ctx.candidatos if c.campo == "indice"]
    if any(c.valor == indice and c.forca == "forte" for c in indices):
        return None
    contrarios = [c for c in indices
                  if c.forca == "forte" and c.documento == item.rotulo and c.pagina in item.paginas
                  and c.valor != indice]
    if not contrarios:
        return None
    outro = min(contrarios, key=lambda c: c.inicio)
    return f"detector encontrou outro índice ({outro.valor}) em {item.rotulo} p.{outro.pagina}"


def _contra_sem_reajuste(item: _Item, ctx: _Contexto) -> str | None:
    for c in ctx.candidatos:
        if c.campo == "sem_reajuste" and c.forca == "forte" and c.documento == item.rotulo and c.pagina in item.paginas:
            return f"detector encontrou cláusula sem reajuste em {item.rotulo} p.{c.pagina}"
    return None


def _contra_indice(item: _Item, ctx: _Contexto) -> str | None:
    for c in ctx.candidatos:
        if c.campo == "indice" and c.forca == "forte" and c.documento == item.rotulo:
            return f"detector encontrou índice ({c.valor}) em {c.documento} p.{c.pagina}"
    return None


def _contra_detector_forte_reajuste(item: _Item, ctx: _Contexto) -> str | None:
    if item.sem_reajuste:
        return _contra_indice(item, ctx)
    return _outro_indice(item, ctx) or _contra_sem_reajuste(item, ctx)


def _detector_forte(campo: str, candidatos: list[Candidato]) -> Candidato | None:
    campos = ("indice", "sem_reajuste") if campo == "reajuste" else (campo,)
    fortes = [c for c in candidatos if c.campo in campos and c.forca == "forte"]
    if not fortes:
        return None
    return min(fortes, key=lambda c: (_ordem_doc(c.documento), c.pagina, c.inicio))


def _decidir(campo: str, itens: list[_Item], ctx: _Contexto,
             escolher: Callable[[list[_Item]], tuple[_Item, str | None]],
             extra: Callable[[_Item], str | None] | None = None) -> tuple[CampoConsolidado, _Valor | None]:
    verificados = [i for i in itens if i.verificada and not _bloqueada(i, ctx)]
    bloqueadas = [i for i in itens if i.verificada and _bloqueada(i, ctx)]
    if not verificados:
        if bloqueadas:
            return CampoConsolidado("indeterminado", None, None, None, None, [ctx.bloqueio]), None
        return _sem_evidencia_verificada(campo, itens, ctx)

    por_doc: dict[str, list[_Item]] = {}
    for item in verificados:
        por_doc.setdefault(item.rotulo, []).append(item)
    camada = min(_camada(r, ctx) for r in por_doc)
    da_camada = sorted((r for r in por_doc if _camada(r, ctx) == camada),
                       key=lambda r: _recencia(r, ctx), reverse=True)
    escolhas = {r: escolher(por_doc[r]) for r in da_camada}

    topo = da_camada[0]
    item, motivo_doc = escolhas[topo]
    valor = _valor(item, ctx)
    motivos = [motivo_doc] if motivo_doc else []

    data_topo = _data_efetiva(topo, ctx)
    divergentes = [r for r in da_camada[1:]
                   if data_topo and _data_efetiva(r, ctx) == data_topo
                   and _valor(escolhas[r][0], ctx).chave != valor.chave]
    if divergentes:
        grupo = sorted([topo, *divergentes], key=_ordem_doc)
        motivos.append(f"documentos contraditórios ({', '.join(grupo)})")

    if extra is not None:
        motivo_extra = extra(item)
        if motivo_extra:
            motivos.append(motivo_extra)

    if motivos:
        return CampoConsolidado("conflito", None, item.caminho, item.rotulo, item.pagina, motivos), valor
    return CampoConsolidado("confirmado", valor.valor, item.caminho, item.rotulo, item.pagina,
                            list(valor.motivos)), valor


def _sem_evidencia_verificada(campo: str, itens: list[_Item], ctx: _Contexto) -> tuple[CampoConsolidado, None]:
    motivos: list[str] = []
    documento: str | None = None
    pagina: int | None = None
    if itens:
        primeiro = itens[0]
        motivos.append(f"evidência não conferida no texto ({primeiro.rotulo} p.{primeiro.pagina})")
        documento, pagina = primeiro.rotulo, primeiro.pagina
    forte = _detector_forte(campo, ctx.candidatos)
    if forte is not None:
        motivos.append(f"detector encontrou indício em {forte.documento} p.{forte.pagina} e a IA não")
        if documento is None:
            documento, pagina = forte.documento, forte.pagina
    if motivos:
        return CampoConsolidado("conflito", None, None, documento, pagina, motivos), None
    if ctx.cobertura_completa:
        return CampoConsolidado("ausente", None, None, None, None, []), None
    return CampoConsolidado("indeterminado", None, None, None, None, list(ctx.motivos_cobertura)), None


def _tipos_e_datas_da_ia(resp: RespostaV2) -> tuple[dict[str, str], dict[str, str]]:
    tipo = {d.id: d.tipo for d in resp.documentos}
    data = {d.id: d.data_documento for d in resp.documentos if d.data_documento}
    return tipo, data


def consolidar(resp: RespostaV2, evidencias: list[dict], docs: dict[str, DocInfo],
               candidatos: list[Candidato], inicio_erp: str | None, anexos_nao_baixados: int = 0,
               principal_atual_versao: int | None = None, principal_atual_lido: bool = True) -> Consolidado:
    cobertura_status, motivos_cobertura, presente = cobertura(
        docs, resp, anexos_nao_baixados, principal_atual_versao, principal_atual_lido)
    nao_lido = _principal_nao_lido(docs, principal_atual_versao, principal_atual_lido)
    bloqueio = f"{_nome_principal(nao_lido[1])} {nao_lido[0]}" if nao_lido is not None else None
    tipo, data = _tipos_e_datas_da_ia(resp)
    ctx = _Contexto(
        docs=docs,
        ia_tipo=tipo,
        ia_data=data,
        candidatos=list(candidatos),
        inicio=_data_ou_none(inicio_erp),
        versao_atual=max(principal_atual_versao or 0, _versao_atual(docs)),
        cobertura_completa=cobertura_status == "completa",
        motivos_cobertura=motivos_cobertura,
        versao_contrato=principal_atual_versao,
        bloqueio=bloqueio,
    )
    itens = _itens(resp, evidencias)

    reajuste, val_reajuste = _decidir("reajuste", itens["reajuste"], ctx, _escolher_reajuste,
                                      extra=lambda item: _contra_detector_forte_reajuste(item, ctx))
    confidencialidade, _ = _decidir("confidencialidade", itens["confidencialidade"], ctx, _escolher_primeiro)
    lgpd, _ = _decidir("lgpd", itens["lgpd"], ctx, _escolher_primeiro)
    vigencia, val_vigencia = _decidir("vigencia", itens["vigencia"], ctx, _escolher_primeiro)

    confirmada = vigencia.status == "confirmado" and val_vigencia is not None
    return Consolidado(
        reajuste=reajuste,
        confidencialidade=confidencialidade,
        lgpd=lgpd,
        vigencia=vigencia,
        vigencia_tipo=val_vigencia.tipo if confirmada else None,
        vigencia_calculada=bool(confirmada and val_vigencia.calculada),
        periodicidade=val_reajuste.periodicidade if (val_reajuste is not None and reajuste.caminho) else None,
        cobertura=cobertura_status,
        motivos_cobertura=motivos_cobertura,
        contrato_principal_presente=presente,
        documentos={rotulo: doc.attached_document_id for rotulo, doc in docs.items()},
    )


MOTIVO_PENDENCIA = "pendência de documentação"
MOTIVO_CONFIANCA_BAIXA = "confiança baixa da IA"

_CAMPOS_REVISAO = (
    ("indice", "reajuste", "auto_confirmar_indice"),
    ("confidencialidade", "confidencialidade", "auto_confirmar_confidencialidade"),
    ("lgpd", "lgpd", "auto_confirmar_lgpd"),
    ("vigencia", "vigencia", "auto_confirmar_vigencia"),
)


class ChavesRevisao(Protocol):
    auto_confirmar_indice: bool
    auto_confirmar_confidencialidade: bool
    auto_confirmar_lgpd: bool
    auto_confirmar_vigencia: bool


def regra_revisao(cons: Consolidado, settings: ChavesRevisao,
                  confianca: str | None = None) -> tuple[bool, bool, list[str]]:
    motivos: list[str] = []
    pendencia = False
    incompleta = cons.cobertura != "completa"
    for nome, atributo, chave in _CAMPOS_REVISAO:
        campo: CampoConsolidado = getattr(cons, atributo)
        if campo.status == "conflito":
            motivos.append(f"{nome}: {campo.motivos[0] if campo.motivos else 'evidências em conflito'}")
        elif campo.status == "confirmado":
            if nome == "vigencia" and cons.vigencia_calculada:
                motivos.append("vigencia: data calculada a partir de prazo")
            elif incompleta:
                motivos.append(f"{nome}: cobertura de leitura incompleta")
            elif not getattr(settings, chave):
                motivos.append(f"{nome}: confirmação automática desligada")
        elif campo.status == "indeterminado":
            pendencia = True
    if pendencia:
        motivos.append(MOTIVO_PENDENCIA)
        motivos.extend(m for m in cons.motivos_cobertura if m not in motivos)
    if confianca == "baixa":
        motivos.append(MOTIVO_CONFIANCA_BAIXA)
    return bool(motivos), pendencia, motivos


def colunas_antigas(cons: Consolidado, resp: RespostaV2, fim_erp: str | None) -> dict:
    r = cons.reajuste
    if r.status != "confirmado" or r.valor == "sem_reajuste":
        indice = "nao_encontrado"
    elif r.valor in INDICES_CAMPO_ANTIGO:
        indice = r.valor
    else:
        indice = "outro"
    trecho_reajuste = None if r.caminho in (None, CAMINHO_SEM_REAJUSTE) else _trecho(resp, r.caminho)

    data_fim = cons.vigencia.valor if cons.vigencia.status == "confirmado" else None
    fim = (fim_erp or "")[:10] or None
    return {
        "indice_reajuste": indice,
        "trecho_reajuste": trecho_reajuste,
        "periodicidade_reajuste": cons.periodicidade,
        "tem_clausula_confidencialidade": "sim" if cons.confidencialidade.status == "confirmado" else "nao_encontrado",
        "trecho_confidencialidade": _trecho(resp, cons.confidencialidade.caminho),
        "menciona_lgpd": cons.lgpd.status == "confirmado",
        "trecho_lgpd": _trecho(resp, cons.lgpd.caminho),
        "data_fim_vigencia_pdf": data_fim,
        "divergencia_vigencia": bool(data_fim) and data_fim != fim,
    }
