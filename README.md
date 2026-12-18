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

## Karbantartó program (maintenance controller)

A saját gépen futó `python -m maintenance.controller` időzítve ellenőrzi az adatbázist,
és jóváhagyás után mentést készít, újra létrehozza az adatbázist a Renderen, visszatölti
az adatokat, majd átállítja rá a backendet. Minden lépés naplózva van
(`maintenance/logs/run-<id>.log`, a jelszavak és tokenek `***`-gal kitakarva), és
állapotfájlba kerül (`maintenance/state/`), így egy megszakadt futás folytatható,
és semmit nem csinál kétszer.

### Előkészítés

```bash
brew install postgresql@16            # pg_dump, pg_restore + helyi szerver
brew services run postgresql@16       # helyi szerver a mentés ellenőrzéséhez
cp .env.example .env                  # RENDER_API_KEY, ADMIN_TOKEN kitöltése
python -m maintenance.controller info # kiírja a RENDER_*_ID értékeket a .env-hez
```

### Parancsok

| Parancs | Mit csinál |
| --- | --- |
| `info` | Munkaterületek, szolgáltatások, adatbázisok azonosítói |
| `check` | Egy ellenőrzés most, a döntéssel együtt |
| `run [--allow-swap ID]` | Ütemező (`CHECK_INTERVAL_MIN`); csere csak `--allow-swap` és pontos ID esetén |
| `swap --approve ID [--dry-run]` | Kézi csere; `--dry-run`: csak mentés + helyi ellenőrzés |
| `resume RUN_ID [--approve ID]` | Megszakadt futás folytatása |
| `recover --from-backup FILE --approve ID` | Ha a forrás már elérhetetlen: visszaállítás mentésből |
| `restore-local FILE` | Egy mentés próbavisszaállítása helyi adatbázisba |

Egy zárolófájl megakadályozza, hogy két ütemező vagy két csere fusson egyszerre.

### Az ütemezett ellenőrzés

`APScheduler` `AsyncIOScheduler`, `CHECK_INTERVAL_MIN` percenként. A Render API-t és a
backendet egyszerre kérdezi (`asyncio.gather`, `httpx` async kliens, 15 s timeout).
Csere akkor indul, ha elérkezett a `PLANNED_MAINTENANCE_AT` (UTC) időpont, vagy az
adatbázis `EXPIRY_WARN_DAYS` napon belül lejár, és ez a kérés még nincs kész.
Kapcsolódási hiba, üres tábla vagy hibás health check esetén **nincs** csere, csak napló.

### A csere lépései (`maintenance/swap.py`)

A free csomagban csak egy adatbázis lehet, ezért a mentést a régi törlése **előtt**
helyben ellenőrizzük.

1. **Előfeltételek:** érvényes API kulcs; a forrás adatbázis, a backend és a munkaterület
   azonosítója egyezik; a mentési mappa írható; a `pg_dump`/`pg_restore` verziója egyezik
   (16); az új adatbázis csomagja, régiója és verziója kifejezetten megadva.
2. **Írások befagyasztása:** `POST /admin/maintenance` és `MAINTENANCE_MODE=true`
   környezeti változó (újraindítás után is érvényes); próbaírás → 503.
3. **Végső mentés:** `pg_dump -Fc` a `backups/<run_id>_<forrás_id>_<UTC idő>.dump` fájlba,
   mellette `.json` (forrás ID, idő, sorok száma, SHA-256, szabályeredmények rögzített
   `as_of` dátummal, soronkénti ellenőrzőösszeg).
4. **Helyi ellenőrzés:** visszaállítás egy helyi próbaadatbázisba; sorok tartalma,
   kapcsolatok (minden jegy eszköze létezik), szabályeredmények és az ID-sorozatok
   (próbasor kap-e a maximumnál nagyobb ID-t) összevetése. Hiba esetén leáll, a régi
   adatbázis érintetlen.
