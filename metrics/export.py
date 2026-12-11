"""Export release data from n8n and compute the process metrics for the dashboards.

Usage: python3 metrics/export.py
Reads n8n via its public API (key from n8n/.env or the environment), writes docs/data/*.csv (raw rows) and
docs/data.js (metrics) for the static dashboard. The live dashboard metrics/app.py calls collect() and compute().
"""
import csv
import datetime as dt
import json
import os
import re
import statistics
import urllib.request
from collections import Counter, defaultdict
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TZ =ZoneInfo("Asia/Bangkok")  # GENERIC_TIMEZONE of the n8n instance

# Baseline from the AS-IS model (seminar 2) and targets of the TO-BE process
BASELINE = {"cycle": "4–5 дней", "author_min": 150, "cost_usd": 25, "stats": "часто не снимается"}
TARGETS = {"publish_rate": 0.8, "cycle_min": 60, "author_min": 10, "cost_usd": 1.0, "qc_first_pass": 0.8,
           "revisions": 1, "format_ok": 1.0, "stats_on_time": 1.0, "exec_error_rate": 0.02, "job_fail_rate": 0.05,
           "schedule_coverage": 0.95, "intervention_rate": 0.1}
STATS_WINDOW_H = (48, 50)

COST_GROUPS = [("Картинки сцен", ("картинка",)), ("Обложка", ("обложка",)), ("Музыка", ("музыка",)),
               ("Озвучка", ("озвучка",)), ("Фактчек", ("фактчекинг", "тезис")),
               ("Сценарий, тексты, ИИ-контроль", ("сценарий", "тексты площадок", "разбор замечаний", "ИИ-контроль"))]
ERROR_CLASSES = [("Нет кредитов OpenRouter", r"available credits|Payment required|402"),
                 ("Диктор отошёл от текста", r"Диктор отошёл"),
                 ("YouTube не подключён", r"access token|Unable to sign"),
                 ("Сборка без готовых сцен", r"Не готовы сцены"),
                 ("Замер статистики опоздал", r"опоздал")]


def load_env():
    """n8n URL and API key: from n8n/.env on the host, the environment wins (Docker)."""
    env, path = {}, os.path.join(ROOT, "n8n", ".env")
    if os.path.exists(path):
        env.update(l.strip().split("=", 1) for l in open(path) if "=" in l)
    env.update({k: v for k, v in os.environ.items() if k in ("N8N_URL", "N8N_API_KEY")})
    return env


ENV = load_env()


def api(path):
    req = urllib.request.Request(ENV.get("N8N_URL", "http://localhost:5678") + "/api/v1" + path,
                                 headers={"X-N8N-API-KEY": ENV["N8N_API_KEY"]})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def paged(path):
    out, cursor = [], None
    sep = "&" if "?" in path else "?"
    while True:
        r = api(path + sep + "limit=250" + (f"&cursor={cursor}" if cursor else ""))
        out += r["data"]
        cursor = r.get("nextCursor")
        if not cursor:
            return out


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def local(t):
    return t.astimezone(TZ).strftime("%d.%m %H:%M") if t else ""


def clean_error(text):
    """Provider errors come as JSON inside text: keep the human-readable message only."""
    m = re.search(r'"message"\s*:\s*"([^"]+)"', text or "")
    return (m.group(1) if m else (text or "")).strip()


def error_class(text):
    for name, pattern in ERROR_CLASSES:
        if re.search(pattern, text or ""):
            return name
    return "Прочее"


def collect():
    """Raw rows of the n8n tables, workflow names and executions; failed runs get their error and release."""
    tables = {t["name"]: t["id"] for t in api("/data-tables?limit=100")["data"]}
    rows = {name: paged(f"/data-tables/{tables[name]}/rows") for name in
            ("releases", "events", "jobs", "costs", "stats", "versions")}
    workflows = {w["id"]: w["name"] for w in api("/workflows?limit=250")["data"]}
    executions = paged("/executions")
    for e in executions:
        if e["status"] in ("error", "crashed"):
            result = ((api(f"/executions/{e['id']}?includeData=true").get("data") or {}).get("resultData") or {})
            err = result.get("error") or {}
            first = ((result.get("runData") or {}).get("Вход") or [{}])[0]
            e["release_id"] = ((((first.get("data") or {}).get("main") or [[{}]])[0] or [{}])[0].get("json") or {}).get("release_id")
            e["error"] = {"message": err.get("message"), "description": err.get("description")}
    return {"rows": rows, "workflows": workflows, "executions": executions, "now": dt.datetime.now(dt.timezone.utc)}


