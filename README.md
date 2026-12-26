# Vanish

Fotocollectie uitdunnen: kapotte foto's, duplicaten, gelijkende foto's, lage resolutie en onscherpte.

## Installeren
Gebruik `docker-compose.yml`, pas de twee mappen aan en open `http://<server>:8120`. Bij het eerste bezoek wordt het account aangemaakt.

## Werking
- **Scannen** wijzigt niets. Alleen nieuwe en gewijzigde bestanden worden opnieuw onderzocht.
- **Kapot**: afgebroken of onleesbare bestanden en grijze vlakken. **Twijfel**: zelf beoordelen.
- **Is goed** haalt een foto uit Kapot of Twijfel.
- **JPEG redden**: zet de ingebouwde JPEG van een kapotte RAW als `naam_preview.jpg` ernaast.
- **Draaien**: past alleen de oriëntatie aan (JPEG en RAW), zonder kwaliteitsverlies.
- **Hernoemen**: op opnamedatum (`2025-06-14_15-32-08`), met voorbeeld en ongedaan maken. RAW, JPEG en XMP houden samen dezelfde naam. Na een update eerst opnieuw scannen.
- **Prullenbak**: bestanden gaan naar `.vanish-trash` op dezelfde schijf en zijn terug te zetten.

## Grenzen
Niet elke beschadiging is automatisch te herkennen. Maak vooraf een kopie van de collectie.

Formaten: JPEG, NEF en andere RAW, PNG, TIFF.
