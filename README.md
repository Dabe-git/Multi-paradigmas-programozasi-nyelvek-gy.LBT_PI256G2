# Multi-paradigmas-programozasi-nyelvek-gy.LBT_PI256G2
Beadandó – IT Asset & Repair Tracker

Céges eszközök (laptop, asztali gép, monitor, nyomtató, telefon) és javítási jegyeik
nyilvántartása. Az alkalmazás minden eszközre csereajánlást ad (**OK / MONITOR / REPLACE**)
a kora, a garanciája és a javítási előzményei alapján, egy saját gépen futó karbantartó
program pedig gondoskodik arról, hogy a felhős adatbázis lejárta előtt az adatok egy új
adatbázisba kerüljenek.

**Élő alkalmazás:**

- Frontend: https://dabe-it-asset-tracker.streamlit.app
- Backend API: https://tracker-api-onc1.onrender.com (dokumentáció: [/docs](https://tracker-api-onc1.onrender.com/docs))

A free csomag miatt a backend 15 perc tétlenség után elalszik; az első betöltés kb. egy
percig tarthat, utána egy frissítés után működik.

## Gyors indítás (minden egyben)

```bash
python3 -m venv venv
venv/bin/python -m pip install -r requirements.txt
./start.sh
```

A [start.sh](start.sh) elindítja a backendet (http://127.0.0.1:8000/docs), a frontendet
(http://localhost:8501) és – ha a `.env` fájlban van `RENDER_API_KEY` – a karbantartó
program ütemezőjét **csak ellenőrző módban** (cserét soha nem indít). Ha még nincs helyi
adatbázis, előbb betölti a seed adatokat. `Ctrl+C` mindhármat leállítja.

## Architektúra

```
 Böngésző ──► Streamlit frontend ──HTTP/JSON──► FastAPI backend ──SQLAlchemy──► PostgreSQL 16
              (Streamlit Cloud)                 (Render Web Service)            (Render, free)
                                                      ▲                              ▲
                                                      │ /admin/* (X-Admin-Token)     │ pg_dump / pg_restore
                                                      │                              │
                            Karbantartó program (saját gép) ──Render REST API────────┘
                            APScheduler + asyncio, helyi PostgreSQL 16 a mentés ellenőrzéséhez
```

| Mappa / fájl | Tartalom |
| --- | --- |
| [backend/](backend/) | FastAPI alkalmazás: `rules.py` (csereszabály), `services.py` (`DeviceService`), `models.py`, `schemas.py`, `db.py`, `config.py`, `maintenance_flag.py`, `logging_setup.py`, `main.py` |
| [frontend/](frontend/) | Streamlit: `app.py` (navigáció), `pages/` (4 oldal), `api_client.py`, `ui.py`, `charts.py` |
| [maintenance/](maintenance/) | Karbantartó program: `controller.py` (CLI + ütemező), `swap.py` (10 lépés), `backup.py`, `render_client.py`, `backend_client.py`, `state.py`, `config.py` |
| [scripts/](scripts/) | `init_db.py` (seed betöltés), `fake_render_api.py` (hamis Render API a helyi főpróbához) |
| [seed/](seed/) | `generate_seed.py`, `devices.csv`, `tickets.csv` |
| [tests/](tests/) | pytest tesztek (szabály, API, karbantartás) |
| [docs/](docs/) | Az éles adatbázis-csere naplója, sidecar fájlja és képernyőképei |
| [.github/workflows/tests.yml](.github/workflows/tests.yml) | CI: ruff + pytest |

## Használat

A frontend bal oldali menüjében négy oldal van:

| Oldal | Mit lehet csinálni |
| --- | --- |
| **Devices** | Eszközlista szűrőkkel (helyszín, típus, állapot, ítélet). Az ítélet jelvénnyel látszik (✅ OK / ⚠️ MONITOR / ⛔ REPLACE, ponttal). Egy sorra kattintva megnyílik az eszköz. |
| **Device detail** | Az eszköz adatai, az ítélet indoklása (melyik feltétel hány pontot adott), a jegyek listája. Új jegy nyitása (kategória + leírás), nyitott jegy lezárása. Jegy nyitásakor az eszköz `in_repair` lesz, az utolsó nyitott jegy lezárásakor újra `active`. |
| **Add device** | Új eszköz felvétele (`IT-0000` formátumú azonosító, típus, helyszín – új helyszín is beírható –, vásárlás és garancia dátuma). Hibás adatnál mezőnként kiírja a hibát. |
| **Dashboard** | Ítéletek száma összesen, ítéletek helyszínenként (halmozott oszlopdiagram), havonta nyitott jegyek (vonaldiagram), „Show data” táblázatos nézet. Egy múltbeli „as of” dátummal megnézhető, mi volt akkor az állapot. |

Ha karbantartás alatt valaki írni próbál, ezt az üzenetet kapja:
„Maintenance in progress, read-only”. Ha a backend nem érhető el:
„Backend unreachable, it may be waking up (Render free tier), retry in ~1 min”.

## A csereszabály

A [backend/rules.py](backend/rules.py) tiszta függvényei számolják, minden lekérdezéskor
(az eredményt nem tároljuk, így mindig a mai – vagy a megadott `as_of` – dátumhoz igaz).

| Feltétel | Pont |
| --- | --- |
| Kor ≥ 5 év | +2 |
| Kor ≥ 4 év (de < 5) | +1 |
| Lejárt garancia (`warranty_end < as_of`) | +1 |
| ≥ 3 jegy az utolsó 365 napban | +2 |
| Pontosan 2 jegy az utolsó 365 napban | +1 |
| ≥ 2 hardver (`battery`, `display`, `motherboard`) jegy az utolsó 365 napban | +1 |

**Ítélet:** 0–1 pont → OK, 2–3 pont → MONITOR, ≥ 4 pont → REPLACE.
A kor napokban / 365,25. A selejtezett (`retired`) eszközök nem kapnak ítéletet.
A küszöbök a `RuleConfig` osztályban vannak.

## API végpontok

| Metódus és útvonal | Leírás |
| --- | --- |
| `GET /devices` | Eszközlista ítélettel; szűrők: `location`, `type`, `status`, `verdict` |
| `POST /devices` | Új eszköz (201; hibás adat → 422, foglalt azonosító → 409) |
| `GET /devices/{id}` | Eszköz jegyekkel és indoklással (nincs → 404) |
| `POST /devices/{id}/tickets` | Jegy nyitása (selejtezett eszközre → 409) |
| `PATCH /tickets/{id}/close` | Jegy lezárása (már lezárt → 409) |
| `GET /stats/replacement` | Ítéletek száma helyszínenként |
| `GET /stats/tickets-per-month` | Havonta nyitott jegyek |
| `GET /health` | Állapot: adatbázis elérhető-e, karbantartás be van-e kapcsolva |
| `GET /admin/verify` | Sorok száma, árva jegyek, szabályeredmények (a karbantartó program ellenőrzéséhez) |
| `POST /admin/write-check` | Próbasor beírása és törlése (ID-sorozatok ellenőrzése) |
| `POST /admin/maintenance` | Írások befagyasztása / feloldása |

Az írási végpontok karbantartás alatt `503`-at adnak `Retry-After` fejléccel.
Az `/admin/*` végpontok `X-Admin-Token` fejlécet kérnek (hiányzik / rossz → 401).

## Programozási paradigmák

| Paradigma | Hol | Példák |
| --- | --- | --- |
| **Funkcionális** | [backend/rules.py](backend/rules.py) | Tiszta függvények, mellékhatás nélkül, megváltoztathatatlan adatokkal (`frozen` dataclass, tuple): `age_in_years`, `tickets_in_window`, `score_points`, `verdict_for_score`, `assess_device`. Ugyanarra a bemenetre mindig ugyanazt adják, ezért könnyű tesztelni. |
| | [frontend/charts.py](frontend/charts.py) | `verdicts_per_location`, `tickets_per_month`: adatból diagramot készítő függvények |
| | [maintenance/controller.py](maintenance/controller.py) | `decide_swap`: az ellenőrzés eredményéből és az időből dönt, I/O nélkül |
| **Objektumorientált** | [backend/services.py](backend/services.py) | `DeviceService`: az üzleti logika egy osztályban, az adatbázis-munkamenettel |
| | [backend/models.py](backend/models.py) | `Device`, `Ticket` ORM osztályok, `UTCDateTime` típus |
| | [maintenance/](maintenance/) | `RenderClient`, `BackendClient` (API kliensek), `SwapRun`, `ControllerState` (állapot), `ControllerLock` (zárolás) |
| | [frontend/api_client.py](frontend/api_client.py) | `ApiError` saját kivételosztály |
| **Procedurális** | [maintenance/swap.py](maintenance/swap.py) | `run_swap` sorban hívja a 10 lépés függvényét (`check_preconditions`, `freeze_writes`, `final_backup`, …, `unfreeze`) |
| | [scripts/init_db.py](scripts/init_db.py), [seed/generate_seed.py](seed/generate_seed.py) | Egyszerű, lépésről lépésre haladó szkriptek |
| **Aszinkron / eseményvezérelt** | [maintenance/controller.py](maintenance/controller.py) | `run_check`: a Render API-t és a backendet egyszerre kérdezi (`asyncio.gather`); `AsyncIOScheduler` időzítve hívja |

## Hibakezelés, naplózás, konfiguráció

- **Hibakezelés:** a `DeviceService` saját kivételeket dob (`NotFoundError`, `ConflictError`,
  `RuleInputError`), a `main.py` ezeket 404 / 409 / 422 válasszá alakítja. A frontend
  `ApiError`-ként kapja meg, és érthető üzenetet ír ki; hálózati hibánál nem omlik össze.
- **Naplózás:** a `logging` modul, közös beállítás a [backend/logging_setup.py](backend/logging_setup.py)
  fájlban. A `MaskingFormatter` minden naplósorból kitakarja a jelszavakat, tokeneket és
  API kulcsokat (`***`).
- **Konfiguráció:** `pydantic-settings`, környezeti változókból vagy `.env` fájlból
  (minta: [.env.example](.env.example)). Titok nem kerül a repositoryba.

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

9 tesztfüggvény, paraméterezéssel összesen 38 teszt. Egyik sem hív valódi felhőt: az API
tesztek ideiglenes SQLite adatbázist, a karbantartási tesztek hamis (mock) HTTP választ
használnak.

| Fájl | Tesztfüggvény | Mit ellenőriz |
| --- | --- | --- |
| [tests/test_rules.py](tests/test_rules.py) | `test_assess_device_cases` | 10 eset: OK / MONITOR / REPLACE, határesetek (pontosan 4 pont, pontosan 4 év, 5 naptári év = 4,999 év, garancia lejárata pont aznap, 365 napos jegy nem számít / 364 napos igen, nem UTC időzóna) |
| | `test_assess_device_rejects_invalid` | 4 hibás bemenet → `ValueError` |
| [tests/test_api.py](tests/test_api.py) | `test_api_ticket_flow` | Eszköz létrehozása → jegy nyitása (`in_repair`) → lezárása (`active`), statisztikák, karbantartás alatt 503 |
| | `test_api_error_responses` | 404, 409, 422, 401 válaszok |
| [tests/test_maintenance.py](tests/test_maintenance.py) | `test_maintenance_decisions` | 7 eset: elérhetetlen API / backend, üres tábla, hibás health → nincs csere |
| | `test_create_is_never_retried` | Az adatbázis-létrehozást timeout után sem próbálja újra vakon |
| | `test_swap_stops_on_bad_backup` | 3 féle sérült mentés → a csere leáll, mielőtt bármit törölne |
| | `test_create_step_after_interrupted_run` | Megszakadt futás folytatása: 0 / 1 / 2 talált adatbázis |
| | `test_swap_trigger_logic` | 8 eset: tervezett időpont, közelgő lejárat, már elvégzett kérés |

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

Az élő linkek a README elején vannak.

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
backendet egyszerre kérdezi (`asyncio.gather`, `httpx2` async kliens, 15 s timeout).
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

## Tervezési döntések

### 1. Jegyet csak lezárni lehet, törölni nem

- **Probléma:** a csereszabály az utolsó 365 nap jegyeit számolja. Ha egy jegyet törölni
  lehetne, egy eszköz ítélete utólag „megszépíthető” lenne, és a múltbeli dashboard sem
  lenne visszanézhető.
- **Alternatíva:** `DELETE /tickets/{id}` végpont.
- **Választás:** csak `PATCH /tickets/{id}/close`; az adatbázisban a jegy → eszköz
  idegen kulcs `RESTRICT`, így jegyes eszközt sem lehet törölni (csak `retired` állapotba tenni).
- **Elfogadott korlát:** egy tévesen felvett jegy is benne marad a pontozásban a 365 napos
  ablak végéig.

### 2. Írások befagyasztása: FastAPI dependency + admin végpont + környezeti változó

- **Probléma:** az adatbázis-csere alatt nem szabad írni, különben a mentés utáni
  változások elvesznek.
- **Alternatívák:** csak a frontendet letiltani (az API-t közvetlenül továbbra is lehetne
  hívni), vagy az adatbázist csak olvashatóra állítani (ekkor az írás nyers adatbázis-hibával
  bukna el, érthető üzenet és `Retry-After` nélkül).
- **Választás:** a `require_writable` dependency minden írási végponton `503`-at ad
  `Retry-After` fejléccel. Bekapcsolása azonnal a `POST /admin/maintenance` végponttal
  (memóriában), és tartósan a `MAINTENANCE_MODE=true` környezeti változóval, amely a
  backend újraindítása (deploy) után is érvényes marad.
- **Elfogadott korlát:** a memóriában tárolt jelző csak egy backend-példányra érvényes;
  a free csomagban egy példány fut, ezért ez elég.

### 3. A mentés helyi ellenőrzése a régi adatbázis törlése előtt

- **Probléma:** a free csomagban munkaterületenként csak egy Postgres lehet, ezért az új
  adatbázist csak a régi törlése **után** lehet létrehozni. Ha a mentés hibás, az adatok
  elvesznek.
- **Alternatívák:** fizetős csomag (két adatbázis egyszerre), vagy a mentésben vakon megbízni.
- **Választás:** a mentést előbb egy helyi PostgreSQL 16-ba töltjük vissza, és összevetjük
  az eredetivel (sorok, kapcsolatok, szabályeredmények, ID-sorozatok). A régi adatbázist
  csak siker és pontos ID-s jóváhagyás (`--approve`) után töröljük.
- **Elfogadott korlát:** a csere alatt néhány percig nincs adatbázis (az éles futásban kb.
  3 perc), az alkalmazás addig nem érhető el; a helyi gépen kell PostgreSQL 16.

## Források

- FastAPI: https://fastapi.tiangolo.com/
- SQLAlchemy 2: https://docs.sqlalchemy.org/en/20/
- Pydantic és pydantic-settings: https://docs.pydantic.dev/latest/
- psycopg 3: https://www.psycopg.org/psycopg3/docs/
- Streamlit (navigáció, `AppTest`): https://docs.streamlit.io/
- Streamlit Community Cloud: https://docs.streamlit.io/deploy/streamlit-community-cloud
- Altair: https://altair-viz.github.io/
- APScheduler 3: https://apscheduler.readthedocs.io/en/3.x/
- httpx2 / httpx: https://www.python-httpx.org/
- pytest: https://docs.pytest.org/
- Ruff: https://docs.astral.sh/ruff/
- GitHub Actions (Python): https://docs.github.com/en/actions/use-cases-and-examples/building-and-testing/building-and-testing-python
- Render REST API: https://api-docs.render.com/
- Render free csomag és Python verzió: https://render.com/docs/free, https://render.com/docs/python-version
- PostgreSQL `pg_dump` / `pg_restore`: https://www.postgresql.org/docs/16/app-pgdump.html, https://www.postgresql.org/docs/16/app-pgrestore.html

## AI használat

A projekt a Claude (Anthropic) mesterséges intelligenciával készült, a Claude Code
VS Code bővítményben.

- **Amit az AI csinált:** a terv alapján, mérföldkőről mérföldkőre megírta a kód nagy
  részét (backend, frontend, karbantartó program, seed generátor) és a README nagy részét. Lefuttatta az ellenőrzéseket (tesztek, ruff, helyi
  főpróba a hamis Render API-val), és segített, javasolt a felhős beállításokban.
- **Amit én csináltam:** meghatároztam a feladatokat és a sorrendjüket, döntöttem a nyitott
  kérdésekben, létrehoztam és beállítottam a GitHub, Render és Streamlit fiókokat és
  szolgáltatásokat, CI Workflow-t teszteket, betöltöttem a seed adatokat a felhőbe, minden git műveletet (commit,
  push, ágak, PR-ek) én végeztem, lefuttattam a CI demót és az éles adatbázis-cserét,
  és kipróbáltam a kész alkalmazást. A munka során végig supervise-oltam az AI-t és a kódot.

## Licenc

[MIT](LICENSE). A seed adatok kitaláltak; a felhasznált könyvtárak saját licencük alá tartoznak.
