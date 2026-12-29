import csv
import hashlib
import json
import math
import os
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.ai import analisar as _analisar_mod
from app.avaliacao import avaliar as av
from app.avaliacao.__main__ import main
from app.avaliacao.gabarito import ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS, COLUNAS_ANEXOS, COLUNAS_CONTRATOS
from app.models import Base

HOJE = date(2026, 12, 18)
Z = 1.959963984540054


def _wilson_oraculo(k: int, n: int) -> float:
    p = k / n
    z2 = Z * Z
    return (p + z2 / (2 * n) - Z * math.sqrt((p * (1 - p) + z2 / (4 * n)) / n)) / (1 + z2 / n)


def _gab(cid, indice="IPCA", conf="ausente", lgpd="ausente", vig="nao_encontrada", data="", conferido=True,
           **extra):
    linha = {c: "" for c in COLUNAS_CONTRATOS}
    linha.update({"Origem": "contrato", "ContratoId": str(cid), "Versao": "1", "Numero": str(cid)})
    if conferido:
        linha.update({"contrato_principal_presente": "sim", "indice_reajuste": indice, "confidencialidade": conf,
                      "lgpd": lgpd, "vigencia_tipo": vig, "data_fim_vigencia": data,
                      "evidencias": "evidencia sintetica", "quem_conferiu": "conferente-teste",
                      "conferido_em": "2026-12-01"})
    linha.update(extra)
    return linha


def _analise(cid, *, idx=("ausente", None, ()), conf="ausente", lgpd="ausente", vig=("ausente", None, None),
             cobertura="completa", motivos_cobertura=(), evidencias=None, raw=None):
    st_i, val_i, mot_i = idx
    st_v, tipo_v, data_v = vig

    def campo(st, valor=None, motivos=()):
        return {"status": st, "valor": valor, "caminho": None, "documento": None, "pagina": None,
                "motivos": list(motivos)}

    resultado = {
        "reajuste": campo(st_i, val_i, mot_i), "confidencialidade": campo(conf), "lgpd": campo(lgpd),
        "vigencia": campo(st_v, data_v), "vigencia_tipo": tipo_v, "cobertura": cobertura,
        "motivos_cobertura": list(motivos_cobertura), "documentos": {},
    }
    return {
        "agreement_header_id": cid, "revisado_por_humano": 0,
        "status_indice": st_i, "status_confidencialidade": conf, "status_lgpd": lgpd, "status_vigencia": st_v,
        "vigencia_tipo": tipo_v, "data_fim_vigencia_pdf": data_v, "cobertura": cobertura,
        "motivos_cobertura": json.dumps(list(motivos_cobertura), ensure_ascii=False),
        "resultado_v2": json.dumps(resultado, ensure_ascii=False),
        "evidencias": json.dumps(evidencias if evidencias is not None else [], ensure_ascii=False),
        "raw_json": raw if raw is not None else json.dumps({"documentos": []}),
    }


def _inserir(con, tabela, linha: dict):
    colunas = list(linha)
    con.execute(f"INSERT INTO {tabela} ({', '.join(colunas)}) VALUES ({', '.join('?' for _ in colunas)})",
                [linha[c] for c in colunas])


def _banco(pasta: Path, contratos, analises=(), anexos=(), paginas=()) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "contratos.db"
    eng = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(eng)
    eng.dispose()
    con = sqlite3.connect(db)
    for c in contratos:
        base = {"agreement_number": str(c["agreement_header_id"]), "revision_number": 1, "origem": "contrato",
                "has_attachments": 1}
        _inserir(con, "contratos", {**base, **c})
    for tabela, linhas in (("anexos", anexos), ("analises", analises), ("paginas_anexo", paginas)):
        for linha in linhas:
            _inserir(con, tabela, linha)
    con.commit()
    con.close()
    return db


