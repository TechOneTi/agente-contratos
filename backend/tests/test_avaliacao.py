import csv
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.ai.consolidacao import DocInfo, consolidar
from app.ai.esquema import RespostaV2
from app.avaliacao import avaliar as av
from app.avaliacao.__main__ import main
from app.avaliacao.avaliar import ErroAvaliacao, Par, Previsao, prever, registro_de_analise
from app.avaliacao.gabarito import ARQUIVO_ANEXOS, ARQUIVO_CONTRATOS, COLUNAS_ANEXOS, COLUNAS_CONTRATOS
from app.models import Base

HOJE = date(2026, 12, 18)
SENTINELA_OBS = "OBSERVACAO-SENTINELA-71"
SENTINELA_TRECHO = "TRECHO-SENTINELA-72"
SENTINELA_RESUMO = "RESUMO-SENTINELA-73"
SENTINELA_ARQUIVO = "ARQUIVO-SENTINELA-74.pdf"
SENTINELA_FORNECEDOR = "FORNECEDOR-SENTINELA-75"
SENTINELA_OBJETO = "OBJETO-SENTINELA-76"


def _campo(status, valor=None, motivos=()):
    return {"status": status, "valor": valor, "caminho": None, "documento": None, "pagina": None,
            "motivos": list(motivos)}


def _analise(cid, *, idx=("ausente", None, ()), conf="ausente", lgpd="ausente", vig=("ausente", None, None),
             cobertura="completa", motivos_cobertura=(), evidencias=None, documentos=None, raw_documentos=None):
    st_idx, valor_idx, motivos_idx = idx
    st_vig, tipo_vig, data_vig = vig
    resultado = {
        "reajuste": _campo(st_idx, valor_idx, motivos_idx),
        "confidencialidade": _campo(conf, "sim" if conf == "confirmado" else None),
        "lgpd": _campo(lgpd, "sim" if lgpd == "confirmado" else None),
        "vigencia": _campo(st_vig, data_vig if st_vig == "confirmado" else None),
        "vigencia_tipo": tipo_vig,
        "cobertura": cobertura,
        "motivos_cobertura": list(motivos_cobertura),
        "documentos": documentos or {},
    }
    if evidencias is None:
        evidencias = [{"caminho": "reajuste.achados[0]", "documento": "D1", "pagina": 2, "verificada": True,
                       "trecho": SENTINELA_TRECHO}]
    return {
        "agreement_header_id": cid, "revisado_por_humano": 0,
        "status_indice": st_idx, "status_confidencialidade": conf, "status_lgpd": lgpd, "status_vigencia": st_vig,
        "vigencia_tipo": tipo_vig, "data_fim_vigencia_pdf": data_vig, "cobertura": cobertura,
        "motivos_cobertura": json.dumps(list(motivos_cobertura), ensure_ascii=False),
        "resultado_v2": json.dumps(resultado, ensure_ascii=False),
        "evidencias": json.dumps(evidencias, ensure_ascii=False),
        "raw_json": json.dumps({"documentos": raw_documentos or []}, ensure_ascii=False),
    }


def _linha_gabarito(cid, indice, conf, lgpd, vig, data=None, versao=1):
    return {
        "Origem": "contrato", "ContratoId": str(cid), "Versao": str(versao), "Numero": str(cid),
        "contrato_principal_presente": "sim", "indice_reajuste": indice, "indice_detalhe": "", "periodicidade": "",
        "confidencialidade": conf, "lgpd": lgpd, "vigencia_tipo": vig, "data_fim_vigencia": data or "",
        "evidencias": SENTINELA_TRECHO, "quem_conferiu": "conferente-teste", "conferido_em": "2026-12-01",
        "observacao": "",
    }


def _linha_anexo_gabarito(aid, cid, tipo, versao=1):
    return {
        "AttachedDocumentId": str(aid), "Origem": "contrato", "ContratoId": str(cid), "Versao": str(versao),
        "Numero": str(cid), "categoria_oracle": "", "arquivo": "", "tipo_documento": tipo,
        "data_documento": "", "legivel_para_humano": "sim", "observacao": "",
    }


