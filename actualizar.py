#!/usr/bin/env python3
"""Descarga previsión y mareas y genera datos.json para el parte de playa.

Fuentes (ninguna necesita clave):
  - Open-Meteo:        lluvia, nubes, temperatura, UV y viento de cada playa
  - Open-Meteo Marine: temperatura del agua y altura de ola
  - IHM (Armada):      pleamares y bajamares oficiales de Gijón

Solo usa la biblioteca estándar de Python (3.9 o superior).
"""
import json
import math
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
SALIDA = Path(__file__).resolve().parent / "datos.json"
DIAS = 5  # el parte enseña 3; los otros 2 son margen por si falla una ejecución

# Los identificadores deben coincidir con los de SPOTS en index.html
PLAYAS = {
    "san-lorenzo":   (43.541, -5.654),
    "la-nora":       (43.547, -5.590),
    "espana":        (43.545, -5.529),
    "el-silencio":   (43.566, -6.297),
    "concha-artedo": (43.567, -6.191),
    "san-pedro":     (43.579, -6.221),
    "la-griega":     (43.501, -5.260),
    "la-espasa":     (43.475, -5.215),
    "vega":          (43.480, -5.138),
    "celoriu":       (43.433, -4.812),
}
PUERTO_IHM = 6             # Gijón
CARRERA_COEF_100 = 4.0     # metros de carrera de marea equivalentes a coeficiente 100 (aprox.)


