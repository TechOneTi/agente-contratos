from __future__ import annotations

import functools
import json
import logging
import re
import subprocess
import tempfile
import time
from typing import Callable

from app.ai import claude_login, limite
from app.ai.erros import ErroAnalise
from app.ai.consolidacao import colunas_antigas, consolidar, docs_do_contexto, regra_revisao
from app.ai.detectores import detectar
from app.ai.esquema import (
    ESQUEMA_V2, PROMPT_VERSAO, RespostaV2, extrair_json, para_campos_antigos, validar_contexto,
    validar_resposta_v2,
)
from app.ai.evidencia import paginas_do_mapa, verificar
from app.ai.segunda_passada import ESQUEMA_SEGUNDA_PASSADA, INSTRUCOES_SEGUNDA_PASSADA, resolver_conflitos
from app.ai.prompt import INSTRUCOES, DocumentoPrompt, montar_mensagem, mensagem_correcao
from app.config import Settings, get_settings
from app.pdf_text import STATUS_COM_TEXTO, STATUS_NAO_LIDOS, STATUS_PARCIAL
from app.texto import plural
from app.ai.limite import ErroLimiteUso

log = logging.getLogger(__name__)

_MAX_RESPOSTA_REENVIADA = 8_000

validar_resposta = validar_resposta_v2


def _evidencias(resp: RespostaV2):
    for i, a in enumerate(resp.reajuste.achados):
        yield f"reajuste.achados[{i}]", a
    if resp.reajuste.sem_reajuste is not None:
        yield "reajuste.sem_reajuste", resp.reajuste.sem_reajuste
    for i, a in enumerate(resp.confidencialidade.achados):
        yield f"confidencialidade.achados[{i}]", a
    for i, a in enumerate(resp.lgpd.achados):
        yield f"lgpd.achados[{i}]", a
    for i, a in enumerate(resp.vigencia.achados):
        yield f"vigencia.achados[{i}]", a


def _pagina(numeros: tuple[int, ...] | list[int]) -> str:
    return "-".join(str(n) for n in numeros)


def _aviso_da_evidencia(caminho: str, evidencia, r) -> str | None:
    if not r.verificada and r.motivo == "numero_diferente":
        return f"{caminho}: número do trecho não bate com o texto enviado ({evidencia.documento} p.{evidencia.pagina})"
    if not r.verificada and r.motivo == "indice_diferente":
        return f"{caminho}: índice do trecho não bate com o texto enviado ({evidencia.documento} p.{evidencia.pagina})"
    if not r.verificada:
        return (f"{caminho}: trecho não encontrado no texto enviado "
                f"({evidencia.documento} p.{evidencia.pagina}; nota {r.score:.1f})")
    if r.documento_corrigido:
        return (f"{caminho}: trecho citado em {evidencia.documento} p.{evidencia.pagina} "
                f"está em {r.documento_encontrado} p.{_pagina(r.paginas_encontradas)}")
    if r.pagina_corrigida:
        return (f"{caminho}: página corrigida de {evidencia.pagina} para {_pagina(r.paginas_encontradas)} "
                f"em {evidencia.documento}")
    return None


def _textos_enviados(paginas) -> dict[str, dict[int, str]]:
    return {rotulo: {numero: pagina.texto for numero, pagina in por_pagina.items()}
            for rotulo, por_pagina in paginas.items()}


_COLUNAS_TRECHO_SEGUNDA = (("reajuste", "trecho_reajuste"), ("confidencialidade", "trecho_confidencialidade"),
                           ("lgpd", "trecho_lgpd"))


