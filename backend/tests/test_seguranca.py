import pytest

from app.config import get_settings
from app.db import sessao
from app.models import Anexo, Contrato
from tests.conftest import ORIGEM_TELA, cliente_http


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("ORACLE_MOCK", "false")
    monkeypatch.setenv("ORACLE_BASE_URL", "https://oracle.test/fscmRestApi/resources/11.13.18.05")
    monkeypatch.setenv("ORACLE_USER", "u")
    monkeypatch.setenv("ORACLE_PASSWORD", "p")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "seg.db"))
    monkeypatch.setenv("PDF_DIR", str(tmp_path / "pdfs"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-login"))
    get_settings.cache_clear()
    from app.main import app

    with cliente_http(app) as client:
        yield client
    get_settings.cache_clear()


def _anexo(doc_id: int, nome: str, content_type: str, conteudo: bytes) -> None:
    pasta = get_settings().pdf_dir_path / "1"
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / nome
    arq.write_bytes(conteudo)
    with sessao() as s:
        if s.get(Contrato, 1) is None:
            s.add(Contrato(agreement_header_id=1, agreement_number="X-1", has_attachments=True))
        s.add(Anexo(attached_document_id=doc_id, agreement_header_id=1, file_name=nome, datatype_code="FILE",
                    content_type=content_type, download_status="baixado", local_path=str(arq)))


@pytest.mark.parametrize("doc_id,nome,tipo,conteudo", [
    (11, "pagina.html", "text/html", b"<html><script>alert(1)</script></html>"),
    (12, "desenho.svg", "image/svg+xml", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"),
    (13, "falso.pdf", "application/pdf", b"<html><script>alert(1)</script></html>"),
    (14, "foto.png", "image/png", b"\x89PNG\r\n\x1a\n0000"),
])
def test_arquivo_que_nao_e_pdf_vai_como_download(api, doc_id, nome, tipo, conteudo):
    _anexo(doc_id, nome, tipo, conteudo)
    r = api.get(f"/api/anexos/{doc_id}/arquivo")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]
    assert "default-src 'none'" in r.headers["content-security-policy"]


def test_pdf_verdadeiro_abre_inline_com_cabecalhos(api):
    _anexo(15, "contrato.pdf", "application/pdf", b"%PDF-1.7\n%...")
    r = api.get("/api/anexos/15/arquivo")
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]


def test_host_desconhecido_e_recusado(api):
    r = api.get("/api/health", headers={"Host": "attacker.example"})
    assert r.status_code == 400
    r = api.get("/api/health", headers={"Host": "attacker.example:8000"})
    assert r.status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost:8000", "localhost:5173", "127.0.0.1"])
def test_hosts_locais_aceitos(api, host):
    assert api.get("/api/health", headers={"Host": host}).status_code == 200


def test_cabecalhos_contra_iframe(api):
    r = api.get("/api/health")
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("metodo,caminho,corpo", [
    ("POST", "/api/jobs/carga", {}),
    ("POST", "/api/jobs/analise", {}),
    ("POST", "/api/jobs/1/cancelar", None),
    ("POST", "/api/contratos/1/revisao", {"revisado": True}),
    ("PUT", "/api/conferencia/1", {}),
    ("POST", "/api/conferencia/importar", {"csv": "x"}),
    ("POST", "/api/analise/teste/1", None),
])
@pytest.mark.parametrize("origem", [None, "https://site-malicioso.com"])
def test_gravacao_sem_origem_da_tela_e_recusada(api, metodo, caminho, corpo, origem):
    from app.main import app

    sem_origem = cliente_http(app, com_origem=False)
    cabecalhos = {"Origin": origem} if origem else {}
    r = sem_origem.request(metodo, caminho, json=corpo, headers=cabecalhos)
    assert r.status_code == 403, (caminho, r.text)


def test_leitura_nao_exige_origem(api):
    from app.main import app

    assert cliente_http(app, com_origem=False).get("/api/contratos").status_code == 200


def test_origem_da_tela_passa(api):
    r = api.post("/api/contratos/999/revisao", json={"revisado": True}, headers={"Origin": ORIGEM_TELA})
    assert r.status_code == 409


import stat  # noqa: E402

import httpx  # noqa: E402

from app.oracle_client import OracleClient, OracleErro  # noqa: E402

BASE_HTTPS = "https://oracle.test/fscmRestApi/resources/11.13.18.05"


def _cliente_que_registra(base=BASE_HTTPS, exigir_https=True, conteudo=b"%PDF-1.7 abc", **kw):
    chamadas = []

    def responder(req):
        chamadas.append(str(req.url))
        return httpx.Response(200, content=conteudo, headers={"Content-Type": "application/octet-stream"})

    c = OracleClient(base, "u", "senha", transport=httpx.MockTransport(responder), exigir_https=exigir_https,
                     backoff_base=0.001, **kw)
    return c, chamadas


@pytest.mark.parametrize("url", [
    "https://site-malicioso.com/fscmRestApi/arquivo",
    "http://oracle.test/fscmRestApi/arquivo",
    "https://oracle.test:8443/fscmRestApi/arquivo",
    "https://oracle.test.malicioso.com/arquivo",
])
@pytest.mark.anyio
async def test_credenciais_nao_vao_para_outro_servidor(tmp_path, url):
    c, chamadas = _cliente_que_registra()
    with pytest.raises(OracleErro):
        await c.baixar_arquivo(url, tmp_path / "x.pdf", 12)
    assert chamadas == []
    await c.fechar()


@pytest.mark.anyio
async def test_mesmo_servidor_baixa(tmp_path):
    c, chamadas = _cliente_que_registra()
    assert await c.baixar_arquivo(BASE_HTTPS + "/arq", tmp_path / "x.pdf", 12) == 12
    assert len(chamadas) == 1
    await c.fechar()


@pytest.mark.anyio
async def test_modo_real_exige_https_na_base(tmp_path):
    c, chamadas = _cliente_que_registra(base="http://oracle.test/api")
    with pytest.raises(OracleErro, match="https"):
        await c.listar_contratos()
    assert chamadas == []
    await c.fechar()


def test_settings_reais_exigem_https():
    from app.config import Settings

    s = Settings(_env_file=None, oracle_base_url=BASE_HTTPS, oracle_user="u", oracle_password="p")
    assert OracleClient.a_partir_de_settings(s).exigir_https is True
    s_mock = Settings(_env_file=None, oracle_mock=True)
    assert OracleClient.a_partir_de_settings(s_mock).exigir_https is False


@pytest.mark.anyio
async def test_download_acima_do_limite_informado_nem_comeca(tmp_path):
    c, chamadas = _cliente_que_registra(limite_download=10)
    with pytest.raises(OracleErro, match="limite"):
        await c.baixar_arquivo(BASE_HTTPS + "/arq", tmp_path / "x.pdf", 11)
    assert chamadas == []
    await c.fechar()


@pytest.mark.anyio
async def test_download_sem_tamanho_informado_para_no_limite(tmp_path):
    c, _ = _cliente_que_registra(limite_download=1000, conteudo=b"x" * 5000)
    with pytest.raises(OracleErro, match="limite"):
        await c.baixar_arquivo(BASE_HTTPS + "/arq", tmp_path / "x.pdf", None)
    assert not (tmp_path / "x.pdf").exists() and not (tmp_path / "x.pdf.part").exists()
    await c.fechar()


def test_limite_padrao_100mb():
    from app.config import Settings

    s = Settings(_env_file=None, oracle_mock=True)
    assert s.max_download_mb == 100
    assert OracleClient.a_partir_de_settings(s).limite_download == 100 * 1024 * 1024


def test_extracao_limita_paginas(tmp_path):
    from app.pdf_text import extrair_texto
    from mock_oracle.app import PARAGRAFO_PADRAO, _pdf_texto

    arq = tmp_path / "grande.pdf"
    arq.write_bytes(_pdf_texto("T", [[PARAGRAFO_PADRAO * 2]] * 5))
    r = extrair_texto(arq, max_paginas=2)
    assert "--- Página 2 ---" in r.texto and "--- Página 3 ---" not in r.texto
    assert "texto cortado" in r.texto


def test_extracao_isolada_funciona_e_tem_timeout(tmp_path):
    from app.pdf_text import extrair_texto_isolado
    from mock_oracle.app import PARAGRAFO_PADRAO, _pdf_texto

    arq = tmp_path / "ok.pdf"
    arq.write_bytes(_pdf_texto("CONTRATO", [[PARAGRAFO_PADRAO, "Reajuste pelo IPCA."]]))
    r = extrair_texto_isolado(arq)
    assert r.status == "ok" and "IPCA" in r.texto
    r = extrair_texto_isolado(arq, timeout=0.001)
    assert r.status == "erro" and "interrompida" in r.erro


def _modo(p):
    return stat.S_IMODE(p.stat().st_mode)


def test_pastas_0700_e_arquivos_0600(api, tmp_path):
    s = get_settings()
    assert _modo(s.pdf_dir_path) == 0o700
    assert _modo(s.db_file_path.parent) == 0o700
    assert _modo(s.db_file_path) == 0o600


@pytest.mark.anyio
async def test_pdf_baixado_fica_0600(tmp_path):
    c, _ = _cliente_que_registra()
    await c.baixar_arquivo(BASE_HTTPS + "/arq", tmp_path / "sub" / "x.pdf", 12)
    assert _modo(tmp_path / "sub" / "x.pdf") == 0o600
    assert _modo(tmp_path / "sub") == 0o700
    await c.fechar()


def test_data_dir_configuravel(tmp_path):
    from app.config import Settings

    s = Settings(_env_file=None, data_dir=str(tmp_path / "dados"))
    assert s.db_file_path == tmp_path / "dados" / "contratos.db"
    assert s.pdf_dir_path == tmp_path / "dados" / "pdfs"
    s_mock = Settings(_env_file=None, data_dir=str(tmp_path / "dados"), oracle_mock=True)
    assert s_mock.db_file_path == tmp_path / "dados" / "mock" / "contratos.db"


def test_apagar_um_contrato(api, tmp_path):
    from app.dados import apagar_contrato
    from app.models import Analise

    _anexo(21, "c.pdf", "application/pdf", b"%PDF-1.7")
    with sessao() as s:
        s.add(Analise(agreement_header_id=1, indice_reajuste="IPCA"))
    pasta = get_settings().pdf_dir_path / "1"
    assert pasta.is_dir()
    r = apagar_contrato(1, get_settings().pdf_dir_path)
    assert r["contrato_existia"] and r["anexos_apagados"] == 1 and r["pasta_pdfs_apagada"]
    with sessao() as s:
        assert s.get(Contrato, 1) is None and s.query(Analise).count() == 0
    assert not pasta.exists()


def test_claude_recebe_ambiente_minimo(tmp_path, monkeypatch):
    from app.ai.claude_login import ambiente
    from app.config import Settings

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-nao-pode-vazar")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy-malicioso")
    monkeypatch.setenv("ORACLE_PASSWORD", "senha-oracle")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "token-do-dia-a-dia")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.empresa:3128")
    env = ambiente(Settings(_env_file=None, claude_config_dir=str(tmp_path / "login")))
    assert not any(k.startswith(("ANTHROPIC_", "ORACLE_")) for k in env)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "login") and env["BROWSER"] == "echo"
    assert "PATH" in env and env["HTTPS_PROXY"] == "http://proxy.empresa:3128"