def _inserir(con, tabela, linha: dict):
    colunas = list(linha)
    sql = f"INSERT INTO {tabela} ({', '.join(colunas)}) VALUES ({', '.join('?' for _ in colunas)})"
    con.execute(sql, [linha[c] for c in colunas])


def _banco(pasta: Path, contratos, analises=(), anexos=(), paginas=()) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "contratos.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    engine.dispose()
    con = sqlite3.connect(db)
    for cid, numero in contratos:
        _inserir(con, "contratos", {"agreement_header_id": cid, "agreement_number": str(numero),
                                    "revision_number": 1, "origem": "contrato", "has_attachments": 1})
    for a in anexos:
        _inserir(con, "anexos", a)
    for a in analises:
        _inserir(con, "analises", a)
    for p in paginas:
        _inserir(con, "paginas_anexo", p)
    con.commit()
    con.close()
    return db


def _gabarito(pasta: Path, contratos, anexos=()) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    for nome, colunas, linhas in ((ARQUIVO_CONTRATOS, COLUNAS_CONTRATOS, contratos),
                                  (ARQUIVO_ANEXOS, COLUNAS_ANEXOS, anexos)):
        with open(pasta / nome, "w", encoding="utf-8", newline="") as f:
            escritor = csv.DictWriter(f, fieldnames=colunas, delimiter=";")
            escritor.writeheader()
            escritor.writerows(linhas)
    return pasta


