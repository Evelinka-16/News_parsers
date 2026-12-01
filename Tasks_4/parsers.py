import csv
import os
import re
import sys
import time
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

import db
import geo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DAYS = {"ПН": 1, "ВТ": 2, "СР": 3, "ЧТ": 4, "ПТ": 5, "СБ": 6, "ВС": 7}


HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}
PAUSE = 1.0

_session = requests.Session()
_session.headers.update(HEADERS)


def get_html(url, tries=3):
    global _session
    for attempt in range(1, tries + 1):
        try:
            response = _session.get(url, timeout=(10, 30))
            if response.status_code == 200:
                response.encoding = response.apparent_encoding
                time.sleep(PAUSE)
                return response.text
            print(f"Ошибка {response.status_code} на {url}")
        except requests.RequestException as e:
            print(f"Ошибка запроса {url} (попытка {attempt}): {e}")
            _session.close()
            _session = requests.Session()
            _session.headers.update(HEADERS)
        time.sleep(PAUSE * 3)
    return None


ADDR_STOP_WORDS = {
    "москва", "г", "ул", "улица", "д", "дом", "стр", "строение", "корп", "корпус", "кор", "к", "с",
    "пр", "просп", "проспект", "пр-т", "пр-д", "пер", "переулок", "ш", "шоссе", "бул", "б-р", "бульвар",
    "наб", "набережная", "пл", "площадь", "проезд", "аллея", "вл", "владение", "этаж", "бц", "мкр", "пос",
}
DATE_WORDS = {
    "года", "год", "лет", "летия", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
}


def address_key(address):
    text = re.sub(r"[.,;()«»\"]", " ", (address or "").lower().replace("ё", "е"))
    tokens = text.split()
    words = set()
    house = korp = stroenie = None

    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in ("к", "кор", "корп", "корпус") and i + 1 < len(tokens) and tokens[i + 1][0].isdigit():
            m = re.match(r"(\d+)", tokens[i + 1])
            if m and korp is None:
                korp = m.group(1)
            i += 2
            continue
        if token in ("с", "стр", "строение") and i + 1 < len(tokens) and tokens[i + 1][0].isdigit():
            m = re.match(r"(\d+)", tokens[i + 1])
            if m and stroenie is None:
                stroenie = m.group(1)
            i += 2
            continue

        if token[0].isdigit():
            if re.match(r"^\d+-[а-я]+$", token):
                pass
            elif i + 1 < len(tokens) and tokens[i + 1] in DATE_WORDS:
                words.add(token)
            elif house is None:
                m = re.match(r"^(\d+)[а-яa-z]?(?:к(\d+))?(?:с(\d+))?", token)
                if m:
                    house = m.group(1)
                    if m.group(2) and korp is None:
                        korp = m.group(2)
                    if m.group(3) and stroenie is None:
                        stroenie = m.group(3)
        elif token not in ADDR_STOP_WORDS and len(token) >= 4:
            words.add(token)
        i += 1

    return words, house, korp, stroenie


def same_address(a, b):
    words_a, house_a, korp_a, str_a = address_key(a)
    words_b, house_b, korp_b, str_b = address_key(b)
    if not house_a or house_a != house_b:
        return False
    if korp_a and korp_b and korp_a != korp_b:
        return False
    if str_a and str_b and str_a != str_b:
        return False
    return len(words_a & words_b) > 0


def find_same_pool(cursor, address):
    cursor.execute("SELECT pool_id, address FROM pools WHERE address != ''")
    for pool_id, other in cursor.fetchall():
        if same_address(address, other):
            return pool_id
    return None


ATLANT_URL = "https://www.mybasseyn.ru/"
ATLANT_PRICES_URL = "https://www.mybasseyn.ru/czenyi3/"
DINAMO_URL = "https://vodnydynamo.ru/uslugi/bassejn-na-m-vodnyj-stadion"
VITASPORT_URL = "https://vitaclub.ru/bassejn-shhukinskaya-szao/"
MOSSPORT_URL = "https://mso.mossport.ru/"


def _end_price(line):
    m = re.search(r"(\d+)\s*;?\s*$", line)
    return int(m.group(1)) if m else None