def _gabarito(pasta: Path, contratos, anexos=()) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    for nome, colunas, linhas in ((ARQUIVO_CONTRATOS, COLUNAS_CONTRATOS, contratos),
                                  (ARQUIVO_ANEXOS, COLUNAS_ANEXOS, anexos)):
        with open(pasta / nome, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=colunas, delimiter=";")
            w.writeheader()
            w.writerows(linhas)
    return pasta


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _estado_pasta(p: Path) -> dict:
    return {f.name: (f.stat().st_size, f.stat().st_mtime_ns) for f in sorted(p.iterdir())}


def _celulas(texto: str, cabecalho_inicial: str) -> list[str]:
    for linha in texto.splitlines():
        if linha.startswith(f"| {cabecalho_inicial} |"):
            return [c.strip() for c in linha.strip().strip("|").split("|")]
    raise AssertionError(f"linha '{cabecalho_inicial}' nao encontrada no relatorio")


def _dataset_40():
    gab, analises = [], []
    plano = (
        [(c, "IPCA", ("confirmado", "IPCA", ())) for c in range(1, 25)]
        + [(c, "IPCA", ("confirmado", "IGP-M", ())) for c in (25, 26)]
        + [(27, "nao_encontrado", ("confirmado", "IPCA", ()))]
        + [(c, "IPCA", ("ausente", None, ())) for c in (28, 29, 30)]
        + [(c, "nao_encontrado", ("ausente", None, ())) for c in (31, 32, 33, 34)]
        + [(35, "INPC", ("ausente", None, ()))]
        + [(c, "IPCA", ("indeterminado", None, ())) for c in (36, 37)]
        + [(38, "INCC", None)]
        + [(c, "sem_reajuste", ("confirmado", "sem_reajuste", ())) for c in (39, 40)]
    )
    assert len(plano) == 40
    for cid, verdade, previsto in plano:
        gab.append(_gab(cid, indice=verdade))
        if previsto is not None:
            analises.append(_analise(cid, idx=previsto))
    contratos = [{"agreement_header_id": c, "supplier": "fornecedor-sintetico"} for c in range(1, 41)]
    return contratos, gab, analises


def _metricas_do_indice(r):
    return r.campos["indice"]


@pytest.mark.parametrize("k, n", [(26, 29), (24, 24), (60, 60), (73, 74), (74, 74), (40, 40), (1, 1), (0, 5),
                                  (28, 29), (96, 100), (1, 2), (3, 7)])
def test_wilson_bate_com_oraculo_independente(k, n):
    assert av.wilson_inferior(k, n) == pytest.approx(_wilson_oraculo(k, n), abs=1e-12)


def test_wilson_nunca_passa_de_um_e_nao_fica_negativo():
    for n in range(1, 60):
        for k in range(0, n + 1):
            w = av.wilson_inferior(k, n)
            assert 0.0 <= w <= 1.0
            assert w <= k / n + 1e-12


def test_metricas_indice_40_contratos_contadas_a_mao(tmp_path):
    contratos, gab, analises = _dataset_40()
    db = _banco(tmp_path / "b", contratos, analises)
    pasta = _gabarito(tmp_path / "g", gab)
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    m = _metricas_do_indice(r)

    assert (m["n"], m["confirmados"], m["ausentes"], m["sem_resposta"]) == (40, 29, 8, 3)
    assert m["cobertura"] == pytest.approx(37 / 40)
    assert m["acuracia"] == pytest.approx(30 / 40)
    assert m["acuracia_respondidos"] == pytest.approx(30 / 37)
    assert m["precisao_confirmado"] == pytest.approx(26 / 29)
    assert m["wilson"] == pytest.approx(_wilson_oraculo(26, 29), abs=1e-12)
    assert m["positivos_verdade"] == 35
    assert m["tp"] == 28
    assert m["precisao_positivos"] == pytest.approx(28 / 29)
    assert m["recall_positivos"] == pytest.approx(28 / 35)
    assert m["falso_ausente"] == 4
    assert m["taxa_falso_ausente"] == pytest.approx(4 / 35)
    assert m["criterio"] is False
    assert m["matriz"]["IPCA"] == {"IPCA": 24, "IGP-M": 2, "nao_encontrado": 3, "sem_resposta": 2}
    assert m["matriz"]["nao_encontrado"] == {"IPCA": 1, "nao_encontrado": 4}
    assert m["matriz"]["INPC"] == {"nao_encontrado": 1}
    assert m["matriz"]["INCC"] == {"sem_resposta": 1}
    assert m["matriz"]["sem_reajuste"] == {"sem_reajuste": 2}


