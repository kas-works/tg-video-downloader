from datetime import datetime, date
from os import chmod, listdir, remove, stat
from os.path import basename, dirname, exists, isdir, isfile, join, relpath, splitext
from stat import S_IWRITE

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

# --- Подсветка: чередуем цвета только по дням, в которых реально есть посты ---
from datetime import date as date_cls

from core.layout import (
    LEGACY_INDEX_NAMES, META_NAME, NAV_NAME, PHOTO_DIR, POSTS_DIR, TEXTS_DIR, VIDEO_DIR,
)
from core.meta import load_meta, save_meta
from core.tz import load_tz, to_local
from core.xlsx import DATE_FORMAT, save_protected, set_link

POSTS_HEADERS = ["id", "дата", "просмотры", "заголовок", "длина", "фото", "видео",
                 "папка поста", "текст", "фото (ссылка)", "видео (ссылка)"]
POSTS_WIDTHS = (10, 18, 12, 60, 8, 8, 8, 14, 14, 18, 18)
FILES_HEADERS = ["id поста", "дата", "заголовок", "тип", "№", "файл", "размер, МБ"]
FILES_WIDTHS = (10, 18, 60, 8, 6, 45, 12)

# Цвета для подсветки периода (чередуются по дням)
COLOR_A = "DAEEF3"
COLOR_B = "FDE9D9"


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
        elif isfile(path) and not name.endswith(".part") and splitext(name)[0].isdigit():
            result[int(splitext(name)[0])] = [path]
    return result


def read_legacy_index(path):
    """Старый индекс (id, дата, просмотры, заголовок, фото, видео, длина) -> {id: {date, views, title, length}}."""
    entries = {}
    try:
        wb = load_workbook(path, read_only=True)
        ws = wb.active
        for row in ws.iter_rows(min_row=2, max_col=7, values_only=True):
            post_id, date_val, views, title = row[0], row[1], row[2], row[3]
            length = row[6] if len(row) > 6 else None
            if post_id is None:
                continue
            if isinstance(date_val, datetime):
                date_val = date_val.isoformat(timespec="minutes")
            elif isinstance(date_val, str):
                try:
                    date_val = datetime.strptime(date_val, "%Y-%m-%d %H:%M").isoformat(timespec="minutes")
                except ValueError:
                    date_val = None
            entries[str(int(post_id))] = {"date": date_val, "views": views, "title": title, "length": length}
        wb.close()
    except Exception:
        return {}
    return entries


def import_legacy(root, meta, rep):
    """Переносит данные из старых индексов в meta (ничего не затирая)."""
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
                    record.setdefault(field, value)
    if found:
        rep.log(f"Данные из старого индекса перенесены в {META_NAME}.")
    return found


def remove_legacy(paths, rep):
    for path in paths:
        try:
            chmod(path, S_IWRITE)
            remove(path)
            rep.log(f"Старый файл {basename(path)} удалён.")
        except OSError as error:
            rep.log(f"Не удалось удалить {basename(path)}: {error}")


def to_row_from_utc(entry, tz_name):
    """Дата пришла из meta (UTC) → переводим в локальное время."""
    try:
        raw = entry.get("date")
        if raw is None:
            return None, entry.get("views"), entry.get("title"), entry.get("length")
        dt = datetime.fromisoformat(raw)
        date_val = to_local(dt, tz_name)
    except (TypeError, ValueError):
        date_val = None
    return date_val, entry.get("views"), entry.get("title"), entry.get("length")


def to_row_already_local(entry):
    """Дата уже из Excel (локальное время) → оставляем как есть."""
    try:
        raw = entry.get("date")
        if raw is None:
            return None, entry.get("views"), entry.get("title"), entry.get("length")
        if isinstance(raw, datetime):
            date_val = raw.replace(tzinfo=None)
        else:
            date_val = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        date_val = None
    return date_val, entry.get("views"), entry.get("title"), entry.get("length")


def add_media_link(cell, files):
    """Один файл: ссылка на файл. Несколько: ссылка на папку альбома."""
    if not files:
        return
    if len(files) == 1:
        set_link(cell, files[0], basename(files[0]))
    else:
        set_link(cell, dirname(files[0]), f"{len(files)} шт.")


def find_text(root, post_id):
    """Файл с текстом поста."""
    for path in (join(root, TEXTS_DIR, f"{post_id}.md"), join(root, f"{post_id}.md")):
        if exists(path):
            return path
    return None


def load_existing_posts(nav_path):
    """Читает уже существующий навигатор → {post_id: {date, views, title, length}}."""
    if not exists(nav_path):
        return {}
    try:
        wb = load_workbook(nav_path, read_only=True, data_only=True)
        ws = wb["Посты"] if "Посты" in wb.sheetnames else wb.active
        result = {}
        for row in ws.iter_rows(min_row=2, max_col=5, values_only=True):
            post_id, date_val, views, title, length = row
            if post_id is None:
                continue
            if isinstance(date_val, datetime):
                date_str = date_val.isoformat(timespec="minutes")
            elif isinstance(date_val, str):
                date_str = date_val
            else:
                date_str = None
            result[str(int(post_id))] = {
                "date": date_str,
                "views": views,
                "title": title,
                "length": length,
            }
        wb.close()
        return result
    except Exception:
        return {}