def _sha(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


CASOS = [
    (101, ("IPCA", "sim", "sim", "data", "2027-12-31"),
     (("confirmado", "IPCA", ()), "confirmado", "confirmado", ("confirmado", "data_fim", "2027-12-31"))),
    (102, ("IPCA", "sim", "sim", "data", "2028-06-30"),
     (("confirmado", "IPCA", ()), "confirmado", "confirmado", ("confirmado", "data_fim", "2028-06-01"))),
    (103, ("IGP-M", "sim", "sim", "indeterminada", None),
     (("confirmado", "IPCA", ()), "ausente", "ausente", ("confirmado", "indeterminada", None))),
    (104, ("INPC", "ausente", "ausente", "renovacao_automatica", None),
     (("ausente", None, ()), "ausente", "ausente", ("confirmado", "renovacao_automatica", None))),
    (105, ("nao_encontrado", "sim", "sim", "data", "2026-05-31"),
     (("ausente", None, ()), "indeterminado", "indeterminado", ("ausente", None, None))),
    (106, ("IPCA", "ausente", "ausente", "nao_encontrada", None),
     (("indeterminado", None, ()), "confirmado", "confirmado", ("ausente", None, None))),
    (107, ("sem_reajuste", "indeterminado", "indeterminado", "renovacao_automatica", None),
     (("confirmado", "sem_reajuste", ()), "confirmado", "confirmado", ("confirmado", "data_fim", "2029-01-01"))),
    (108, ("outro", "sim", "sim", "data", "2029-01-31"),
     (("confirmado", "IPCA-E", ()), "conflito", "conflito", ("confirmado", "prazo_meses", "2029-01-31"))),
    (109, ("nao_encontrado", "ausente", "ausente", "indeterminada", None),
     (("confirmado", "IPCA", ()), "ausente", "ausente", ("conflito", None, None))),
    (110, ("IGP-M", "sim", "sim", "nao_encontrada", None),
     (("conflito", None, ()), "confirmado", "ausente", ("confirmado", "data_fim", "2027-01-01"))),
    (111, ("IPCA", "ausente", "ausente", "data", "2030-12-31"),
     (("confirmado", "INCC", ()), "confirmado", "confirmado", ("indeterminado", None, None))),
    (112, ("IPCA", "sim", "sim", "nao_encontrada", None), None),
]


def _montar_caso_principal(tmp_path: Path, casos=CASOS):
    contratos_g, analises = [], []
    for cid, (indice, conf, lgpd, vig, data), previsto in casos:
        contratos_g.append(_linha_gabarito(cid, indice, conf, lgpd, vig, data))
        if previsto is None:
            continue
        (st_i, val_i, mot_i), st_c, st_l, (st_v, tipo_v, data_v) = previsto
        analises.append(_analise(cid, idx=(st_i, val_i, mot_i), conf=st_c, lgpd=st_l,
                                 vig=(st_v, tipo_v, data_v)))
    db = _banco(tmp_path / "banco", [(cid, cid) for cid, *_ in casos], analises)
    pasta = _gabarito(tmp_path / "gabarito", contratos_g)
    return pasta, db


def _reg(**campos):
    return registro_de_analise(_analise(1, **campos))


@pytest.mark.parametrize("k, n, esperado", [(10, 10, 0.7225), (95, 100, 0.8882), (0, 10, 0.0),
                                            (30, 30, 0.8865), (49, 50, 0.8950)])
def test_wilson_valores_de_referencia(k, n, esperado):
    assert round(av.wilson_inferior(k, n), 4) == pytest.approx(esperado, abs=1e-4)


def test_wilson_sem_confirmados_e_n_d():
    assert av.wilson_inferior(0, 0) is None


def test_metricas_calculadas_a_mao(tmp_path):
    pasta, db = _montar_caso_principal(tmp_path)
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    indice, conf, lgpd, vig = (r.campos[c] for c in ("indice", "confidencialidade", "lgpd", "vigencia"))

    assert (indice["n"], indice["confirmados"], indice["ausentes"], indice["sem_resposta"]) == (12, 7, 2, 3)
    assert indice["cobertura"] == pytest.approx(9 / 12)
    assert indice["acuracia"] == pytest.approx(5 / 12)
    assert indice["acuracia_respondidos"] == pytest.approx(5 / 9)
    assert indice["precisao_confirmado"] == pytest.approx(4 / 7)
    assert indice["wilson"] == pytest.approx(0.2505, abs=1e-4)
    assert indice["positivos_verdade"] == 10 and indice["tp"] == 6
    assert indice["precisao_positivos"] == pytest.approx(6 / 7)
    assert indice["recall_positivos"] == pytest.approx(6 / 10)
    assert indice["falso_ausente"] == 1 and indice["taxa_falso_ausente"] == pytest.approx(1 / 10)
    assert indice["criterio"] is False

    assert (conf["n"], conf["confirmados"], conf["ausentes"], conf["sem_resposta"]) == (11, 5, 3, 3)
    assert conf["cobertura"] == pytest.approx(8 / 11)
    assert conf["acuracia"] == pytest.approx(5 / 11)
    assert conf["acuracia_respondidos"] == pytest.approx(5 / 8)
    assert conf["precisao_confirmado"] == pytest.approx(3 / 5)
    assert conf["wilson"] == pytest.approx(0.2307, abs=1e-4)
    assert conf["positivos_verdade"] == 7 and conf["tp"] == 3
    assert conf["recall_positivos"] == pytest.approx(3 / 7)
    assert conf["falso_ausente"] == 1 and conf["taxa_falso_ausente"] == pytest.approx(1 / 7)
    assert r.indeterminados["confidencialidade"] == 1

    assert (lgpd["n"], lgpd["confirmados"], lgpd["ausentes"], lgpd["sem_resposta"]) == (11, 4, 4, 3)
    assert lgpd["cobertura"] == pytest.approx(8 / 11)
    assert lgpd["acuracia"] == pytest.approx(4 / 11)
    assert lgpd["acuracia_respondidos"] == pytest.approx(4 / 8)
    assert lgpd["precisao_confirmado"] == pytest.approx(2 / 4)
    assert lgpd["wilson"] == pytest.approx(0.1500, abs=1e-4)
    assert lgpd["positivos_verdade"] == 7 and lgpd["tp"] == 2
    assert lgpd["precisao_positivos"] == pytest.approx(2 / 4)
    assert lgpd["recall_positivos"] == pytest.approx(2 / 7)
    assert lgpd["falso_ausente"] == 2 and lgpd["taxa_falso_ausente"] == pytest.approx(2 / 7)
    assert r.indeterminados["lgpd"] == 1

    assert (vig["n"], vig["confirmados"], vig["ausentes"], vig["sem_resposta"]) == (12, 7, 2, 3)
    assert vig["cobertura"] == pytest.approx(9 / 12)
    assert vig["acuracia"] == pytest.approx(5 / 12)
    assert vig["acuracia_respondidos"] == pytest.approx(5 / 9)
    assert vig["precisao_confirmado"] == pytest.approx(4 / 7)
    assert vig["wilson"] == pytest.approx(0.2505, abs=1e-4)
    assert vig["positivos_verdade"] == 9 and vig["tp"] == 6
    assert vig["recall_positivos"] == pytest.approx(6 / 9)
    assert vig["falso_ausente"] == 1 and vig["taxa_falso_ausente"] == pytest.approx(1 / 9)

    matriz = indice["matriz"]
    assert matriz["IPCA"] == {"IPCA": 2, "INCC": 1, "sem_resposta": 2}
    assert matriz["nao_encontrado"] == {"nao_encontrado": 1, "IPCA": 1}
    assert matriz["INPC"] == {"nao_encontrado": 1}


def test_metricas_criterio_so_passa_com_amostra_e_sem_falso_ausente():
    pares = [Par("IPCA", "IPCA", "confirmado", True, True) for _ in range(100)]
    m = av.calcular_metricas(pares)
    assert m["precisao_confirmado"] == 1.0 and m["wilson"] > 0.95 and m["falso_ausente"] == 0
    assert m["criterio"] is True
    pares.append(Par("IPCA", "nao_encontrado", "ausente", False, True))
    assert av.calcular_metricas(pares)["criterio"] is False


def test_metricas_sem_confirmados_mostram_nd():
    m = av.calcular_metricas([Par("IPCA", "sem_resposta", "sem_resposta", False, True)])
    assert m["precisao_confirmado"] is None and m["wilson"] is None and m["precisao_positivos"] is None
    assert m["criterio"] is False


@pytest.mark.parametrize("campo, reg_args, previsto", [
    ("indice", dict(idx=("confirmado", "IPCA", ())), ("IPCA", "confirmado")),
    ("indice", dict(idx=("confirmado", "IPCA-E", ())), ("outro", "confirmado")),
    ("indice", dict(idx=("confirmado", "percentual_fixo", ())), ("outro", "confirmado")),
    ("indice", dict(idx=("confirmado", "sem_reajuste", ())), ("sem_reajuste", "confirmado")),
    ("indice", dict(idx=("ausente", None, ())), ("nao_encontrado", "ausente")),
    ("indice", dict(idx=("indeterminado", None, ())), ("sem_resposta", "sem_resposta")),
    ("indice", dict(idx=("conflito", None, ())), ("sem_resposta", "sem_resposta")),
    ("confidencialidade", dict(conf="confirmado"), ("sim", "confirmado")),
    ("confidencialidade", dict(conf="ausente"), ("ausente", "ausente")),
    ("confidencialidade", dict(conf="indeterminado"), ("sem_resposta", "sem_resposta")),
    ("confidencialidade", dict(conf="conflito"), ("sem_resposta", "sem_resposta")),
    ("lgpd", dict(lgpd="confirmado"), ("sim", "confirmado")),
    ("lgpd", dict(lgpd="ausente"), ("ausente", "ausente")),
    ("lgpd", dict(lgpd="indeterminado"), ("sem_resposta", "sem_resposta")),
    ("lgpd", dict(lgpd="conflito"), ("sem_resposta", "sem_resposta")),
    ("vigencia", dict(vig=("confirmado", "data_fim", "2027-03-31")), ("data", "confirmado")),
    ("vigencia", dict(vig=("confirmado", "prazo_meses", "2027-03-31")), ("data", "confirmado")),
    ("vigencia", dict(vig=("confirmado", "indeterminada", None)), ("indeterminada", "confirmado")),
    ("vigencia", dict(vig=("confirmado", "renovacao_automatica", None)), ("renovacao_automatica", "confirmado")),
    ("vigencia", dict(vig=("ausente", None, None)), ("nao_encontrada", "ausente")),
    ("vigencia", dict(vig=("indeterminado", None, None)), ("sem_resposta", "sem_resposta")),
    ("vigencia", dict(vig=("conflito", None, None)), ("sem_resposta", "sem_resposta")),
])
def test_mapeamento_dos_status(campo, reg_args, previsto):
    p = prever(campo, _reg(**reg_args))
    assert (p.rotulo, p.status) == previsto


def test_mapeamento_sem_analise_e_sem_resposta():
    for campo in ("indice", "confidencialidade", "lgpd", "vigencia"):
        assert prever(campo, None) == Previsao("sem_resposta", "sem_resposta")


def test_registro_de_analise_antiga_sem_colunas_de_status_e_sem_analise():
    antiga = _analise(1)
    antiga["status_lgpd"] = None
    assert registro_de_analise(antiga) is None
    assert registro_de_analise({**_analise(1), "resultado_v2": "{isto não é json"}) is None


def test_vigencia_tipo_e_data():
    confirmado = _reg(vig=("confirmado", "data_fim", "2027-12-31"))
    assert av.acertou("vigencia", "data", date(2027, 12, 31), prever("vigencia", confirmado)) is True
    assert av.acertou("vigencia", "data", date(2028, 1, 1), prever("vigencia", confirmado)) is False

    sem_data = _reg(vig=("confirmado", "indeterminada", None))
    assert av.acertou("vigencia", "indeterminada", None, prever("vigencia", sem_data)) is True
    renov = _reg(vig=("confirmado", "renovacao_automatica", None))
    assert av.acertou("vigencia", "renovacao_automatica", None, prever("vigencia", renov)) is True
    assert av.acertou("vigencia", "data", date(2027, 12, 31), prever("vigencia", renov)) is False
    assert av.acertou("vigencia", "data", date(2027, 12, 31), prever("vigencia", sem_data)) is False
    sem_data_prevista = _reg(vig=("confirmado", "data_fim", None))
    assert av.acertou("vigencia", "data", date(2027, 12, 31), prever("vigencia", sem_data_prevista)) is False


def test_falso_ausente_em_destaque(tmp_path):
    pasta, db = _montar_caso_principal(tmp_path)
    texto = av.gerar_relatorio(av.avaliar(pasta, db, modo="armazenado", hoje=HOJE))
    assert "## Falso ausente" in texto
    secao = texto.split("## Falso ausente", 1)[1].split("\n## ", 1)[0]
    assert "Índice de reajuste: 1 de 10" in secao
    assert "Vigência: 1 de 9" in secao
    assert "Confidencialidade: 1 de 7" in secao
    assert "LGPD: 2 de 7" in secao


def test_causas_dos_erros(tmp_path):
    casos = [
        (201, ("IPCA", "ausente", "ausente", "nao_encontrada", None), None),
        (202, ("IPCA", "ausente", "ausente", "nao_encontrada", None),
         (("indeterminado", None, ()), "ausente", "ausente", ("ausente", None, None))),
        (203, ("IPCA", "ausente", "ausente", "nao_encontrada", None),
         (("confirmado", "IGP-M", ()), "ausente", "ausente", ("ausente", None, None))),
        (204, ("IPCA", "ausente", "ausente", "nao_encontrada", None),
         (("conflito", None, ("documentos contraditórios (D1, D2)",)), "ausente", "ausente", ("ausente", None, None))),
        (205, ("IPCA", "ausente", "ausente", "nao_encontrada", None),
         (("confirmado", "INCC", ()), "ausente", "ausente", ("ausente", None, None))),
        (206, ("IPCA", "ausente", "ausente", "nao_encontrada", None),
         (("conflito", None, ("evidência não conferida no texto (D1 p.2)",)), "ausente", "ausente",
          ("ausente", None, None))),
    ]
    contratos_g, analises = [], []
    for cid, (indice, conf, lgpd, vig, data), previsto in casos:
        contratos_g.append(_linha_gabarito(cid, indice, conf, lgpd, vig, data))
        if previsto is None:
            continue
        (st_i, val_i, mot_i), st_c, st_l, (st_v, tipo_v, data_v) = previsto
        evid = ([{"caminho": "reajuste.achados[0]", "documento": "D1", "pagina": 2, "verificada": False}]
                if cid == 203 else None)
        analises.append(_analise(cid, idx=(st_i, val_i, mot_i), conf=st_c, lgpd=st_l, vig=(st_v, tipo_v, data_v),
                                 cobertura="incompleta" if cid == 202 else "completa",
                                 motivos_cobertura=["1 documento não lido"] if cid == 202 else (),
                                 evidencias=evid))
    db = _banco(tmp_path / "b", [(c, c) for c, *_ in casos], analises)
    pasta = _gabarito(tmp_path / "g", contratos_g)
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)

    causa_do_indice = {e.contrato_id: e.causa for e in r.erros if e.campo == "indice"}
    assert causa_do_indice == {201: "sem_analise", 202: "leitura", 203: "evidencia", 204: "regra", 205: "ia",
                               206: "evidencia"}
    assert Counter(e.causa for e in r.erros) == Counter({"sem_analise": 4, "leitura": 1, "evidencia": 2,
                                                         "regra": 1, "ia": 1})
    assert {e.contrato_id for e in r.erros if e.campo != "indice"} == {201}
    for e in r.erros:
        assert isinstance(e.contrato_id, int) and e.causa in av.CAUSAS
    assert all(e.previsao in ("IPCA", "IGP-M", "INCC", "sem_resposta", "nao_encontrado") for e in r.erros
               if e.campo == "indice")


