# Vanish

Fotocollectie uitdunnen: kapotte foto's, duplicaten, gelijkende foto's, lage resolutie en onscherpte.

## Installeren
Gebruik `docker-compose.yml`, voeg je fotomappen toe (links je eigen map, rechts de naam in Vanish, zoveel als je wilt), pas de map voor `/data` aan en open `http://<server>:8120`. Bij het eerste bezoek wordt het account aangemaakt.

## Werking
- **Scannen** wijzigt niets. Alleen nieuwe en gewijzigde bestanden worden opnieuw onderzocht.
- **Kapot**: afgebroken of onleesbare bestanden en grijze vlakken. **Twijfel**: zelf beoordelen.
- **Is goed** haalt een foto uit Kapot of Twijfel.
- **JPEG redden**: zet de ingebouwde JPEG van een kapotte RAW als `naam_preview.jpg` ernaast.
- **Draaien**: past alleen de oriëntatie aan (JPEG en RAW), zonder kwaliteitsverlies.
- **Hernoemen**: op opnamedatum (`2025-06-14_15-32-08`), met voorbeeld en ongedaan maken. RAW, JPEG en XMP houden samen dezelfde naam.
- Elk tabblad heeft zijn eigen mapkeuze en scan. **Vergelijken** staat daar helemaal los van.
- **Sorteren**: verplaatst de foto's in de gekozen map naar `jaar/maand` (zoals `2014/september`) of naar `jaar/maand/datum`, RAW in de submap `RAW`. Foto's van een telefoon (en WhatsApp) gaan naar `Mobiel` naast die map. Per dag kun je een naam geven; dagen vlak na elkaar met dezelfde naam komen samen in één map. Zonder opnamedatum blijft een foto staan.
- **Vergelijken**: map A is de hoofdopslag, map B wordt opgeruimd (beide met submappen). Dubbele foto's gaan uit B naar de prullenbak, een betere versie uit B komt naast die in A te staan en foto's die in A ontbreken uit een periode die A al heeft, verhuizen naar A. Uit A gaat nooit iets weg. Alles eerst als voorstel, en ongedaan te maken.
- **Geen foto**: screenshots, logo's en tekeningen. Controleer ze zelf; bij sorteren gaan ze naar `Screenshots en logo's`.
- **Prullenbak**: bestanden gaan naar `.vanish-trash` op dezelfde schijf, of naar een map die je zelf kiest (met dezelfde mappenindeling), en zijn terug te zetten. In de prullenbak werken dezelfde filters als op de tabbladen. **Prullenbak scannen** onderzoekt alles erin opnieuw, loopt alle toegevoegde mappen na en zoekt bij elke weggegooide foto of er nog een gelijke of betere versie buiten de prullenbak staat.

## Grenzen
Niet elke beschadiging is automatisch te herkennen. Maak vooraf een kopie van de collectie.

Formaten: JPEG, NEF en andere RAW, PNG, TIFF.