def parse_atlant():
    con, cur = db.connect()
    pool_id = db.get_pool_id(cur, ATLANT_URL)
    if pool_id is None:
        print(f"Бассейн {ATLANT_URL} не найден в базе (проверьте data/pools_seed.csv)")
        con.close()
        return

    html = get_html(ATLANT_PRICES_URL)
    if html is None:
        con.close()
        return
    soup = BeautifulSoup(html, "html.parser")
    lines = [t.get_text(" ", strip=True) for t in soup.find_all(["p", "li"]) if t.get_text(" ", strip=True)]

    db.clear_site_data(con, cur, pool_id)
    length_m = lanes = description = None

    for line in lines:
        price = _end_price(line)
        if line.startswith("Размеры бассейна"):
            m = re.search(r"(\d+)\s*метр", line)
            length_m = int(m.group(1)) if m else length_m
            m = re.search(r"(\d+)\s*дорож", line)
            lanes = int(m.group(1)) if m else lanes
        elif line.startswith("Бассейн оказывает"):
            description = line
        elif line.startswith("Работаем"):
            times = re.findall(r"(\d{1,2}:\d{2})\s*до\s*(\d{1,2}:\d{2})", line)
            if len(times) >= 2:
                for day in range(1, 6):
                    db.save_slot(con, cur, pool_id, day, times[0][0].zfill(5), times[0][1])
                for day in (6, 7):
                    db.save_slot(con, cur, pool_id, day, times[1][0].zfill(5), times[1][1])
        elif line.startswith("взрослые -") and price:
            db.save_price(con, cur, pool_id, "single", price, category="adult", note="сеанс 1 час")
        elif line.startswith("дети -") and price:
            db.save_price(con, cur, pool_id, "single", price, category="child", note="сеанс 1 час")
        elif line.startswith("Разовое посещение (") and price:
            family = re.search(r"\((.*?)\)", line).group(1)
            db.save_price(con, cur, pool_id, "single", price, category="family", note=family)
        elif line.startswith("Абонемент на 4 посещения (") and price:
            family = re.search(r"\((.*?)\)", line).group(1)
            db.save_price(con, cur, pool_id, "subscription", price, category="family", note="4 посещения, " + family)
        elif line.startswith("Абонементы на 1 месяц") and price:
            m = re.search(r"(\d+)\s*посещени", line)
            visits = m.group(1) if m else "?"
            category = "child" if "(дети)" in line else "adult"
            db.save_price(con, cur, pool_id, "subscription", price, category=category, note=f"{visits} посещений в месяц")
        elif line.startswith("Абонемент на свободное посещение") and price:
            period = re.search(r"на (\d+ \S+|1 год)", line.replace("на свободное посещение", ""))
            note = "безлимит " + (period.group(1) if period else "")
            db.save_price(con, cur, pool_id, "subscription", price, category="adult", note=note.strip())
        elif line.startswith("Обучение взрослых") and price:
            db.save_price(con, cur, pool_id, "lesson", price, category="adult", note="обучение взрослых с 14 лет")
        elif line.startswith("Обучение детей в группе") and price:
            db.save_price(con, cur, pool_id, "lesson", price, category="child", note="группа, 45 мин")

    has_sauna = 1 if any("саун" in line.lower() for line in lines) else None
    db.update_pool_info(con, cur, pool_id, description=description, length_m=length_m, lanes=lanes, has_sauna=has_sauna)
    con.close()
    print(f"Парсер Атлант: готово (бассейн {length_m} м, дорожек {lanes})")


def parse_dinamo():
    con, cur = db.connect()
    pool_id = db.get_pool_id(cur, DINAMO_URL)
    if pool_id is None:
        print(f"Бассейн {DINAMO_URL} не найден в базе (проверьте data/pools_seed.csv)")
        con.close()
        return

    html = get_html(DINAMO_URL)
    if html is None:
        con.close()
        return
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    db.clear_site_data(con, cur, pool_id)

    m = re.search(r"длина бассейна\s*\S?\s*(\d+)\s*м", text)
    length_m = int(m.group(1)) if m else None
    m = re.search(r"(\d+)\s*плавательных дорожек", text)
    lanes = int(m.group(1)) if m else None
    m = re.search(r"Плавательный бассейн 50х25 м.*?оздоровительного плавания\.", text)
    description = m.group(0) if m else None

    fix_dot = lambda t: t.replace(".", ":").zfill(5)
    m = re.search(r"Понедельник - Суббота с (\d\d\.\d\d) до (\d\d\.\d\d)\s*\S*анитарный час с (\d\d\.\d\d) до (\d\d\.\d\d)", text)
    if m:
        open_t, close_t, san_from, san_to = [fix_dot(x) for x in m.groups()]
        for day in range(1, 6):
            db.save_slot(con, cur, pool_id, day, open_t, san_from)
            db.save_slot(con, cur, pool_id, day, san_to, close_t)
        db.save_slot(con, cur, pool_id, 6, open_t, close_t)
    m = re.search(r"Воскресенье с (\d\d\.\d\d) до (\d\d\.\d\d)", text)
    if m:
        db.save_slot(con, cur, pool_id, 7, fix_dot(m.group(1)), fix_dot(m.group(2)))

    db.update_pool_info(con, cur, pool_id, description=description, length_m=length_m, lanes=lanes)
    con.close()
    print(f"Парсер Динамо: готово (бассейн {length_m} м, дорожек {lanes})")


