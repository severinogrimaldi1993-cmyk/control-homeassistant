"""Cosa si manda a Control: gli apparecchi scelti, ognuno con le sue parti."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMINI_COMANDABILI, DOMINI_LETTI, PAROLE_BLOCCATE


def _numero(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _utile(e: er.RegistryEntry) -> bool:
    if e.disabled_by or e.hidden_by or e.domain not in DOMINI_LETTI:
        return False
    if e.entity_category is None:
        return True
    # tra le voci tecniche servono solo i guasti (LED, blocco bambini, segnale: fuori)
    return e.domain == "binary_sensor" and (e.device_class or e.original_device_class) == "problem"


def entita_di(hass: HomeAssistant, apparecchi: list[str], singole: list[str]) -> list[str]:
    """Le entita' scelte: tutte quelle utili degli apparecchi, piu' quelle singole."""
    reg = er.async_get(hass)
    out = [
        e.entity_id
        for d in apparecchi
        for e in er.async_entries_for_device(reg, d)
        if _utile(e)
    ]
    out += [x for x in singole if x.split(".")[0] in DOMINI_LETTI]
    return list(dict.fromkeys(out))[:300]


def _dispositivo(hass: HomeAssistant, entity_id: str):
    e = er.async_get(hass).async_get(entity_id)
    d = dr.async_get(hass).async_get(e.device_id) if e and e.device_id else None
    return e, d


def comandabile(hass: HomeAssistant, entity_id: str) -> bool:
    """Falso per tutto cio' che scalda, raffredda o dosa."""
    if entity_id.split(".")[0] not in DOMINI_COMANDABILI:
        return False
    e, d = _dispositivo(hass, entity_id)
    s = hass.states.get(entity_id)
    testo = " ".join(
        str(x or "")
        for x in (
            entity_id, s.name if s else "", e.original_name if e else "",
            d.name_by_user if d else "", d.name if d else "", d.model if d else "", d.manufacturer if d else "",
        )
    ).lower()
    if any(p in testo for p in PAROLE_BLOCCATE):
        return False
    if d is not None:
        # una dosatrice si riconosce anche dalle sue parti (Jebao: canali "channe1", programmi "CH1SWTime")
        for x in er.async_entries_for_device(er.async_get(hass), d.id):
            if (x.translation_key or "").startswith("channe") or "_CH1" in (x.unique_id or ""):
                return False
    return True


def _parte(hass: HomeAssistant, entity_id: str, comandi: bool) -> dict | None:
    s = hass.states.get(entity_id)
    if s is None:
        return None
    e, _ = _dispositivo(hass, entity_id)
    a = s.attributes
    p = {
        "id": entity_id,
        "nome": (e.original_name if e else None) or s.name,
        # il nome tecnico della parte, uguale in ogni lingua: serve a Control per riconoscerla
        "chiave": (e.translation_key if e else None) or ((e.unique_id or "").split("_", 1)[-1] if e else ""),
        "stato": s.state,
        "classe": a.get("device_class") or "",
        "unita": a.get("unit_of_measurement") or "",
        "comandabile": comandi and comandabile(hass, entity_id),
    }
    dominio = entity_id.split(".")[0]
    if dominio == "number":
        p.update(min=_numero(a.get("min")), max=_numero(a.get("max")), passo=_numero(a.get("step")))
    elif dominio == "select":
        p["opzioni"] = [str(o) for o in (a.get("options") or [])][:30]
    elif dominio == "light" and _numero(a.get("brightness")) is not None:
        p["percento"] = round(a["brightness"] * 100 / 255, 1)
    if _numero(a.get("detected_lights")) is not None:  # lampade AI collegate insieme nell'app myAI
        p["lampade"] = a["detected_lights"]
    if isinstance(a.get("channels"), dict):  # la curva della giornata delle lampade
        p["curva"] = {
            str(c): [[q.get("minute"), q.get("brightness")] for q in punti[:96] if isinstance(q, dict)]
            for c, punti in list(a["channels"].items())[:12]
            if isinstance(punti, list)
        }
    if isinstance(a.get("schedule"), list):  # il programma di una dosatrice, solo da leggere
        p["dosi"] = [[q.get("time"), q.get("dose_ml")] for q in a["schedule"][:24] if isinstance(q, dict)]
        p["canale"] = a.get("channel_name")
    return p


def leggi(hass: HomeAssistant, entita: list[str], comandi: bool, programmi: dict | None = None) -> list[dict]:
    """Gli apparecchi con le loro parti. Un'entita' senza apparecchio fa apparecchio da sola."""
    out: dict[str, dict] = {}
    for eid in entita:
        parte = _parte(hass, eid, comandi)
        if parte is None:
            continue
        if programmi and eid in programmi:  # letto da Control direttamente dalla lampada
            parte["curva"], parte["lampade"] = programmi[eid]
        e, d = _dispositivo(hass, eid)
        chi = d.id if d else eid
        if chi not in out:
            out[chi] = {
                "id": chi,
                "nome": (d.name_by_user or d.name if d else None) or parte["nome"],
                "marca": (d.manufacturer if d else "") or "",
                "modello": (d.model if d else "") or "",
                "integrazione": (e.platform if e else "") or "",
                "parti": [],
            }
        out[chi]["parti"].append(parte)
    return list(out.values())
