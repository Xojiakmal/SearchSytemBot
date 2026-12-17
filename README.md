# SearchingSystem — video qidirish va kesish tizimi

Foydalanuvchi **yo'nalish** (masalan, *ustachilik*, *lifehack*, *santexnika*) yoki video havolasini yuboradi.
Tizim butun internetdagi video platformalardan (YouTube, Bilibili, Dailymotion, PeerTube, ixtiyoriy Niconico)
**istalgan tilda** (o'zbek, ingliz, rus, turk, yapon, xitoy, nemis, koreys, ispan) sifatli videolarni topadi,
saralaydi va so'ralgan qismini kesib, tayyor faylni yuboradi. Maqsad: **99% avtomatlashtirish**.

```
Telegram bot ─┐                         ┌─ worker-search ── yt-dlp qidiruv + Dailymotion/PeerTube API
Web panel ────┼─ FastAPI ── Redis ──────┤                    (9 til × 4 platforma, saralash)
REST API ─────┘   (navbat: Celery)      └─ worker-media ─── yt-dlp (faqat kerakli bo'lak) + FFmpeg kesish
                     │                                  │
                PostgreSQL (metama'lumot,          data/clips/ → Telegram'ga yuborish
                vazifalar, hodisalar)               + yuklab olish havolasi (/files/<token>)
                SQLite (yo'nalishlar katalogi)
         beat: katalog bo'yicha avtomatik yig'ish, fayllarni tozalash, tizim snapshot'lari
```

## Imkoniyatlar

| Talab | Qanday bajarilgan |
|---|---|
| Havola + vaqt oralig'i bo'yicha kesish | `https://youtu.be/… 1:20-2:35, 5:00-5:30` — bir xabarda bir nechta oraliq. Formatlar: `90`, `1:30`, `1:02:03`, `1m30s`, `1:20 dan 2:35 gacha`, `5:00-oxiri` |
| Havola va parametrlarni tekshirish | URL formati, ichki/lokal tarmoq manzillari taqiqlangan (SSRF himoyasi), vaqt oralig'i va davomiyligi tekshiriladi, video davomiyligidan chiqmasligi tekshiriladi |
| Avtomatik yuklash va kesish | yt-dlp **faqat kerakli bo'lakni** yuklaydi, FFmpeg kadrgacha aniq kesadi (H.264/AAC MP4). Xato bo'lsa — to'liq yuklab kesishga avtomatik o'tadi |
| Faylni yuborish + havola | Telegram'ga video sifatida (50 MB dan katta bo'lsa siqilgan nusxa), har doim `/files/<token>` havolasi (24 soat amal qiladi) |
| Yo'nalish bo'yicha qidiruv | Katalogdagi kalit so'zlar (9 tilda) + Claude yoki tarjimon orqali ko'p tilli so'rovlar → parallel qidiruv → mosligi, ko'rishlar, layklar, davomiylik, sifat, yangiligi bo'yicha saralash |
| Konkurentlik | Celery navbatlari (`search`, `media`), har bir worker'ni alohida masshtablash mumkin (`--scale worker-media=3`) |
| Bloklashga qarshi | Proksilar aylanmasi (xato bergan proksi vaqtincha chetlatiladi), User-Agent almashtirish, qayta urinishlar (exponential backoff), cookies fayli |
| Tushunarli xatolar | 20+ xato turi o'zbekcha xabar bilan: video o'chirilgan, yopiq, yosh cheklovi, hududiy blok, jonli efir, juda uzun va h.k. |
| Loglash | `data/logs/<komponent>.log`, `.errors.log`, `.jobs.log` (JSON hodisalar: yuklash, kesish, xato) + bazadagi `events` jadvali |
| Monitoring | `/admin` panel, `/health`, Prometheus `/metrics`, CPU/RAM/disk tarixi, navbatlar va worker'lar holati |

## Tezkor boshlash (Docker)

```bash
cp .env.example .env          # BOT_TOKEN, ADMIN_TOKEN, PUBLIC_BASE_URL ni to'ldiring
docker compose up -d --build
docker compose ps
```

* Veb-panel (foydalanuvchilar uchun): `http://localhost:8000/`
* Admin panel: `http://localhost:8000/admin#token=<ADMIN_TOKEN>`
* API hujjatlari (Swagger): `http://localhost:8000/docs`
* Masshtablash: `docker compose up -d --scale worker-media=3`
* Loglar: `docker compose logs -f worker-media` yoki `appdata` volume ichidagi `logs/`

