from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, TypeDecorator, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def agora_utc() -> datetime:
    return datetime.now(timezone.utc)


class DecimalTexto(TypeDecorator):
    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return str(Decimal(str(value)))

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(value)


class UTCDateTime(TypeDecorator):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=timezone.utc)


class Base(DeclarativeBase):
    pass


class Contrato(Base):
    __tablename__ = "contratos"

    agreement_header_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    agreement_number: Mapped[str | None] = mapped_column(String(100))
    procurement_bu: Mapped[str | None] = mapped_column(String(240))
    supplier: Mapped[str | None] = mapped_column(String(360))
    supplier_cnpj: Mapped[str | None] = mapped_column(String(240))
    status: Mapped[str | None] = mapped_column(String(80))
    status_code: Mapped[str | None] = mapped_column(String(80))
    start_date: Mapped[str | None] = mapped_column(String(30))
    end_date: Mapped[str | None] = mapped_column(String(30))
    amount: Mapped[Decimal | None] = mapped_column(DecimalTexto)
    currency: Mapped[str | None] = mapped_column(String(15))
    released_amount: Mapped[Decimal | None] = mapped_column(DecimalTexto)
    description: Mapped[str | None] = mapped_column(Text)
    revision_number: Mapped[int | None] = mapped_column(Integer)
    buyer: Mapped[str | None] = mapped_column(String(240))
    has_attachments: Mapped[bool] = mapped_column(Boolean, default=False)
    oracle_last_update: Mapped[str | None] = mapped_column(String(40))
    synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    origem: Mapped[str | None] = mapped_column(String(20))
    contract_id: Mapped[int | None] = mapped_column(Integer)
    intencao: Mapped[str | None] = mapped_column(String(30))
    tipo_contrato: Mapped[str | None] = mapped_column(String(240))
    parte_principal: Mapped[str | None] = mapped_column(String(360))
    fornecedor_id: Mapped[int | None] = mapped_column(Integer)
    valor_estimado: Mapped[Decimal | None] = mapped_column(DecimalTexto)
    pcd_nome: Mapped[str | None] = mapped_column(String(500))
    tipo_documento: Mapped[str | None] = mapped_column(String(80))
    href_item: Mapped[str | None] = mapped_column(Text)

    anexos: Mapped[list["Anexo"]] = relationship(back_populates="contrato", cascade="all, delete-orphan")


class Anexo(Base):
    __tablename__ = "anexos"

    attached_document_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    agreement_header_id: Mapped[int] = mapped_column(
        ForeignKey("contratos.agreement_header_id"), index=True
    )
    file_name: Mapped[str | None] = mapped_column(String(500))
    datatype_code: Mapped[str | None] = mapped_column(String(30))
    content_type: Mapped[str | None] = mapped_column(String(200))
    file_length: Mapped[int | None] = mapped_column(Integer)
    category: Mapped[str | None] = mapped_column(String(200))
    oracle_creation_date: Mapped[str | None] = mapped_column(String(40))
    oracle_last_update: Mapped[str | None] = mapped_column(String(40))
    file_contents_url: Mapped[str | None] = mapped_column(Text)
    local_path: Mapped[str | None] = mapped_column(Text)
    download_status: Mapped[str] = mapped_column(String(20), default="pendente")
    download_error: Mapped[str | None] = mapped_column(Text)
    texto_extraido: Mapped[str | None] = mapped_column(Text)
    paginas: Mapped[int | None] = mapped_column(Integer)
    texto_status: Mapped[str | None] = mapped_column(String(30))
    alterado_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    categoria: Mapped[str | None] = mapped_column(String(20))
    filho: Mapped[str | None] = mapped_column(String(40))
    versao_contrato: Mapped[int | None] = mapped_column(Integer)
    tipo_real: Mapped[str | None] = mapped_column(String(20))
    hash_sha256: Mapped[str | None] = mapped_column(String(64))
    leitura_origem: Mapped[str | None] = mapped_column(String(10))
    leitura_motivo: Mapped[str | None] = mapped_column(Text)
    leitura_versao: Mapped[int | None] = mapped_column(Integer)
    paginas_ocr: Mapped[int | None] = mapped_column(Integer)
    paginas_baixa_confianca: Mapped[int | None] = mapped_column(Integer)
    confianca_ocr_media: Mapped[float | None] = mapped_column(Float)
    duplicado_de: Mapped[int | None] = mapped_column(Integer)
    paginas_lidas: Mapped[list["PaginaAnexo"]] = relationship(
        back_populates="anexo", cascade="all, delete-orphan", passive_deletes=True,
        order_by="PaginaAnexo.numero",
    )

    contrato: Mapped[Contrato] = relationship(back_populates="anexos")


