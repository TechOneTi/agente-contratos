import csv
import hashlib
import os
import sqlite3
import stat
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.avaliacao import gabarito as modulo
from app.avaliacao.gabarito import (
    COLUNAS_ANEXOS, COLUNAS_CONTRATOS, ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS, gerar_modelo, ler_data, main, normalizar,
    validar_pasta,
)
from app.models import Base

BACKEND = Path(__file__).resolve().parents[1]
HOJE = date(2026, 12, 2)

CONTRATOS_PADRAO = [
    (1001, "9901", 1, "contrato"),
    (1002, "9902", 2, "contrato"),
    (1003, "9903", 5, "contrato"),
    (2001, "7001", 3, None),
]
ANEXOS_PADRAO = [
    (11, 1001, "contrato.pdf", "contrato", "baixado"),
    (12, 1001, "=formula.pdf", "suporte", "baixado"),
    (13, 1002, "aditivo.pdf", "revisao", "baixado"),
    (14, 1003, "anexo.pdf", None, "baixado"),
    (15, 1003, "outro.docx", "outro", "baixado"),
    (16, 1003, "erro.pdf", "contrato", "erro"),
]

RESPOSTA_CONTRATO_VALIDA = {
    "contrato_principal_presente": "sim", "indice_reajuste": "IPCA", "indice_detalhe": "",
    "periodicidade": "anual", "confidencialidade": "indeterminado", "lgpd": "indeterminado",
    "vigencia_tipo": "data", "data_fim_vigencia": "31/12/2027", "evidencias": "contrato.pdf, p. 1",
    "quem_conferiu": "conferente-teste", "conferido_em": "30/01/2026", "observacao": "",
}
RESPOSTA_ANEXO_VALIDA = {"tipo_documento": "contrato", "legivel_para_humano": "sim", "data_documento": "",
                         "observacao": ""}


def criar_banco(pasta: Path, contratos=CONTRATOS_PADRAO, anexos=ANEXOS_PADRAO) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "contratos.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    engine.dispose()
    con = sqlite3.connect(db)
    con.executemany(
        "INSERT INTO contratos (agreement_header_id, agreement_number, revision_number, origem, has_attachments) "
        "VALUES (?, ?, ?, ?, 0)", contratos)
    con.executemany(
        "INSERT INTO anexos (attached_document_id, agreement_header_id, file_name, categoria, download_status) "
        "VALUES (?, ?, ?, ?, ?)", anexos)
    con.commit()
    con.close()
    return db


def ler_csv(pasta: Path, nome: str) -> tuple[list[str], list[dict[str, str]]]:
    with open(pasta / nome, encoding="utf-8-sig", newline="") as f:
        leitor = csv.reader(f, delimiter=";")
        cabecalho = next(leitor)
        return cabecalho, [dict(zip(cabecalho, linha)) for linha in leitor]


def gravar_csv(pasta: Path, nome: str, cabecalho: list[str], registros: list[dict[str, str]]) -> None:
    with open(pasta / nome, "w", encoding="utf-8-sig", newline="") as f:
        escritor = csv.writer(f, delimiter=";", lineterminator="\r\n")
        escritor.writerow(cabecalho)
        for r in registros:
            escritor.writerow([r.get(c, "") for c in cabecalho])


def alterar(pasta: Path, nome: str, chave: str, valor_chave: str, coluna: str, valor: str) -> None:
    cabecalho, regs = ler_csv(pasta, nome)
    alvo = [r for r in regs if r[chave] == valor_chave]
    assert len(alvo) == 1, f"a chave {valor_chave} deveria aparecer uma vez em {nome}"
    alvo[0][coluna] = valor
    gravar_csv(pasta, nome, cabecalho, regs)


def duplicar(pasta: Path, nome: str, chave: str, valor_chave: str, **mudancas: str) -> None:
    cabecalho, regs = ler_csv(pasta, nome)
    copia = dict(next(r for r in regs if r[chave] == valor_chave))
    copia.update(mudancas)
    regs.append(copia)
    gravar_csv(pasta, nome, cabecalho, regs)


def remover(pasta: Path, nome: str, chave: str, valor_chave: str) -> None:
    cabecalho, regs = ler_csv(pasta, nome)
    gravar_csv(pasta, nome, cabecalho, [r for r in regs if r[chave] != valor_chave])


def preencher(pasta: Path) -> None:
    cabecalho, regs = ler_csv(pasta, ARQUIVO_CONTRATOS)
    for r in regs:
        r.update(RESPOSTA_CONTRATO_VALIDA)
    gravar_csv(pasta, ARQUIVO_CONTRATOS, cabecalho, regs)
    cabecalho, regs = ler_csv(pasta, ARQUIVO_ANEXOS)
    for r in regs:
        r.update(RESPOSTA_ANEXO_VALIDA)
    gravar_csv(pasta, ARQUIVO_ANEXOS, cabecalho, regs)


