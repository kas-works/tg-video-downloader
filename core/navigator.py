from copy import copy
from datetime import datetime
from hashlib import sha1
from os import chmod, listdir, remove, stat
from os.path import (
    abspath,
    basename,
    dirname,
    exists,
    isdir,
    isfile,
    join,
    relpath,
    splitext,
)
from re import sub
from stat import S_IWRITE
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import PatternFill

from core.layout import (
    LEGACY_INDEX_NAMES,
    META_NAME,
    NAV_NAME,
    PHOTO_DIR,
    POSTS_DIR,
    TEXTS_DIR,
    VIDEO_DIR,
)
from core.meta import load_last_run, load_meta, save_last_run, save_meta
from core.settings import data_dir
from core.tz import load_tz, to_local
from core.xlsx import DATE_FORMAT, save_protected, set_link

# Раскраска по дням: цвет меняется, когда меняется дата поста. Посты одного дня одного цвета.
# Цвета взяты с вашего скриншота (без решётки, формат RRGGBB).
BAND_FILLS = ("DAEEF3", "FDE9D9")  # обычный вид: голубой и персиковый
STRONG_FILLS = (
    "9DD2DF",
    "FACBA4",
)  # выделенная выборка: те же цвета, но насыщеннее (и жирный шрифт)
POSTS_COLUMNS = 11  # столбцы A-K на листе «Посты»
FILES_COLUMNS = 7  # столбцы A-G на листе «Файлы»

POSTS_HEADERS = [
    "id",
    "дата",
    "просмотры",
    "заголовок",
    "длина",
    "фото",
    "видео",
    "папка поста",
    "текст",
    "фото (ссылка)",
    "видео (ссылка)",
]
POSTS_WIDTHS = (10, 18, 12, 60, 8, 8, 8, 14, 14, 18, 18)
FILES_HEADERS = ["id поста", "дата", "заголовок", "тип", "№", "файл", "размер, МБ"]
FILES_WIDTHS = (10, 18, 60, 8, 6, 45, 12)


def number_key(name):
    stem = splitext(name)[0]
    return (0, int(stem)) if stem.isdigit() else (1, stem)


def scan_media(root, kind_dir):
    """{id поста: [пути к файлам]}. Одиночный файл лежит в папке типа, альбом в подпапке с номером поста."""
    base = join(root, kind_dir)
    result = {}
    if not isdir(base):
        return result

    for name in listdir(base):
        path = join(base, name)
        if isdir(path) and name.isdigit():
            files = [
                join(path, item)
                for item in sorted(listdir(path), key=number_key)
                if not item.endswith(".part")
            ]
            if files:
                result[int(name)] = files
        elif isfile(path) and not name.endswith(".part"):
            # Проверяем: либо обычный файл {id}.mp4, либо YouTube-файл {id}_YouTube видео....mp4
            stem = splitext(name)[0]
            if stem.isdigit():
                # Обычное видео: 4334.mp4
                result[int(stem)] = [path]
            elif "_" in stem and stem.split("_")[0].isdigit():
                # YouTube-видео: 4334_YouTube видео. Название.mp4
                post_id = int(stem.split("_")[0])
                if post_id not in result:
                    result[post_id] = []
                result[post_id].append(path)
    return result


def scan_texts(root):
    """{id поста: путь к .md}. Тексты лежат в «Текст постов»; .md в корне папки канала - старое расположение."""
    result = {}
    for folder in (
        join(root, TEXTS_DIR),
        root,
    ):  # «Текст постов» главнее, поэтому идёт первым
        if not isdir(folder):
            continue
        for name in listdir(folder):
            stem, ext = splitext(name)
            path = join(folder, name)
            if ext == ".md" and stem.isdigit() and isfile(path):
                result.setdefault(int(stem), path)
    return result


def known_posts(root):
    """Номера всех постов, которые уже есть в папке канала: по 0_meta.json и по файлам на диске."""
    ids = {int(key) for key in load_meta(join(root, META_NAME)) if str(key).isdigit()}
    return (
        ids
        | set(scan_media(root, PHOTO_DIR))
        | set(scan_media(root, VIDEO_DIR))
        | set(scan_texts(root))
    )