def test_relatorio_mostra_os_mesmos_numeros_da_conta(tmp_path):
    contratos, gab, analises = _dataset_40()
    db = _banco(tmp_path / "b", contratos, analises)
    pasta = _gabarito(tmp_path / "g", gab)
    texto = av.gerar_relatorio(av.avaliar(pasta, db, modo="armazenado", hoje=HOJE))
    cel = _celulas(texto, "Índice de reajuste")
    wilson = f"{_wilson_oraculo(26, 29):.4f}".replace(".", ",")
    assert cel[1:] == ["40", "92,5%", "75,0%", "81,1%", "89,7%", wilson, "96,6%", "80,0%",
                       "4 de 35 (11,4%)", "não passa"]
    assert "- Índice de reajuste: 4 de 35 (11,4%)" in texto


def _dataset_indice(linhas):
    contratos, gab, analises = [], [], []
    for cid, verdade, previsto in linhas:
        contratos.append({"agreement_header_id": cid, "supplier": "fornecedor-sintetico"})
        gab.append(_gab(cid, indice=verdade))
        if previsto is not None:
            analises.append(_analise(cid, idx=(previsto[0], previsto[1], ())))
    return contratos, gab, analises


def _porta(tmp_path, linhas):
    contratos, gab, analises = _dataset_indice(linhas)
    db = _banco(tmp_path / "b", contratos, analises)
    pasta = _gabarito(tmp_path / "g", gab)
    return av.avaliar(pasta, db, modo="armazenado", hoje=HOJE).campos["indice"]


def test_criterio_passa_so_com_74_acertos_limpos(tmp_path):
    assert _wilson_oraculo(74, 74) >= 0.95
    m = _porta(tmp_path / "um", [(c, "IPCA", ("confirmado", "IPCA")) for c in range(1, 75)])
    assert m["precisao_confirmado"] == 1.0 and m["falso_ausente"] == 0
    assert m["criterio"] is True


def test_criterio_precisao_ok_mas_wilson_abaixo_nao_passa(tmp_path):
    linhas = [(c, "IPCA", ("confirmado", "IPCA")) for c in range(1, 74)]
    linhas.append((74, "IPCA", ("confirmado", "IGP-M")))
    m = _porta(tmp_path / "dois", linhas)
    assert m["precisao_confirmado"] >= 0.98
    assert m["wilson"] < 0.95
    assert m["criterio"] is False


def test_criterio_um_falso_ausente_derruba_mesmo_com_wilson_ok(tmp_path):
    linhas = [(c, "IPCA", ("confirmado", "IPCA")) for c in range(1, 75)]
    linhas.append((75, "IPCA", ("ausente", None)))
    m = _porta(tmp_path / "tres", linhas)
    assert m["wilson"] >= 0.95 and m["precisao_confirmado"] == 1.0
    assert m["falso_ausente"] == 1
    assert m["criterio"] is False


def test_criterio_amostra_pequena_com_100_por_cento_nao_passa(tmp_path):
    m = _porta(tmp_path / "quatro", [(c, "IPCA", ("confirmado", "IPCA")) for c in range(1, 11)])
    assert round(m["wilson"], 4) == 0.7225
    assert m["criterio"] is False