def parse_vitasport():
    con, cur = db.connect()
    pool_id = db.get_pool_id(cur, VITASPORT_URL)
    if pool_id is None:
        print(f"Бассейн {VITASPORT_URL} не найден в базе (проверьте data/pools_seed.csv)")
        con.close()
        return

    html = get_html(VITASPORT_URL)
    if html is None:
        con.close()
        return
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    db.clear_site_data(con, cur, pool_id)

    m = re.search(r"(\d+)-метров", text)
    length_m = int(m.group(1)) if m else None
    m = re.search(r"В фитнес.клубе VITASPORT на Щукинской.*?открытом воздухе и работают круглый год\.", text)
    description = m.group(0) if m else None

    m = re.search(r"Время работы\s*Пн\.?-Вс\.?\s*(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})", text)
    if m:
        for day in range(1, 8):
            db.save_slot(con, cur, pool_id, day, m.group(1).zfill(5), m.group(2))

    m = re.search(r"Стоимость карты от\s*([\d\s]+?)\s*рубл\w*\s*в месяц", text)
    if m:
        price = int(re.sub(r"\D", "", m.group(1)))
        db.save_price(con, cur, pool_id, "subscription", price, category="adult", note="клубная карта, от, в месяц")

    has_sauna = 1 if "сауны" in text.lower() else None
    db.update_pool_info(con, cur, pool_id, description=description, length_m=length_m, has_sauna=has_sauna)
    con.close()
    print(f"Парсер Vitasport: готово (бассейн {length_m} м)")


def _mossport_schedule(text):
    slots = []
    pattern = re.compile(
        r"(ПН|ВТ|СР|ЧТ|ПТ|СБ|ВС)(?:\s*[-–]\s*(ПН|ВТ|СР|ЧТ|ПТ|СБ|ВС))?"
        r"\s*:\s*с\s*(\d{1,2}:\d{2})\s*до\s*(\d{1,2}:\d{2})",
        re.I,
    )
    for d1, d2, t_from, t_to in pattern.findall(text):
        start, end = DAYS[d1.upper()], DAYS[d2.upper()] if d2 else DAYS[d1.upper()]
        for day in range(start, end + 1):
            slots.append((day, t_from.zfill(5), t_to.zfill(5)))
    return slots


def parse_mossport():
    html = get_html(MOSSPORT_URL)
    if html is None:
        return
    soup = BeautifulSoup(html, "html.parser")
    con, cur = db.connect()
    db.create_tables(con, cur)

    added = merged = 0
    seen_urls = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if "sport-center/" not in href:
            continue
        url = urljoin(MOSSPORT_URL, href)
        if url in seen_urls:
            continue
        seen_urls.add(url)

        parts = [p for p in a.stripped_strings if p != "Подробнее"]
        card_text = " ".join(parts)
        if "бассейн плавательный" not in card_text.lower() or not parts:
            continue

        name = parts[0]
        address = ""
        for p in reversed(parts):
            if "москва" in p.lower() or re.search(r"\b(?:ул\.|проезд|шоссе|пер\.|бульвар|дом)\b", p, re.I):
                address = p.replace("г. Москва,", "").strip(" ,") + ", Москва"
                break
        if not address:
            continue

        pools_info = [p for p in parts[1:] if "бассейн" in p.lower() or "зал" in p.lower()]
        description = "; ".join(dict.fromkeys(pools_info))[:400]
        length_m = 50 if "50-метровый" in card_text.lower() else (25 if "25-метровый" in card_text.lower() else None)

        pool_id = db.get_pool_id(cur, url)
        own = pool_id is not None
        if not own:
            same = find_same_pool(cur, address)
            if same is not None:
                pool_id = same
                merged += 1
            else:
                pool_id = db.add_pool(con, cur, name, url, address=address, chain="МОССПОРТОБЪЕКТ")
                own = True
                added += 1

        detail_html = get_html(url)
        phone = None
        if detail_html:
            detail_text = BeautifulSoup(detail_html, "html.parser").get_text(" ", strip=True)
            m = re.search(r"\+7\s*\(\d{3}\)\s*\d{3}-\d{2}-\d{2}(?:\s*\(доб\.\s*\d+\))?", detail_text)
            phone = m.group(0) if m else None

        if own:
            db.update_pool_info(con, cur, pool_id, description=description or None, length_m=length_m, phone=phone)
        else:
            db.fill_missing_info(con, cur, pool_id, description=description or None, length_m=length_m)
            if phone:
                cur.execute("UPDATE pools SET phone = ? WHERE pool_id = ? AND (phone IS NULL OR phone = '')", (phone, pool_id))
                con.commit()

        slots = _mossport_schedule(card_text)
        if slots and (own or not db.has_rows(cur, "schedule_slots", pool_id)):
            source = "site" if own else "agg"
            for day, t_from, t_to in slots:
                db.save_slot(con, cur, pool_id, day, t_from, t_to, source=source)

    con.close()
    print(f"Парсер МОССПОРТОБЪЕКТ: новых - {added}, совпало с уже имеющимися - {merged}")


