# djinni_salaries_crawler.py
# -*- coding: utf-8 -*-
"""
Собирает зарплатные вилки с https://djinni.co/salaries/:
- Автоматически подтягивает все категории из выпадающего списка "Категорія"
- Перебирает стажи: "", 0, 1, 2, 3, 5 (соответствуют: любой, <1, 1-2, 2-3, 3-5, 5+)
- Регион всегда UKR (по твоему требованию)
- Многопоточность через ThreadPoolExecutor
- Сохраняет CSV и снапшоты HTML в _debug/

Колонки:
category, exp, region, candidates_min, candidates_max, jobs_min, jobs_max, hires_median, candidates_online, jobs_online, url, error
"""

import argparse
import csv
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional, Tuple

import requests
from bs4 import BeautifulSoup, Tag

BASE = "https://djinni.co/salaries/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept-Language": "uk,en;q=0.9,ru;q=0.8",
}

# соответствие «человеческих» диапазонов в интерфейсе → параметр exp
EXP_PARAMS = ["", "0", "1", "2", "3", "5"]  # любой, <1, 1–2, 2–3, 3–5, 5+

DEBUG_DIR = Path("_debug")
DEBUG_DIR.mkdir(exist_ok=True)


@dataclass
class Row:
    category: str
    exp: str
    region: str
    candidates_min: Optional[int]
    candidates_max: Optional[int]
    jobs_min: Optional[int]
    jobs_max: Optional[int]
    hires_median: Optional[int]
    candidates_online: Optional[int]
    jobs_online: Optional[int]
    url: str
    error: str = ""


def save_debug_html(name: str, html: str) -> Path:
    p = DEBUG_DIR / f"{name}.html"
    p.write_text(html, encoding="utf-8")
    return p


def req_get(url: str, retries: int = 3, backoff: float = 1.2) -> requests.Response:
    last_err = None
    for i in range(retries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=25)
            if r.status_code == 200:
                return r
            last_err = RuntimeError(f"HTTP {r.status_code}")
        except Exception as e:
            last_err = e
        time.sleep(backoff * (i + 1))
    raise last_err  # пробрасываем последнюю ошибку


def parse_ints_from_text(text: str) -> List[int]:
    # вытаскиваем все целые «1200», «3 250» и т.п.
    nums = [int(x.replace(" ", "")) for x in re.findall(r"\d[\d\s]*", text)]
    return nums


def parse_two_ints_from_spans(container: Tag) -> Optional[Tuple[int, int]]:
    spans = container.select('span[data-format="int"]')
    if len(spans) >= 2:
        try:
            a = int(spans[0].get_text(strip=True).replace(" ", ""))
            b = int(spans[1].get_text(strip=True).replace(" ", ""))
            return a, b
        except Exception:
            pass
    # fallback — из текста
    nums = parse_ints_from_text(container.get_text(" ", strip=True))
    if len(nums) >= 2:
        return nums[0], nums[1]
    return None


def get_candidates_range(soup: BeautifulSoup) -> Optional[Tuple[int, int]]:
    """
    Берём большую жирную вилку из секции 'Зарплатні очікування кандидатів онлайн'
    или, если не нашли, из карточки #candidates_card -> 'Середні очікування'.
    """
    # основной блок
    sect = soup.select_one("#candidates_salaries")
    if sect:
        big = sect.select_one(".fs-1.fw-bold")
        if big:
            pair = parse_two_ints_from_spans(big)
            if pair:
                return pair

    # запасной — карточка сверху
    card = soup.select_one("#candidates_card")
    if card:
        # строка с лейблом "Середні очікування"
        for row in card.select(".row"):
            if "Середні очікування" in row.get_text(" ", strip=True) or \
               "Средние ожидания" in row.get_text(" ", strip=True) or \
               "Average expectations" in row.get_text(" ", strip=True):
                pair = parse_two_ints_from_spans(row)
                if pair:
                    return pair
    return None


def get_candidates_online(soup: BeautifulSoup) -> Optional[int]:
    card = soup.select_one("#candidates_card .fs-1")
    if card:
        nums = parse_ints_from_text(card.get_text(" ", strip=True))
        if nums:
            return nums[0]
    return None


def get_jobs_range(soup: BeautifulSoup) -> Optional[Tuple[int, int]]:
    """
    Вилка из карточки 'Вакансії онлайн' — строка с лейблом 'Середня вилка'.
    Это то, что у тебя не тянулось.
    """
    card = soup.select_one("#jobs_card")
    if not card:
        return None

    # Ищем конкретную строку с подписью "Середня вилка" (укр/рус/англ)
    for row in card.select(".row"):
        label_text = row.get_text(" ", strip=True)
        if ("Середня вилка" in label_text) or ("Средняя вилка" in label_text) or ("Average range" in label_text):
            pair = parse_two_ints_from_spans(row)
            if pair:
                return pair

    # fallback: просто взять первые две цифры внутри карточки (может сломаться при рефакторинге верстки)
    nums = parse_ints_from_text(card.get_text(" ", strip=True))
    if len(nums) >= 3:
        # внутри карточки есть число вакансий + две цифры вилки → берём последние две
        return nums[-2], nums[-1]
    return None


