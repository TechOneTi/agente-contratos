import typing

import pytest
from pydantic import ValidationError

from app.leitura.modelo import (
    ALERTA_BAIXA_CONFIANCA,
    ORIGENS_LEITURA,
    ORIGENS_PAGINA,
    STATUS_DOCUMENTO,
    DocumentoLido,
    PaginaLida,
    resumo_leitura,
)


def pagina(numero=1, origem="nativo", texto="Texto sintético.", **extra) -> dict:
    return {"numero": numero, "origem": origem, "texto": texto, **extra}


def documento(**mudar) -> dict:
    base = {"tipo_real": "pdf", "status": "ok", "paginas": [pagina()]}
    base.update(mudar)
    return base


def mensagem(erro: ValidationError) -> str:
    return str(erro)


def test_constantes_batem_com_os_literais_dos_modelos():
    assert typing.get_args(PaginaLida.model_fields["origem"].annotation) == ORIGENS_PAGINA
    assert typing.get_args(DocumentoLido.model_fields["status"].annotation) == STATUS_DOCUMENTO
    assert ALERTA_BAIXA_CONFIANCA == "baixa_confianca"
    assert ORIGENS_LEITURA == ("nativo", "ocr", "misto", "email", "office", "texto")


def test_ida_e_volta_json():
    original = DocumentoLido.model_validate({
        "tipo_real": "pdf",
        "status": "ok",
        "paginas": [
            pagina(1, "nativo", "Primeira página sintética."),
            pagina(2, "ocr", "Página escaneada sintética.", confianca_ocr=62.5, alertas=[ALERTA_BAIXA_CONFIANCA]),
            pagina(3, "formulario", "Campo: valor fictício.", subdocumento="Formulário 1"),
        ],
        "metadados": {"divergencias_tipo": ["extensão '.png' indica png, mas o conteúdo é pdf"]},
    })
    volta = DocumentoLido.de_json(original.para_json())
    assert volta == original
    assert DocumentoLido.de_json(original.para_json().encode("utf-8")) == original


def test_regras_de_status():
    with pytest.raises(ValidationError) as ok_vazio:
        DocumentoLido.model_validate(documento(paginas=[]))
    assert "status 'ok' exige ao menos uma página lida" in mensagem(ok_vazio.value)

    with pytest.raises(ValidationError) as parcial_sem_motivo:
        DocumentoLido.model_validate(documento(status="parcial", motivo=None))
    assert "status 'parcial' exige o motivo" in mensagem(parcial_sem_motivo.value)

    with pytest.raises(ValidationError) as nao_lido_sem_motivo:
        DocumentoLido.model_validate(documento(status="nao_lido", paginas=[], motivo=None))
    assert "status 'nao_lido' exige o motivo" in mensagem(nao_lido_sem_motivo.value)

    valido = DocumentoLido.model_validate(documento(status="nao_lido", paginas=[], motivo="PDF protegido por senha"))
    assert valido.paginas == [] and valido.motivo == "PDF protegido por senha"
    assert DocumentoLido.model_validate(documento()).motivo is None


def test_paginas_crescentes():
    for numeros in ([1, 3, 3], [2, 1]):
        paginas = [pagina(n) for n in numeros]
        with pytest.raises(ValidationError) as erro:
            DocumentoLido.model_validate(documento(paginas=paginas))
        assert "números de página precisam ser crescentes e sem repetição" in mensagem(erro.value)
    with pytest.raises(ValidationError) as com_repeticao:
        DocumentoLido.model_validate(documento(paginas=[pagina(1), pagina(3), pagina(3)]))
    assert "(recebido: 1, 3, 3)" in mensagem(com_repeticao.value)

    aceito = DocumentoLido.model_validate(documento(paginas=[pagina(1), pagina(2), pagina(5)]))
    assert [p.numero for p in aceito.paginas] == [1, 2, 5]


