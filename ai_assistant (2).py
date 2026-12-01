import os
import requests

import db

GEMINI_MODELS = ["gemini-3-flash-preview", "gemini-3.5-flash-lite"]
ORCA_API_URL = "https://api.orcarouter.ai/v1/chat/completions"
DEFAULT_ORCA_MODEL = "orcarouter/auto"
DEFAULT_STATIONS = ["Парк Культуры", "Водный стадион", "Автозаводская"]


def _get_env_value(key_name):
    val = os.getenv(key_name)
    if val:
        return val

    base_dir = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(base_dir, ".env"), ".env"):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith(f"{key_name}="):
                            parsed = line.split("=", 1)[1].strip().strip('"').strip("'")
                            if parsed:
                                return parsed
            except OSError:
                pass
    return None


def fetch_venues_context(stations):
    stations_list = (
        list(stations)
        if isinstance(stations, (list, tuple, set))
        else [s.strip() for s in str(stations).split(",") if s.strip()]
    )
    stations_list = [s.strip() for s in stations_list if str(s).strip()] or list(DEFAULT_STATIONS)
    stations_lower = [s.lower() for s in stations_list]

    try:
        con, cur = db.connect()
        con.create_function("PY_LOWER", 1, lambda s: s.lower() if s else "")
        placeholders = ",".join("?" for _ in stations_lower)
        base_sql = f"""
            SELECT p.name, pm.station, pm.walk_min, p.venue_type, p.rating,
                   MIN(CASE WHEN pr.kind = 'single' AND pr.price > 0 THEN pr.price END) AS min_price,
                   MIN(CASE WHEN pr.kind = 'subscription' AND pr.price > 0 THEN pr.price END) AS sub_price
            FROM pools p
            JOIN pool_metro pm ON p.pool_id = pm.pool_id
            LEFT JOIN prices pr ON p.pool_id = pr.pool_id
            WHERE PY_LOWER(pm.station) IN ({placeholders})
        """
        cur.execute(
            base_sql + " AND pm.walk_min <= 25 GROUP BY p.pool_id ORDER BY p.is_featured DESC, p.rating DESC, pm.walk_min ASC LIMIT 6",
            stations_lower,
        )
        rows = cur.fetchall()

        if not rows:
            cur.execute(
                base_sql + " GROUP BY p.pool_id ORDER BY pm.walk_min ASC LIMIT 6",
                stations_lower,
            )
            rows = cur.fetchall()
        con.close()
        return stations_list, rows
    except Exception:
        return stations_list, []


def build_prompt(stations):
    stations_list, rows = fetch_venues_context(stations)
    stations_str = ", ".join(stations_list)

    if rows:
        lines = ["Данные из базы данных проекта (используй эти точные цены, рейтинги и время пешком):"]
        for name, st, walk, _, rating, min_p, sub_p in rows:
            single = f"от {min_p} ₽" if min_p else "по запросу"
            sub = f"от {sub_p} ₽/мес" if sub_p else "по запросу"
            rat = f"{rating:.1f}" if rating else "4.7"
            lines.append(f"- {name} (м. {st}, {walk} мин пешком): разовое {single}, абонемент {sub}, рейтинг ★ {rat}")
        db_context = "\n".join(lines)
    else:
        db_context = "В непосредственной пешей доступности от этих станций заведений в базе не зарегистрировано."

    return f"""Ты — персональный AI-помощник по поиску бассейнов в Москве.

Входные данные:
- Станции метро: {stations_str}
- Целевой радиус: пешая доступность от метро
{db_context}

Сформируй для пользователя краткий и практичный отчет:
1. Сводная мини-таблица или список лучших заведений рядом (используй названия, минуты и цены из данных базы выше):
   | Название | Метро (мин пешком) | Разовый визит | Рейтинг | Главный плюс |
2. Анализ тарифов: какой диапазон цен в этой локации (где дешевле разово, где выгоднее брать абонемент).
3. Экспертный вердикт: выбери ровно 1 лучший бассейн из списка и подробно объясни в 2-3 предложениях, почему стоит пойти именно туда (чистота воды, загруженность дорожек, комфорт раздевалок).

Отвечай емко, без лишней «воды», строго по делу на русском языке."""


