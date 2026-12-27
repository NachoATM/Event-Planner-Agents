"""
Edición de un plan ya generado: recálculo y regeneración de textos.

El servidor no guarda planes. El navegador envía los datos vigentes y recibe
costes, validación y plantillas calculados con los mismos agentes que el plan
inicial, de modo que las reglas no se duplican en JavaScript.
"""

import asyncio
import logging
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

import events
from agents import (
    AgendaAgent,
    CostAgent,
    CriticAgent,
    EventBrief,
    EventState,
    Extra,
    GuestAgent,
    Price,
)
from parsing import normalize_date

logger = logging.getLogger(__name__)

_TEXT_LIMIT = 90  # segundos para regenerar un texto antes de usar la plantilla


def _text(max_length: int, min_length: int = 0):
    return Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=min_length, max_length=max_length)]


class BriefData(BaseModel):
    """Ficha del evento, tal como la confirma el usuario."""
    event_type: str = ""
    city: _text(100, 1)
    guests: int = Field(ge=1, le=100_000)
    budget: float = Field(ge=0, le=1e9, allow_inf_nan=False)
    date: _text(80) = ""
    style: _text(60, 1)
    needs: list[str] = []
    raw_text: _text(2000) = ""
    assumed: list[Literal["event_type", "guests", "budget", "style"]] = []

    @field_validator("event_type")
    @classmethod
    def known_type(cls, v: str) -> str:
        if v and v not in events.EVENT_TYPES:
            raise ValueError("Tipo de evento desconocido")
        return v

    @field_validator("needs")
    @classmethod
    def known_needs(cls, v: list[str]) -> list[str]:
        if set(v) - set(events.NEEDS):
            raise ValueError("Requisito desconocido")
        return v

    def to_brief(self) -> EventBrief:
        """Lanza BriefError si la fecha no existe o ya ha pasado."""
        return EventBrief(**{**self.model_dump(), "date": normalize_date(self.date)})


class PlaceData(BaseModel):
    """Local o catering elegido. Con custom=True lo ha escrito el usuario."""
    name: _text(200, 1)
    type: _text(60) = ""
    kind: _text(30) = ""
    fit: int = 100
    capacity: _text(30) = "N/D"
    needs_met: list[str] = []
    custom: bool = False


class PriceData(BaseModel):
    amount: float = Field(ge=0, le=1e9, allow_inf_nan=False)
    per_person: bool = True


class ExtraData(PriceData):
    label: _text(80, 1)


class PlanData(BaseModel):
    brief: BriefData
    venue: PlaceData | None = None
    caterer: PlaceData | None = None


class UpdateRequest(PlanData):
    venue_price: PriceData | None = None      # None → precio estimado
    catering_price: PriceData | None = None
    extras: list[ExtraData] = Field(default=[], max_length=30)
    contingency_pct: float = Field(default=10, ge=0, le=100, allow_inf_nan=False)


class TextRequest(PlanData):
    kind: Literal["agenda", "invitation"]


def _state(data: PlanData) -> EventState:
    return EventState(
        brief=data.brief.to_brief(),
        venues=[data.venue.model_dump()] if data.venue else [],
        caterer=data.caterer.model_dump() if data.caterer else None,
    )


async def update_plan(data: UpdateRequest) -> dict:
    """Recalcula costes, validación y plantillas. No usa el LLM ni la red."""
    state = _state(data)
    state.venue_price = Price(**data.venue_price.model_dump()) if data.venue_price else None
    state.catering_price = Price(**data.catering_price.model_dump()) if data.catering_price else None
    state.extras = [Extra(**extra.model_dump()) for extra in data.extras]
    state.contingency_pct = data.contingency_pct

    AgendaAgent().fallback(state)
    GuestAgent().fallback(state)
    await CostAgent().run(state)
    await CriticAgent().run(state)
    return {
        "date": state.brief.date,
        "costs": state.costs,
        "total_cost": state.total_cost,
        "within_budget": state.within_budget,
        "validation": state.validation,
        "templates": {"agenda": state.agenda, "invitation": state.invitation},
    }


async def regenerate_text(data: TextRequest) -> dict:
    """Vuelve a redactar un solo texto. Sin modelo disponible devuelve la plantilla."""
    state = _state(data)
    agent = AgendaAgent() if data.kind == "agenda" else GuestAgent()
    try:
        async with asyncio.timeout(_TEXT_LIMIT):
            await agent.run(state)
    except TimeoutError:
        logger.warning("Agente '%s': agotados sus %d s", agent.name, _TEXT_LIMIT)
        agent.fallback(state)
    return {
        "text": getattr(state, data.kind),
        "source": getattr(state, f"{data.kind}_source"),
    }


def options() -> dict:
    """Valores que la interfaz ofrece al editar la ficha."""
    return {
        "event_types": {"": events.GENERIC.label} | {k: t.label for k, t in events.EVENT_TYPES.items()},
        "needs": {k: n.label for k, n in events.NEEDS.items()},
    }