@pytest.mark.parametrize("alteracao, trecho", [
    ({"origem": "invalida"}, "origem"),
    ({"numero": 0}, "numero"),
    ({"confianca_ocr": 101}, "confianca_ocr"),
    ({"confianca_ocr": float("nan")}, "confianca_ocr"),
    ({"campo_extra": "x"}, "campo_extra"),
])
def test_campos_invalidos_da_pagina(alteracao, trecho):
    dados = {**pagina(), **alteracao}
    with pytest.raises(ValidationError) as erro:
        DocumentoLido.model_validate(documento(paginas=[dados]))
    assert trecho in mensagem(erro.value)


def test_tipo_real_desconhecido():
    with pytest.raises(ValidationError) as erro:
        DocumentoLido.model_validate(documento(tipo_real="xyz"))
    assert "tipo_real desconhecido: 'xyz'" in mensagem(erro.value)


def test_campo_extra_no_documento_e_status_invalido():
    with pytest.raises(ValidationError):
        DocumentoLido.model_validate(documento(campo_extra=1))
    with pytest.raises(ValidationError):
        DocumentoLido.model_validate(documento(status="quase"))


def test_json_malformado_vira_validation_error():
    with pytest.raises(ValidationError):
        DocumentoLido.de_json('{"tipo_real": "pdf", ')


def test_erro_de_validacao_nao_repete_o_texto_do_contrato():
    segredo = "CLAUSULA-SECRETA-NAO-PODE-IR-PARA-LOG"
    with pytest.raises(ValidationError) as erro:
        DocumentoLido.model_validate(documento(paginas=[pagina(origem="invalida", texto=segredo)]))
    assert segredo not in mensagem(erro.value)
    with pytest.raises(ValidationError) as erro_json:
        DocumentoLido.de_json('{"tipo_real": "pdf", "status": "ok", "paginas": [{"numero": 0, "origem": "nativo", '
                              f'"texto": "{segredo}"}}]}}')
    assert segredo not in str(erro_json.value)


def pagina_com(origem, confianca=None, alertas=None, numero=1):
    return PaginaLida(numero=numero, origem=origem, texto="x", confianca_ocr=confianca, alertas=alertas or [])


@pytest.mark.parametrize("paginas, esperado", [
    ([], (None, 0, 0, None)),
    ([pagina_com("nativo")], ("nativo", 0, 0, None)),
    ([pagina_com("nativo"), pagina_com("formulario", numero=2)], ("nativo", 0, 0, None)),
    ([pagina_com("ocr", 90.0), pagina_com("ocr", 80.5, numero=2), pagina_com("ocr", 82.0, numero=3)],
     ("ocr", 3, 0, 84.2)),
    ([pagina_com("nativo"), pagina_com("ocr", 60.0, [ALERTA_BAIXA_CONFIANCA], numero=2)],
     ("misto", 1, 1, 60.0)),
    ([pagina_com("email")], ("email", 0, 0, None)),
    ([pagina_com("email"), pagina_com("ocr", 70.0, numero=2)], ("misto", 1, 0, 70.0)),
    ([pagina_com("office")], ("office", 0, 0, None)),
    ([pagina_com("texto")], ("texto", 0, 0, None)),
    ([pagina_com("office"), pagina_com("texto", numero=2)], ("misto", 0, 0, None)),
    ([pagina_com("ocr", 40.0, [ALERTA_BAIXA_CONFIANCA]), pagina_com("ocr", 55.0, [ALERTA_BAIXA_CONFIANCA], numero=2)],
     ("ocr", 2, 2, 47.5)),
])
def test_resumo_leitura(paginas, esperado):
    doc = DocumentoLido(tipo_real="pdf", status="ok" if paginas else "nao_lido",
                        motivo=None if paginas else "sem texto", paginas=paginas)
    r = resumo_leitura(doc)
    assert (r.leitura_origem, r.paginas_ocr, r.paginas_baixa_confianca, r.confianca_ocr_media) == esperado
