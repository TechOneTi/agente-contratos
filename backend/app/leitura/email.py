from __future__ import annotations

import dataclasses
import email
import email.message
import mimetypes
import re
import tempfile
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from email import policy
from pathlib import Path
from typing import Any

from app.leitura.html_texto import html_para_texto
from app.leitura.imagem import BYTES_CABECALHO, TIPOS_IMAGEM, dimensoes_imagem
from app.leitura.modelo import DocumentoLido, PaginaLida
from app.leitura.pdf import ConfigLeituraPdf, _se_memoria_levanta
from app.leitura.tipo import detectar_tipo
from app.leitura.zip_seguro import orcamento_restante

MAX_ANEXOS_POR_EMAIL = 100
MAX_BYTES_ANEXOS = 200 * 1024 * 1024
MAX_NIVEIS_MULTIPART = 50
LADO_MINIMO_IMAGEM_PX = 200

LeitorAnexo = Callable[[Path, str, ConfigLeituraPdf], DocumentoLido]

OLE2 = bytes.fromhex("D0CF11E0A1B11AE1")
TAMANHO_NOME_MAXIMO = 120
MB = 1024 * 1024
CABECALHOS = (("De", "From"), ("Para", "To"), ("Cc", "Cc"), ("Data", "Date"), ("Assunto", "Subject"))
ROTULOS_OBRIGATORIOS = ("De", "Para", "Data", "Assunto")
_SEPARADOR_CAMINHO = re.compile(r"[\\/]")
_EXTENSAO_SEGURA = re.compile(r"\.[A-Za-z0-9]{1,8}")
STREAM_PARA = "__substg1.0_0E04"
STREAM_CC = "__substg1.0_0E03"


def nome_seguro(nome: str | None, ordem: int, content_type: str | None = None, mensagem: bool = False) -> str:
    base = ""
    if nome:
        base = _SEPARADOR_CAMINHO.split(nome)[-1]
        base = "".join(c for c in base if unicodedata.category(c) != "Cc")
        base = base.strip()[:TAMANHO_NOME_MAXIMO].strip()
    if base:
        return base
    if mensagem:
        return f"mensagem_{ordem}.eml"
    extensao = (mimetypes.guess_extension(content_type) or "") if content_type else ""
    return f"anexo_{ordem}{extensao}"


def _extensao(nome: str) -> str:
    sufixo = Path(nome).suffix
    return sufixo if _EXTENSAO_SEGURA.fullmatch(sufixo) else ""


def _limpo(valor: Any) -> str:
    if valor is None:
        return ""
    return " ".join(str(valor).split())


def _texto_da_parte(parte: email.message.Message) -> str:
    try:
        conteudo = parte.get_content()
    except (LookupError, UnicodeError, ValueError):
        dados = parte.get_payload(decode=True) or b""
        try:
            return dados.decode(parte.get_content_charset() or "utf-8", errors="replace")
        except LookupError:
            return dados.decode("cp1252", errors="replace")
    return conteudo if isinstance(conteudo, str) else ""


def _decodificar_html(dados: bytes) -> str:
    try:
        return dados.decode("utf-8")
    except UnicodeDecodeError:
        return dados.decode("cp1252", errors="replace")


def _texto_da_pagina(cabecalhos: list[tuple[str, str]], nomes: list[str], corpo: str) -> str:
    linhas = [f"{rotulo}: {valor}" for rotulo, valor in cabecalhos if valor]
    if nomes:
        linhas.append("Anexos: " + "; ".join(nomes))
    bloco = "\n".join(linhas)
    return "\n\n".join(parte for parte in (bloco, corpo) if parte)


@dataclass
class _Item:
    nome: str | None
    content_type: str | None
    dados: bytes | None = None
    mensagem: _MensagemEml | _MensagemMsg | None = None
    excedente: str | None = None
    erro: str | None = None


