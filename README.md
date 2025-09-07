🕵️‍♂️ Djinni Salaries Crawler

Скрипт для автоматичного збору даних про зарплатні вилки з djinni.co/salaries
.

📌 Що робить

Автоматично підтягує всі категорії з випадаючого списку «Категорія»

Перебирає рівні досвіду:

"" – будь-який

0 – <1 року

1 – 1–2 роки

2 – 2–3 роки

3 – 3–5 років

5 – 5+ років

Регіон завжди UKR

Використовує багатопоточність через ThreadPoolExecutor

Зберігає результат у CSV + HTML-снапшоти у _debug/ (опціонально)

📊 Колонки у CSV

category – категорія вакансії

exp – досвід

region – регіон (UKR)

candidates_min / candidates_max – вилка зарплат очікувань кандидатів

jobs_min / jobs_max – вилка зарплат у вакансіях

hires_median – медіанна зарплата найнятих кандидатів

candidates_online – кількість кандидатів онлайн

jobs_online – кількість вакансій онлайн

url – використане посилання

error – текст помилки, якщо була

⚡ Використання
python djinni_salaries_crawler.py --out salaries_ukr.csv --workers 12 --debug

Аргументи

--out – шлях до CSV (за замовчуванням salaries_ukr.csv)

--workers – кількість потоків (за замовчуванням 8)

--only-categories – список категорій через кому (наприклад: python,dev_ops)

--debug – зберігати HTML-снапшоти у _debug/

📂 Приклад вихідного файлу
category,exp,region,candidates_min,candidates_max,jobs_min,jobs_max,hires_median,candidates_online,jobs_online,url,error
python,2,UKR,1200,2500,1500,3000,2200,340,120,https://djinni.co/salaries/?category=python&exp=2&region=UKR,
