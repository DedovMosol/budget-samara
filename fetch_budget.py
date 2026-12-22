#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Еженедельный съём открытых данных budget.minfin-samara.ru (Krista BI / WebReports).

Почему не HTML/SVG: страница WordPress пустая без JS. Данные отдаёт CMS-прокси
GET https://budget.minfin-samara.ru/redirect/localhost/Data?...
UUID и version отчёта лежат в HTML (WebReports.ReportContainer.load).

Запуск: python fetch_budget.py
Опционально config.env рядом со скриптом (см. config.example.env).
"""
from __future__ import annotations

import base64
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://budget.minfin-samara.ru"
DATA = BASE + "/redirect/localhost/Data"
META = BASE + "/redirect/localhost/Data/Meta/ReportModel.json"
UA = "SamaraBudgetWeeklySync/1.0 (internal; contact minfin analyst)"

PAGES = {
    "gosudarstvennyj_dolg": {
        "url": BASE + "/razdely/gosudarstvenniy-dolg-i-dolgovaya-politika/gosudarstvennyj-dolg/",
        "title": "Государственный долг Самарской области",
        "slug": "gosudarstvennyj-dolg",
    },
    "sravnenie_subjektov": {
        "url": (
            BASE
            + "/razdely/sravnenie-s-drugimi-subjektami/"
            + "otdelnie-pokazateli-ispolneniya-budzhetov-subjektov-rf/"
        ),
        "title": "Отдельные показатели исполнения бюджетов субъектов РФ",
        "slug": "sravnenie-subjektov",
    },
}

# Самарская область в разных справочниках FK
SAMARA_OKTMO = {"36000000", "46000000"}
SAMARA_NAME_HINT = "самар"

INDICATOR_NAMES = {
    0: "Итого (весь госдолг)",
    1: "Бюджетные кредиты",
    2: "Государственные гарантии",
    3: "Ценные бумаги",
    4: "Банковские кредиты",
}

CHART2024_COLS = [
    "period_label",
    "budget_credits_mln",
    "gos_warranty_mln",
    "securities_mln",
    "bank_credits_mln",
    "population_hint",
    "total_mln",
]
GRID2024_COLS = [
    "year",
    "month",
    "value_mln",
    "change_month_mln",
    "index_month",
    "change_year_mln",
    "index_year",
    "per_capita",
]

MONTHS_RU = {
    "январь": 1, "февраль": 2, "март": 3, "апрель": 4, "май": 5, "июнь": 6,
    "июль": 7, "август": 8, "сентябрь": 9, "октябрь": 10, "ноябрь": 11, "декабрь": 12,
}


def load_env() -> None:
    here = Path(__file__).resolve().parent
    env_path = here / "config.env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def http_get(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    ctx = ssl.create_default_context()
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, ssl.SSLError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET failed {url}: {last}") from last


def http_json(url: str) -> dict:
    raw = http_get(url)
    return json.loads(raw.decode("utf-8"))


def discover_report(page_url: str) -> dict:
    html = http_get(page_url).decode("utf-8", "replace")
    m = re.search(
        r"WebReports\.ReportContainer\.load\(\s*\{\s*"
        r'uuid:\s*"([0-9a-f-]+)"\s*,\s*version:\s*"([^"]+)"',
        html,
        re.I,
    )
    if not m:
        raise RuntimeError(f"Не найден uuid отчёта на {page_url}")
    return {"uuid": m.group(1), "version": m.group(2)}


def data_url(uuid: str, version: str, ds_code: str, params: dict | None = None) -> str:
    q = {
        "uuid": uuid,
        "dataVersion": version,
        "dsCode": ds_code,
    }
    if params:
        q.update(params)
    return DATA + "?" + urllib.parse.urlencode(q)


def fetch_ds(uuid: str, version: str, ds_code: str, params: dict | None = None) -> list:
    url = data_url(uuid, version, ds_code, params)
    payload = http_json(url)
    if "data" not in payload:
        raise RuntimeError(f"Нет data в {ds_code}: keys={list(payload)[:8]}")
    return payload["data"]


def iso_month(dt: datetime) -> str:
    return f"{dt.year:04d}-{dt.month:02d}-01T00:00:00.000Z"


def month_key_from_label(year, month_name: str) -> str:
    m = MONTHS_RU.get(str(month_name).strip().lower(), 0)
    return f"{year}-{m:02d}" if m else f"{year}-{month_name}"


def rows_to_dicts(rows: list, cols: list) -> list[dict]:
    out = []
    for r in rows:
        item = {}
        for i, c in enumerate(cols):
            item[c] = r[i] if i < len(r) else None
        out.append(item)
    return out


def last_n_months(rows: list[dict], n: int = 12) -> list[dict]:
    def key(item):
        if "period_label" in item and item["period_label"]:
            parts = str(item["period_label"]).split()
            if len(parts) >= 2:
                return month_key_from_label(parts[0], parts[1])
        if "year" in item and "month" in item:
            return month_key_from_label(item["year"], item["month"])
        return ""

    ordered = sorted(rows, key=key)
    return ordered[-n:]


def collect_debt(ident: dict) -> dict:
    uuid, ver = ident["uuid"], ident["version"]
    periods = fetch_ds(uuid, ver, "ds_SMR_FO_0045_Month_MDX_Periods")
    latest = periods[-1][0] if periods else iso_month(datetime.now(timezone.utc))

    chart = rows_to_dicts(
        fetch_ds(uuid, ver, "chart2024Data", {"paramPeriod": latest}),
        CHART2024_COLS,
    )
    chart12 = last_n_months(chart, 12)

    by_indicator = {}
    for code, name in INDICATOR_NAMES.items():
        grid = rows_to_dicts(
            fetch_ds(
                uuid,
                ver,
                "grid2024Data",
                {"paramPeriod": latest, "paramGosDolgIndicator": str(code)},
            ),
            GRID2024_COLS,
        )
        by_indicator[name] = last_n_months(grid, 12)

    latest_chart = chart12[-1] if chart12 else {}
    return {
        "source_page": PAGES["gosudarstvennyj_dolg"]["url"],
        "report_uuid": uuid,
        "report_version": ver,
        "latest_period": latest,
        "units": "млн руб., если не указано иное; per_capita — руб. на человека",
        "how_to_read": (
            "structure_last_12_months — структура госдолга по месяцам "
            "(бюджетные кредиты, гарантии, ценные бумаги, банковские кредиты, итог). "
            "dynamics_by_indicator — та же история отдельно по каждому показателю: "
            "значение, изменение к прошлому месяцу/году, индексы, на душу населения. "
            "Актуальный месяц = latest_period (обычно последний закрытый месяц)."
        ),
        "structure_last_12_months": chart12,
        "latest_totals_mln": {
            "period": latest_chart.get("period_label"),
            "total": latest_chart.get("total_mln"),
            "budget_credits": latest_chart.get("budget_credits_mln"),
            "gos_warranty": latest_chart.get("gos_warranty_mln"),
            "securities": latest_chart.get("securities_mln"),
            "bank_credits": latest_chart.get("bank_credits_mln"),
        },
        "dynamics_by_indicator": by_indicator,
    }


def is_samara_row(row: list) -> bool:
    if not row:
        return False
    oktmo = str(row[1]) if len(row) > 1 else ""
    name = str(row[0]).lower() if row[0] is not None else ""
    return oktmo in SAMARA_OKTMO or SAMARA_NAME_HINT in name


def collect_compare(ident: dict) -> dict:
    uuid, ver = ident["uuid"], ident["version"]
    periods = fetch_ds(uuid, ver, "ds_Federal_FK001_Month_MDX_Periods")
    latest = periods[-1][0] if periods else iso_month(datetime.now(timezone.utc))

    # 12 календарных месяцев назад от latest
    y, m = int(latest[0:4]), int(latest[5:7])
    month_list = []
    yy, mm = y, m
    for _ in range(12):
        month_list.append(iso_month(datetime(yy, mm, 1, tzinfo=timezone.utc)))
        mm -= 1
        if mm == 0:
            mm = 12
            yy -= 1
    month_list.reverse()

    text_specs = [
        ("incomes", "SMR_FK_01_001_textIncomesData",
         ["name", "OKTMO", "plan", "fact", "percent",
          "rank_plan_fo", "rank_plan_rf", "rank_fact_fo", "rank_fact_rf", "parent"]),
        ("outcomes", "SMR_FK_01_001_textOutcomesData",
         ["name", "OKTMO", "plan", "fact", "percent",
          "rank_plan_fo", "rank_plan_rf", "rank_fact_fo", "rank_fact_rf", "parent"]),
        ("deficit", "SMR_FK_01_001_textDeficitData",
         ["name", "OKTMO", "plan", "fact", "percent",
          "rank_plan_fo", "rank_plan_rf", "rank_fact_fo", "rank_fact_rf", "parent"]),
    ]

    series = {k: [] for k, _, _ in text_specs}
    for period in month_list:
        for key, ds, cols in text_specs:
            rows = fetch_ds(
                uuid, ver, ds,
                {"FK_paramHierarchicBudget": "1", "paramPeriod": period},
            )
            sam = next((r for r in rows if is_samara_row(r)), None)
            if not sam:
                continue
            item = dict(zip(cols, sam))
            item["period"] = period
            series[key].append(item)

    grid_params = {
        "SMR_FK_01_001_gridParamTerritory": "22000000",
        "SMR_FK_01_001_paramPlanFact": "1",
        "FK_paramHierarchicBudget": "1",
        "paramPeriod": latest,
    }
    grid_cols = [
        "name", "caption", "samara_prev", "samara_curr", "samara_rank",
        "samara_grow_rate", "other_prev", "other_curr", "other_rank",
        "other_grow_rate", "count_sub", "level",
    ]
    grids = {}
    for key, ds in [
        ("incomes", "SMR_FK_01_001_incomesGridData"),
        ("outcomes", "SMR_FK_01_001_outcomesGridData"),
        ("deficit", "SMR_FK_01_001_deficitGridData"),
    ]:
        grids[key] = rows_to_dicts(fetch_ds(uuid, ver, ds, grid_params), grid_cols)

    debt_grid = rows_to_dicts(
        fetch_ds(
            uuid, ver, "SMR_FK_01_001_debtGridData",
            {
                "SMR_FK_01_001_paramStateOrMunDebt": "1",
                "SMR_FK_01_001_debtParamTerritory": "46000000",
                "paramPeriod": latest,
            },
        ),
        ["name", "samara", "empty_samara", "territory", "empty_territory",
         "count_sub", "count_territory_fo"],
    )

    return {
        "source_page": PAGES["sravnenie_subjektov"]["url"],
        "report_uuid": uuid,
        "report_version": ver,
        "latest_period": latest,
        "samara_oktmo_used": sorted(SAMARA_OKTMO),
        "how_to_read": (
            "samara_last_12_months — Самарская область: план/факт/процент исполнения "
            "и места в ПФО и РФ по доходам, расходам, дефициту за каждый из 12 месяцев. "
            "comparison_tables_latest_month — подробные таблицы текущего месяца: "
            "колонки samara_* это Самара, other_* — выбранный для сравнения субъект "
            "(по умолчанию сайта gridParamTerritory=22000000). "
            "debt_comparison_latest — госдолг Самары vs выбранной территории."
        ),
        "samara_last_12_months": series,
        "comparison_tables_latest_month": grids,
        "debt_comparison_latest": debt_grid,
    }


def build_payload() -> dict:
    debt_id = discover_report(PAGES["gosudarstvennyj_dolg"]["url"])
    cmp_id = discover_report(PAGES["sravnenie_subjektov"]["url"])
    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_site": BASE,
        "audience": "Gigacowork / Gigachat: только GET к этому JSON, JS-страницы сайта пустые.",
        "glossary": {
            "mln": "миллионы рублей",
            "plan": "плановое назначение",
            "fact": "кассовое исполнение",
            "percent": "факт / план * 100",
            "rank_fo": "место среди субъектов ПФО (1 = лучший/больший в зависимости от показателя)",
            "rank_rf": "место среди субъектов РФ",
            "index_month": "отношение к предыдущему месяцу (1.0 = без изменений)",
        },
        "gosudarstvennyj_dolg": collect_debt(debt_id),
        "sravnenie_subjektov": collect_compare(cmp_id),
    }


def save_local(payload: dict) -> Path:
    here = Path(__file__).resolve().parent
    rel = os.environ.get("OUTPUT_PATH", "out/budget-samara.json")
    path = Path(rel)
    if not path.is_absolute():
        path = here / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _http_json(method: str, url: str, body: bytes | None, headers: dict) -> tuple[int, dict | str]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=60, context=ctx) as resp:
            raw = resp.read()
            code = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read()
        code = e.code
    text = raw.decode("utf-8", "replace")
    try:
        return code, json.loads(text) if text else {}
    except json.JSONDecodeError:
        return code, text


def upload_github(payload: dict) -> str | None:
    owner = os.environ.get("GITHUB_OWNER", "").strip()
    repo = os.environ.get("GITHUB_REPO", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    file_path = os.environ.get("GITHUB_PATH", "budget-samara.json").strip()
    branch = os.environ.get("GITHUB_BRANCH", "main").strip()
    if not (owner and repo and token):
        return None
    api = f"https://api.github.com/repos/{owner}/{repo}/contents/{file_path}"
    headers = {
        "User-Agent": UA,
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    sha = None
    code, existing = _http_json("GET", api + "?" + urllib.parse.urlencode({"ref": branch}), None, headers)
    if code == 200 and isinstance(existing, dict):
        sha = existing.get("sha")
    content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    body = {
        "message": "update budget-samara.json " + datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "content": base64.b64encode(content).decode("ascii"),
        "branch": branch,
    }
    if sha:
        body["sha"] = sha
    code, result = _http_json("PUT", api, json.dumps(body).encode("utf-8"), {
        **headers,
        "Content-Type": "application/json",
    })
    if code not in (200, 201):
        raise RuntimeError(f"GitHub upload HTTP {code}: {result}")
    raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{file_path}"
    return raw


def upload_cloudflare(payload: dict) -> str | None:
    url = os.environ.get("CLOUDFLARE_UPLOAD_URL", "").strip()
    if not url:
        return None
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "User-Agent": UA,
        "Content-Type": "application/json; charset=utf-8",
    }
    auth = os.environ.get("CLOUDFLARE_AUTH_HEADER", "").strip()
    if auth:
        headers["Authorization"] = auth
    req = urllib.request.Request(url, data=body, method="PUT", headers=headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=60, context=ctx) as resp:
        code = resp.status
    if code >= 400:
        raise RuntimeError(f"Upload HTTP {code}")
    return url


def main() -> int:
    load_env()
    print("Снимаю отчёты…", flush=True)
    payload = build_payload()
    path = save_local(payload)
    print(f"Локально: {path} ({path.stat().st_size} байт)", flush=True)
    dest = upload_github(payload) or upload_cloudflare(payload)
    if dest:
        print(f"Публичный GET для Gigacowork:\n{dest}", flush=True)
    else:
        print("Заливка не настроена — только локальный файл. См. config.example.env", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