BASSEINY_SITEMAP = "https://basseiny.online/sitemap.xml"
OVERPASS_SERVERS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
OVERPASS_QUERY = """
[out:json][timeout:90];
area["name"="Москва"]["boundary"="administrative"]["admin_level"="4"]->.a;
(
  nwr["leisure"="swimming_pool"]["name"](area.a);
  nwr["leisure"="sports_centre"]["sport"~"swimming"]["name"](area.a);
  nwr["leisure"="fitness_centre"]["swimming_pool"="yes"]["name"](area.a);
  nwr["leisure"="water_park"]["name"](area.a);
  nwr["leisure"="sauna"]["name"](area.a);
  nwr["amenity"="public_bath"]["name"](area.a);
);
out center tags;
"""
OSM_CENTER = (55.7558, 37.6173)
OSM_MKAD_RADIUS_KM = 19
OSM_SAME_PLACE_M = 150
OSM_PRIVATE = {"private", "no", "customers", "residents"}
OSM_BAD_NAME = re.compile(r"отел|hotel|гостиниц|резиденц|апарт|посольств|санатор|\bжк\b|villa|вилла", re.I)
OSM_SPA_NAME = re.compile(r"баня|бани|сауна|спа\b|spa\b|термы|хамам", re.I)


def _get_value(strong):
    parts = []
    for sibling in strong.next_siblings:
        if getattr(sibling, "name", None) == "strong":
            break
        parts.append(sibling.get_text(" ") if hasattr(sibling, "get_text") else str(sibling))
    return " ".join(" ".join(parts).split())


def _get_fields(soup):
    fields = {}
    for strong in soup.find_all("strong"):
        label = strong.get_text(strip=True).rstrip(":").strip()
        if label in ("Город", "Адрес", "Длина бассейна", "Дорожек", "Длительность сеанса", "Стоимость входа"):
            fields[label] = _get_value(strong)
    return fields


def _fix_time(hours, minutes):
    return f"{int(hours):02d}:{minutes}"


def _parse_prices(text):
    text = text.replace("\xa0", " ")
    online = "бронировании онлайн" in text
    text = re.sub(r"\*?\s*Цена при бронировании онлайн", " ", text)

    m = re.search(r"(\d+)\s*[–-]\s*(\d+)\s*₽", text)
    if m:
        return [{"price": int(m.group(1)), "category": "adult", "day_type": "any",
                 "time_from": "", "time_to": "", "note": f"от {m.group(1)} до {m.group(2)}"}]

    found = [(m.start(), m.end(), int(m.group(1).replace(" ", "")))
             for m in re.finditer(r"(?<![\d:.\-])(\d{1,3}(?: \d{3})+|\d+)\s*₽", text)]

    kept, skipped_end, skip_next = [], {}, False
    for i, (start, end, value) in enumerate(found):
        if skip_next:
            skip_next = False
            skipped_end[kept[-1][0]] = end
            continue
        kept.append((start, end, value))
        if i + 1 < len(found):
            between = text[end:found[i + 1][0]]
            if not re.search(r"[A-Za-zА-Яа-я]", between) and found[i + 1][2] >= value:
                skip_next = True

    result, prev_end = [], 0
    for index, (start, end, value) in enumerate(kept):
        before = text[prev_end:start].lower()
        next_start = kept[index + 1][0] if index + 1 < len(kept) else len(text)
        after = text[end:next_start].lower()
        prev_end = skipped_end.get(start, end)

        context = before if re.search(r"[а-я]", before) else (after if re.search(r"[а-я]", after) else "")

        category = "child" if "дет" in context else ("senior" if ("60+" in context or "пенсион" in context) else "adult")
        day_type = "any"
        if "выходн" in context and "будн" not in context:
            day_type = "weekend"
        elif ("будн" in context or "пн-чт" in context) and "выходн" not in context:
            day_type = "weekday"
        elif "пт-вс" in context:
            day_type = "weekend"

        time_from = time_to = ""
        m = re.search(r"с\s*(\d{1,2})[:\-.](\d{2})\s*до\s*(\d{1,2})[:\-.](\d{2})", context)
        if m:
            time_from, time_to = _fix_time(m.group(1), m.group(2)), _fix_time(m.group(3), m.group(4))
        else:
            m = re.search(r"до\s*(\d{1,2})[:\-.](\d{2})", context)
            if m:
                time_to = _fix_time(m.group(1), m.group(2))
            m = re.search(r"после\s*(\d{1,2})[:\-.](\d{2})", context)
            if m:
                time_from = _fix_time(m.group(1), m.group(2))

        note = re.sub(r"\s*\bот$", "", " ".join(re.sub(r"[*₽—–]", " ", context).split()))[:60]
        if re.search(r"\bот\s*$", before.strip()):
            note = ("от " + note).strip()
        if online and not note:
            note = "цена при онлайн-бронировании"

        result.append({"price": value, "category": category, "day_type": day_type,
                       "time_from": time_from, "time_to": time_to, "note": note})
    return result


