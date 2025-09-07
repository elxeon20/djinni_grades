#!/usr/bin/env python
# -*- coding: utf-8 -*-

import argparse
import io
import re
import sys
import statistics
import requests
import pandas as pd
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

# ---------- Константы ----------
RAW_FMT = "https://raw.githubusercontent.com/devua/csv/master/{path}"
GIT_CONTENTS = "https://api.github.com/repos/devua/csv/contents/salaries"
GIT_TREE = "https://api.github.com/repos/devua/csv/git/trees/master?recursive=1"
HTML_LIST = "https://github.com/devua/csv/tree/master/salaries"

TITLE_MAP = {
    1: "Junior",
    2: "Junior Strong",
    3: "Middle",
    4: "Senior",
    5: "Lead",
}

COL_CANDIDATES = {
    "salary": [r"salary", r"usd", r"зарп", r"зп"],
    "level":  [r"level", r"grade", r"title", r"qualification", r"рівень", r"уровень"],
    "tech":   [r"tech", r"technology", r"технолог", r"language", r"язык", r"мов"],
    "spec":   [r"special", r"спеціал", r"специал"],
    "position":[r"position", r"посада", r"позиция", r"role", r"роль"],
}

# ---------- Утилиты ----------
def dprint(enabled, *args):
    if enabled:
        print(*args, file=sys.stderr)

def parse_period(yyyy_mm: str) -> datetime:
    return datetime.strptime(yyyy_mm, "%Y-%m")

def extract_period_from_name(name: str):
    """
    Поддерживаем несколько вариантов:
      salaries-2025-07.csv
      salaries_2025_07.csv
      2025-07-salaries.csv
      salaries-2025-07-ua.csv
      любые имена где встречается 20YY-MM или 20YY_MM
    Возвращает (datetime, 'YYYY-MM') либо (None, None)
    """
    # все вхождения 20YY-MM / 20YY_MM
    ms = re.findall(r"(20\d{2})[-_](0[1-9]|1[0-2])", name)
    if not ms:
        return None, None
    # берём первое совпадение
    y, m = ms[0]
    ym = f"{y}-{m}"
    try:
        return parse_period(ym), ym
    except Exception:
        return None, None

def pick_column(df: pd.DataFrame, patterns, debug=False, name_hint=""):
    lower = {c: c.lower() for c in df.columns}
    for pat in patterns:
        rx = re.compile(pat, re.I)
        for col, lc in lower.items():
            if rx.search(lc):
                dprint(debug, f"[DEBUG] {name_hint} → колонка '{col}' (паттерн '{pat}')")
                return col
    return None

def coerce_salary_series(series: pd.Series) -> pd.Series:
    def parse_one(x):
        if pd.isna(x): return None
        s = str(x).replace(",", ".")
        s = re.sub(r"[^0-9.]+", "", s)
        if s in ("", "."): return None
        try:
            v = float(s)
            if v < 50 or v > 50000:  # отсечём мусор
                return None
            return v
        except Exception:
            return None
    return series.map(parse_one)

def normalize_level(level_val):
    if pd.isna(level_val): return None
    s = str(level_val).strip().lower()
    for k, v in TITLE_MAP.items():
        if v.lower() == s:
            return v
    if "jun" in s and "strong" in s: return "Junior Strong"
    if "jun" in s: return "Junior"
    if "mid" in s: return "Middle"
    if "sen" in s: return "Senior"
    if "lead" in s or "tl" in s: return "Lead"
    return level_val or None

def try_read_csv_bytes(data: bytes):
    try:
        return pd.read_csv(io.BytesIO(data))
    except Exception:
        return pd.read_csv(io.BytesIO(data), sep=";")

# ---------- Листинг CSV в репозитории ----------
def list_via_git_tree(debug=False):
    """
    Самый надёжный способ: полный список файлов по дереву.
    Возвращает список кортежей: (path, raw_url)
    """
    out = []
    try:
        r = requests.get(GIT_TREE, timeout=30, headers={"Accept": "application/vnd.github+json"})
        if r.status_code == 200:
            j = r.json()
            for node in j.get("tree", []):
                if node.get("type") == "blob":
                    path = node.get("path", "")
                    if path.startswith("salaries/") and path.lower().endswith(".csv"):
                        raw_url = RAW_FMT.format(path=path)
                        out.append((path, raw_url))
            if out:
                return out
        dprint(debug, f"[WARN] GIT TREE HTTP {r.status_code}")
    except Exception as e:
        dprint(debug, f"[WARN] Git Tree fail: {e}")
    return out