class _MensagemEml:
    tipo_real = "eml"

    def __init__(self, mensagem: email.message.Message) -> None:
        self._msg = mensagem
        self._parte_corpo: email.message.Message | None = None
        self._corpo: str | None = None
        self._cabecalhos: list[tuple[str, str]] | None = None

    def defeitos(self) -> int:
        return len(self._msg.defects)

    def tem_cabecalho(self) -> bool:
        return len(self._msg.keys()) > 0

    def cabecalhos(self) -> list[tuple[str, str]]:
        if self._cabecalhos is None:
            self._cabecalhos = [(rotulo, _limpo(self._msg.get(cabecalho))) for rotulo, cabecalho in CABECALHOS]
        return self._cabecalhos

    def corpo(self) -> str:
        if self._corpo is None:
            self._parte_corpo = self._msg.get_body(preferencelist=("plain", "html"))
            texto = ""
            if self._parte_corpo is not None:
                texto = _texto_da_parte(self._parte_corpo)
                if self._parte_corpo.get_content_type() == "text/html":
                    texto = html_para_texto(texto)
            self._corpo = texto.strip()
        return self._corpo

    def itens(self) -> list[_Item]:
        self.corpo()
        saida: list[_Item] = []
        self._percorrer(self._msg, 0, saida)
        return saida

    def _percorrer(self, parte: email.message.Message, nivel: int, saida: list[_Item]) -> None:
        tipo = parte.get_content_type()
        if tipo == "message/rfc822":
            saida.append(self._item_rfc822(parte))
            return
        if parte.is_multipart():
            for filho in parte.get_payload():
                if nivel + 1 > MAX_NIVEIS_MULTIPART:
                    saida.append(_Item(None, None, excedente=f"estrutura_profunda ({MAX_NIVEIS_MULTIPART})"))
                else:
                    self._percorrer(filho, nivel + 1, saida)
            return
        if parte is self._parte_corpo:
            return
        nome = parte.get_filename()
        if tipo in ("text/plain", "text/html") and not nome and parte.get_content_disposition() != "attachment":
            return
        saida.append(_Item(nome=nome, content_type=tipo, dados=parte.get_payload(decode=True)))

    @staticmethod
    def _item_rfc822(parte: email.message.Message) -> _Item:
        payload = parte.get_payload()
        sub = payload[0] if isinstance(payload, list) and payload else None
        if isinstance(sub, email.message.Message):
            return _Item(parte.get_filename(), "message/rfc822", mensagem=_MensagemEml(sub))
        return _Item(parte.get_filename(), "message/rfc822")

    def fechar(self) -> None:
        pass


class _MensagemMsg:
    tipo_real = "msg"

    def __init__(self, arquivo_msg: Any) -> None:
        self._m = arquivo_msg
        self._cabecalhos: list[tuple[str, str]] | None = None
        self._corpo: str | None = None

    def defeitos(self) -> int:
        return 0

    def tem_cabecalho(self) -> bool:
        return True

    def cabecalhos(self) -> list[tuple[str, str]]:
        if self._cabecalhos is None:
            m = self._m
            self._cabecalhos = [
                ("De", _limpo(m.sender)),
                ("Para", _limpo(m.to or m.getStringStream(STREAM_PARA))),
                ("Cc", _limpo(m.cc or m.getStringStream(STREAM_CC))),
                ("Data", _limpo(m.date)),
                ("Assunto", _limpo(m.subject)),
            ]
        return self._cabecalhos

    def corpo(self) -> str:
        if self._corpo is None:
            texto = self._m.body
            if texto:
                self._corpo = texto.strip()
            else:
                html = self._m.htmlBody
                if html:
                    bruto = html if isinstance(html, str) else _decodificar_html(html)
                    self._corpo = html_para_texto(bruto)
                else:
                    self._corpo = ""
        return self._corpo

    def _pastas_de_anexo(self) -> list[str]:
        pastas: list[str] = []
        for entrada in self._m.listDir(False, True, False):
            if entrada[0].startswith("__attach") and entrada[0] not in pastas:
                pastas.append(entrada[0])
        return pastas

    def itens(self) -> list[_Item]:
        from extract_msg.msg_classes import MessageBase

        saida: list[_Item] = []
        for pasta in self._pastas_de_anexo():
            try:
                anexo = self._m.initAttachmentFunc(self._m, pasta)
                nome = anexo.longFilename or anexo.shortFilename
                dados = anexo.data
                if isinstance(dados, MessageBase):
                    saida.append(_Item(nome, None, mensagem=_MensagemMsg(dados)))
                elif type(anexo).__name__ == "EmbeddedMsgAttachment":
                    saida.append(_Item(nome, None, dados=None))
                else:
                    saida.append(_Item(nome, getattr(anexo, "mimetype", None), dados=dados))
            except MemoryError:
                raise
            except Exception as erro:
                _se_memoria_levanta(erro)
                saida.append(_Item(None, None, erro=f"erro_interno ({type(erro).__name__})"))
        return saida

    def fechar(self) -> None:
        self._m.close()


def _abrir_msg(caminho: Path) -> Any:
    import extract_msg

    return extract_msg.openMsg(str(caminho), delayAttachments=True)


