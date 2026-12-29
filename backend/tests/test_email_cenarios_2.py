from __future__ import annotations

import random
from email.message import EmailMessage
from pathlib import Path

import extract_msg
from extract_msg.attachments import initStandardAttachment
from extract_msg.msg_classes.message_base import MessageBase
from olefile.olefile import OleFileError

from app.leitura import email as modulo_email
from app.leitura.email import ler_email
from app.leitura.pdf import ConfigLeituraPdf
from tests import msg_sinteticos as msg
from tests import pdfs_sinteticos as sint

DATA = "Tue, 01 Dec 2026 10:00:00 +0000"


def _gravar(tmp_path: Path, nome: str, dados: bytes) -> Path:
    arq = tmp_path / nome
    arq.write_bytes(dados)
    return arq


def _msg_com_muitos_anexos() -> bytes:
    anexos = [{"nome": f"n{i:02d}.txt", "dados": f"Texto fictício {i}".encode("utf-8")} for i in range(6)]
    anexos.append({"nome": "proposta.pdf", "dados": sint.pdf_texto()})
    anexos.append(
        {
            "nome": "encaminhada.msg",
            "mensagem": {
                "assunto": "Embutida fictícia",
                "corpo": "Corpo embutido fictício",
                "de": "remetente@exemplo.com",
                "para": "destino@exemplo.com",
                "anexos": [
                    {"nome": "interno.pdf", "dados": sint.pdf_texto()},
                    {"nome": "interno.txt", "dados": "Interno fictício".encode("utf-8")},
                ],
            },
        }
    )
    anexos.extend({"nome": f"m{i:02d}.txt", "dados": f"Mais {i}".encode("utf-8")} for i in range(6))
    anexos.append({"nome": "final.pdf", "dados": sint.pdf_texto()})
    return msg.gerar_msg(
        assunto="Assunto fictício",
        corpo="Corpo fictício com vários anexos",
        de="remetente@exemplo.com",
        para="destino@exemplo.com",
        anexos=anexos,
    )


def _chave_eager(anexo) -> tuple:
    dados = anexo.data
    nome = anexo.longFilename or anexo.shortFilename
    if isinstance(dados, MessageBase):
        return (anexo.dir, nome, "mensagem", dados.subject)
    return (anexo.dir, nome, "bytes", dados)


def _chave_item(item, pasta: str) -> tuple:
    if item.mensagem is not None:
        return (pasta, item.nome, "mensagem", item.mensagem._m.subject)
    return (pasta, item.nome, "bytes", item.dados)


def _resumo(doc) -> tuple:
    paginas = [(p.numero, p.origem, p.texto, p.subdocumento) for p in doc.paginas]
    return (doc.tipo_real, doc.status, doc.motivo, paginas, doc.metadados)


def test_listagem_replicada_le_os_mesmos_anexos(tmp_path):
    arq = _gravar(tmp_path, "m.msg", _msg_com_muitos_anexos())
    eager = extract_msg.openMsg(str(arq))
    try:
        esperado = [_chave_eager(anexo) for anexo in eager.attachments]
        corpo_eager = (eager.body, eager.htmlBody, eager.sender, eager.to, eager.cc, eager.date, eager.subject)
    finally:
        eager.close()
    assert len(esperado) == 15

    lazy = extract_msg.openMsg(str(arq), delayAttachments=True)
    try:
        adaptador = modulo_email._MensagemMsg(lazy)
        pastas = adaptador._pastas_de_anexo()
        assert pastas == [chave[0] for chave in esperado]
        obtido = [_chave_item(item, pasta) for item, pasta in zip(adaptador.itens(), pastas)]
        assert len(adaptador.itens()) == len(esperado)
        assert obtido == esperado
        corpo_lazy = (lazy.body, lazy.htmlBody, lazy.sender, lazy.to, lazy.cc, lazy.date, lazy.subject)
        assert corpo_lazy == corpo_eager
        assert adaptador.cabecalhos()[0] == ("De", "remetente@exemplo.com")
    finally:
        lazy.close()


def test_ler_email_igual_com_listagem_eager(tmp_path, monkeypatch):
    arq = _gravar(tmp_path, "m.msg", _msg_com_muitos_anexos())
    novo = ler_email(arq, ConfigLeituraPdf())
    assert len(novo.metadados["anexos"]) == 17

    def abre_eager(caminho):
        return extract_msg.openMsg(str(caminho))

    def pastas_eager(self):
        return [anexo.dir for anexo in self._m.attachments]

    monkeypatch.setattr(modulo_email, "_abrir_msg", abre_eager)
    monkeypatch.setattr(modulo_email._MensagemMsg, "_pastas_de_anexo", pastas_eager)
    antigo = ler_email(arq, ConfigLeituraPdf())
    assert _resumo(novo) == _resumo(antigo)