def preparar(base: Path) -> tuple[Path, Path]:
    db = criar_banco(base / "banco")
    pasta = base / "avaliacao"
    gerar_modelo(db, pasta)
    preencher(pasta)
    return db, pasta


def erros_com(res, arquivo: str, linha: int, coluna: str | None = None) -> list[str]:
    prefixo = f"{arquivo} linha {linha}" + (f", coluna {coluna}:" if coluna else ":")
    return [e for e in res.erros if e.startswith(prefixo)]


def sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def test_modelo_gera_uma_linha_por_contrato_e_por_anexo_baixado(tmp_path):
    db = criar_banco(tmp_path / "banco")
    pasta = tmp_path / "avaliacao"

    assert gerar_modelo(db, pasta) == (3, 5)

    assert stat.S_IMODE(pasta.stat().st_mode) == 0o700
    assert stat.S_IMODE((pasta / ARQUIVO_CONTRATOS).stat().st_mode) == 0o600
    assert stat.S_IMODE((pasta / ARQUIVO_ANEXOS).stat().st_mode) == 0o600

    bruto = (pasta / ARQUIVO_CONTRATOS).read_bytes()
    assert bruto.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in bruto
    assert bruto[3:].split(b"\r\n")[0].decode() == ";".join(COLUNAS_CONTRATOS)
    assert (pasta / ARQUIVO_ANEXOS).read_bytes()[3:].split(b"\r\n")[0].decode() == ";".join(COLUNAS_ANEXOS)

    cabecalho, contratos = ler_csv(pasta, ARQUIVO_CONTRATOS)
    assert cabecalho == COLUNAS_CONTRATOS
    assert [c["ContratoId"] for c in contratos] == ["1001", "1002", "1003"]
    assert all(c["Origem"] == "contrato" for c in contratos)
    assert contratos[2]["Versao"] == "5" and contratos[2]["Numero"] == "9903"
    assert all(c[k] == "" for c in contratos for k in COLUNAS_CONTRATOS[4:])

    cabecalho, anexos = ler_csv(pasta, ARQUIVO_ANEXOS)
    assert cabecalho == COLUNAS_ANEXOS
    assert [a["AttachedDocumentId"] for a in anexos] == ["11", "12", "13", "14", "15"]
    assert all(a["Origem"] == "contrato" for a in anexos)
    assert [a["ContratoId"] for a in anexos] == ["1001", "1001", "1002", "1003", "1003"]
    assert anexos[4]["Versao"] == "5" and anexos[4]["Numero"] == "9903"
    assert anexos[0]["categoria_oracle"] == "contrato"
    assert anexos[3]["categoria_oracle"] == ""
    assert all(a[k] == "" for a in anexos for k in ("tipo_documento", "data_documento", "legivel_para_humano"))

    assert anexos[1]["arquivo"] == "'=formula.pdf"
    assert b"'=formula.pdf" in (pasta / ARQUIVO_ANEXOS).read_bytes()