def _abrir_arquivo_de_mensagem(arquivo: Path, tipo: str) -> _MensagemEml | _MensagemMsg:
    if tipo == "msg":
        return _MensagemMsg(_abrir_msg(arquivo))
    return _MensagemEml(email.message_from_bytes(arquivo.read_bytes(), policy=policy.default))


class _ErroEmail(Exception):
    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


@dataclass
class _Estado:
    config: ConfigLeituraPdf
    relogio: Callable[[], float]
    leitor_anexo: LeitorAnexo
    inicio: float
    pasta: Path
    anexos: list[dict[str, Any]] = field(default_factory=list)
    ignorados: list[dict[str, str]] = field(default_factory=list)
    excedentes: list[dict[str, str]] = field(default_factory=list)
    contador: int = 0
    bytes_gravados: int = 0
    zip_restante: int = 0
    zip_lidos: int = 0
    ocr_usadas: int = 0
    mensagens: int = 0
    defeitos: int = 0


def _registro(nome: str, tipo_real: str, status: str, motivo: str | None, paginas: int, profundidade: int) -> dict:
    return {
        "nome": nome,
        "tipo_real": tipo_real,
        "status": status,
        "motivo": motivo,
        "paginas": paginas,
        "profundidade": profundidade,
    }


def _nao_lido(tipo_real: str, motivo: str) -> DocumentoLido:
    return DocumentoLido(tipo_real=tipo_real, status="nao_lido", motivo=motivo)


def _excede_profundidade(profundidade: int, caminho: str, estado: _Estado) -> bool:
    limite = estado.config.email_max_profundidade
    if profundidade <= limite:
        return False
    estado.excedentes.append({"nome": caminho, "motivo": f"profundidade_maxima ({limite})"})
    return True


def _com_caminho(pagina: PaginaLida, caminho: str) -> PaginaLida:
    subdocumento = caminho if not pagina.subdocumento else f"{caminho} > {pagina.subdocumento}"
    return pagina.model_copy(update={"subdocumento": subdocumento})


def _motivo_imagem_pequena(arquivo: Path, tipo: str, tamanho: int, minimo_bytes: int) -> str | None:
    with open(arquivo, "rb") as arq:
        cabecalho = arq.read(BYTES_CABECALHO)
    dimensoes = dimensoes_imagem(cabecalho, tipo)
    pequena_em_bytes = tamanho < minimo_bytes
    pequena_em_px = dimensoes is not None and min(dimensoes) < LADO_MINIMO_IMAGEM_PX
    if not (pequena_em_bytes or pequena_em_px):
        return None
    trecho = f", {dimensoes[0]}x{dimensoes[1]} px" if dimensoes is not None else ""
    return f"imagem_pequena ({tamanho} bytes{trecho})"


def ler_anexo_padrao(caminho: Path, nome: str, config: ConfigLeituraPdf) -> DocumentoLido:
    from app.leitura.local import ler_local

    return ler_local(caminho, config, nome=nome)


def _ler_mensagem(
    adaptador: _MensagemEml | _MensagemMsg, profundidade: int, caminho: str | None, estado: _Estado
) -> list[PaginaLida]:
    estado.mensagens += 1
    estado.defeitos += adaptador.defeitos()
    try:
        itens = adaptador.itens()
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        motivo = f"anexos_ilegiveis ({type(erro).__name__})"
        estado.anexos.append(_registro("(anexos)", "desconhecido", "nao_lido", motivo, 0, profundidade + 1))
        itens = []
    nomes: list[str] = []
    paginas: list[PaginaLida] = []
    for item in itens:
        nome, filhas = _tratar_item(item, profundidade + 1, caminho, estado)
        if nome is not None:
            nomes.append(nome)
        paginas.extend(filhas)
    texto = _texto_da_pagina(adaptador.cabecalhos(), nomes, adaptador.corpo())
    return [PaginaLida(numero=1, origem="email", texto=texto, subdocumento=caminho), *paginas]


def _tratar_item(item: _Item, profundidade: int, prefixo: str | None, estado: _Estado) -> tuple[str | None, list]:
    if item.excedente is not None:
        estado.excedentes.append({"nome": prefixo or "(mensagem principal)", "motivo": item.excedente})
        return None, []
    estado.contador += 1
    ordem = estado.contador
    e_mensagem = item.mensagem is not None
    nome = nome_seguro(
        item.nome, ordem, item.content_type, mensagem=e_mensagem or item.content_type == "message/rfc822"
    )
    caminho = nome if prefixo is None else f"{prefixo} > {nome}"
    if item.erro is not None:
        estado.anexos.append(_registro(caminho, "desconhecido", "nao_lido", item.erro, 0, profundidade))
        return nome, []
    if ordem > MAX_ANEXOS_POR_EMAIL:
        if item.mensagem is not None:
            item.mensagem.fechar()
        estado.excedentes.append({"nome": caminho, "motivo": f"limite_de_anexos ({MAX_ANEXOS_POR_EMAIL})"})
        return nome, []
    if item.mensagem is not None:
        return nome, _tratar_mensagem_anexada(item.mensagem, profundidade, caminho, estado)
    return nome, _tratar_bytes(item, ordem, nome, profundidade, caminho, estado)


