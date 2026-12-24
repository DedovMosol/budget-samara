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
import hashlib
import hmac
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

# В справочнике FK Самара = 36000000. 46000000 — это Московская область, не Самара.
SAMARA_OKTMO = {"36000000"}
SAMARA_NAME_HINT = "самар"

COMPARE_GRID_OKTMO = "22000000"  # дефолт сайта для таблиц сравнение
COMPARE_DEBT_OKTMO = "46000000"  # дефолт сайта для блока долга (Московская область)
BUDGET_LEVEL_CODE = "1"  # консолидированный бюджет субъекта
PLANFACT_CODE = "1"  # 1=Назначено (дефолт сайта), 2=Исполнено. Не путать с кассой.

INDICATOR_NAMES = {
    0: "Итого (весь госдолг)",
    1: "Бюджетные кредиты",
    2: "Государственные гарантии",
    3: "Ценные бумаги",
    4: "Банковские кредиты",
}
CHART_VALUE_BY_INDICATOR = {
    1: "budget_credits_mln",
    2: "gos_warranty_mln",
    3: "securities_mln",
    4: "bank_credits_mln",
}

# Krista chart2024Data: year, budcredits, goswarranty, securities, orgcredits, total, total_hint
# total = итог выбранного периода (одно число на все строки, плашка «Итого»).
# total_hint = итог ЭТОЙ строки/месяца.
CHART2024_COLS = [
    "period_label",
    "budget_credits_mln",
    "gos_warranty_mln",
    "securities_mln",
    "bank_credits_mln",
    "selected_period_total_mln",
    "month_total_mln",
]
GRID2024_COLS = [
    "year",
    "month",
    "value_mln",
    "change_vs_prev_month_mln",
    "growth_vs_prev_month",
    "change_vs_year_ago_mln",
    "growth_vs_year_ago",
    "debt_rub_per_person",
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


def period_from_label(label: str) -> str:
    parts = str(label or "").split()
    if len(parts) >= 2:
        return month_key_from_label(parts[0], parts[1])
    return ""


def fill_indicator_from_chart(chart12: list[dict], field: str) -> list[dict]:
    out = []
    for row in chart12:
        label = str(row.get("period_label") or "")
        parts = label.split()
        year, month = (parts[0], parts[1]) if len(parts) >= 2 else (None, None)
        out.append({
            "year": year,
            "month": month,
            "value_mln": row.get(field),
            "change_vs_prev_month_mln": None,
            "growth_vs_prev_month": None,
            "change_vs_year_ago_mln": None,
            "growth_vs_year_ago": None,
            "debt_rub_per_person": None,
            "source": "chart2024Data (грид по показателю пустой или короче 12 месяцев)",
        })
    return out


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
        grid = last_n_months(
            rows_to_dicts(
                fetch_ds(
                    uuid, ver, "grid2024Data",
                    {"paramPeriod": latest, "paramGosDolgIndicator": str(code)},
                ),
                GRID2024_COLS,
            ),
            12,
        )
        if len(grid) < 12 and code in CHART_VALUE_BY_INDICATOR:
            filled = fill_indicator_from_chart(chart12, CHART_VALUE_BY_INDICATOR[code])
            by_ym = {(r.get("year"), r.get("month")): r for r in grid}
            merged = []
            for c in filled:
                g = by_ym.get((c["year"], c["month"]))
                merged.append(g if g else c)
            by_indicator[name] = merged
        else:
            by_indicator[name] = grid

    latest_chart = chart12[-1] if chart12 else {}
    return {
        "source_page": PAGES["gosudarstvennyj_dolg"]["url"],
        "report_uuid": uuid,
        "report_version": ver,
        "latest_period": latest,
        "units": {
            "money": "млн руб.",
            "debt_rub_per_person": "руб. на жителя",
            "growth_*": "коэффициент: 1.0 = без изменений, 1.29 = +29%",
        },
        "do_not_use_as_population": [
            "selected_period_total_mln",
            "month_total_mln",
        ],
        "how_to_read": (
            "structure_last_12_months.month_total_mln — госдолг за этот месяц. "
            "selected_period_total_mln — не население и не ряд: это итог latest_period, "
            "скопированный во все строки (плашка «Итого» на графике сайта). "
            "На душу населения только debt_rub_per_person из dynamics_by_indicator. "
            "null по гарантиям/кредитам значит в источнике нет значения, не ошибка съёма."
        ),
        "structure_last_12_months": chart12,
        "latest_totals_mln": {
            "period": latest_chart.get("period_label"),
            "total": latest_chart.get("month_total_mln"),
            "budget_credits": latest_chart.get("budget_credits_mln"),
            "gos_warranty": latest_chart.get("gos_warranty_mln"),
            "securities": latest_chart.get("securities_mln"),
            "bank_credits": latest_chart.get("bank_credits_mln"),
        },
        "dynamics_by_indicator": by_indicator,
    }


def territory_index(rows: list) -> dict[str, dict]:
    idx = {}
    for r in rows:
        oktmo = str(r[0])
        idx[oktmo] = {
            "oktmo": oktmo,
            "parent_oktmo": r[1],
            "name": r[2],
            "level": r[3],
        }
    return idx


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

    terr = territory_index(fetch_ds(uuid, ver, "SMR_FK_01_001_filterTerritories"))
    samara = terr.get("36000000") or {"oktmo": "36000000", "name": "Самарская область"}
    peer = terr.get(COMPARE_GRID_OKTMO) or {"oktmo": COMPARE_GRID_OKTMO, "name": None}
    debt_peer = terr.get(COMPARE_DEBT_OKTMO) or {"oktmo": COMPARE_DEBT_OKTMO, "name": None}

    grid_params = {
        "SMR_FK_01_001_gridParamTerritory": COMPARE_GRID_OKTMO,
        "SMR_FK_01_001_paramPlanFact": PLANFACT_CODE,
        "FK_paramHierarchicBudget": BUDGET_LEVEL_CODE,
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
                "SMR_FK_01_001_debtParamTerritory": COMPARE_DEBT_OKTMO,
                "paramPeriod": latest,
            },
        ),
        ["name", "samara_value", "_spacer_samara", "peer_value", "_spacer_peer",
         "count_sub", "count_territory_fo"],
    )
    for row in debt_grid:
        row.pop("_spacer_samara", None)
        row.pop("_spacer_peer", None)

    return {
        "source_page": PAGES["sravnenie_subjektov"]["url"],
        "report_uuid": uuid,
        "report_version": ver,
        "latest_period": latest,
        "budget_level": {
            "code": BUDGET_LEVEL_CODE,
            "name": "Консолидированный бюджет субъекта РФ",
        },
        "plan_or_fact": {
            "code": PLANFACT_CODE,
            "name": "Назначено",
            "note": "Таблицы comparison_tables_latest_month — годовые назначения (план). Кассовое исполнение — поля fact в samara_last_12_months. Код 2 на сайте = Исполнено.",
        },
        "samara": samara,
        "comparison_peer": peer,
        "debt_comparison_peer": debt_peer,
        "oktmo_note": (
            "Самарская область в этом отчёте = 36000000. "
            "22000000 = Нижегородская область (таблицы other_*). "
            "46000000 = Московская область (блок долга), это не Самара."
        ),
        "how_to_read": (
            "samara_last_12_months — Самара (36000000): plan/fact/percent за 12 месяцев. "
            "comparison_tables_latest_month — разрез статей на latest_period, суммы "
            "samara_curr/other_curr это НАЗНАЧЕНО (план), не факт; other_* = "
            f"{peer.get('name')} ({peer.get('oktmo')}); grow_rate в процентах (100 = как год назад). "
            "debt_comparison_latest: samara_value — Самара, peer_value — "
            f"{debt_peer.get('name')} ({debt_peer.get('oktmo')}). "
            "Если объём долга и нагрузка null, ранги 1 при count_sub=0 НЕ читать как место — "
            "куб долга в этой витрине часто пустой (лаг ФК); объём долга брать из gosudarstvennyj_dolg. "
            "Госдолг и сравнение имеют разный latest_period — это разные витрины сайта."
        ),
        "samara_last_12_months": series,
        "comparison_tables_latest_month": grids,
        "debt_comparison_note": (
            "Витрина FK часто отдаёт null по объёму долга и нагрузке. "
            "Ранг 1.0 при count_sub/count_territory_fo 0 — заглушка, не 1-е место. "
            "Живая цифра здесь обычно только налоговые и неналоговые доходы. "
            "Госдолг Самары — gosudarstvennyj_dolg.latest_totals_mln."
        ),
        "debt_comparison_latest": debt_grid,
    }