def test_modelo_vazio_e_valido(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco")
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    assert f"Modelo gravado em {pasta}: 3 contratos, 5 documentos." in capsys.readouterr().out

    assert main(["validar", str(pasta), "--db", str(db)]) == 0
    saida = capsys.readouterr().out
    assert saida.strip() == ("Gabarito válido: 3 contratos (0 conferidos, 3 pendentes), 5 documentos "
                             "(0 conferidos, 5 pendentes).")


def test_modelo_nao_sobrescreve(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco")
    pasta = tmp_path / "avaliacao"
    gerar_modelo(db, pasta)
    preencher(pasta)
    antes = {n: sha256(pasta / n) for n in (ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS)}

    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 2
    assert "não sobrescreve" in capsys.readouterr().err
    assert {n: sha256(pasta / n) for n in antes} == antes

    (pasta / ARQUIVO_ANEXOS).unlink()
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 2
    assert not (pasta / ARQUIVO_ANEXOS).exists()
    assert sha256(pasta / ARQUIVO_CONTRATOS) == antes[ARQUIVO_CONTRATOS]


def test_modelo_recusa_sem_gravar_nada(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco")
    assert main(["modelo", "--db", str(tmp_path / "nao_existe.db"), "--pasta", str(tmp_path / "a")]) == 2
    assert not (tmp_path / "a").exists()
    assert main(["modelo", "--db", str(db), "--pasta", str(tmp_path / "sumido" / "a")]) == 2
    assert not (tmp_path / "sumido").exists()
    destino = tmp_path / "destino"
    destino.mkdir()
    link = tmp_path / "link"
    link.symlink_to(destino, target_is_directory=True)
    assert main(["modelo", "--db", str(db), "--pasta", str(link)]) == 2
    assert list(destino.iterdir()) == []
    assert "link simbólico" in capsys.readouterr().err


def test_modelo_preenchido_corretamente_e_aceito(tmp_path, capsys):
    contratos = [(1000 + i, str(8100 + i), i, "contrato") for i in range(1, 8)]
    anexos = [
        (21, 1001, "a1.pdf", "principal", "baixado"), (22, 1001, "a2.pdf", "contrato", "baixado"),
        (23, 1002, "a3.pdf", "suporte", "baixado"), (24, 1003, "a4.pdf", "revisao", "baixado"),
        (25, 1004, "a5.pdf", "compartilhado", "baixado"), (26, 1005, "a6.pdf", "outro", "baixado"),
        (27, 1006, "a7.pdf", None, "baixado"), (28, 1007, "a8.pdf", "contrato", "baixado"),
        (29, 1007, "a9.pdf", "contrato", "baixado"), (30, 1002, "a10.pdf", "contrato", "baixado"),
    ]
    db = criar_banco(tmp_path / "banco", contratos, anexos)
    pasta = tmp_path / "avaliacao"
    gerar_modelo(db, pasta)

    base = dict(RESPOSTA_CONTRATO_VALIDA, observacao="")
    respostas = {
        1001: dict(base, contrato_principal_presente="s", indice_reajuste="ipca", indice_detalhe="IPCA-E",
                   periodicidade="Anual", confidencialidade="tem", lgpd="sim", vigencia_tipo="data",
                   data_fim_vigencia="31/12/2027", evidencias="contrato, p. 3"),
        1002: dict(base, contrato_principal_presente="não", indice_reajuste="IGPM", indice_detalhe="",
                   periodicidade="anual", confidencialidade="indeterminada", lgpd="indeterminado",
                   vigencia_tipo="renovação automática", data_fim_vigencia="", conferido_em="30/01/2026",
                   observacao="sem contrato principal"),
        1003: dict(base, contrato_principal_presente="sim", indice_reajuste="INPC", indice_detalhe="INPC-IBGE",
                   periodicidade="outro", confidencialidade="nao encontrado", lgpd="nao",
                   vigencia_tipo="nao encontrado", data_fim_vigencia=""),
        1004: dict(base, contrato_principal_presente="n", indice_reajuste="INCC", periodicidade="",
                   confidencialidade="indeterminado", lgpd="tem", vigencia_tipo="indeterminado",
                   data_fim_vigencia=""),
        1005: dict(base, contrato_principal_presente="sim", indice_reajuste="outro", periodicidade="outro",
                   confidencialidade="sim", lgpd="indeterminado", data_fim_vigencia="2028-12-31"),
        1006: dict(base, contrato_principal_presente="sim", indice_reajuste="sem reajuste", indice_detalhe="",
                   periodicidade="", confidencialidade="ausente", lgpd="ausente",
                   vigencia_tipo="indeterminada", data_fim_vigencia=""),
        1007: dict(base, contrato_principal_presente="sim", indice_reajuste="nao encontrado", periodicidade="",
                   confidencialidade="sim", lgpd="sim", vigencia_tipo="renovacao_automatica",
                   data_fim_vigencia=""),
    }
    cabecalho, regs = ler_csv(pasta, ARQUIVO_CONTRATOS)
    for r in regs:
        r.update(respostas[int(r["ContratoId"])])
    gravar_csv(pasta, ARQUIVO_CONTRATOS, cabecalho, regs)

    tipos = ["contrato", "aditivo", "distrato", "proposta", "e-mail", "notificação", "planilha", "ata",
             "nota fiscal", "outro"]
    cabecalho, regs = ler_csv(pasta, ARQUIVO_ANEXOS)
    assert len(regs) == 10
    for i, r in enumerate(regs):
        r["tipo_documento"] = tipos[i]
        r["legivel_para_humano"] = "sim" if i % 2 == 0 else "Não"
        r["data_documento"] = ["2026-05-01", "01/05/2026", ""][i % 3]
    regs[3]["categoria_oracle"] = "Revisão"
    gravar_csv(pasta, ARQUIVO_ANEXOS, cabecalho, regs)

    res = validar_pasta(pasta, db, hoje=HOJE)
    assert res.erros == []
    por_id = {c.chave.contrato_id: c for c in res.contratos}
    assert por_id[1001].indice_reajuste == "IPCA" and por_id[1001].periodicidade == "anual"
    assert por_id[1001].contrato_principal_presente == "sim" and por_id[1001].confidencialidade == "sim"
    assert por_id[1001].data_fim_vigencia == date(2027, 12, 31)
    assert por_id[1001].conferido_em == date(2026, 1, 30)
    assert por_id[1002].indice_reajuste == "IGP-M" and por_id[1002].contrato_principal_presente == "nao"
    assert por_id[1002].vigencia_tipo == "renovacao_automatica" and por_id[1002].lgpd == "indeterminado"
    assert por_id[1003].confidencialidade == "ausente" and por_id[1003].vigencia_tipo == "nao_encontrada"
    assert por_id[1004].lgpd == "sim" and por_id[1004].indice_reajuste == "INCC"
    assert por_id[1006].indice_reajuste == "sem_reajuste" and por_id[1006].confidencialidade == "ausente"
    assert por_id[1007].indice_reajuste == "nao_encontrado"
    assert all(c.conferido for c in res.contratos)
    assert [a.tipo_documento for a in res.anexos] == [
        "contrato", "aditivo", "distrato", "proposta", "email", "notificacao", "planilha", "ata", "nota_fiscal",
        "outro"]
    assert res.anexos[3].categoria_oracle == "revisao"
    assert res.anexos[0].legivel_para_humano == "sim" and res.anexos[1].legivel_para_humano == "nao"
    assert res.anexos[1].data_documento == date(2026, 5, 1)

    assert main(["validar", str(pasta), "--db", str(db)]) == 0
    assert "Gabarito válido: 7 contratos (7 conferidos, 0 pendentes)" in capsys.readouterr().out


@pytest.mark.parametrize("arquivo, chave, valor_chave, coluna, valor", [
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "contrato_principal_presente", "talvez"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "indice_reajuste", "IPCA-E"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "periodicidade", "mensal"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "confidencialidade", "talvez"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "lgpd", "x"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "vigencia_tipo", "perpetua"),
    (ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "categoria_oracle", "anexo_acordo"),
    (ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "tipo_documento", "fatura"),
    (ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "legivel_para_humano", "talvez"),
])
def test_valor_fora_do_dominio(tmp_path, arquivo, chave, valor_chave, coluna, valor):
    db, pasta = preparar(tmp_path)
    alterar(pasta, arquivo, chave, valor_chave, coluna, valor)
    res = validar_pasta(pasta, db, hoje=HOJE)
    erros = erros_com(res, arquivo, 2, coluna)
    assert len(erros) == 1 and "valor fora do domínio" in erros[0]
    assert not res.ok


@pytest.mark.parametrize("arquivo, chave, valor_chave, coluna, valor, motivo", [
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "data_fim_vigencia", "2026-02-30", "data inválida"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "data_fim_vigencia", "31/04/2026", "data inválida"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "conferido_em", "amanhã", "data inválida"),
    (ARQUIVO_CONTRATOS, "ContratoId", "1001", "conferido_em", "2026-12-03", "não pode ser depois de hoje"),
    (ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "data_documento", "2026-13-01", "data inválida"),
    (ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "data_documento", "32/01/2026", "data inválida"),
])
def test_data_invalida(tmp_path, arquivo, chave, valor_chave, coluna, valor, motivo):
    db, pasta = preparar(tmp_path)
    alterar(pasta, arquivo, chave, valor_chave, coluna, valor)
    res = validar_pasta(pasta, db, hoje=HOJE)
    erros = erros_com(res, arquivo, 2, coluna)
    assert len(erros) == 1 and motivo in erros[0]


def test_ler_data_aceita_so_formatos_reais():
    assert ler_data("2026-03-31") == date(2026, 3, 31)
    assert ler_data("31/03/2026") == date(2026, 3, 31)
    assert ler_data(" 1/3/2026 ") == date(2026, 3, 1)
    for ruim in ("2026-02-30", "31/04/2026", "amanhã", "20260331", "2026/03/31", ""):
        with pytest.raises(ValueError, match="data inválida"):
            ler_data(ruim)


def test_normalizar_tira_acento_caixa_apostrofo_e_separadores():
    assert normalizar("  'Não  Encontrado ") == "nao encontrado"
    assert normalizar("IGP_M") == "igp m"
    assert normalizar("Renovação_Automática") == "renovacao automatica"
    assert normalizar(None) == ""


def test_id_inexistente_e_versao_ou_numero_diferente(tmp_path):
    db, pasta = preparar(tmp_path / "a")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "ContratoId", "9999")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("não existe no banco" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "ContratoId"))

    db, pasta = preparar(tmp_path / "b")
    alterar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "AttachedDocumentId", "99999")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("não existe no banco" in e for e in erros_com(res, ARQUIVO_ANEXOS, 2, "AttachedDocumentId"))

    db, pasta = preparar(tmp_path / "c")
    duplicar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "14", AttachedDocumentId="16")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("não baixado" in e for e in erros_com(res, ARQUIVO_ANEXOS, 7, "AttachedDocumentId"))

    db, pasta = preparar(tmp_path / "d")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1002", "Versao", "1")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("o banco tem a versão 2: reconfira" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 3, "Versao"))

    db, pasta = preparar(tmp_path / "e")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1002", "Numero", "9999")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("o banco tem o número 9902" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 3, "Numero"))

    db, pasta = preparar(tmp_path / "f")
    remover(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("não tem linha em contratos.csv" in e for e in erros_com(res, ARQUIVO_ANEXOS, 2, "ContratoId"))

    db, pasta = preparar(tmp_path / "g")
    alterar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "13", "ContratoId", "1001")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("não é o contrato deste documento" in e for e in erros_com(res, ARQUIVO_ANEXOS, 4, "ContratoId"))

    db, pasta = preparar(tmp_path / "h")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "Origem", "acordo")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any('use "contrato"' in e for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "Origem"))

    db, pasta = preparar(tmp_path / "i")
    duplicar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", ContratoId="2001", Versao="3", Numero="7001")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("não é do Enterprise Contracts" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 5, "Origem"))