class PaginaAnexo(Base):
    __tablename__ = "paginas_anexo"
    __table_args__ = (UniqueConstraint("attached_document_id", "numero", name="uq_pagina_anexo_numero"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    attached_document_id: Mapped[int] = mapped_column(
        ForeignKey("anexos.attached_document_id", ondelete="CASCADE"), index=True
    )
    numero: Mapped[int] = mapped_column(Integer, nullable=False)
    origem: Mapped[str] = mapped_column(String(20), nullable=False)
    subdocumento: Mapped[str | None] = mapped_column(String(500))
    texto: Mapped[str] = mapped_column(Text, nullable=False)
    confianca_ocr: Mapped[float | None] = mapped_column(Float)
    caracteres: Mapped[int] = mapped_column(Integer, nullable=False)
    alertas: Mapped[str | None] = mapped_column(Text)

    anexo: Mapped["Anexo"] = relationship(back_populates="paginas_lidas")


class Analise(Base):
    __tablename__ = "analises"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agreement_header_id: Mapped[int] = mapped_column(
        ForeignKey("contratos.agreement_header_id"), index=True, unique=True
    )
    indice_reajuste: Mapped[str | None] = mapped_column(String(30))
    trecho_reajuste: Mapped[str | None] = mapped_column(Text)
    periodicidade_reajuste: Mapped[str | None] = mapped_column(String(30))
    tem_clausula_confidencialidade: Mapped[str | None] = mapped_column(String(30))
    trecho_confidencialidade: Mapped[str | None] = mapped_column(Text)
    menciona_lgpd: Mapped[bool | None] = mapped_column(Boolean)
    trecho_lgpd: Mapped[str | None] = mapped_column(Text)
    data_fim_vigencia_pdf: Mapped[str | None] = mapped_column(String(30))
    divergencia_vigencia: Mapped[bool | None] = mapped_column(Boolean)
    resumo: Mapped[str | None] = mapped_column(Text)
    confianca: Mapped[str | None] = mapped_column(String(10))
    precisa_revisao: Mapped[bool | None] = mapped_column(Boolean)
    revisado_por_humano: Mapped[bool] = mapped_column(Boolean, default=False)
    observacao_revisao: Mapped[str | None] = mapped_column(Text)
    modelo_usado: Mapped[str | None] = mapped_column(String(100))
    analisado_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    raw_json: Mapped[str | None] = mapped_column(Text)
    avisos: Mapped[str | None] = mapped_column(Text)
    ultimo_erro: Mapped[str | None] = mapped_column(Text)
    ultimo_erro_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revisado_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    motivo_sem_analise: Mapped[str | None] = mapped_column(Text)
    processado_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    prompt_versao: Mapped[str | None] = mapped_column(String(10))
    leitura_versao: Mapped[int | None] = mapped_column(Integer)
    hash_documentos: Mapped[str | None] = mapped_column(String(64))
    evidencias: Mapped[str | None] = mapped_column(Text)
    status_indice: Mapped[str | None] = mapped_column(String(20))
    status_confidencialidade: Mapped[str | None] = mapped_column(String(20))
    status_lgpd: Mapped[str | None] = mapped_column(String(20))
    status_vigencia: Mapped[str | None] = mapped_column(String(20))
    vigencia_tipo: Mapped[str | None] = mapped_column(String(30))
    vigencia_calculada: Mapped[bool | None] = mapped_column(Boolean)
    cobertura: Mapped[str | None] = mapped_column(String(20))
    motivos_cobertura: Mapped[str | None] = mapped_column(Text)
    contrato_principal_presente: Mapped[bool | None] = mapped_column(Boolean)
    resultado_v2: Mapped[str | None] = mapped_column(Text)
    pendencia_documentacao: Mapped[bool | None] = mapped_column(Boolean)
    motivos_revisao: Mapped[str | None] = mapped_column(Text)


class Conferencia(Base):
    __tablename__ = "conferencias"

    agreement_header_id: Mapped[int] = mapped_column(
        ForeignKey("contratos.agreement_header_id"), primary_key=True, autoincrement=False
    )
    indice_reajuste: Mapped[str | None] = mapped_column(String(30))
    tem_clausula_confidencialidade: Mapped[str | None] = mapped_column(String(30))
    menciona_lgpd: Mapped[bool | None] = mapped_column(Boolean)
    data_fim_vigencia_pdf: Mapped[str | None] = mapped_column(String(30))
    observacao: Mapped[str | None] = mapped_column(Text)
    atualizado_em: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tipo: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pendente", index=True)
    retomar_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    parametros: Mapped[str | None] = mapped_column(Text)
    total: Mapped[int] = mapped_column(Integer, default=0)
    processados: Mapped[int] = mapped_column(Integer, default=0)
    sucesso: Mapped[int] = mapped_column(Integer, default=0)
    erros: Mapped[int] = mapped_column(Integer, default=0)
    sem_ia: Mapped[int] = mapped_column(Integer, default=0)
    etapa_atual: Mapped[str | None] = mapped_column(Text)
    iniciado_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finalizado_em: Mapped[datetime | None] = mapped_column(UTCDateTime)
    log: Mapped[str | None] = mapped_column(Text)