def build_navigator(root, rep, tz_name, period=None):
    """
    Строит / обновляет 0_navigator.xlsx.
    period: DateRange | None — если передан, строки этого периода подсвечиваются.
    """
    if load_tz(tz_name) is None:
        rep.log(f"Часовой пояс {tz_name} не найден (установите пакет tzdata). "
                "Использую часовой пояс компьютера.")

    meta_path = join(root, META_NAME)
    nav_path = join(root, NAV_NAME)

    # Новые данные (UTC)
    meta = load_meta(meta_path)

    # Старые данные из уже существующего навигатора (уже локальное время)
    existing = load_existing_posts(nav_path)
    for key, entry in existing.items():
        entry["_from_excel"] = True
        record = meta.setdefault(key, {})
        for field, value in entry.items():
            if field != "_from_excel" and value is not None:
                record.setdefault(field, value)

    legacy = import_legacy(root, meta, rep)
    if legacy:
        save_meta(meta_path, meta)

    photos = scan_media(root, PHOTO_DIR)
    videos = scan_media(root, VIDEO_DIR)
    post_ids = sorted({int(key) for key in meta} | set(photos) | set(videos))

    if not post_ids:
        rep.log("Навигатор: постов не найдено.")
        return None

    # --- Подсветка: чередуем цвета только по дням, в которых реально есть посты ---
    days_with_posts = []
    seen_days = set()

    for pid in post_ids:
        entry = meta.get(str(pid), {})
        if entry.get("_from_excel"):
            d_val, _, _, _ = to_row_already_local(entry)
        else:
            d_val, _, _, _ = to_row_from_utc(entry, tz_name)

        if d_val is None:
            continue

        day = d_val.date() if isinstance(d_val, datetime) else d_val
        if day not in seen_days:
            seen_days.add(day)
            days_with_posts.append(day)

    days_with_posts.sort()

    fill_a = PatternFill(start_color=COLOR_A, end_color=COLOR_A, fill_type="solid")
    fill_b = PatternFill(start_color=COLOR_B, end_color=COLOR_B, fill_type="solid")

    day_colors = {}
    for i, day in enumerate(days_with_posts):
        day_colors[day] = fill_a if i % 2 == 0 else fill_b

    # --- Запись строк ---
    wb = Workbook()
    posts_ws = wb.active
    posts_ws.title = "Посты"
    posts_ws.append(POSTS_HEADERS)

    files_ws = wb.create_sheet("Файлы")
    files_ws.append(FILES_HEADERS)

    total_files = 0
    for post_id in post_ids:
        entry = meta.get(str(post_id), {})

        if entry.get("_from_excel"):
            date_val, views, title, length = to_row_already_local(entry)
        else:
            date_val, views, title, length = to_row_from_utc(entry, tz_name)

        post_photos = photos.get(post_id, [])
        post_videos = videos.get(post_id, [])

        posts_ws.append([post_id, date_val, views, title, length,
                         len(post_photos), len(post_videos)])
        row = posts_ws.max_row
        if date_val:
            posts_ws.cell(row, 2).number_format = DATE_FORMAT

        # Подсветка по дням
        if date_val:
            day = date_val.date() if isinstance(date_val, datetime) else date_val
            fill = day_colors.get(day)
            if fill:
                for col in range(1, 12):
                    posts_ws.cell(row, col).fill = fill

        post_dir = join(root, POSTS_DIR, str(post_id))
        if isdir(post_dir):
            set_link(posts_ws.cell(row, 8), post_dir, "папка")

        text_path = find_text(root, post_id)
        if text_path:
            set_link(posts_ws.cell(row, 9), text_path, f"{post_id}.md")

        add_media_link(posts_ws.cell(row, 10), post_photos)
        add_media_link(posts_ws.cell(row, 11), post_videos)

        for kind, items in (("фото", post_photos), ("видео", post_videos)):
            for number, path in enumerate(items, start=1):
                size_mb = round(stat(path).st_size / 1024 ** 2, 2)
                files_ws.append([post_id, date_val, title, kind, number, None, size_mb])
                file_row = files_ws.max_row
                if date_val:
                    files_ws.cell(file_row, 2).number_format = DATE_FORMAT
                set_link(files_ws.cell(file_row, 6), path, relpath(path, root))

                if date_val:
                    day = date_val.date() if isinstance(date_val, datetime) else date_val
                    fill = day_colors.get(day)
                    if fill:
                        for col in range(1, 8):
                            files_ws.cell(file_row, col).fill = fill

                total_files += 1

    for column, width in zip("ABCDEFGHIJK", POSTS_WIDTHS):
        posts_ws.column_dimensions[column].width = width
    for column, width in zip("ABCDEFG", FILES_WIDTHS):
        files_ws.column_dimensions[column].width = width

    for sheet, last_column in ((posts_ws, "K"), (files_ws, "G")):
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = f"A1:{last_column}{sheet.max_row}"

    save_protected(wb, nav_path)
    rep.log(f"Навигатор: постов {len(post_ids)}, медиафайлов {total_files}, "
            f"время в поясе {tz_name} -> {NAV_NAME}")

    remove_legacy(legacy, rep)
    return len(post_ids), total_files
