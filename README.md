# JSON «Бюджет для граждан» (Самара)

Каждый день CI снимает открытые данные с [budget.minfin-samara.ru](https://budget.minfin-samara.ru) и кладёт `budget-samara.json`. Компьютер не нужен.

Gigacowork / любой GET (постоянные URL, ветка `main`):

- GitVerse: https://gitverse.ru/DedovMosol/budget-samara/content/raw/master/budget-samara.json  
  (если 404 — в репозитории кнопка «Исходник / raw» у файла; копируйте URL с `master` или `main`, не с хешем коммита)
- GitHub: https://raw.githubusercontent.com/DedovMosol/budget-samara/main/budget-samara.json

Страницы сайта без JS пустые. Цифры берутся GET-ом Krista BI: `/redirect/localhost/Data?...`

## Расписание

- GitVerse: `.gitverse/workflows/daily.yml` — каждый день 07:00 Самара, ручной запуск во вкладке CI/CD.
- GitHub: `.github/workflows/weekly.yml` — то же.

Персональный токен гигачату не нужен. Репозиторий должен быть публичным.

## Локально

```bat
python fetch_budget.py
```

Пишет `out/budget-samara.json`. `config.env` в git не класть.