def entry_from_text(path):
    """Если у поста нет данных в 0_meta.json, заголовок берём из самого текста (даты в нём нет)."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    plain = sub(
                        r"\[([^\]]*)\]\([^)]*\)", r"\1", line
                    )  # [текст](ссылка) -> текст
                    plain = sub(r"[*_`~]+", "", plain).strip()  # убираем разметку
                    return {"title": plain[:100]}
    except OSError:
        pass
    return {}


def read_legacy_index(path):
    """Старый индекс (id, дата, просмотры, заголовок, фото, видео, длина) -> {id: {date, views, title, length}}."""
    entries = {}
    try:
        wb = load_workbook(path, read_only=True)
        ws = wb.active
        for row in ws.iter_rows(min_row=2, max_col=7, values_only=True):
            post_id, date, views, title = row[0], row[1], row[2], row[3]
            length = row[6] if len(row) > 6 else None
            if post_id is None:
                continue
            if isinstance(date, datetime):
                date = date.isoformat(timespec="minutes")
            elif isinstance(date, str):
                try:
                    date = datetime.strptime(date, "%Y-%m-%d %H:%M").isoformat(
                        timespec="minutes"
                    )
                except ValueError:
                    date = None
            entries[str(int(post_id))] = {
                "date": date,
                "views": views,
                "title": title,
                "length": length,
            }
        wb.close()
    except Exception:
        return {}
    return entries


def import_legacy(root, meta, rep):
    """Переносит данные из старых индексов в meta (ничего не затирая). Даты там тоже в UTC.
    Возвращает список найденных файлов."""
    found = []
    for name in LEGACY_INDEX_NAMES:
        path = join(root, name)
        if not exists(path):
            continue
        found.append(path)
        for key, entry in read_legacy_index(path).items():
            record = meta.setdefault(key, {})
            for field, value in entry.items():
                if value is not None:
                    record.setdefault(field, value)  # существующие значения не трогаем
    if found:
        rep.log(f"Данные из старого индекса перенесены в {META_NAME}.")
    return found


def remove_legacy(paths, rep):
    for path in paths:
        try:
            chmod(path, S_IWRITE)  # снимаем «только чтение»
            remove(path)
            rep.log(f"Старый файл {basename(path)} удалён.")
        except OSError as error:
            rep.log(f"Не удалось удалить {basename(path)}: {error}")


def to_row(entry, tz_name):
    """(дата в местном времени, просмотры, заголовок, длина) для одного поста."""
    try:
        date = to_local(datetime.fromisoformat(entry.get("date")), tz_name)
    except (TypeError, ValueError):
        date = None
    return date, entry.get("views"), entry.get("title"), entry.get("length")


def add_media_link(cell, files):
    """Один файл: ссылка на файл. Несколько: ссылка на папку альбома."""
    if not files:
        return
    if len(files) == 1:
        set_link(cell, files[0], basename(files[0]))
    else:
        set_link(cell, dirname(files[0]), f"{len(files)} шт.")


def solid(color):
    return PatternFill(fill_type="solid", start_color=color, end_color=color)


def paint(sheet, row, columns, fill, bold):
    """Заливка строки целиком: от столбца A до последнего столбца таблицы. Жирный шрифт сохраняет цвет ссылок."""
    for column in range(1, columns + 1):
        cell = sheet.cell(row, column)
        cell.fill = fill
        if bold:
            font = copy(cell.font)
            font.bold = True
            cell.font = font


def add_legend(workbook, last):
    """Пояснение к выделению: заметка на ячейке A1 каждого листа (всплывает при наведении)."""
    note = (
        f"Жирным шрифтом и насыщенным цветом выделены посты последней выборки: {last.get('scope', '')}. "
        f"Постов: {len(last.get('selected', []))}, из них уже были скачаны раньше: "
        f"{len(last.get('already', []))}. Это временный вид: после закрытия Excel "
        "навигатор снова будет обычным."
    )
    for sheet in workbook.worksheets:
        comment = Comment(note, "Amir Video Saver")
        comment.width, comment.height = 360, 140
        sheet["A1"].comment = comment


# ---------- сбор данных и сборка таблицы ----------


def collect(root, rep, tz_name):
    """Читает всё, что нужно для таблицы (один раз для обоих видов навигатора).
    В таблицу попадают все посты, которые есть в папке канала: по 0_meta.json и по файлам на диске."""
    if load_tz(tz_name) is None:
        rep.log(
            f"Часовой пояс {tz_name} не найден (установите пакет tzdata). "
            "Использую часовой пояс компьютера."
        )

    meta_path = join(root, META_NAME)
    meta = load_meta(meta_path)

    legacy = import_legacy(root, meta, rep)
    if legacy:
        save_meta(
            meta_path, meta
        )  # данные старого индекса теперь хранятся в 0_meta.json

    photos = scan_media(root, PHOTO_DIR)
    videos = scan_media(root, VIDEO_DIR)
    texts = scan_texts(root)
    in_meta = {int(key) for key in meta if str(key).isdigit()}
    post_ids = sorted(in_meta | set(photos) | set(videos) | set(texts))

    if not post_ids:
        rep.log("Навигатор: постов не найдено.")
        return None

    entries, from_files = {}, 0
    for post_id in post_ids:
        entry = meta.get(str(post_id))
        if not entry:
            # у поста нет данных в 0_meta.json: строка всё равно остаётся, заголовок берём из текста
            entry = entry_from_text(texts[post_id]) if post_id in texts else {}
            from_files += 1
        entries[post_id] = entry

    return SimpleNamespace(
        post_ids=post_ids,
        entries=entries,
        photos=photos,
        videos=videos,
        texts=texts,
        legacy=legacy,
        from_files=from_files,
    )


def render(root, data, tz_name, emphasized=frozenset(), deferred_youtube=None):
    """Собирает книгу Excel. Посты раскрашены по дням; посты из emphasized выделены жирным и насыщенным цветом.
    Возвращает (книга, число медиафайлов)."""
    base = [solid(color) for color in BAND_FILLS]
    strong = [solid(color) for color in STRONG_FILLS]

    wb = Workbook()
    posts_ws = wb.active
    posts_ws.title = "Посты"
    posts_ws.append(POSTS_HEADERS)
    files_ws = wb.create_sheet("Файлы")
    files_ws.append(FILES_HEADERS)

    band, current_day = (
        0,
        None,
    )  # band: 0 - голубой, 1 - персиковый; первый день всегда голубой
    total_files = 0

    # Создаем словарь ожидающих YouTube ссылок: {post_id: url}
    pending_yt = {}
    if deferred_youtube:
        for task in deferred_youtube:
            pending_yt[task["post_id"]] = task["url"]

    for post_id in data.post_ids:
        date, views, title, length = to_row(data.entries[post_id], tz_name)
        if date is not None:
            if current_day is not None and date.date() != current_day:
                band ^= 1  # наступил другой день: меняем цвет
            current_day = date.date()  # посты без даты остаются в цвете предыдущего дня

        bold = post_id in emphasized

        # Получаем медиа и наличие текста для текущего поста
        post_photos = data.photos.get(post_id, [])
        post_videos = data.videos.get(post_id, [])
        has_text = post_id in data.texts

        # === МАГИЯ ЗАГЛУШЕК ===
        # Если видео нет, но этот пост есть в списке ожидающих YouTube
        if not post_videos and post_id in pending_yt:
            # Мы создаем "фейковый" путь, который начнется с YOUTUBE_PENDING:
            post_videos = [f"YOUTUBE_PENDING:{pending_yt[post_id]}"]
        # ========================

        if not title or not str(title).strip():
            if not has_text:
                if len(post_photos) > 0 and len(post_videos) == 0:
                    title = "{фото, без текста}"
                elif len(post_videos) > 0 and len(post_photos) == 0:
                    title = "{видео, без текста}"
                elif len(post_photos) > 0 and len(post_videos) > 0:
                    title = "{фото и видео, без текста}"
                else:
                    title = "{пустой пост}"
        # ----------------------------------------------------

        fill = (strong if bold else base)[band]

        # Определяем, есть ли среди видео YouTube-файлы
        youtube_videos = [v for v in post_videos if "_YouTube видео." in basename(v)]
        regular_videos = [
            v for v in post_videos if "_YouTube видео." not in basename(v)
        ]

        # Для колонки "видео" (счетчик) учитываем все видео
        posts_ws.append(
            [post_id, date, views, title, length, len(post_photos), len(post_videos)]
        )
        row = posts_ws.max_row
        if date:
            posts_ws.cell(row, 2).number_format = DATE_FORMAT

        post_dir = join(root, POSTS_DIR, str(post_id))
        if isdir(post_dir):
            set_link(posts_ws.cell(row, 8), post_dir, "папка")
        if post_id in data.texts:
            set_link(posts_ws.cell(row, 9), data.texts[post_id], f"{post_id}.md")

        # Фото: обычная логика
        add_media_link(posts_ws.cell(row, 10), post_photos)

        # Видео: проверяем, является ли это нашей заглушкой
        if post_videos and post_videos[0].startswith("YOUTUBE_PENDING:"):
            # Заглушка для черновика навигатора (YouTube еще не скачан)
            url = post_videos[0].split(":", 1)[1]
            set_link(posts_ws.cell(row, 11), url, "🔗 YouTube (ожидает скачивания)")
        elif len(post_videos) > 1:
            # === НОВОЕ: Если видео больше одного, показываем "N шт." и ссылку на папку ===
            common_dir = dirname(post_videos[0])
            set_link(posts_ws.cell(row, 11), common_dir, f"{len(post_videos)} шт.")
        elif len(post_videos) == 1:
            # Одно видео - показываем ссылку на файл
            video_path = post_videos[0]
            if "_YouTube видео." in basename(video_path):
                set_link(posts_ws.cell(row, 11), video_path, "Видео из ютуба")
            else:
                set_link(posts_ws.cell(row, 11), video_path, basename(video_path))

        paint(posts_ws, row, POSTS_COLUMNS, fill, bold)

        # Лист "Файлы": добавляем все видео, но для YouTube пишем специальное название
        for kind, items in (("фото", post_photos), ("видео", post_videos)):
            for number, path in enumerate(items, start=1):
                # === ИСПРАВЛЕНИЕ: Пропускаем фейковые ссылки YouTube ===
                if str(path).startswith("YOUTUBE_PENDING:"):
                    continue  # Не добавляем несуществующий файл в таблицу "Файлы"
                # =========================================================

                size_mb = round(stat(path).st_size / 1024**2, 2)

                # Определяем отображаемое имя файла
                if kind == "видео" and "_YouTube видео." in basename(path):
                    display_name = "Видео из ютуба"
                else:
                    display_name = relpath(path, root)

                files_ws.append([post_id, date, title, kind, number, None, size_mb])
                file_row = files_ws.max_row
                if date:
                    files_ws.cell(file_row, 2).number_format = DATE_FORMAT
                set_link(files_ws.cell(file_row, 6), path, display_name)
                paint(files_ws, file_row, FILES_COLUMNS, fill, bold)
                total_files += 1

    for column, width in zip("ABCDEFGHIJK", POSTS_WIDTHS):
        posts_ws.column_dimensions[column].width = width
    for column, width in zip("ABCDEFG", FILES_WIDTHS):
        files_ws.column_dimensions[column].width = width
    for sheet, last_column in ((posts_ws, "K"), (files_ws, "G")):
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = f"A1:{last_column}{sheet.max_row}"
    return wb, total_files


# ---------- временный просмотр с выделением (кэш) ----------


def preview_dir(root):
    """Кэш программы: временные копии навигатора лежат не в папке канала, а рядом с настройками."""
    folder = data_dir() / "cache" / sha1(abspath(root).encode("utf-8")).hexdigest()[:12]
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def discard_preview(path):
    """Удаляет временный просмотр. True, если удалён (Excel его уже закрыл); False, если файл ещё открыт."""
    try:
        if exists(path):
            chmod(path, S_IWRITE)  # файл помечен «только чтение»
            remove(path)
        return True
    except OSError:
        return False  # Windows не даёт удалить файл, пока он открыт в Excel


def clean_previews(root):
    """Убирает старые временные просмотры, которые уже закрыты."""
    for path in preview_dir(root).glob("*.xlsx"):
        discard_preview(str(path))


def view_path(root):
    """Какой файл открыть по кнопке «Открыть навигатор».
    После скачивания выборки первый раз открывается временная копия с выделением. Пока Excel её не закрыл,
    повторное нажатие открывает ту же копию. Когда её закрыли, копия удаляется, и открывается обычный файл."""
    stable = join(root, NAV_NAME)
    last = load_last_run(root)
    preview = last.get("preview_file", "")
    state = last.get("preview", "")

    if state == "ready" and preview and exists(preview):
        last["preview"] = "opened"
        save_last_run(root, last)
        return preview

    if state == "opened" and preview and exists(preview):
        if not discard_preview(preview):
            return preview  # Excel ещё держит копию: открываем её же
    if state:
        last["preview"], last["preview_file"] = (
            "",
            "",
        )  # выделение показано, дальше обычный вид
        save_last_run(root, last)
    return stable


# ---------- главная функция ----------


def build_navigator(
    root, rep, tz_name, selected=None, date_range=None, deferred_youtube=None
):
    """Строит обычный навигатор 0_navigator.xlsx (раскраска по дням, без выделения).
    Если передан selected или date_range, дополнительно собирает временную
    копию с выделением для «Открыть навигатор». Возвращает (постов, файлов) или None."""
    data = collect(root, rep, tz_name)
    if data is None:
        return None

    wb, total_files = render(root, data, tz_name, deferred_youtube=deferred_youtube)
    try:
        save_protected(wb, join(root, NAV_NAME))
    except PermissionError:
        rep.log(f"Не удалось обновить {NAV_NAME}: закройте его в Excel и повторите.")
    else:
        extra = (
            f", без данных в {META_NAME}: {data.from_files}" if data.from_files else ""
        )
        rep.log(
            f"Навигатор: постов {len(data.post_ids)}, медиафайлов {total_files}{extra}, "
            f"время в поясе {tz_name} -> {NAV_NAME}"
        )
        remove_legacy(
            data.legacy, rep
        )  # старый индекс удаляем только после успешного сохранения

    # Если ничего не передано для выделения, завершаем
    if selected is None and date_range is None:
        return len(data.post_ids), total_files

    # Определяем, какие посты выделять
    if date_range is not None:
        # Выделяем ВСЕ посты, дата которых попадает в указанный период,
        # независимо от того, были они скачаны в этом запуске или раньше.
        emphasized = set()
        for post_id in data.post_ids:
            date, _, _, _ = to_row(data.entries[post_id], tz_name)
            if date is not None:
                if date_range.start <= date.date() <= date_range.end:
                    emphasized.add(post_id)
        scope_text = f"период {date_range.label()}"
    else:
        # Старая логика для режима "последние N постов"
        emphasized = set(selected) & set(data.post_ids) if selected else set()
        scope_text = f"последние {len(emphasized)} постов"

    last = load_last_run(root)
    clean_previews(root)
    last["preview"], last["preview_file"] = "", ""
    last["scope"] = scope_text  # Сохраняем описание для всплывающей подсказки в Excel

    # Выделять всё подряд бессмысленно: выборка должна быть частью таблицы
    if emphasized and len(emphasized) < len(data.post_ids):
        preview_wb, _ = render(
            root, data, tz_name, emphasized, deferred_youtube=deferred_youtube
        )
        add_legend(preview_wb, last)
        path = str(
            preview_dir(root) / f"0_navigator_{datetime.now():%Y%m%d-%H%M%S}.xlsx"
        )
        try:
            save_protected(preview_wb, path)
            last["preview"], last["preview_file"] = "ready", path
            rep.log(
                f"Выделение выборки ({len(emphasized)} из {len(data.post_ids)} постов) покажется "
                "один раз по кнопке «Открыть навигатор»; сам файл остаётся обычным."
            )
        except OSError as error:
            rep.log(f"Не удалось подготовить просмотр с выделением: {error}")

    save_last_run(root, last)
    return len(data.post_ids), total_files


def open_navigator_with_emphasis(root, rep, tz_name):
    """Создает временный preview-файл с выделением постов."""
    from os.path import basename

    rep.log("🔍 ОТЛАДКА: вызвана open_navigator_with_emphasis")

    last = load_last_run(root)
    emphasized_ids = last.get("emphasized_ids", [])
    scope_text = last.get("scope_text", "")

    rep.log(f"🔍 ОТЛАДКА: last_run содержит {len(emphasized_ids)} постов для выделения")
    rep.log(f"🔍 ОТЛАДКА: scope_text='{scope_text}'")

    if not emphasized_ids:
        rep.log("ℹ️ Нет постов для выделения — открываю обычный навигатор")
        return None

    data = collect(root, rep, tz_name)
    if data is None:
        rep.log("⚠️ Не удалось собрать данные для навигатора")
        return None

    rep.log(f"🔍 ОТЛАДКА: создаю preview с {len(emphasized_ids)} выделенными постами")

    # Создаем preview с выделением
    preview_wb, _ = render(root, data, tz_name, set(emphasized_ids))

    # Добавляем легенду
    add_legend(
        preview_wb, {"scope": scope_text, "selected": emphasized_ids, "already": []}
    )

    # Сохраняем с датой/временем в имени
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    preview_path = str(preview_dir(root) / f"0_navigator_{timestamp}.xlsx")

    try:
        save_protected(preview_wb, preview_path)
        rep.log(f"✅ Создан временный навигатор: {basename(preview_path)}")
        rep.log(f"   📍 Путь: {preview_path}")
        return preview_path
    except Exception as e:
        rep.log(f"⚠️ Не удалось создать preview: {e}")
        import traceback

        rep.log(f"🔍 ОТЛАДКА: {traceback.format_exc()}")
        return None
