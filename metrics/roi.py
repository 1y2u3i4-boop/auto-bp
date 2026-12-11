"""Economic effect and ROI of the TO-BE process: three scenarios for 12 months and the sensitivity to each assumption.

Usage: python3 metrics/roi.py
Facts of the pilot come from docs/data.js (run export.py first), assumptions are below. Prints the tables of docs/roi.md.
"""
import json
import os
import statistics
from decimal import ROUND_HALF_UP, Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MONTHS = 12

# AS-IS baseline per video, from the expert interview and the AS-IS model (seminar 2)
ASIS_FREELANCE_USD = 25.0  # editing $20 + cover $5
ASIS_AUTHOR_H = 2.5


def pilot_facts():
    """Numbers measured on the pilot releases (test release excluded)."""
    src = open(os.path.join(ROOT, "docs", "data.js"), encoding="utf-8").read()
    data = json.loads(src.split("=", 1)[1].strip().rstrip(";"))
    real = [r for r in data["releases"] if not r["test"]]
    published = [r for r in real if r["outcome"] == "Опубликован"]
    unpublished = [r for r in real if r["outcome"] != "Опубликован"]
    latest = max(published, key=lambda r: r["id"])  # current configuration: Gemini Flash, no fact check
    return {
        "period": f'{data["period"]["from"]} – {data["period"]["to"]}',
        "releases": len(real),
        "published": len(published),
        "publish_rate": data["kpi"]["publish_rate"]["value"],
        "cost_now": latest["cost_usd"],
        "cost_now_id": latest["id"],
        "cost_max": max(r["cost_usd"] for r in published),  # Claude Opus with the fact check
        "cost_unpublished": statistics.mean(r["cost_usd"] for r in unpublished) if unpublished else 0.0,
        "author_min": data["kpi"]["author_min"]["value"],
        "cycle_min": data["kpi"]["cycle_min"]["value"],
    }


F = pilot_facts()

# assumption: (conservative, base, optimistic, what it is)
ASSUMPTIONS = {
    "volume": (8, 12, 20, "Роликов в месяц"),
    "rate": (10, 20, 30, "Ценность часа автора"),
    "author_min": (25, 15, 10, "Минут автора на ролик в TO-BE"),
    "model_cost": (F["cost_max"], F["cost_now"], F["cost_now"], "Модели на опубликованный выпуск"),
    "publish_rate": (F["publish_rate"], 0.8, 0.95, "Доля выпусков, дошедших до публикации"),
    "server": (20, 10, 6, "Сервер под n8n в месяц"),
    "support_h": (4, 2, 1, "Часов поддержки в месяц"),
    "dev_h": (50, 30, 20, "Часов автора на разработку и запуск"),
    "tools": (200, 100, 20, "Подписка на ИИ-ассистента на время разработки"),
}
SCENARIOS = {"Консервативный": 0, "Базовый": 1, "Оптимистичный": 2}


def calc(a):
    """Monthly flows, one-time costs and the result for the period."""
    # failed attempts are paid too: each published video carries the cost of the unpublished ones
    models_per_video = a["model_cost"] + (1 / a["publish_rate"] - 1) * F["cost_unpublished"]
    m = {
        "benefit_cash": a["volume"] * ASIS_FREELANCE_USD,
        "benefit_time": a["volume"] * ASIS_AUTHOR_H * a["rate"],
        "models": a["volume"] * models_per_video,
        "server": a["server"],
        "support": a["support_h"] * a["rate"],
        "author": a["volume"] * a["author_min"] / 60 * a["rate"],
    }
    once = {"dev": a["dev_h"] * a["rate"], "tools": a["tools"]}
    benefit = m["benefit_cash"] + m["benefit_time"]
    running = m["models"] + m["server"] + m["support"] + m["author"]
    costs = sum(once.values()) + MONTHS * running
    effect = MONTHS * benefit
    cash_net = m["benefit_cash"] - m["models"] - m["server"]
    return {
        "models_per_video": models_per_video, "monthly": m, "once": once, "benefit": benefit, "running": running,
        "net_month": benefit - running, "effect": effect, "costs": costs, "roi": (effect - costs) / costs,
        "payback": sum(once.values()) / (benefit - running) if benefit > running else None,
        "cash_net": cash_net, "cash_payback": a["tools"] / cash_net if cash_net > 0 else None,
        "freed_h": a["volume"] * (ASIS_AUTHOR_H - a["author_min"] / 60) - a["support_h"],
    }


def scenario(i):
    return {k: v[i] for k, v in ASSUMPTIONS.items()}


