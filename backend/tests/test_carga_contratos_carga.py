import asyncio
import os
import time
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app import servicos
from app.config import Settings, get_settings
from app.db import sessao
from app.jobs import carga_contratos, gerenciador
from app.jobs.carga import ParametrosCarga, _upsert_anexo
from app.jobs.carga_contratos import executar_carga_contratos
from app.models import Anexo, Contrato, Job
from app.oracle_client import OracleClient, OracleErro
from mock_oracle.app import criar_app, nova_versao_ec
from tests.conftest import BASE_TESTE, cliente_http, cliente_para_app

NUMERO_0001 = "MOCK-EC-0001"
ID_POR_NUMERO = {
    "MOCK-EC-0001": 300100001,
    "MOCK-EC-0002": 300100002,
    "MOCK-EC-0003": 300100003,
    "MOCK-EC-0004": 300100004,
    "MOCK-EC-0005": 300100005,
    "MOCK-EC-0006": 300100006,
    "MOCK-EC-0007": 300100007,
}
ID_0001 = ID_POR_NUMERO[NUMERO_0001]
ID_0003 = ID_POR_NUMERO["MOCK-EC-0003"]
ID_0004 = ID_POR_NUMERO["MOCK-EC-0004"]

DOCS_0001_V1 = [500000000011, 500000000012, 500000000013]
PCD_0001_V1 = 500000000011
PCD_0002 = 500000000021

LINHA_ID_INVALIDO = {
    "ContractNumber": "MOCK-EC-9001", "Id": "abc", "MajorVersion": 1, "StsCode": "ACTIVE",
    "OrgName": "BU Fictícia Sul", "PCDFileName": "invalido.pdf",
}
LINHA_SEM_ID = {
    "ContractNumber": "MOCK-EC-9002", "MajorVersion": 1, "StsCode": "ACTIVE",
    "OrgName": "BU Fictícia Sul", "PCDFileName": "sem-id.pdf",
}


async def rodar_carga_ec(settings, app, parametros=None, **kw_cliente) -> Job:
    async def executor(prog, params):
        await executar_carga_contratos(prog, params, settings, cliente_para_app(app, settings, **kw_cliente))

    job_id = gerenciador.iniciar_job("carga", parametros or {}, executor)
    await gerenciador.aguardar_job(job_id)
    with sessao() as s:
        return s.get(Job, job_id)


def contratos_no_banco() -> dict[str, Contrato]:
    with sessao() as s:
        return {c.agreement_number: c for c in s.scalars(select(Contrato))}


def anexos_por_id() -> dict[int, Anexo]:
    with sessao() as s:
        return {a.attached_document_id: a for a in s.scalars(select(Anexo))}


def zerar_banco() -> None:
    with sessao() as s:
        s.query(Anexo).delete()
        s.query(Contrato).delete()


def _esperar(api, job_id, limite=90) -> dict:
    fim = time.time() + limite
    while time.time() < fim:
        j = api.get(f"/api/jobs/{job_id}").json()
        if j["status"] not in ("pendente", "rodando"):
            return j
        time.sleep(0.1)
    raise AssertionError("job não terminou")


@pytest.fixture
def sem_espera_http(monkeypatch):
    async def sem_espera(self, segundos):
        return None

    monkeypatch.setattr(OracleClient, "_esperar", sem_espera)


@pytest.fixture
def api_rota(tmp_path, monkeypatch):
    monkeypatch.setenv("ORACLE_MOCK", "true")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FONTE_CONTRATOS", "contratos")
    monkeypatch.setenv("CONTRATOS_INTENCAO", "B")
    get_settings.cache_clear()
    mock = criar_app(atraso=0.0, simular_falhas=False)

    def fabrica(settings):
        u, p = settings.oracle_credenciais
        return OracleClient(settings.oracle_url_efetiva, u, p, transport=httpx.ASGITransport(app=mock))

    monkeypatch.setattr(servicos, "criar_cliente_oracle", fabrica)
    from app.main import app

    with cliente_http(app) as client:
        yield client
    get_settings.cache_clear()


