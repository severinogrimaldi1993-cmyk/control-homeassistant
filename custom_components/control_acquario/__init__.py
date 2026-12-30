"""Control per Home Assistant.

Manda a Control lo stato degli apparecchi scelti e riceve i comandi premuti dall'utente.
Tutte le connessioni partono da qui: in casa non si apre nessuna porta.
"""

import asyncio
import logging
import time
from datetime import timedelta

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started

from .comandi import ComandoRifiutato, Comandi
from .const import CONF_APPARECCHI, CONF_CHIAVE, CONF_COMANDI, CONF_ENTITA, CONF_URL, INVIO_MIN_S, INVIO_OGNI_S, PROGRAMMA_OGNI_S, PROGRAMMA_RIPROVA_S, VERSIONE
from .lampada import ErroreLampada, trova
from .lettura import comandabile, entita_di, leggi

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ponte = Ponte(hass, entry)
    entry.runtime_data = ponte
    await ponte.avvia()
    entry.async_on_unload(entry.add_update_listener(_ricarica))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await entry.runtime_data.ferma()
    return True


async def _ricarica(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


class Ponte:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.url = entry.data[CONF_URL]
        self.testate = {"Authorization": "Bearer " + entry.data[CONF_CHIAVE]}
        self.comandi_si = entry.options.get(CONF_COMANDI, False)
        self.entita: list[str] = []
        self.comandi = Comandi(hass, entry.entry_id, self._permesso)
        self._annulla: list[CALLBACK_TYPE] = []
        self._ascolto_stati: CALLBACK_TYPE | None = None
        self._in_attesa: CALLBACK_TYPE | None = None
        self._ultimo = 0.0
        self.programmi: dict[str, tuple[dict, int]] = {}  # interruttore del programma -> (curva, lampade)
        self._prossimo: dict[str, float] = {}
        self._filo: asyncio.Task | None = None
        self._pronto = False
        self._invio = asyncio.Lock()

    def _permesso(self, eid: str) -> bool:
        return self.comandi_si and eid in self.entita and comandabile(self.hass, eid)

    async def avvia(self) -> None:
        self._scegli()
        await self.comandi.avvia()
        self._annulla.append(async_track_time_interval(self.hass, self._ogni_minuto, timedelta(seconds=INVIO_OGNI_S)))
        self._annulla.append(self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registro_cambiato))
        # finche' Home Assistant sta partendo gli apparecchi risultano assenti: si comincia a mandare dopo
        self._annulla.append(async_at_started(self.hass, self._partito))
        self._filo = self.entry.async_create_background_task(self.hass, self._ascolta(), "control_comandi")

    async def ferma(self) -> None:
        for a in (*self._annulla, self._ascolto_stati, self._in_attesa):
            if a:
                a()
        self.comandi.ferma()
        if self._filo is not None:
            self._filo.cancel()
            await asyncio.gather(self._filo, return_exceptions=True)  # chiude bene il collegamento

    async def _partito(self, _hass) -> None:
        self._pronto = True
        self._scegli()
        self.entry.async_create_background_task(self.hass, self.invia(), "control_primo_invio")

    @callback
    def _scegli(self) -> None:
        o = self.entry.options
        nuove = entita_di(self.hass, o.get(CONF_APPARECCHI, []), o.get(CONF_ENTITA, []))
        if nuove == self.entita and self._ascolto_stati:
            return
        if self._ascolto_stati:
            self._ascolto_stati()
        self.entita = nuove
        self._ascolto_stati = async_track_state_change_event(self.hass, nuove, self._cambiato) if nuove else None

    @callback
    def _registro_cambiato(self, _evento) -> None:
        self._scegli()

    # ------------------------------------------------------------ stati verso Control
    @callback
    def _cambiato(self, _evento) -> None:
        if self._in_attesa is None:
            attesa = max(1.0, INVIO_MIN_S - (time.monotonic() - self._ultimo))
            self._in_attesa = async_call_later(self.hass, attesa, self._invio_programmato)

    async def _invio_programmato(self, _ora) -> None:
        self._in_attesa = None
        await self.invia()

    async def _ogni_minuto(self, _ora) -> None:
        await self.invia()

    async def invia(self) -> None:
        if not self._pronto or self._invio.locked():
            return
        async with self._invio:
            self._ultimo = time.monotonic()
            await self._leggi_programmi()
            # si manda anche una lista vuota: per Control e' il segno che la casa e' viva
            dati = {"versione": VERSIONE, "apparecchi": leggi(self.hass, self.entita, self.comandi_si, self.programmi)}
            try:
                async with async_get_clientsession(self.hass).post(
                    self.url + "/ha", json=dati, headers=self.testate, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=15)
                ) as r:
                    if r.status != 200:
                        _LOGGER.warning("Control ha rifiutato i dati (%s)", r.status)
            except (aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.debug("Control non raggiungibile: %s", err)

    async def _leggi_programmi(self) -> None:
        """Gli orari delle lampade AI, presi dalla lampada: non tutte le integrazioni li passano."""
        for eid in self.entita:
            if not eid.startswith("switch.") or time.monotonic() < self._prossimo.get(eid, 0) or (lampada := trova(self.hass, eid)) is None:
                continue
            self._prossimo[eid] = time.monotonic() + PROGRAMMA_RIPROVA_S
            try:
                async with asyncio.timeout(20):
                    self.programmi[eid] = await lampada.giornata()
                self._prossimo[eid] = time.monotonic() + PROGRAMMA_OGNI_S
            except (ErroreLampada, TimeoutError) as err:
                _LOGGER.debug("Programma di %s non letto: %s", eid, err)

    # ------------------------------------------------------------ comandi da Control
    async def _ascolta(self) -> None:
        """Un filo sempre aperto verso Control: un comando arriva subito, o non arriva affatto."""
        attesa = 5
        while True:
            try:
                async with async_get_clientsession(self.hass).ws_connect(
                    self.url.replace("https://", "wss://", 1) + "/ha/filo", headers=self.testate, heartbeat=30, max_msg_size=64 * 1024
                ) as filo:
                    attesa = 5
                    async for m in filo:
                        if m.type != aiohttp.WSMsgType.TEXT:
                            break
                        await self._comando(filo, m)
            except (aiohttp.ClientError, TimeoutError, OSError) as err:
                if isinstance(err, aiohttp.WSServerHandshakeError) and err.status == 401:
                    _LOGGER.error("La chiave di Control non vale piu': incolla il codice nuovo")
                    attesa = 300
                else:
                    _LOGGER.debug("Filo con Control interrotto: %s", err)
            await asyncio.sleep(attesa)
            attesa = min(attesa * 2, 300)

    async def _comando(self, filo: aiohttp.ClientWebSocketResponse, m: aiohttp.WSMessage) -> None:
        try:
            c = m.json()
            n = c["n"]
        except (ValueError, KeyError, TypeError):
            return
        try:
            await self.comandi.esegui(c)
            esito = {"n": n, "ok": True}
            if c.get("azione") in ("salva_programma", "programma_prima"):
                self._prossimo.pop(c.get("id"), None)  # si rilegge subito quello vero
        except ComandoRifiutato as err:
            esito = {"n": n, "ok": False, "errore": str(err)}
            if c.get("azione") == "aggiorna":
                self._prossimo.clear()  # la rotellina: anche gli orari, che magari ha cambiato in myAI
        await filo.send_json(esito)
        await asyncio.sleep(0.5)  # il tempo che lo stato nuovo arrivi in Home Assistant
        self.entry.async_create_background_task(self.hass, self.invia(), "control_dopo_comando")
