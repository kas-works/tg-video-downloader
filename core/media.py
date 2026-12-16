import os
import random
import re
import shutil
import tempfile
from asyncio import sleep, to_thread
from json import dump
from os import makedirs, remove, symlink
from os import replace as replace_file
from os.path import abspath, basename, dirname, exists, join, relpath
from pathlib import Path
from subprocess import CalledProcessError
from subprocess import run as run_process
from sys import platform
from tempfile import TemporaryDirectory

from PIL import Image
from telethon.errors import FloodWaitError
from telethon.tl.types import MessageEntityTextUrl, MessageEntityUrl

from core.common import Cancelled
from core.layout import META_NAME, PHOTO_DIR, POSTS_DIR, TEXTS_DIR, VIDEO_DIR
from core.meta import load_meta, save_meta
from core.telegram import iter_posts, scan_size, step
from core.utils import channel_folder, is_skipped, make_title


def sanitize_filename(name: str) -> str:
    """Очищает имя файла от запрещенных в Windows символов и обрезает длину."""
    clean_name = re.sub(r'[\\/*?:"<>|]', "_", name).strip()
    return clean_name[:150]


def is_valid_media_file(file_path: str) -> bool:
    """
    Проверяет валидность медиафайла.
    Более мягкая проверка, чтобы не удалять нормальные файлы.
    """
    try:
        if not exists(file_path):
            return False

        file_size = os.path.getsize(file_path)

        # Файлы меньше 100 байт точно битые
        if file_size < 100:
            return False

        ext = os.path.splitext(file_path)[1].lower()

        # Для изображений используем Pillow
        if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
            try:
                from PIL import Image

                with Image.open(file_path) as img:
                    # Если это анимированный GIF - считаем невалидным
                    if getattr(img, "is_animated", False):
                        return False

                    # Просто проверяем, что файл открывается
                    img.verify()
                return True
            except Exception:
                return False

        # Для видео проверяем размер и магические байты
        if ext in (".mp4", ".mkv", ".webm", ".mov", ".avi"):
            # Видео меньше 1 КБ подозрительно
            if file_size < 1024:
                return False

            with open(file_path, "rb") as f:
                header = f.read(16)

                if len(header) < 8:
                    return False

                # MP4/MOV
                if len(header) >= 8 and header[4:8] == b"ftyp":
                    return True

                # WebM/MKV
                if header.startswith(b"\x1a\x45\xdf\xa3"):
                    return True

                # AVI
                if header.startswith(b"RIFF") and header[8:12] == b"AVI ":
                    return True

            return False

        # Для неизвестных расширений - считаем валидным, если файл существует и не пустой
        return file_size > 0

    except Exception:
        return False


def clean_url(url: str) -> str:
    """
    Очищает URL от Markdown-символов (*, ~, `) и эмодзи.
    Underscore (_) НЕ удаляется — он валиден в URL (например, в ID YouTube)!
    Возвращает чистый URL или пустую строку.
    """
    if not url:
        return ""

    url = re.sub(r"[*~`]", "", url)

    url = re.sub(
        r"[\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF"
        r"\U0001F1E0-\U0001F1FF\U00002702-\U000027B0\U000024C2-\U0001F251]",
        "",
        url,
    )

    url = url.strip()

    if not url.startswith("http://") and not url.startswith("https://"):
        match = re.search(r"(https?://\S+)", url)
        if match:
            url = match.group(1)
        else:
            return ""

    return url


MAX_RETRIES = 3

PS_SCRIPT = """
$items = Get-Content -Raw -LiteralPath $args[0] | ConvertFrom-Json
$shell = New-Object -ComObject WScript.Shell
foreach ($item in $items) {
    $shortcut = $shell.CreateShortcut($item.link)
    $shortcut.TargetPath = $item.target
    $shortcut.WorkingDirectory = Split-Path -Parent $item.target
    $shortcut.Save()
}
"""


def file_ext(msg, default):
    return (msg.file.ext if msg.file and msg.file.ext else None) or default