def _get_slots(soup):
    slots = set()
    for day_div in soup.find_all("div", id=re.compile(r"^day\d+")):
        day = DAYS.get(day_div.get_text(strip=True)[:2].upper())
        if day is None:
            continue
        for span in day_div.parent.find_all("span", id=re.compile(r"^time")):
            m = re.fullmatch(r"(\d{2}:\d{2})-(\d{2}:\d{2})", span.get_text(strip=True))
            if m:
                slots.add((day, m.group(1), m.group(2)))
    return slots


def _get_description(soup):
    for p in soup.find_all(["p", "div"]):
        text = p.get_text(" ", strip=True)
        if "находится по адресу" in text and len(text) < 600:
            return text
    return None


def parse_basseiny():
    xml = get_html(BASSEINY_SITEMAP)
    urls = re.findall(r"<loc>(.*?)</loc>", xml) if xml else []
    con, cur = db.connect()
    added = merged = 0

    for number, url in enumerate(urls, 1):
        print(f"basseiny.online: страница {number} из {len(urls)}")
        html = get_html(url)
        if html is None:
            continue
        soup = BeautifulSoup(html, "html.parser")
        fields = _get_fields(soup)

        address = fields.get("Адрес", "")
        if fields.get("Город") != "Москва" or not re.search(r"\d", address):
            continue
        name = soup.find("h1").get_text(" ", strip=True) if soup.find("h1") else address

        pool_id = db.get_pool_id(cur, url)
        own = pool_id is not None
        if not own:
            same = find_same_pool(cur, address)
            if same is not None:
                pool_id = same
                merged += 1
            else:
                pool_id = db.add_pool(con, cur, name, url, address=address, chain="basseiny.online")
                own = True
                added += 1

        source = "site" if own else "agg"
        db.clear_site_data(con, cur, pool_id, source=source)

        numbers = re.findall(r"\d+", fields.get("Длина бассейна", ""))
        length = max(int(n) for n in numbers) if numbers else None
        m = re.search(r"\d+", fields.get("Дорожек", ""))
        lanes = int(m.group()) if m else None

        main_text = soup.get_text(" ", strip=True).split("Ближайшие бассейны")[0]
        needs_certificate = (
            1 if re.search(r"необходима\s+медицинская справка", main_text)
            else (0 if re.search(r"справка не нужна", main_text, re.I) else None)
        )
        has_sauna = 1 if re.search(r"саун", main_text, re.I) else None

        if own:
            db.update_pool_info(con, cur, pool_id, description=_get_description(soup), length_m=length,
                                lanes=lanes, needs_certificate=needs_certificate, has_sauna=has_sauna)
        else:
            db.fill_missing_info(con, cur, pool_id, length_m=length, lanes=lanes,
                                 needs_certificate=needs_certificate, has_sauna=has_sauna)

        if own or not db.has_rows(cur, "prices", pool_id):
            duration = fields.get("Длительность сеанса", "")
            m = re.search(r"\d+", duration)
            session_note = f"сеанс {m.group()} мин" if m and "без огр" not in duration else ""
            for p in _parse_prices(fields.get("Стоимость входа", "")):
                note = ", ".join(x for x in (session_note, p["note"]) if x)
                db.save_price(con, cur, pool_id, "single", p["price"], day_type=p["day_type"],
                              time_from=p["time_from"], time_to=p["time_to"], category=p["category"],
                              note=note, source=source)
        if own or not db.has_rows(cur, "schedule_slots", pool_id):
            for day, t_from, t_to in sorted(_get_slots(soup)):
                db.save_slot(con, cur, pool_id, day, t_from, t_to, source=source)

    con.close()
    print(f"Парсер basseiny.online: новых бассейнов - {added}, совпало с уже имеющимися - {merged}")