@pytest.mark.anyio
async def test_carga_grava_versao_atual_e_documentos_por_categoria(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"somente_com_principal": False})
    assert job.status == "concluido"
    assert job.total == 7 and job.sucesso == 6 and job.erros == 1

    contratos = contratos_no_banco()
    assert set(contratos) == {f"MOCK-EC-000{i}" for i in range(1, 8)}
    assert all(c.origem == "contrato" and c.href_item for c in contratos.values())
    assert contratos["MOCK-EC-0001"].has_attachments is True

    assert contratos["MOCK-EC-0004"].revision_number == 2
    anexos = anexos_por_id()
    do_0004 = [a for a in anexos.values() if a.agreement_header_id == ID_0004]
    assert [a.attached_document_id for a in do_0004] == [500000000051]
    assert do_0004[0].categoria == "principal" and do_0004[0].versao_contrato == 2

    do_0001 = [a for a in anexos.values() if a.agreement_header_id == ID_0001]
    assert sorted(a.categoria for a in do_0001) == ["contrato", "principal", "suporte"]
    assert anexos[PCD_0001_V1].categoria == "principal" and anexos[PCD_0001_V1].versao_contrato == 1
    assert [a.categoria for a in anexos.values() if a.agreement_header_id == ID_0003] == ["suporte"]

    assert all(a.download_status == "baixado" for a in anexos.values())
    assert anexos[PCD_0001_V1].texto_status == "ok" and "IPCA" in anexos[PCD_0001_V1].texto_extraido
    assert anexos[PCD_0002].texto_status == "vazio_precisa_ocr"
    assert "IPCA" not in job.log and "REAJUSTE" not in job.log


@pytest.mark.anyio
async def test_somente_com_principal_exclui_contrato_sem_pcd(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app)
    assert job.total == 6 and job.sucesso == 5 and job.erros == 1
    assert set(contratos_no_banco()) == {"MOCK-EC-0001", "MOCK-EC-0002", "MOCK-EC-0004", "MOCK-EC-0005",
                                         "MOCK-EC-0006", "MOCK-EC-0007"}


@pytest.mark.anyio
async def test_filtros_status_bu_numero_e_limite(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app, {"status": ["expired"], "somente_com_principal": False})
    assert job.total == 1 and set(contratos_no_banco()) == {"MOCK-EC-0003"}
    zerar_banco()

    job = await rodar_carga_ec(settings, mock_app, {"numero": "MOCK-EC-0004"})
    assert job.total == 1 and set(contratos_no_banco()) == {"MOCK-EC-0004"}
    assert "ContractNumber='MOCK-EC-0004'" in mock_app.state.ultimo_q_ec
    zerar_banco()

    job = await rodar_carga_ec(settings, mock_app, {"procurement_bu": "BU Inexistente", "somente_com_principal": False})
    assert job.status == "concluido" and job.total == 0 and contratos_no_banco() == {}

    job = await rodar_carga_ec(settings, mock_app, {"procurement_bu": "bu fictícia sul", "somente_com_principal": False})
    assert job.total == 7
    zerar_banco()

    job = await rodar_carga_ec(settings, mock_app, {"limite_contratos": 2, "somente_com_principal": False})
    assert job.total == 2 and set(contratos_no_banco()) == {"MOCK-EC-0001", "MOCK-EC-0002"}


@pytest.mark.anyio
async def test_intencao_vai_no_q(settings, mock_app):
    await rodar_carga_ec(settings, mock_app)
    assert "BuyOrSell='B'" in mock_app.state.ultimo_q_ec
    zerar_banco()

    job = await rodar_carga_ec(settings.model_copy(update={"contratos_intencao": "S"}), mock_app)
    assert job.status == "concluido" and job.erros == 0 and job.total == 0
    assert "BuyOrSell='S'" in mock_app.state.ultimo_q_ec

    job = await rodar_carga_ec(settings.model_copy(update={"contratos_intencao": ""}), mock_app,
                               {"somente_com_principal": False})
    assert job.status == "concluido" and job.total == 7
    assert mock_app.state.ultimo_q_ec is None


@pytest.mark.anyio
async def test_log_conta_linhas_e_contratos_distintos(settings, mock_app):
    job = await rodar_carga_ec(settings, mock_app)
    assert "8 linhas (versões) lidas no Oracle, 7 contratos distintos" in job.log


@pytest.mark.anyio
async def test_segunda_carga_nao_baixa_de_novo(settings, mock_app):
    await rodar_carga_ec(settings, mock_app)
    baixados = mock_app.state.chamadas["download_ec"]
    assert baixados == 19

    job2 = await rodar_carga_ec(settings, mock_app)
    assert job2.status == "concluido" and job2.sucesso == 6
    assert mock_app.state.chamadas["download_ec"] == baixados
    assert "já baixado" in job2.log
    assert all(a.download_status == "baixado" for a in anexos_por_id().values())