def is_gif(msg, rep=None, post_id=None) -> bool:
    """
    Проверяет, является ли сообщение гифкой.
    Более осторожная проверка, чтобы не пропустить обычные фото.
    """
    is_gif_result = False
    reason = ""

    # Проверяем MIME-тип
    if hasattr(msg, "mime_type") and msg.mime_type:
        if msg.mime_type == "image/gif":
            if hasattr(msg, "document") and msg.document:
                is_gif_result = True
                reason = "document с mime=image/gif"
            elif hasattr(msg, "video") and msg.video:
                is_gif_result = True
                reason = "video с mime=image/gif"

    # Проверяем расширение
    if not is_gif_result and hasattr(msg, "file") and msg.file:
        ext = msg.file.ext.lower() if msg.file.ext else ""
        if ext == ".gif":
            is_gif_result = True
            reason = f"расширение .gif"

    # Проверяем animated
    if not is_gif_result and hasattr(msg, "video") and msg.video:
        if getattr(msg.video, "animated", False):
            is_gif_result = True
            reason = "video.animated=True"

    # Логируем результат
    if rep and post_id:
        if is_gif_result:
            rep.log(f"   ⏭️ is_gif=True для msg_id={msg.id}: {reason}")
        else:
            rep.log(f"   ✓ is_gif=False для msg_id={msg.id}")

    return is_gif_result


def build_targets(root, kind_dir, post_id, items, default_ext):
    """(сообщение, путь к файлу): один файл лежит прямо в папке типа, несколько в подпапке с номерами."""
    base = join(root, kind_dir)
    if len(items) == 1:
        return [(items[0], join(base, f"{post_id}{file_ext(items[0], default_ext)}"))]

    folder = join(base, str(post_id))
    return [
        (msg, join(folder, f"{number}{file_ext(msg, default_ext)}"))
        for number, msg in enumerate(items, start=1)
    ]


def link_path(post_dir, target):
    return join(post_dir, basename(target) + (".lnk" if platform == "win32" else ""))


def create_shortcuts(pairs):
    """Ярлыки (путь ярлыка, путь файла). Возвращает текст ошибки или пустую строку."""
    if not pairs:
        return ""

    if platform != "win32":
        try:
            for link, target in pairs:
                symlink(target, link)
        except OSError as error:
            return str(error)
        return ""

    with TemporaryDirectory() as tmp:
        json_path = join(tmp, "links.json")
        ps_path = join(tmp, "make_links.ps1")
        with open(json_path, "w", encoding="utf-8") as f:
            dump(
                [{"link": link, "target": target} for link, target in pairs],
                f,
                ensure_ascii=True,
            )
        with open(ps_path, "w", encoding="utf-8") as f:
            f.write(PS_SCRIPT)

        result = run_process(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                ps_path,
                json_path,
            ],
            capture_output=True,
            text=True,
            errors="replace",
        )

    return (
        ""
        if result.returncode == 0
        else (result.stderr.strip() or result.stdout.strip())
    )


async def wait_seconds(seconds, rep):
    """Пауза, которую можно прервать кнопкой «Остановить»."""
    for _ in range(int(seconds) + 1):
        rep.check()
        await sleep(1)


