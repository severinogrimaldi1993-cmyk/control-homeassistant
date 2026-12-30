"""Esegue i comandi di Control, uno alla volta, e tiene i ritorni (fine pausa, ritorno al programma).

Regole:
 - si comanda solo cio' che e' stato scelto e non e' bloccato (temperatura e dosi mai);
 - un ritorno si salva PRIMA di spegnere: se Home Assistant si riavvia a meta', la pompa riparte lo stesso;
 - un ritorno resta in lista finche' l'apparecchio non risulta davvero acceso.
"""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MINUTI_MAX, RITORNO_MAX_ORE, RITORNO_RIPROVA_S

_LOGGER = logging.getLogger(__name__)
ATTESA_S = 25


class ComandoRifiutato(Exception):
    """Il motivo, scritto in parole semplici."""


class Comandi:
    def __init__(self, hass: HomeAssistant, entry_id: str, permesso: Callable[[str], bool]) -> None:
        self.hass = hass
        self.permesso = permesso
        self.store: Store = Store(hass, 1, f"{DOMAIN}.{entry_id}.ritorni")
        self.ritorni: dict[str, str] = {}  # entity_id -> quando riaccendere (ISO, UTC)
        self._timer: dict[str, CALLBACK_TYPE] = {}
        self._uno_alla_volta = asyncio.Lock()

    async def avvia(self) -> None:
        self.ritorni = await self.store.async_load() or {}
        for eid in self.ritorni:
            self._programma(eid)

    @callback
    def ferma(self) -> None:
        for annulla in self._timer.values():
            annulla()
        self._timer.clear()

    async def esegui(self, c: dict) -> None:
        async with self._uno_alla_volta:
            await self._esegui(c)

    async def _esegui(self, c: dict) -> None:
        azione, eid = c.get("azione"), str(c.get("id") or "")
        self._controlla(eid)
        if azione == "accendi":
            await self._servizio("turn_on", eid)
            await self._dimentica(eid)
        elif azione == "spegni":
            await self._dimentica(eid)
            await self._servizio("turn_off", eid)
        elif azione == "pausa":
            stato = self.hass.states.get(eid)
            if stato is None or stato.state != "on":
                raise ComandoRifiutato("La pausa si può mettere solo a un apparecchio acceso.")
            await self._ricorda(eid, self._minuti(c))
            try:
                await self._servizio("turn_off", eid)
            except ComandoRifiutato:
                if (s := self.hass.states.get(eid)) and s.state == "on":
                    await self._dimentica(eid)
                raise
        elif azione == "numero":
            await self._numero(eid, c.get("valore"))
        elif azione == "scelta":
            stato = self.hass.states.get(eid)
            if eid.split(".")[0] != "select" or c.get("valore") not in (stato.attributes.get("options") or []):
                raise ComandoRifiutato("Scelta non disponibile su questo apparecchio.")
            await self._servizio("select_option", eid, "select", option=c["valore"])
        elif azione == "luci":
            await self._luci(eid, c)
        else:
            raise ComandoRifiutato("Comando non conosciuto: aggiorna Control in Home Assistant.")

    async def _numero(self, eid: str, valore) -> None:
        stato = self.hass.states.get(eid)
        if eid.split(".")[0] != "number" or isinstance(valore, bool) or not isinstance(valore, (int, float)):
            raise ComandoRifiutato("Valore non valido.")
        if not stato.attributes["min"] <= valore <= stato.attributes["max"]:
            raise ComandoRifiutato("Valore fuori dai limiti dell'apparecchio.")
        await self._servizio("set_value", eid, "number", value=valore)

    async def _luci(self, programma: str, c: dict) -> None:
        """Colori a mano per un po', poi la lampada torna da sola al suo programma (`programma` e' il suo interruttore)."""
        livelli = c.get("livelli")
        if not isinstance(livelli, dict) or not livelli:
            raise ComandoRifiutato("Nessun colore da cambiare.")
        for eid, v in livelli.items():
            self._controlla(eid)
            if eid.split(".")[0] != "light" or isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 100:
                raise ComandoRifiutato("Colore non valido.")
        await self._ricorda(programma, self._minuti(c))
        try:
            await self._servizio("turn_off", programma)  # col programma acceso la lampada annullerebbe il cambio
            for eid, v in livelli.items():
                if v > 0:
                    await self._servizio("turn_on", eid, "light", brightness=max(1, round(v * 255 / 100)))
                else:
                    await self._servizio("turn_off", eid, "light")
        except ComandoRifiutato:
            # a meta' non si resta: subito di nuovo il programma
            await self._ricorda(programma, 0)
            raise

    # ------------------------------------------------------------ aiuti
    def _controlla(self, eid: str) -> None:
        if not self.permesso(eid):
            raise ComandoRifiutato("In Home Assistant questo apparecchio non è tra quelli comandabili.")
        stato = self.hass.states.get(eid)
        if stato is None or stato.state in ("unavailable", "unknown"):
            raise ComandoRifiutato("L'apparecchio non risponde.")

    @staticmethod
    def _minuti(c: dict) -> int:
        m = c.get("minuti")
        if isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= MINUTI_MAX:
            raise ComandoRifiutato("Durata non valida.")
        return m

    async def _servizio(self, nome: str, eid: str, dominio: str = "homeassistant", **dati) -> None:
        try:
            async with asyncio.timeout(ATTESA_S):
                await self.hass.services.async_call(dominio, nome, {"entity_id": eid, **dati}, blocking=True)
        except TimeoutError as err:
            raise ComandoRifiutato("L'apparecchio non ha risposto in tempo.") from err
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.warning("Comando %s su %s non riuscito: %s", nome, eid, err)
            raise ComandoRifiutato("L'apparecchio ha rifiutato il comando.") from err
        except Exception as err:  # noqa: BLE001 - un'integrazione che si rompe non deve fermare Control
            _LOGGER.exception("Comando %s su %s: errore inatteso", nome, eid)
            raise ComandoRifiutato("L'integrazione dell'apparecchio ha dato un errore.") from err

    async def _ricorda(self, eid: str, minuti: int) -> None:
        self.ritorni[eid] = (dt_util.utcnow() + timedelta(minutes=minuti)).isoformat()
        await self.store.async_save(self.ritorni)
        self._programma(eid)

    async def _dimentica(self, eid: str) -> None:
        if annulla := self._timer.pop(eid, None):
            annulla()
        if self.ritorni.pop(eid, None) is not None:
            await self.store.async_save(self.ritorni)

    @callback
    def _programma(self, eid: str, fra: float | None = None) -> None:
        if annulla := self._timer.pop(eid, None):
            annulla()
        if fra is None:
            quando = dt_util.parse_datetime(self.ritorni[eid])
            fra = (quando - dt_util.utcnow()).total_seconds() if quando else 0

        async def scatta(_ora) -> None:
            self._timer.pop(eid, None)
            async with self._uno_alla_volta:
                await self._torna(eid)

        self._timer[eid] = async_call_later(self.hass, max(1.0, fra), scatta)

    async def _torna(self, eid: str) -> None:
        if eid not in self.ritorni:
            return
        quando = dt_util.parse_datetime(self.ritorni[eid]) or dt_util.utcnow()
        if quando > dt_util.utcnow() + timedelta(seconds=2):
            self._programma(eid)
            return
        stato = self.hass.states.get(eid)
        if stato is not None and stato.state == "on":
            await self._dimentica(eid)  # e' davvero acceso: fatto
            return
        if dt_util.utcnow() - quando > timedelta(hours=RITORNO_MAX_ORE):
            _LOGGER.error("%s non si e' riacceso in %s ore: smetto di provare", eid, RITORNO_MAX_ORE)
            await self._dimentica(eid)
            return
        if stato is not None and stato.state not in ("unavailable", "unknown"):
            try:
                await self._servizio("turn_on", eid)
            except ComandoRifiutato as err:
                _LOGGER.warning("Riaccensione di %s non riuscita, riprovo: %s", eid, err)
        self._programma(eid, RITORNO_RIPROVA_S)  # tra un minuto si guarda se e' acceso davvero