def test_linha_duplicada(tmp_path):
    db, pasta = preparar(tmp_path)
    duplicar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001")
    duplicar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "11")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert erros_com(res, ARQUIVO_CONTRATOS, 5, "ContratoId") == [
        "contratos.csv linha 5, coluna ContratoId: contrato repetido (já está na linha 2)"]
    assert erros_com(res, ARQUIVO_ANEXOS, 7, "AttachedDocumentId") == [
        "anexos.csv linha 7, coluna AttachedDocumentId: documento repetido (já está na linha 2)"]
    assert len(res.erros) == 2


def test_ausente_exige_principal_presente(tmp_path):
    db, pasta = preparar(tmp_path)
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "contrato_principal_presente", "nao")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "confidencialidade", "ausente")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("ausente exige contrato_principal_presente=sim" in e
               for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "confidencialidade"))

    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "confidencialidade", "indeterminado")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "lgpd", "ausente")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("ausente exige" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "lgpd"))
    assert erros_com(res, ARQUIVO_CONTRATOS, 2, "confidencialidade") == []

    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "contrato_principal_presente", "sim")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert res.erros == []

    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "contrato_principal_presente", "nao")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "lgpd", "indeterminado")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert res.erros == []


def test_regras_de_linha(tmp_path):
    db, pasta = preparar(tmp_path)

    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "quem_conferiu", "")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("quem_conferiu está vazio" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "quem_conferiu"))

    db, pasta = preparar(tmp_path / "vazia")
    cabecalho, regs = ler_csv(pasta, ARQUIVO_CONTRATOS)
    for r in regs:
        for k in cabecalho[4:]:
            r[k] = ""
    gravar_csv(pasta, ARQUIVO_CONTRATOS, cabecalho, regs)
    assert validar_pasta(pasta, db, hoje=HOJE).erros == []

    db, pasta = preparar(tmp_path / "obrig")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "indice_reajuste", "")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("obrigatório quando a linha está conferida" in e
               for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "indice_reajuste"))

    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "conferido_em", "")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("obrigatório" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "conferido_em"))

    db, pasta = preparar(tmp_path / "data_sem_tipo")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "vigencia_tipo", "indeterminada")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("vazia quando vigencia_tipo não é data" in e
               for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "data_fim_vigencia"))

    db, pasta = preparar(tmp_path / "tipo_sem_data")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "data_fim_vigencia", "")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("obrigatória quando vigencia_tipo é data" in e
               for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "data_fim_vigencia"))

    db, pasta = preparar(tmp_path / "sem_reajuste")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "indice_reajuste", "sem reajuste")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "indice_detalhe", "IPCA-E")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("vazia quando indice_reajuste" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "periodicidade"))
    assert any("vazio quando indice_reajuste" in e for e in erros_com(res, ARQUIVO_CONTRATOS, 2, "indice_detalhe"))

    db, pasta = preparar(tmp_path / "sem_legivel")
    alterar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "legivel_para_humano", "")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("obrigatório quando tipo_documento está preenchido" in e
               for e in erros_com(res, ARQUIVO_ANEXOS, 2, "legivel_para_humano"))

    db, pasta = preparar(tmp_path / "pendente_com_resposta")
    alterar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "tipo_documento", "")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert any("tipo_documento está vazio" in e for e in erros_com(res, ARQUIVO_ANEXOS, 2, "tipo_documento"))