def list_via_contents_api(debug=False):
    out = []
    try:
        api = requests.get(GIT_CONTENTS, timeout=30, headers={"Accept": "application/vnd.github+json"})
        if api.status_code == 200:
            for it in api.json():
                if isinstance(it, dict) and it.get("type") == "file" and it.get("name", "").endswith(".csv"):
                    name = it["name"]
                    # build a path like salaries/<name>
                    path = f"salaries/{name}"
                    raw_url = it.get("download_url") or RAW_FMT.format(path=path)
                    out.append((path, raw_url))
            if out:
                return out
        dprint(debug, f"[WARN] CONTENTS HTTP {api.status_code}")
    except Exception as e:
        dprint(debug, f"[WARN] Contents API fail: {e}")
    return out

def list_via_html(debug=False):
    out = []
    try:
        html = requests.get(HTML_LIST, timeout=30)
        if html.status_code == 200:
            # ищем имена CSV из ссылок вида .../blob/master/salaries/<file.csv>
            hrefs = re.findall(r'href="([^"]+?\.csv)"', html.text, flags=re.I)
            for h in hrefs:
                m = re.search(r"/devua/csv/blob/master/(salaries/[^\"?]+\.csv)", h)
                if m:
                    path = m.group(1)
                    raw = RAW_FMT.format(path=path)
                    out.append((path, raw))
        else:
            dprint(debug, f"[WARN] HTML list HTTP {html.status_code}")
    except Exception as e:
        dprint(debug, f"[WARN] HTML листинг ошибка: {e}")
    return out

def list_repo_csv(debug=False):
    """
    Пытаемся в таком порядке:
      1) Git Tree API (recursive)
      2) Contents API
      3) HTML листинг
    """
    for fn in (list_via_git_tree, list_via_contents_api, list_via_html):
        items = fn(debug=debug)
        if items:
            return items
    return []

# ---------- Загрузка CSV за период (с автоподбором) ----------
def fetch_period_csv(period: str, debug=False) -> pd.DataFrame:
    want_dt = parse_period(period)

    files = list_repo_csv(debug=debug)
    if not files:
        raise RuntimeError("Не удалось получить список CSV из репозитория devua/csv.")

    # Собираем (dt, 'YYYY-MM', path, raw_url) для файлов, где удаётся вытащить период
    buckets = []
    for path, url in files:
        dt, ym = extract_period_from_name(path)
        if dt:
            buckets.append((dt, ym, path, url))

    if not buckets:
        # если ни у одного имя не распарсилось — это уже крайний случай
        # Попробуем всё равно взять последний CSV по алфавиту как «самый свежий»
        files_sorted = sorted(files, key=lambda x: x[0])  # по пути
        last_path, last_url = files_sorted[-1]
        dprint(debug, f"[WARN] Не распознал периоды в именах. Беру последний по алфавиту: {last_path}")
        r = requests.get(last_url, timeout=30)
        r.raise_for_status()
        return try_read_csv_bytes(r.content)

    # Точный матч по 'YYYY-MM'
    exact = [b for b in buckets if b[1] == period]
    if exact:
        name, url = exact[0][2], exact[0][3]
        dprint(debug, f"[FETCH] exact: {url}")
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        return try_read_csv_bytes(r.content)

    # Ближайший период ≤ запрошенного, иначе самый свежий
    candidates = sorted([b for b in buckets if b[0] <= want_dt], key=lambda x: x[0], reverse=True)
    if not candidates:
        candidates = sorted(buckets, key=lambda x: x[0], reverse=True)

    best = candidates[0]
    dprint(debug, f"[INFO] точного файла за {period} нет. Беру ближайший доступный: {best[1]} → {best[2]}")
    r = requests.get(best[3], timeout=30)
    r.raise_for_status()
    return try_read_csv_bytes(r.content)

# ---------- Бизнес-логика фильтрации/агрегации ----------
def compute_stats(values):
    arr = [v for v in values if v is not None]
    n = len(arr)
    if n == 0:
        return 0, None, None, None, None
    s = pd.Series(arr)
    q1 = float(s.quantile(0.25))
    med = float(s.quantile(0.50))
    q3 = float(s.quantile(0.75))
    over_med = float(statistics.median(arr))
    return n, q1, med, q3, over_med