def test_relatorio_sem_texto_em_todos_os_campos_textuais(tmp_path, capsys):
    sent = {k: f"SENT-{k.upper()}-88317" for k in (
        "fornecedor", "objeto", "bu", "arquivo", "texto_anexo", "texto_pagina", "resumo", "motivo", "motivo_cob",
        "trecho", "obs_gab", "evid_gab", "detalhe_gab", "conferente", "arquivo_gab", "obs_anexo")}
    contratos = [
        {"agreement_header_id": 501, "supplier": sent["fornecedor"], "description": sent["objeto"],
         "procurement_bu": sent["bu"]},
        {"agreement_header_id": 502, "supplier": "fornecedor-sintetico", "description": "objeto-sintetico"},
    ]
    analises = [
        _analise(501, idx=("confirmado", "INCC", (sent["motivo"],)),
                 evidencias=[{"caminho": "reajuste.achados[0]", "documento": "D1", "pagina": 1,
                              "verificada": False, "trecho": sent["trecho"]}],
                 cobertura="incompleta", motivos_cobertura=[sent["motivo_cob"]],
                 raw=json.dumps({"resumo": sent["resumo"], "documentos": [{"id": "D1", "tipo": "outro"}]})),
        _analise(502, idx=("indeterminado", None, (sent["motivo"],)), raw=json.dumps({"resumo": sent["resumo"]})),
    ]
    anexos = [
        {"attached_document_id": 1101, "agreement_header_id": 501, "download_status": "baixado",
         "texto_status": "ok", "texto_extraido": sent["texto_anexo"], "file_name": sent["arquivo"],
         "categoria": "principal", "versao_contrato": 1, "oracle_creation_date": "2027-01-01"},
    ]
    paginas = [{"attached_document_id": 1101, "numero": 1, "origem": "nativo", "texto": sent["texto_pagina"],
                "confianca_ocr": None, "caracteres": 10}]
    db = _banco(tmp_path / "b", contratos, analises, anexos, paginas)
    gab_contratos = [
        _gab(501, indice="IPCA", conf="ausente", lgpd="ausente", vig="nao_encontrada",
             observacao=sent["obs_gab"], evidencias=sent["evid_gab"], indice_detalhe=sent["detalhe_gab"],
             quem_conferiu=sent["conferente"]),
        _gab(502, indice="IPCA", conf="sim", lgpd="sim", vig="nao_encontrada", observacao=sent["obs_gab"],
             evidencias=sent["evid_gab"], quem_conferiu=sent["conferente"]),
    ]
    gab_anexos = [{
        "AttachedDocumentId": "1101", "Origem": "contrato", "ContratoId": "501", "Versao": "1", "Numero": "501",
        "categoria_oracle": "", "arquivo": sent["arquivo_gab"], "tipo_documento": "contrato",
        "data_documento": "", "legivel_para_humano": "sim", "observacao": sent["obs_anexo"],
    }]
    pasta = _gabarito(tmp_path / "g", gab_contratos, gab_anexos)
    saida = tmp_path / "rel.md"
    antes = _sha(db)
    assert main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(saida)]) == 0
    texto = saida.read_text(encoding="utf-8")
    saida_cli = capsys.readouterr()
    for valor in sent.values():
        assert valor not in texto, f"texto de contrato vazou no relatorio: {valor}"
        assert valor not in saida_cli.out and valor not in saida_cli.err
    assert "conferente-teste" not in texto
    assert "## Erros" in texto and "501" in texto
    assert _sha(db) == antes


def test_gabarito_invalido_nao_ecoa_o_valor_no_stderr(tmp_path, capsys):
    contratos = [{"agreement_header_id": 601, "supplier": "fornecedor-sintetico"}]
    db = _banco(tmp_path / "b", contratos)
    gab = [_gab(601, indice="SENT-DOMINIO-4471", data="SENT-DATA-4472", vig="data", evidencias="SENT-EVID-4473")]
    pasta = _gabarito(tmp_path / "g", gab)
    saida = tmp_path / "x.md"
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(saida)])
    err = capsys.readouterr()
    assert rc == 2
    assert not saida.exists()
    for valor in ("SENT-DOMINIO-4471", "SENT-DATA-4472", "SENT-EVID-4473"):
        assert valor not in err.err and valor not in err.out
    assert "Traceback" not in err.err