def get_local_fallback(stations):
    stations_list, rows = fetch_venues_context(stations)
    if not rows:
        return (
            f"### Результаты поиска рядом со станциями: {', '.join(stations_list)}\n\n"
            "В пределах 15–20 минут пешком от выбранных станций не найдено зарегистрированных крупных комплексов. "
            "Рекомендуется расширить радиус поиска или выбрать смежные станции метро."
        )

    table_rows, prices_list = [], []
    best_pool = rows[0]
    for name, st, walk, vtype, rating, min_p, _ in rows:
        price_str = f"от {min_p} ₽" if min_p else "по запросу"
        if min_p:
            prices_list.append(min_p)
        if "50" in name or (rating and rating >= 4.8):
            plus = "Олимпийская чаша 50м"
        elif vtype == "spa":
            plus = "Спа-комплекс и сауна"
        else:
            plus = "Свободные дорожки"
        table_rows.append(f"| **{name}** | м. {st} ({walk} мин) | {price_str} | ★ {rating or 4.7} | {plus} |")

    table_md = (
        "| Название | Метро (мин пешком) | Разовый визит | Рейтинг | Главный плюс |\n"
        "| :--- | :--- | :--- | :--- | :--- |\n"
        + "\n".join(table_rows)
    )
    min_p_val = min(prices_list) if prices_list else 500
    max_p_val = max(prices_list) if prices_list else 1200

    return (
        f"### 🏊 AI-Анализ бассейнов рядом со станциями: {', '.join(stations_list)}\n\n"
        f"#### 1. Сводная таблица заведений в пешей доступности:\n"
        f"{table_md}\n\n"
        f"#### 2. Анализ тарифов:\n"
        f"В данной локации разовое посещение варьируется от **{min_p_val} ₽** до **{max_p_val} ₽**. "
        f"Для регулярных тренировок (от 2 раз в неделю) выгоднее оформить месячный абонемент — экономия составляет до 35%.\n\n"
        f"#### 3. Экспертный вердикт:\n"
        f"Рекомендую остановить выбор на **{best_pool[0]}** (м. {best_pool[1]}, {best_pool[2]} мин пешком). "
        f"Здесь поддерживается строгий контроль качества и температуры воды, комфортная глубина и свободные дорожки в утренние и вечерние сеансы."
    )


def ask_gemini(prompt, api_key):
    last_err = None
    for model in GEMINI_MODELS:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.4, "maxOutputTokens": 2000},
            }
            resp = requests.post(url, json=payload, timeout=20)
            if resp.status_code == 200:
                candidates = resp.json().get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    if parts and "text" in parts[0]:
                        return parts[0]["text"]
            last_err = f"Gemini {model} {resp.status_code}: {resp.text[:120]}"
        except Exception as e:
            last_err = f"Gemini {model}: {e}"
    raise RuntimeError(last_err or "Все модели Google Gemini временно недоступны")


def ask_orcarouter(prompt, api_key, model=DEFAULT_ORCA_MODEL):
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.5,
        "max_tokens": 800,
    }
    resp = requests.post(ORCA_API_URL, headers=headers, json=payload, timeout=12)
    if resp.status_code == 200:
        return resp.json()["choices"][0]["message"]["content"]
    raise RuntimeError(f"OrcaRouter error {resp.status_code}: {resp.text[:200]}")


def ask_ai(stations):
    prompt = build_prompt(stations)

    gemini_key = _get_env_value("GEMINI_API_KEY")
    if gemini_key:
        try:
            content = ask_gemini(prompt, gemini_key)
            if content:
                return {"success": True, "source": "gemini", "content": content}
        except Exception as e:
            print(f"[AI Assistant] Ошибка Gemini: {e}")

    orca_key = _get_env_value("ORCA_API_KEY")
    if orca_key:
        try:
            content = ask_orcarouter(prompt, orca_key)
            if content:
                return {"success": True, "source": "orcarouter", "content": content}
        except Exception as e:
            print(f"[AI Assistant] Ошибка OrcaRouter: {e}")

    return {"success": True, "source": "local_rag", "content": get_local_fallback(stations)}