def _tratar_mensagem_anexada(
    adaptador: _MensagemEml | _MensagemMsg, profundidade: int, caminho: str, estado: _Estado
) -> list[PaginaLida]:
    try:
        if _excede_profundidade(profundidade, caminho, estado):
            return []
        registro = _registro(caminho, adaptador.tipo_real, "ok", None, 0, profundidade)
        estado.anexos.append(registro)
        try:
            paginas = _ler_mensagem(adaptador, profundidade, caminho, estado)
        except MemoryError:
            raise
        except Exception as erro:
            _se_memoria_levanta(erro)
            registro.update(status="nao_lido", motivo=f"erro_interno ({type(erro).__name__})")
            return []
        registro["paginas"] = len(paginas)
        return paginas
    finally:
        adaptador.fechar()


def _tratar_arquivo_de_mensagem(
    arquivo: Path, tipo: str, profundidade: int, caminho: str, estado: _Estado
) -> list[PaginaLida]:
    try:
        adaptador = _abrir_arquivo_de_mensagem(arquivo, tipo)
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        estado.anexos.append(
            _registro(caminho, tipo, "nao_lido", f"email_malformado ({type(erro).__name__})", 0, profundidade)
        )
        return []
    return _tratar_mensagem_anexada(adaptador, profundidade, caminho, estado)


def _tratar_bytes(
    item: _Item, ordem: int, nome: str, profundidade: int, caminho: str, estado: _Estado
) -> list[PaginaLida]:
    dados = item.dados
    if not dados:
        estado.anexos.append(_registro(caminho, "vazio", "nao_lido", "anexo_vazio", 0, profundidade))
        return []
    if estado.bytes_gravados + len(dados) > MAX_BYTES_ANEXOS:
        estado.excedentes.append({"nome": caminho, "motivo": f"limite_de_bytes ({MAX_BYTES_ANEXOS // MB} MB)"})
        return []
    arquivo = estado.pasta / f"anexo_{ordem:03d}{_extensao(nome)}"
    try:
        arquivo.write_bytes(dados)
        estado.bytes_gravados += len(dados)
        tipo = detectar_tipo(arquivo, item.nome, item.content_type)
        motivo_ignorado = None
        if tipo in TIPOS_IMAGEM:
            motivo_ignorado = _motivo_imagem_pequena(arquivo, tipo, len(dados), estado.config.imagem_min_bytes)
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        estado.anexos.append(
            _registro(caminho, "desconhecido", "nao_lido", f"erro_interno ({type(erro).__name__})", 0, profundidade)
        )
        return []
    if tipo in ("eml", "msg"):
        if _excede_profundidade(profundidade, caminho, estado):
            return []
        return _tratar_arquivo_de_mensagem(arquivo, tipo, profundidade, caminho, estado)
    if motivo_ignorado is not None:
        estado.ignorados.append({"nome": caminho, "motivo": motivo_ignorado})
        return []
    return _ler_com_leitor(arquivo, item.nome or "", tipo, profundidade, caminho, estado)


def _ler_com_leitor(
    arquivo: Path, nome_original: str, tipo: str, profundidade: int, caminho: str, estado: _Estado
) -> list[PaginaLida]:
    restante = estado.config.prazo_segundos - (estado.relogio() - estado.inicio)
    config_anexo = dataclasses.replace(
        estado.config,
        prazo_segundos=max(0.0, restante),
        max_paginas_ocr=max(0, estado.config.max_paginas_ocr - estado.ocr_usadas),
        zip_bytes_restantes=max(0, estado.zip_restante),
    )
    try:
        doc = estado.leitor_anexo(arquivo, nome_original, config_anexo)
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        motivo = f"erro_interno ({type(erro).__name__})"
        estado.anexos.append(_registro(caminho, tipo, "nao_lido", motivo, 0, profundidade))
        return []
    estado.ocr_usadas += int(doc.metadados.get("paginas_ocr", 0))
    gasto = int(doc.metadados.get("bytes_descompactados", 0))
    estado.zip_restante -= gasto
    estado.zip_lidos += gasto
    paginas = [_com_caminho(pagina, caminho) for pagina in doc.paginas]
    estado.anexos.append(_registro(caminho, doc.tipo_real, doc.status, doc.motivo, len(paginas), profundidade))
    return paginas


