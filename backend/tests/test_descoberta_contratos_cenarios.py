import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import descobrir_contratos as dc
from app.config import BACKEND_DIR
from app.descobrir_contratos import (
    NOME_ACAO,
    Opcoes,
    codigo_de_saida,
    executar,
    extensao,
    ler_acordos_do_piloto,
    procurar_vazamentos,
)
from app.oracle_client import OracleClient
from tests.test_descobrir_contratos import ACORDO_720112, ACORDO_OUTRO, BASE, HOST, OracleSimulado, criar_banco, rodar

BASE_PATH = "/fscmRestApi/resources/11.13.18.05"


def _cliente(handler) -> OracleClient:
    return OracleClient(BASE, "usuario", "credencial-ficticia", transport=httpx.MockTransport(handler),
                        max_tentativas=3, backoff_base=0.0)


class Proibido:
    def __init__(self, *a, **kw):
        raise AssertionError("não deveria ser instanciado")

    @staticmethod
    def a_partir_de_settings(*a, **kw):
        raise AssertionError("cliente não deveria ser criado")


def _pagina(n: int, tem_mais: bool) -> httpx.Response:
    itens = [{"Id": 300000012345000 + i, "ContractId": 1, "ContractNumber": f"N{i}", "MajorVersion": 1,
              "BuyOrSell": "COMPRA", "StsCode": "ATIVO", "PCDFileName": None, "links": []} for i in range(n)]
    return httpx.Response(200, json={"items": itens, "count": n, "hasMore": tem_mais})


@pytest.mark.anyio
@pytest.mark.parametrize("orcamento", range(1, 61))
async def test_orcamento_em_qualquer_passo_nunca_vira_erro_interno(tmp_path, orcamento):
    banco = criar_banco(tmp_path / "contratos.db")
    r = await rodar(OracleSimulado(), tmp_path, banco=banco, max_chamadas=orcamento)

    assert "erros_internos" not in r, r.get("erros_internos")
    gastas = r["chamadas"]["GET"] + r["chamadas"]["POST_acao"] + r["chamadas"]["download"]
    assert gastas <= orcamento
    if r.get("abortado"):
        assert codigo_de_saida(r) == 4


@pytest.mark.anyio
async def test_amostra_com_hasmore_sempre_verdadeiro_para_no_limite(tmp_path):
    chamadas: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        if req.url.path == f"{BASE_PATH}/contracts":
            return _pagina(100, True)
        return httpx.Response(404)

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", amostra=2000, baixar=False), host_real=HOST)

    paginas = [u for u in chamadas if "onlyData=true" in u]
    assert len(paginas) == 20
    assert r["amostra"]["n"] == 2000
    assert "erros_internos" not in r


@pytest.mark.anyio
async def test_filho_com_hasmore_sempre_verdadeiro_para_em_tres_paginas(tmp_path):
    chamadas: list[str] = []
    tok = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
    item = {"Id": 300000012345678, "ContractId": 1, "MajorVersion": 1, "ContractNumber": "9902",
            "BuyOrSell": "COMPRA", "StsCode": "ATIVO", "PCDFileName": None,
            "links": [{"rel": "child", "href": f"{BASE}/contracts/{tok}/child/ContractDocuments",
                       "name": "ContractDocuments", "kind": "collection"}]}

    def handler(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        if req.url.path == f"{BASE_PATH}/contracts" and "q" in req.url.params:
            return httpx.Response(200, json={"items": [item], "hasMore": False})
        if req.url.path == f"{BASE_PATH}/contracts/{tok}/child/ContractDocuments":
            return _pagina(100, True)
        if req.url.path == f"{BASE_PATH}/contracts":
            return _pagina(1, False)
        return httpx.Response(404)

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", contratos_vinculo=[], baixar=False,
                                           acordos_amostra=0), host_real=HOST)

    filho_chamadas = [u for u in chamadas if "/child/ContractDocuments" in u]
    assert len(filho_chamadas) == 3
    filho = r["contratos"]["9902"]["filhos"]["ContractDocuments"]
    assert filho["paginas_cortadas"] is True and filho["contagem"] == 300
    assert "erros_internos" not in r