def test_claude_p_sem_configuracoes_de_usuario(tmp_path, monkeypatch):
    import json as _json
    import subprocess
    from types import SimpleNamespace

    from app.ai.analisar import _chamar_cli
    from app.config import Settings

    chamadas = []

    def falso(cmd, **kw):
        if cmd[1:] == ["--help"]:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        chamadas.append((cmd, kw))
        return SimpleNamespace(stdout=_json.dumps({"result": "{}", "is_error": False}), stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", falso)
    _chamar_cli("instrucoes", [{"role": "user", "content": "oi"}],
                Settings(_env_file=None, claude_config_dir=str(tmp_path / "l")))
    cmd, kw = chamadas[0]
    i = cmd.index("--setting-sources")
    assert cmd[i + 1] == ""
    assert "ANTHROPIC_API_KEY" not in kw["env"]
    chamadas.clear()
    _chamar_cli("i", [{"role": "user", "content": "oi"}],
                Settings(_env_file=None, claude_config_dir=str(tmp_path / "l"), ai_cli_sem_configuracoes=False))
    assert "--setting-sources" not in chamadas[0][0]


def test_teste_de_conexao_so_por_post(api):
    assert api.get("/api/oracle/teste-conexao").status_code == 405


def test_celula_segura_unica_nos_dois_csv():
    from app.csv_seguro import celula_segura
    from app.routes import conferencia, contratos

    assert conferencia.celula_segura is celula_segura and contratos.celula_segura is celula_segura
    assert celula_segura("=HYPERLINK(1)") == "'=HYPERLINK(1)" and celula_segura("\tx") == "'\tx"
    assert celula_segura("normal") == "normal" and celula_segura(None) == ""


def test_documentacao_da_api_desligada(api):
    for caminho in ("/docs", "/redoc", "/openapi.json"):
        assert api.get(caminho).status_code == 404


def _pdf_bomba(destino, mb_descomprimidos=640):
    import zlib

    import pymupdf

    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_font(fontname="F0", fontbuffer=pymupdf.Font("cjk").buffer)
    pagina.insert_text((72, 72), "Contrato de teste com fonte embutida.", fontname="F0", fontsize=10)
    xref = next(int(doc.xref_object(x).split("/FontFile2")[1].split()[0])
                for x in range(1, doc.xref_length()) if "/FontFile2" in doc.xref_object(x))
    comp = zlib.compressobj(9)
    partes = [comp.compress(doc.xref_stream(xref))]
    bloco = b"\0" * (16 * 1024 * 1024)
    partes += [comp.compress(bloco) for _ in range(mb_descomprimidos // 16)]
    partes.append(comp.flush())
    doc.update_stream(xref, b"".join(partes), compress=False)
    doc.xref_set_key(xref, "Filter", "/FlateDecode")
    doc.save(str(destino))
    return destino


def test_pdf_bomba_estoura_o_teto_e_vira_erro_claro(tmp_path):
    from app.pdf_text import extrair_texto_isolado

    arq = _pdf_bomba(tmp_path / "bomba.pdf")
    assert arq.stat().st_size < 3 * 1024 * 1024
    r = extrair_texto_isolado(arq, memoria_mb=400, timeout=60)
    assert r.status == "erro"
    assert "memória demais" in r.erro and "400 MB" in r.erro


def test_pdf_normal_cabe_no_teto(tmp_path):
    from app.pdf_text import extrair_texto_isolado
    from mock_oracle.app import PARAGRAFO_PADRAO, _pdf_texto

    arq = tmp_path / "ok.pdf"
    arq.write_bytes(_pdf_texto("CONTRATO", [[PARAGRAFO_PADRAO, "Reajuste pelo IPCA."]]))
    assert extrair_texto_isolado(arq, memoria_mb=400).status == "ok"


def test_teto_padrao_configuravel():
    from app.config import Settings
    from app.pdf_text import MEMORIA_EXTRACAO_MB

    assert MEMORIA_EXTRACAO_MB == 1536
    s = Settings(_env_file=None)
    assert s.extracao_memoria_mb == 1536 and s.extracao_concorrencia == 1
    assert Settings(_env_file=None, extracao_memoria_mb=800).extracao_memoria_mb == 800


@pytest.mark.anyio
async def test_uma_extracao_por_vez_e_erro_nao_derruba_o_job(settings, monkeypatch):
    import time

    from app.jobs import gerenciador
    from app.jobs import leitura_anexo as modulo_leitura
    from app.jobs.carga import executar_carga
    from app.leitura.modelo import DocumentoLido, PaginaLida
    from app.models import Job
    from app.pdf_text import MENSAGEM_MEMORIA
    from mock_oracle.app import criar_app
    from tests.conftest import cliente_para_app

    ativos, maximo, memorias = 0, 0, []

    def extracao_lenta(caminho, nome, content_type, config):
        nonlocal ativos, maximo
        memorias.append(config.memoria_mb)
        ativos += 1
        maximo = max(maximo, ativos)
        time.sleep(0.1)
        ativos -= 1
        if "MOCK-0005" in str(caminho):
            return DocumentoLido(tipo_real="pdf", status="nao_lido", motivo=MENSAGEM_MEMORIA.format(mb=config.memoria_mb))
        return DocumentoLido(tipo_real="pdf", status="ok", paginas=[PaginaLida(numero=1, origem="nativo", texto="texto " * 100)],
                             metadados={"paginas_total": 1})

    monkeypatch.setattr(modulo_leitura, "ler_documento", extracao_lenta)
    assert settings.oracle_concorrencia == 2
    app = criar_app(atraso=0.0, simular_falhas=False)

    async def executor(prog, params):
        await executar_carga(prog, params, settings, cliente_para_app(app, settings))

    jid = gerenciador.iniciar_job("carga", {}, executor)
    await gerenciador.aguardar_job(jid)
    with sessao() as s:
        job = s.get(Job, jid)
        anexo = s.get(Anexo, 400000000051)
    assert maximo == 1 and set(memorias) == {1536}
    assert job.status == "concluido" and job.erros == 1 and job.sucesso == 3
    assert anexo.texto_status == "erro"
    assert "memória demais" in job.log


C1, C2 = 300000000901, 300000000902


def _area(tmp_path):
    from app.db import init_db
    from app.models import Job

    data = tmp_path / "dados"
    pdfs = data / "pdfs"
    db = data / "contratos.db"
    init_db(db)
    for cid, numero, arquivo in ((C1, "CT-SECRETO-1", "Aditivo Confidencial.pdf"), (C2, "CT-OUTRO-2", "outro.pdf")):
        (pdfs / str(cid)).mkdir(parents=True)
        (pdfs / str(cid) / arquivo).write_bytes(b"%PDF-1.7")
        with sessao() as s:
            s.add(Contrato(agreement_header_id=cid, agreement_number=numero, has_attachments=True,
                           description=f"MARCADOR-UNICO-{cid}-" + "x" * 2000))
            s.add(Anexo(attached_document_id=cid * 10, agreement_header_id=cid, file_name=arquivo,
                        download_status="baixado", local_path=str(pdfs / str(cid) / arquivo)))
    with sessao() as s:
        s.add(Job(tipo="carga", status="concluido", log="\n".join([
            "[10:00:00 UTC] Carga iniciada",
            f"[10:00:01 UTC] Contrato {C1} (CT-SECRETO-1): 1 anexo (1 arquivo)",
            f"[10:00:02 UTC]   anexo {C1 * 10} (contrato {C1}): baixado (8 bytes)",
            "[10:00:03 UTC] Aditivo Confidencial.pdf citado",
            f"[10:00:04 UTC] Contrato {C2} (CT-OUTRO-2): 1 anexo (1 arquivo)",
        ])))
    (pdfs / "importante").mkdir()
    (pdfs / "importante" / "nao-apagar.txt").write_text("x")
    (data / "outro-arquivo.txt").write_text("x")
    return data, pdfs, db


def test_apagar_contrato_anonimiza_logs_e_compacta(tmp_path):
    from app.dados import apagar_contrato
    from app.models import Job

    data, pdfs, db = _area(tmp_path)
    r = apagar_contrato(C1, pdfs)
    assert r["linhas_de_log_anonimizadas"] == 3
    with sessao() as s:
        log = s.query(Job).one().log
    assert "CT-SECRETO-1" not in log and "Aditivo Confidencial" not in log and str(C1) not in log
    assert "CT-OUTRO-2" in log and "Carga iniciada" in log
    assert log.count("citava um contrato apagado") == 3
    conteudo = db.read_bytes() + (db.parent / (db.name + "-wal")).read_bytes() if (db.parent / (db.name + "-wal")).exists() else db.read_bytes()
    assert f"MARCADOR-UNICO-{C1}-".encode() not in conteudo and f"MARCADOR-UNICO-{C2}-".encode() in conteudo


def test_apagar_recusa_com_backend_no_ar(tmp_path):
    import os
    import socket

    from app.apagar_dados import main as apagar
    from app.dados import caminho_trava

    data, pdfs, db = _area(tmp_path)
    base = ["--contrato", str(C1), "--data-dir", str(data), "--db", str(db), "--pdfs", str(pdfs), "--confirmar"]
    caminho_trava(db).write_text(str(os.getpid()))
    assert apagar(base + ["--porta", "0"]) == 3
    caminho_trava(db).write_text("999999999")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    porta = srv.getsockname()[1]
    try:
        assert apagar(base + ["--porta", str(porta)]) == 3
    finally:
        srv.close()
    assert (pdfs / str(C1)).is_dir()
    assert apagar(base + ["--porta", "0"]) == 0
    assert not (pdfs / str(C1)).exists()


def test_apagar_tudo_so_dentro_de_data_dir(tmp_path):
    from app.apagar_dados import main as apagar

    data, pdfs, db = _area(tmp_path)
    args = ["--tudo", "--data-dir", str(data), "--db", str(db), "--pdfs", str(pdfs), "--porta", "0"]
    assert apagar(args) == 0 and db.exists()
    assert apagar(args + ["--confirmar"]) == 0
    assert not db.exists() and not (pdfs / str(C1)).exists() and not (pdfs / str(C2)).exists()
    assert (pdfs / "importante" / "nao-apagar.txt").exists() and (data / "outro-arquivo.txt").exists()


@pytest.mark.parametrize("caso", ["raiz", "home", "com_backend", "pdfs_fora", "db_fora"])
def test_apagar_tudo_recusa_caminhos_perigosos(tmp_path, caso):
    from pathlib import Path

    from app.apagar_dados import main as apagar
    from app.dados import AreaProibida, apagar_tudo

    data, pdfs, db = _area(tmp_path)
    if caso == "raiz":
        data = Path("/")
    elif caso == "home":
        data = Path.home()
    elif caso == "com_backend":
        (data / "backend").mkdir()
    elif caso == "pdfs_fora":
        pdfs = tmp_path / "fora"
        pdfs.mkdir()
    elif caso == "db_fora":
        db = tmp_path / "fora.db"
    args = ["--tudo", "--data-dir", str(data), "--db", str(db), "--pdfs", str(pdfs), "--porta", "0", "--confirmar"]
    assert apagar(args) == 2
    with pytest.raises(AreaProibida):
        apagar_tudo(pdfs, db, data)
    assert (tmp_path / "dados" / "pdfs" / str(C1)).is_dir()


def test_backend_cria_e_remove_trava(api):
    from app.dados import caminho_trava

    assert caminho_trava(get_settings().db_file_path).is_file()


def test_dev_sh_desliga_sem_ficar_preso_no_sse():
    from app.config import RAIZ_DIR

    script = (RAIZ_DIR / "scripts" / "dev.sh").read_text(encoding="utf-8")
    assert "--timeout-graceful-shutdown 3" in script and "umask 077" in script