def build_payload() -> dict:
    debt_id = discover_report(PAGES["gosudarstvennyj_dolg"]["url"])
    cmp_id = discover_report(PAGES["sravnenie_subjektov"]["url"])
    return {
        "schema_version": 4,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_site": BASE,
        "refresh": "CI ежедневно ~07:00 Самара; снимок на generated_at_utc, не live API.",
        "audience": "Gigacowork / Gigachat: только GET к этому JSON, JS-страницы сайта пустые.",
        "glossary": {
            "mln": "миллионы рублей",
            "month_total_mln": "госдолг в данном месяце",
            "selected_period_total_mln": "НЕ население: итог latest_period, одно число во всех строках",
            "debt_rub_per_person": "руб./чел.; население = value_mln * 1e6 / debt_rub_per_person",
            "plan": "плановое назначение, млн руб. (только samara_last_12_months)",
            "fact": "кассовое исполнение, млн руб. (только samara_last_12_months)",
            "percent": "факт / план * 100",
            "samara_curr": "в таблицах сравнения — назначение (план) текущего периода, не касса",
            "samara_grow_rate": "темп к прошлому году в процентах: 103.6 = +3.6%, не коэффициент 1.036",
            "rank_fo": "место среди субъектов ПФО",
            "rank_rf": "место среди субъектов РФ",
            "growth_vs_prev_month": "коэффициент к прошлому месяцу (1.0 = без изменений)",
            "null": "в источнике нет числа, не дыра съёма",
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


def _sign_s3_v4(secret: str, date_stamp: str, region: str, service: str, string_to_sign: str) -> str:
    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _hmac(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = hmac.new(k_date, region.encode("utf-8"), hashlib.sha256).digest()
    k_service = hmac.new(k_region, service.encode("utf-8"), hashlib.sha256).digest()
    k_signing = hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()
    return hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()


def upload_s3(payload: dict) -> str | None:
    """S3-совместимое хранилище: Yandex Object Storage, Timeweb, Selectel."""
    endpoint = os.environ.get("S3_ENDPOINT", "").strip().rstrip("/")
    bucket = os.environ.get("S3_BUCKET", "").strip()
    access = os.environ.get("S3_ACCESS_KEY", "").strip()
    secret = os.environ.get("S3_SECRET_KEY", "").strip()
    region = os.environ.get("S3_REGION", "ru-central1").strip() or "ru-central1"
    obj_key = os.environ.get("S3_OBJECT_KEY", "budget-samara.json").strip()
    public_base = os.environ.get("S3_PUBLIC_URL", "").strip().rstrip("/")
    if not (endpoint and bucket and access and secret):
        return None

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    host = urllib.parse.urlparse(endpoint).netloc
    path = f"/{bucket}/{obj_key}"
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    content_type = "application/json; charset=utf-8"
    canonical_headers = (
        f"content-type:{content_type}\n"
        f"host:{host}\n"
        f"x-amz-acl:public-read\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed_headers = "content-type;host;x-amz-acl;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join([
        "PUT",
        path,
        "",
        canonical_headers,
        signed_headers,
        payload_hash,
    ])
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        credential_scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    signature = _sign_s3_v4(secret, date_stamp, region, "s3", string_to_sign)
    auth = (
        f"AWS4-HMAC-SHA256 Credential={access}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    url = endpoint + path
    headers = {
        "User-Agent": UA,
        "Content-Type": content_type,
        "x-amz-acl": "public-read",
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
        "Authorization": auth,
    }
    req = urllib.request.Request(url, data=body, method="PUT", headers=headers)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=60, context=ctx) as resp:
            code = resp.status
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"S3 upload HTTP {e.code}: {e.read()[:500]!r}") from e
    if code >= 400:
        raise RuntimeError(f"S3 upload HTTP {code}")
    if public_base:
        return f"{public_base}/{obj_key}" if not public_base.endswith(obj_key) else public_base
    return f"{endpoint}/{bucket}/{obj_key}"


def main() -> int:
    load_env()
    print("Снимаю отчёты…", flush=True)
    payload = build_payload()
    path = save_local(payload)
    print(f"Локально: {path} ({path.stat().st_size} байт)", flush=True)
    dest = upload_s3(payload) or upload_github(payload) or upload_cloudflare(payload)
    if dest:
        print(f"Публичный GET для Gigacowork:\n{dest}", flush=True)
    else:
        print("Заливка в объектное хранилище не настроена — только git-файл.", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