@pytest.mark.parametrize("modo", ["armazenado", "mock"])
def test_banco_nunca_escrito_em_nenhum_modo_offline(tmp_path, modo, monkeypatch):
    monkeypatch.setattr(_analisar_mod, "_chamar_cli", _proibido("CLI"))
    monkeypatch.setattr(_analisar_mod, "_chamar_api", _proibido("API"))
    contratos = [{"agreement_header_id": c, "supplier": "fornecedor-sintetico"} for c in (701, 702)]
    anexos = [{"attached_document_id": 7010 + c, "agreement_header_id": c, "download_status": "baixado",
               "texto_status": "ok", "texto_extraido": "Reajuste anual pelo IPCA. Vigencia ate 31/12/2028.",
               "file_name": "doc.pdf", "categoria": "principal", "versao_contrato": 1,
               "oracle_creation_date": "2027-01-01"} for c in (701, 702)]
    db = _banco(tmp_path / "b", contratos, [], anexos)
    gab = [_gab(701, indice="IPCA"), _gab(702, indice="IPCA")]
    pasta = _gabarito(tmp_path / "g", gab)
    antes_hash, antes_estado = _sha(db), _estado_pasta(db.parent)
    av.avaliar(pasta, db, modo=modo, hoje=HOJE)
    assert _sha(db) == antes_hash
    assert _estado_pasta(db.parent) == antes_estado


def _proibido(nome):
    def falha(*_a, **_k):
        raise AssertionError(f"o motor {nome} do Claude nao pode ser chamado na avaliacao offline")
    return falha


def test_modo_mock_usa_o_texto_do_banco_sem_claude(tmp_path, monkeypatch):
    monkeypatch.setattr(_analisar_mod, "_chamar_cli", _proibido("CLI"))
    monkeypatch.setattr(_analisar_mod, "_chamar_api", _proibido("API"))
    textos = {
        801: "Reajuste anual pelo IPCA, conforme clausula quarta.",
        802: "Reajuste anual pelo IGP-M, conforme clausula quarta.",
        803: "Objeto sem nenhuma clausula de reajuste escrita.",
    }
    contratos = [{"agreement_header_id": c, "supplier": "fornecedor-sintetico"} for c in textos]
    anexos = [{"attached_document_id": c * 10, "agreement_header_id": c, "download_status": "baixado",
               "texto_status": "ok", "texto_extraido": t, "file_name": "doc.pdf", "categoria": "principal",
               "versao_contrato": 1, "oracle_creation_date": "2027-01-01"} for c, t in textos.items()]
    db = _banco(tmp_path / "b", contratos, [], anexos)
    gab = [_gab(801, indice="IPCA"), _gab(802, indice="IPCA"), _gab(803, indice="nao_encontrado")]
    pasta = _gabarito(tmp_path / "g", gab)
    r = av.avaliar(pasta, db, modo="mock", hoje=HOJE)
    m = r.campos["indice"]
    assert m["n"] == 3
    assert m["confirmados"] == 2 and m["ausentes"] == 1
    assert m["acuracia"] == pytest.approx(2 / 3)
    assert m["matriz"]["IPCA"] == {"IPCA": 1, "IGP-M": 1}
    assert m["matriz"]["nao_encontrado"] == {"nao_encontrado": 1}


def test_modo_mock_ignora_o_env_de_ai_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_MODE", "cli")
    monkeypatch.setattr(_analisar_mod, "_chamar_cli", _proibido("CLI"))
    anexos = [{"attached_document_id": 9001, "agreement_header_id": 901, "download_status": "baixado",
               "texto_status": "ok", "texto_extraido": "Reajuste pelo IPCA.", "file_name": "d.pdf",
               "categoria": "principal", "versao_contrato": 1, "oracle_creation_date": "2027-01-01"}]
    db = _banco(tmp_path / "b", [{"agreement_header_id": 901, "supplier": "fornecedor-sintetico"}], [], anexos)
    pasta = _gabarito(tmp_path / "g", [_gab(901, indice="IPCA")])
    r = av.avaliar(pasta, db, modo="mock", hoje=HOJE)
    assert r.campos["indice"]["n"] == 1