def filter_df(df, tech=None, title_codes=None, debug=False):
    work = df.copy()

    col_salary = pick_column(work, COL_CANDIDATES["salary"], debug, "Зарплата")
    if not col_salary:
        raise RuntimeError("Не нашёл колонку зарплаты (salary/usd/зп) в CSV.")
    work["__salary_usd"] = coerce_salary_series(work[col_salary])

    col_level = pick_column(work, COL_CANDIDATES["level"], debug, "Уровень")
    work["__level"] = work[col_level].map(normalize_level) if col_level else None

    col_tech = pick_column(work, COL_CANDIDATES["tech"], debug, "Технология")
    if not col_tech:
        col_spec = pick_column(work, COL_CANDIDATES["spec"], debug, "Спеціалізація/Специализация")
        col_tech = col_spec if col_spec else None
    work["__tech"] = work[col_tech] if col_tech else None

    if tech:
        tech_set = set([t.strip().lower() for t in ([tech] if isinstance(tech, str) else tech)])
        def tech_pred(x):
            if pd.isna(x):
                return False
            s = str(x).lower()
            return any(t in s for t in tech_set)  # подстрока ок: go/golang/python и т.д.
        before = len(work)
        work = work[work["__tech"].map(tech_pred)]
        dprint(debug, f"[DEBUG] Технология: осталось {len(work)} из {before}")

    if title_codes:
        levels_want = {TITLE_MAP.get(int(c)) for c in title_codes if TITLE_MAP.get(int(c))}
        if levels_want:
            before = len(work)
            work = work[work["__level"].isin(levels_want)]
            dprint(debug, f"[DEBUG] Уровни {sorted(levels_want)}: {len(work)} из {before}")

    work = work[work["__salary_usd"].notna()]
    return work

# ---------- main ----------
def main():
    ap = argparse.ArgumentParser(description="DOU salaries — квартильная статистика по CSV опроса (с автоподбором ближайшего периода).")
    ap.add_argument("--period", required=True, help="Период YYYY-MM (как в DOU), напр. 2025-06")
    ap.add_argument("--tech", default=None, help="Технологии через запятую (пример: Golang,Python). Если не задано — без фильтра")
    ap.add_argument("--title", default=None, help="Коды уровней (как на DOU): 1..5 (пример: 3 или 2,3,4)")
    ap.add_argument("--out", required=True, help="Файл CSV результата")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    tech_list = None
    if args.tech:
        tech_list = [t.strip() for t in args.tech.split(",") if t.strip()]

    title_codes = None
    if args.title:
        try:
            title_codes = [int(x) for x in re.split(r"[,\s]+", args.title) if x.strip()]
        except ValueError:
            print("[ERROR] --title должен содержать числа 1..5 (например: 3 или 2,3,4)", file=sys.stderr)
            sys.exit(2)

    df_raw = fetch_period_csv(args.period, debug=args.debug)
    dprint(args.debug, f"[OK] CSV считан: {len(df_raw)} строк, {len(df_raw.columns)} колонок")

    results = []

    def run_one(tech_name):
        flt = filter_df(df_raw, tech=tech_name, title_codes=title_codes, debug=args.debug)
        n, q1, med, q3, over_med = compute_stats(flt["__salary_usd"].tolist())
        return {
            "period_requested": args.period,
            "period_source_note": "closest-available-from-repo",
            "technology": tech_name,
            "titles": ",".join(str(c) for c in (title_codes or [])) or "",
            "levels": ",".join(sorted({normalize_level(TITLE_MAP.get(c, "")) for c in (title_codes or []) if TITLE_MAP.get(c)})) or "",
            "n": n,
            "q1": round(q1, 2) if q1 is not None else None,
            "median": round(med, 2) if med is not None else None,
            "q3": round(q3, 2) if q3 is not None else None,
            "overall_median": round(over_med, 2) if over_med is not None else None,
        }

    if tech_list and len(tech_list) > 1:
        with ThreadPoolExecutor(max_workers=min(8, len(tech_list))) as ex:
            futs = {ex.submit(run_one, t): t for t in tech_list}
            for f in as_completed(futs):
                results.append(f.result())
    else:
        tech_name = (tech_list[0] if tech_list else "")
        results.append(run_one(tech_name))

    out_df = pd.DataFrame(results, columns=[
        "period_requested", "period_source_note", "technology", "titles", "levels",
        "n", "q1", "median", "q3", "overall_median"
    ])
    out_df.to_csv(args.out, index=False, encoding="utf-8-sig")

    for row in results:
        tech_lbl = row["technology"] or "ALL"
        lvl_lbl = row["levels"] or (",".join(str(c) for c in (title_codes or [])) or "ALL")
        if row["n"] == 0:
            print(f"[{args.period}] {tech_lbl} | {lvl_lbl}: данных нет")
        else:
            print(f"[{args.period}] {tech_lbl} | {lvl_lbl} | n={row['n']}: "
                  f"Q1={row['q1']}  Median={row['median']}  Q3={row['q3']}  (overall_median={row['overall_median']})")
    print(f"CSV → {args.out}")

if __name__ == "__main__":
    main()