def test_saida_por_link_simbolico_para_fora_e_recusada(tmp_path, monkeypatch):
    dados = (tmp_path / "dados").resolve()
    fora = (tmp_path / "fora").resolve()
    dados.mkdir()
    fora.mkdir()
    (dados / "atalho").symlink_to(fora, target_is_directory=True)
    monkeypatch.setattr(dc, "DADOS_DIR", dados)
    monkeypatch.setattr(dc, "Settings", Proibido)
    monkeypatch.setattr(dc, "OracleClient", Proibido)

    codigo = dc.main(["--saida", str(dados / "atalho" / "x"), "--confirmo-leitura-no-oracle"])

    assert codigo == 2
    assert not (fora / "x").exists()


def test_saida_com_dotdot_fora_de_backend_data_sai_2_sem_criar_nada(monkeypatch):
    fora = BACKEND_DIR / "data" / ".." / ".." / "descoberta-teste-fora-inexistente"
    monkeypatch.setattr(dc, "Settings", Proibido)
    monkeypatch.setattr(dc, "OracleClient", Proibido)

    assert dc.main(["--saida", str(fora)]) == 2
    assert not (BACKEND_DIR.parent / "descoberta-teste-fora-inexistente").exists()


@pytest.mark.parametrize("argumentos", [
    ["--contratos", "9902'or'1"],
    ["--filhos", "../x"],
    ["--valores-de", "Supplier,x y"],
    ["--amostra", "0"],
    ["--acordos-amostra", "101"],
])
def test_argumentos_invalidos_saem_2_antes_de_qualquer_leitura(monkeypatch, argumentos):
    monkeypatch.setattr(dc, "Settings", Proibido)
    monkeypatch.setattr(dc, "OracleClient", Proibido)

    assert dc.main(argumentos) == 2


@pytest.mark.anyio
async def test_todas_as_conexoes_ao_banco_sao_mode_ro(tmp_path, monkeypatch):
    banco = criar_banco(tmp_path / "contratos.db")
    uris: list[str] = []
    conectar_real = sqlite3.connect

    def espiao(alvo, *args, **kwargs):
        uris.append(str(alvo))
        return conectar_real(alvo, *args, **kwargs)

    monkeypatch.setattr(dc.sqlite3, "connect", espiao)
    acordos, modo = ler_acordos_do_piloto(banco)
    assert modo == "mode=ro" and len(acordos) == 2
    r = await rodar(OracleSimulado(), tmp_path, banco=banco)

    assert uris and all("mode=ro" in u for u in uris), uris
    assert r["banco_piloto"]["igual"] is True


@pytest.mark.anyio
async def test_banco_corrompido_nao_derruba_e_nao_vaza_conteudo(tmp_path):
    banco = tmp_path / "contratos.db"
    banco.write_bytes(b"x" * 5000 + b"CONTRATO-FICTICIO-SEM-CABECALHO")
    r = await rodar(OracleSimulado(), tmp_path, banco=banco)

    cruzamento = r["vinculo"]["cruzamento"]
    assert cruzamento["feito"] is False and cruzamento["motivo"] == "banco não lido"
    assert set(cruzamento["erro"]) == {"tipo", "http"}
    assert "erros_internos" not in r
    assert "CONTRATO-FICTICIO" not in (tmp_path / "saida" / "resumo.json").read_text(encoding="utf-8")


def test_procurar_vazamentos_nao_apaga_resumo_com_ids_e_hashes():
    sha = hashlib.sha256(b"documento ficticio").hexdigest()
    cpf_dentro_do_hash = "a" * 20 + "12345678909" + "b" * 20
    resumo = json.dumps({"Id": 300000012345678, "ContractId": 300000012340005, "sha256": sha,
                         "sha_com_trecho": cpf_dentro_do_hash, "tamanho": 1234, "total": 3,
                         "LastUpdateDate": "2025-06-01T10:00:00+00:00"}, ensure_ascii=False)
    assert procurar_vazamentos(resumo, HOST) == []


def test_extensao_nao_revela_pedaco_de_nome():
    assert extensao("Silva Fictícia.PDF") == "pdf"
    assert extensao("Contrato.Maria.Silva") == "(outra)"
    assert extensao("documento.da.Maria") == "(outra)"