@pytest.mark.anyio
async def test_versao_nova_troca_os_documentos(settings, mock_app):
    await rodar_carga_ec(settings, mock_app)
    antigos = [a for a in anexos_por_id().values() if a.agreement_header_id == ID_0001]
    assert sorted(a.attached_document_id for a in antigos) == DOCS_0001_V1
    caminhos_antigos = [Path(a.local_path) for a in antigos]
    assert all(c.is_file() for c in caminhos_antigos)
    total_antes = len(contratos_no_banco())

    novo_id = nova_versao_ec(mock_app, NUMERO_0001)
    job = await rodar_carga_ec(settings, mock_app)
    assert job.status == "concluido" and job.erros == 0

    contratos = contratos_no_banco()
    assert len(contratos) == total_antes
    assert contratos[NUMERO_0001].revision_number == 2

    anexos = anexos_por_id()
    do_0001 = {i for i, a in anexos.items() if a.agreement_header_id == ID_0001}
    assert do_0001 == {novo_id}
    novo = anexos[novo_id]
    assert novo.download_status == "baixado" and novo.texto_status == "ok" and novo.versao_contrato == 2
    assert Path(novo.local_path).is_file()

    assert not (set(DOCS_0001_V1) & set(anexos))
    assert not any(c.exists() for c in caminhos_antigos)
    assert "3 documentos de versão anterior removidos" in job.log


@pytest.mark.anyio
async def test_falha_ao_listar_documentos_nao_remove_nada(settings, mock_app, monkeypatch):
    await rodar_carga_ec(settings, mock_app)
    antes = anexos_por_id()
    novo_id = nova_versao_ec(mock_app, NUMERO_0001)

    original = OracleClient.listar_documentos_ec

    async def falha_no_0001(self, item):
        if item.get("ContractNumber") == NUMERO_0001:
            raise OracleErro("falha simulada na listagem dos documentos")
        return await original(self, item)

    monkeypatch.setattr(OracleClient, "listar_documentos_ec", falha_no_0001)
    job = await rodar_carga_ec(settings, mock_app)

    assert job.erros == 1 and job.sucesso == 5
    depois = anexos_por_id()
    assert set(antes) <= set(depois)
    assert novo_id not in depois
    for doc_id in DOCS_0001_V1:
        assert Path(depois[doc_id].local_path).is_file()


@pytest.mark.anyio
async def test_id_de_acordo_antigo_nao_e_sobrescrito(settings, mock_app):
    with sessao() as s:
        s.add(Contrato(agreement_header_id=ID_0001, agreement_number="ACORDO-X", origem=None))

    job = await rodar_carga_ec(settings, mock_app)
    assert job.erros == 2 and job.sucesso == 4
    with sessao() as s:
        acordo = s.get(Contrato, ID_0001)
        assert acordo.agreement_number == "ACORDO-X" and acordo.origem is None
        assert acordo.href_item is None and acordo.has_attachments is False
        assert s.query(Anexo).filter(Anexo.agreement_header_id == ID_0001).count() == 0
        ec = {c.agreement_header_id for c in s.scalars(select(Contrato).where(Contrato.origem == "contrato"))}
    assert ec == {ID_POR_NUMERO["MOCK-EC-0002"], ID_0004, ID_POR_NUMERO["MOCK-EC-0005"],
                  ID_POR_NUMERO["MOCK-EC-0006"], ID_POR_NUMERO["MOCK-EC-0007"]}
    assert "Rode app.arquivar_acordos antes" in job.log


@pytest.mark.anyio
async def test_linha_invalida_e_ignorada_sem_vazar(settings, mock_app, monkeypatch):
    original = OracleClient.listar_contratos_ec

    async def com_linhas_ruins(self, offset=0, limit=100, filtros=None, atualizado_desde=None):
        pagina = await original(self, offset=offset, limit=limit, filtros=filtros, atualizado_desde=atualizado_desde)
        if offset == 0:
            pagina = {**pagina, "items": [*pagina["items"], LINHA_ID_INVALIDO, LINHA_SEM_ID]}
        return pagina

    monkeypatch.setattr(OracleClient, "listar_contratos_ec", com_linhas_ruins)
    job = await rodar_carga_ec(settings, mock_app, {"somente_com_principal": False})

    assert job.status == "concluido" and job.total == 7 and job.erros == 1
    assert set(contratos_no_banco()) == {f"MOCK-EC-000{i}" for i in range(1, 8)}
    assert "2 linhas ignoradas" in job.log
    assert "abc" not in job.log and "MOCK-EC-9001" not in job.log and "MOCK-EC-9002" not in job.log


