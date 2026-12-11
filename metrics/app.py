"""Live dashboard of the process metrics: reads n8n over its public API, the calculation is shared with export.py.

Docker: cd n8n && docker compose up -d metrics, then http://localhost:8501
Host:   cd metrics && pip install -r requirements.txt && streamlit run app.py
"""
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

import altair as alt
import pandas as pd
import streamlit as st

import export as m

st.set_page_config(page_title="Метрики выпуска роликов", page_icon="📊", layout="wide")

# the validated palette of the static dashboard (docs/index.html); surface = Streamlit background, for 2px gaps
LIGHT = {"surface": "#ffffff", "ink2": "#52514e", "missed": "#e1e0d9",
         "series": ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"],
         "good": "#0ca30c", "warning": "#fab219", "critical": "#d03b3b"}
DARK = {"surface": "#0e1117", "ink2": "#c3c2b7", "missed": "#383835",
        "series": ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300"],
        "good": "#0ca30c", "warning": "#fab219", "critical": "#d03b3b"}
RU_LOCALE = {"number": {"decimal": ",", "thousands": " ", "grouping": [3], "currency": ["$", ""]}}


def palette():
    try:
        return DARK if st.context.theme.type == "dark" else LIGHT
    except AttributeError:
        return LIGHT


def num(v, d=1):
    """Russian number format, half up like the static dashboard (1.65 -> 1,7)."""
    if v is None:
        return "—"
    v = Decimal(str(v)).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)
    s = f"{v:,.{d}f}".replace(",", " ").replace(".", ",")
    return s.rstrip("0").rstrip(",") if "," in s else s


def pct(v):
    return "—" if v is None else num(v * 100) + "%"


def usd(v):
    return "—" if v is None else "$" + f"{v:.2f}".replace(".", ",")


def mins(v):
    return "—" if v is None else num(v) + " мин"


@st.cache_data(ttl=60, show_spinner="Читаю данные из n8n…")
def load():
    return m.collect()


def select(raw, d_from, d_to):
    """Releases started in the period with all their rows, executions started in the period."""
    def inside(s):
        return bool(s) and d_from <= m.ts(s).astimezone(m.TZ).date() <= d_to
    rows = raw["rows"]
    ids = {r["id"] for r in rows["releases"] if inside(r["started_at"])}
    picked = {"releases": [r for r in rows["releases"] if r["id"] in ids]}
    for name in ("events", "jobs", "costs", "stats", "versions"):
        picked[name] = [r for r in rows[name] if r["release_id"] in ids]
    executions = [e for e in raw["executions"] if inside(e["startedAt"]) and e.get("release_id") in (None, *ids)]
    end = dt.datetime.combine(d_to + dt.timedelta(days=1), dt.time(), m.TZ)
    return dict(raw, rows=picked, executions=executions), min(raw["now"], end)


def tile(label, value, raw, target, higher, detail, target_text, asis=None):
    ok = None if raw is None or target is None else (raw >= target if higher else raw <= target)
    return {"label": label, "value": value, "ok": ok, "higher": higher, "detail": detail,
            "target": target_text, "asis": asis}