def get_jobs_online(soup: BeautifulSoup) -> Optional[int]:
    card = soup.select_one("#jobs_card .fs-1")
    if card:
        nums = parse_ints_from_text(card.get_text(" ", strip=True))
        if nums:
            return nums[0]
    return None


def get_hires_median(soup: BeautifulSoup) -> Optional[int]:
    """
    В секции 'Динаміка зарплат у вакансіях та наймах' справа показывается
    'Медіанна зарплата найнятих кандидатів' и текст '0 наймів' если пусто.
    Возвращаем число или None.
    """
    sect = soup.select_one("#jobs_salaries")
    if not sect:
        return None

    # правый блок (второй .col-auto) содержит медиану наймов
    cols = sect.select(".row.mb-3 .col-auto")
    if len(cols) >= 2:
        right = cols[1]
        text = right.get_text(" ", strip=True)
        # если есть «0 наймів» — данных нет
        if re.search(r"\b0\s+найм", text, flags=re.I):
            return None
        # иначе пытаемся вытащить число
        nums = parse_ints_from_text(text)
        if nums:
            return nums[0]
    return None


def build_url(category: str, exp: str, region: str = "UKR") -> str:
    params = []
    if category:
        params.append(f"category={category}")
    if exp != "":
        params.append(f"exp={exp}")
    params.append(f"region={region}")
    q = "&".join(params)
    return f"{BASE}?{q}" if q else BASE


def scrape_page(category: str, exp: str, region: str, debug: bool = False) -> Row:
    url = build_url(category, exp, region)
    try:
        resp = req_get(url)
        html = resp.text
        if debug:
            save_debug_html(f"snap_{category}_{exp or 'any'}_{region}", html)
        soup = BeautifulSoup(html, "html.parser")

        cand_range = get_candidates_range(soup)
        jobs_range = get_jobs_range(soup)
        hires_median = get_hires_median(soup)
        cand_online = get_candidates_online(soup)
        jobs_online = get_jobs_online(soup)

        return Row(
            category=category,
            exp=exp or "",
            region=region,
            candidates_min=cand_range[0] if cand_range else None,
            candidates_max=cand_range[1] if cand_range else None,
            jobs_min=jobs_range[0] if jobs_range else None,
            jobs_max=jobs_range[1] if jobs_range else None,
            hires_median=hires_median,
            candidates_online=cand_online,
            jobs_online=jobs_online,
            url=url,
            error="",
        )
    except Exception as e:
        return Row(
            category=category,
            exp=exp or "",
            region=region,
            candidates_min=None,
            candidates_max=None,
            jobs_min=None,
            jobs_max=None,
            hires_median=None,
            candidates_online=None,
            jobs_online=None,
            url=url,
            error=str(e),
        )


def fetch_all_categories(region: str = "UKR") -> List[str]:
    """
    Тянем список категорий из селектора на странице: <select id="filter_category">.
    """
    url = build_url("", "", region)
    r = req_get(url)
    soup = BeautifulSoup(r.text, "html.parser")
    opts = soup.select('#filter_category option[value]')
    cats = []
    for o in opts:
        val = (o.get("value") or "").strip()
        if val:
            cats.append(val)
    # подстрахуемся от дублей
    return sorted(set(cats))


def run(out_csv: Path, workers: int, only_categories: Optional[List[str]], debug: bool):
    region = "UKR"  # фиксируем как просили
    categories = only_categories if only_categories else fetch_all_categories(region)

    # Чтобы не гонять экзотические сервисные категории, можно отфильтровать,
    # но по умолчанию собираем всё как просили.
    tasks = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for cat in categories:
            for exp in EXP_PARAMS:
                tasks.append(ex.submit(scrape_page, cat, exp, region, debug))

        rows: List[Row] = []
        for fut in as_completed(tasks):
            row = fut.result()
            rows.append(row)
            # короткий лог
            cat = row.category
            e = row.exp or "any"
            if row.error:
                print(f"[ERR] {cat} exp={e}: {row.error}")
            else:
                print(
                    f"[OK ] {cat} exp={e} cand=({row.candidates_min}-{row.candidates_max}) "
                    f"jobs=({row.jobs_min}-{row.jobs_max}) hires={row.hires_median}"
                )

    # запись CSV
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=list(asdict(Row("", "", "", None, None, None, None, None, None, None, "", "")).keys()),
        )
        w.writeheader()
        for r in rows:
            w.writerow(asdict(r))

    print(f"CSV → {out_csv}")


def main():
    ap = argparse.ArgumentParser(description="Djinni salaries crawler (UKR only)")
    ap.add_argument("--out", default="salaries_ukr.csv", help="путь к CSV (по умолчанию salaries_ukr.csv)")
    ap.add_argument("--workers", type=int, default=8, help="число потоков (по умолчанию 8)")
    ap.add_argument("--only-categories", default="", help="через запятую: dev_ops,python,... (по умолчанию все)")
    ap.add_argument("--debug", action="store_true", help="сохранить HTML снапшоты в _debug/")
    args = ap.parse_args()

    only = [x.strip() for x in args.only_categories.split(",") if x.strip()] if args.only_categories else None

    print(f"[OK] region='UKR' workers={args.workers} out='{args.out}'")
    if only:
        print(f"     only_categories={only}")

    run(Path(args.out), args.workers, only, args.debug)


if __name__ == "__main__":
    main()