def usd(v):
    if abs(v) >= 100 or float(v).is_integer():
        return f"${v:,.0f}".replace(",", "\u00a0")
    return f"${v:.2f}".replace(".", ",")


def num(v, d=1):
    """Half up like the dashboards: 1.65 -> 1,7."""
    return f"{Decimal(str(v)).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)}".replace(".", ",")


def months(v):
    return "не окупается" if v is None else ("< 0,1" if v < 0.05 else num(v))


def main():
    print(f"Факты пилота ({F['period']}): выпусков {F['releases']}, опубликовано {F['published']}, "
          f"доля {num(F['publish_rate'] * 100, 0)}%, модели на ролик сейчас {usd(F['cost_now'])} (R{F['cost_now_id']}), "
          f"с Opus и фактчеком {usd(F['cost_max'])}, на неопубликованный выпуск {usd(F['cost_unpublished'])}, "
          f"ожидание решения автора {num(F['author_min'])} мин, цикл {num(F['cycle_min'])} мин\n")
    res = {name: calc(scenario(i)) for name, i in SCENARIOS.items()}
    names = list(SCENARIOS)
    row = lambda label, f: print(f"| {label} | " + " | ".join(f(res[n]) for n in names) + " |")
    print("| Показатель | " + " | ".join(names) + " |")
    print("|---|" + "---|" * len(names))
    for key, (*_, what) in ASSUMPTIONS.items():
        print(f"| {what} | " + " | ".join(
            (num(ASSUMPTIONS[key][SCENARIOS[n]] * 100, 0) + "%") if key == "publish_rate"
            else usd(ASSUMPTIONS[key][SCENARIOS[n]]) if key in ("model_cost", "server", "tools", "rate")
            else str(ASSUMPTIONS[key][SCENARIOS[n]]) for n in names) + " |")
    row("Модели на опубликованный ролик с учётом неудачных попыток", lambda r: usd(r["models_per_video"]))
    row("**Выгода в месяц: деньги фрилансерам**", lambda r: usd(r["monthly"]["benefit_cash"]))
    row("**Выгода в месяц: время автора AS-IS**", lambda r: usd(r["monthly"]["benefit_time"]))
    row("Расходы в месяц: модели", lambda r: usd(r["monthly"]["models"]))
    row("Расходы в месяц: сервер", lambda r: usd(r["monthly"]["server"]))
    row("Расходы в месяц: поддержка", lambda r: usd(r["monthly"]["support"]))
    row("Расходы в месяц: участие автора", lambda r: usd(r["monthly"]["author"]))
    row("**Чистый эффект в месяц**", lambda r: usd(r["net_month"]))
    row("Разовые: разработка (часы автора)", lambda r: usd(r["once"]["dev"]))
    row("Разовые: подписка на ИИ-ассистента", lambda r: usd(r["once"]["tools"]))
    row(f"Эффект за {MONTHS} мес.", lambda r: usd(r["effect"]))
    row(f"Все затраты за {MONTHS} мес.", lambda r: usd(r["costs"]))
    row(f"**ROI за {MONTHS} мес.**", lambda r: f"**{num(r['roi'] * 100, 0)}%**")
    row("**Окупаемость полная, мес.**", lambda r: f"**{months(r['payback'])}**")
    row("Денежная экономия в месяц (без оценки времени)", lambda r: usd(r["cash_net"]))
    row("Окупаемость только по деньгам, мес.", lambda r: months(r["cash_payback"]))
    row("Освобождено часов автора в месяц", lambda r: num(r["freed_h"], 0))

    base = scenario(1)
    print(f"\nЧувствительность: ROI базового сценария ({num(res['Базовый']['roi'] * 100, 0)}%), "
          "если менять одно допущение, а остальные оставить базовыми\n")
    print("| Допущение | Консервативное значение | ROI | Оптимистичное значение | ROI |")
    print("|---|---|---|---|---|")
    rows = []
    for key, (lo, _, hi, what) in ASSUMPTIONS.items():
        r_lo, r_hi = calc(dict(base, **{key: lo}))["roi"], calc(dict(base, **{key: hi}))["roi"]
        fmt = (lambda v: num(v * 100, 0) + "%") if key == "publish_rate" else \
              (lambda v: usd(v)) if key in ("model_cost", "server", "tools", "rate") else str
        rows.append((abs(r_hi - r_lo), what, fmt(lo), r_lo, fmt(hi), r_hi))
    for _, what, lo, r_lo, hi, r_hi in sorted(rows, reverse=True):
        print(f"| {what} | {lo} | {num(r_lo * 100, 0)}% | {hi} | {num(r_hi * 100, 0)}% |")


if __name__ == "__main__":
    main()