def write_raw(raw):
    """Raw rows as CSV next to the static dashboard, so every number can be recomputed."""
    rows, workflows, executions = raw["rows"], raw["workflows"], raw["executions"]
    os.makedirs(os.path.join(ROOT, "docs", "data"), exist_ok=True)
    raw = {"releases": ["id", "topic", "wishes", "status", "stage", "revisions", "script_version", "started_at",
                        "published_at", "closed_at", "close_reason", "youtube_url"],
           "events": ["id", "createdAt", "release_id", "stage", "event", "details"],
           "jobs": ["id", "createdAt", "updatedAt", "release_id", "kind", "idx", "version", "model", "status",
                    "attempts", "cost_usd", "duration_s", "error"],
           "costs": ["id", "createdAt", "release_id", "item", "usd"],
           "stats": ["id", "createdAt", "release_id", "platform", "video_id", "age_h", "views", "likes", "comments",
                     "privacy"],
           # scripts and texts stay out: only the clip length of an approved package is needed for the metrics
           "versions": ["id", "createdAt", "release_id", "kind", "version", "approved", "duration_s"]}
    rows = dict(rows, versions=[dict(v, duration_s=json.loads(v["content"]).get("duration_s", "") if v["kind"] == "package" else "")
                                for v in rows["versions"]])
    for name, cols in raw.items():
        with open(os.path.join(ROOT, "docs", "data", f"{name}.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for r in sorted(rows[name], key=lambda x: x["id"]):
                w.writerow([r.get(c, "") for c in cols])
    with open(os.path.join(ROOT, "docs", "data", "executions.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "workflow", "status", "mode", "startedAt", "stoppedAt", "release_id", "error"])
        for e in sorted(executions, key=lambda x: int(x["id"])):
            err = e.get("error") or {}
            w.writerow([e["id"], workflows.get(e["workflowId"], e["workflowId"]), e["status"], e.get("mode", ""),
                        e["startedAt"], e.get("stoppedAt") or "", e.get("release_id") or "",
                        " — ".join(x for x in (err.get("message"), err.get("description")) if x)])


def compute(raw, now=None):
    """All dashboard metrics from collect() output; now is the end of the period (default: time of collection)."""
    rows, workflows, executions = raw["rows"], raw["workflows"], raw["executions"]
    now = now or raw["now"]
    events = defaultdict(list)
    for e in rows["events"]:
        events[e["release_id"]].append(e)
    for lst in events.values():
        lst.sort(key=lambda e: e["id"])
    costs = defaultdict(list)
    for c in rows["costs"]:
        costs[c["release_id"]].append(c)
    stats = {s["release_id"]: s for s in rows["stats"]}
    packages = {}
    for v in rows["versions"]:
        if v["kind"] == "package" and v["approved"]:
            if v["release_id"] not in packages or v["version"] > packages[v["release_id"]]["version"]:
                packages[v["release_id"]] = v

    incidents = []
    releases = []
    for r in sorted(rows["releases"], key=lambda x: x["id"]):
        rid, ev = r["id"], events[r["id"]]
        test = r["wishes"] == "SMOKE TEST"
        started, published = ts(r["started_at"]), ts(r["published_at"])
        names = [e["event"] for e in ev]
        # the release waits for the author from a "ready for approval" event until the author's decision
        author_s, wait_from = 0.0, None
        for e in ev:
            name, t = e["event"], ts(e["createdAt"])
            if name.startswith("Проверка фактов") or re.match(r"Сценарий v\d+ готов", name) or name == "Пакет на согласовании":
                wait_from = t
            elif wait_from and (name in ("Автор подтвердил тезис", "Пакет утверждён автором", "Пакет возвращён с замечаниями",
                                         "Выпуск остановлен") or re.match(r"Сценарий v\d+ утверждён", name)):
                author_s += (t - wait_from).total_seconds()
                wait_from = None
        open_wait_h = round((now - wait_from).total_seconds() / 3600, 1) if wait_from and not r["closed_at"] else None
        cycle_min = round((published - started).total_seconds() / 60, 1) if published and started else None
        by_group = {g: 0.0 for g, _ in COST_GROUPS}
        for c in costs[rid]:
            key = c["item"].split(" · ")[0]
            for g, prefixes in COST_GROUPS:
                if key.startswith(prefixes):
                    by_group[g] += c["usd"]
                    break
        assemblies = [n for n in names if n.startswith("Сборка:")]
        pkg = json.loads(packages[rid]["content"]) if rid in packages else {}
        s = stats.get(rid)
        if published:
            outcome = "Опубликован"
        elif r["status"] == "Остановлен":
            outcome = "Остановлен"
        elif r["status"].startswith("Приостановлен"):
            outcome = "Приостановлен"
        else:
            outcome = "Ждёт автора"
        releases.append({
            "id": rid, "topic": r["topic"], "test": test, "status": r["status"], "outcome": outcome,
            "started": local(started), "published": local(published),
            "funnel": {"script": any(re.match(r"Сценарий v\d+ готов", n) for n in names),
                       "production": "Запуск генерации" in names, "package": "Пакет на согласовании" in names,
                       "published": bool(published), "stats": bool(s)},
            "cycle_min": cycle_min,
            "author_min": round(author_s / 60, 1) if published else None,
            "agent_min": round(cycle_min - author_s / 60, 1) if cycle_min is not None else None,
            "open_wait_h": open_wait_h,
            "cost_usd": round(sum(c["usd"] for c in costs[rid]), 3),
            "cost_by_group": {g: round(v, 4) for g, v in by_group.items()},
            "qc_first_pass": assemblies[0] == "Сборка: контроль пройден" if assemblies else None,
            "revisions": names.count("Пакет возвращён с замечаниями") + max((r["script_version"] or 1) - 1, 0)
                         + max(sum(n.startswith("Проверка фактов") for n in names) - 1, 0),
            "duration_s": pkg.get("duration_s"),
            "stats": {"age_h": s["age_h"], "views": s["views"], "likes": s["likes"], "comments": s["comments"],
                      "privacy": s["privacy"],
                      "on_time": STATS_WINDOW_H[0] <= s["age_h"] <= STATS_WINDOW_H[1]} if s and not test else None,
            "youtube_url": r["youtube_url"], "published_at": r["published_at"],
        })
        if s and not test and not STATS_WINDOW_H[0] <= s["age_h"] <= STATS_WINDOW_H[1]:
            incidents.append({"t": ts(s["createdAt"]), "release": rid, "stage": "7. Статистика",
                              "what": f"Замер статистики опоздал: снят через {s['age_h']} ч вместо 48",
                              "cause": "Почасовой запуск пропущен: n8n на ноутбуке, он спал в момент «48 ч»",
                              "detected": "таблица stats (age_h) + пропуски в запусках ⑧",
                              "human": False, "class": "Замер статистики опоздал"})

    # failures of the agent: workflow executions, generation jobs and release-level events
    for e in rows["events"]:
        name = e["event"]
        if re.search(r"не удалась|неподтверждённые|Выпуск остановлен|дефекты", name):
            rel = next((x for x in releases if x["id"] == e["release_id"]), {"test": False})
            detail = e["details"] or ""
            cause, cls = detail, error_class(detail + " " + name)
            if name.startswith("Проверка фактов"):
                # the fact check counts a claim it could not check as unsupported; the run log shows why
                cause = "Одно утверждение не проверено: запрос фактчека отклонён OpenRouter (кредиты)"
                cls = "Нет кредитов OpenRouter"
            elif name == "Выпуск остановлен":
                failed_job = next((j for j in rows["jobs"] if j["release_id"] == e["release_id"]
                                   and j["status"] in ("failed", "cancelled")), None)
                if failed_job:
                    cause = f"Автор остановил выпуск после сбоя задачи «{failed_job['kind']}»"
                    cls = error_class(failed_job["error"])
            incidents.append({"t": ts(e["createdAt"]), "release": e["release_id"], "stage": e["stage"] or "4. Производство",
                              "what": name, "cause": cause or "—", "detected": "журнал events",
                              "human": True, "class": cls, "test": rel["test"]})
    for j in rows["jobs"]:
        if j["status"] in ("failed", "cancelled") or (j["attempts"] or 0) > 1:
            incidents.append({"t": ts(j["updatedAt"] or j["createdAt"]), "release": j["release_id"],
                              "stage": "4. Производство",
                              "what": f"Задача «{j['kind']}» сцены {j['idx']}: {j['status']}, попыток {j['attempts']}",
                              "cause": clean_error(j["error"] or "повтор после сбоя сервиса")[:220],
                              "detected": "таблица jobs (status, attempts, error)",
                              "human": j["status"] != "done",
                              "class": error_class(j["error"]) if j["error"] else "Сбой сервиса, помог повтор"})
    for e in executions:
        if e["status"] in ("error", "crashed"):
            err = e.get("error") or {}
            incidents.append({"t": ts(e["startedAt"]), "release": e.get("release_id"), "stage": workflows.get(e["workflowId"], ""),
                              "what": f"Запуск #{e['id']} завершился ошибкой",
                              "cause": clean_error(err.get("description") or err.get("message"))[:220],
                              "detected": "n8n Executions (status = error)", "human": False,
                              "class": error_class((err.get("message") or "") + (err.get("description") or ""))})
    test_ids = {r["id"] for r in releases if r["test"]}
    for i in incidents:
        i["test"] = i.get("test") or i["release"] in test_ids
    incidents.sort(key=lambda i: i["t"])

    # scheduler coverage: the hourly ⑧ workflow should run every hour
    stat_runs = sorted(ts(e["startedAt"]) for e in executions if workflows.get(e["workflowId"], "").startswith("⑧"))
    hours = {}
    if stat_runs:
        h = stat_runs[0].replace(minute=0, second=0, microsecond=0)
        ran = {t.replace(minute=0, second=0, microsecond=0) for t in stat_runs}
        while h <= now:
            hours[h] = h in ran
            h += dt.timedelta(hours=1)
    gaps, start = [], None
    for h, ok in list(hours.items()) + [(None, True)]:
        if not ok and start is None:
            start = h
        elif ok and start is not None:
            gaps.append({"from": local(start), "hours": int((h - start).total_seconds() // 3600) if h else None})
            start = None

    # executions by workflow (waiting = paused for the author, not a failure)
    ex_by_wf = defaultdict(Counter)
    for e in executions:
        ex_by_wf[workflows.get(e["workflowId"], e["workflowId"])][e["status"]] += 1
    finished = sum(c["success"] + c["error"] + c["crashed"] for c in ex_by_wf.values())
    failed = sum(c["error"] + c["crashed"] for c in ex_by_wf.values())

    jobs = [j for j in rows["jobs"] if j["release_id"] not in test_ids]
    job_kinds = defaultdict(Counter)
    for j in jobs:
        state = "failed" if j["status"] in ("failed", "cancelled") else ("retried" if (j["attempts"] or 0) > 1 else "ok")
        job_kinds[j["kind"]][state] += 1

    real = [r for r in releases if not r["test"]]
    published = [r for r in real if r["outcome"] == "Опубликован"]
    with_stats = [r for r in published if r["stats"]]
    median = lambda xs: round(statistics.median(xs), 2) if xs else None
    real_incidents = [i for i in incidents if not i["test"]]
    intervened = {i["release"] for i in real_incidents if i["human"] and i["release"]}

    kpi = {
        "publish_rate": {"value": len(published) / len(real) if real else None, "num": len(published), "den": len(real)},
        "cycle_min": {"value": median([r["cycle_min"] for r in published]), "n": len(published)},
        "author_min": {"value": median([r["author_min"] for r in published]), "n": len(published)},
        "cost_usd": {"value": median([r["cost_usd"] for r in published]), "n": len(published),
                     "all_spent": round(sum(r["cost_usd"] for r in real), 2),
                     "spent_on_failed": round(sum(r["cost_usd"] for r in real if r["outcome"] != "Опубликован"), 2)},
        "qc_first_pass": {"value": (sum(r["qc_first_pass"] is True for r in real)
                                    / max(sum(r["qc_first_pass"] is not None for r in real), 1)),
                          "num": sum(r["qc_first_pass"] is True for r in real),
                          "den": sum(r["qc_first_pass"] is not None for r in real)},
        "revisions": {"value": median([r["revisions"] for r in published]), "n": len(published)},
        "format_ok": {"value": (sum(1 for r in published if r["duration_s"] and r["duration_s"] <= 45) / len(published))
                      if published else None, "num": sum(1 for r in published if r["duration_s"] and r["duration_s"] <= 45),
                      "den": len(published)},
        "stats_on_time": {"value": (sum(r["stats"]["on_time"] for r in with_stats) / len(with_stats)) if with_stats else None,
                          "num": sum(r["stats"]["on_time"] for r in with_stats), "den": len(with_stats)},
        "views_48h": {"value": median([r["stats"]["views"] for r in with_stats]), "n": len(with_stats)},
        "exec_error_rate": {"value": failed / finished if finished else None, "num": failed, "den": finished},
        "job_fail_rate": {"value": sum(c["failed"] for c in job_kinds.values()) / len(jobs) if jobs else None,
                          "num": sum(c["failed"] for c in job_kinds.values()), "den": len(jobs),
                          "retried": sum(c["retried"] for c in job_kinds.values())},
        "schedule_coverage": {"value": sum(hours.values()) / len(hours) if hours else None,
                              "num": sum(hours.values()), "den": len(hours)},
        "intervention_rate": {"value": len(intervened) / len(real) if real else None, "num": len(intervened),
                              "den": len(real)},
    }

    data = {
        "generated_at": local(now), "generated_at_iso": now.isoformat(), "tz": "Asia/Bangkok (UTC+7)",
        "period": {"from": local(min((ts(r["started_at"]) for r in rows["releases"] if r["started_at"]), default=None)),
                   "to": local(now)},
        "baseline": BASELINE, "targets": TARGETS, "stats_window_h": STATS_WINDOW_H, "kpi": kpi,
        "releases": releases,
        "cost_groups": [g for g, _ in COST_GROUPS],
        "executions": sorted([{"workflow": wf, "success": c["success"], "error": c["error"] + c["crashed"],
                               "waiting": c["waiting"]} for wf, c in ex_by_wf.items()], key=lambda x: x["workflow"]),
        "jobs": {k: dict(c) for k, c in sorted(job_kinds.items())},
        "schedule": {"hours": [{"h": local(h), "ok": ok} for h, ok in hours.items()], "gaps": gaps},
        # one failure can show up in several logs (event, job, execution): count it once per release
        "error_classes": Counter(c for c, _ in {(i["class"], i["release"]) for i in real_incidents}).most_common(),
        "incidents": [dict(i, t=local(i["t"])) for i in incidents],
    }
    return data


def main():
    raw = collect()
    write_raw(raw)
    data = compute(raw)
    # the incident log of the dashboard, to check it against the raw logs
    cols = ["t", "release", "test", "stage", "what", "cause", "class", "detected", "human"]
    with open(os.path.join(ROOT, "docs", "data", "incidents.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for i in data["incidents"]:
            w.writerow([i.get(c, "") for c in cols])
    with open(os.path.join(ROOT, "docs", "data.js"), "w", encoding="utf-8") as fh:
        fh.write("window.DASHBOARD_DATA = " + json.dumps(data, ensure_ascii=False, indent=1) + ";\n")
    print(f"exported {len(data['releases'])} releases, {len(data['incidents'])} incidents, "
          f"{len(raw['executions'])} executions -> docs/data.js")
    for k, v in data["kpi"].items():
        print(f"  {k:18} {v}")


if __name__ == "__main__":
    main()