def test_classificacao_de_documentos(tmp_path):
    analises = [
        _analise(301, raw_documentos=[{"id": "D1", "tipo": "contrato"}, {"id": "D2", "tipo": "aditivo"}],
                 documentos={"D1": 11, "D2": 12}),
        _analise(302),
    ]
    anexos = [
        {"attached_document_id": aid, "agreement_header_id": cid, "download_status": "baixado", "file_name": None}
        for aid, cid in ((11, 301), (12, 301), (13, 301), (21, 302), (31, 303))
    ]
    db = _banco(tmp_path / "b", [(301, 301), (302, 302), (303, 303)], analises, anexos)
    gab_anexos = [
        _linha_anexo_gabarito(11, 301, "contrato"),
        _linha_anexo_gabarito(12, 301, "distrato"),
        _linha_anexo_gabarito(13, 301, "contrato"),
        _linha_anexo_gabarito(21, 302, "contrato"),
        _linha_anexo_gabarito(31, 303, "contrato"),
    ]
    contratos_g = [_linha_gabarito(c, "IPCA", "ausente", "ausente", "nao_encontrada") for c in (301, 302, 303)]
    pasta = _gabarito(tmp_path / "g", contratos_g, gab_anexos)
    r = av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    assert r.documentos == {"conferidos": 5, "avaliados": 2, "certos": 1, "sem_previsao": 3,
                            "acuracia": pytest.approx(1 / 2)}


