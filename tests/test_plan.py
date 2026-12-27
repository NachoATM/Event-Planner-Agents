"""Pruebas del plan sin red ni Ollama: los servicios externos se sustituyen por dobles."""

import asyncio
import json
import logging
import sys
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

import events
import orchestrator
import parsing
from agents import UNKNOWN_DATE, CostAgent, CriticAgent, EventBrief, EventState
from catalog import Catalog, Provider
from orchestrator import Orchestrator
from parsing import BriefError, parse_brief
from services import geocoding, places, store

logging.disable(logging.CRITICAL)  # sin ruido en consola ni en logs/app.log

VENUE = {"name": "Sala Azul", "capacity": "N/D"}


def osm(name, lat=1.0, lon=1.0, **tags):
    tags = {k.replace("__", ":"): v for k, v in tags.items()}
    return {"type": "node", "id": 1, "lat": lat, "lon": lon, "tags": {"name": name, **tags}}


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


class Today(date):
    """Fecha fija para que las pruebas no caduquen."""

    @classmethod
    def today(cls):
        return cls(2026, 12, 27)


class Parsing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixed = patch.object(parsing, "date", Today)
        fixed.start()
        self.addCleanup(fixed.stop)

    def check(self, function, cases):
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(function(text), expected)

    def test_city(self):
        self.check(parsing._find_city, {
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
            "Cena en Navidad en Cuenca": "Cuenca",
            "cumpleaños 40 invitados en marzo": "",
            "Boda en Septiembre, 80 personas": "",
            "celebrar en un espacio con jardín": "",
        })

    def test_guests(self):
        self.check(parsing._find_guests, {
            "Boda de 80 personas": 80,
            "congreso de 1.500 personas": 1500,
            "15000 asistentes": 15000,
            "Boda para 80, en Málaga": 80,
            "cena para unas 30": 30,
            "60 invitadas": 60,
            "Cumpleaños de 8 años, 25 niños": 25,
            "10 niños y 80 invitados": 80,
            "presupuesto para 15.000 €": None,
            "boda para 2027": None,
            "retiro para 3 días": None,
            "cena para 12 de mayo": None,
            "Boda en Sevilla": None,
        })

    def test_budget(self):
        self.check(parsing._find_budget, {
            "15.000 €": 15000, "15,000 €": 15000, "15000 euros": 15000, "€15000": 15000,
            "15k €": 15000, "1.5k €": 1500, "15 mil euros": 15000, "0 €": 0,
            "presupuesto de 15000": 15000,
            "presupuesto máximo de 15.000 €, 80 personas": 15000,
            "menú de 50 € por persona, presupuesto 12.000 €": 12000,
            "local 2.000 €, catering 5.000 €": 5000,
            "presupuesto 8.000 €, señal de 10.000 €": 8000,
            "menú de 50 € por persona": None,
            "presupuesto para 80 personas": None,
            "presupuesto ajustado, el 20 de mayo": None,
        })

    def test_style(self):
        self.check(parsing._find_style, {
            "cena informal": "casual", "cena formal": "formal", "boda rústica": "rústico",
            "fiesta campestre": "campestre", "RUSTICO": "rústico", "eventos elegantes": "elegante",
            "una comida": None,
        })

    def test_date(self):
        self.check(parsing._find_date, {
            "boda en marzo": "marzo de 2027",
            "cena en diciembre": "diciembre de 2026",
            "el 20 de diciembre": "20 de diciembre de 2027",
            "12 de septiembre de 2027": "12 de septiembre de 2027",
            "el 20/09/2027": "20 de septiembre de 2027",
            "fiesta para personas mayores": None,
        })
        for text in ("boda en mayo de 2024", "el 01/02/2020", "31 de febrero de 2027"):
            with self.subTest(text), self.assertRaises(BriefError) as caught:
                parsing._find_date(text)
            self.assertEqual(caught.exception.field, "date")

    def test_numbers(self):
        self.check(parsing._to_number, {
            15000: 15000, "15.000,50": 15000.5, "1,5k": 1500, "80 personas": 80,
            None: None, "muchos": None, True: None, float("nan"): None, -5: None,
        })

    async def test_text_is_respected_when_form_is_empty(self):
        with llm_returns(""):
            brief = await parse_brief("Boda en Sevilla el 12 de septiembre de 2027", city_override="")
        self.assertEqual((brief.city, brief.date), ("Sevilla", "12 de septiembre de 2027"))

    async def test_form_wins_when_filled(self):
        with llm_returns('{"city": "Sevilla"}'):
            brief = await parse_brief(
                "Boda en Sevilla en mayo", city_override="Cádiz", date_override=date(2027, 9, 20))
        self.assertEqual((brief.city, brief.date), ("Cádiz", "20 de septiembre de 2027"))

    async def test_missing_data_is_marked_as_assumed(self):
        with llm_returns(""):
            brief = await parse_brief("Boda de 80 personas")
        self.assertEqual((brief.city, brief.date), ("", UNKNOWN_DATE))
        self.assertEqual(brief.assumed, ["budget", "style"])
        self.assertEqual(brief.event_type, "boda")

    async def test_llm_fills_what_rules_miss(self):
        output = '{"city": "cuenca", "guests": 80, "budget": 9000, "date": "Semana Santa", "style": "hippie"}'
        with llm_returns(output):
            brief = await parse_brief("boda en cuenca en Semana Santa, ochenta invitados, nueve mil euros")
        self.assertEqual(
            (brief.city, brief.guests, brief.budget, brief.date, brief.style, brief.assumed),
            ("cuenca", 80, 9000, "Semana Santa", "hippie", []))

    async def test_llm_cannot_override_or_invent(self):
        output = '{"city": "Madrid", "guests": 200, "budget": 1, "date": "mayo 2024"}'
        with llm_returns(output):
            brief = await parse_brief("Boda en Sevilla, 80 personas, 15.000 €")
        self.assertEqual(
            (brief.city, brief.guests, brief.budget, brief.date), ("Sevilla", 80, 15000, UNKNOWN_DATE))
        with llm_returns(output):
            brief = await parse_brief("Boda en Sevilla")
        self.assertEqual(brief.assumed, ["guests", "budget", "style"])

    async def test_odd_llm_output_does_not_break(self):
        for output in (
            '{"guests": "80 personas", "budget": "15.000 €"}',
            '{"guests": null, "budget": "ni idea", "style": ["a", "b"], "city": "<ciudad>"}',
            '{"guests": 0, "budget": 0, "city": {"n": 1}}',
            '```json\n{"guests": 80}\n```',
            "no es json", "{roto}", "}{",
        ):
            with self.subTest(output), llm_returns(output):
                brief = await parse_brief("Boda en Sevilla")
                self.assertEqual(brief.city, "Sevilla")
                self.assertIn(brief.guests, (50, 80))