@pytest.mark.anyio
async def test_codigo_com_email_faz_amostra_sumir_e_bloqueia_resumo(tmp_path):
    class OracleComEmailNoCodigo(OracleSimulado):
        def _emitir(self, corpo):
            def trocar(no):
                if isinstance(no, dict):
                    if no.get("ContractNumber") == "9902":
                        no["StsCode"] = "pessoa@exemplo.com"
                    for valor in no.values():
                        trocar(valor)
                elif isinstance(no, list):
                    for valor in no:
                        trocar(valor)
            trocar(corpo)
            return super()._emitir(corpo)

    r = await rodar(OracleComEmailNoCodigo(), tmp_path)
    saida = tmp_path / "saida"

    assert not (saida / "amostras" / "contracts-lista.json").exists()
    assert any(v["arquivo"] == "amostras/contracts-lista.json" for v in r["vazamentos"])
    assert codigo_de_saida(r) == 4
    assert "pessoa@exemplo.com" not in "\n".join(p.read_text(encoding="utf-8")
                                                 for p in saida.rglob("*") if p.is_file()
                                                 and "arquivos" not in p.relative_to(saida).parts)


@pytest.mark.anyio
async def test_redirecionamento_para_outro_host_nao_e_seguido(tmp_path):
    visitados: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        visitados.append(req.url.host)
        if req.url.host == HOST:
            return httpx.Response(302, headers={"Location": "https://sso.outro.test/login"})
        return httpx.Response(200, json={"items": [], "hasMore": False})

    async with _cliente(handler) as cliente:
        await executar(cliente, Opcoes(saida=tmp_path / "saida", baixar=False), host_real=HOST)

    assert "sso.outro.test" not in visitados


@pytest.mark.anyio
async def test_nome_de_arquivo_em_name_de_link_nao_vai_para_o_resumo(tmp_path):
    class OracleComNomeDeArquivoNoLink(OracleSimulado):
        def _emitir(self, corpo):
            def trocar(no):
                if isinstance(no, dict):
                    for chave, valor in no.items():
                        if chave == "links" and isinstance(valor, list):
                            for link in valor:
                                if isinstance(link, dict) and link.get("rel") == "enclosure":
                                    link["name"] = "9902-5.pdf"
                        trocar(valor)
                elif isinstance(no, list):
                    for valor in no:
                        trocar(valor)
            trocar(corpo)
            return super()._emitir(corpo)

    await rodar(OracleComNomeDeArquivoNoLink(), tmp_path)
    saida = tmp_path / "saida"
    for nome in ("resumo.json", "resumo.md"):
        assert "9902-5.pdf" not in (saida / nome).read_text(encoding="utf-8"), nome


def _com_self_com_query(fake: OracleSimulado):
    original = fake._emitir

    def emitir(corpo):
        def trocar(no):
            if isinstance(no, dict):
                for chave, valor in no.items():
                    if chave == "links" and isinstance(valor, list):
                        for link in valor:
                            if (isinstance(link, dict) and link.get("rel") == "self"
                                    and "/child/ContractTerms/" in str(link.get("href", ""))):
                                link["href"] = link["href"] + "?v=1"
                    trocar(valor)
            elif isinstance(no, list):
                for valor in no:
                    trocar(valor)
        trocar(corpo)
        return original(corpo)

    fake._emitir = emitir
    return fake


@pytest.mark.anyio
async def test_post_da_acao_so_vai_para_o_caminho_da_acao(tmp_path):
    fake = _com_self_com_query(OracleSimulado(sem_enclosure=True))
    await rodar(fake, tmp_path)

    posts = [u for m, u, _, _ in fake.requisicoes if m == "POST"]
    assert posts, "a ação deveria ter sido tentada (describe com as travas)"
    for url in posts:
        assert httpx.URL(url).path.endswith(f"/action/{NOME_ACAO}"), url


@pytest.mark.anyio
async def test_describe_com_so_uma_trava_nao_chama_a_acao(tmp_path):
    class DescribeComUmaTrava(OracleSimulado):
        def _describe(self):
            d = super()._describe()
            acao = d["resources"]["Contract"]["actions"][1]
            acao["parameters"] = [{"name": "lockTerms"}, {"name": "currentVersion"}]
            return d

    fake = DescribeComUmaTrava(sem_enclosure=True)
    r = await rodar(fake, tmp_path)

    assert not [m for m, _, _, _ in fake.requisicoes if m == "POST"]
    assert r["documento_principal"]["via"] == "nenhum"


