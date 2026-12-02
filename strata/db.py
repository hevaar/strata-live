from __future__ import annotations
import os
from datetime import datetime, timezone, date
from sqlalchemy import (create_engine, String, Text, Integer, Float, Boolean, DateTime,
                        Date, JSON, UniqueConstraint, Index)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./strata.db")
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
# Supabase requires TLS. SQLite uses its own local connection argument.
if DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}
else:
    connect_args = {"sslmode": os.getenv("DB_SSLMODE", "require")}
engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Article(Base):
    __tablename__ = "articles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    source_name: Mapped[str] = mapped_column(String(200), index=True)
    source_type: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)
    theatre_tags: Mapped[list] = mapped_column(JSON, default=list)
    source_quality: Mapped[str] = mapped_column(String(1), default="U")
    review_status: Mapped[str] = mapped_column(String(30), default="Unreviewed", index=True)
    confidence: Mapped[str] = mapped_column(String(20), default="Unassessed")
    severity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    domain: Mapped[str | None] = mapped_column(String(50), nullable=True)
    analyst_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    alternative_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    corroboration_sources: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_group_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    priority_review: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    alert_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw: Mapped[dict | None] = mapped_column(JSON, nullable=True)


Index("ix_articles_collected_source", Article.collected_at, Article.source_name)


class Assessment(Base):
    __tablename__ = "assessments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    theatre_id: Mapped[str] = mapped_column(String(50), index=True)
    domain_id: Mapped[str] = mapped_column(String(50), index=True)
    assessment_date: Mapped[date] = mapped_column(Date, default=date.today)
    severity: Mapped[int] = mapped_column(Integer)
    confidence: Mapped[str] = mapped_column(String(20))
    trend: Mapped[str] = mapped_column(String(20), default="Stable")
    evidence_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_urls: Mapped[str | None] = mapped_column(Text, nullable=True)
    alternative_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    __table_args__ = (UniqueConstraint("theatre_id", "domain_id", "assessment_date", name="uq_assessment_domain_day"),)


class SourceHealth(Base):
    __tablename__ = "source_health"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_name: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    last_attempt: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    last_success: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    items_added: Mapped[int] = mapped_column(Integer, default=0)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)

class AppState(Base):
    __tablename__ = "app_state"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AssessmentOverride(Base):
    __tablename__ = "assessment_overrides"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    theatre_id: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    trigger_id: Mapped[str] = mapped_column(String(30))
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    analyst_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    corroboration_sources: Mapped[str | None] = mapped_column(Text, nullable=True)
    qualification: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