async def download_file(msg, target, rep, on_percent):
    """Качает в .part и переименовывает после завершения. True при успехе."""
    makedirs(dirname(target), exist_ok=True)
    tmp = f"{target}.part"

    def callback(received, total):
        rep.check()  # остановка посреди файла
        on_percent(received * 100 // total if total else 0)

    for _ in range(MAX_RETRIES):
        if exists(tmp):
            remove(tmp)
        try:
            await msg.download_media(file=tmp, progress_callback=callback)

            # Проверяем валидность файла перед переименованием
            if not is_valid_media_file(tmp):
                rep.log(
                    f"⚠️ Файл поврежден или имеет неподдерживаемый формат: {relpath(target)}"
                )
                if exists(tmp):
                    remove(tmp)
                return False

            replace_file(tmp, target)
            return True
        except Cancelled:
            if exists(tmp):
                remove(tmp)
            raise
        except FloodWaitError as error:
            rep.log(f"Telegram просит подождать {error.seconds} с, жду...")
            await wait_seconds(error.seconds, rep)
        except Exception as error:
            rep.log(f"Не удалось скачать {relpath(target)}: {error}")
            break

    if exists(tmp):
        remove(tmp)
    return False


def _strip_markdown(text: str) -> str:
    """Удаляет Markdown-разметку (*, _, ~, `) из текста, сохраняя содержимое."""
    if not text:
        return ""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"_(.+?)_", r"\1", text)
    text = re.sub(r"~~(.+?)~~", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    text = re.sub(r"[*_~`]", "", text)
    return text


def find_external_video_url_in_message(msg) -> str | None:
    """
    Ищет ссылку на YouTube или VK в сообщении.
    Возвращает чистый URL без эмодзи и форматирования.
    """
    if not msg:
        return None

    raw_text = getattr(msg, "raw_text", None) or msg.text or ""

    match = re.search(
        r"(https?://(?:www\.)?(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)[\w\-*~`]+(?:\?[^\s]*)?)",
        raw_text,
        re.IGNORECASE,
    )
    if match:
        url = clean_url(match.group(1))
        if url:
            return url

    match = re.search(
        r"(https?://(?:www\.)?vk\.com/(?:video|clip)[\w\-\*\_~`\?\=\&]+)",
        raw_text,
        re.IGNORECASE,
    )
    if match:
        url = clean_url(match.group(1))
        if url:
            return url

    if hasattr(msg, "entities") and msg.entities:
        for entity in msg.entities:
            url = None
            if isinstance(entity, MessageEntityTextUrl):
                url = entity.url
            elif isinstance(entity, MessageEntityUrl) and msg.text:
                url = msg.text[entity.offset : entity.offset + entity.length]

            if url:
                url = clean_url(url)
                if url and _is_video_url(url):
                    return url

    webpage = getattr(msg, "web_preview", None) or getattr(
        getattr(msg, "media", None), "webpage", None
    )
    if webpage and getattr(webpage, "url", None):
        url = clean_url(webpage.url)
        if url and _is_video_url(url):
            return url

    return None


def _is_video_url(url: str) -> bool:
    """Проверяет, является ли URL ссылкой на YouTube или VK Video."""
    return (
        "youtube.com" in url
        or "youtu.be" in url
        or "vk.com/video" in url
        or "vk.com/clip" in url
    )


def download_external_video(
    url: str, output_dir: str, post_id: int, rep, yt_rep=None, skip_live: bool = True
) -> tuple[str, str] | None:
    """
    Скачивает видео с YouTube/VK через yt-dlp.exe.
    skip_live=True — пропускать live-стримы (по умолчанию).
    """
    from core.ytdlp_manager import (
        download_video,
        is_video_too_long,
        is_ytdlp_installed,
        update_ytdlp,
    )

    url = clean_url(url)
    if not url:
        rep.log("❌ YouTube: Неверный URL")
        return None

    if not is_ytdlp_installed():
        rep.log("⚠️ yt-dlp не установлен. Скачиваю...")
        success = update_ytdlp(lambda percent, msg: rep.log(msg))
        if not success:
            rep.log("❌ Не удалось установить yt-dlp. Пропускаю видео.")
            return None

    Path(output_dir).mkdir(parents=True, exist_ok=True)

    # Проверяем длительность видео перед скачиванием
    is_long, reason = is_video_too_long(url, max_duration_seconds=1800)  # 30 минут

    if is_long:
        rep.log(f"⚠️ YouTube: Пропускаю {reason}: {url}")
        return None

    def progress_callback(percent, total, text):
        if yt_rep and hasattr(yt_rep, "on_progress"):
            yt_rep.on_progress(percent, total, text)

    def timeout_callback(seconds_remaining):
        minutes = seconds_remaining // 60
        secs = seconds_remaining % 60
        rep.log(f"⏳ YouTube: ожидание ответа... осталось {minutes}:{secs:02d}")

    rep.log(f"📥 Скачиваю YouTube: {url}")

    result = download_video(
        url,
        output_dir,
        post_id,
        progress_callback,
        timeout_callback,
        skip_live=skip_live,
    )

    if result[0] is None:
        error_msg = result[1] or "Неизвестная ошибка"

        if "Live-стрим пропущен" in error_msg:
            rep.log("⚠️ YouTube: Live-стрим пропущен")
        elif "403" in error_msg or "Forbidden" in error_msg:
            rep.log(
                "⚠️ YouTube: Доступ запрещен (403). Видео может быть приватным или удаленным."
            )
        elif "404" in error_msg or "Not Found" in error_msg:
            rep.log("⚠️ YouTube: Видео не найдено (404). Возможно, оно удалено.")
        elif "Unsupported URL" in error_msg:
            rep.log(f"⚠️ YouTube: Ссылка не поддерживается: {url}")
        elif "private" in error_msg.lower() or "sign in" in error_msg.lower():
            rep.log("⚠️ YouTube: Видео приватное или требует авторизации.")
        elif "region" in error_msg.lower() or "blocked" in error_msg.lower():
            rep.log("⚠️ YouTube: Видео недоступно в вашем регионе.")
        elif "Превышено время ожидания" in error_msg:
            rep.log(
                "⚠️ YouTube: Превышено время ожидания. Видео слишком длинное или недоступно."
            )
        else:
            rep.log(f"❌ YouTube ошибка: {error_msg[:150]}")

        return None

    final_path, navigator_title = result
    rep.log(f"✅ YouTube: '{navigator_title}' скачан")
    rep.log(f"💾 Сохранен как: {Path(final_path).name}")

    return final_path, navigator_title


async def save_media(client, entity, opts, rep, yt_rep=None):
    """Фото и видео в 0_фото / 0_видео, папки постов с ярлыками, данные постов в 0_meta.json."""
    root = channel_folder(opts.out_dir, entity)
    if not opts.dry_run:
        for folder in (PHOTO_DIR, VIDEO_DIR, POSTS_DIR):
            makedirs(join(root, folder), exist_ok=True)

    meta_path = join(root, META_NAME)
    meta = load_meta(meta_path)
    total, unit = await scan_size(client, entity, opts.limit)

    stats = {
        "posts": 0,
        "files": 0,
        "skipped": 0,
        "failed": 0,
        "bytes": 0,
        "scanned": 0,
    }
    pending_links = []
    cancelled = False

    def report(extra=""):
        gigabytes = stats["bytes"] / 1024**3
        text = f"{unit} {stats['scanned']}/{total} · файлов {stats['files']} · {gigabytes:.2f} ГБ"
        rep.progress(stats["scanned"], total, f"{text} · {extra}" if extra else text)

    try:
        async for group in iter_posts(client, entity, opts.limit):
            rep.check()
            stats["scanned"] += step(group, opts.limit)
            group.sort(key=lambda m: m.id)

            post = next((m for m in group if m.text), None)
            post_id = post.id if post else group[0].id

            rep.log(f"🔍 Пост {post_id}:")
            rep.log(
                f"   Сообщений: {len(group)}, Текст: {post is not None}, Медиа: {any(m.photo or m.video for m in group)}"
            )

            # 1. Проверка на пропуск
            if any(is_skipped(m, rep, post_id) for m in group):
                rep.log(f"   ⚠️ Пропущен (is_skipped)")
                report()
                continue

            if post is None and opts.only_with_text:
                rep.log(f"   ⏭️ Пропущен (нет текста)")
                report()
                continue

            opts.touched.add(post_id)
            rep.log(f"   ✓ Прошел фильтры")

            # 2. Внешние ссылки
            external_url = None
            if post:
                external_url = find_external_video_url_in_message(post)
            if not external_url:
                for m in group:
                    external_url = find_external_video_url_in_message(m)
                    if external_url:
                        break

            external_video = bool(
                external_url and opts.videos and getattr(opts, "download_youtube", True)
            )
            rep.log(f"   external_video={external_video}")

            # 3. Сбор медиа (исключая гифки)
            videos = []
            if opts.videos:
                for m in group:
                    if m.video and not is_gif(m, rep, post_id):
                        videos.append(m)

            photos = []
            if opts.photos:
                for m in group:
                    if m.photo and not m.video and not is_gif(m, rep, post_id):
                        photos.append(m)

            rep.log(f"   📋 Итого: {len(photos)} фото, {len(videos)} видео")

            # 4. Формирование целей
            targets = build_targets(
                root, PHOTO_DIR, post_id, photos, ".jpg"
            ) + build_targets(root, VIDEO_DIR, post_id, videos, ".mp4")

            if targets:
                stats["posts"] += 1
                source = post or group[0]
                meta.setdefault(str(post_id), {}).update(
                    {
                        "date": source.date.replace(tzinfo=None).isoformat(
                            timespec="minutes"
                        ),
                        "views": source.views or 0,
                        "title": make_title(post) if post else "",
                    }
                )
                rep.log(f"   🎯 Целевых файлов: {len(targets)}")

            # 5. Скачивание внешнего видео (YouTube/VK)
            if external_video and external_url and not opts.dry_run:
                rep.log(f"   📥 Скачиваю внешнее видео: {external_url}")
                result = await to_thread(
                    download_external_video,
                    external_url,
                    join(root, VIDEO_DIR),
                    post_id,
                    rep,
                    yt_rep,
                    True,
                )
                if result:
                    actual_filename, navigator_title = result
                    video_path = join(root, VIDEO_DIR, actual_filename)
                    if is_valid_media_file(video_path):
                        stats["files"] += 1
                        stats["posts"] += 1
                        opts.fresh.add(post_id)

                        source = post or group[0]
                        meta_title = f"{make_title(post) if post else ''} | {navigator_title}".strip(
                            " |"
                        )
                        meta.setdefault(str(post_id), {}).update(
                            {
                                "date": source.date.replace(tzinfo=None).isoformat(
                                    timespec="minutes"
                                ),
                                "views": source.views or 0,
                                "title": meta_title,
                            }
                        )

                        post_dir = join(root, POSTS_DIR, str(post_id))
                        makedirs(post_dir, exist_ok=True)
                        link = link_path(post_dir, video_path)
                        if not exists(link):
                            pending_links.append((abspath(link), abspath(video_path)))
                        rep.log(f"   ✅ Внешнее видео скачано")
                    else:
                        rep.log(f"   ⚠️ Внешнее видео повреждено, удалено")
                        if exists(video_path):
                            remove(video_path)
                        stats["failed"] += 1
                else:
                    stats["failed"] += 1
                    rep.log(f"   ❌ Ошибка скачивания внешнего видео")

            # 6. Скачивание обычных файлов Telegram
            for msg, path in targets:
                if exists(path):
                    stats["skipped"] += 1
                    rep.log(f"   ⏭️ Уже есть: {relpath(path, root)}")
                    continue

                size = msg.file.size if msg.file and msg.file.size else 0
                if opts.dry_run:
                    stats["files"] += 1
                    stats["bytes"] += size
                    continue

                rep.log(f"   📥 Скачиваю: {relpath(path, root)} ({size / 1024:.1f} КБ)")
                ok = await download_file(
                    msg,
                    path,
                    rep,
                    lambda percent, p=path: report(f"{relpath(p, root)} {percent}%"),
                )
                if ok:
                    stats["files"] += 1
                    stats["bytes"] += size
                    opts.fresh.add(post_id)
                    rep.log(f"   ✅ Скачано: {relpath(path, root)}")
                else:
                    stats["failed"] += 1
                    rep.log(f"   ❌ Ошибка: {relpath(path, root)}")

            # 7. Создание ярлыков для поста
            if targets and not opts.dry_run:
                post_dir = join(root, POSTS_DIR, str(post_id))
                makedirs(post_dir, exist_ok=True)

                linked = [path for _, path in targets if exists(path)]
                text_path = join(root, TEXTS_DIR, f"{post_id}.md")
                if exists(text_path):
                    linked.insert(0, text_path)

                for path in linked:
                    link = link_path(post_dir, path)
                    if not exists(link):
                        pending_links.append((abspath(link), abspath(path)))

            rep.log(f"   ✅ Пост {post_id} полностью обработан")
            report()
    except Cancelled:
        cancelled = True
    finally:
        if not opts.dry_run:
            save_meta(meta_path, meta)

    if pending_links and not opts.dry_run:
        rep.log(f"Создаю ярлыки: {len(pending_links)}...")
        error = await to_thread(create_shortcuts, pending_links)
        if error:
            rep.log(f"Ярлыки созданы с ошибкой: {error}")

    gigabytes = f"{stats['bytes'] / 1024**3:.2f} ГБ"
    if opts.dry_run:
        rep.log(
            f"Медиа (пробный режим): постов {stats['posts']}, к скачиванию {stats['files']} файлов "
            f"(~{gigabytes}), уже есть {stats['skipped']}"
        )
    else:
        rep.log(
            f"Медиа: постов {stats['posts']}, скачано {stats['files']} ({gigabytes}), "
            f"уже было {stats['skipped']}, ошибок {stats['failed']}, ярлыков {len(pending_links)}"
        )

    if cancelled:
        raise Cancelled
    return stats


def verify_and_cleanup_media(root: str, rep) -> dict:
    """
    Рекурсивно проверяет ВСЕ медиафайлы в папке канала.
    Удаляет битые файлы и возвращает статистику.
    """
    stats = {"checked": 0, "valid": 0, "invalid": 0, "removed": []}

    rep.log(f"🔍 Начинаю проверку файлов в: {root}")

    # Рекурсивно обходим ВСЕ файлы в папке канала
    for dirpath, dirnames, filenames in os.walk(root):
        # Пропускаем системные папки
        if any(skip in dirpath for skip in ["__pycache__", ".git", ".venv"]):
            continue

        for filename in filenames:
            filepath = join(dirpath, filename)
            ext = os.path.splitext(filename)[1].lower()

            # Проверяем только медиафайлы
            if ext in (
                ".jpg",
                ".jpeg",
                ".png",
                ".gif",
                ".webp",
                ".mp4",
                ".mkv",
                ".webm",
                ".mov",
                ".avi",
            ):
                stats["checked"] += 1
                rep.log(f"  Проверяю: {relpath(filepath, root)}")

                is_valid = False

                # Для изображений используем Pillow
                if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
                    is_valid = _verify_image_file(filepath)
                # Для видео проверяем магические байты
                elif ext in (".mp4", ".mkv", ".webm", ".mov", ".avi"):
                    is_valid = _verify_video_file(filepath)

                if is_valid:
                    stats["valid"] += 1
                else:
                    stats["invalid"] += 1
                    stats["removed"].append(filepath)
                    try:
                        remove(filepath)
                        rep.log(f"🗑️ Удален битый файл: {relpath(filepath, root)}")
                    except Exception as e:
                        rep.log(f"⚠️ Не удалось удалить {relpath(filepath, root)}: {e}")

    # Теперь проверяем ярлыки в папках постов
    posts_dir = join(root, POSTS_DIR)
    if exists(posts_dir):
        rep.log(f"🔗 Проверяю ярлыки в папках постов...")
        for post_folder in os.listdir(posts_dir):
            post_path = join(posts_dir, post_folder)
            if os.path.isdir(post_path):
                for item in os.listdir(post_path):
                    item_path = join(post_path, item)

                    # Проверяем ярлыки (.lnk на Windows)
                    if platform == "win32" and item.endswith(".lnk"):
                        try:
                            # Читаем целевой путь из ярлыка через PowerShell
                            import subprocess

                            result = subprocess.run(
                                [
                                    "powershell",
                                    "-NoProfile",
                                    "-Command",
                                    f'(New-Object -ComObject WScript.Shell).CreateShortcut("{item_path}").TargetPath',
                                ],
                                capture_output=True,
                                text=True,
                            )
                            target = result.stdout.strip()

                            if target and not exists(target):
                                remove(item_path)
                                rep.log(f"🗑️ Удален ярлык без целевого файла: {item}")
                        except Exception:
                            pass

                    # Проверяем симлинки на других ОС
                    elif platform != "win32" and os.path.islink(item_path):
                        target = os.readlink(item_path)
                        if not exists(target):
                            remove(item_path)
                            rep.log(f"🗑️ Удален симлинк без целевого файла: {item}")

    return stats


def _verify_image_file(filepath: str) -> bool:
    """Проверяет валидность изображения через Pillow."""
    try:
        if not exists(filepath):
            return False

        # Проверка размера (файлы меньше 100 байт подозрительны)
        if os.path.getsize(filepath) < 100:
            return False

        # Проверяем через Pillow
        from PIL import Image

        with Image.open(filepath) as img:
            # Если это анимированный GIF или APNG - считаем невалидным
            if getattr(img, "is_animated", False):
                return False

            img.verify()  # Проверяет целостность файла

        # Повторное открытие для полной проверки
        with Image.open(filepath) as img:
            img.load()  # Загружает данные

        return True
    except Exception as e:
        return False


def _verify_video_file(filepath: str) -> bool:
    """Проверяет валидность видеофайла."""
    try:
        if not exists(filepath):
            return False

        file_size = os.path.getsize(filepath)

        # Видео меньше 1 КБ подозрительно
        if file_size < 1024:
            return False

        # Проверка магических байтов
        with open(filepath, "rb") as f:
            header = f.read(32)  # Читаем больше байт для надежности

            if len(header) < 8:
                return False

            # MP4/MOV (ftyp на 4-8 позиции)
            if len(header) >= 8 and header[4:8] == b"ftyp":
                return True

            # MP4/MOV (альтернативный вариант - ftyp в начале)
            if header.startswith(b"ftyp"):
                return True

            # WebM/MKV
            if header.startswith(b"\x1a\x45\xdf\xa3"):
                return True

            # AVI
            if (
                header.startswith(b"RIFF")
                and len(header) >= 12
                and header[8:12] == b"AVI "
            ):
                return True

            # MPEG-TS (часто используется для потокового видео)
            if header[0:1] == b"\x47":
                return True

            # FLV
            if header.startswith(b"FLV"):
                return True

        # Если ничего не подошло, но файл больше 100 КБ - считаем валидным
        # (возможно, это видео в неизвестном формате)
        if file_size > 102400:
            return True

        return False
    except Exception:
        return False