def test_estatistica_de_leitura(tmp_path):
    anexos = [
        {"attached_document_id": 11, "agreement_header_id": 401, "download_status": "baixado", "texto_status": "ok",
         "file_name": None},
        {"attached_document_id": 12, "agreement_header_id": 401, "download_status": "baixado",
         "texto_status": "nao_suportado", "file_name": None},
    ]
    paginas = [
        {"attached_document_id": 11, "numero": 1, "origem": "nativo", "texto": "t", "confianca_ocr": None,
         "caracteres": 1},
        {"attached_document_id": 11, "numero": 2, "origem": "ocr", "texto": "t", "confianca_ocr": 65.0,
         "caracteres": 1},
        {"attached_document_id": 11, "numero": 3, "origem": "ocr", "texto": "t", "confianca_ocr": 90.0,
         "caracteres": 1},
    ]
    db = _banco(tmp_path / "b", [(401, 401)], [], anexos, paginas)
    pasta = _gabarito(tmp_path / "g", [_linha_gabarito(401, "IPCA", "ausente", "ausente", "nao_encontrada")],
                      [_linha_anexo_gabarito(11, 401, "contrato")])
    r = av.avaliar(pasta, db, modo="armazenado", ocr_minimo=70, hoje=HOJE)
    assert r.leitura["paginas"] == 3 and r.leitura["paginas_ocr"] == 2
    assert r.leitura["confianca_media"] == pytest.approx(77.5)
    assert r.leitura["paginas_abaixo_minimo"] == 1 and r.leitura["ocr_minimo"] == 70
    assert r.leitura["baixados"] == 2 and r.leitura["nao_lidos_por_status"] == {"nao_suportado": 1}


