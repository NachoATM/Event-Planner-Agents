"""
Tarifas y proveedores habituales de quien organiza.

Se guardan en su navegador y llegan con cada petición: el servidor no los conserva.
Aquí se decide cuáles corresponden a un evento, según la zona y el aforo.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

import events
from agents import EventState, Extra, Price


def text(max_length: int, min_length: int = 0):
    return Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=min_length, max_length=max_length)]


Amount = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


class PriceData(BaseModel):
    amount: Amount
    per_person: bool = True

    def to_price(self) -> Price:
        return Price(self.amount, self.per_person)


class Provider(BaseModel):
    role: Literal["venue", "caterer", "service"]
    name: text(80, 1)
    zone: text(200) = ""              # vacía: cualquiera; varias, separadas por comas
    price: PriceData | None = None    # None: lo recomienda, pero sin tarifa fija
    capacity: int | None = Field(default=None, ge=1, le=100_000)  # solo locales
    always: bool = False              # solo servicios: se añade a todos los planes
    address: text(200) = ""

    def works_in(self, city: str) -> bool:
        zones = [events.plain(zone.strip()) for zone in self.zone.split(",") if zone.strip()]
        return not zones or events.plain(city.strip()) in zones


class Catalog(BaseModel):
    venue_rate: PriceData | None = None     # precio cuando el local elegido no tiene uno
    catering_rate: PriceData | None = None
    contingency_pct: Percent = 10
    providers: list[Provider] = Field(default=[], max_length=300)

    def prepare(self, state: EventState) -> None:
        """Precios habituales y servicios fijos. Va antes de buscar locales."""
        state.venue_rate = self.venue_rate and self.venue_rate.to_price()
        state.catering_rate = self.catering_rate and self.catering_rate.to_price()
        state.contingency_pct = self.contingency_pct
        state.extras = [
            Extra(p.price.amount, p.price.per_person, p.name) for p in self._in_zone("service", state)
            if p.always and p.price
        ]

    def add_places(self, role: str, state: EventState) -> None:
        """
        Pone los proveedores propios delante de los encontrados y elige el primero.
        Un local propio en el que no caben los invitados va al final.
        """
        own = self._in_zone(role, state)
        if not own:
            return
        found = state.venues if role == "venue" else state.restaurants
        by_name = {events.plain(place["name"]): place for place in found}
        fits, small = [], []
        for provider in own:
            # Si también está en OpenStreetMap se aprovechan su dirección, web y posición
            known = by_name.pop(events.plain(provider.name), {})
            too_small = provider.capacity is not None and provider.capacity < state.brief.guests
            (small if too_small else fits).append(_place(provider, known))
        places = [*fits, *by_name.values(), *small]
        if role == "venue":
            state.venues = places
            state.venue_price = _price(places[0])
        else:
            state.restaurants = places
            state.caterer = places[0]
            state.catering_price = _price(places[0])

    def _in_zone(self, role: str, state: EventState) -> list[Provider]:
        return [p for p in self.providers if p.role == role and p.works_in(state.brief.city)]


def _place(provider: Provider, known: dict) -> dict:
    return {
        **known,
        "name": provider.name,
        "type": "De tus tarifas",
        "kind": "custom",
        "fit": 100,
        "address": provider.address or known.get("address", ""),
        "capacity": str(provider.capacity or known.get("capacity", "N/D")),
        "needs_met": known.get("needs_met", []),
        "custom": True,
        "saved": True,  # viene de las tarifas, no se ha escrito en este plan
        "price": provider.price.model_dump() if provider.price else None,
    }


def _price(place: dict) -> Price | None:
    return Price(**place["price"]) if place.get("price") else None
