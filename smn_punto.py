"""Pronóstico del SMN (modelo WRF determinístico, 4 km) para los puntos de puntos.json.

Lee la corrida más nueva que esté completa en el bucket público smn-ar-wrf (AWS Open Data) y escribe
salida/<id>.json con los valores hora por hora del punto de grilla más cercano. Para no bajar los archivos
enteros (35 MB c/u) se leen por rangos HTTP solo los bloques de las variables que hacen falta.
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.request

import h5py
import numpy as np

BUCKET = "https://smn-ar-wrf.s3.amazonaws.com"
VARIABLES = ["T2", "PP", "HR2", "magViento10", "dirViento10"]
RADIO_KM = 25   # «la zona»: alrededor de cada punto
VERSION = 3     # 2: con la lluvia de la zona; 3: la zona cuenta la hora anterior, la actual y la siguiente
HORAS = int(os.environ.get("SMN_HORAS", "72"))
BLOQUE = 4 << 20  # se piden pedazos de 4 MB


def http(url, rango=None, intentos=4):
    for i in range(intentos):
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={rango[0]}-{rango[1]}"} if rango else {})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception:
            if i == intentos - 1:
                raise
            time.sleep(2 + 3 * i)


class ArchivoRemoto:
    """Archivo de solo lectura sobre HTTP con pedidos por rango (lo que h5py necesita: read/seek/tell)."""

    def __init__(self, url):
        self.url, self.pos, self.cache = url, 0, {}
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=60) as r:
            self.largo = int(r.headers["Content-Length"])

    def seekable(self): return True
    def readable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.largo + off
        return self.pos

    def _bloque(self, n):
        if n not in self.cache:
            ini = n * BLOQUE
            self.cache[n] = http(self.url, (ini, min(self.largo, ini + BLOQUE) - 1))
        return self.cache[n]

    def read(self, size=-1):
        if size is None or size < 0:
            size = self.largo - self.pos
        size = max(0, min(size, self.largo - self.pos))
        partes, pos, fin = [], self.pos, self.pos + size
        while pos < fin:
            n = pos // BLOQUE
            b = self._bloque(n)
            desde = pos - n * BLOQUE
            hasta = min(len(b), fin - n * BLOQUE)
            partes.append(b[desde:hasta])
            pos += hasta - desde
        self.pos = fin
        return b"".join(partes)

    def readinto(self, buf):
        d = self.read(len(buf))
        buf[: len(d)] = d
        return len(d)


def listar(prefijo):
    xml = http(f"{BUCKET}/?list-type=2&prefix={prefijo}").decode()
    return re.findall(r"<Key>([^<]+)</Key>", xml)


def ultima_corrida():
    """La corrida más nueva que ya tiene las 72 horas."""
    hoy = dt.datetime.now(dt.timezone.utc)
    for atras in range(0, 48, 6):
        t = hoy - dt.timedelta(hours=atras)
        t = t.replace(hour=t.hour // 6 * 6, minute=0, second=0, microsecond=0)
        base = f"DATA/WRF/DET/{t:%Y/%m/%d/%H}/WRFDETAR_01H_{t:%Y%m%d_%H}_"
        claves = set(listar(base))
        if all(f"{base}{h:03d}.nc" in claves for h in range(HORAS + 1)):
            return t, base
    raise SystemExit("No hay ninguna corrida completa en las últimas 48 h")


def leer_hora(base, h, indices, zonas):
    with h5py.File(ArchivoRemoto(f"{BUCKET}/{base}{h:03d}.nc"), "r") as f:
        out = {}
        for v in VARIABLES:
            campo = f[v][0]  # el bloque es el mapa entero
            out[v] = [float(campo[i, j]) for i, j in indices]
            if v == "PP":
                # la zona: qué parte tiene lluvia (≥ 0,2 mm en la hora) y el máximo
                out["llz"] = [campo[z] >= 0.2 for z in zonas]   # qué celdas de la zona tienen lluvia
                out["mmz"] = [float(campo[z].max()) for z in zonas]
        return h, out


def main():
    puntos = json.load(open("puntos.json", encoding="utf-8"))
    corrida, base = ultima_corrida()
    print("Corrida", corrida.isoformat(), flush=True)
    publicado = os.environ.get("SMN_PUBLICADO")  # lo que ya está en la página: si es la misma corrida, no se rehace
    if publicado:
        try:
            viejo = json.loads(http(f"{publicado}/{puntos[0]['id']}.json"))
            if viejo.get("corrida") == corrida.strftime("%Y-%m-%dT%H:00Z") and viejo.get("version") == VERSION:
                print("Ya está publicada esta corrida", flush=True)
                return 0
        except Exception:
            pass

    with h5py.File(ArchivoRemoto(f"{BUCKET}/{base}000.nc"), "r") as f:
        lat, lon = f["lat"][:], f["lon"][:]
    indices, zonas = [], []
    for p in puntos:
        d = (lat - p["lat"]) ** 2 + ((lon - p["lon"]) * np.cos(np.radians(p["lat"]))) ** 2
        i, j = np.unravel_index(np.argmin(d), d.shape)
        indices.append((int(i), int(j)))
        km = np.sqrt(((lat - p["lat"]) * 111.2) ** 2 + ((lon - p["lon"]) * 111.2 * np.cos(np.radians(p["lat"]))) ** 2)
        zonas.append(np.nonzero(km <= RADIO_KM))
        print(p["id"], "-> celda", i, j, float(lat[i, j]), float(lon[i, j]), flush=True)

    datos = {}
    with cf.ThreadPoolExecutor(8) as ex:
        for h, out in ex.map(lambda h: leer_hora(base, h, indices, zonas), range(1, HORAS + 1)):
            datos[h] = out
            print("hora", h, flush=True)

    os.makedirs("salida", exist_ok=True)
    for k, p in enumerate(puntos):
        horas = []
        for h in range(1, HORAS + 1):
            o = datos[h]
            # la zona, como chance de un solo modelo: celdas con lluvia en la hora anterior, esta o la siguiente
            vec = [datos[x]["llz"][k] for x in (h - 1, h, h + 1) if x in datos]
            zona3 = float(np.logical_or.reduce(vec).mean() * 100)
            zona1 = float(o["llz"][k].mean() * 100)
            # cada archivo es el estado a esa hora; la lluvia (PP) es la de la hora que termina ahí
            horas.append({
                "utc": (corrida + dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H:00Z"),
                "temp": round(o["T2"][k], 1),
                "mm": round(max(0.0, o["PP"][k]), 1),
                "zona": round(zona3),                 # % de la zona (25 km) con lluvia en la hora anterior, esta o la siguiente
                "zona1": round(zona1),                # % de la zona con lluvia solo en esta hora
                "mmz": round(max(0.0, o["mmz"][k]), 1),  # lo máximo que llueve en la zona
                "hum": round(o["HR2"][k]),
                "viento": round(o["magViento10"][k] * 3.6),  # m/s → km/h
                "dir": round(o["dirViento10"][k]) % 360,
            })
        i, j = indices[k]
        res = {
            "fuente": "SMN · modelo WRF determinístico 4 km (AWS Open Data smn-ar-wrf)",
            "version": VERSION, "radio_km": RADIO_KM,
            "corrida": corrida.strftime("%Y-%m-%dT%H:00Z"),
            "generado": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
            "lugar": p["id"], "lat": round(float(lat[i, j]), 4), "lon": round(float(lon[i, j]), 4),
            "horas": horas,
        }
        with open(f"salida/{p['id']}.json", "w", encoding="utf-8") as fo:
            json.dump(res, fo, ensure_ascii=False, separators=(",", ":"))
    print("Listo", flush=True)


if __name__ == "__main__":
    sys.exit(main())
