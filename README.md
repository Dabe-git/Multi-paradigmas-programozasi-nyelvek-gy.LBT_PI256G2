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

## Seed adatok

Minden adat **generált és kitalált**, nem valós céges adat.
A `seed/generate_seed.py` rögzített véletlenmaggal (`RANDOM_SEED = 42`) és rögzített
referencia-dátummal (2026-12-01) 30 eszközt és 80 jegyet hoz létre, így minden futás
ugyanazt a `seed/devices.csv` és `seed/tickets.csv` fájlt adja.

```bash
python seed/generate_seed.py
```
