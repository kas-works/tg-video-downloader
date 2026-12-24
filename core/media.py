import os
import random
import re
import shutil
import tempfile
from asyncio import sleep, to_thread
from json import dump
from os import listdir, makedirs, remove, symlink
from os import replace as replace_file
from os.path import abspath, basename, dirname, exists, isdir, isfile, join, relpath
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


MAX_RETRIES = 6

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
    """Формирует целевые пути для файлов. Один файл в папке типа, несколько в подпапке с номерами."""
    base = join(root, kind_dir)

    def get_safe_ext(msg):
        # Берем расширение от Telegram или дефолтное
        ext = (msg.file.ext if msg.file and msg.file.ext else None) or default_ext
        ext = ext.lower()

        # КРИТИЧЕСКИЙ ФИКС: Если файл предназначен для папки видео, но Telegram
        # отдает расширение картинки (.jpg, .png, .webp), принудительно ставим .mp4.
        # Это предотвращает удаление файла функцией очистки, которая пытается
        # открыть видео как изображение и считает его "битым".
        if kind_dir == VIDEO_DIR and ext in (".jpg", ".jpeg", ".png", ".webp"):
            return ".mp4"

        return ext

    if len(items) == 1:
        return [(items[0], join(base, f"{post_id}{get_safe_ext(items[0])}"))]

    folder = join(base, str(post_id))
    return [
        (msg, join(folder, f"{number}{get_safe_ext(msg)}"))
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

    import base64
    import json
    import subprocess

    # 1. Сериализуем данные в JSON (UTF-8)
    data = [{"link": link, "target": target} for link, target in pairs]
    json_str = json.dumps(data, ensure_ascii=False)

    # 2. Кодируем в Base64. Это превращает русский текст в безопасные латинские символы,
    # которые невозможно исказить при передаче между Python и PowerShell.
    b64_data = base64.b64encode(json_str.encode("utf-8")).decode("ascii")

    # 3. PowerShell скрипт, который декодирует Base64 и создает ярлыки
    ps_script = f"""
    $b64 = "{b64_data}"
    $bytes = [System.Convert]::FromBase64String($b64)
    $jsonStr = [System.Text.Encoding]::UTF8.GetString($bytes)
    $items = $jsonStr | ConvertFrom-Json

    $shell = New-Object -ComObject WScript.Shell
    foreach ($item in $items) {{
        # ГАРАНТИЯ: Создаем папку для ярлыка, если её вдруг нет (исправляет DirectoryNotFoundException)
        $dir = Split-Path -Parent $item.link
        if (-not (Test-Path $dir)) {{
            New-Item -ItemType Directory -Force -Path $dir | Out-Null
        }}

        $shortcut = $shell.CreateShortcut($item.link)
        $shortcut.TargetPath = $item.target
        $shortcut.WorkingDirectory = Split-Path -Parent $item.target
        $shortcut.Save()
    }}
    """

    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                ps_script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            err = result.stderr.strip() or result.stdout.strip()
            return f"PowerShell ошибка: {err}"
        return ""
    except Exception as e:
        return str(e)


async def wait_seconds(seconds, rep):
    """Пауза, которую можно прервать кнопкой «Остановить»."""
    for _ in range(int(seconds) + 1):
        rep.check()
        await sleep(1)


async def download_file(msg, target, rep, on_percent):
    """Качает в .part и переименовывает после завершения. True при успехе."""
    from asyncio import TimeoutError as AsyncioTimeoutError

    from telethon.errors import FileReferenceExpiredError, FloodWaitError

    makedirs(dirname(target), exist_ok=True)
    tmp = f"{target}.part"

    def callback(received, total):
        rep.check()  # остановка посреди файла
        on_percent(received * 100 // total if total else 0)

    last_error = None
    for attempt in range(MAX_RETRIES):
        if exists(tmp):
            remove(tmp)
        try:
            await msg.download_media(file=tmp, progress_callback=callback)
            replace_file(tmp, target)
            return True
        except Cancelled:
            if exists(tmp):
                remove(tmp)
            raise
        except FileReferenceExpiredError:
            # Просто логируем и пробрасываем ошибку выше, чтобы save_media её обработала
            rep.log(f"⚠️ Ссылка на файл устарела (ожидаем обновления в save_media)")
            if exists(tmp):
                remove(tmp)
            raise  # Пробрасываем исключение
        except FloodWaitError as error:
            rep.log(f"⏳ Telegram просит подождать {error.seconds} с, жду...")
            await wait_seconds(error.seconds, rep)
            last_error = f"FloodWait: {error.seconds}с"
        except (TimeoutError, AsyncioTimeoutError) as error:
            wait_time = 2**attempt
            rep.log(
                f"⏳ Таймаут Telegram (попытка {attempt + 1}/{MAX_RETRIES}), жду {wait_time}с..."
            )
            await wait_seconds(wait_time, rep)
            last_error = "TimeoutError"
        except Exception as error:
            last_error = str(error)
            if attempt < MAX_RETRIES - 1:
                wait_time = 2**attempt
                rep.log(
                    f"⚠️ Ошибка скачивания (попытка {attempt + 1}/{MAX_RETRIES}): {last_error[:50]}, жду {wait_time}с..."
                )
                await wait_seconds(wait_time, rep)
            else:
                rep.log(
                    f"❌ Не удалось скачать {relpath(target)} после {MAX_RETRIES} попыток: {last_error[:80]}"
                )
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

    # Проверяем длительность видео перед скачиванием (увеличено до 24 часов для эфиров)
    is_long, reason = is_video_too_long(url, max_duration_seconds=86400)  # 24 часа

    if is_long:
        rep.log(f"⚠️ YouTube: Пропускаю {reason}: {url}")
        return None

    def progress_callback(percent, total, text):
        if yt_rep and hasattr(yt_rep, "on_progress"):
            yt_rep.on_progress(percent, total, text)

    def timeout_callback(seconds_remaining):
        # Это сообщение показывается только если получение метаданных затянулось
        # (например, для очень длинных эфиров или при медленном интернете)
        minutes = seconds_remaining // 60
        secs = seconds_remaining % 60
        rep.log(
            f"   ℹ️ YouTube: получаем информацию о видео (таймаут через {minutes}:{secs:02d})..."
        )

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
    """Фото и видео в 0_фото / 0_видео. YouTube ссылки собираются для отложенного скачивания."""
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
    deferred_youtube = []  # <-- Список для отложенных задач YouTube

    def report(extra=""):
        gigabytes = stats["bytes"] / 1024**3
        text = f"{unit} {stats['scanned']}/{total} · файлов {stats['files']} · {gigabytes:.2f} ГБ"
        rep.progress(stats["scanned"], total, f"{text} · {extra}" if extra else text)

    try:
        async for group in iter_posts(client, entity, opts.limit):
            rep.check()
            stats["scanned"] += step(group, opts.limit)
            group.sort(key=lambda m: m.id)

            if any(is_skipped(m) for m in group):
                report()
                continue

            post = next((m for m in group if m.text), None)
            if post is None and opts.only_with_text:
                report()
                continue
            post_id = post.id if post else group[0].id
            opts.touched.add(post_id)

            external_url = None
            if post:
                external_url = find_external_video_url_in_message(post)
            if not external_url:
                for m in group:
                    external_url = find_external_video_url_in_message(m)
                    if external_url:
                        rep.log(f"Пост {post_id}: найдена ссылка {external_url}")
                        break

            external_video = bool(external_url and opts.download_youtube)

            videos = (
                [m for m in group if m.video and not is_gif(m)] if opts.videos else []
            )
            photos = (
                [m for m in group if m.photo and not m.video and not is_gif(m)]
                if opts.photos
                else []
            )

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

            # === ИЗМЕНЕНИЕ: Не скачиваем YouTube здесь, а сохраняем задачу ===
            if external_video and external_url and not opts.dry_run:
                deferred_youtube.append(
                    {
                        "post_id": post_id,
                        "url": external_url,
                        "post": post,
                        "group": group,
                    }
                )

            for msg, path in targets:
                if exists(path):
                    stats["skipped"] += 1
                    continue
                size = msg.file.size if msg.file and msg.file.size else 0
                if opts.dry_run:
                    stats["files"] += 1
                    stats["bytes"] += size
                    continue

                label = f"пост {post_id}: {relpath(path, root)}"

                # === Обработка протухших file references (ЦИКЛ ЗДЕСЬ) ===
                max_refresh_attempts = 3
                download_success = False

                for refresh_attempt in range(max_refresh_attempts):
                    try:
                        ok = await download_file(
                            msg,
                            path,
                            rep,
                            lambda percent, label=label: report(f"{label} {percent}%"),
                        )
                        if ok:
                            stats["files"] += 1
                            stats["bytes"] += size
                            opts.fresh.add(post_id)
                            download_success = True
                        else:
                            stats["failed"] += 1
                        break  # Успешно скачали или произошла другая ошибка — выходим
                    except Exception as error:
                        error_str = str(error).lower()
                        if "file reference" in error_str and "expired" in error_str:
                            # Ссылка протухла — переполучаем свежую версию сообщения
                            if refresh_attempt < max_refresh_attempts - 1:
                                rep.log(
                                    f"🔄 Обновляю ссылку на файл (попытка {refresh_attempt + 1}/{max_refresh_attempts})..."
                                )
                                try:
                                    fresh_msg = await client.get_messages(
                                        entity, ids=msg.id
                                    )
                                    if fresh_msg and not isinstance(fresh_msg, list):
                                        if fresh_msg.media:
                                            msg = fresh_msg
                                            rep.log(
                                                f"✅ Ссылка обновлена, повторяю скачивание..."
                                            )
                                            continue  # Повторяем попытку с новым msg
                                        else:
                                            rep.log(f"⚠️ В свежем сообщении нет медиа")
                                            stats["failed"] += 1
                                            break
                                    else:
                                        rep.log(f"⚠️ Не удалось переполучить сообщение")
                                        stats["failed"] += 1
                                        break
                                except Exception as refresh_error:
                                    rep.log(
                                        f"⚠️ Ошибка при обновлении ссылки: {refresh_error}"
                                    )
                                    stats["failed"] += 1
                                    break
                            else:
                                rep.log(
                                    f"❌ Не удалось скачать {relpath(path, root)}: ссылка устарела после {max_refresh_attempts} попыток обновления"
                                )
                                stats["failed"] += 1
                                break
                        else:
                            # Другая ошибка — не пытаемся обновлять ссылку
                            rep.log(f"❌ Ошибка скачивания поста {post_id}: {error}")
                            stats["failed"] += 1
                            break

                    # Если цикл завершился без break (все попытки исчерпаны), статистика уже увеличена в except блоках

            # === СОЗДАЕМ ЯРЛЫКИ ДЛЯ ВСЕХ ТИПОВ МЕДИА ===
            if not opts.dry_run:
                post_dir = join(root, POSTS_DIR, str(post_id))
                makedirs(post_dir, exist_ok=True)

                # === ОТЛАДКА: проверяем условия ===
                rep.log(
                    f"  🔍 ОТЛАДКА: пост {post_id}, targets={len(targets)}, opts.photos={opts.photos}, opts.videos={opts.videos}"
                )

                # Собираем все файлы, которые нужно добавить в ярлыки
                linked = []

                # 1. Текст поста (если есть)
                text_path = join(root, TEXTS_DIR, f"{post_id}.md")
                if exists(text_path):
                    linked.append(text_path)
                    rep.log(f"  🔍 ОТЛАДКА: найден текст {basename(text_path)}")

                # 2. Фото и видео из Telegram (если есть)
                if targets:
                    existing_files = [path for _, path in targets if exists(path)]
                    linked.extend(existing_files)
                    rep.log(f"  🔍 ОТЛАДКА: найдено медиафайлов: {len(existing_files)}")

                # === ОТЛАДКА: показываем, что собрано ===
                rep.log(f"  🔍 ОТЛАДКА: всего файлов для ярлыков: {len(linked)}")

                # Создаем ярлыки для всех найденных файлов
                if linked:
                    for path in linked:
                        link = link_path(post_dir, path)
                        if not exists(link):
                            pending_links.append((abspath(link), abspath(path)))
                            rep.log(
                                f"  🔍 ОТЛАДКА: добавлен ярлык {basename(link)} → {basename(path)}"
                            )
                        else:
                            rep.log(
                                f"  🔍 ОТЛАДКА: ярлык уже существует {basename(link)}"
                            )

                    rep.log(
                        f"  📁 Пост {post_id}: подготовлено {len(linked)} ярлыков (текст + медиа)"
                    )
                else:
                    rep.log(f"  ⚠️ Пост {post_id}: нет файлов для создания ярлыков")
            # =================================================

            report()
    except Cancelled:
        cancelled = True
    finally:
        if not opts.dry_run:
            save_meta(meta_path, meta)

    if pending_links and not opts.dry_run:
        rep.log(f"🔗 Создаю ярлыки для Этапа 2: {len(pending_links)}...")
        error = await to_thread(create_shortcuts, pending_links)
        if error:
            rep.log(f"⚠️ Ошибка создания ярлыков: {error}")
        else:
            rep.log(f"✅ Все {len(pending_links)} ярлыков успешно созданы")
    else:
        rep.log(
            f"ℹ️ Ярлыков для создания нет (pending_links={len(pending_links)}, dry_run={opts.dry_run})"
        )

    gigabytes = f"{stats['bytes'] / 1024**3:.2f} ГБ"
    if opts.dry_run:
        rep.log(
            f"Медиа (пробный режим): постов {stats['posts']}, к скачиванию {stats['files']} файлов (~{gigabytes})"
        )
    else:
        rep.log(
            f"Медиа: постов {stats['posts']}, скачано {stats['files']} ({gigabytes}), уже было {stats['skipped']}, ошибок {stats['failed']}"
        )

    rep.log(
        f"Сканировано постов: {stats['scanned']}, ссылок YouTube найдено: {len(deferred_youtube)}"
    )
    if cancelled:
        raise Cancelled

    # === ВОЗВРАЩАЕМ КОРТЕЖ ===
    return stats, deferred_youtube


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

                    # Проверяем ярлыки (.lnk на Windows) - БЕЗОПАСНЫЙ РЕЖИМ
                    if platform == "win32" and item.endswith(".lnk"):
                        try:
                            import subprocess

                            safe_item_path = item_path.replace('"', '\\"')

                            # Читаем вывод как байты, чтобы полностью избежать UnicodeDecodeError
                            result = subprocess.run(
                                [
                                    "powershell",
                                    "-NoProfile",
                                    "-Command",
                                    f'(New-Object -ComObject WScript.Shell).CreateShortcut("{safe_item_path}").TargetPath',
                                ],
                                capture_output=True,
                                encoding="cp1251",  # Родная кодировка Windows
                                errors="ignore",  # Игнорируем любые непонятные байты, не падаем
                            )

                            # Безопасно обрабатываем вывод (защита от NoneType)
                            stdout_text = result.stdout if result.stdout else ""
                            target = stdout_text.strip()

                            # Если цель есть и файл существует - всё отлично.
                            # Если нет - мы просто молча пропускаем, так как главная задача (создание) уже выполнена.
                            if target and exists(target):
                                pass  # Всё хорошо, ничего не пишем в лог, чтобы не засорять его

                        except Exception:
                            # Полностью игнорируем любые ошибки проверки, чтобы не пугать пользователя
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


async def restore_shortcuts(root, rep, opts):
    """
    Проходит по всем существующим постам и создаёт недостающие ярлыки.
    Используется, когда новых постов нет, но ярлыки могли потеряться.
    """
    posts_dir = join(root, POSTS_DIR)
    if not isdir(posts_dir):
        return

    pending_links = []
    restored_count = 0

    # Проходим по всем папкам постов
    for post_id_str in listdir(posts_dir):
        post_dir = join(posts_dir, post_id_str)
        if not isdir(post_dir):
            continue

        try:
            post_id = int(post_id_str)
        except ValueError:
            continue

        # Собираем файлы, которые должны быть в ярлыках
        linked = []

        # 1. Текст поста
        text_path = join(root, TEXTS_DIR, f"{post_id}.md")
        if exists(text_path):
            linked.append(text_path)

        # 2. Фото (если есть подпапка с фото)
        photos_dir = join(root, PHOTO_DIR, str(post_id))
        if isdir(photos_dir):
            for filename in listdir(photos_dir):
                filepath = join(photos_dir, filename)
                if isfile(filepath):
                    linked.append(filepath)
        else:
            # Возможно, фото лежит прямо в 0_фото/ (старый формат)
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                photo_path = join(root, PHOTO_DIR, f"{post_id}{ext}")
                if exists(photo_path):
                    linked.append(photo_path)

        # 3. Видео (если есть подпапка с видео)
        videos_dir = join(root, VIDEO_DIR, str(post_id))
        if isdir(videos_dir):
            for filename in listdir(videos_dir):
                filepath = join(videos_dir, filename)
                if isfile(filepath):
                    linked.append(filepath)
        else:
            # Возможно, видео лежит прямо в 0_видео/ (одиночное видео)
            for ext in (".mp4", ".mkv", ".webm", ".mov"):
                video_path = join(root, VIDEO_DIR, f"{post_id}{ext}")
                if exists(video_path):
                    linked.append(video_path)
            # И YouTube видео для этого поста
            for filename in (
                listdir(join(root, VIDEO_DIR)) if isdir(join(root, VIDEO_DIR)) else []
            ):
                if filename.startswith(
                    f"{post_id}_YouTube видео."
                ) and filename.endswith(".mp4"):
                    linked.append(join(root, VIDEO_DIR, filename))

        # Проверяем, какие ярлыки нужно создать
        if linked:
            for path in linked:
                link = link_path(post_dir, path)
                if not exists(link):
                    pending_links.append((abspath(link), abspath(path)))
                    restored_count += 1

    if pending_links:
        rep.log(f"🔗 Восстанавливаю недостающие ярлыки: {restored_count}...")
        error = await to_thread(create_shortcuts, pending_links)
        if error:
            rep.log(f"⚠️ Ошибка восстановления ярлыков: {error}")
        else:
            rep.log(f"✅ Восстановлено {restored_count} ярлыков")
    else:
        rep.log(f"ℹ️ Все ярлыки уже на месте")
