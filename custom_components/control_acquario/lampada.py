"""Colori e programma delle lampade AI Wi-Fi (Hydra 26HD), parlando con la lampada in casa.

Le regole, perche' qui si tocca la luce dei coralli:
 - prima di scrivere un programma si salva quello che c'e', anche su disco;
 - dopo aver scritto si rilegge: se non e' identico si rimette subito quello di prima;
 - mai oltre la potenza che la lampada dichiara di reggere;
 - si parla solo con la lampada principale: quelle abbinate la seguono.
"""

import asyncio
from ipaddress import ip_address
import logging

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)
GIORNO = 1440
RISPOSTA_S = 8
RIPROVA_S = 2


class ErroreLampada(Exception):
    """Il motivo, scritto in parole semplici."""


class _Senza:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


def trova(hass: HomeAssistant, eid: str) -> "Lampada | None":
    """La lampada di un'entita' dell'integrazione aqua_illumination, o None se non si sa dove sta."""
    e = er.async_get(hass).async_get(eid)
    if e is None or e.platform != "aqua_illumination" or not e.config_entry_id:
        return None
    c = hass.config_entries.async_get_entry(e.config_entry_id)
    host = (c.options.get("host") or c.data.get("host")) if c else None
    try:
        dove = str(ip_address(str(host).strip()))
    except ValueError:
        return None
    # lo stesso semaforo dell'integrazione: mai due conversazioni insieme con la lampada
    lucchetto = getattr(getattr(c, "runtime_data", None), "_device_lock", None)
    return Lampada(hass, dove, lucchetto if isinstance(lucchetto, asyncio.Lock) else None)


def valore_a(punti: list, m: float) -> float:
    """Il valore a un minuto, passando per la mezzanotte. punti: [(minuto, valore)] in ordine."""
    if not punti:
        return 0
    prima = [p for p in punti if p[0] <= m]
    a = prima[-1] if prima else (punti[-1][0] - GIORNO, punti[-1][1])
    dopo = [p for p in punti if p[0] > m]
    z = dopo[0] if dopo else (punti[0][0] + GIORNO, punti[0][1])
    return a[1] if z[0] == a[0] else a[1] + (z[1] - a[1]) * (m - a[0]) / (z[0] - a[0])


def curve(programma: dict) -> dict[str, list]:
    out = {}
    for r in programma["ramps"]:
        out[r["color"]] = [(p["time"], p["intensity"]) for p in r["points"] if p["time"] < GIORNO]
    return out


def uguali(a: dict, b: dict) -> bool:
    """Stessa luce tutto il giorno: la lampada puo' riscrivere i punti a modo suo."""
    x, y = curve(a), curve(b)
    if x.keys() != y.keys():
        return False
    return all(
        abs(valore_a(x[c], m) - valore_a(y[c], m)) <= 3
        for c in x
        for m in {p[0] for p in x[c]} | {p[0] for p in y[c]} | {0}
    )


