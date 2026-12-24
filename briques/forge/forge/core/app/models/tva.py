"""S286 — tables de la franchise TVA (les autres modèles sont dans `generated.py`)."""
from __future__ import annotations

import datetime
import decimal
import uuid
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, Text, UniqueConstraint, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.generated import Base


class Encaissements(Base):
    __tablename__ = "encaissements"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[str] = mapped_column(Text)
    facture_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("factures_docs.id", ondelete="RESTRICT"), index=True)
    siren: Mapped[str] = mapped_column(Text, server_default=text("''"), index=True)
    jour: Mapped[datetime.date] = mapped_column(Date)
    montant_ttc: Mapped[decimal.Decimal] = mapped_column(Numeric(14, 2))
    montant_ht: Mapped[decimal.Decimal] = mapped_column(Numeric(14, 2))
    nature: Mapped[str] = mapped_column(Text, server_default=text("'services'"))
    moyen: Mapped[str] = mapped_column(Text, server_default=text("''"))
    note: Mapped[str] = mapped_column(Text, server_default=text("''"))
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=text("now()"))


class TvaReglages(Base):
    __tablename__ = "tva_reglages"

    siren: Mapped[str] = mapped_column(Text, primary_key=True)
    proprietaire: Mapped[str] = mapped_column(Text, primary_key=True)
    forme: Mapped[str] = mapped_column(Text, server_default=text("'micro'"))
    forme_depuis: Mapped[Optional[datetime.date]] = mapped_column(Date)
    debut_activite: Mapped[datetime.date] = mapped_column(Date)
    nature: Mapped[str] = mapped_column(Text, server_default=text("'services'"))
    rattachement: Mapped[str] = mapped_column(Text, server_default=text("'BNC'"))
    statut: Mapped[str] = mapped_column(Text, server_default=text("'franchise'"))
    option_demandee: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    date_effet: Mapped[Optional[datetime.date]] = mapped_column(Date)
    numero_tva: Mapped[str] = mapped_column(Text, server_default=text("''"))
    email_alerte: Mapped[str] = mapped_column(Text, server_default=text("''"))


class TvaJournal(Base):
    """Ajout seul : aucune route ne modifie ni ne supprime ces lignes."""
    __tablename__ = "tva_journal"
    __table_args__ = (UniqueConstraint("siren", "proprietaire", "cle", name="tva_journal_cle"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, server_default=text("gen_random_uuid()"))
    siren: Mapped[str] = mapped_column(Text, index=True)
    proprietaire: Mapped[str] = mapped_column(Text)
    jour: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=text("now()"))
    auteur: Mapped[str] = mapped_column(Text, server_default=text("''"))
    evenement: Mapped[str] = mapped_column(Text)
    cle: Mapped[Optional[str]] = mapped_column(Text)
    ancien: Mapped[str] = mapped_column(Text, server_default=text("''"))
    nouveau: Mapped[str] = mapped_column(Text, server_default=text("''"))
    cumul: Mapped[decimal.Decimal] = mapped_column(Numeric(14, 2), server_default=text("0"))