CODIGO_ANEXO_PARCIAL = "leitura_parcial"


def _codigo_do_anexo(registro: dict[str, Any]) -> str:
    if registro["status"] == "parcial":
        return CODIGO_ANEXO_PARCIAL
    return (registro["motivo"] or "").split(" (", 1)[0]


def _resumo_codigos(codigos: list[str]) -> str:
    contagem: dict[str, int] = {}
    for codigo in codigos:
        contagem[codigo] = contagem.get(codigo, 0) + 1
    return ", ".join(f"{codigo}: {quantidade}" for codigo, quantidade in contagem.items())


def _abrir_principal(caminho: Path, tipo_real: str) -> _MensagemEml | _MensagemMsg:
    try:
        return _abrir_arquivo_de_mensagem(caminho, tipo_real)
    except MemoryError:
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        raise _ErroEmail(f"email_malformado ({type(erro).__name__})") from None


def _ler_principal(adaptador: _MensagemEml | _MensagemMsg, estado: _Estado) -> list[PaginaLida]:
    try:
        if not adaptador.tem_cabecalho():
            raise _ErroEmail("email_malformado (sem cabeçalho)")
        cabecalhos = dict(adaptador.cabecalhos())
        if not any(cabecalhos[rotulo] for rotulo in ROTULOS_OBRIGATORIOS) and not adaptador.corpo():
            raise _ErroEmail("email_malformado (sem cabeçalho)")
        return _ler_mensagem(adaptador, 0, None, estado)
    except (MemoryError, _ErroEmail):
        raise
    except Exception as erro:
        _se_memoria_levanta(erro)
        raise _ErroEmail(f"email_malformado ({type(erro).__name__})") from None


def _montar(tipo_real: str, paginas: list[PaginaLida], estado: _Estado) -> DocumentoLido:
    numeradas = [pagina.model_copy(update={"numero": n}) for n, pagina in enumerate(paginas, start=1)]
    partes: list[str] = []
    nao_lidos = [registro for registro in estado.anexos if registro["status"] != "ok"]
    if nao_lidos:
        codigos = _resumo_codigos([_codigo_do_anexo(registro) for registro in nao_lidos])
        partes.append(f"{len(nao_lidos)} de {len(estado.anexos)} anexos não lidos por completo ({codigos})")
    if estado.excedentes:
        codigos = _resumo_codigos([item["motivo"].split(" (", 1)[0] for item in estado.excedentes])
        partes.append(f"{len(estado.excedentes)} itens não lidos por limite ({codigos})")
    metadados = {
        "mensagens": estado.mensagens,
        "anexos": estado.anexos,
        "ignorados": estado.ignorados,
        "excedentes": estado.excedentes,
        "defeitos": estado.defeitos,
        "bytes_descompactados": estado.zip_lidos,
    }
    if partes:
        return DocumentoLido(
            tipo_real=tipo_real, status="parcial", paginas=numeradas, motivo="; ".join(partes), metadados=metadados
        )
    return DocumentoLido(tipo_real=tipo_real, status="ok", paginas=numeradas, metadados=metadados)


def ler_email(
    caminho: str | Path,
    config: ConfigLeituraPdf,
    relogio: Callable[[], float] = time.monotonic,
    leitor_anexo: LeitorAnexo | None = None,
) -> DocumentoLido:
    caminho = Path(caminho)
    inicio = relogio()
    try:
        with open(caminho, "rb") as arq:
            cabecalho = arq.read(len(OLE2))
    except OSError as erro:
        return _nao_lido("eml", f"erro_ao_abrir ({type(erro).__name__})")
    tipo_real = "msg" if cabecalho == OLE2 else "eml"
    with tempfile.TemporaryDirectory(prefix="email_") as pasta:
        estado = _Estado(
            config=config,
            relogio=relogio,
            leitor_anexo=leitor_anexo or ler_anexo_padrao,
            inicio=inicio,
            pasta=Path(pasta),
            zip_restante=orcamento_restante(config.zip_max_mb, config.zip_bytes_restantes),
        )
        try:
            adaptador = _abrir_principal(caminho, tipo_real)
            try:
                paginas = _ler_principal(adaptador, estado)
            finally:
                adaptador.fechar()
        except _ErroEmail as erro:
            return _nao_lido(tipo_real, erro.motivo)
        return _montar(tipo_real, paginas, estado)