def test_tudo_ou_nada_lista_todos_os_erros(tmp_path, capsys):
    db, pasta = preparar(tmp_path)
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "indice_reajuste", "XPTO")
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1002", "data_fim_vigencia", "2026-02-30")
    alterar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "13", "legivel_para_humano", "talvez")

    res = validar_pasta(pasta, db, hoje=HOJE)
    assert len(res.erros) == 3
    assert erros_com(res, ARQUIVO_CONTRATOS, 2, "indice_reajuste")
    assert erros_com(res, ARQUIVO_CONTRATOS, 3, "data_fim_vigencia")
    assert erros_com(res, ARQUIVO_ANEXOS, 4, "legivel_para_humano")

    assert main(["validar", str(pasta), "--db", str(db)]) == 1
    saida = capsys.readouterr().out.strip().splitlines()
    assert len(saida) == 4
    assert saida[-1] == "Gabarito recusado: 3 erros."


def _cp1252_com_acento() -> bytes:
    cabecalho = ";".join(COLUNAS_CONTRATOS)
    linha = ";".join(["contrato", "1001", "1", "9901"] + [""] * 11 + ["não"])
    return (cabecalho + "\r\n" + linha + "\r\n").encode("cp1252")


@pytest.mark.parametrize("conteudo, rc", [
    (b"", 2),
    (("Origem;ContratoId;Versao;Numero;extra_coluna;" + ";".join(COLUNAS_CONTRATOS[4:]) + "\r\n").encode(), 2),
    (";".join(COLUNAS_CONTRATOS[:-1]).encode() + b"\r\n", 2),
    (",".join(COLUNAS_CONTRATOS).encode() + b"\r\n", 2),
    (_cp1252_com_acento(), 2),
    ((";".join(COLUNAS_CONTRATOS) + "\r\n" + '"contrato;1001;1;9901' + ";" * 12 + "\r\n").encode(), 2),
    ((";".join(COLUNAS_CONTRATOS) + "\r\n" + "contrato;1001;1\r\n").encode(), 1),
])
def test_arquivo_malformado(tmp_path, capsys, conteudo, rc):
    db, pasta = preparar(tmp_path)
    (pasta / ARQUIVO_CONTRATOS).write_bytes(conteudo)
    assert main(["validar", str(pasta), "--db", str(db)]) == rc
    saida = capsys.readouterr()
    assert "Traceback" not in saida.out and "Traceback" not in saida.err