> **`.env` qoidalari:** izohni qiymat bilan bitta qatorga yozmang (`ADMIN_IDS=   # izoh`) — docker compose
> bo'sh qiymatdan keyingi izohni qiymatning o'zi deb o'qiydi. Izohlar faqat alohida qatorda.
>
> **Yuklab olish havolalari:** `PUBLIC_BASE_URL=http://localhost:8000` bo'lsa, havola faqat shu kompyuterda
> ochiladi va Telegram'da tugma emas, nusxalanadigan matn bo'lib keladi (Telegram `localhost` URL-tugmalarini
> rad etadi). Boshqa qurilmalar uchun serverning ommaviy manzilini (masalan `https://clips.example.com`) yozing.

**Katta fayllar:** oddiy Telegram Bot API 50 MB gacha fayl qabul qiladi. 2 GB gacha yuborish uchun lokal
Bot API serverni yoqing: `.env` ga `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` (my.telegram.org),
`TELEGRAM_API_BASE=http://telegram-bot-api:8081`, `TELEGRAM_UPLOAD_LIMIT_MB=1900` va
`docker compose --profile local-bot-api up -d`.

## Lokal ishga tushirish (Docker'siz)

Talablar: Python 3.12 + [uv](https://docs.astral.sh/uv/), FFmpeg, Node.js ≥ 22, Redis, PostgreSQL.

```bash
uv sync
cp .env.example .env   # DATABASE_URL va REDIS_URL ni lokal serverlarga moslang

uv run uvicorn app.api.main:app --port 8000                                   # API + panel
uv run celery -A app.worker.celery_app worker -Q search,media,celery -c 4     # worker
uv run celery -A app.worker.celery_app beat                                  # rejalashtiruvchi
uv run python -m app.bot.main                                                # Telegram bot
```

Jadvallar va standart katalog birinchi ishga tushishda avtomatik yaratiladi.

## Veb-panel

`http://localhost:8000/` — Telegram'siz ishlatish uchun to'liq interfeys:

* **🔎 Mavzu bo'yicha qidirish** — mavzu yozing yoki katalogdan yo'nalish tanlang (ustachilik → santexnika, …);
  natijalar rasm, davomiylik, til, ko'rishlar, layklar va baho bilan chiqadi.
* Har bir natija ostida **✂️ Kesish** (vaqt oralig'ini kiritasiz) va **⬇️ To'liq yuklash**.
* **✂️ Havola bo'yicha kesish** — istalgan video havolasi + `1:20-2:35, 5:00-5:30`.
* **Mening fayllarim** — vazifalar holati jonli yangilanadi (navbatda → yuklanmoqda % → tayyor), tayyor bo'lgach
  **Yuklab olish** tugmasi. Ro'yxat brauzerda saqlanadi.
* To'g'ridan-to'g'ri havola: `http://localhost:8000/?q=payvandlash` — sahifa ochilishi bilan qidiradi.

## Telegram bot

| Xabar | Natija |
|---|---|
| `santexnika` (istalgan mavzu) | 9 tilda qidiradi, natijalarni sahifalab ko'rsatadi; har bir video ostida **✂️ Kesish** va **⬇️ To'liq** tugmalari |
| `https://youtu.be/… 1:20-2:35` | Shu oraliqni kesib yuboradi (bir nechta oraliq — vergul bilan) |
| `https://youtu.be/…` | "Kesish yoki to'liq yuklash?" deb so'raydi |
| `/catalog` | Yo'nalishlar katalogi (ustachilik → santexnika, elektrika, …) |
| `/myclips` | Oxirgi fayllar va yuklab olish havolalari |
| `/stats`, `/health`, `/ban <id>`, `/unban <id>` | Faqat adminlar (`ADMIN_IDS`) uchun |

Token bo'lmasa yoki noto'g'ri bo'lsa (Telegram 401), bot logga aniq sabab yozib, 0 kodi bilan chiqadi
(docker uni cheksiz qayta ishga tushirmaydi); tarmoq vaqtincha yo'q bo'lsa — 1 kodi bilan chiqib, qayta uriniladi.

Har bir vazifaning holati bitta xabarda jonli yangilanadi: navbatda → tekshirilmoqda → yuklanmoqda (%) →
kesilmoqda (%) → yuborilmoqda → ✅ tayyor fayl.

## REST API

`API_KEYS` o'rnatilgan bo'lsa, so'rovlarga `X-API-Key: <kalit>` sarlavhasi qo'shiladi. Admin endpointlar
`Authorization: Bearer <ADMIN_TOKEN>` talab qiladi.

```bash
# Mavzu bo'yicha qidiruv (asinxron) → natijalar
curl -X POST localhost:8000/api/search -H 'Content-Type: application/json' -d '{"topic":"payvandlash"}'
curl localhost:8000/api/search/<id>?limit=20

# Kesish (bir nechta oraliq) → holat → fayl
curl -X POST localhost:8000/api/clips -H 'Content-Type: application/json' \
     -d '{"url":"https://www.youtube.com/watch?v=…","ranges":"1:00-1:20, 10:05-10:15"}'
curl localhost:8000/api/jobs/<id>            # status, progress, download_url
curl -OJ localhost:8000/files/<token>

# To'liq video
curl -X POST localhost:8000/api/downloads -H 'Content-Type: application/json' -d '{"url":"…"}'
```

| Endpoint | Vazifasi |
|---|---|
| `POST /api/search`, `GET /api/search/{id}`, `GET /api/searches` | Qidiruv va natijalar (reja, platformalar statistikasi bilan) |
| `GET /api/library?direction=` | Indekslangan videolar kutubxonasi |
| `POST /api/clips`, `POST /api/downloads`, `GET /api/jobs[/{id}]` | Kesish / yuklash vazifalari |
| `GET /files/{token}` | Tayyor faylni yuklab olish (muddati tugasa 410) |
| `GET/POST /api/catalog`, `DELETE /api/catalog/{slug}`, `POST /api/catalog/{slug}/crawl` | Yo'nalishlar katalogi (qo'shish/o'chirish — admin) |
| `GET /health?workers=true`, `GET /metrics` | Holat tekshiruvi va Prometheus metrikalari |
| `GET /api/admin/stats\|events\|jobs\|searches`, `GET /admin` | Monitoring va boshqaruv paneli |

## Katalog va avtomatik yig'ish

Standart katalog: **ustachilik** (santexnika, elektrika, duradgorlik, payvandlash, kafel, avto-tamir, bo'yoqchilik),
**lifehack**, **pazandachilik**, **ta'lim**, **bog'dorchilik**, **sport** — har birida 9 tildagi kalit so'zlar.
Paneldan yangi yo'nalish qo'shish mumkin (`en: pottery; ja: 陶芸; zh: 陶艺`). Beat har 30 daqiqada muddati kelgan
yo'nalishlarni (standart: sutkada bir marta) avtomatik qidirib, kutubxonani to'ldiradi.

### Claude (ixtiyoriy)

Claude kaliti bo'lsa, har bir mavzu uchun tillar bo'yicha aniqroq qidiruv so'rovlari va kichik yo'nalishlar
tuziladi (`claude-opus-5-5`). Bo'lmasa, katalog kalit so'zlari + bepul tarjimon ishlatiladi.

```bash
ant auth login   # yoki ANTHROPIC_API_KEY o'rnating (Docker/serverda — faqat ANTHROPIC_API_KEY)
```

## Bloklashga qarshi sozlamalar

* `PROXIES=http://user:pass@ip:port,socks5://ip:port` yoki `PROXY_FILE` — har bir so'rov navbatdagi sog'lom
  proksidan o'tadi; `PROXY_FAIL_THRESHOLD` marta xato bergan proksi `PROXY_COOLDOWN_SECONDS` ga chetlatiladi
  (holat Redis'da — barcha worker'lar uchun umumiy).
* `ROTATE_USER_AGENT=true` — har bir urinishda boshqa brauzer User-Agent'i.
* `YTDLP_COOKIES_FILE` — "bot emasligingizni tasdiqlang" xatosi chiqsa, brauzerdan eksport qilingan cookies.

## Testlar

```bash
uv run pytest                                  # 122 ta test (internet talab qilinmaydi)
RUN_NETWORK_TESTS=1 uv run pytest -m network   # haqiqiy YouTube/Dailymotion qidiruv va kesish
```

## Tuzilma

```
app/
  config.py              sozlamalar (.env)
  core/                  validators, errors, ffmpeg, ytdlp_client, proxy, providers, ranking,
                         query_expander, search_service, media_service, requests_service,
                         notifier, presenter, monitoring, cache
  db/                    models (PostgreSQL), catalog (SQLite), repo, session
  worker/                celery_app (navbatlar, beat), tasks
  api/                   FastAPI ilova + static/index.html (veb-panel), static/admin.html
  bot/                   aiogram handlerlar, middleware
tests/                   pytest
```

> Tizimdan foydalanganda platformalar shartlari va mualliflik huquqiga rioya qiling.
