# Control per Home Assistant

Collega Home Assistant a Control, un'app privata per sorvegliare e comandare gli acquari. Senza un proprio Control e il suo codice, questa integrazione non serve a niente.

- Le connessioni partono sempre da Home Assistant: nessuna porta da aprire in casa.
- I comandi partono solo quando si preme un tasto in Control.
- Riscaldatori, refrigeratori e dosatrici si leggono soltanto.
- Una pausa si salva prima di spegnere e l'apparecchio si riaccende da solo, anche dopo un riavvio di Home Assistant.

## Installazione

1. HACS, tre puntini in alto a destra, **Repository personalizzati**: incolla `https://github.com/severinogrimaldi1993-cmyk/control-homeassistant`, tipo **Integrazione**.
2. Apri **Control** in HACS e premi **Scarica**. Poi riavvia Home Assistant.
3. Impostazioni, Dispositivi e servizi, **Aggiungi integrazione**, **Control**.
4. In Control: Impostazioni, Collegamenti, Home Assistant, crea il codice. Incollalo e scegli gli apparecchi.