def test_relatorio_sem_texto_de_contrato(tmp_path):
    anexos = [{"attached_document_id": 11, "agreement_header_id": 501, "download_status": "baixado",
               "texto_status": "ok", "file_name": SENTINELA_ARQUIVO}]
    analise = _analise(501, idx=("confirmado", "IPCA", ()),
                       evidencias=[{"caminho": "reajuste.achados[0]", "documento": "D1", "pagina": 2,
                                    "verificada": False, "trecho": SENTINELA_TRECHO}])
    analise["raw_json"] = json.dumps({"resumo": SENTINELA_RESUMO, "documentos": []}, ensure_ascii=False)
    db = _banco(tmp_path / "b", [(501, 501)], [analise], anexos)
    con = sqlite3.connect(db)
    con.execute("UPDATE contratos SET supplier = ?, description = ? WHERE agreement_header_id = 501",
                (SENTINELA_FORNECEDOR, SENTINELA_OBJETO))
    con.commit()
    con.close()
    gab = _linha_gabarito(501, "IGP-M", "ausente", "ausente", "nao_encontrada")
    gab["observacao"] = SENTINELA_OBS
    pasta = _gabarito(tmp_path / "g", [gab], [_linha_anexo_gabarito(11, 501, "contrato")])
    texto = av.gerar_relatorio(av.avaliar(pasta, db, modo="armazenado", hoje=HOJE))
    for sentinela in (SENTINELA_OBS, SENTINELA_TRECHO, SENTINELA_RESUMO, SENTINELA_ARQUIVO, SENTINELA_FORNECEDOR,
                      SENTINELA_OBJETO, "conferente-teste"):
        assert sentinela not in texto
    assert "501" in texto


