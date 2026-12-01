import csv
import math
import os
import re
import time

import requests

import db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIONS_FILE = os.path.join(BASE_DIR, "data", "metro_stations.csv")

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_HEADERS = {"User-Agent": "pool-finder-coursework/1.0 (student project)"}
MKAD_RADIUS_KM = 20

WALK_SPEED = 80
DETOUR = 1.3
MAX_MIN = 30

_stations = None


def load_stations():
    global _stations
    if _stations is None:
        _stations = []
        with open(STATIONS_FILE, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                _stations.append((row["name"], row["line"], float(row["lat"]), float(row["lon"])))
    return _stations


def distance_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def nearest_station(lat, lon):
    best_name = None
    best_dist = None
    for name, line, s_lat, s_lon in load_stations():
        d = distance_km(lat, lon, s_lat, s_lon)
        if best_dist is None or d < best_dist:
            best_name, best_dist = name, d
    return best_name, round(best_dist * 1000)


def walk_minutes(distance_m):
    return max(1, round(distance_m * DETOUR / WALK_SPEED))


def link_all():
    con, cur = db.connect()
    db.create_tables(con, cur)
    total = 0
    for pool_id, lat, lon in db.get_pools_with_coords(cur):
        nearest = {}
        for name, line, s_lat, s_lon in load_stations():
            d = round(distance_km(lat, lon, s_lat, s_lon) * 1000)
            if name not in nearest or d < nearest[name]:
                nearest[name] = d
        ordered = sorted(nearest.items(), key=lambda item: item[1])

        db.clear_pool_metro(con, cur, pool_id)
        for i, (name, d) in enumerate(ordered):
            minutes = walk_minutes(d)
            if i == 0 or minutes <= MAX_MIN:
                db.save_pool_metro(con, cur, pool_id, name, d, minutes)
                total += 1
    con.close()
    return total


def coverage(max_min=15):
    con, cur = db.connect()
    db.create_tables(con, cur)
    cur.execute("SELECT station, COUNT(*) FROM pool_metro WHERE walk_min <= ? GROUP BY station", (max_min,))
    counts = dict(cur.fetchall())
    con.close()
    names = sorted({name for name, line, lat, lon in load_stations()})
    return [(name, counts.get(name, 0)) for name in names]


def stations_for_map():
    return [{"name": name, "line": line, "lat": lat, "lon": lon}
            for name, line, lat, lon in load_stations()]


def pools_for_map():
    con, cur = db.connect()
    db.create_tables(con, cur)
    cur.execute("""
        SELECT p.pool_id, p.name, p.address, p.lat, p.lon, p.venue_type, p.url, p.metro,
               p.length_m, p.lanes, p.has_sauna, p.has_kids_pool, p.needs_certificate,
               p.rating, p.zoom_min, p.is_featured,
               AVG(CASE WHEN pr.kind = 'single' AND pr.price > 0 THEN pr.price END) AS avg_single,
               MIN(CASE WHEN pr.kind = 'single' AND pr.price > 0 THEN pr.price END) AS min_single,
               AVG(CASE WHEN pr.price > 0 THEN pr.price END) AS avg_all,
               MIN(CASE WHEN pr.price > 0 THEN pr.price END) AS min_all
        FROM pools p
        LEFT JOIN prices pr ON p.pool_id = pr.pool_id
        WHERE p.lat IS NOT NULL AND p.lon IS NOT NULL
        GROUP BY p.pool_id
        ORDER BY p.is_featured DESC, p.rating DESC, p.name
    """)
    rows = cur.fetchall()
    con.close()

    venue_labels = {
        "pool": "Спортивный бассейн",
        "fitness": "Фитнес-клуб с бассейном",
        "spa": "Термальный комплекс / СПА",
    }

    pools = []
    for r in rows:
        (pool_id, name, address, lat, lon, venue_type, url, metro,
         length_m, lanes, has_sauna, has_kids, needs_cert,
         rating, zoom_min, is_featured,
         avg_single, min_single, avg_all, min_all) = r

        if avg_single is not None:
            avg_check = f"~{int(round(avg_single))} ₽"
        elif avg_all is not None:
            avg_check = f"~{int(round(avg_all))} ₽"
        else:
            avg_check = "По запросу"

        pools.append({
            "id": pool_id,
            "name": name,
            "address": address or "Москва",
            "lat": lat,
            "lon": lon,
            "venue_type": venue_type or "pool",
            "venue_name": venue_labels.get(venue_type, "Бассейн"),
            "url": url,
            "metro": metro or "",
            "length_m": length_m,
            "lanes": lanes,
            "has_sauna": bool(has_sauna),
            "has_kids_pool": bool(has_kids),
            "needs_certificate": bool(needs_cert),
            "avg_check": avg_check,
            "min_price": int(min_single) if min_single else (int(min_all) if min_all else None),
            "rating": round(float(rating), 1) if rating is not None else None,
            "zoom_min": int(zoom_min or 14),
            "is_featured": bool(is_featured),
        })
    return pools


def address_variants(address):
    a = re.sub(r"\(.*?\)", " ", address)
    a = re.sub(r"\bБ\.\s*", "Большая ", a)
    a = re.sub(r"\bМ\.\s*", "Малая ", a)
    a = re.sub(r"\b(?:дом|д|вл|владение)\.?\s*(?=\d)", "", a, flags=re.I)

    a = re.sub(r"\b(?:б-р|бул)\.?(?=[\s,]|$)", "бульвар", a, flags=re.I)
    a = re.sub(r"\bул\.\s*(?=[\w-]+\s+(?:пр|проезд)\b)", "", a, flags=re.I)
    a = re.sub(r"\bул\.?(?=[\s,]|$)", "улица", a, flags=re.I)
    a = re.sub(r"\bмкр\.?(?=[\s,]|$)", "микрорайон", a, flags=re.I)
    a = re.sub(r"([\w-]+)\s+Б\.(?=[\s,]|$)", r"Большая \1", a)
    a = re.sub(r"\bпр\.(?=[\s,])", "проезд", a, flags=re.I)
    a = re.sub(r"\b(?:просп|пр-т)\.?(?=[\s,]|$)", "проспект", a, flags=re.I)
    a = re.sub(r"\bш\.(?=[\s,]|$)", "шоссе", a, flags=re.I)
    a = re.sub(r"\bпер\.(?=[\s,]|$)", "переулок", a, flags=re.I)
    a = re.sub(r"\bнаб\.(?=[\s,]|$)", "набережная", a, flags=re.I)

    city = "Зеленоград" if "зеленоград" in a.lower() else "Москва"
    a = re.sub(r"\b(?:г\.\s*)?(?:Москва|Зеленоград|Внуково)\b", "", a, flags=re.I)

    m = re.search(
        r"(?<![\w-])(\d+)(?!\d)(?!-[а-яё])"
        r"(?!\s+(?:года?|лет(?:ия)?|января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\b)"
        r"(?:/(\d+)|\s?([А-Яа-яA-Za-z])(?![А-Яа-яA-Za-z\d]))?",
        a,
        flags=re.I,
    )
    if not m:
        return []
    raw_street = a[:m.start()].strip(" ,.")
    street = re.sub(r"(?:^|[\s,]+)\b(?:корп|копр|кор|корпус)$", "", raw_street, flags=re.I).strip(" ,.")
    number = m.group(1)
    letter = m.group(3) or ""
    rest = a[m.end():]
    korp = re.search(r"(?:корп|копр|кор|к)\.?\s*(\d+)", rest, flags=re.I)
    stroenie = re.search(r"(?:стр|строение|с)\.?\s*(\d+)", rest, flags=re.I)
    korp = korp.group(1) if korp else ""
    stroenie = stroenie.group(1) if stroenie else ""

    house = number + letter
    variants = []
    full = house + ("к" + korp if korp else "") + ("с" + stroenie if stroenie else "")
    street_forms = [street] if street else []
    for prefix in ("улица", "проезд"):
        if street.lower().startswith(prefix + " "):
            street_forms.append(street[len(prefix) + 1:].strip() + " " + prefix)

    if not street and city == "Зеленоград":
        variants.append(f"Зеленоград, корпус {korp or number}")

    for sf in street_forms:
        for h in (full, house + ("к" + korp if korp else ""), house, number):
            variants.append(f"{sf}, {h}, {city}")
    if street:
        variants.append(f"{street}, {city}")

    result = []
    for v in variants:
        if v not in result:
            result.append(v)
    return result


def ask_nominatim(query):
    params = {"q": query, "format": "json", "limit": 1, "countrycodes": "ru"}
    for attempt in range(3):
        try:
            response = requests.get(NOMINATIM_URL, params=params, headers=NOMINATIM_HEADERS, timeout=30)
            data = response.json()
            time.sleep(1)
            return data
        except (requests.RequestException, ValueError) as e:
            print(f"[geocode] '{query}' (попытка {attempt + 1}): {e}")
            time.sleep(3)
    return None


def geocode(address):
    for query in address_variants(address):
        data = ask_nominatim(query)
        if data:
            return float(data[0]["lat"]), float(data[0]["lon"])
    return None


def fill_pool_coords():
    con, cur = db.connect()
    for pool_id, address in db.get_pools_without_coords(cur):
        point = geocode(address)
        if point is None:
            print(f"Не нашли координаты: {address}")
            continue
        chain = cur.execute("SELECT chain FROM pools WHERE pool_id = ?", (pool_id,)).fetchone()[0]
        if chain == "Яндекс.Карты" and distance_km(point[0], point[1], 55.7558, 37.6173) > MKAD_RADIUS_KM:
            db.delete_pool(con, cur, pool_id)
            print(f"За МКАД, убрали: {address}")
            continue
        station, dist_m = nearest_station(point[0], point[1])
        db.update_pool_coords(con, cur, pool_id, point[0], point[1], station)
        print(f"{address}: {point}, метро {station} ({dist_m} м)")
    con.close()


if __name__ == "__main__":
    fill_pool_coords()
    print("Привязок:", link_all())