def kpi_tiles(D):
    K, T, B = D["kpi"], D["targets"], D["baseline"]
    frac = lambda k: f'{K[k]["num"]} из {K[k]["den"]}'
    v = lambda k: K[k]["value"]
    c = K["cost_usd"]
    return {
        "Результат": [
            tile("Доля выпусков, дошедших до публикации", pct(v("publish_rate")), v("publish_rate"), T["publish_rate"],
                 True, frac("publish_rate"), "≥ 80%"),
            tile("Статистика снята вовремя (48–50 ч)", pct(v("stats_on_time")), v("stats_on_time"), T["stats_on_time"],
                 True, frac("stats_on_time"), "100%", B["stats"]),
            tile("Просмотры через 48 ч, медиана", num(v("views_48h"), 0), None, None, True,
                 f'роликов с замером: {K["views_48h"]["n"]}', "после публичной публикации"),
        ],
        "Эффективность": [
            tile("Время от темы до публикации, медиана", mins(v("cycle_min")), v("cycle_min"), T["cycle_min"], False,
                 f'опубликованных: {K["cycle_min"]["n"]}', "≤ 60 мин", B["cycle"]),
            tile("Ожидание решения автора, медиана", mins(v("author_min")), v("author_min"), T["author_min"], False,
                 "сумма пауз на согласованиях", "≤ 10 мин", f'≈ {B["author_min"]} мин работы автора'),
            tile("Стоимость опубликованного выпуска, медиана", usd(c["value"]), c["value"], T["cost_usd"], False,
                 f'всего потрачено {usd(c["all_spent"])}, из них на несостоявшиеся {usd(c["spent_on_failed"])}',
                 "≤ $1", f'${B["cost_usd"]}'),
        ],
        "Качество": [
            tile("Контроль качества пройден с первой сборки", pct(v("qc_first_pass")) if K["qc_first_pass"]["den"] else "—",
                 v("qc_first_pass") if K["qc_first_pass"]["den"] else None, T["qc_first_pass"], True,
                 frac("qc_first_pass"), "≥ 80%"),
            tile("Возвраты на доработку, медиана на выпуск", num(v("revisions")), v("revisions"), T["revisions"], False,
                 "правки сценария и пакета", "≤ 1"),
            tile("Ролики в формате до 45 секунд", pct(v("format_ok")), v("format_ok"), T["format_ok"], True,
                 frac("format_ok"), "100%"),
        ],
        "Надёжность агента": [
            tile("Неуспешные запуски workflow", pct(v("exec_error_rate")), v("exec_error_rate"), T["exec_error_rate"],
                 False, frac("exec_error_rate"), "≤ 2%"),
            tile("Сбои задач генерации", pct(v("job_fail_rate")), v("job_fail_rate"), T["job_fail_rate"], False,
                 f'{frac("job_fail_rate")}, ещё {K["job_fail_rate"]["retried"]} спасены повтором', "≤ 5%"),
            tile("Покрытие почасового расписания", pct(v("schedule_coverage")), v("schedule_coverage"),
                 T["schedule_coverage"], True, frac("schedule_coverage") + " ч", "≥ 95%"),
            tile("Выпуски, где автору пришлось вмешаться из-за сбоя", pct(v("intervention_rate")), v("intervention_rate"),
                 T["intervention_rate"], False, frac("intervention_rate"), "≤ 10%"),
        ],
    }


def render_tiles(items):
    for col, t in zip(st.columns(len(items)), items):
        with col.container(border=True):
            st.metric(t["label"], t["value"])
            st.caption(t["detail"])
            st.caption(f'Цель: {t["target"]}' + (f' · AS-IS: {t["asis"]}' if t["asis"] else ""))
            if t["ok"] is True:
                st.markdown(":green[**✓ в норме**]")
            elif t["ok"] is False:
                st.markdown(f':red[**! {"ниже цели" if t["higher"] else "выше цели"}**]')
            else:
                st.markdown(":gray[цель не задана]")


def hbars(df, *, x_max, x_title, tooltip, sort, color=None, rules=(), band=None, labels=None, integer=False):
    """Horizontal bars, a row per df.name; color=(field, domain, range) stacks segments in domain order."""
    P = palette()
    axis = alt.Axis(tickMinStep=1, format="d") if integer else alt.Axis()
    enc = {"y": alt.Y("name:N", sort=sort, title=None, axis=alt.Axis(labelLimit=260, ticks=False, domain=False)),
           "x": alt.X("v:Q", title=x_title, scale=alt.Scale(domain=[0, x_max], nice=False), axis=axis),
           "tooltip": tooltip}
    if color:
        field, domain, rng = color
        enc["color"] = alt.Color(f"{field}:N", scale=alt.Scale(domain=domain, range=rng), sort=domain,
                                 legend=alt.Legend(orient="bottom", title=None, columns=1 if len(domain) > 3 else len(domain),
                                                   labelLimit=0, symbolType="square"))
        enc["order"] = alt.Order("k:Q")
        bars = alt.Chart(df).mark_bar(size=16, stroke=P["surface"], strokeWidth=2)
    else:
        bars = alt.Chart(df).mark_bar(size=16, color=P["series"][0], cornerRadiusEnd=4)
    layers = []
    if band:
        layers.append(alt.Chart(pd.DataFrame({"a": [band[0]], "b": [band[1]]}))
                      .mark_rect(color=P["good"], opacity=0.18).encode(x="a:Q", x2="b:Q"))
    layers.append(bars.encode(**enc))
    if labels is not None:
        layers.append(alt.Chart(labels).mark_text(align="left", dx=6, fontSize=12, color=P["ink2"])
                      .encode(y=alt.Y("name:N", sort=sort), x="v:Q", text="label:N"))
    for v, label in rules:
        rule = alt.Chart(pd.DataFrame({"v": [v], "label": [label]}))
        layers += [rule.mark_rule(color=P["ink2"], strokeWidth=2).encode(x="v:Q"),
                   rule.mark_text(align="left", baseline="bottom", dx=4, y=-4, fontSize=11, color=P["ink2"])
                   .encode(x="v:Q", text="label:N")]
    # a step per row: Streamlit ignores a fixed height in pixels and collapses the rows
    return alt.layer(*layers).properties(height=alt.Step(34)).configure(locale=RU_LOCALE)