@pytest.mark.anyio
async def test_corpo_da_acao_sem_currentversion_quando_describe_nao_lista(tmp_path):
    class DescribeSemCurrentVersion(OracleSimulado):
        def _describe(self):
            d = super()._describe()
            acao = d["resources"]["Contract"]["actions"][1]
            acao["parameters"] = [{"name": "lockTerms"}, {"name": "regenerateContractTerms"}]
            return d

    fake = DescribeSemCurrentVersion(sem_enclosure=True)
    await rodar(fake, tmp_path)

    corpos = [json.loads(c) for m, _, c, _ in fake.requisicoes if m == "POST"]
    assert corpos == [{"lockTerms": False, "regenerateContractTerms": False}]


@pytest.mark.anyio
@pytest.mark.parametrize("codigo", [401, 403])
async def test_403_e_401_no_passo_1_registram_negado_e_param(tmp_path, codigo):
    fake = OracleSimulado(falha_total=codigo)
    r = await rodar(fake, tmp_path)

    assert r["acesso"] == "negado" and r["erro"] == {"tipo": "OracleAuthErro", "http": codigo}
    assert len(fake.requisicoes) == 1
    assert codigo_de_saida(r) == 3


@pytest.mark.anyio
async def test_execucao_com_vazamento_nao_deixa_resumo_de_execucao_anterior(tmp_path):
    saida = tmp_path / "saida"
    await rodar(OracleSimulado(), tmp_path)
    assert (saida / "resumo.md").is_file()

    r = await rodar(OracleSimulado(contato_email="pessoa@exemplo.com"), tmp_path,
                    valores_de=frozenset({"ContactEmail"}))

    assert codigo_de_saida(r) == 4
    assert not (saida / "resumo.md").exists(), "resumo.md antigo ficou para trás e parece da execução atual"
    assert not (saida / "resumo.json").exists(), "resumo.json antigo ficou para trás e parece da execução atual"


def _cliente(handler) -> OracleClient:
    return OracleClient(BASE, "usuario", "credencial-ficticia", transport=httpx.MockTransport(handler),
                        max_tentativas=3, backoff_base=0.0)


def _lista_vazia() -> httpx.Response:
    return httpx.Response(200, json={"items": [], "hasMore": False})