def test_modo_real_com_flag_chama_a_ia_uma_vez_por_contrato_e_nao_grava(tmp_path, monkeypatch, capsys):
    chamadas = []

    def espiao(contrato, anexos):
        chamadas.append(contrato["agreement_header_id"])
        return {"ia_chamada": False}

    monkeypatch.setattr(av, "analisar_contrato", espiao)
    contratos = [{"agreement_header_id": c, "supplier": "fornecedor-sintetico"} for c in (1001, 1002)]
    anexos = [{"attached_document_id": c * 10, "agreement_header_id": c, "download_status": "baixado",
               "texto_status": "ok", "texto_extraido": "IPCA", "file_name": "d.pdf", "categoria": "principal",
               "versao_contrato": 1, "oracle_creation_date": "2027-01-01"} for c in (1001, 1002)]
    db = _banco(tmp_path / "b", contratos, [], anexos)
    pasta = _gabarito(tmp_path / "g", [_gab(1001), _gab(1002)])
    antes = _sha(db)
    saida = tmp_path / "real.md"
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--modo", "real", "--confirmo-uso-ia",
               "--saida", str(saida)])
    assert rc == 0
    assert sorted(chamadas) == [1001, 1002]
    assert _sha(db) == antes
    texto = saida.read_text(encoding="utf-8")
    assert "Modo: real" in texto and "Contratos sem análise utilizável: 2" in texto


def test_modo_real_sem_flag_nao_chama_ia_nem_cria_arquivo(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(av, "analisar_contrato", _proibido("analisar_contrato"))
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1, "supplier": "fornecedor-sintetico"}])
    pasta = _gabarito(tmp_path / "g", [_gab(1)])
    saida = tmp_path / "sem.md"
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--modo", "real", "--saida", str(saida)])
    assert rc == 2
    assert not saida.exists()
    assert "--confirmo-uso-ia" in capsys.readouterr().err


def test_saida_igual_ao_banco_e_recusada(tmp_path, capsys):
    pasta, db = _gabarito(tmp_path / "g", [_gab(1)]), _banco(tmp_path / "b", [{"agreement_header_id": 1,
                                                                             "supplier": "x"}])
    antes = _sha(db)
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(db)])
    assert rc == 2
    assert _sha(db) == antes
    assert "banco" in capsys.readouterr().err


def test_saida_e_pasta_e_recusada(tmp_path, capsys):
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1, "supplier": "x"}])
    pasta = _gabarito(tmp_path / "g", [_gab(1)])
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(tmp_path)])
    assert rc == 2
    assert "pasta" in capsys.readouterr().err


@pytest.mark.parametrize("valor", ["150", "-1", "abc"])
def test_ocr_minimo_fora_da_faixa_codigo_2(tmp_path, capsys, valor):
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1, "supplier": "x"}])
    pasta = _gabarito(tmp_path / "g", [_gab(1)])
    saida = tmp_path / "o.md"
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(saida), "--ocr-minimo", valor])
    assert rc == 2
    assert not saida.exists()
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and "Traceback" not in err[0]


def test_gabarito_so_com_pendentes_nao_quebra(tmp_path):
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1, "supplier": "x"}])
    pasta = _gabarito(tmp_path / "g", [_gab(1, conferido=False)])
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    assert all(r.campos[c]["n"] == 0 for c in av.CAMPOS)
    texto = av.gerar_relatorio(r)
    assert "n/d" in texto and "Nenhum erro nem resposta ausente." in texto


def test_linha_pendente_nao_entra_nas_metricas(tmp_path):
    contratos = [{"agreement_header_id": c, "supplier": "x"} for c in (1, 2, 3)]
    analises = [_analise(1, idx=("confirmado", "IPCA", ())), _analise(2, idx=("ausente", None, ()))]
    db = _banco(tmp_path / "b", contratos, analises)
    pasta = _gabarito(tmp_path / "g", [_gab(1, indice="IPCA"), _gab(2, indice="nao_encontrado"),
                                       _gab(3, conferido=False)])
    m = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE).campos["indice"]
    assert m["n"] == 2 and m["acuracia"] == 1.0


