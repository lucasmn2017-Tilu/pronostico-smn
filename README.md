# Pronóstico SMN por punto

Cada 3 horas, GitHub Actions busca la corrida más nueva del modelo WRF del SMN (4 km, 72 h), publicada como dato
abierto en AWS (`smn-ar-wrf`). Saca los valores hora por hora del punto más cercano a cada lugar de `puntos.json` y los
publica en GitHub Pages: `https://<usuario>.github.io/pronostico-smn/<id>.json`.

Cada hora trae: `utc`, `temp` (°C), `mm` (lluvia de esa hora en el punto), `zona` (% de los alrededores, 25 km, con lluvia en la hora anterior, esa o la siguiente: sirve como chance), `zona1` (solo esa hora),
`mmz` (lo máximo que llueve en la zona), `hum` (%), `viento` (km/h) y `dir` (grados, de dónde viene).
Lo lee el módulo Clima de Control de planta.