def _salto(req: httpx.Request, destino: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": destino})


@pytest.mark.anyio
async def test_cadeia_de_redirecionamentos_no_mesmo_host_e_seguida_e_contada(tmp_path):
    visitados: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        visitados.append(req.url.host)
        salto = req.url.params.get("salto")
        if salto is None:
            return _salto(req, f"{BASE}/contracts?limit=1&totalResults=true&salto=1")
        if salto == "1":
            return httpx.Response(307, headers={"Location": f"{BASE}/contracts?limit=1&totalResults=true&salto=2"})
        return _lista_vazia()

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", baixar=False), host_real=HOST)

    assert r["acesso"] == "vazio"
    assert r["chamadas"]["redirecionamentos"] == 2
    assert set(visitados) == {HOST}


@pytest.mark.anyio
async def test_cadeia_que_sai_para_outro_host_no_segundo_salto_e_barrada(tmp_path):
    visitados: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        visitados.append(req.url.host)
        if req.url.host == HOST and req.url.params.get("salto") is None:
            return _salto(req, f"{BASE}/contracts?limit=1&totalResults=true&salto=1")
        if req.url.host == HOST:
            return _salto(req, "https://sso.outro.test/login")
        return _lista_vazia()

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", baixar=False), host_real=HOST)

    assert "sso.outro.test" not in visitados
    assert r["acesso"] == "erro" and r["erro"] == {"tipo": "UrlRecusada", "http": None}
    assert "outro.test" not in json.dumps(r, ensure_ascii=False)


@pytest.mark.anyio
async def test_location_relativa_no_mesmo_host_e_seguida(tmp_path):
    visitados: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        visitados.append(str(req.url))
        if req.url.params.get("rel") is None:
            return _salto(req, "/fscmRestApi/resources/11.13.18.05/contracts?limit=1&totalResults=true&rel=1")
        return _lista_vazia()

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", baixar=False), host_real=HOST)

    assert r["acesso"] == "vazio" and r["chamadas"]["redirecionamentos"] == 1
    assert all(u.startswith("https://oracle.test/") for u in visitados)


@pytest.mark.anyio
async def test_location_scheme_relative_para_outro_host_e_barrada(tmp_path):
    visitados: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        visitados.append(req.url.host)
        if req.url.host == HOST:
            return _salto(req, "//sso.outro.test/login")
        return _lista_vazia()

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", baixar=False), host_real=HOST)

    assert "sso.outro.test" not in visitados
    assert r["acesso"] == "erro" and r["erro"]["tipo"] == "UrlRecusada"


@pytest.mark.anyio
async def test_location_que_rebaixa_para_http_e_barrada(tmp_path):
    visitados: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        visitados.append(str(req.url))
        if req.url.scheme == "https":
            return _salto(req, "http://oracle.test/fscmRestApi/resources/11.13.18.05/contracts?limit=1")
        return _lista_vazia()

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", baixar=False), host_real=HOST)

    assert not [u for u in visitados if u.startswith("http://")]
    assert r["acesso"] == "erro" and r["erro"]["tipo"] == "UrlRecusada"


class OracleComHrefComFragmento(OracleSimulado):
    def _emitir(self, corpo):
        def trocar(no):
            if isinstance(no, dict):
                for chave, valor in no.items():
                    if chave == "links" and isinstance(valor, list):
                        for link in valor:
                            if (isinstance(link, dict) and link.get("rel") == "self"
                                    and "/child/ContractTerms/" in str(link.get("href", ""))):
                                link["href"] = link["href"] + "?v=1#x"
                    trocar(valor)
            elif isinstance(no, list):
                for valor in no:
                    trocar(valor)
        trocar(corpo)
        return super()._emitir(corpo)


@pytest.mark.anyio
async def test_href_com_fragmento_na_acao_sai_limpo_e_documento_sai_pela_acao(tmp_path):
    fake = OracleComHrefComFragmento(sem_enclosure=True)
    r = await rodar(fake, tmp_path)

    posts = [u for m, u, _, _ in fake.requisicoes if m == "POST"]
    assert posts and all("?" not in u and "#" not in u and u.endswith(f"/action/{NOME_ACAO}") for u in posts), posts
    assert r["documento_principal"]["via"] == "acao"


class OracleComNomesDeLinkEstranhos(OracleSimulado):
    def __init__(self, nome, **kw):
        super().__init__(**kw)
        self._nome = nome

    def _emitir(self, corpo):
        def trocar(no):
            if isinstance(no, dict):
                for chave, valor in no.items():
                    if chave == "links" and isinstance(valor, list):
                        for link in valor:
                            if isinstance(link, dict) and link.get("rel") == "enclosure":
                                link["name"] = self._nome
                                link["kind"] = True
                    trocar(valor)
            elif isinstance(no, list):
                for valor in no:
                    trocar(valor)
        trocar(corpo)
        return super()._emitir(corpo)


@pytest.mark.anyio
@pytest.mark.parametrize("nome", ["Contrato Ação", 987654321])
async def test_nome_estranho_de_link_vira_outro_nos_arquivos(tmp_path, nome):
    await rodar(OracleComNomesDeLinkEstranhos(nome), tmp_path)
    saida = tmp_path / "saida"
    textos = {p.name: p.read_text(encoding="utf-8") for p in saida.rglob("*")
              if p.is_file() and "arquivos" not in p.relative_to(saida).parts}

    assert "Ação" not in "".join(textos.values()) and "987654321" not in "".join(textos.values())
    resumo = json.loads(textos["resumo.json"])
    assert resumo["contratos"]["9902"]["filhos"]["ContractDocuments"]["nomes_enclosure"] == ["(outro)"]
    assert resumo["amostras_recusadas"] == []


@pytest.mark.anyio
@pytest.mark.parametrize("corpo", [
    '{"lockTerms": true, "regenerateContractTerms": false}',
    '{"lockTerms": "false", "regenerateContractTerms": false}',
    '{"lockTerms": false}',
    '{"lockTerms": 0, "regenerateContractTerms": false}',
    '{"lockTerms": false, "regenerateContractTerms": null}',
    'não é json',
    '[]',
])
async def test_guarda_recusa_corpo_de_acao_fora_do_padrao(corpo):
    chegou: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        chegou.append(req.method)
        return httpx.Response(200, json={})

    cliente = _cliente(handler)
    chamador = dc.Chamador(cliente)
    try:
        with pytest.raises(dc.AcaoRecusada):
            await cliente._enviar("POST", f"{BASE}/contracts/x/child/ContractTerms/y/action/{NOME_ACAO}",
                                  headers={"Content-Type": "application/vnd.oracle.adf.action+json"}, content=corpo)
    finally:
        await cliente.fechar()
    assert chegou == []
    assert chamador.contagem["recusadas"] == 1


@pytest.mark.anyio
async def test_guarda_deixa_passar_a_acao_com_travas_desligadas_e_versao_atual():
    chegou: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        chegou.append(req.method)
        return httpx.Response(200, json={})

    cliente = _cliente(handler)
    dc.Chamador(cliente)
    try:
        resp = await cliente._enviar(
            "POST", f"{BASE}/contracts/x/child/ContractTerms/y/action/{NOME_ACAO}",
            content='{"lockTerms": false, "regenerateContractTerms": false, "currentVersion": true}')
    finally:
        await cliente.fechar()
    assert resp.status_code == 200 and chegou == ["POST"]


@pytest.mark.anyio
@pytest.mark.parametrize("url", [
    f"{BASE}/contracts/x/child/ContractTerms/y/action/{NOME_ACAO}?x=1",
    f"{BASE}/contracts/x/child/ContractTerms/y",
    f"{BASE}/contracts/x/child/ContractTerms/y/action/downloadContractTermsInWord",
])
async def test_guarda_recusa_post_fora_do_caminho_da_acao(url):
    chegou: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        chegou.append(req.method)
        return httpx.Response(200, json={})

    cliente = _cliente(handler)
    dc.Chamador(cliente)
    try:
        with pytest.raises(dc.AcaoRecusada):
            await cliente._enviar("POST", url, content='{"lockTerms": false, "regenerateContractTerms": false}')
    finally:
        await cliente.fechar()
    assert chegou == []


@pytest.mark.anyio
async def test_redirect_307_do_post_da_acao_para_outra_url_e_barrado():
    chegou: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        chegou.append(str(req.url))
        if req.url.path.endswith(f"/action/{NOME_ACAO}"):
            return httpx.Response(307, headers={"Location": f"{BASE}/contracts/x/child/ContractTerms/y?v=1"})
        return httpx.Response(200, json={})

    cliente = _cliente(handler)
    dc.Chamador(cliente)
    try:
        with pytest.raises(dc.AcaoRecusada):
            await cliente._enviar("POST", f"{BASE}/contracts/x/child/ContractTerms/y/action/{NOME_ACAO}",
                                  content='{"lockTerms": false, "regenerateContractTerms": false}')
    finally:
        await cliente.fechar()
    assert len(chegou) == 1


@pytest.mark.anyio
async def test_mensagem_de_recusa_nao_leva_o_host():
    def handler(req: httpx.Request) -> httpx.Response:
        return _salto(req, "https://sso.outro.test/login")

    cliente = _cliente(handler)
    chamador = dc.Chamador(cliente)
    try:
        with pytest.raises(dc.UrlRecusada) as exc:
            await chamador.get(f"{BASE}/contracts")
    finally:
        await cliente.fechar()
    assert "outro.test" not in str(exc.value) and "outro.test" not in repr(exc.value)
    assert str(exc.value) == dc.MENSAGEM_URL_RECUSADA


@pytest.mark.anyio
async def test_cliente_reutilizado_nao_duplica_hooks_nem_mistura_contagem(tmp_path):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.params.get("v") is None:
            return _salto(req, str(req.url.copy_merge_params({"v": "1"})))
        return _lista_vazia()

    cliente = _cliente(handler)
    async with cliente:
        r1 = await executar(cliente, Opcoes(saida=tmp_path / "s1", baixar=False), host_real=HOST)
        r2 = await executar(cliente, Opcoes(saida=tmp_path / "s2", baixar=False), host_real=HOST)
        hooks_req = len(cliente._client.event_hooks["request"])
        hooks_resp = len(cliente._client.event_hooks["response"])

    assert hooks_req == 1 and hooks_resp == 1
    assert r1["chamadas"]["redirecionamentos"] == 1
    assert r2["chamadas"]["redirecionamentos"] == 1


@pytest.mark.anyio
async def test_limite_de_chamadas_continua_abortando_com_redirecionamentos(tmp_path):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.params.get("v") is None:
            return _salto(req, str(req.url.copy_merge_params({"v": "1"})))
        return httpx.Response(200, json={"items": [{"Id": 1, "ContractNumber": "N1", "MajorVersion": 1,
                                                   "links": []}], "hasMore": False, "totalResults": 1})

    async with _cliente(handler) as cliente:
        r = await executar(cliente, Opcoes(saida=tmp_path / "saida", max_chamadas=2, baixar=False), host_real=HOST)

    assert r["abortado"] == "limite de chamadas"
    assert "erros_internos" not in r
    assert r["chamadas"]["GET"] == 2 and r["chamadas"]["redirecionamentos"] >= 2


class OracleComEnclosureRedirecionado(OracleSimulado):
    def _responder(self, req: httpx.Request) -> httpx.Response:
        if "/enclosure/" in req.url.path and req.url.params.get("v") is None:
            return _salto(req, str(req.url.copy_merge_params({"v": "1"})))
        return super()._responder(req)


@pytest.mark.anyio
async def test_download_por_stream_do_enclosure_com_redirecionamento_continua_passando(tmp_path):
    r = await rodar(OracleComEnclosureRedirecionado(), tmp_path)

    assert r["documento_principal"]["via"] == "enclosure" and r["documento_principal"]["pdf"] is True
    assert r["chamadas"]["redirecionamentos"] >= 1
    assert (tmp_path / "saida" / "arquivos" / "principal-v5.pdf").read_bytes().startswith(b"%PDF-")


def test_vocabulario_so_deixa_nome_de_api():
    assert dc._vocabulario(None) is None
    assert dc._vocabulario("ContractTerms") == "ContractTerms"
    assert dc._vocabulario("AttachedDocFile") == "AttachedDocFile"
    for ruim in ["9902-5.pdf", "Contrato Ação", "Ação", "maria.silva", 987654321, True, "", " "]:
        assert dc._vocabulario(ruim) == "(outro)", repr(ruim)


def test_conferir_aceita_outro_so_no_vocabulario_de_link():
    conferir_esqueleto = dc.conferir_esqueleto
    assert conferir_esqueleto({"links": [{"rel": "child", "name": "(outro)", "kind": "(outro)",
                                          "href": "{BASE}/contracts/{id}"}]}) == []
    assert conferir_esqueleto({"Supplier": "(outro)"}) == ["Supplier"]
    assert conferir_esqueleto({"items": [{"name": "(outro)"}]}) == ["items[0].name"]
    assert conferir_esqueleto({"links": [{"name": "Contrato Ação"}]}) == ["links[0].name"]
    assert conferir_esqueleto({"links": [{"rel": 5}]}) == ["links[0].rel"]


def test_cli_erro_interno_sai_4_so_com_a_classe(tmp_path, monkeypatch, capsys):
    dados = (tmp_path / "dados").resolve()
    dados.mkdir()
    banco = criar_banco(dados / "contratos.db")
    cliente = _cliente(lambda req: httpx.Response(200, json={}))
    monkeypatch.setattr(dc, "DADOS_DIR", dados)
    monkeypatch.setattr(dc, "Settings", lambda: SimpleNamespace(oracle_url_efetiva=BASE))
    monkeypatch.setattr(dc, "OracleClient", SimpleNamespace(a_partir_de_settings=lambda s: cliente))

    async def explodir(cliente_, opcoes, host):
        raise RuntimeError("valor-secreto-interno")

    monkeypatch.setattr(dc, "_rodar_com_cliente", explodir)
    codigo = dc.main(["--saida", str(dados / "descoberta"), "--banco", str(banco), "--confirmo-leitura-no-oracle"])

    saida = capsys.readouterr()
    assert codigo == 4
    assert "Erro interno: RuntimeError" in saida.out
    assert "valor-secreto-interno" not in saida.out + saida.err


def test_cli_configuracao_invalida_em_outro_campo_mostra_so_o_nome(tmp_path, monkeypatch, capsys):
    real = dc.Settings
    dados = (tmp_path / "dados").resolve()
    dados.mkdir()
    banco = criar_banco(dados / "contratos.db")
    monkeypatch.setattr(dc, "DADOS_DIR", dados)
    monkeypatch.setattr(dc, "Settings", lambda: real(_env_file=None, oracle_max_tentativas="valor-invalido-x"))

    codigo = dc.main(["--saida", str(dados / "descoberta"), "--banco", str(banco), "--confirmo-leitura-no-oracle"])

    saida = capsys.readouterr()
    assert codigo == 2
    assert "oracle_max_tentativas" in saida.out
    assert "valor-invalido-x" not in saida.out + saida.err