def test_para_dict_tem_documentos_sem_trecho():
    resp = RespostaV2.model_validate({
        "documentos": [{"id": "D1", "tipo": "contrato", "data_documento": None, "numero_aditivo": None}],
        "reajuste": {"achados": [{"indice": "IPCA", "papel": "principal", "periodicidade": "anual",
                                  "documento": "D1", "pagina": 2, "trecho": "TRECHO-DO-CONTRATO-SECRETO"}],
                     "sem_reajuste": None},
        "confidencialidade": {"achados": []}, "lgpd": {"achados": []}, "vigencia": {"achados": []},
        "resumo": "resumo do contrato", "confianca": "alta", "observacoes": None,
    })
    docs = {"D1": DocInfo(rotulo="D1", attached_document_id=11, categoria="principal", versao_contrato=1,
                          data_anexo=None, texto_status="ok", situacao="enviado", principal_atual=True)}
    evid = [{"caminho": "reajuste.achados[0]", "documento": "D1", "pagina": 2, "verificada": True,
             "documento_encontrado": "D1", "paginas_encontradas": [2]}]
    cons = consolidar(resp, evid, docs, [], None)
    dados = cons.para_dict()
    assert dados["documentos"] == {"D1": 11}
    assert "TRECHO-DO-CONTRATO-SECRETO" not in json.dumps(dados, ensure_ascii=False)