class Lampada:
    def __init__(self, hass: HomeAssistant, host: str, lucchetto: asyncio.Lock | None) -> None:
        self.hass = hass
        self._base = f"http://[{host}]/api/" if ":" in host else f"http://{host}/api/"
        self._lucchetto = lucchetto or _Senza()

    async def _chiedi(self, metodo: str, via: str, corpo: dict | None = None) -> dict:
        try:
            async with async_get_clientsession(self.hass).request(
                metodo, self._base + via, json=corpo, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=RISPOSTA_S)
            ) as r:
                d = await r.json(content_type=None) if r.status == 200 else None
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise ErroreLampada("La lampada non risponde.") from err
        if not isinstance(d, dict) or d.pop("response_code", 0) != 0:
            raise ErroreLampada("La lampada ha rifiutato la richiesta.")
        return d

    async def _apparecchi(self) -> list[dict]:
        """La principale per prima, poi quelle abbinate."""
        chi = await self._chiedi("GET", "identity")
        if chi.get("parent"):
            raise ErroreLampada("Questa è la lampada che segue: in Home Assistant va collegata la principale.")
        tutti = (await self._chiedi("GET", "power")).get("devices")
        try:
            tutti = sorted(tutti, key=lambda x: x["serial_number"] != chi["serial_number"])
            colori = tutti[0]["normal"].keys()
            if tutti[0]["serial_number"] != chi["serial_number"] or any(x["normal"].keys() != colori or x["hd"].keys() != colori or not x["max_power"] > 0 for x in tutti):
                raise ValueError
        except (KeyError, TypeError, ValueError, IndexError) as err:
            raise ErroreLampada("La lampada ha risposto in un modo che non conosco.") from err
        return tutti

    @staticmethod
    def _intensita(d: dict, colore: str, percento: float) -> int:
        if percento <= 100:
            return round(percento * 10)
        tetto = d["hd"][colore] / d["normal"][colore] * 100
        if tetto <= 100 or percento > tetto + 0.6:
            raise ErroreLampada(f"Un colore supera il massimo della lampada ({round(tetto)} %).")
        return min(2000, round(1000 + (percento - 100) / (tetto - 100) * 1000))

    @staticmethod
    def _regge(tutti: list[dict], valori: dict[str, float]) -> None:
        for d in tutti:
            mw = sum(
                d["normal"][c] * min(v, 1000) / 1000 + (d["hd"][c] - d["normal"][c]) * max(0, v - 1000) / 1000
                for c, v in valori.items()
            )
            if mw > d["max_power"]:
                raise ErroreLampada("Tutti questi colori insieme superano la potenza della lampada: abbassane qualcuno.")

    async def colori(self, livelli: dict[str, float]) -> None:
        """Colori adesso, tutti in un colpo. Spegne il programma, che altrimenti li riscrive entro un minuto."""
        async with self._lucchetto:
            tutti = await self._apparecchi()
            ora = await self._chiedi("GET", "colors")
            if ora.keys() != tutti[0]["normal"].keys() or livelli.keys() - ora.keys():
                raise ErroreLampada("Colore non trovato sulla lampada.")
            nuovi = {**ora, **{c: self._intensita(tutti[0], c, v) for c, v in livelli.items()}}
            self._regge(tutti, nuovi)
            await self._chiedi("PUT", "schedule/enable", {"enable": False})
            await self._chiedi("POST", "colors", nuovi)

    async def programma(self) -> dict:
        p = await self._chiedi("GET", "schedule")
        try:
            if not p["ramps"] or not isinstance(p["name"], str):
                raise ValueError
            curve(p)
        except (KeyError, TypeError, ValueError) as err:
            raise ErroreLampada("Il programma della lampada ha una forma che non conosco: non lo tocco.") from err
        return p

    async def giornata(self) -> tuple[dict, int]:
        """Il programma in percento, come lo mostra Control, e quante lampade lo seguono. Legge e basta."""
        async with self._lucchetto:
            tutti = await self._apparecchi()
            p = curve(await self.programma())
        d = tutti[0]
        if p.keys() != d["normal"].keys():
            raise ErroreLampada("I colori del programma non corrispondono a quelli della lampada.")

        def percento(c: str, v: float) -> float:
            return round(v / 10 if v <= 1000 else 100 + (d["hd"][c] / d["normal"][c] - 1) * (v - 1000) / 10, 1)

        return {c: [[m, percento(c, v)] for m, v in (punti or [(0, 0)])] for c, punti in p.items()}, len(tutti)

    async def scrivi(self, punti: list[dict], salva) -> None:
        """punti: [{"m": minuto, "l": {colore: percento}}]. `salva(programma)` mette al sicuro quello di prima."""
        async with self._lucchetto:
            tutti = await self._apparecchi()
            prima = await self.programma()
            colori = [r["color"] for r in prima["ramps"]]
            if set(colori) != set(tutti[0]["normal"]) or any(set(p["l"]) != set(colori) for p in punti):
                raise ErroreLampada("I colori non corrispondono a quelli della lampada.")
            tempi = sorted({p["m"] for p in punti} | {0})  # la lampada vuole sempre un punto a mezzanotte
            serie = {c: [(p["m"], p["l"][c]) for p in punti] for c in colori}
            valori = {c: [(m, self._intensita(tutti[0], c, valore_a(serie[c], m))) for m in tempi] for c in colori}
            for i in range(len(tempi)):
                self._regge(tutti, {c: valori[c][i][1] for c in colori})
            nuovo = {"name": prima["name"], "ramps": [{"color": c, "points": [{"time": m, "intensity": v} for m, v in valori[c]]} for c in colori]}
            await self._metti(nuovo, prima, salva)

    async def rimetti(self, vecchio: dict, salva) -> None:
        async with self._lucchetto:
            await self._apparecchi()
            await self._metti(vecchio, await self.programma(), salva)

    async def _metti(self, nuovo: dict, prima: dict, salva) -> None:
        await salva(prima)
        try:
            await self._chiedi("POST", "schedule", nuovo)
            fatto = uguali(await self.programma(), nuovo)
        except ErroreLampada:
            fatto = False
        if fatto:
            return
        # la risposta puo' essersi persa: conta solo quello che c'e' adesso sulla lampada
        for _ in range(3):
            try:
                adesso = await self.programma()
                if uguali(adesso, nuovo):
                    return
                if uguali(adesso, prima):
                    raise ErroreLampada("La lampada non ha accettato il programma nuovo. È rimasto quello di prima.")
                await self._chiedi("POST", "schedule", prima)
            except ErroreLampada as err:
                if "rimasto" in str(err):
                    raise
                await asyncio.sleep(RIPROVA_S)
        raise ErroreLampada("La lampada ha smesso di rispondere mentre salvavo. Controlla il programma nell'app myAI.")