def pedir(url, params, intentos=4):
    """Pide un JSON y reintenta con espera creciente."""
    completa = url + "?" + urllib.parse.urlencode(params, safe=",")
    for n in range(intentos):
        try:
            pet = urllib.request.Request(completa, headers={"User-Agent": "parte-playa-asturias"})
            with urllib.request.urlopen(pet, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            print(f"  intento {n + 1} fallido ({url}): {e}", file=sys.stderr)
            if n == intentos - 1:
                raise
            time.sleep(5 * 2 ** n)


def coordenadas():
    return {
        "latitude": ",".join(str(la) for la, _ in PLAYAS.values()),
        "longitude": ",".join(str(lo) for _, lo in PLAYAS.values()),
        "timezone": "Europe/Madrid",
        "forecast_days": DIAS,
    }


def valores(horario, variable, dia, desde, hasta):
    """Valores de una variable entre dos horas (ambas incluidas) de un día."""
    return [v for t, v in zip(horario["time"], horario[variable])
            if t[:10] == dia and desde <= int(t[11:13]) <= hasta and v is not None]


def redondea(x):
    return math.floor(x + 0.5)


def franja(h, dia, ini, fin):
    """Resume una franja: máximo de lluvia, temperatura, UV y racha; media de nubes y viento."""
    # Lluvia y racha se refieren a la hora ANTERIOR a cada marca: 10-14 h son las marcas 11 a 14
    lluvia = valores(h, "precipitation_probability", dia, ini + 1, fin)
    racha = valores(h, "wind_gusts_10m", dia, ini + 1, fin)
    temp = valores(h, "temperature_2m", dia, ini, fin)
    nubes = valores(h, "cloud_cover", dia, ini, fin)
    uv = valores(h, "uv_index", dia, ini, fin)
    vel = valores(h, "wind_speed_10m", dia, ini, fin)
    dire = valores(h, "wind_direction_10m", dia, ini, fin)
    if not (lluvia and temp and nubes and vel and dire):
        return None
    # La dirección se promedia como vector: la media de 350° y 10° es 0°, no 180°
    x = sum(v * math.sin(math.radians(d)) for v, d in zip(vel, dire))
    y = sum(v * math.cos(math.radians(d)) for v, d in zip(vel, dire))
    return {
        "lluvia": redondea(max(lluvia)),
        "nubes": redondea(sum(nubes) / len(nubes)),
        "temp": redondea(max(temp)),
        "uv": redondea(max(uv)) if uv else None,
        "viento": redondea(sum(vel) / len(vel)),
        "racha": redondea(max(racha)) if racha else None,
        "dir": redondea(math.degrees(math.atan2(x, y))) % 360,
    }


def leer_tiempo(dias):
    resp = pedir("https://api.open-meteo.com/v1/forecast", {
        **coordenadas(),
        "hourly": "temperature_2m,precipitation_probability,cloud_cover,uv_index,"
                  "wind_speed_10m,wind_direction_10m,wind_gusts_10m",
    })
    if len(resp) != len(PLAYAS):
        raise ValueError("Open-Meteo no ha devuelto todas las playas")
    out = {}
    for dia in dias:
        playas = {}
        for pid, r in zip(PLAYAS, resp):
            m, t = franja(r["hourly"], dia, 10, 14), franja(r["hourly"], dia, 14, 18)
            if m and t:
                playas[pid] = {"m": m, "t": t}
        if len(playas) == len(PLAYAS):   # un día incompleto no se publica
            out[dia] = playas
    return out


def leer_mar(dias):
    resp = pedir("https://marine-api.open-meteo.com/v1/marine", {
        **coordenadas(), "hourly": "sea_surface_temperature,wave_height",
    })
    out = {}
    for dia in dias:
        agua, olas = {}, []
        for pid, r in zip(PLAYAS, resp):
            a = valores(r["hourly"], "sea_surface_temperature", dia, 10, 18)
            if a:
                agua[pid] = redondea(sum(a) / len(a))
            olas += valores(r["hourly"], "wave_height", dia, 10, 18)
        out[dia] = {"agua": agua, "olas": round(max(olas), 1) if olas else None}
    return out


def leer_mareas(dias):
    """Mareas por día LOCAL. El IHM da las horas en UTC: hay que pasarlas a hora peninsular."""
    previo = date.fromisoformat(dias[0]) - timedelta(days=1)
    meses = sorted({previo.strftime("%Y%m")} | {d[:7].replace("-", "") for d in dias})
    eventos = []
    for mes in meses:
        r = pedir("https://ideihm.covam.es/api-ihm/getmarea", {
            "request": "gettide", "id": PUERTO_IHM, "format": "json", "month": mes})
        for e in r["mareas"]["datos"]["marea"]:
            utc = datetime.fromisoformat(f"{e['fecha']}T{e['hora']}").replace(tzinfo=timezone.utc)
            eventos.append((utc.astimezone(MADRID), e["tipo"].strip().lower(), float(e["altura"])))
    eventos.sort()
    out = {}
    for dia in dias:
        datos, carreras = [], []
        for i, (cuando, tipo, alt) in enumerate(eventos):
            if cuando.date().isoformat() != dia:
                continue
            datos.append([tipo.capitalize(), cuando.strftime("%H:%M"), alt])
            if i:
                carreras.append(abs(alt - eventos[i - 1][2]))
        if datos:
            coef = redondea(100 * max(carreras) / CARRERA_COEF_100) if carreras else None
            out[dia] = {"coef": coef, "datos": datos}
    return out


def anterior():
    try:
        return json.loads(SALIDA.read_text(encoding="utf-8")).get("dias", {})
    except (OSError, ValueError):
        return {}


def main():
    hoy = datetime.now(MADRID).date()
    dias = [(hoy + timedelta(days=i)).isoformat() for i in range(DIAS)]
    viejo, avisos = anterior(), []

    # El tiempo es imprescindible: si falla, el programa se detiene y la web
    # conserva la última versión buena, con su hora real.
    tiempo = leer_tiempo(dias)
    if any(d not in tiempo for d in dias[:3]):
        raise SystemExit("Previsión incompleta para los tres primeros días: no se publica nada.")

    # Mar y mareas son secundarios: si fallan se reutiliza lo último conocido de ese mismo día.
    try:
        mar = leer_mar(dias)
    except Exception as e:
        print("Aviso, mar:", e, file=sys.stderr)
        mar = {d: viejo[d]["mar"] for d in dias if viejo.get(d, {}).get("mar")}
        avisos.append("mar")
    try:
        mareas = leer_mareas(dias)
    except Exception as e:
        print("Aviso, mareas:", e, file=sys.stderr)
        mareas = {d: viejo[d]["mareas"] for d in dias if viejo.get(d, {}).get("mareas")}
        avisos.append("mareas")

    datos = {
        "generado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "avisos": avisos,
        "dias": {d: {"playas": tiempo[d], "mar": mar.get(d), "mareas": mareas.get(d)}
                 for d in dias if d in tiempo},
    }
    SALIDA.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"datos.json listo: {len(datos['dias'])} días, {len(PLAYAS)} playas, avisos: {avisos or 'ninguno'}")


if __name__ == "__main__":
    main()