@pytest.mark.anyio
async def test_falhas_429_e_503_sao_repetidas(settings, sem_espera_http):
    app = criar_app(atraso=0.0, simular_falhas=True)
    job = await rodar_carga_ec(settings, app, {"somente_com_principal": False})
    assert job.status == "concluido"
    assert job.erros == 1 and job.sucesso == 6
    assert set(contratos_no_banco()) == {f"MOCK-EC-000{i}" for i in range(1, 8)}


@pytest.mark.anyio
async def test_teto_de_paginas_nos_filhos():
    pedidos: list[str] = []

    def sempre_tem_mais(request: httpx.Request) -> httpx.Response:
        pedidos.append(str(request.url))
        return httpx.Response(200, json={"items": [{"AttachedDocumentId": 1}], "hasMore": True})

    client = OracleClient(BASE_TESTE, "usuario", "senha", backoff_base=0.0,
                          transport=httpx.MockTransport(sempre_tem_mais))
    try:
        with pytest.raises(OracleErro, match="50 páginas"):
            await client._colecao_ec(f"{BASE_TESTE}/contracts/abc/child/ContractDocuments")
    finally:
        await client.fechar()
    assert len(pedidos) == 50


@pytest.mark.anyio
async def test_teto_de_paginas_na_lista(settings, mock_app, monkeypatch):
    monkeypatch.setattr(carga_contratos, "MAX_PAGINAS_LISTA", 2)
    job = await rodar_carga_ec(settings.model_copy(update={"oracle_tamanho_pagina": 1}), mock_app)
    assert job.status == "erro"
    assert "Lista de contratos grande demais" in job.log and "use o filtro de número" in job.log
    assert contratos_no_banco() == {}


def test_rota_usa_contratos_por_padrao_e_acordos_quando_configurado(api_rota, monkeypatch):
    api = api_rota
    monkeypatch.setenv("FONTE_CONTRATOS", "contratos")
    get_settings.cache_clear()
    jid = api.post("/api/jobs/carga", json={}).json()["id"]
    assert _esperar(api, jid)["status"] == "concluido"
    with sessao() as s:
        origens = {c.origem for c in s.scalars(select(Contrato))}
    assert origens == {"contrato"}
    zerar_banco()

    monkeypatch.setenv("FONTE_CONTRATOS", "acordos")
    get_settings.cache_clear()
    jid = api.post("/api/jobs/carga", json={}).json()["id"]
    assert _esperar(api, jid)["status"] == "concluido"
    with sessao() as s:
        origens = [c.origem for c in s.scalars(select(Contrato))]
    assert origens and all(o is None for o in origens)


def test_parametros_novos_validados(api_rota):
    assert ParametrosCarga().somente_com_principal is True
    assert ParametrosCarga(numero="   ").numero is None
    assert ParametrosCarga(numero="  MOCK-EC-0001 ").numero == "MOCK-EC-0001"
    with pytest.raises(ValidationError):
        ParametrosCarga(numero="9" * 101)
    assert api_rota.post("/api/jobs/carga", json={"numero": "9" * 101}).status_code == 422


def test_detalhe_traz_categoria_e_versao(api_rota):
    api = api_rota
    jid = api.post("/api/jobs/carga", json={}).json()["id"]
    assert _esperar(api, jid)["status"] == "concluido"
    d = api.get(f"/api/contratos/{ID_0001}").json()
    assert d["agreement_number"] == NUMERO_0001
    anexos = {a["attached_document_id"]: (a["categoria"], a["versao_contrato"]) for a in d["anexos"]}
    assert anexos == {
        PCD_0001_V1: ("principal", 1),
        500000000012: ("contrato", 1),
        500000000013: ("suporte", 1),
    }


def test_padrao_da_configuracao_e_contratos(monkeypatch):
    monkeypatch.delenv("FONTE_CONTRATOS", raising=False)
    monkeypatch.delenv("CONTRATOS_INTENCAO", raising=False)
    s = Settings(_env_file=None)
    assert s.fonte_contratos == "contratos" and s.contratos_intencao == "B"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, fonte_contratos="outra")