5. **Régi törlése:** csak `--approve <pontosan az az ID>` esetén, majd megvárja, hogy eltűnjön.
6. **Új létrehozása:** az új ID **azonnal** az állapotfájlba kerül; megvárja, míg elérhető.
7. **Visszaállítás + ellenőrzés:** ugyanaz a függvény, mint a 4. lépésben, most az új adatbázison.
8. **Backend átállítása:** csak a `DATABASE_URL` változik, majd deploy és várakozás a `live` állapotig.
9. **Utóellenőrzés:** `GET /admin/verify` és `GET /devices/{id}` egyezik a mentéssel;
   `POST /admin/write-check` beír és töröl egy próbasort, miközben a normál írás 503.
10. **Befejezés:** új aktív ID mentése, `MAINTENANCE_MODE=false`, írások újra engedélyezve.

### Hibakezelés

| Helyzet | Viselkedés |
| --- | --- |
| 429 / 5xx / timeout | legfeljebb 3 újrapróbálás várakozással, utána leáll; az állapot megmarad |
| 401 / 403 / kvóta | azonnali leállás; csomagot soha nem vált |
| Timeout létrehozás közben | folytatáskor név alapján (run_id) megkeresi; pontosan egy → átveszi, több → leáll; vakon soha nem hoz létre újat |
| Sikertelen visszaállítás / utóellenőrzés | befagyasztva marad, a mentés és az állapot megmarad, leáll a folytatás parancsával; a régi URL-t soha nem írja vissza |
| Félbemaradt visszaállítás újrafuttatása | csak a saját, ebben a futásban létrehozott adatbázis tábláit törli, majd újratölt (nincs duplikáció) |
| A forrás már elérhetetlen | csak `recover --from-backup` jóváhagyással, a mentés korát naplózza |

### Helyi főpróba

A [scripts/fake_render_api.py](scripts/fake_render_api.py) egy hamis Render API: az
„adatbázisai” valódi adatbázisok a helyi PostgreSQL-en, a „deploy” pedig egy helyi
backendet indít újra. A free csomaghoz hasonlóan csak egy adatbázist enged.
Ezzel lefutott: `info`, `check`, `swap --dry-run`, majd egy éles csere, amelyben a
létrehozás szándékosan timeoutolt → a futás biztonságosan leállt (befagyasztva) →
`resume` átvette a már létrejött adatbázist (nem hozott létre másodikat) → mind a
10 lépés sikeres, 30 eszköz / 80 jegy egyezik, az írás újra működik.

### Éles futás a felhőben (2026-12-18)

Előtte `swap --dry-run` a valódi adatbázison (mentés + helyi ellenőrzés, változtatás nélkül),
majd az éles csere:

| | |
| --- | --- |
| Régi adatbázis | `dpg-dci3ktl9fdbs738t9lng-a` (törölve) |
| Új adatbázis | `dpg-dcii9r8n74is738dl4hg-a` (`tracker-db-20261218-121936`) |
| Időtartam | 4 perc 31 s (13:19:36 → 13:24:07, helyi idő) |
| Csak olvasható időszak | 13:19:38 → 13:24:07 |
| Adatbázis nélküli időszak | 13:19:56 → 13:22:52 (törlés → backend átállítva) |
| Ellenőrizve | 30 eszköz, 80 jegy, 0 árva jegy, azonos szabályeredmények, ID-sorozatok rendben |

- Napló (jelszavak kitakarva): [docs/swap-run-2026-12-18.log](docs/swap-run-2026-12-18.log)
- A mentés sidecar fájlja (SHA-256, sorok száma, szabályeredmények):
  [docs/swap-run-2026-12-18.sidecar.json](docs/swap-run-2026-12-18.sidecar.json)

Az új adatbázis a Renderen (elérhető, Free, PostgreSQL 16.16, lejárat 2027-01-17):

![Az új adatbázis a Render felületén](docs/render-after-swap.png)

Az alkalmazás a csere után: mind a 30 eszköz, változatlan ítéletekkel:

![A Devices oldal a csere után](docs/app-after-swap.png)

## Seed adatok

Minden adat **generált és kitalált**, nem valós céges adat.
A `seed/generate_seed.py` rögzített véletlenmaggal (`RANDOM_SEED = 42`) és rögzített
referencia-dátummal (2026-12-01) 30 eszközt és 80 jegyet hoz létre, így minden futás
ugyanazt a `seed/devices.csv` és `seed/tickets.csv` fájlt adja.

```bash
python seed/generate_seed.py
```
