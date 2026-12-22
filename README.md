# JSON «Бюджет для граждан» (Самара)

Каждый день GitHub Actions снимает открытые данные с [budget.minfin-samara.ru](https://budget.minfin-samara.ru) и кладёт `budget-samara.json` в этот репозиторий.

Gigacowork / любой GET:

https://raw.githubusercontent.com/DedovMosol/budget-samara/main/budget-samara.json

Страницы сайта без JS пустые. Цифры берутся GET-ом Krista BI: `/redirect/localhost/Data?...`

## Расписание

`.github/workflows/weekly.yml` — каждый день 07:00 Самара и ручной **Actions → weekly-budget-json → Run workflow**.

Персональный токен не нужен: пушит встроенный `GITHUB_TOKEN` (Settings → Actions → General → Workflow permissions → Read and write).

## Локально

```bat
python fetch_budget.py
```

Пишет `out/budget-samara.json`. `config.env` в git не класть.