def test_nome_nao_sobrescreve_e_continua_a_contagem(tmp_path):
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1, "supplier": "x"}])
    pasta = _gabarito(tmp_path / "g", [_gab(1)])
    base = tmp_path / "rel" / "a.md"
    base.parent.mkdir()
    base.write_text("ORIGINAL", encoding="utf-8")
    (tmp_path / "rel" / "a-2.md").write_text("JA-EXISTE", encoding="utf-8")
    assert main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(base)]) == 0
    assert base.read_text(encoding="utf-8") == "ORIGINAL"
    assert (tmp_path / "rel" / "a-2.md").read_text(encoding="utf-8") == "JA-EXISTE"
    assert (tmp_path / "rel" / "a-3.md").is_file()


def test_evidencia_nao_verificada_de_outro_campo_nao_vira_causa_do_indice(tmp_path):
    analise = _analise(1101, idx=("confirmado", "INCC", ()),
                       evidencias=[{"caminho": "lgpd.achados[0]", "documento": "D1", "pagina": 1,
                                    "verificada": False}])
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1101, "supplier": "x"}], [analise])
    pasta = _gabarito(tmp_path / "g", [_gab(1101, indice="IPCA")])
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    assert [(e.campo, e.causa) for e in r.erros if e.campo == "indice"] == [("indice", "ia")]


def test_cobertura_incompleta_vence_a_regra(tmp_path):
    analise = _analise(1201, idx=("conflito", None, ("documentos contraditórios",)), cobertura="incompleta",
                       motivos_cobertura=["1 documento não lido"])
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1201, "supplier": "x"}], [analise])
    pasta = _gabarito(tmp_path / "g", [_gab(1201, indice="IPCA")])
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    assert [e.causa for e in r.erros if e.campo == "indice"] == ["leitura"]


def test_conflito_com_cobertura_completa_sem_evidencia_e_regra(tmp_path):
    analise = _analise(1202, idx=("conflito", None, ("documentos contraditórios (D1, D2)",)))
    db = _banco(tmp_path / "b", [{"agreement_header_id": 1202, "supplier": "x"}], [analise])
    pasta = _gabarito(tmp_path / "g", [_gab(1202, indice="IPCA")])
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    assert [e.causa for e in r.erros if e.campo == "indice"] == ["regra"]


def test_vigencia_indeterminada_com_ausente_e_falso_ausente(tmp_path):
    analises = [_analise(1301, vig=("ausente", None, None)), _analise(1302, vig=("ausente", None, None))]
    db = _banco(tmp_path / "b", [{"agreement_header_id": c, "supplier": "x"} for c in (1301, 1302)], analises)
    gab = [_gab(1301, vig="indeterminada"), _gab(1302, vig="nao_encontrada")]
    pasta = _gabarito(tmp_path / "g", gab)
    m = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE).campos["vigencia"]
    assert m["positivos_verdade"] == 1 and m["falso_ausente"] == 1


@pytest.mark.parametrize("nome, documentos_mapa, raw", [
    ("id_lista", {"D1": 11}, json.dumps({"documentos": [{"id": ["D1"], "tipo": "contrato"}]})),
    ("mapa_texto", {"D1": "abc"}, json.dumps({"documentos": [{"id": "D1", "tipo": "contrato"}]})),
])
def test_linha_corrompida_nao_derruba_a_avaliacao(tmp_path, nome, documentos_mapa, raw):
    analise = _analise(31, idx=("confirmado", "IPCA", ()), raw=raw)
    analise["resultado_v2"] = json.dumps({"reajuste": {"status": "confirmado", "valor": "IPCA", "motivos": []},
                                          "documentos": documentos_mapa})
    db = _banco(tmp_path / "b", [{"agreement_header_id": 31, "supplier": "x"}], [analise])
    pasta = _gabarito(tmp_path / "g", [_gab(31, indice="IPCA")])
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    assert r.campos["indice"]["n"] == 1 and r.campos["indice"]["confirmados"] == 1
    assert r.documentos["avaliados"] == 0