def test_pasta_arquivo_ou_banco_ausente_sai_2(tmp_path, capsys):
    db, pasta = preparar(tmp_path)
    assert main(["validar", str(tmp_path / "nao_existe"), "--db", str(db)]) == 2
    assert main(["validar", str(pasta), "--db", str(tmp_path / "nao_existe.db")]) == 2
    (pasta / ARQUIVO_ANEXOS).unlink()
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    assert "anexos.csv não encontrado" in capsys.readouterr().err

    texto = tmp_path / "nao_e_banco.db"
    texto.write_text("isto não é um banco SQLite\n", encoding="utf-8")
    db_vazio = tmp_path / "vazio.db"
    sqlite3.connect(db_vazio).close()
    _, pasta2 = preparar(tmp_path / "x")
    assert main(["validar", str(pasta2), "--db", str(texto)]) == 2
    assert main(["validar", str(pasta2), "--db", str(db_vazio)]) == 2
    saida = capsys.readouterr()
    assert "Traceback" not in saida.out + saida.err


def test_banco_nao_e_alterado(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco")
    pasta = tmp_path / "avaliacao"
    antes = sha256(db)
    gerar_modelo(db, pasta)
    assert sha256(db) == antes
    assert validar_pasta(pasta, db, hoje=HOJE).ok is True
    assert sha256(db) == antes
    preencher(pasta)
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "indice_reajuste", "XPTO")
    assert main(["validar", str(pasta), "--db", str(db)]) == 1
    assert sha256(db) == antes