class Events(unittest.TestCase):
    def test_event_type(self):
        cases = {
            "Boda de 80 personas con cena": "boda",
            "Catering y cena para nuestras bodas de oro": "familiar",
            "cena de cumpleaños": "cumpleanos",
            "Primera comunión de Ana": "familiar",
            "cena de empresa": "cena",
            "evento de empresa con cena": "empresa",
            "congreso con comida incluida": "congreso",
            "jornadas de la comunidad": "congreso",
            "algo en Cádiz": None,
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(events.find_event_type(text), expected)

    def test_needs(self):
        cases = {
            "con jardín y parking": ["exterior", "aparcamiento"],
            "acceso en silla de ruedas, menú vegano": ["accesible", "vegetariano"],
            "cumpleaños de 8 años": ["infantil"],
            "cumpleaños de 48 años sin jardín": [],
            "no necesitamos alojamiento": [],
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(events.find_needs(text), expected)

    def test_every_venue_kind_exists(self):
        for event in (*events.EVENT_TYPES.values(), events.GENERIC):
            self.assertLessEqual(set(event.venues), set(places.VENUE_KINDS))


class Ranking(unittest.IsolatedAsyncioTestCase):
    async def names(self, elements, event_key, needs=(), search=places.search_event_venues):
        args = (event_key, list(needs)) if search is places.search_event_venues else (list(needs),)
        with patch.object(places, "_zone", AsyncMock(return_value=elements)):
            return [p["name"] for p in await search(1.0, 1.0, *args)]

    async def test_order_depends_on_event_type(self):
        elements = [
            osm("Centro Social", amenity="community_centre"),
            osm("Hotel Sol", tourism="hotel", website="https://x.es"),
            osm("Palacio de Congresos", amenity="conference_centre"),
            osm("Finca Azul", amenity="events_venue"),
        ]
        self.assertEqual(await self.names(elements, "boda"), ["Finca Azul", "Hotel Sol", "Centro Social"])
        self.assertEqual((await self.names(elements, "congreso"))[0], "Palacio de Congresos")

    async def test_unsuitable_places_are_dropped(self):
        elements = [
            osm("Tanatorio Sur", amenity="community_centre"),
            osm("Centro de Mayores", amenity="community_centre"),
            osm("Salón de actos", amenity="events_venue"),
            osm("Circus Kids", amenity="events_venue"),
            osm("Hostal Paco", tourism="hotel", website="https://x.es"),
        ]
        self.assertEqual(await self.names(elements, "boda"), [])
        with patch.object(places, "_zone", AsyncMock(return_value=elements)):
            found = await places.search_event_venues(1.0, 1.0, "cumpleanos", ["infantil"])
        self.assertEqual([(v["name"], v["needs_met"]) for v in found], [("Circus Kids", ["infantil"])])

    async def test_confirmed_needs_and_distance_count(self):
        far = osm("Lejos", lat=1.08, amenity="events_venue")
        near = osm("Cerca", amenity="events_venue")
        garden = osm("Jardín", lat=1.08, amenity="events_venue", outdoor_seating="yes")
        self.assertEqual(await self.names([far, near], "boda"), ["Cerca", "Lejos"])
        self.assertEqual((await self.names([near, garden], "boda", ["exterior"]))[0], "Jardín")

    async def test_caterers_before_restaurants(self):
        elements = [
            osm("Burger", amenity="restaurant", phone="1", cuisine="burger"),
            osm("Casa Pepe", amenity="restaurant", website="https://x.es", cuisine="regional"),
            osm("Catering Lupe", craft="caterer"),
        ]
        self.assertEqual(
            await self.names(elements, "", search=places.search_restaurants), ["Catering Lupe", "Casa Pepe"])

    async def test_address_is_readable(self):
        elements = [osm("Sala", amenity="events_venue", addr__street="Calle Mayor",
                        addr__housenumber="3", addr__city="Madrid")]
        with patch.object(places, "_zone", AsyncMock(return_value=elements)):
            self.assertEqual((await places.search_event_venues(1, 1))[0]["address"], "Calle Mayor 3, Madrid")

    async def test_website_must_be_http(self):
        elements = [osm("Sala", amenity="events_venue", website="javascript:alert(1)")]
        with patch.object(places, "_zone", AsyncMock(return_value=elements)):
            self.assertEqual((await places.search_event_venues(1, 1))[0]["website"], "")


class Critic(unittest.IsolatedAsyncioTestCase):
    async def validate(self, guests=80, budget=5000, style="rústico", **state_kwargs):
        state = EventState(
            brief=EventBrief(city="X", guests=guests, budget=budget, style=style),
            agenda="x", invitation="x", **{"venues": [VENUE], **state_kwargs})
        await CostAgent().run(state)
        await CriticAgent().run(state)
        return state

    async def test_savings_match_cost_model(self):
        state = await self.validate(guests=80)
        fewer = await self.validate(guests=64)
        self.assertEqual(state.total_cost - fewer.total_cost, 1408)
        self.assertIn("1.408", state.validation["suggestions"][0])
        casual = await self.validate(style="casual")
        self.assertEqual(state.total_cost - casual.total_cost, 880)
        self.assertIn("880", state.validation["suggestions"][1])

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

    async def test_unconfirmed_needs_and_weak_venue_are_reported(self):
        venue = {"name": "Centro Cívico", "type": "Centro comunitario", "fit": 10}
        state = await self.validate(budget=50_000, venues=[venue])
        self.assertIn("No hay locales específicos", state.validation["issues"][0])
        state.brief.needs = ["exterior", "vegetariano"]
        pending = " ".join((await CriticAgent().run(state)).validation["pending"])
        self.assertIn("jardín", pending)
        self.assertIn("vegetarianas", pending)

    async def test_no_contradiction_without_venues(self):
        validation = (await self.validate(budget=50_000, venues=[])).validation
        self.assertEqual(validation["status"], "REQUIERE REVISIÓN")
        self.assertNotIn("presupuesto", validation["summary"])


class Services(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        places._fetching.clear()
        places._failed_at.clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for target, name, value in ((store, "DATA_DIR", Path(folder.name) / "data"),
                                    (places, "OVERPASS_URLS", ["https://uno.test"]),
                                    (places, "_RETRY_DELAY", 0), (places, "_PAUSE", 0)):
            change = patch.object(target, name, value)
            change.start()
            self.addCleanup(change.stop)

    @staticmethod
    def found(*elements):
        return httpx.Response(200, json={"elements": list(elements)})

    async def test_overpass_failure_is_not_cached(self):
        element = osm("Sala", amenity="events_venue")
        mock, calls = http_returns(
            places, httpx.Response(503), httpx.ConnectError("x"),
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

    async def test_busy_server_gets_the_wait_it_asks_for(self):
        for status in (429, 504):
            client, calls = http_returns(
                places, httpx.Response(status), httpx.Response(200, json={"elements": []}))
            with client, patch.object(places.asyncio, "sleep", AsyncMock()) as sleep:
                await places._run_query("x")
            sleep.assert_awaited_once_with(places._BUSY_DELAY)
            self.assertEqual(len(calls), 2)

    async def test_one_query_serves_every_plan_in_the_zone(self):
        mock, calls = http_returns(places, self.found(
            osm("Sala", amenity="events_venue"), osm("Casa Pepe", amenity="restaurant", phone="1"),
            osm("Banquetes Sol", amenity="restaurant"),
            osm("Salones Lejos", lat=1.08, amenity="restaurant", phone="1")))
        with mock:
            wedding = await places.search_event_venues(1, 1, "boda")
            dinner = await places.search_event_venues(1.001, 1.001, "cena")
            catering = await places.search_restaurants(1, 1)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("Casa Pepe", [v["name"] for v in wedding])
        self.assertIn("Casa Pepe", [v["name"] for v in dinner])
        self.assertEqual([c["name"] for c in catering], ["Casa Pepe"])  # con contacto y cerca

    async def test_next_server_answers_when_the_first_fails(self):
        for failure in (httpx.ConnectError("x"), httpx.Response(504), httpx.Response(403)):
            mock, calls = http_returns(places, failure, self.found())
            with mock, patch.object(places, "OVERPASS_URLS", ["https://uno.test", "https://dos.test"]), \
                    patch.object(places.asyncio, "sleep", AsyncMock()) as sleep:
                await places._run_query("x")
            self.assertEqual([c.url.host for c in calls], ["uno.test", "dos.test"])
            sleep.assert_not_awaited()

    async def test_old_copy_is_used_and_renewed(self):
        query = places._zone_query(1, 1)
        with patch.object(store.time, "time", return_value=time.time() - 40 * 86_400):
            store.save(query, [osm("Antigua", amenity="events_venue")])
        for response, after in ((httpx.Response(400), "Antigua"),
                                (self.found(osm("Nueva", amenity="events_venue")), "Nueva")):
            mock, _ = http_returns(places, response)
            with mock:
                self.assertEqual((await places.search_event_venues(1, 1))[0]["name"], "Antigua")
                await asyncio.wait(places._fetching.values())
            self.assertEqual(store.load(query)[0][0]["tags"]["name"], after)

    async def test_slow_search_is_not_lost(self):
        """Quien espera se rinde, pero la consulta termina y el siguiente la aprovecha."""
        ready = asyncio.Event()

        async def slow(query):
            await ready.wait()
            return [osm("Sala", amenity="events_venue")]

        with patch.object(places, "_run_query", AsyncMock(side_effect=slow)) as run:
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(0.01):
                    await places.search_event_venues(1, 1)
            ready.set()
            self.assertEqual(len(await places.search_event_venues(1, 1)), 1)
        run.assert_awaited_once()

    async def test_failed_service_gets_a_pause(self):
        mock, calls = http_returns(places, httpx.Response(400))
        with mock, patch.object(places, "_PAUSE", 30):
            for search in (places.search_event_venues, places.search_restaurants):
                with self.assertRaises(places.PlacesUnavailable):
                    await search(1, 1)
        self.assertEqual(len(calls), 1)

    async def test_damaged_or_impossible_copy_is_ignored(self):
        store.save("a", [1])
        self.assertEqual(store.load("a")[0], [1])
        for damaged in ("{", "[]", '{"value": 1}'):
            store._path("a").write_text(damaged)
            self.assertIsNone(store.load("a"))
        with patch.object(store, "DATA_DIR", Path(__file__)):  # no es una carpeta
            store.save("a", [1])
            self.assertIsNone(store.load("a"))

    async def test_zone_is_located_once(self):
        place = [{"class": "boundary", "lat": "39.1", "lon": "-1.8"}]
        mock, calls = http_returns(
            geocoding, httpx.Response(200, json=place), httpx.ConnectError("x"))
        with mock:
            for _ in range(2):
                self.assertEqual(await geocoding.geocode_city("Albacete"), (39.1, -1.8))
            self.assertEqual(len(calls), 1)
            with patch.object(geocoding, "_FRESH_SECONDS", 0):  # copia vieja y servicio caído
                self.assertEqual(await geocoding.geocode_city("Albacete"), (39.1, -1.8))
        self.assertEqual(len(calls), 2)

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
    async def run_plan(self, text, venues=None, geocode=(39.4, -0.3), catalog=None):
        def mock(value):
            failed = isinstance(value, Exception)
            return AsyncMock(side_effect=value) if failed else AsyncMock(return_value=value)

        with llm_returns(""), \
                patch("services.geocoding.geocode_city", mock(geocode)), \
                patch("services.places.search_event_venues", mock([VENUE] if venues is None else venues)), \
                patch("services.places.search_restaurants", mock([])):
            events = [event async for event in Orchestrator().run(text, catalog=catalog)]
        json.dumps(events)  # todo lo emitido debe ser serializable
        return events

    async def test_complete_plan(self):
        events = await self.run_plan("Boda en Valencia, 80 personas, 15.000 €")
        self.assertEqual(events[-1]["type"], "complete")
        last = {e["agent"]: e["status"] for e in events if e["type"] == "step"}
        self.assertEqual(set(last.values()), {"done"})

    async def test_own_providers_come_first_with_their_prices(self):
        catalog = Catalog.model_validate({
            "contingency_pct": 0,
            "catering_rate": {"amount": 70},
            "providers": [
                {"role": "venue", "name": "Mini", "capacity": 20, "price": {"amount": 1}},
                {"role": "venue", "name": "sala azul", "zone": "Alicante, valéncia",
                 "price": {"amount": 2000, "per_person": False}},
                {"role": "venue", "name": "De otra ciudad", "zone": "Madrid"},
                {"role": "caterer", "name": "Sabor"},
                {"role": "service", "name": "Coordinación", "always": True,
                 "price": {"amount": 900, "per_person": False}},
                {"role": "service", "name": "DJ", "price": {"amount": 400, "per_person": False}},
            ]})
        found = [{"name": "Otra", "capacity": "N/D"}, VENUE | {"osm_url": "https://osm.test/1"}]
        plan = (await self.run_plan(
            "Boda en Valencia, 80 personas, 15.000 €", venues=found, catalog=catalog))[-1]["data"]
        self.assertEqual([v["name"] for v in plan["venues"]], ["sala azul", "Otra", "Mini"])
        self.assertEqual(plan["venues"][0]["osm_url"], "https://osm.test/1")
        self.assertEqual(plan["caterer"]["name"], "Sabor")
        self.assertEqual([e["label"] for e in plan["costs"]["extras"]], ["Coordinación"])
        self.assertEqual(plan["total_cost"], 2000 + 70 * 80 + 900)
        self.assertEqual([plan["costs"][k]["estimated"] for k in ("venue", "catering")], [False, True])
        self.assertIn("tarifa habitual", " ".join(plan["validation"]["pending"]))
        self.assertIn("sala azul", plan["invitation"])

    async def test_own_providers_survive_a_service_failure(self):
        catalog = Catalog(providers=[Provider(role="venue", name="Finca Ana", capacity=100)])
        events = await self.run_plan(
            "Boda en Valencia, 80 personas, 15.000 €", places.PlacesUnavailable("x"), catalog=catalog)
        plan = events[-1]["data"]
        self.assertEqual([v["name"] for v in plan["venues"]], ["Finca Ana"])
        self.assertTrue(plan["venues_unavailable"])
        self.assertEqual(plan["validation"]["issues"], [])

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
        self.assertIn("no tiene locales adecuados", empty["warnings"][0])

    async def test_assumed_budget_is_not_validated(self):
        validation = (await self.run_plan("Boda en Valencia, 20 personas"))[-1]["data"]["validation"]
        self.assertIn("supuesto", validation["pending"][0])
        self.assertNotIn("presupuesto", validation["summary"])

    async def test_templates_differ_by_event_type(self):
        wedding = (await self.run_plan("Boda en Valencia"))[-1]["data"]
        congress = (await self.run_plan("Congreso en Valencia"))[-1]["data"]
        self.assertIn("Ceremonia", wedding["agenda"])
        self.assertIn("Nos casamos", wedding["invitation"])
        self.assertIn("Acreditación", congress["agenda"])
        self.assertIn("Estimado/a", congress["invitation"])
        self.assertIn("por confirmar", wedding["invitation"])

    async def test_prompts_carry_type_needs_and_original_text(self):
        text = "Boda en Valencia con jardín y música celta"
        generate = AsyncMock(return_value="")
        with patch("services.llm.generate", generate), \
                patch("services.geocoding.geocode_city", AsyncMock(return_value=(39.4, -0.3))), \
                patch("services.places.search_event_venues", AsyncMock(return_value=[VENUE])), \
                patch("services.places.search_restaurants", AsyncMock(return_value=[])):
            _ = [e async for e in Orchestrator().run(text)]
        for call in generate.await_args_list[1:]:
            for expected in ("boda", "jardín o espacio exterior", text):
                self.assertIn(expected, call.args[0])

    async def test_past_date_is_rejected(self):
        event = (await self.run_plan("Boda en Valencia en mayo de 2020"))[-1]
        self.assertEqual((event["type"], event["field"]), ("error", "date"))

    async def test_slow_services_keep_a_complete_plan(self):
        async def never(*args, **kwargs):
            await asyncio.sleep(60)

        async def slow_llm(*args, as_json=False, **kwargs):
            return "" if as_json else await never()

        with patch.object(orchestrator, "PIPELINE_TIMEOUT", 0.2), \
                patch("services.llm.generate", AsyncMock(side_effect=slow_llm)), \
                patch("services.geocoding.geocode_city", AsyncMock(return_value=(39.4, -0.3))), \
                patch("services.places.search_event_venues", AsyncMock(return_value=[VENUE])), \
                patch("services.places.search_restaurants", never):
            events = [e async for e in Orchestrator().run("Boda en Valencia, 80 personas")]
        plan = events[-1]["data"]
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual([v["name"] for v in plan["venues"]], ["Sala Azul"])
        self.assertTrue(plan["restaurants_unavailable"])
        self.assertGreater(plan["total_cost"], 0)
        self.assertEqual((plan["agenda_source"], plan["invitation_source"]), ("template", "template"))

    async def test_texts_are_clean_and_declare_their_source(self):
        plan = (await self.run_plan("Boda en Valencia"))[-1]["data"]
        self.assertEqual(plan["invitation_source"], "template")
        self.assertNotIn("Ollama", plan["agenda"] + plan["invitation"])

        with llm_returns("## Programa\n**12:00** — Bienvenida"), \
                patch("services.geocoding.geocode_city", AsyncMock(return_value=(39.4, -0.3))), \
                patch("services.places.search_event_venues", AsyncMock(return_value=[VENUE])), \
                patch("services.places.search_restaurants", AsyncMock(return_value=[])):
            plan = [e async for e in Orchestrator().run("Boda en Valencia")][-1]["data"]
        self.assertEqual(plan["agenda_source"], "llm")
        self.assertEqual(plan["agenda"], "Programa\n12:00 — Bienvenida")


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from main import app
        cls.client = TestClient(app)

    def test_page_only_loads_local_assets(self):
        page = self.client.get("/").text
        self.assertNotRegex(page, r'(?:src|href)="https?://')
        for path in ("app.css", "app.js", "edit.js", "proposal.js", "rates.js", "plans.js",
                     "vendor/leaflet/leaflet.js", "vendor/leaflet/leaflet.css",
                     "vendor/fonts/libre-franklin.woff2", "icon.svg"):
            self.assertIn(self.client.get(f"/static/{path}").status_code, (200,), path)

    def test_invalid_requests(self):
        for body, field in (({"brief": " "}, "brief"), ({"brief": "x", "date": "2027-13-45"}, "date"),
                            ({"brief": "x", "city": "x" * 101}, "city")):
            response = self.client.post("/plan", json=body)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["detail"][0]["loc"][-1], field)

    def test_empty_form_fields_are_accepted(self):
        with llm_returns(""):
            response = self.client.post("/plan", json={"brief": "Boda", "city": "", "date": ""})
        self.assertIn('"field": "city"', response.text)

    def test_edited_brief_replaces_text_analysis(self):
        search = AsyncMock(return_value=[VENUE])
        with llm_returns(""), \
                patch("services.geocoding.geocode_city", AsyncMock(return_value=(39.4, -0.3))), \
                patch("services.places.search_event_venues", search), \
                patch("services.places.search_restaurants", AsyncMock(return_value=[])):
            response = self.client.post("/plan", json={
                "brief": "Boda en Valencia, 80 personas", "details": BRIEF | {"needs": ["exterior"]}})
        plan = json.loads(response.text.strip().split("data: ")[-1])["data"]
        self.assertEqual((plan["brief"]["event_type"], plan["brief"]["guests"]), ("cena", 50))
        self.assertEqual(plan["brief"]["assumed"], [])
        self.assertIn("exterior", search.await_args.args[3])

    def test_options_are_valid_brief_values(self):
        options = self.client.get("/options").json()
        for key in options["event_types"]:
            response = self.client.post("/plan/update", json={
                "brief": BRIEF | {"event_type": key, "needs": list(options["needs"])}})
            self.assertEqual(response.status_code, 200, key)


BRIEF = {"event_type": "cena", "city": "Valencia", "guests": 50, "budget": 6000,
         "date": "", "style": "elegante", "needs": [], "raw_text": "Cena"}


class Editing(unittest.TestCase):
    """Recálculo y textos de un plan ya generado."""

    @classmethod
    def setUpClass(cls):
        from main import app
        cls.client = TestClient(app)

    def setUp(self):
        fixed = patch.object(parsing, "date", Today)
        fixed.start()
        self.addCleanup(fixed.stop)

    def update(self, brief=None, status=200, **data):
        response = self.client.post("/plan/update", json={"brief": BRIEF | (brief or {}), **data})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_real_prices_replace_estimates(self):
        estimated = self.update(venue=VENUE)["costs"]
        self.assertTrue(estimated["venue"]["estimated"] and estimated["catering"]["estimated"])
        plan = self.update(
            venue=VENUE,
            venue_price={"amount": 1200, "per_person": False},
            catering_price={"amount": 42.5, "per_person": True},
            extras=[{"label": "DJ", "amount": 400, "per_person": False},
                    {"label": "Bus", "amount": 5, "per_person": True}],
            contingency_pct=10)
        self.assertEqual(plan["costs"]["venue"]["total"], 1200)
        self.assertEqual(plan["costs"]["catering"]["total"], 2125)
        self.assertEqual([e["total"] for e in plan["costs"]["extras"]], [400, 250])
        self.assertAlmostEqual(plan["costs"]["contingency"], 397.5)
        self.assertAlmostEqual(plan["total_cost"], 4372.5)
        self.assertTrue(plan["within_budget"])
        self.assertNotIn("precio", " ".join(plan["validation"]["pending"]))

    def test_usual_rate_replaces_the_estimate_but_not_a_price(self):
        rates = {"venue_rate": {"amount": 1500, "per_person": False}, "catering_rate": {"amount": 80}}
        plan = self.update({"budget": 100}, **rates, venue_price={"amount": 900, "per_person": False})
        self.assertEqual([plan["costs"][k]["total"] for k in ("venue", "catering")], [900, 4000])
        self.assertTrue(plan["costs"]["catering"]["estimated"])
        self.assertNotIn("casual", " ".join(plan["validation"]["suggestions"]))
        self.assertEqual(self.update(**rates)["costs"]["venue"]["total"], 1500)

    def test_savings_ignore_fixed_costs(self):
        """Quitar invitados no abarata lo que se paga en total."""
        plan = self.update(venue_price={"amount": 9000, "per_person": False},
                           catering_price={"amount": 20, "per_person": True}, contingency_pct=0)
        self.assertIn("200", plan["validation"]["suggestions"][0])  # 10 invitados × 20 €
        self.assertNotIn("casual", " ".join(plan["validation"]["suggestions"]))

    def test_chosen_places_reach_texts_and_validation(self):
        own = {"name": "Finca de Ana", "custom": True}
        plan = self.update({"needs": ["vegetariano"]}, venue=own,
                           caterer={"name": "Sabor", "needs_met": []})
        for text in plan["templates"].values():
            self.assertIn("Finca de Ana", text)
        self.assertIn("«Sabor»", " ".join(plan["validation"]["pending"]))
        self.assertIn("aún no tiene local", " ".join(self.update()["validation"]["issues"]))

    def test_date_is_free_text_but_not_past(self):
        for text, expected in {"": UNKNOWN_DATE, "20/09/2027": "20 de septiembre de 2027",
                               "Mayo de 2027": "mayo de 2027"}.items():
            self.assertEqual(self.update({"date": text})["date"].lower(), expected)
        for text in ("20/09/2020", "31/02/2027"):
            self.assertEqual(self.update({"date": text}, status=422)["detail"]["field"], "date")

    def test_invalid_values_name_the_field(self):
        price = {"amount": -1, "per_person": True}
        for brief, data, field in (({"guests": 0}, {}, "guests"), ({"city": " "}, {}, "city"),
                                   ({"event_type": "x"}, {}, "event_type"),
                                   ({}, {"venue_price": price}, "amount"),
                                   ({}, {"contingency_pct": 101}, "contingency_pct")):
            detail = self.update(brief, status=422, **data)["detail"]
            self.assertEqual(detail[0]["loc"][-1], field)

    def test_regenerate_one_text(self):
        body = {"brief": BRIEF, "venue": VENUE, "kind": "invitation"}
        with llm_returns("**Os esperamos**"):
            self.assertEqual(self.client.post("/plan/text", json=body).json(),
                             {"text": "Os esperamos", "source": "llm"})
        with llm_returns(""):
            result = self.client.post("/plan/text", json=body).json()
        self.assertEqual(result["source"], "template")
        self.assertIn("Sala Azul", result["text"])


if __name__ == "__main__":
    unittest.main()