def test_delay_nao_muda_msg_sem_anexo(tmp_path, monkeypatch):
    arq = _gravar(tmp_path, "m.msg", msg.gerar_msg(assunto="Só assunto", corpo="Só corpo fictício"))
    novo = ler_email(arq, ConfigLeituraPdf())
    monkeypatch.setattr(modulo_email, "_abrir_msg", lambda caminho: extract_msg.openMsg(str(caminho)))
    antigo = ler_email(arq, ConfigLeituraPdf())
    assert _resumo(novo) == _resumo(antigo)
    assert novo.status == "ok"
    assert novo.metadados["anexos"] == []


def test_msg_falha_no_meio_da_lista_so_perde_o_do_meio(tmp_path, monkeypatch):
    dados = msg.gerar_msg(
        corpo="Corpo principal fictício",
        anexos=[
            {"nome": "a.pdf", "dados": sint.pdf_texto()},
            {"nome": "b.pdf", "dados": sint.pdf_texto()},
            {"nome": "c.pdf", "dados": sint.pdf_texto()},
        ],
    )
    arq = _gravar(tmp_path, "m.msg", dados)
    contador = []

    def inicia_com_defeito_no_segundo(m, pasta):
        contador.append(pasta)
        if len(contador) == 2:
            raise OleFileError("anexo fictício corrompido")
        return initStandardAttachment(m, pasta)

    def abre(caminho):
        return extract_msg.openMsg(str(caminho), delayAttachments=True, initAttachment=inicia_com_defeito_no_segundo)

    monkeypatch.setattr(modulo_email, "_abrir_msg", abre)
    doc = ler_email(arq, ConfigLeituraPdf())
    assert doc.status == "parcial", (doc.status, doc.motivo)
    assert [p.subdocumento for p in doc.paginas] == [None, "a.pdf", "c.pdf"]
    assert [p.numero for p in doc.paginas] == [1, 2, 3]
    ruins = [(r["status"], r["motivo"]) for r in doc.metadados["anexos"] if r["status"] != "ok"]
    assert ruins == [("nao_lido", "erro_interno (OleFileError)")]
    assert "Corpo principal fictício" in doc.paginas[0].texto


def _eml_com_anexos() -> bytes:
    email = EmailMessage()
    email["From"] = "remetente@exemplo.com"
    email["To"] = "destino@exemplo.com"
    email["Date"] = DATA
    email["Subject"] = "Assunto fictício"
    email.set_content("Corpo fictício com anexos.")
    email.add_attachment(sint.pdf_texto(), maintype="application", subtype="pdf", filename="p.pdf")
    email.add_attachment("Texto fictício".encode("utf-8"), maintype="text", subtype="plain", filename="t.txt")
    interna = EmailMessage()
    interna["Subject"] = "Interna fictícia"
    interna["From"] = "a@exemplo.com"
    interna.set_content("Interna corpo fictício")
    email.add_attachment(interna, filename="interna.eml")
    return bytes(email)


def test_fuzz_eml_nunca_levanta(tmp_path):
    base = _eml_com_anexos()
    rng = random.Random(20261204)
    estados = set()
    for i in range(150):
        dados = bytearray(base)
        for _ in range(rng.randint(1, 25)):
            dados[rng.randrange(len(dados))] = rng.randrange(256)
        doc = ler_email(_gravar(tmp_path, f"f{i}.eml", bytes(dados)), ConfigLeituraPdf())
        estados.add(doc.status)
        assert doc.status in {"ok", "parcial", "nao_lido"}
    for corte in range(0, len(base), max(1, len(base) // 40)):
        doc = ler_email(_gravar(tmp_path, "corte.eml", base[:corte]), ConfigLeituraPdf())
        assert doc.status in {"ok", "parcial", "nao_lido"}
    assert estados


def test_fuzz_msg_nunca_levanta(tmp_path):
    base = _msg_com_muitos_anexos()
    rng = random.Random(20261205)
    for i in range(60):
        dados = bytearray(base)
        for _ in range(rng.randint(1, 30)):
            dados[rng.randrange(len(dados))] = rng.randrange(256)
        doc = ler_email(_gravar(tmp_path, f"f{i}.msg", bytes(dados)), ConfigLeituraPdf())
        assert doc.status in {"ok", "parcial", "nao_lido"}
        assert doc.tipo_real == "msg"


def test_msg_memoria_na_abertura_de_anexo_sobe(tmp_path, monkeypatch):
    dados = msg.gerar_msg(
        corpo="Corpo fictício",
        anexos=[{"nome": "a.pdf", "dados": sint.pdf_texto()}, {"nome": "b.pdf", "dados": sint.pdf_texto()}],
    )
    arq = _gravar(tmp_path, "m.msg", dados)

    def sem_memoria(m, pasta):
        raise MemoryError()

    def abre(caminho):
        return extract_msg.openMsg(str(caminho), delayAttachments=True, initAttachment=sem_memoria)

    monkeypatch.setattr(modulo_email, "_abrir_msg", abre)
    try:
        ler_email(arq, ConfigLeituraPdf())
    except MemoryError:
        return
    raise AssertionError("MemoryError deveria subir e não subiu")