def test_nao_importa_config_nem_db():
    r = subprocess.run(
        [sys.executable, "-c",
         "import app.avaliacao.gabarito, sys; print('app.config' in sys.modules, 'app.db' in sys.modules)"],
        cwd=BACKEND, capture_output=True, text=True, timeout=120, env=os.environ.copy(),
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "False False"


BOM = b"\xef\xbb\xbf"


def _sem_bom(bruto: bytes) -> bytes:
    while bruto.startswith(BOM):
        bruto = bruto[len(BOM):]
    return bruto


@pytest.mark.parametrize("nome", [ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS])
def test_validar_nao_segue_link_e_nao_ecoa_o_destino(tmp_path, capsys, nome):
    db, pasta = preparar(tmp_path)
    externo = tmp_path / "fora" / "externo.csv"
    externo.parent.mkdir()
    externo.write_text("CONTEUDO_EXTERNO_SINTETICO;OUTRO_TRECHO_SINTETICO\n", encoding="utf-8")
    (pasta / nome).unlink()
    (pasta / nome).symlink_to(externo)

    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    saida = capsys.readouterr()
    assert f"{nome} é um link simbólico" in saida.err
    assert "CONTEUDO_EXTERNO_SINTETICO" not in saida.out + saida.err
    assert "OUTRO_TRECHO_SINTETICO" not in saida.out + saida.err
    assert "Traceback" not in saida.out + saida.err


def test_validar_recusa_pasta_que_e_link(tmp_path, capsys):
    db, pasta = preparar(tmp_path / "a")
    link = tmp_path / "link"
    link.symlink_to(pasta, target_is_directory=True)
    assert main(["validar", str(link), "--db", str(db)]) == 2
    assert "é um link simbólico" in capsys.readouterr().err


def test_validar_recusa_arquivo_que_nao_e_arquivo_comum(tmp_path, capsys):
    db, pasta = preparar(tmp_path / "a")
    (pasta / ARQUIVO_CONTRATOS).unlink()
    (pasta / ARQUIVO_CONTRATOS).mkdir()
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    assert "não é um arquivo comum" in capsys.readouterr().err

    if hasattr(os, "mkfifo"):
        (pasta / ARQUIVO_CONTRATOS).rmdir()
        os.mkfifo(pasta / ARQUIVO_CONTRATOS)
        assert main(["validar", str(pasta), "--db", str(db)]) == 2
        assert "não é um arquivo comum" in capsys.readouterr().err


def test_cabecalho_diferente_nao_ecoa_nome_de_coluna_que_sobra(tmp_path, capsys):
    db, pasta = preparar(tmp_path)
    cabecalho, regs = ler_csv(pasta, ARQUIVO_CONTRATOS)
    cabecalho[cabecalho.index("observacao")] = "TEXTO_SINTETICO_NAO_RECONHECIDO"
    gravar_csv(pasta, ARQUIVO_CONTRATOS, cabecalho, regs)

    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    err = capsys.readouterr().err
    assert "faltam 1 coluna do modelo: observacao" in err
    assert "há 1 coluna não reconhecida" in err
    assert "TEXTO_SINTETICO_NAO_RECONHECIDO" not in err


def test_modelo_nao_segue_link_quebrado_em_contratos_csv(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco")
    pasta = tmp_path / "avaliacao"
    pasta.mkdir()
    alvo = tmp_path / "alvo.csv"
    (pasta / ARQUIVO_CONTRATOS).symlink_to(alvo)
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 2
    assert not alvo.exists()
    assert not (pasta / ARQUIVO_ANEXOS).exists()


@pytest.mark.parametrize("pasta_vazia", ["", "   "])
def test_modelo_com_pasta_vazia_recusa_e_nao_grava_no_diretorio_atual(tmp_path, capsys, monkeypatch, pasta_vazia):
    db = criar_banco(tmp_path / "banco")
    trabalho = tmp_path / "onde_rodei"
    trabalho.mkdir()
    monkeypatch.chdir(trabalho)
    assert main(["modelo", "--db", str(db), "--pasta", pasta_vazia]) == 2
    assert list(trabalho.iterdir()) == []
    assert "caminho vazio" in capsys.readouterr().err


def test_validar_com_caminho_vazio_nao_valida_o_diretorio_atual(tmp_path, capsys, monkeypatch):
    db = criar_banco(tmp_path / "banco")
    trabalho = tmp_path / "onde_rodei"
    trabalho.mkdir()
    gerar_modelo(db, trabalho)
    monkeypatch.chdir(trabalho)
    assert main(["validar", "", "--db", str(db)]) == 2
    assert "caminho vazio" in capsys.readouterr().err


def test_db_vazio_sai_2_e_modelo_nao_cria_pasta(tmp_path, capsys):
    db, pasta = preparar(tmp_path)
    assert main(["validar", str(pasta), "--db", ""]) == 2
    novo = tmp_path / "novo"
    assert main(["modelo", "--db", "", "--pasta", str(novo)]) == 2
    assert not novo.exists()
    assert capsys.readouterr().err.count("caminho vazio") == 2


@pytest.mark.parametrize("numero_no_banco, numero_limpo", [
    (" 9901", "9901"), ("9901 ", "9901"), ("'9901", "9901"), ("''9901", "'9901"), (" '9901 ", "9901"),
    ("=9901", "=9901"), ("-1", "-1"),
])
def test_modelo_grava_numero_limpo_e_o_proprio_modelo_valida(tmp_path, capsys, numero_no_banco, numero_limpo):
    db = criar_banco(tmp_path / "banco", contratos=[(1001, numero_no_banco, 1, "contrato")], anexos=[])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert res.ok is True
    assert res.contratos[0].chave.numero == numero_limpo


def test_numero_digitado_com_espaco_nas_bordas_e_aceito(tmp_path):
    db, pasta = preparar(tmp_path)
    alterar(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001", "Numero", "  9901 ")
    assert validar_pasta(pasta, db, hoje=HOJE).ok is True


@pytest.mark.parametrize("categoria_no_banco, categoria_no_modelo", [
    ("anexo_acordo", ""), ("desconhecida", ""), ("Contrato", "contrato"), (" suporte ", "suporte"),
])
def test_categoria_fora_do_dominio_no_banco_gera_modelo_valido(tmp_path, capsys, categoria_no_banco,
                                                              categoria_no_modelo):
    db = criar_banco(tmp_path / "banco", contratos=[(1001, "9901", 1, "contrato")],
                     anexos=[(11, 1001, "a.pdf", categoria_no_banco, "baixado")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0
    _, anexos = ler_csv(pasta, ARQUIVO_ANEXOS)
    assert anexos[0]["categoria_oracle"] == categoria_no_modelo
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


@pytest.mark.parametrize("nome", [ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS])
@pytest.mark.parametrize("quantos", [2, 3])
def test_bom_repetido_e_aceito(tmp_path, capsys, nome, quantos):
    db, pasta = preparar(tmp_path)
    (pasta / nome).write_bytes(BOM * quantos + _sem_bom((pasta / nome).read_bytes()))
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_linha_em_branco_antes_do_cabecalho_tem_mensagem_propria(tmp_path, capsys):
    db, pasta = preparar(tmp_path)
    (pasta / ARQUIVO_CONTRATOS).write_bytes(BOM + b"\r\n" + _sem_bom((pasta / ARQUIVO_CONTRATOS).read_bytes()))
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    err = capsys.readouterr().err
    assert "a primeira linha precisa ser o cabeçalho" in err
    assert "separador" not in err


def test_anexo_com_contratoid_invalido_nao_gera_erro_em_cascata(tmp_path):
    db, pasta = preparar(tmp_path)
    remover(pasta, ARQUIVO_CONTRATOS, "ContratoId", "1001")
    alterar(pasta, ARQUIVO_ANEXOS, "AttachedDocumentId", "11", "ContratoId", "abc")
    res = validar_pasta(pasta, db, hoje=HOJE)
    assert erros_com(res, ARQUIVO_ANEXOS, 2, "ContratoId") == [
        "anexos.csv linha 2, coluna ContratoId: não é o contrato deste documento no banco: confira o Id"]
    assert any("não tem linha em contratos.csv" in e for e in erros_com(res, ARQUIVO_ANEXOS, 3, "ContratoId"))


def test_arquivo_sem_limite_de_tamanho_no_modelo_e_na_validacao(tmp_path, capsys):
    nome = "a" * 3000 + ".pdf"
    db = criar_banco(tmp_path / "banco", CONTRATOS_PADRAO, [(11, 1001, nome, "contrato", "baixado")])
    pasta = tmp_path / "avaliacao"
    gerar_modelo(db, pasta)
    _, anexos = ler_csv(pasta, ARQUIVO_ANEXOS)
    assert anexos[0]["arquivo"] == nome
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


@pytest.mark.parametrize("contratos, anexos, trecho", [
    ([(-5, "9901", 1, "contrato")], [], "1 contrato com ID"),
    ([(0, "9901", 1, "contrato")], [], "1 contrato com ID"),
    ([(1001, "9901", 1, "contrato")], [(-1, 1001, "a.pdf", "contrato", "baixado")], "1 documento com ID"),
    ([(1001, "9901", 1, "contrato")], [(0, 1001, "a.pdf", "contrato", "baixado")], "1 documento com ID"),
])
def test_id_fora_do_formato_no_banco_recusa_o_modelo_antes_de_gravar(tmp_path, capsys, contratos, anexos, trecho):
    db = criar_banco(tmp_path / "banco", contratos, anexos)
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 2
    err = capsys.readouterr().err
    assert trecho in err
    assert "ID fora do formato" in err and "nada foi gravado" in err
    assert "Traceback" not in err
    assert not pasta.exists()


def test_id_ruim_fora_do_modelo_nao_recusa_o_modelo(tmp_path, capsys):
    db = criar_banco(tmp_path / "banco", [(1001, "9901", 1, "contrato"), (-7, "7000", 1, None)],
                     [(11, 1001, "a.pdf", "contrato", "baixado"), (-3, 1001, "b.pdf", "contrato", "erro")])
    pasta = tmp_path / "avaliacao"
    assert main(["modelo", "--db", str(db), "--pasta", str(pasta)]) == 0, capsys.readouterr().err
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out


def test_caminho_vazio_tem_gramatica_e_destino_certos(tmp_path, capsys):
    db, pasta = preparar(tmp_path)
    capsys.readouterr()
    assert main(["validar", "", "--db", str(db)]) == 2
    err = capsys.readouterr().err
    assert "caminho vazio para a pasta a validar" in err and "caminho vazio em" not in err

    assert main(["modelo", "--db", str(db), "--pasta", ""]) == 2
    err = capsys.readouterr().err
    assert "caminho vazio para a pasta do modelo" in err and "caminho vazio em" not in err

    assert main(["modelo", "--db", "", "--pasta", str(tmp_path / "novo")]) == 2
    err = capsys.readouterr().err
    assert "caminho vazio para o banco (--db)" in err and "caminho vazio em" not in err
    assert not (tmp_path / "novo").exists()


@pytest.mark.parametrize("nome", [ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS])
def test_csv_acima_do_teto_sai_2_sem_ler_o_conteudo(tmp_path, capsys, nome):
    db, pasta = preparar(tmp_path)
    assert modulo.MAX_BYTES_CSV == 50 * 1024 * 1024
    with open(pasta / nome, "r+b") as f:
        f.truncate(modulo.MAX_BYTES_CSV + 1)
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    saida = capsys.readouterr()
    assert "arquivo grande demais para um gabarito" in saida.err and nome in saida.err
    assert saida.out == "" and "Traceback" not in saida.err


def test_teto_de_leitura_aceita_o_tamanho_exato_e_recusa_um_byte_a_mais(tmp_path, capsys, monkeypatch):
    db, pasta = preparar(tmp_path)
    maior = max((pasta / n).stat().st_size for n in (ARQUIVO_CONTRATOS, ARQUIVO_ANEXOS))
    monkeypatch.setattr(modulo, "MAX_BYTES_CSV", maior)
    capsys.readouterr()
    assert main(["validar", str(pasta), "--db", str(db)]) == 0, capsys.readouterr().out
    monkeypatch.setattr(modulo, "MAX_BYTES_CSV", maior - 1)
    assert main(["validar", str(pasta), "--db", str(db)]) == 2
    assert "arquivo grande demais para um gabarito" in capsys.readouterr().err