def pos_processar(resp: RespostaV2, contrato: dict, anexos: list[dict],
                  mapa: dict[str, DocumentoPrompt], settings: Settings | None = None,
                  chamar: Callable[[str, list[dict]], tuple[str, str]] | None = None) -> tuple[dict, list[str]]:
    settings = settings if settings is not None else get_settings()
    dados = para_campos_antigos(resp)
    fim_erp = (contrato.get("end_date") or "")[:10] or None

    avisos: list[str] = []
    evidencias: list[dict] = []
    paginas = paginas_do_mapa(mapa)
    for caminho, evidencia in _evidencias(resp):
        r = verificar(evidencia.trecho, evidencia.documento, evidencia.pagina, paginas,
                      limiar_nativo=settings.evidencia_limiar_nativo, limiar_ocr=settings.evidencia_limiar_ocr)
        aviso = _aviso_da_evidencia(caminho, evidencia, r)
        if aviso:
            avisos.append(aviso)
        evidencias.append({
            "caminho": caminho, "documento": evidencia.documento, "pagina": evidencia.pagina,
            "verificada": r.verificada, "score": round(r.score, 1),
            "documento_encontrado": r.documento_encontrado, "paginas_encontradas": list(r.paginas_encontradas),
            "pagina_corrigida": r.pagina_corrigida, "documento_corrigido": r.documento_corrigido,
            "inicio": r.inicio, "fim": r.fim, "motivo": r.motivo,
        })

    candidatos = detectar(_textos_enviados(paginas))
    cons = consolidar(resp, evidencias, docs_do_contexto(mapa, anexos), candidatos,
                      contrato.get("start_date"), anexos_nao_baixados=contrato.get("anexos_nao_baixados") or 0,
                      principal_atual_versao=contrato.get("principal_atual_versao"),
                      principal_atual_lido=contrato.get("principal_atual_lido", True))
    resumo_sp: dict | None = None
    trechos_sp: dict[str, str] = {}
    if chamar is not None:
        cons, resumo_sp, avisos_sp = resolver_conflitos(cons, resp, paginas, candidatos, chamar, settings,
                                                        contrato.get("start_date"), trechos=trechos_sp)
        avisos.extend(avisos_sp)
    dados.update(colunas_antigas(cons, resp, fim_erp))
    for campo, coluna in _COLUNAS_TRECHO_SEGUNDA:
        if campo in trechos_sp:
            dados[coluna] = trechos_sp[campo]
    precisa, pendencia, motivos = regra_revisao(cons, settings, confianca=dados["confianca"])
    dados.update(precisa_revisao=precisa, pendencia_documentacao=pendencia, motivos_revisao=motivos)
    resultado_v2 = cons.para_dict()
    if resumo_sp is not None:
        resultado_v2["segunda_passada"] = resumo_sp
    dados.update(
        status_indice=cons.reajuste.status,
        status_confidencialidade=cons.confidencialidade.status,
        status_lgpd=cons.lgpd.status,
        status_vigencia=cons.vigencia.status,
        vigencia_tipo=cons.vigencia_tipo,
        vigencia_calculada=cons.vigencia_calculada,
        cobertura=cons.cobertura,
        motivos_cobertura=list(cons.motivos_cobertura),
        contrato_principal_presente=cons.contrato_principal_presente,
        resultado_v2=resultado_v2,
    )
    if resumo_sp is not None:
        dados["segunda_passada"] = resumo_sp
    dados["evidencias"] = evidencias
    return dados, avisos


def _mensagens_em_texto(mensagens: list[dict]) -> str:
    if len(mensagens) == 1:
        return mensagens[0]["content"]
    partes = [mensagens[0]["content"]]
    for m in mensagens[1:]:
        rotulo = "SUA RESPOSTA ANTERIOR" if m["role"] == "assistant" else "NOVO PEDIDO"
        partes.append(f"\n\n=== {rotulo} ===\n{m['content']}")
    return "".join(partes)


