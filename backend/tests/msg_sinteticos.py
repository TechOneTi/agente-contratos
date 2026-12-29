from __future__ import annotations

import struct

FIM = 0xFFFFFFFE
LIVRE = 0xFFFFFFFF
SETOR_FAT = 0xFFFFFFFD
SEM_IRMAO = 0xFFFFFFFF
SETOR = 512
MINI = 64
CORTE_MINI = 4096


class _No:
    def __init__(self, nome, tipo, dados=b"", filhos=None):
        self.nome, self.tipo, self.dados, self.filhos = nome, tipo, dados, filhos or []


def _stream(nome, dados):
    return _No(nome, 2, dados)


def _storage(nome, filhos):
    return _No(nome, 1, filhos=filhos)


def _chave(no):
    return (len(no.nome), no.nome.upper())


def _cfb(raiz_filhos) -> bytes:
    raiz = _No("Root Entry", 5, filhos=raiz_filhos)
    entradas = []

    def numerar(no):
        no.id = len(entradas)
        entradas.append(no)
        for f in no.filhos:
            numerar(f)

    numerar(raiz)
    mini = bytearray()
    minifat = []
    normais = []
    for no in entradas:
        if no.tipo != 2:
            continue
        if len(no.dados) < CORTE_MINI:
            n = max(1, -(-len(no.dados) // MINI)) if no.dados else 0
            if n == 0:
                no.inicio = FIM
                continue
            no.inicio = len(minifat)
            for i in range(n):
                minifat.append(len(minifat) + 1 if i < n - 1 else FIM)
            bloco = no.dados + b"\0" * (n * MINI - len(no.dados))
            mini += bloco
        else:
            normais.append(no)
    setores = []
    fat = []

    def cadeia(dados):
        n = max(1, -(-len(dados) // SETOR))
        ini = len(setores)
        for i in range(n):
            setores.append(dados[i * SETOR:(i + 1) * SETOR].ljust(SETOR, b"\0"))
            fat.append(ini + i + 1 if i < n - 1 else FIM)
        return ini

    n_dir = -(-len(entradas) * 128 // SETOR)
    dir_ini = cadeia(b"\0" * n_dir * SETOR)
    minifat_bytes = b"".join(struct.pack("<I", v) for v in minifat)
    minifat_ini = cadeia(minifat_bytes) if minifat else FIM
    n_minifat = -(-len(minifat_bytes) // SETOR) if minifat else 0
    mini_ini = cadeia(bytes(mini)) if mini else FIM
    for no in normais:
        no.inicio = cadeia(no.dados)
    n_fat = 1
    while (len(setores) + n_fat) > n_fat * (SETOR // 4):
        n_fat += 1
    fat_ini = len(setores)
    for _ in range(n_fat):
        setores.append(b"")
        fat.append(SETOR_FAT)
    fat += [LIVRE] * (n_fat * (SETOR // 4) - len(fat))
    fat_bytes = b"".join(struct.pack("<I", v) for v in fat)
    for i in range(n_fat):
        setores[fat_ini + i] = fat_bytes[i * SETOR:(i + 1) * SETOR]
    for no in entradas:
        no.esq = no.dir = no.filho = SEM_IRMAO
    for no in entradas:
        if no.filhos:
            ordenados = sorted(no.filhos, key=_chave)
            no.filho = ordenados[0].id
            for a, b in zip(ordenados, ordenados[1:]):
                a.dir = b.id
    raiz.inicio = mini_ini
    raiz.dados = bytes(mini)
    diretorio = bytearray()
    for no in entradas:
        nome = no.nome.encode("utf-16-le") + b"\0\0"
        e = nome.ljust(64, b"\0")
        e += struct.pack("<HBB", len(nome), no.tipo, 1)
        e += struct.pack("<III", no.esq, no.dir, no.filho)
        e += b"\0" * 16 + b"\0" * 4 + b"\0" * 16
        inicio = getattr(no, "inicio", 0) if no.tipo != 1 else 0
        tamanho = len(no.dados) if no.tipo != 1 else 0
        e += struct.pack("<IQ", inicio, tamanho)
        diretorio += e
    diretorio = bytes(diretorio).ljust(n_dir * SETOR, b"\0")
    for i in range(n_dir):
        setores[dir_ini + i] = diretorio[i * SETOR:(i + 1) * SETOR]
    difat = [fat_ini + i for i in range(n_fat)] + [LIVRE] * (109 - n_fat)
    cab = bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 16
    cab += struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
    cab += struct.pack("<IIIIIIIII", 0, n_fat, dir_ini, 0, CORTE_MINI, minifat_ini, n_minifat, FIM, 0)
    cab += b"".join(struct.pack("<I", v) for v in difat)
    assert len(cab) == 512
    return cab + b"".join(setores)


def _s(texto):
    return texto.encode("utf-16-le")


def _props(cabecalho: bytes, props) -> bytes:
    corpo = b""
    for tag, valor in props:
        corpo += struct.pack("<II", tag, 6) + valor
    return cabecalho + corpo


def _var(tag, dados):
    return (tag, struct.pack("<II", len(dados) + (2 if (tag & 0xFFFF) == 0x1F else 0), 0))


def _mensagem_nos(assunto, corpo, de, para, anexos, embutida=False, corpo_html=None):
    strings = {
        0x001A001F: "IPM.Note",
        0x0037001F: assunto,
        0x1000001F: corpo,
        0x0C1A001F: de,
        0x0C1F001F: de,
        0x0E04001F: para,
    }
    if corpo is None:
        del strings[0x1000001F]
    nos = []
    props = []
    for tag, valor in strings.items():
        dados = _s(valor)
        nos.append(_stream(f"__substg1.0_{tag:08X}", dados))
        props.append(_var(tag, dados))
    if corpo_html is not None:
        dados = corpo_html.encode("utf-8")
        nos.append(_stream("__substg1.0_10130102", dados))
        props.append((0x10130102, struct.pack("<II", len(dados), 0)))
    for i, anexo in enumerate(anexos):
        a_nos = []
        a_props = []
        if anexo.get("mensagem") is not None:
            sub = anexo["mensagem"]
            a_nos.append(_storage("__substg1.0_3701000D", _mensagem_nos(**sub, embutida=True)))
            a_props.append((0x37050003, struct.pack("<II", 5, 0)))
            a_props.append((0x3701000D, struct.pack("<II", 0xFFFFFFFF, 0)))
        else:
            dados = anexo["dados"]
            a_nos.append(_stream("__substg1.0_37010102", dados))
            a_props.append((0x37010102, struct.pack("<II", len(dados), 0)))
            a_props.append((0x37050003, struct.pack("<II", 1, 0)))
        for tag, valor in ((0x3707001F, anexo["nome"]), (0x3704001F, anexo["nome"][:12])):
            d = _s(valor)
            a_nos.append(_stream(f"__substg1.0_{tag:08X}", d))
            a_props.append(_var(tag, d))
        a_nos.append(_stream("__properties_version1.0", _props(b"\0" * 8, a_props)))
        nos.append(_storage(f"__attach_version1.0_#{i:08X}", a_nos))
    cab = b"\0" * 8 + struct.pack("<IIII", 0, len(anexos), 0, len(anexos))
    if not embutida:
        cab += b"\0" * 8
    nos.append(_stream("__properties_version1.0", _props(cab, props)))
    if not embutida:
        nos.append(_storage("__nameid_version1.0", [
            _stream("__substg1.0_00020102", b""),
            _stream("__substg1.0_00030102", b""),
            _stream("__substg1.0_00040102", b""),
        ]))
    return nos


def gerar_msg(assunto="Assunto", corpo="Corpo", de="remetente@exemplo.com", para="dest@exemplo.com",
              anexos=(), corpo_html=None) -> bytes:
    return _cfb(_mensagem_nos(assunto, corpo, de, para, list(anexos), corpo_html=corpo_html))