def show(chart):
    st.altair_chart(chart, theme="streamlit")


# ---------------------------------------------------------------- data
if not m.ENV.get("N8N_API_KEY"):
    st.error("Нет N8N_API_KEY: задай его в n8n/.env (для Docker он попадает в контейнер через docker-compose).")
    st.stop()
try:
    raw_all = load()
except Exception as e:  # n8n is down or the key is wrong: say so instead of a stack trace
    st.error(f'Не получилось прочитать n8n по адресу {m.ENV.get("N8N_URL", "http://localhost:5678")}: {e}')
    st.stop()

today = raw_all["now"].astimezone(m.TZ).date()
first_day = min((m.ts(r["started_at"]).astimezone(m.TZ).date() for r in raw_all["rows"]["releases"]
                 if r["started_at"]), default=today)
with st.sidebar:
    st.header("Фильтры")
    period = st.date_input("Период: дата старта выпуска", (first_day, today), min_value=first_day,
                           max_value=today, format="DD.MM.YYYY")
    show_test = st.checkbox("Показывать тестовый выпуск в журналах", value=False)
    st.divider()
    if st.button("Обновить данные"):
        load.clear()
        st.rerun()
    st.caption(f'Прочитано из n8n: {m.local(raw_all["now"])}. Данные кэшируются на 60 секунд.')
    st.caption("Описание метрик: [docs/metrics.md](https://github.com/1y2u3i4-boop/auto-bp/blob/main/docs/metrics.md)")

d_from, d_to = (period[0], period[-1]) if period else (first_day, today)
raw, period_end = select(raw_all, d_from, d_to)
D = m.compute(raw, now=period_end)
real = [r for r in D["releases"] if not r["test"]]
tests = [r for r in D["releases"] if r["test"]]
P = palette()

st.title("Выпуск коротких роликов: метрики процесса и агента")
st.caption(f'Живые данные из n8n · период {d_from:%d.%m.%Y}–{d_to:%d.%m.%Y} · время {D["tz"]} · '
           f'рабочих выпусков: {len(real)}' + (f', тестовых (в метриках не учитываются): {len(tests)}' if tests else ""))
if not D["releases"]:
    st.info("В выбранном периоде нет выпусков.")
    st.stop()

# ---------------------------------------------------------------- attention
tiles = kpi_tiles(D)
st.subheader("Требует внимания")
alerts = 0
for items in tiles.values():
    for t in items:
        if t["ok"] is False:
            alerts += 1
            st.error(f'**{t["label"]}: {t["value"]}** ({t["detail"]}), цель {t["target"]}.', icon="❗")
stuck = [r for r in real if r["open_wait_h"] and r["open_wait_h"] > 24]
if stuck:
    alerts += 1
    st.warning(f'**{", ".join("R" + str(r["id"]) for r in stuck)} ждут решения автора до '
               f'{num(max(r["open_wait_h"] for r in stuck), 0)} ч.** Закрыть выпуски или продолжить.', icon="⏳")
if D["error_classes"]:
    st.caption("Частые причины сбоев: " + "; ".join(f"{c} (выпусков: {n})" for c, n in D["error_classes"][:3]))
if not alerts:
    st.success("Все метрики в норме.", icon="✅")

# ---------------------------------------------------------------- result
st.subheader("Результат")
render_tiles(tiles["Результат"])
left, right = st.columns(2)
with left.container(border=True):
    st.markdown("**До какого шага дошли выпуски**")
    st.caption("Рабочие выпуски, без тестовых")
    stages = [("Зарегистрирован", lambda r: True), ("Сценарий готов", lambda r: r["funnel"]["script"]),
              ("Запущено производство", lambda r: r["funnel"]["production"]),
              ("Пакет на согласовании", lambda r: r["funnel"]["package"]),
              ("Опубликован", lambda r: r["funnel"]["published"]), ("Статистика снята", lambda r: r["funnel"]["stats"])]
    funnel = pd.DataFrame([{"name": s, "v": len(ids), "label": str(len(ids)), "ids": ", ".join(ids) or "нет"}
                           for s, f in stages for ids in [[f'R{r["id"]}' for r in real if f(r)]]])
    show(hbars(funnel, x_max=max(len(real), 1), x_title="выпусков", sort=[s for s, _ in stages], integer=True,
               tooltip=[alt.Tooltip("name:N", title="Шаг"), alt.Tooltip("v:Q", title="Выпусков"),
                        alt.Tooltip("ids:N", title="Какие")], labels=funnel))
