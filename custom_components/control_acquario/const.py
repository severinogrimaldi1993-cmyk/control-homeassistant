"""Costanti di Control per Home Assistant."""

DOMAIN = "control_acquario"
VERSIONE = "1.1.1"
CONF_CODICE = "codice"
CONF_URL = "url"
CONF_CHIAVE = "chiave"
CONF_APPARECCHI = "apparecchi"
CONF_ENTITA = "entita"
CONF_COMANDI = "comandi"

INVIO_MIN_S = 5  # al massimo un invio ogni 5 secondi
PROGRAMMA_OGNI_S = 1800  # ogni quanto si rilegge il programma delle lampade
PROGRAMMA_RIPROVA_S = 300
INVIO_OGNI_S = 60  # e comunque uno al minuto: se smette, Control avvisa
RITORNO_RIPROVA_S = 60
RITORNO_MAX_ORE = 24
MINUTI_MAX = 240

DOMINI_COMANDABILI = ("switch", "light", "fan", "input_boolean", "number", "select")
DOMINI_LETTI = (*DOMINI_COMANDABILI, "sensor", "binary_sensor")
# Mai comandati da qui, qualunque cosa chieda Control: temperatura e dosi.
PAROLE_BLOCCATE = (
    "riscald", "heater", "chiller", "refriger", "termostat", "thermostat", "inkbird",
    "dosat", "dosom", "doser", "dosing", "kamoer", "h2ocean", "md-4", "md 4", "md4", "md-2", "md 2",
)