def test_cli_armazenado_gera_relatorio_e_nao_sobrescreve(tmp_path, capsys):
    pasta, db = _montar_caso_principal(tmp_path)
    saida = tmp_path / "rel" / "avaliacao.md"
    saida.parent.mkdir()
    argv = ["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(saida)]
    assert main(argv) == 0
    assert saida.is_file()
    primeiro = saida.read_text(encoding="utf-8")
    assert main(argv) == 0
    segundo = saida.with_name("avaliacao-2.md")
    assert segundo.is_file()
    assert saida.read_text(encoding="utf-8") == primeiro
    assert "Modo: armazenado" in primeiro and "## Métricas por campo" in primeiro


def test_cli_real_sem_flag_recusa(tmp_path, capsys, monkeypatch):
    pasta, db = _montar_caso_principal(tmp_path)
    saida = tmp_path / "rel.md"

    def proibido(*_a, **_k):
        raise AssertionError("a IA não pode ser chamada sem --confirmo-uso-ia")

    monkeypatch.setattr(av, "analisar_contrato", proibido)
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--modo", "real", "--saida", str(saida)])
    assert rc == 2
    erro = capsys.readouterr().err.strip().splitlines()
    assert len(erro) == 1 and "--confirmo-uso-ia" in erro[0] and "Traceback" not in erro[0]
    assert not saida.exists()


def test_cli_mock_nao_grava_no_banco(tmp_path, capsys):
    casos = [(cid, gab, previsto) for cid, gab, previsto in CASOS if previsto is not None]
    contratos_g, analises, anexos = [], [], []
    for cid, (indice, conf, lgpd, vig, data), previsto in casos:
        contratos_g.append(_linha_gabarito(cid, indice, conf, lgpd, vig, data))
        anexos.append({"attached_document_id": cid * 10 + 1, "agreement_header_id": cid, "file_name": None,
                       "download_status": "baixado", "texto_status": "ok", "categoria": "principal",
                       "oracle_creation_date": "2027-01-01",
                       "texto_extraido": ("Reajuste anual pelo IPCA. Cláusula de confidencialidade e sigilo. "
                                          "LGPD (Lei 13.709). Vigência até 31/12/2027.")})
    db = _banco(tmp_path / "b", [(cid, cid) for cid, *_ in CASOS], analises, anexos)
    pasta = _gabarito(tmp_path / "g", contratos_g)
    antes = _sha(db)
    saida = tmp_path / "mock.md"
    assert main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--modo", "mock", "--saida", str(saida)]) == 0
    assert _sha(db) == antes
    assert "Modo: mock" in saida.read_text(encoding="utf-8")


def test_banco_aberto_so_leitura(tmp_path, monkeypatch):
    pasta, db = _montar_caso_principal(tmp_path)
    usados = []
    original = av.abrir_somente_leitura

    def espiao(caminho):
        usados.append(caminho)
        return original(caminho)

    monkeypatch.setattr(av, "abrir_somente_leitura", espiao)
    antes = _sha(db)
    av.avaliar(pasta, db, modo="armazenado", hoje=HOJE)
    assert usados, "a avaliação deve abrir o banco pelo caminho só leitura"
    assert _sha(db) == antes
    con = av.abrir_somente_leitura(db)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM analises")
    con.close()
    assert _sha(db) == antes


def test_gabarito_invalido_codigo_2(tmp_path, capsys):
    pasta, db = _montar_caso_principal(tmp_path)
    with open(pasta / ARQUIVO_CONTRATOS, encoding="utf-8", newline="") as f:
        linhas = list(csv.DictReader(f, delimiter=";"))
    linhas[0]["indice_reajuste"] = "XYZ"
    _gabarito(pasta, linhas)
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(db), "--saida", str(tmp_path / "x.md")])
    assert rc == 2
    erro = capsys.readouterr().err.strip().splitlines()
    assert len(erro) == 1 and "Traceback" not in erro[0]
    assert not (tmp_path / "x.md").exists()


def test_banco_inexistente_codigo_2(tmp_path, capsys):
    pasta = _gabarito(tmp_path / "g", [_linha_gabarito(1, "IPCA", "ausente", "ausente", "nao_encontrada")])
    rc = main(["rodar", "--gabarito", str(pasta), "--db", str(tmp_path / "nao-existe.db"),
               "--saida", str(tmp_path / "x.md")])
    assert rc == 2
    assert "Traceback" not in capsys.readouterr().err


def test_avaliar_recusa_modo_real_sem_confirmacao(tmp_path):
    pasta, db = _montar_caso_principal(tmp_path)
    with pytest.raises(ErroAvaliacao, match="--confirmo-uso-ia"):
        av.avaliar(pasta, db, modo="real", hoje=HOJE)


def test_flag_faltando_codigo_2_em_uma_linha(tmp_path, capsys):
    pasta, db = _montar_caso_principal(tmp_path)
    rc = main(["rodar", "--gabarito", str(pasta), "--saida", str(tmp_path / "x.md")])
    assert rc == 2
    erro = capsys.readouterr().err.strip().splitlines()
    assert len(erro) == 1 and "--db" in erro[0] and "Traceback" not in erro[0]
    assert not (tmp_path / "x.md").exists()