def _osm_download():
    for server in OVERPASS_SERVERS:
        for attempt in range(2):
            try:
                response = requests.post(server, data={"data": OVERPASS_QUERY}, timeout=(10, 120),
                                         headers={"User-Agent": "pool-finder-coursework/1.0"})
                if response.status_code == 200:
                    return response.json()["elements"]
                print(f"OpenStreetMap: {server} ответил {response.status_code} (попытка {attempt + 1})")
            except (requests.RequestException, ValueError, KeyError) as e:
                print(f"OpenStreetMap: {server} не отвечает ({e})")
            time.sleep(15)
    return None


def parse_osm():
    elements = _osm_download()
    if elements is None:
        print("Парсер OpenStreetMap: не удалось скачать данные (проверьте интернет)")
        return

    con, cur = db.connect()
    db.create_tables(con, cur)
    existing = db.get_pools_with_coords(cur)
    added = skipped = 0

    for el in elements:
        tags = el.get("tags", {})
        name = tags.get("name", "").strip()
        point = (el["lat"], el["lon"]) if "lat" in el else (
            (el["center"]["lat"], el["center"]["lon"]) if el.get("center") else None
        )
        if not name or point is None or tags.get("access") in OSM_PRIVATE or OSM_BAD_NAME.search(name):
            continue
        lat, lon = point
        if geo.distance_km(lat, lon, *OSM_CENTER) > OSM_MKAD_RADIUS_KM:
            continue

        if any(geo.distance_km(lat, lon, e_lat, e_lon) * 1000 < OSM_SAME_PLACE_M for _, e_lat, e_lon in existing):
            skipped += 1
            continue
        street, number = tags.get("addr:street", ""), tags.get("addr:housenumber", "")
        address = (f"{street}, {number}, Москва" if number else f"{street}, Москва") if street else ""
        if address and find_same_pool(cur, address):
            skipped += 1
            continue

        url = tags.get("website") or tags.get("contact:website") or f"https://www.openstreetmap.org/{el['type']}/{el['id']}"
        if db.get_pool_id(cur, url) is not None:
            skipped += 1
            continue

        if tags.get("leisure") == "fitness_centre":
            venue = "fitness"
        elif tags.get("leisure") in ("sauna", "water_park") or tags.get("amenity") == "public_bath" or OSM_SPA_NAME.search(name):
            venue = "spa"
        else:
            venue = "pool"

        station, _ = geo.nearest_station(lat, lon)
        pool_id = db.add_pool(con, cur, name, url, address=address, metro=station,
                              chain="OpenStreetMap", lat=lat, lon=lon, venue_type=venue)
        existing.append((pool_id, lat, lon))

        description = tags.get("description", "")
        if tags.get("opening_hours"):
            description = (description + " Часы работы: " + tags["opening_hours"]).strip()
        is_sauna = 1 if tags.get("leisure") == "sauna" or tags.get("amenity") == "public_bath" else None
        if description or is_sauna:
            db.update_pool_info(con, cur, pool_id, description=description or None, has_sauna=is_sauna)
        added += 1

    con.close()
    print(f"Парсер OpenStreetMap: добавлено {added}, пропущено как повторы {skipped}")


CLUBS_FILE = os.path.join(DATA_DIR, "clubs_moscow.csv")
SPA_FILE = os.path.join(DATA_DIR, "spa_candidates.csv")
SPA_USEFUL = ("баня", "бани", "сауна", "бассейн", "термальн", "хамам", "хаммам")


def _clean_text(html):
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    meta_desc = meta["content"].strip() if meta and meta.get("content") else ""
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    return text, meta_desc, title


