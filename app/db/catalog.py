"""SQLite katalog: yo'nalishlar (masalan, "Ustachilik") va ularning sohalari (santexnika, elektrika...).

Har bir yo'nalishda turli tillardagi kalit so'zlar saqlanadi — tizim shu so'zlar bilan
butun internetdagi platformalardan videolarni qidiradi. Yo'nalishlarni admin panel yoki
API orqali qo'shish mumkin; `auto_crawl` yoqilganlari davriy ravishda avtomatik yig'iladi.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload

from app.db.session import catalog_session


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CatalogBase(DeclarativeBase):
    pass


class Direction(CatalogBase):
    __tablename__ = "directions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text)
    icon: Mapped[str | None] = mapped_column(String(8))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("directions.id", ondelete="CASCADE"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_crawl: Mapped[bool] = mapped_column(Boolean, default=True)
    crawl_interval_hours: Mapped[int] = mapped_column(Integer, default=24)
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    keywords: Mapped[list["DirectionKeyword"]] = relationship(
        back_populates="direction", cascade="all, delete-orphan", lazy="selectin"
    )

    def keywords_by_lang(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for k in self.keywords:
            out.setdefault(k.lang, []).append(k.text)
        return out

    def to_dict(self, with_children: list["Direction"] | None = None) -> dict:
        d = {
            "slug": self.slug,
            "name": self.name,
            "description": self.description,
            "icon": self.icon,
            "active": self.active,
            "auto_crawl": self.auto_crawl,
            "crawl_interval_hours": self.crawl_interval_hours,
            "last_crawled_at": self.last_crawled_at.isoformat() if self.last_crawled_at else None,
            "keywords": self.keywords_by_lang(),
        }
        if with_children is not None:
            d["children"] = [c.to_dict() for c in with_children]
        return d


class DirectionKeyword(CatalogBase):
    __tablename__ = "direction_keywords"
    __table_args__ = (UniqueConstraint("direction_id", "lang", "text", name="uq_kw"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    direction_id: Mapped[int] = mapped_column(ForeignKey("directions.id", ondelete="CASCADE"), index=True)
    lang: Mapped[str] = mapped_column(String(8))
    text: Mapped[str] = mapped_column(String(256))

    direction: Mapped[Direction] = relationship(back_populates="keywords")


# ------------------------------------------------------------------ boshlang'ich katalog
# (slug, nom, emoji, tavsif, {til: kalit so'z}, [sohalar...])
_L = ("uz", "en", "ru", "tr", "ja", "zh", "de", "ko", "es")


def _kw(*texts: str) -> dict[str, str]:
    return dict(zip(_L, texts))


DEFAULT_CATALOG = [
    ("ustachilik", "Ustachilik", "🛠", "Uy ta'miri va hunarmandchilik: santexnika, elektr, duradgorlik va boshqalar",
     _kw("ustachilik", "handyman skills DIY repair", "мастер на все руки ремонт своими руками", "usta tamir işleri",
         "DIY 修理 職人", "维修 手艺 教程", "Handwerker Tipps Reparatur", "집수리 DIY", "reparaciones caseras bricolaje"),
     [
         ("santexnika", "Santexnika", "🚰", _kw("santexnika ta'miri", "plumbing repair tutorial", "сантехника ремонт своими руками",
                                                 "tesisat tamiri", "水道 修理 方法", "水管 维修 教程", "Sanitär Reparatur Anleitung",
                                                 "배관 수리 방법", "reparación de fontanería")),
         ("elektrika", "Elektr montaj", "⚡", _kw("elektr montaj", "home electrical wiring tutorial", "электромонтаж своими руками",
                                                 "elektrik tesisatı nasıl yapılır", "電気工事 配線 方法", "家庭电路 布线 教程",
                                                 "Elektroinstallation Anleitung", "전기 배선 방법", "instalación eléctrica casera")),
         ("duradgorlik", "Duradgorlik", "🪚", _kw("duradgorlik", "woodworking techniques", "столярное дело для начинающих",
                                                   "ahşap işleri teknikleri", "木工 技術", "木工 技巧 教程", "Holzbearbeitung Techniken",
                                                   "목공 기술", "carpintería técnicas")),
         ("payvandlash", "Payvandlash", "🔥", _kw("payvandlash", "welding techniques for beginners", "сварка для начинающих",
                                                  "kaynak teknikleri", "溶接 やり方", "焊接 技巧 教学", "Schweißen lernen",
                                                  "용접 기술 배우기", "soldadura para principiantes")),
         ("kafel", "Kafel yotqizish", "🧱", _kw("kafel yotqizish", "how to lay tiles", "укладка плитки своими руками",
                                                "fayans döşeme", "タイル 貼り方", "瓷砖 铺贴 教程", "Fliesen verlegen Anleitung",
                                                "타일 시공 방법", "cómo colocar azulejos")),
         ("avto-tamir", "Avtomobil ta'miri", "🚗", _kw("avtomobil ta'miri", "car repair DIY", "ремонт авто своими руками",
                                                      "araba tamiri", "車 修理 DIY", "汽车 维修 教程", "Auto Reparatur selber machen",
                                                      "자동차 정비 DIY", "reparación de autos")),
         ("boyoqchilik", "Bo'yoqchilik", "🎨", _kw("devor bo'yash", "wall painting techniques", "покраска стен своими руками",
                                                  "duvar boyama teknikleri", "壁 塗装 方法", "墙面 刷漆 技巧", "Wände streichen Tipps",
                                                  "벽 페인트 칠하기", "pintar paredes técnicas")),
     ]),
    ("lifehack", "Layfxaklar", "💡", "Hayotni osonlashtiradigan foydali maslahatlar",
     _kw("layfxak", "life hacks", "лайфхаки", "hayat kolaylaştıran ipuçları", "ライフハック 裏技", "生活小妙招",
         "Lifehacks", "생활 꿀팁", "trucos para la vida"),
     [
         ("uy-lifehack", "Uy-ro'zg'or", "🏠", _kw("uy uchun layfxaklar", "home life hacks", "лайфхаки для дома",
                                                  "ev için pratik bilgiler", "家事 裏技", "家居 生活小妙招", "Haushalt Lifehacks",
                                                  "살림 꿀팁", "trucos para el hogar")),
         ("oshxona-lifehack", "Oshxona", "🍽", _kw("oshxona layfxaklari", "kitchen hacks", "кухонные лайфхаки",
                                                   "mutfak püf noktaları", "料理 裏技", "厨房 小妙招", "Küchen Tricks",
                                                   "주방 꿀팁", "trucos de cocina")),
         ("tozalash", "Tozalash", "🧽", _kw("tozalash sirlari", "cleaning hacks", "лайфхаки для уборки",
                                           "temizlik püf noktaları", "掃除 裏技", "清洁 小技巧", "Putz Tricks",
                                           "청소 꿀팁", "trucos de limpieza")),
         ("texno-lifehack", "Texnologiya", "📱", _kw("telefon sirlari", "smartphone tips and tricks", "лайфхаки для смартфона",
                                                    "telefon ipuçları", "スマホ 裏技", "手机 使用技巧", "Smartphone Tipps Tricks",
                                                    "스마트폰 꿀팁", "trucos para celular")),
     ]),
    ("pazandachilik", "Pazandachilik", "🍳", "Taomlar tayyorlash retseptlari, bosqichma-bosqich",
     _kw("taom retseptlari", "cooking recipes step by step", "рецепты пошагово", "yemek tarifleri",
         "料理 レシピ 作り方", "家常菜 做法", "Rezepte kochen Schritt für Schritt", "요리 레시피", "recetas de cocina paso a paso"),
     [
         ("milliy-taomlar", "Milliy taomlar", "🥘", _kw("o'zbek milliy taomlari", "uzbek cuisine recipes", "узбекская кухня рецепты",
                                                       "özbek mutfağı tarifleri", "ウズベク料理", "乌兹别克 美食 做法",
                                                       "usbekische Küche Rezepte", "우즈베키스탄 요리", "cocina uzbeka recetas")),
         ("shirinliklar", "Shirinliklar", "🍰", _kw("shirinlik retseptlari", "dessert recipes", "рецепты десертов",
                                                   "tatlı tarifleri", "スイーツ 作り方", "甜点 做法", "Dessert Rezepte",
                                                   "디저트 레시피", "recetas de postres")),
     ]),
    ("talim", "Ta'lim", "📚", "O'quv videolari: dasturlash, tillar, fanlar",
     _kw("o'quv videolari", "educational tutorials", "обучающие видео", "eğitim videoları", "講座 解説",
         "教学 视频 教程", "Lernvideos Tutorial", "강의 튜토리얼", "tutoriales educativos"),
     [
         ("dasturlash", "Dasturlash", "💻", _kw("dasturlash darslari", "programming tutorial for beginners", "программирование для начинающих",
                                               "programlama dersleri", "プログラミング 入門", "编程 入门 教程", "Programmieren lernen",
                                               "프로그래밍 강의", "programación para principiantes")),
         ("ingliz-tili", "Ingliz tili", "🇬🇧", _kw("ingliz tili darslari", "learn english lessons", "английский язык уроки",
                                                 "ingilizce dersleri", "英語 勉強法", "英语 学习 课程", "Englisch lernen",
                                                 "영어 공부", "aprender inglés")),
         ("matematika", "Matematika", "➗", _kw("matematika darslari", "math explained", "математика объяснение",
                                               "matematik konu anlatımı", "数学 解説", "数学 讲解", "Mathe erklärt",
                                               "수학 강의", "matemáticas explicación")),
     ]),
    ("bogdorchilik", "Bog'dorchilik", "🌱", "Bog', tomorqa va issiqxona ishlari",
     _kw("bog'dorchilik", "gardening tips", "садоводство советы", "bahçecilik ipuçları", "家庭菜園 育て方",
         "园艺 种植 技巧", "Garten Tipps", "텃밭 가꾸기", "consejos de jardinería"),
     [
         ("issiqxona", "Issiqxona", "🏡", _kw("issiqxona qurish", "greenhouse growing", "теплица выращивание",
                                             "sera yetiştiriciliği", "ビニールハウス 栽培", "温室 种植", "Gewächshaus Anbau",
                                             "비닐하우스 재배", "cultivo en invernadero")),
         ("mevali-daraxtlar", "Mevali daraxtlar", "🍎", _kw("daraxt payvandlash", "fruit tree grafting pruning", "прививка плодовых деревьев",
                                                          "meyve ağacı aşılama", "果樹 接ぎ木 剪定", "果树 嫁接 修剪",
                                                          "Obstbaum veredeln schneiden", "과일나무 접목", "injerto de árboles frutales")),
     ]),
    ("sport", "Sport va salomatlik", "🏋", "Mashqlar, sog'lom turmush tarzi",
     _kw("sport mashqlari", "home workout", "тренировка дома", "evde egzersiz", "自宅 筋トレ", "居家 健身",
         "Workout zu Hause", "홈트레이닝", "ejercicios en casa"),
     []),
]


def seed_default_catalog() -> int:
    """Katalog bo'sh bo'lsa, boshlang'ich yo'nalishlarni qo'shadi. Qo'shilganlar sonini qaytaradi."""
    added = 0
    with catalog_session() as s:
        if s.scalar(select(Direction.id).limit(1)) is not None:
            return 0
        for slug, name, icon, desc, kws, children in DEFAULT_CATALOG:
            parent = Direction(slug=slug, name=name, icon=icon, description=desc)
            parent.keywords = [DirectionKeyword(lang=lang, text=t) for lang, t in kws.items()]
            s.add(parent)
            s.flush()
            added += 1
            for cslug, cname, cicon, ckws in children:
                child = Direction(slug=cslug, name=cname, icon=cicon, parent_id=parent.id)
                child.keywords = [DirectionKeyword(lang=lang, text=t) for lang, t in ckws.items()]
                s.add(child)
                added += 1
    return added


# ------------------------------------------------------------------ so'rovlar
def list_directions(parent_slug: str | None = None, *, only_active: bool = True) -> list[Direction]:
    with catalog_session() as s:
        q = select(Direction).options(selectinload(Direction.keywords)).order_by(Direction.id)
        if parent_slug is None:
            q = q.where(Direction.parent_id.is_(None))
        else:
            parent = s.scalar(select(Direction).where(Direction.slug == parent_slug))
            if parent is None:
                return []
            q = q.where(Direction.parent_id == parent.id)
        if only_active:
            q = q.where(Direction.active.is_(True))
        return list(s.scalars(q))


def catalog_tree(only_active: bool = True) -> list[dict]:
    return [d.to_dict(with_children=list_directions(d.slug, only_active=only_active)) for d in list_directions(only_active=only_active)]


def get_direction(slug: str) -> Direction | None:
    with catalog_session() as s:
        return s.scalar(select(Direction).options(selectinload(Direction.keywords)).where(Direction.slug == slug))


def _norm(text: str) -> str:
    text = text.lower().replace("ʻ", "'").replace("ʼ", "'").replace("‘", "'").replace("’", "'")
    return re.sub(r"\s+", " ", text).strip()


def find_direction(topic: str) -> Direction | None:
    """Foydalanuvchi matni katalogdagi yo'nalishga mos kelsa, uni qaytaradi (nom/slug/kalit so'z bo'yicha)."""
    t = _norm(topic)
    if not t:
        return None
    with catalog_session() as s:
        dirs = list(s.scalars(select(Direction).options(selectinload(Direction.keywords)).where(Direction.active.is_(True))))
    best: tuple[int, Direction] | None = None
    for d in dirs:
        names = {_norm(d.name), _norm(d.slug).replace("-", " ")} | {_norm(k.text) for k in d.keywords}
        for n in names:
            if not n:
                continue
            if t == n:
                score = 100
            elif len(t) >= 4 and (t in n or n in t):
                score = 60 + min(len(n), 30)
            else:
                continue
            if best is None or score > best[0]:
                best = (score, d)
    return best[1] if best else None


