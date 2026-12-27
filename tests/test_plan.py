"""Pruebas del plan sin red ni Ollama: los servicios externos se sustituyen por dobles."""

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).parent.parent))

import orchestrator
from agents import UNKNOWN_DATE, CateringAgent, CostAgent, EventBrief, EventState
from orchestrator import CriticAgent, Orchestrator, _find_city, _regex_parse, _to_number, parse_brief
from services import geocoding, places

VENUE = {"name": "Sala Azul", "capacity": "N/D"}


def llm_returns(text):
    return patch("services.llm.generate", AsyncMock(return_value=text))


def http_returns(module, *responses):
    """Sustituye el cliente HTTP de un servicio. Devuelve (patch, peticiones recibidas)."""
    calls, pending = [], list(responses)

    def handler(request):
        calls.append(request)
        response = pending.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    real_client = httpx.AsyncClient

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    return patch.object(module.httpx, "AsyncClient", client), calls


class Parsing(unittest.IsolatedAsyncioTestCase):
    def test_city_from_text(self):
        cases = {
            "Boda en Sevilla en septiembre de 2027, 80 personas": "Sevilla",
            "Boda de 80 personas, estilo rústico, Valencia": "Valencia",
            "Quiero un espacio con jardín en Granada": "Granada",
            "boda en una finca de Toledo para 50 personas": "Toledo",
            "evento por la tarde en Bilbao": "Bilbao",
            "Boda en San Sebastián el 12 de junio de 2027": "San Sebastián",
            "Fiesta en la Costa Brava con catering": "Costa Brava",
            "Cena en San Lorenzo de El Escorial para 20": "San Lorenzo de El Escorial",
            "Boda en Jerez de la Frontera, 100 invitados": "Jerez de la Frontera",
            "boda en sevilla": "sevilla",
            "Boda en Valencia de 80 personas": "Valencia",
            "Congreso en A Coruña del 3 al 5 de mayo": "A Coruña",
            "Retiro en Castilla y León y catering incluido": "Castilla y León",
            "Cena en L'Hospitalet de Llobregat": "L'Hospitalet de Llobregat",
            "cumpleaños 40 invitados en marzo": "",
            "Boda en Septiembre, 80 personas": "",
            "celebrar en un espacio con jardín": "",
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(_find_city(text), expected)

    def test_numbers(self):
        cases = {
            15000: 15000, "15.000 €": 15000, "15,000": 15000, "15.000,50": 15000.5,
            "1.5k €": 1500, "1,5k": 1500, "15 mil": 15000, "80 personas": 80, "0 €": 0,
            None: None, "muchos": None, True: None, float("nan"): None, -5: None,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(_to_number(value), expected)

    def test_month_without_year_is_never_past(self):
        with patch.object(orchestrator, "datetime") as fake:
            fake.now.return_value = datetime(2026, 12, 27)
            self.assertEqual(_regex_parse("boda en marzo")["date"], "marzo 2027")
            self.assertEqual(_regex_parse("cena en diciembre")["date"], "diciembre 2026")
        self.assertNotIn("date", _regex_parse("fiesta para personas mayores"))

    async def test_text_is_respected_when_form_is_empty(self):
        with llm_returns(""):
            brief = await parse_brief(
                "Boda en Sevilla el 12 de septiembre de 2027", city_override="", date_override="")
        self.assertEqual((brief.city, brief.date), ("Sevilla", "12 septiembre 2027"))

    async def test_form_wins_when_filled(self):
        with llm_returns('{"city": "Sevilla", "date": "mayo 2027"}'):
            brief = await parse_brief(
                "Boda en Sevilla", city_override="Cádiz", date_override="2027-09-20")
        self.assertEqual((brief.city, brief.date), ("Cádiz", "20 septiembre 2027"))

    async def test_unknown_city_and_date_are_not_invented(self):
        with llm_returns(""):
            brief = await parse_brief("Boda de 80 personas")
        self.assertEqual((brief.city, brief.date), ("", UNKNOWN_DATE))

    async def test_odd_llm_output_does_not_break(self):
        text = "Boda en Sevilla, 80 personas, 15.000 €"
        for output in (
            '{"guests": "80 personas", "budget": "15.000 €"}',
            '{"guests": null, "budget": "ni idea", "style": ["a", "b"], "city": "<ciudad>"}',
            '{"guests": 0, "budget": 0, "city": {"n": 1}}',
            "no es json", "{roto}",
        ):
            with self.subTest(output), llm_returns(output):
                brief = await parse_brief(text)
                self.assertEqual((brief.city, brief.guests, brief.budget), ("Sevilla", 80, 15000))


class Critic(unittest.IsolatedAsyncioTestCase):
    async def validate(self, guests=80, budget=5000, style="rústico", **state_kwargs):
        state = EventState(
            brief=EventBrief(city="X", guests=guests, budget=budget, style=style),
            agenda="x", invitation="x", **{"venues": [VENUE], **state_kwargs})
        state.venue_cost = 35 * guests
        state.catering_cost = CateringAgent.cost_per_person(style) * guests
        await CostAgent().run(state)
        await CriticAgent().run(state)
        return state

    async def test_savings_match_cost_model(self):
        state = await self.validate(guests=80)
        fewer = await self.validate(guests=64)
        self.assertEqual(state.total_cost - fewer.total_cost, 1408)
        self.assertIn("€1.408", state.validation["suggestions"][0])
        casual = await self.validate(style="casual")
        self.assertEqual(state.total_cost - casual.total_cost, 880)
        self.assertIn("€880", state.validation["suggestions"][1])

    async def test_casual_is_not_suggested_to_casual(self):
        state = await self.validate(style="casual", budget=100)
        self.assertNotIn("casual", " ".join(state.validation["suggestions"]))

    async def test_zero_budget(self):
        state = await self.validate(budget=0)
        self.assertEqual(state.validation["status"], "REQUIERE REVISIÓN")

    async def test_unknown_capacity_is_reported(self):
        validation = (await self.validate(budget=50_000)).validation
        self.assertEqual(validation["status"], "FALTA COMPROBAR")
        self.assertIn("aforo", validation["pending"][0])

    async def test_small_venue_is_an_issue(self):
        venues = [{"name": "Mini", "capacity": "50"}]
        validation = (await self.validate(budget=50_000, venues=venues)).validation
        self.assertIn("capacidad", validation["issues"][0])

    async def test_no_contradiction_without_venues(self):
        validation = (await self.validate(budget=50_000, venues=[])).validation
        self.assertEqual(validation["status"], "REQUIERE REVISIÓN")
        self.assertNotIn("presupuesto", validation["summary"])


class Services(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        places._PLACES_CACHE.clear()
        geocoding._GEO_CACHE.clear()
        delay = patch.object(places, "_RETRY_DELAY", 0)
        delay.start()
        self.addCleanup(delay.stop)

    async def test_overpass_failure_is_not_cached(self):
        element = {"type": "node", "id": 1, "lat": 1, "lon": 1, "tags": {"name": "Sala"}}
        mock, calls = http_returns(
            places, httpx.Response(504), httpx.ConnectError("x"),
            httpx.Response(200, json={"elements": [element]}))
        with mock:
            with self.assertRaises(places.PlacesUnavailable):
                await places.search_event_venues(1, 1)
            self.assertEqual(len(await places.search_event_venues(1, 1)), 1)
        self.assertEqual(len(calls), 3)

    async def test_permanent_error_is_not_retried(self):
        mock, calls = http_returns(places, httpx.Response(400))
        with mock, self.assertRaises(places.PlacesUnavailable):
            await places.search_restaurants(1, 1)
        self.assertEqual(len(calls), 1)

    async def test_overpass_error_inside_200(self):
        bad = {"elements": [], "remark": "runtime error: Query timed out"}
        mock, _ = http_returns(
            places, httpx.Response(200, json=bad), httpx.Response(200, json=bad))
        with mock, self.assertRaises(places.PlacesUnavailable):
            await places.search_event_venues(1, 1)

    async def test_streets_are_not_cities(self):
        street = [{"class": "highway", "lat": "41", "lon": "1"}]
        mock, _ = http_returns(geocoding, httpx.Response(200, json=street))
        with mock, self.assertRaises(geocoding.GeocodingError):
            await geocoding.geocode_city("París")

    async def test_geocoder_down(self):
        mock, _ = http_returns(geocoding, *[httpx.ConnectError("x")] * 3)
        with mock:
            self.assertEqual(await geocoding.geocode_city("Valencia"), (39.4699, -0.3763))
            for city in ("Albacete", "Valencia de Don Juan"):
                with self.assertRaisesRegex(geocoding.GeocodingError, "no responde"):
                    await geocoding.geocode_city(city)


class Pipeline(unittest.IsolatedAsyncioTestCase):
    async def run_plan(self, text, venues=None, geocode=(39.4, -0.3)):
        def mock(value):
            failed = isinstance(value, Exception)
            return AsyncMock(side_effect=value) if failed else AsyncMock(return_value=value)

        with llm_returns(""), \
                patch("services.geocoding.geocode_city", mock(geocode)), \
                patch("services.places.search_event_venues", mock([VENUE] if venues is None else venues)), \
                patch("services.places.search_restaurants", mock([])):
            events = [event async for event in Orchestrator().run(text)]
        json.dumps(events)  # todo lo emitido debe ser serializable
        return events

    async def test_complete_plan(self):
        events = await self.run_plan("Boda en Valencia, 80 personas, 15.000 €")
        self.assertEqual(events[-1]["type"], "complete")
        last = {e["agent"]: e["status"] for e in events if e["type"] == "step"}
        self.assertEqual(set(last.values()), {"done"})

    async def test_zero_budget_completes(self):
        events = await self.run_plan("Fiesta en Valencia, 20 personas, 0 €")
        self.assertEqual(events[-1]["type"], "complete")

    async def test_missing_or_unknown_city_asks_for_it(self):
        missing = (await self.run_plan("Boda de 80 personas"))[-1]
        unknown = (await self.run_plan(
            "Boda en Narnia", geocode=geocoding.GeocodingError("No se encontró")))[-1]
        for event in (missing, unknown):
            self.assertEqual((event["type"], event["field"]), ("error", "city"))

    async def test_service_down_is_distinguished_from_no_results(self):
        down = (await self.run_plan("Boda en Valencia", places.PlacesUnavailable("x")))[-1]["data"]
        empty = (await self.run_plan("Boda en Valencia", []))[-1]["data"]
        self.assertTrue(down["venues_unavailable"])
        self.assertIn("no responde", down["warnings"][0])
        self.assertFalse(empty["venues_unavailable"])
        self.assertIn("No se encontraron", empty["warnings"][0])


if __name__ == "__main__":
    unittest.main()