def _extract_info(text, meta_desc, title):
    low = text.lower()
    length_m = 50 if re.search(r"\b50\s*(?:м\b|метр)", low) else (25 if re.search(r"\b25\s*(?:м\b|метр)", low) else None)
    m_lanes = re.search(r"\b(\d{1,2})\s+дорож", low)
    lanes = int(m_lanes.group(1)) if m_lanes and 1 <= int(m_lanes.group(1)) <= 20 else None
    m_phone = re.search(r"(?:\+7|8)\s*[\(\-]?\d{3}[\)\-]?\s*\d{3}[-\s]?\d{2}[-\s]?\d{2}", text)
    description = re.sub(r"\s+", " ", meta_desc or title)[:400] if (meta_desc or title) else None

    return {
        "description": description,
        "length_m": length_m,
        "lanes": lanes,
        "has_sauna": 1 if re.search(r"саун|хаммам|хамам|парн|русская баня", low) else None,
        "has_kids_pool": 1 if re.search(r"детск\w+\s+бассейн|груднич|лягушатник", low) else None,
        "phone": m_phone.group(0).strip() if m_phone else None,
    }


def _extract_single_price(text):
    m = re.search(r"разов(?:ое|ый|ого)\s+(?:посещени[ея]|визит)\D{0,25}(\d[\d\s]{2,5})\s*(?:₽|руб)", text, re.I)
    if not m:
        return None
    val = int(re.sub(r"\s+", "", m.group(1)))
    return val if 150 <= val <= 15000 else None