with right.container(border=True):
    st.markdown("**Когда снята статистика**")
    lo, hi = D["stats_window_h"]
    st.caption(f"Возраст ролика в момент замера, часы. Зелёная зона — окно {lo}–{hi} ч")
    measured = [r for r in real if r["stats"]]
    if measured:
        ages = pd.DataFrame([{"name": f'R{r["id"]}', "v": r["stats"]["age_h"], "label": num(r["stats"]["age_h"]) + " ч",
                              "views": r["stats"]["views"], "likes": r["stats"]["likes"],
                              "privacy": r["stats"]["privacy"]} for r in measured])
        show(hbars(ages, x_max=max(60, ages["v"].max() * 1.1), x_title="часов после публикации",
                   sort=list(ages["name"]), band=(lo, hi), labels=ages,
                   tooltip=[alt.Tooltip("name:N", title="Выпуск"), alt.Tooltip("label:N", title="Замер через"),
                            alt.Tooltip("views:Q", title="Просмотры"), alt.Tooltip("likes:Q", title="Лайки"),
                            alt.Tooltip("privacy:N", title="Доступ")]))
    else:
        st.write("Замеров пока нет.")

# ---------------------------------------------------------------- efficiency
st.subheader("Эффективность")
render_tiles(tiles["Эффективность"])
left, right = st.columns(2)
with left.container(border=True):
    st.markdown("**Время от темы до публикации, мин**")
    st.caption(f'Цель — до {D["targets"]["cycle_min"]} мин. AS-IS: {D["baseline"]["cycle"]}, это за пределами шкалы')
    done = [r for r in real if r["cycle_min"] is not None]
    if done:
        parts = ["Работа агента", "Ожидание решения автора"]
        cyc = pd.DataFrame([{"name": f'R{r["id"]}', "part": p, "k": k, "v": v, "value": mins(v)}
                            for r in done for k, (p, v) in enumerate(zip(parts, (r["agent_min"], r["author_min"])))])
        totals = pd.DataFrame([{"name": f'R{r["id"]}', "v": r["cycle_min"], "label": mins(r["cycle_min"])} for r in done])
        target = D["targets"]["cycle_min"]
        show(hbars(cyc, x_max=max(target, totals["v"].max()) * 1.08, x_title="минут", sort=list(totals["name"]),
                   color=("part", parts, P["series"][:2]), labels=totals, rules=[(target, f"цель {target} мин")],
                   tooltip=[alt.Tooltip("name:N", title="Выпуск"), alt.Tooltip("part:N", title="Часть"),
                            alt.Tooltip("value:N", title="Время")]))
    else:
        st.write("Опубликованных выпусков пока нет.")
with right.container(border=True):
    st.markdown("**Стоимость выпуска по шагам, $**")
    st.caption("Цена каждого запроса из ответа OpenRouter (usage.cost), таблица costs")
    paid = [r for r in real if r["cost_usd"] > 0]
    if paid:
        groups = D["cost_groups"]
        name = lambda r: f'R{r["id"]} · {r["outcome"].lower()}'
        cost = pd.DataFrame([{"name": name(r), "part": g, "k": k, "v": r["cost_by_group"][g],
                              "value": usd(r["cost_by_group"][g])} for r in paid for k, g in enumerate(groups)])
        totals = pd.DataFrame([{"name": name(r), "v": r["cost_usd"], "label": usd(r["cost_usd"])} for r in paid])
        target = D["targets"]["cost_usd"]
        show(hbars(cost, x_max=max(1.5, totals["v"].max() * 1.15), x_title="долларов", sort=list(totals["name"]),
                   color=("part", groups, P["series"][:len(groups)]), labels=totals,
                   rules=[(target, f"цель {usd(target)}")],
                   tooltip=[alt.Tooltip("name:N", title="Выпуск"), alt.Tooltip("part:N", title="Шаг"),
                            alt.Tooltip("value:N", title="Стоимость")]))
        with st.expander("Таблица значений"):
            st.dataframe(pd.DataFrame([{"Выпуск": f'R{r["id"]}', **{g: usd(r["cost_by_group"][g]) for g in groups},
                                        "Итого": usd(r["cost_usd"])} for r in paid]), hide_index=True)
    else:
        st.write("Расходов в периоде нет.")

