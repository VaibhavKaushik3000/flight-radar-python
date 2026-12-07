import time
import requests
from flask import Flask, jsonify, request, send_from_directory

app = Flask(__name__, static_folder="static")

OPENSKY_URL = "https://opensky-network.org/api/states/all"
CACHE_TTL = 10
_cache = {"timestamp": 0, "bbox": None, "data": []}
_trails = {}
_raw_flight_map = {}

try:
    from FlightRadarAPI import FlightRadar24API
    _fr_api = FlightRadar24API()
except Exception:
    _fr_api = None


def _fetch_from_fr24(lamin, lamax, lomin, lomax):
    if not _fr_api:
        return []
    raw = _fr_api.get_flights(bounds=f"{lamax},{lamin},{lomin},{lomax}") or []
    flights = []
    _raw_flight_map.clear()

    for f in raw:
        lat = getattr(f, "latitude", None)
        lon = getattr(f, "longitude", None)
        if lat is None or lon is None:
            continue

        icao24 = (getattr(f, "icao_24bit", "") or getattr(f, "id", "") or "").lower()
        if not icao24:
            continue
        _raw_flight_map[icao24] = f

        flights.append({
            "icao24": icao24,
            "callsign": (getattr(f, "callsign", None) or getattr(f, "number", None) or "UNKNOWN").strip(),
            "flight_number": getattr(f, "number", None) or "",
            "aircraft_code": getattr(f, "aircraft_code", None) or "",
            "country": getattr(f, "origin_country", None) or "Unknown",
            "lon": lon,
            "lat": lat,
            "alt_ft": int(getattr(f, "altitude", 0) or 0),
            "on_ground": bool(getattr(f, "on_ground", 0)),
            "speed_kts": int(getattr(f, "ground_speed", 0) or 0),
            "heading": int(getattr(f, "heading", 0) or 0),
            "vertical_rate": int(getattr(f, "vertical_speed", 0) or 0),
            "origin": getattr(f, "origin_airport_iata", None) or "N/A",
            "destination": getattr(f, "destination_airport_iata", None) or "N/A",
        })
    return flights


def _fetch_from_opensky(lamin, lamax, lomin, lomax):
    resp = requests.get(
        OPENSKY_URL,
        params={"lamin": lamin, "lamax": lamax, "lomin": lomin, "lomax": lomax},
        timeout=12,
    )
    resp.raise_for_status()
    states = resp.json().get("states") or []
    flights = []
    for s in states:
        lon, lat = s[5], s[6]
        if lon is None or lat is None:
            continue
        icao24 = (s[0] or "").lower()
        flights.append({
            "icao24": icao24,
            "callsign": (s[1] or "UNKNOWN").strip(),
            "flight_number": "",
            "aircraft_code": "",
            "country": s[2] or "Unknown",
            "lon": lon,
            "lat": lat,
            "alt_ft": round(s[7] * 3.28084) if s[7] is not None else 0,
            "on_ground": bool(s[8]),
            "speed_kts": round(s[9] * 1.94384) if s[9] is not None else 0,
            "heading": round(s[10]) if s[10] is not None else 0,
            "vertical_rate": round(s[11] * 196.85) if s[11] is not None else 0,
            "origin": "N/A",
            "destination": "N/A",
        })
    return flights


@app.route("/")
def serve_ui():
    return send_from_directory("static", "index.html")


@app.route("/api/flights")
def get_flights():
    lamin = float(request.args.get("lamin", 20.0))
    lamax = float(request.args.get("lamax", 36.0))
    lomin = float(request.args.get("lomin", 68.0))
    lomax = float(request.args.get("lomax", 88.0))

    now = time.time()
    bbox = (round(lamin, 2), round(lamax, 2), round(lomin, 2), round(lomax, 2))

    if _cache["bbox"] == bbox and (now - _cache["timestamp"]) < CACHE_TTL:
        return jsonify({"count": len(_cache["data"]), "flights": _cache["data"], "cached": True})

    flights = []
    try:
        flights = _fetch_from_fr24(lamin, lamax, lomin, lomax)
    except Exception:
        flights = []

    if not flights:
        try:
            flights = _fetch_from_opensky(lamin, lamax, lomin, lomax)
        except Exception as e:
            return jsonify({"count": 0, "flights": [], "error": str(e)})

    for f in flights:
        icao24 = f["icao24"]
        pts = _trails.setdefault(icao24, [])
        if not pts or pts[-1][0] != f["lat"] or pts[-1][1] != f["lon"]:
            pts.append([f["lat"], f["lon"]])
            if len(pts) > 120:
                pts.pop(0)
        f["trail"] = list(pts)

    _cache.update({"timestamp": now, "bbox": bbox, "data": flights})
    return jsonify({"count": len(flights), "flights": flights, "cached": False})


@app.route("/api/track/<icao24>")
def get_flight_route(icao24):
    target = icao24.strip().lower()
    trail = list(_trails.get(target, []))
    origin_name = None
    dest_name = None
    origin_coords = None
    dest_coords = None

    raw_flight = _raw_flight_map.get(target)
    if _fr_api and raw_flight:
        try:
            details = _fr_api.get_flight_details(raw_flight) or {}
            raw_trail = details.get("trail") or []
            parsed = [
                [pt["lat"], pt["lng"]]
                for pt in raw_trail
                if isinstance(pt, dict) and "lat" in pt and "lng" in pt
            ]
            if parsed:
                trail = parsed

            airport = details.get("airport") or {}
            orig = airport.get("origin") or {}
            dest = airport.get("destination") or {}

            if orig.get("name"):
                code = (orig.get("code") or {}).get("iata") or ""
                origin_name = f"{orig['name']} ({code})" if code else orig["name"]
                opos = (orig.get("position") or {})
                if "latitude" in opos and "longitude" in opos:
                    origin_coords = [opos["latitude"], opos["longitude"]]

            if dest.get("name"):
                code = (dest.get("code") or {}).get("iata") or ""
                dest_name = f"{dest['name']} ({code})" if code else dest["name"]
                dpos = (dest.get("position") or {})
                if "latitude" in dpos and "longitude" in dpos:
                    dest_coords = [dpos["latitude"], dpos["longitude"]]
        except Exception:
            pass

    return jsonify({
        "icao24": target,
        "origin_name": origin_name,
        "dest_name": dest_name,
        "origin_coords": origin_coords,
        "dest_coords": dest_coords,
        "trail": trail,
    })


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=True)