def parse_clubs():
    if not os.path.exists(CLUBS_FILE):
        print("Нет файла data/clubs_moscow.csv, пропускаем.")
        return

    con, cur = db.connect()
    db.create_tables(con, cur)
    added = merged = failed = 0
    html_cache = {}

    with open(CLUBS_FILE, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = (row.get("name") or "").strip()
            url = (row.get("url") or "").strip()
            address = (row.get("address") or "").strip()
            metro_name = (row.get("metro") or "").strip()
            chain = (row.get("chain") or "").strip()
            venue_type = (row.get("venue_type") or "pool").strip()
            if not name or not url or not address:
                continue

            base_url = url.split("#")[0]
            if base_url not in html_cache:
                html_cache[base_url] = get_html(base_url)
            html = html_cache[base_url]
            if html is None:
                failed += 1
                print(f"Не удалось скачать: {name} ({base_url})")

            info, single_price = {}, None
            if html:
                text, meta_desc, title = _clean_text(html)
                info = _extract_info(text, meta_desc, title)
                single_price = _extract_single_price(text)

            pool_id = db.get_pool_id(cur, url)
            own = pool_id is not None
            if not own:
                same_id = find_same_pool(cur, address)
                if same_id is not None:
                    pool_id = same_id
                    merged += 1
                    cur.execute(
                        "UPDATE pools SET url = ? WHERE pool_id = ? AND url LIKE 'https://yandex.ru/maps%'",
                        (url, pool_id),
                    )
                    con.commit()
                else:
                    pool_id = db.add_pool(con, cur, name, url, address=address, metro=metro_name,
                                          chain=chain, venue_type=venue_type)
                    own = True
                    added += 1

            phone = info.pop("phone", None)
            if own:
                db.update_pool_info(con, cur, pool_id, phone=phone, **info)
            else:
                db.fill_missing_info(con, cur, pool_id, **info)
                if phone:
                    cur.execute("UPDATE pools SET phone = ? WHERE pool_id = ? AND (phone IS NULL OR phone = '')", (phone, pool_id))
                    con.commit()

            if single_price:
                if own:
                    db.clear_site_data(con, cur, pool_id, source="site")
                    db.save_price(con, cur, pool_id, "single", single_price, source="site")
                elif not db.has_rows(cur, "prices", pool_id):
                    db.save_price(con, cur, pool_id, "single", single_price, source="site")

    con.close()
    print(f"Парсер клубов Москвы: новых - {added}, совпало с уже имеющимися - {merged}, недоступных сайтов - {failed}")


def parse_spa_yandex():
    if not os.path.exists(SPA_FILE):
        print("Парсер бань и спа: нет файла data/spa_candidates.csv")
        return

    con, cur = db.connect()
    db.create_tables(con, cur)
    added = skipped = 0

    with open(SPA_FILE, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name, address, category = row["name"].strip(), row["address"].strip(), row["category"].strip()
            if not any(word in (category + " " + name).lower() for word in SPA_USEFUL):
                continue
            url = "https://yandex.ru/maps/213/moscow/search/" + quote(f"{name} {address} Москва")
            if db.get_pool_id(cur, url) is not None or find_same_pool(cur, address):
                skipped += 1
                continue
            lower = category.lower()
            venue = "fitness" if "фитнес" in lower and "баня" not in lower and "сауна" not in lower else "spa"
            pool_id = db.add_pool(con, cur, name, url, address=address + ", Москва", chain="Яндекс.Карты", venue_type=venue)
            db.update_pool_info(con, cur, pool_id, description=category,
                                has_sauna=1 if ("сауна" in lower or "баня" in lower) else None)
            added += 1

    con.close()
    print(f"Парсер бань и спа: добавлено {added}, пропущено как повторы {skipped}")


KNOWN_DRIVER_PATHS = [
    os.path.expanduser(r"~\.cache\selenium\chromedriver\win64\156.0.8078.47\chromedriver.exe"),
]


def create_driver(headless=True, timeout=15):
    from selenium import webdriver
    from selenium.common.exceptions import WebDriverException
    from selenium.webdriver.chrome.options import Options as ChromeOptions
    from selenium.webdriver.chrome.service import Service as ChromeService

    opts = ChromeOptions()
    if headless:
        opts.add_argument("--headless=new")
    for arg in (
        "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
        "--window-size=1920,1080", "--lang=ru-RU,ru",
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ):
        opts.add_argument(arg)

    driver_executable = next((p for p in KNOWN_DRIVER_PATHS if os.path.exists(p)), None)
    try:
        driver = (
            webdriver.Chrome(service=ChromeService(executable_path=driver_executable), options=opts)
            if driver_executable else webdriver.Chrome(options=opts)
        )
        driver.set_page_load_timeout(timeout)
        return driver
    except WebDriverException as e:
        print(f"[Selenium] Ошибка запуска браузера: {e}")
        return None


def fetch_rendered_html(url, wait_selector=None, timeout=12):
    from selenium.common.exceptions import TimeoutException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    driver = create_driver(headless=True, timeout=timeout)
    if not driver:
        return None, ""
    try:
        driver.get(url)
        if wait_selector:
            try:
                WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.CSS_SELECTOR, wait_selector)))
            except TimeoutException:
                pass
        time.sleep(1.0)
        return driver.page_source, driver.title
    except Exception as e:
        print(f"[Selenium] Ошибка загрузки URL '{url}': {e}")
        return None, ""
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def parse_pool_dynamic(url):
    html, title = fetch_rendered_html(url)
    if not html:
        return None
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)

    prices = []
    for m in re.finditer(r"(?:разов|билет|вход|сеанс)[^\d\n]{0,30}(\d[\d\s]{2,4})\s*(?:₽|руб)", text, re.I):
        val = int(re.sub(r"\s+", "", m.group(1)))
        if 200 <= val <= 10000:
            prices.append({"kind": "single", "price": val, "note": m.group(0)[:40]})
    for m in re.finditer(r"(?:абонемент|клубная карта)[^\d\n]{0,30}(\d[\d\s]{3,5})\s*(?:₽|руб)", text, re.I):
        val = int(re.sub(r"\s+", "", m.group(1)))
        if 2000 <= val <= 120000:
            prices.append({"kind": "subscription", "price": val, "note": m.group(0)[:40]})

    length_m = 50 if re.search(r"\b50\s*(?:м\b|метр)", text, re.I) else (25 if re.search(r"\b25\s*(?:м\b|метр)", text, re.I) else None)
    m_lanes = re.search(r"(\d{1,2})\s*(?:дорожк|дорожек)", text, re.I)
    lanes = int(m_lanes.group(1)) if m_lanes and 1 <= int(m_lanes.group(1)) <= 16 else None

    return {
        "url": url,
        "title": title,
        "length_m": length_m,
        "lanes": lanes,
        "has_sauna": 1 if re.search(r"саун|хамам|хаммам|баня|парная", text, re.I) else 0,
        "has_kids": 1 if re.search(r"детск\w+\s*бассейн|лягушатник|груднич", text, re.I) else 0,
        "prices": prices,
        "html_len": len(html),
    }


def parse_selenium():
    print("[Selenium] Запуск динамического парсера...")
    for url in ("https://chayka-sport.ru", "https://aqua.luzhniki.ru"):
        try:
            print(f"[Selenium] Проверка динамической страницы: {url}")
            data = parse_pool_dynamic(url)
            if data:
                print(f"[Selenium] Успешно получены данные: {data['title'][:50]} (найдено цен: {len(data['prices'])})")
        except Exception as e:
            print(f"[Selenium] Ошибка при обработке {url}: {e}")
    print("[Selenium] Динамический парсинг завершён.")


def parse_all():
    for fn in (
        parse_atlant, parse_dinamo, parse_vitasport, parse_mossport,
        parse_basseiny, parse_osm, parse_clubs, parse_spa_yandex, parse_selenium,
    ):
        try:
            fn()
        except Exception as e:
            print(f"Ошибка в {fn.__name__}: {e}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        info = parse_pool_dynamic(sys.argv[1])
        print(info if info else "Не удалось получить данные через Selenium.")
    else:
        parse_all()