@pytest.mark.anyio
async def test_mock_versoes_tem_o_mesmo_id_e_q_composto(settings):
    app = criar_app(atraso=0.0, simular_falhas=False)
    client = cliente_para_app(app, settings)
    try:
        itens = (await client.listar_contratos_ec(limit=100))["items"]
        do_0004 = [i for i in itens if i["ContractNumber"] == "MOCK-EC-0004"]
        assert len(do_0004) == 2
        assert len({i["Id"] for i in do_0004}) == 1
        assert len({i["ContractId"] for i in do_0004}) == 2

        filtrados = (await client.listar_contratos_ec(
            limit=100, filtros={"BuyOrSell": "B", "ContractNumber": "MOCK-EC-0001"}))["items"]
        assert len(filtrados) == 1 and filtrados[0]["ContractNumber"] == "MOCK-EC-0001"
        assert app.state.ultimo_q_ec == "BuyOrSell='B';ContractNumber='MOCK-EC-0001'"
    finally:
        await client.fechar()


@pytest.mark.anyio
async def test_nova_versao_ec_copia_a_linha_com_o_mesmo_id(settings):
    app = criar_app(atraso=0.0, simular_falhas=False)
    novo_id = nova_versao_ec(app, "MOCK-EC-0003")
    client = cliente_para_app(app, settings)
    try:
        itens = (await client.listar_contratos_ec(limit=100))["items"]
        do_0003 = sorted((i for i in itens if i["ContractNumber"] == "MOCK-EC-0003"), key=lambda i: i["MajorVersion"])
        assert [i["MajorVersion"] for i in do_0003] == [1, 2]
        assert do_0003[0]["Id"] == do_0003[1]["Id"] == ID_0003
        assert do_0003[0]["ContractId"] != do_0003[1]["ContractId"]
        docs = await client.listar_documentos_ec(do_0003[1])
        assert [d["attached_document_id"] for d in docs] == [novo_id]
        assert [d["categoria"] for d in docs] == ["principal"]
    finally:
        await client.fechar()


def test_apagar_arquivo_da_pasta_so_apaga_arquivo_proprio(settings, tmp_path, monkeypatch):
    pdf_dir = Path(settings.pdf_dir_path)
    pdf_dir.mkdir(parents=True, exist_ok=True)

    proprio = pdf_dir / "1_doc.pdf"
    proprio.write_bytes(b"%PDF-1.4 ficticio")
    assert carga_contratos.apagar_arquivo_da_pasta(str(proprio), pdf_dir) is True
    assert not proprio.exists()
    assert carga_contratos.apagar_arquivo_da_pasta(str(proprio), pdf_dir) is True

    relativo = pdf_dir / "relativo.pdf"
    relativo.write_bytes(b"x")
    monkeypatch.chdir(pdf_dir)
    assert carga_contratos.apagar_arquivo_da_pasta("relativo.pdf", pdf_dir) is False
    assert relativo.exists()

    fora = tmp_path / "fora.pdf"
    fora.write_bytes(b"x")
    assert carga_contratos.apagar_arquivo_da_pasta(str(fora), pdf_dir) is False
    assert fora.exists()

    alvo = tmp_path / "alvo.pdf"
    alvo.write_bytes(b"x")
    link = pdf_dir / "link.pdf"
    os.symlink(alvo, link)
    assert carga_contratos.apagar_arquivo_da_pasta(str(link), pdf_dir) is False
    assert os.path.lexists(link) and alvo.exists()


def test_upsert_anexo_sem_pdf_dir_mantem_o_arquivo_local(settings, tmp_path):
    arquivo = tmp_path / "acordo.pdf"
    arquivo.write_bytes(b"x")
    doc_id = 500000000777
    with sessao() as s:
        s.add(Contrato(agreement_header_id=ID_0001, agreement_number="ACORDO-LOCAL", origem=None))
        s.add(Anexo(
            attached_document_id=doc_id, agreement_header_id=ID_0001, file_name="acordo.pdf", datatype_code="FILE",
            download_status="baixado", local_path=str(arquivo), file_length=1,
        ))

    _upsert_anexo({"attached_document_id": doc_id, "agreement_header_id": ID_0001, "datatype_code": "FILE",
                   "file_length": 2})
    with sessao() as s:
        a = s.get(Anexo, doc_id)
        assert a.download_status == "pendente" and a.local_path == str(arquivo)
    assert arquivo.exists()