# ---------------------------------------------------------------- quality
st.subheader("Качество")
render_tiles(tiles["Качество"])

# ---------------------------------------------------------------- agent reliability
st.subheader("Надёжность агента")
render_tiles(tiles["Надёжность агента"])
left, right = st.columns(2)
with left.container(border=True):
    st.markdown("**Повторяющиеся ошибки**")
    st.caption("Сколько выпусков задела каждая причина: один сбой считается один раз, даже если виден в нескольких журналах")
    if D["error_classes"]:
        cls = pd.DataFrame([{"name": c, "v": n, "label": str(n)} for c, n in D["error_classes"]])
        show(hbars(cls, x_max=max(len(real), 1), x_title="выпусков", sort=list(cls["name"]), labels=cls, integer=True,
                   tooltip=[alt.Tooltip("name:N", title="Причина"), alt.Tooltip("v:Q", title="Выпусков")]))
    else:
        st.write("Сбоев нет.")
with right.container(border=True):
    st.markdown("**Задачи генерации по типам**")
    st.caption("Озвучка, картинки, музыка и обложка — отдельные задачи в таблице jobs")
    if D["jobs"]:
        kinds = {"voice": "Озвучка", "image": "Картинки", "music": "Музыка", "cover": "Обложка"}
        states = [("ok", "✓ с первой попытки"), ("retried", "↻ после повтора"), ("failed", "✕ сбой")]
        jobs = pd.DataFrame([{"name": kinds.get(kind, kind), "part": label, "k": k, "v": c.get(key, 0)}
                             for kind, c in D["jobs"].items() for k, (key, label) in enumerate(states)])
        totals = jobs.groupby("name", as_index=False)["v"].sum().assign(label=lambda x: x["v"].astype(str))
        show(hbars(jobs, x_max=max(totals["v"].max() * 1.1, 1), x_title="задач", sort=list(totals["name"]),
                   color=("part", [s for _, s in states], [P["good"], P["warning"], P["critical"]]), labels=totals,
                   integer=True, tooltip=[alt.Tooltip("name:N", title="Тип"), alt.Tooltip("part:N", title="Итог"),
                                          alt.Tooltip("v:Q", title="Задач")]))
    else:
        st.write("Задач генерации нет.")

with st.container(border=True):
    st.markdown("**Почасовое расписание статистики (⑧)**")
    st.caption("Каждая клетка — час. Синяя — запуск был, серая — пропущен. Красная рамка — момент «48 ч» опубликованного ролика")
    if D["schedule"]["hours"]:
        due = set()
        for r in real:
            if r["published_at"]:
                t = (m.ts(r["published_at"]) + dt.timedelta(hours=48)).astimezone(m.TZ).replace(minute=0)
                due.add(t.strftime("%d.%m %H:%M"))
        hours = pd.DataFrame([{"day": h["h"][:5], "hour": int(h["h"][6:8]), "h": h["h"],
                               "state": "Запуск был" if h["ok"] else "Запуск пропущен",
                               "due": "срок замера 48 ч" if h["h"] in due else ""} for h in D["schedule"]["hours"]])
        x = alt.X("hour:O", title="час", scale=alt.Scale(domain=list(range(24))), axis=alt.Axis(labelAngle=0))
        y = alt.Y("day:O", title=None, sort=list(dict.fromkeys(hours["day"])))
        tip = [alt.Tooltip("h:N", title="Час"), alt.Tooltip("state:N", title="Запуск"), alt.Tooltip("due:N", title=" ")]
        cells = alt.Chart(hours).mark_rect(cornerRadius=3, stroke=P["surface"], strokeWidth=2).encode(
            x=x, y=y, tooltip=tip, color=alt.Color("state:N", title=None, legend=alt.Legend(orient="bottom"),
                                                   scale=alt.Scale(domain=["Запуск был", "Запуск пропущен"],
                                                                   range=[P["series"][0], P["missed"]])))
        marks = alt.Chart(hours[hours["due"] != ""]).mark_rect(fill=None, stroke=P["critical"], strokeWidth=2,
                                                                 cornerRadius=3).encode(x=x, y=y, tooltip=tip)
        show(alt.layer(cells, marks).properties(height=alt.Step(26)).configure(locale=RU_LOCALE))
        gaps = D["schedule"]["gaps"]
        if gaps:
            longest = sorted(gaps, key=lambda g: -(g["hours"] or 10 ** 6))[:3]
            st.caption(f"Пропусков подряд: {len(gaps)}, самые длинные: " + "; ".join(
                f'с {g["from"]} — {g["hours"]} ч' if g["hours"] else f'с {g["from"]} до сих пор' for g in longest))
    else:
        st.write("Запусков ⑧ в периоде нет.")