def add_direction(
    slug: str,
    name: str,
    *,
    keywords: dict[str, list[str] | str] | None = None,
    parent_slug: str | None = None,
    description: str | None = None,
    icon: str | None = None,
    auto_crawl: bool = True,
    crawl_interval_hours: int = 24,
) -> Direction:
    slug = re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-")
    if not slug:
        raise ValueError("slug bo'sh bo'lmasligi kerak")
    with catalog_session() as s:
        if s.scalar(select(Direction.id).where(Direction.slug == slug)) is not None:
            raise ValueError(f"'{slug}' yo'nalishi allaqachon mavjud")
        parent_id = None
        if parent_slug:
            parent_id = s.scalar(select(Direction.id).where(Direction.slug == parent_slug))
            if parent_id is None:
                raise ValueError(f"Ota yo'nalish topilmadi: {parent_slug}")
        d = Direction(slug=slug, name=name, description=description, icon=icon, parent_id=parent_id,
                      auto_crawl=auto_crawl, crawl_interval_hours=crawl_interval_hours)
        kws = []
        for lang, texts in (keywords or {}).items():
            for t in ([texts] if isinstance(texts, str) else texts):
                if t and t.strip():
                    kws.append(DirectionKeyword(lang=lang.lower()[:8], text=t.strip()[:256]))
        if not any(k.lang == "uz" for k in kws):
            kws.append(DirectionKeyword(lang="uz", text=name))
        d.keywords = kws
        s.add(d)
        s.flush()
        s.refresh(d)
        _ = d.keywords
        return d


def delete_direction(slug: str) -> bool:
    with catalog_session() as s:
        d = s.scalar(select(Direction).where(Direction.slug == slug))
        if d is None:
            return False
        s.delete(d)
        return True


def set_direction_active(slug: str, active: bool) -> bool:
    with catalog_session() as s:
        d = s.scalar(select(Direction).where(Direction.slug == slug))
        if d is None:
            return False
        d.active = active
        return True


def directions_due_for_crawl(now: datetime | None = None) -> list[Direction]:
    now = now or _utcnow()
    with catalog_session() as s:
        dirs = list(s.scalars(
            select(Direction).options(selectinload(Direction.keywords))
            .where(Direction.active.is_(True), Direction.auto_crawl.is_(True))
        ))
    due = []
    for d in dirs:
        last = d.last_crawled_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last is None or now - last >= timedelta(hours=d.crawl_interval_hours):
            due.append(d)
    return due


def mark_crawled(slug: str, when: datetime | None = None) -> None:
    with catalog_session() as s:
        d = s.scalar(select(Direction).where(Direction.slug == slug))
        if d is not None:
            d.last_crawled_at = when or _utcnow()
