"""Configurazione: incolli il codice di Control, poi scegli gli apparecchi."""

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .codice import leggi_codice
from .const import CONF_APPARECCHI, CONF_CHIAVE, CONF_CODICE, CONF_COMANDI, CONF_ENTITA, CONF_URL, DOMAIN, DOMINI_LETTI

PAROLE = ("jebao", "aqua", "hydra", "prime", "mobius", "reef", "acquar", "vasca", "sump", "schium", "risalit", "pomp", "rabbocc", "smartfil", "tunze", "shallow")


def _proposti(hass) -> list[str]:
    out = []
    for d in dr.async_get(hass).devices.values():
        testo = " ".join(str(x or "") for x in (d.name_by_user, d.name, d.manufacturer)).lower()
        if not d.disabled_by and d.entry_type is None and any(p in testo for p in PAROLE):
            out.append(d.id)
    return out[:40]


def _schema(o: dict) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_APPARECCHI, default=o.get(CONF_APPARECCHI, [])): selector.DeviceSelector(selector.DeviceSelectorConfig(multiple=True)),
            vol.Optional(CONF_ENTITA, default=o.get(CONF_ENTITA, [])): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=list(DOMINI_LETTI), multiple=True)
            ),
            vol.Required(CONF_COMANDI, default=o.get(CONF_COMANDI, False)): selector.BooleanSelector(),
        }
    )


async def _prova(hass, url: str, chiave: str) -> str | None:
    try:
        async with async_get_clientsession(hass).post(
            url + "/ha/prova", json={}, headers={"Authorization": "Bearer " + chiave}, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=15)
        ) as r:
            return None if r.status == 200 else "codice_scaduto" if r.status == 401 else "non_raggiungibile"
    except (aiohttp.ClientError, TimeoutError):
        return "non_raggiungibile"


class ControlConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._dati: dict = {}

    async def async_step_user(self, user_input=None):
        errori = {}
        if user_input is not None:
            letto = leggi_codice(user_input[CONF_CODICE])
            errore = "codice_errato" if letto is None else await _prova(self.hass, *letto)
            if errore:
                errori["base"] = errore
            else:
                self._dati = {CONF_URL: letto[0], CONF_CHIAVE: letto[1]}
                await self.async_set_unique_id(DOMAIN)
                # codice nuovo su un Control gia' collegato: si cambia solo la chiave
                self._abort_if_unique_id_configured(updates=self._dati)
                return await self.async_step_scelta()
        return self.async_show_form(step_id="user", data_schema=vol.Schema({vol.Required(CONF_CODICE): str}), errors=errori)

    async def async_step_scelta(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="Control", data=self._dati, options=user_input)
        return self.async_show_form(step_id="scelta", data_schema=_schema({CONF_APPARECCHI: _proposti(self.hass)}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return ControlOptionsFlow()


class ControlOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(step_id="init", data_schema=_schema(dict(self.config_entry.options)))