@functools.lru_cache(maxsize=8)
def cli_tem_json_schema(claude_bin: str) -> bool:
    try:
        r = subprocess.run([claude_bin, "--help"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Não foi possível ler a ajuda do Claude Code (%s): usando a saída em texto.", type(e).__name__)
        return False
    return "--json-schema" in (r.stdout or "")


def _esquema_do_pedido(sistema: str) -> dict:
    return ESQUEMA_SEGUNDA_PASSADA if "[SEGUNDA PASSADA]" in sistema else ESQUEMA_V2


def _chamar_cli(sistema: str, mensagens: list[dict], settings: Settings) -> tuple[str, str]:
    comando = [
        settings.claude_bin, "-p", "--output-format", "json",
        "--system-prompt", sistema,
        "--tools", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
    ]
    com_schema = cli_tem_json_schema(settings.claude_bin)
    if com_schema:
        comando += ["--json-schema", json.dumps(_esquema_do_pedido(sistema), ensure_ascii=False)]
    if settings.ai_cli_sem_configuracoes:
        comando += ["--setting-sources", ""]
    with tempfile.TemporaryDirectory(prefix="analise-") as pasta_vazia:
        try:
            r = subprocess.run(
                comando,
                input=_mensagens_em_texto(mensagens),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=claude_login.ambiente(settings),
                cwd=pasta_vazia,
                timeout=settings.ai_timeout_segundos,
            )
        except FileNotFoundError:
            raise ErroAnalise("Claude Code não encontrado nesta máquina (comando `claude`).")
        except subprocess.TimeoutExpired:
            raise ErroAnalise(f"O Claude Code não respondeu em {int(settings.ai_timeout_segundos)} s.")

    try:
        envelope = claude_login.extrair_objeto_json(r.stdout or "")
    except (ValueError, json.JSONDecodeError):
        if r.returncode != 0:
            texto = f"{r.stdout or ''}\n{r.stderr or ''}"
            if limite.e_limite(texto):
                raise ErroLimiteUso(limite.horario_de_retomada(texto, limite.agora()))
            raise ErroAnalise(f"O Claude Code terminou com erro (código {r.returncode}).")
        raise ErroAnalise("Saída do Claude Code em formato inesperado.")

    if envelope.get("is_error") or envelope.get("subtype") not in (None, "success"):
        texto = str(envelope.get("result") or envelope.get("subtype") or "")
        if limite.e_limite(texto):
            raise ErroLimiteUso(limite.horario_de_retomada(texto, limite.agora()))
        if "login" in texto.lower() or "auth" in texto.lower():
            raise ErroAnalise("Claude não conectado. Conecte o Claude em Configurações.")
        subtipo = envelope.get("subtype")
        raise ErroAnalise(f"O Claude Code devolveu erro ({subtipo if isinstance(subtipo, str) and subtipo else 'erro'}).")

    estruturado = envelope.get("structured_output") if com_schema else None
    if isinstance(estruturado, dict):
        resultado = json.dumps(estruturado, ensure_ascii=False)
    else:
        resultado = envelope.get("result")
        if not isinstance(resultado, str):
            raise ErroAnalise("Saída do Claude Code sem o campo 'result'.")
    modelos = envelope.get("modelUsage")
    modelo = next(iter(modelos), None) if isinstance(modelos, dict) and modelos else None
    return resultado, f"cli:{modelo or 'claude-code'}"


def _criar_cliente_anthropic(settings: Settings):
    import anthropic

    return anthropic.Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value(),
        timeout=settings.ai_timeout_segundos,
        max_retries=2,
    )


def _chamar_api(sistema: str, mensagens: list[dict], settings: Settings) -> tuple[str, str]:
    import anthropic

    if not settings.anthropic_api_key.get_secret_value():
        raise ErroAnalise("ANTHROPIC_API_KEY não configurada no .env (modo api).")
    cliente = _criar_cliente_anthropic(settings)
    try:
        resp = cliente.messages.create(
            model=settings.anthropic_model,
            max_tokens=settings.ai_max_tokens,
            system=sistema,
            messages=mensagens,
            output_config={"format": {"type": "json_schema", "schema": _esquema_do_pedido(sistema)}},
        )
    except anthropic.AuthenticationError:
        raise ErroAnalise("Chave da API da Anthropic inválida (modo api).")
    except anthropic.NotFoundError:
        raise ErroAnalise(f"Modelo não encontrado na API: {settings.anthropic_model}.")
    except anthropic.RateLimitError as e:
        raise limite.limite_da_api(e, limite.agora())
    except anthropic.APIStatusError as e:
        pausa = limite.limite_da_api(e, limite.agora())
        if pausa is not None:
            raise pausa
        raise ErroAnalise(f"Erro da API da Anthropic (HTTP {e.status_code}).")
    except anthropic.APIConnectionError:
        raise ErroAnalise("Sem conexão com a API da Anthropic.")

    if resp.stop_reason == "refusal":
        raise ErroAnalise("A IA recusou analisar este contrato (stop_reason=refusal).")
    if resp.stop_reason == "max_tokens":
        raise ErroAnalise("Resposta da IA cortada no limite de tokens (AI_MAX_TOKENS).")
    texto = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", None) == "text")
    return texto, f"api:{getattr(resp, 'model', None) or settings.anthropic_model}"


_INDICES_MOCK = [
    ("IPCA-E", r"\bIPCA-E\b"), ("IPCA-15", r"\bIPCA-15\b"), ("IPCA", r"\bIPCA(?![-\w])"),
    ("IGP-M", r"\bIGP-?M\b"), ("IGP-DI", r"\bIGP-DI\b"), ("INPC", r"\bINPC\b"), ("INCC", r"\bINCC\b"),
    ("IPC-FIPE", r"\bIPC-FIPE\b"),
]
_CABECALHO_DOC = re.compile(r"^=== (D\d+) \| (.*) ===$", re.MULTILINE)


def _frases(texto: str) -> list[str]:
    texto = re.sub(r"--- Página \d+[^\n]*---", "\n", texto)
    return [f.strip() for f in re.split(r"(?<=[.;])\s+|\n\s*\n", texto) if f.strip()]


def _documentos_do_pedido(pedido: str) -> list[tuple[str, str, str, list[tuple[int, str]]]]:
    m = re.search(r"<contrato-([0-9a-f]+)>\n(.*)\n</contrato-\1>", pedido, re.DOTALL)
    corpo = m.group(2) if m else ""
    cabecalhos = list(_CABECALHO_DOC.finditer(corpo))
    documentos = []
    for i, c in enumerate(cabecalhos):
        fim = cabecalhos[i + 1].start() if i + 1 < len(cabecalhos) else len(corpo)
        bloco = corpo[c.end():fim]
        rotulo = c.group(1)
        partes = re.split(rf"\[{rotulo} p\.(\d+)\]\n?", bloco)
        paginas = [(int(partes[k]), partes[k + 1]) for k in range(1, len(partes) - 1, 2)]
        documentos.append((rotulo, c.group(2), bloco, paginas))
    return documentos


def _achar(documentos, padrao: str) -> tuple[str, int, str] | None:
    for rotulo, _cabecalho, _bloco, paginas in documentos:
        for numero, texto in paginas:
            for frase in _frases(texto):
                if re.search(padrao, frase, re.IGNORECASE):
                    return rotulo, numero, frase[:300]
    return None


def _evidencia_mock(achado: tuple[str, int, str]) -> dict:
    rotulo, pagina, trecho = achado
    return {"documento": rotulo, "pagina": pagina, "trecho": trecho}


_BLOCO_TRECHOS = re.compile(r"<trechos-([0-9a-f]+)>\n(.*)\n</trechos-\1>", re.DOTALL)
_ITEM_TRECHO = re.compile(r"^\[(D\d+) p\.(\d+)\]\n", re.MULTILINE)
_PERGUNTA_DE_CAMPO = (("índice de reajuste", "reajuste"), ("cláusula de confidencialidade", "confidencialidade"),
                      ("proteção de dados", "lgpd"), ("fim da vigência", "vigencia"))


def _recorte_mock(frase: str) -> str:
    if len(frase) <= 300:
        return frase
    corte = frase[:300]
    return corte[:corte.rfind(" ")] if " " in corte else corte


def _regra_segunda_mock(campo: str | None, frases: list[tuple[str, int, str]]) -> dict:
    def confirmado(valor: str, doc: str, pag: int, frase: str) -> dict:
        return {"decisao": "confirmado", "valor": valor, "motivo": None,
                "evidencia": {"documento": doc, "pagina": pag, "trecho": _recorte_mock(frase)},
                "valor_prazo_meses": None}

    incerto = {"decisao": "incerto", "valor": None, "motivo": None, "evidencia": None, "valor_prazo_meses": None}
    if campo == "reajuste":
        for nome, padrao in _INDICES_MOCK:
            for doc, pag, frase in frases:
                if re.search(padrao, frase, re.IGNORECASE):
                    return confirmado(nome, doc, pag, frase)
        for doc, pag, frase in frases:
            if re.search(r"n[aã]o\s+haver[aá]\s+reajuste", frase, re.IGNORECASE):
                return confirmado("sem_reajuste", doc, pag, frase)
        return incerto
    if campo == "confidencialidade":
        for doc, pag, frase in frases:
            sem_bancario = re.sub(r"sigilo\s+banc[aá]rio", "", frase, flags=re.IGNORECASE)
            if re.search(r"confidencial|sigilo", sem_bancario, re.IGNORECASE):
                return confirmado("sim", doc, pag, frase)
        for doc, pag, frase in frases:
            if re.search(r"sigilo\s+banc[aá]rio", frase, re.IGNORECASE):
                return {"decisao": "ausente", "valor": None, "motivo": "sigilo_bancario", "evidencia": None,
                        "valor_prazo_meses": None}
        return incerto
    if campo == "lgpd":
        for doc, pag, frase in frases:
            if re.search(r"13\.709|LGPD", frase, re.IGNORECASE):
                return confirmado("sim", doc, pag, frase)
        return incerto
    return incerto


def _responder_segunda_passada(pedido: str) -> str:
    m = _BLOCO_TRECHOS.search(pedido)
    corpo = m.group(2) if m else ""
    pergunta = pedido[m.end():] if m else pedido
    campo = next((c for trecho, c in _PERGUNTA_DE_CAMPO if trecho in pergunta), None)
    partes = re.split(r"^\[(D\d+) p\.(\d+)\]\n", corpo, flags=re.MULTILINE)
    frases = []
    for k in range(1, len(partes) - 2, 3):
        for frase in _frases(partes[k + 2]):
            frases.append((partes[k], int(partes[k + 1]), frase))
    return json.dumps(_regra_segunda_mock(campo, frases), ensure_ascii=False)


def _chamar_mock(sistema: str, mensagens: list[dict], settings: Settings) -> tuple[str, str]:
    if settings.ai_mock_atraso:
        time.sleep(settings.ai_mock_atraso)
    pedido = mensagens[0]["content"]
    if "[SEGUNDA PASSADA]" in sistema:
        return _responder_segunda_passada(pedido), "mock:regras-simples"
    documentos = _documentos_do_pedido(pedido)
    erp = {}
    m_erp = re.search(r"Dados do ERP[^:]*: (\{.*?\})\n", pedido)
    if m_erp:
        erp = json.loads(m_erp.group(1))

    reajuste = []
    for nome, padrao in _INDICES_MOCK:
        achado = _achar(documentos, padrao)
        if achado:
            _rotulo, _pagina, frase = achado
            periodicidade = "anual" if re.search(r"anual|12 meses", frase, re.I) else "outro"
            reajuste.append({"indice": nome, "papel": "principal", "periodicidade": periodicidade,
                             **_evidencia_mock(achado)})
            break

    conf = _achar(documentos, r"confidencialidade|sigilo")
    lgpd = _achar(documentos, r"LGPD|13\.709|dados pessoais")

    vigencia = []
    data = _achar(documentos, r"at[ée]\s+\d{2}/\d{2}/\d{4}")
    if data:
        m_data = re.search(r"at[ée]\s+(\d{2})/(\d{2})/(\d{4})", data[2])
        if m_data:
            vigencia.append({"tipo": "data_fim", "data_fim": f"{m_data[3]}-{m_data[2]}-{m_data[1]}",
                             "prazo_meses": None, "inicio_referencia": None, **_evidencia_mock(data)})
    else:
        prazo = _achar(documentos, r"prazo de \d+ meses")
        m_prazo = re.search(r"prazo de (\d+) meses", prazo[2], re.I) if prazo else None
        if m_prazo and 1 <= int(m_prazo[1]) <= 600:
            vigencia.append({"tipo": "prazo_meses", "data_fim": None, "prazo_meses": int(m_prazo[1]),
                             "inicio_referencia": None, **_evidencia_mock(prazo)})

    indice = reajuste[0]["indice"] if reajuste else "nao_encontrado"
    trecho_reajuste = reajuste[0]["trecho"] if reajuste else None
    escaneado = any("NÃO LIDO" in bloco for _r, _c, bloco, _p in documentos)
    tamanho = sum(len(bloco) for _r, _c, bloco, _p in documentos)
    confianca = "baixa" if escaneado or tamanho < 300 else ("media" if tamanho < 1500 else "alta")

    resposta = {
        "documentos": [
            {"id": rotulo, "tipo": "contrato" if ("PRINCIPAL" in cabecalho or "categoria no Oracle: contrato" in cabecalho)
             else "outro", "data_documento": None, "numero_aditivo": None}
            for rotulo, cabecalho, _bloco, _p in documentos
        ],
        "reajuste": {"achados": reajuste, "sem_reajuste": None},
        "confidencialidade": {"achados": [_evidencia_mock(conf)] if conf else []},
        "lgpd": {"achados": [_evidencia_mock(lgpd)] if lgpd else []},
        "vigencia": {"achados": vigencia},
        "resumo": (
            f"[SIMULADO – sem IA real] Contrato {erp.get('numero') or ''} com {erp.get('fornecedor') or 'fornecedor'}: "
            f"{erp.get('descricao_erp') or 'objeto não informado'}. Respostas geradas por regras simples de busca no texto."
        ),
        "confianca": confianca,
        "observacoes": None,
    }
    primeira_tentativa = len(mensagens) == 1
    if settings.ai_mock_falhas and primeira_tentativa and indice == "IGP-M":
        resposta["reajuste"]["achados"][0]["documento"] = "D99"
        return "Segue a análise:\n" + json.dumps(resposta, ensure_ascii=False), "mock:regras-simples"
    return json.dumps(resposta, ensure_ascii=False), "mock:regras-simples"


_MOTORES = {"cli": "_chamar_cli", "api": "_chamar_api", "mock": "_chamar_mock"}


def _chamar_modelo(sistema: str, mensagens: list[dict], settings: Settings) -> tuple[str, str]:
    return globals()[_MOTORES[settings.ai_mode]](sistema, mensagens, settings)


MOTIVO_SEM_TEXTO = "IA não chamada: sem texto legível (anexos escaneados, ilegíveis, imagens ou tipo não suportado)"
MOTIVO_SEM_ANEXO = "IA não chamada: contrato sem anexo"
MOTIVO_SEM_DOWNLOAD = "IA não chamada: nenhum anexo baixado (pendente ou erro no download)"


def resultado_sem_ia(motivo: str, avisos: list[str] | None = None) -> dict:
    return {"ia_chamada": False, "motivo_sem_analise": motivo, "precisa_revisao": True,
            "pendencia_documentacao": True, "motivos_revisao": [motivo],
            "avisos": avisos or [], "corte": None, "evidencias": None}


def _validar_com_contexto(texto: str, mapa: dict[str, DocumentoPrompt]) -> RespostaV2:
    resp = validar_resposta_v2(texto)
    validar_contexto(
        resp,
        {rotulo: doc.paginas for rotulo, doc in mapa.items()},
        duplicados={rotulo: doc.duplicado_de for rotulo, doc in mapa.items() if doc.duplicado_de},
    )
    return resp


def analisar_contrato(contrato: dict, anexos: list[dict]) -> dict:
    settings = get_settings()
    numero = contrato.get("agreement_number") or contrato.get("agreement_header_id")
    if not anexos:
        raise ErroAnalise("Contrato sem anexos baixados para analisar.")

    avisos: list[str] = []
    nao_lidos = [a for a in anexos if a.get("texto_status") in STATUS_NAO_LIDOS]
    if nao_lidos:
        nomes = ", ".join(f"{a.get('file_name')} ({a.get('texto_status')})" for a in nao_lidos)
        avisos.append(f"{plural(len(nao_lidos), 'anexo não lido', 'anexos não lidos')}: {nomes}")
    parciais = [a for a in anexos if a.get("texto_status") == STATUS_PARCIAL]
    if parciais:
        nomes = ", ".join(str(a.get("file_name")) for a in parciais)
        lidos = "lido" if len(parciais) == 1 else "lidos"
        avisos.append(f"{plural(len(parciais), 'anexo', 'anexos')} {lidos} parcialmente: {nomes}")
    com_texto = [a for a in anexos if (a.get("texto") or "").strip() and a.get("texto_status") in STATUS_COM_TEXTO]
    if not com_texto:
        avisos.append("Nenhum anexo com texto legível: a IA não foi chamada.")
        return resultado_sem_ia(MOTIVO_SEM_TEXTO, avisos)

    mensagem, corte, mapa = montar_mensagem(contrato, anexos, settings.ai_max_caracteres)
    if corte.houve_corte:
        descricao = corte.descricao()
        avisos.append(f"Corte: {descricao}")
        log.warning("Contrato %s: %s", numero, descricao)

    mensagens = [{"role": "user", "content": mensagem}]
    texto, modelo = _chamar_modelo(INSTRUCOES, mensagens, settings)
    try:
        resp = _validar_com_contexto(texto, mapa)
    except ValueError as e:
        avisos.append(f"1ª resposta inválida ({e}); pedida correção.")
        log.info("Contrato %s: resposta inválida da IA, pedindo correção", numero)
        mensagens += [
            {"role": "assistant", "content": (texto or "(vazia)")[:_MAX_RESPOSTA_REENVIADA]},
            {"role": "user", "content": mensagem_correcao(str(e))},
        ]
        texto, modelo = _chamar_modelo(INSTRUCOES, mensagens, settings)
        try:
            resp = _validar_com_contexto(texto, mapa)
        except ValueError as e2:
            raise ErroAnalise(f"Resposta da IA inválida mesmo após o pedido de correção: {e2}")

    dados, avisos_trechos = pos_processar(resp, contrato, anexos, mapa, settings,
                                          chamar=lambda sistema, mensagens: _chamar_modelo(sistema, mensagens, settings))
    avisos.extend(avisos_trechos)
    return {
        **dados,
        "ia_chamada": True,
        "modelo_usado": modelo,
        "raw_json": texto,
        "prompt_versao": PROMPT_VERSAO,
        "avisos": avisos,
        "corte": corte.__dict__ if corte.houve_corte else None,
    }
