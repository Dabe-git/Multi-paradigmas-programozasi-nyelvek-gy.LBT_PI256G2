# Multi-paradigmas-programozasi-nyelvek-gy.LBT_PI256G2
Beadando

## IT Asset & Repair Tracker

Céges eszközök és javítási jegyeik nyilvántartása, csereajánlással (OK / MONITOR / REPLACE).
A részletes terv: [PROJECT_PLAN.md](PROJECT_PLAN.md).

## Telepítés

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
```

## Backend futtatása (lokálisan)

```bash
cp .env.example .env              # majd írd át az ADMIN_TOKEN értékét
python -m scripts.init_db         # táblák + seed adatok (csak üres adatbázisba)
uvicorn backend.main:app --reload
```

Az API dokumentáció: http://127.0.0.1:8000/docs.
A `python -m scripts.init_db --reset` törli és újratölti az adatbázist.

## Frontend futtatása (lokálisan)

Egy második terminálban, miközben a backend fut:

```bash
streamlit run frontend/app.py
```

Alapból a `http://127.0.0.1:8000` backendet hívja. Más címhez másold a
`.streamlit/secrets.toml.example` fájlt `.streamlit/secrets.toml` néven, és írd át az
`API_BASE_URL` értékét.

## Tesztek és ellenőrzés

```bash
python -m pytest
ruff check .
ruff format --check .
```

### CI (GitHub Actions)

A [.github/workflows/tests.yml](.github/workflows/tests.yml) minden `push` és
`pull_request` eseményre lefut Ubuntu + Python 3.12 környezetben:
függőségek telepítése, `ruff` ellenőrzés, majd `python -m pytest`.
A tesztek SQLite-ot használnak, így nem kell adatbázis-szolgáltatás.

### Szándékos hiba → javítás

A `ci-demo` ágon (ez nincs Renderre kötve) a REPLACE küszöb `>= 4` helyett `> 4` lett,
majd a `ci-demo-2` ágon visszajavítottam. Egyik ág sem kerül a `main`-be.

| | Ág / PR | Futás | Eredmény |
| --- | --- | --- | --- |
| Hiba | `ci-demo` ([PR #1](https://github.com/Dabe-git/Multi-paradigmas-programozasi-nyelvek-gy.LBT_PI256G2/pull/1)) | [futás](https://github.com/Dabe-git/Multi-paradigmas-programozasi-nyelvek-gy.LBT_PI256G2/actions/runs/50138719927) | piros: a „Run tests” lépés bukik |
| Javítás | `ci-demo-2` ([PR #2](https://github.com/Dabe-git/Multi-paradigmas-programozasi-nyelvek-gy.LBT_PI256G2/pull/2)) | [futás](https://github.com/Dabe-git/Multi-paradigmas-programozasi-nyelvek-gy.LBT_PI256G2/actions/runs/50139221318) | zöld |

- **Tünet:** a `test_assess_device_cases[edge-score-exactly-4]` eset elbukik (REPLACE helyett MONITOR).
- **Ok:** a `verdict_for_score` függvényben `>=` helyett `>` szerepelt, így a pontosan 4 pontos eszköz nem kapott REPLACE-t.
- **Javítás:** a feltétel visszaállítása `score >= config.replace_min_score`-ra.
- **Eredmény:** minden teszt zöld.

## Felhő telepítés

**Élő alkalmazás:**

- Frontend: https://dabe-it-asset-tracker.streamlit.app
- Backend API: https://tracker-api-onc1.onrender.com (dokumentáció: [/docs](https://tracker-api-onc1.onrender.com/docs))

| Rész | Hol | Beállítás |
| --- | --- | --- |
| Adatbázis | Render Postgres (Free) | PostgreSQL 16, ugyanabban a régióban, mint a backend |
| Backend | Render Web Service (Free) | Build: `pip install -r requirements.txt` · Start: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT` · Health check: `/health` |
| Frontend | Streamlit Community Cloud | Fő fájl: `frontend/app.py` · Python 3.12 · Secret: `API_BASE_URL` |

A Render a Python verziót a [.python-version](.python-version) fájlból veszi (3.12, mint a CI).
Csak a `main` ág települ automatikusan; a `ci-demo` ág soha.

**Render környezeti változók (backend):** `DATABASE_URL` (az adatbázis *Internal* URL-je),
`ADMIN_TOKEN` (hosszú véletlen szöveg), `MAINTENANCE_MODE=false`.
A táblákat a backend induláskor létrehozza.

**Seed adatok betöltése a felhős adatbázisba** (egyszer, a saját gépről, az *External* URL-lel):

```bash
DATABASE_URL="<External Database URL>" python -m scripts.init_db
```

**A free csomag korlátai:**

- A backend 15 perc tétlenség után elalszik; az első kérés kb. 1 percig tarthat.
  Ilyenkor a frontend ezt írja ki: „Backend unreachable, it may be waking up…”.
- A free Postgres 30 nap után lejár; ezt kezeli a karbantartó program (M5).
- Munkaterületenként csak egy free Postgres lehet.

## Seed adatok

Minden adat **generált és kitalált**, nem valós céges adat.
A `seed/generate_seed.py` rögzített véletlenmaggal (`RANDOM_SEED = 42`) és rögzített
referencia-dátummal (2026-12-01) 30 eszközt és 80 jegyet hoz létre, így minden futás
ugyanazt a `seed/devices.csv` és `seed/tickets.csv` fájlt adja.

```bash
python seed/generate_seed.py
```