with st.container(border=True):
    st.markdown("**Запуски workflow в n8n**")
    st.caption("«Ждёт» — процесс остановился на решении автора, это не сбой")
    st.dataframe(pd.DataFrame([{"Workflow": e["workflow"], "Успешно": e["success"], "Ошибки": e["error"],
                                "Ждёт автора": e["waiting"],
                                "Доля ошибок": pct(e["error"] / (e["success"] + e["error"]))
                                if e["success"] + e["error"] else "—"} for e in D["executions"]]), hide_index=True,
                 height=(len(D["executions"]) + 1) * 35 + 3)

with st.container(border=True):
    st.markdown("**Журнал инцидентов**")
    st.caption("Собран из трёх журналов: events (события выпуска), jobs (задачи генерации), n8n Executions (ошибки запусков)")
    incidents = [i for i in D["incidents"] if show_test or not i["test"]]
    if incidents:
        st.dataframe(pd.DataFrame([{"Время": i["t"], "Выпуск": f'R{i["release"]}' + (" (тест)" if i["test"] else "")
                                    if i["release"] else "—", "Этап": i["stage"], "Что случилось": i["what"],
                                    "Причина": i["cause"], "Класс": i["class"], "Где обнаружено": i["detected"],
                                    "Нужен человек": "да" if i["human"] else "нет"} for i in incidents]),
                     hide_index=True)
    else:
        st.write("Инцидентов нет.")

# ---------------------------------------------------------------- releases
st.subheader("Все выпуски")
shown = [r for r in D["releases"] if show_test or not r["test"]]
st.dataframe(pd.DataFrame([{
    "ID": f'R{r["id"]}' + (" (тест)" if r["test"] else ""), "Тема": r["topic"], "Итог": r["outcome"],
    "Старт": r["started"], "Публикация": r["published"] or "—", "Цикл, мин": num(r["cycle_min"]),
    "Ожидание автора, мин": num(r["author_min"]), "Стоимость": usd(r["cost_usd"]),
    "Контроль с 1-й сборки": "—" if r["qc_first_pass"] is None else ("да" if r["qc_first_pass"] else "нет"),
    "Длительность, с": num(r["duration_s"]), "Замер, ч": num(r["stats"]["age_h"]) if r["stats"] else "—",
    "Просмотры": r["stats"]["views"] if r["stats"] else None, "YouTube": r["youtube_url"] or None,
} for r in shown]), hide_index=True, column_config={"YouTube": st.column_config.LinkColumn(display_text="открыть")})

with st.container(border=True):
    st.markdown("**Разбор выпуска: что происходило по шагам**")
    by_id = {r["id"]: r for r in shown}
    if by_id:
        rid = st.selectbox("Выпуск", list(by_id)[::-1], format_func=lambda i: f'R{i} · {by_id[i]["outcome"]} · {by_id[i]["topic"]}')
        events = sorted((e for e in raw["rows"]["events"] if e["release_id"] == rid), key=lambda e: e["id"])
        st.dataframe(pd.DataFrame([{"Время": m.local(m.ts(e["createdAt"])), "Этап": e["stage"], "Событие": e["event"],
                                    "Детали": e["details"]} for e in events]), hide_index=True)
        own = [i for i in D["incidents"] if i["release"] == rid]
        for i in own:
            st.warning(f'**{i["t"]} · {i["what"]}.** {i["cause"]} ({i["detected"]})', icon="❗")
        r = by_id[rid]
        st.caption(f'Итог: {r["outcome"]} · стоимость {usd(r["cost_usd"])} · цикл {mins(r["cycle_min"])}'
                   + (f' · [ролик на YouTube]({r["youtube_url"]})' if r["youtube_url"] else ""))
