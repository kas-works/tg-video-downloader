from asyncio import to_thread
from os import makedirs
from os.path import abspath, exists, isdir, join

from core.common import Cancelled, DateRange
from core.layout import META_NAME, NAV_NAME, POSTS_DIR, VIDEO_DIR
from core.media import create_shortcuts, link_path, save_media
from core.meta import load_meta, save_meta
from core.navigator import build_navigator
from core.notify import notify_finished, notify_start
from core.posts import iter_posts, save_posts

# from core.tidy import tidy_texts
from core.utils import channel_folder, make_title
from core.ytdlp_manager import download_video


def cleanup_temp_files(root: str, rep):
    """Удаляет все недокачанные .part файлы при принудительной остановке."""
    import os

    cleaned = 0
    for dirpath, _, filenames in os.walk(root):
        for filename in filenames:
            if filename.endswith(".part"):
                filepath = os.path.join(dirpath, filename)
                try:
                    os.remove(filepath)
                    cleaned += 1
                except Exception:
                    pass
    if cleaned > 0:
        rep.log(f"🧹 Очищено недокачанных временных файлов: {cleaned}")


def find_existing_youtube_video(root: str, post_id: int):
    """
    Быстро проверяет, есть ли уже скачанное YouTube-видео для этого поста.
    Возвращает путь к файлу, если он найден и валидный (размер > 100 КБ).
    Возвращает None, если файла нет или он битый.
    """
    from os import listdir
    from os.path import getsize, isfile, join

    from core.layout import VIDEO_DIR

    video_dir = join(root, VIDEO_DIR)
    prefix = f"{post_id}_YouTube видео."

    try:
        for filename in listdir(video_dir):
            if filename.startswith(prefix) and filename.endswith(".mp4"):
                filepath = join(video_dir, filename)
                if isfile(filepath):
                    # Проверяем размер: видео меньше 100 КБ считаем битым
                    size = getsize(filepath)
                    if size > 100 * 1024:  # > 100 КБ
                        return filepath
                    else:
                        # Файл есть, но он битый — удаляем, чтобы перекачать
                        try:
                            import os

                            os.remove(filepath)
                        except Exception:
                            pass
                        return None
    except Exception:
        pass

    return None


def scope_label(limit):
    """Что запрашивали в этом запуске: подпись для заметки в навигаторе."""
    if isinstance(limit, DateRange):
        return f"период {limit.label()}"
    if limit:
        return f"последние {limit} постов"
    return "все посты"


async def download_channel(client, entity, opts, rep, yt_rep=None):
    """Полный цикл: Тексты → Медиа ТГ → Черновой навигатор → YouTube → Финальный навигатор."""
    title = getattr(entity, "title", str(entity.id))
    rep.log(f"Канал: {title}")
    result = {"texts": None, "media": None}
    root = channel_folder(opts.out_dir, entity)

    if not hasattr(opts, "touched"):
        opts.touched = set()
    if not hasattr(opts, "fresh"):
        opts.fresh = set()

    try:
        # ----- 1. Предварительная проверка: сколько новых постов -----
        new_ids = []
        try:
            async for group in iter_posts(client, entity, opts.limit):
                rep.check()
                post = next((m for m in group if getattr(m, "text", None)), None)
                post_id = post.id if post else group[0].id
                if not isdir(join(root, POSTS_DIR, str(post_id))):
                    new_ids.append(post_id)
        except Exception as error:
            rep.log(f"Не удалось выполнить предварительную проверку: {error}")
            new_ids = None

        new_count = len(new_ids) if new_ids is not None else None
        channel_exists = isdir(root)

        if new_count == 0 and channel_exists:
            rep.log("Новых постов нет, скачивание не требуется.")
            notify_finished(
                title,
                root,
                entity.id,
                downloaded=0,
                navigator_path=join(root, NAV_NAME) if isdir(root) else None,
            )
            return result

        if new_count and new_count > 0 and channel_exists:
            notify_start(title, new_count=new_count)
        else:
            notify_start(title)

        # ----- 2. Этап 1: Тексты и Медиа Telegram (Быстро) -----
        if opts.texts:
            rep.log("Этап 1: Сохраняю тексты постов...")
            result["texts"] = await save_posts(client, entity, opts, rep)
            rep.check()

        deferred_youtube = []
        if opts.photos or opts.videos or opts.download_youtube:
            rep.log("Этап 2: Скачиваю медиа из Telegram (фото и видео)...")
            stats, deferred_youtube = await save_media(
                client, entity, opts, rep, yt_rep
            )
            result["media"] = stats
            rep.check()

        # ----- 3. Этап 3: Черновой Навигатор (Мгновенно) -----
        if not opts.dry_run:
            rep.log("Этап 3: Строю черновой навигатор (можно открывать)...")
            try:
                selected = (
                    opts.touched
                    if isinstance(opts.limit, DateRange)
                    else (opts.fresh if opts.fresh else None)
                )

                await to_thread(
                    build_navigator,
                    root,
                    rep,
                    opts.timezone,
                    selected,
                    date_range=opts.limit
                    if isinstance(opts.limit, DateRange)
                    else None,
                    deferred_youtube=deferred_youtube,
                )
            except PermissionError:
                rep.log("Не удалось записать черновой навигатор: закройте его в Excel.")

        # ----- 4. Этап 4: Фоновое скачивание YouTube -----
        if deferred_youtube and not opts.dry_run:
            rep.log(
                f"Этап 4: Фоновая загрузка {len(deferred_youtube)} видео YouTube..."
            )

            success_count = 0
            skipped_count = 0
            for idx, task in enumerate(deferred_youtube, 1):
                rep.check()
                post_id, url, post, group = (
                    task["post_id"],
                    task["url"],
                    task["post"],
                    task["group"],
                )

                # === БЫСТРАЯ ПРОВЕРКА: есть ли уже файл? ===
                existing_file = find_existing_youtube_video(root, post_id)
                if existing_file:
                    skipped_count += 1
                    rep.log(
                        f"  ⏭️ [{idx}/{len(deferred_youtube)}] Уже скачано, пропускаю: {post_id}"
                    )
                    # Добавляем пост в opts.fresh, чтобы он попал в навигатор
                    opts.fresh.add(post_id)
                    continue
                # ===============================================

                rep.log(f"  [{idx}/{len(deferred_youtube)}] Скачиваю: {url}")

                final_path, navigator_title = await to_thread(
                    download_video,
                    url=url,
                    output_dir=join(root, VIDEO_DIR),
                    post_id=post_id,
                    progress_callback=None,
                    timeout_callback=lambda sec: rep.log(f"  ⏳ Ожидание YouTube..."),
                    skip_live=True,
                    check_cancel=rep.check,
                )

                if final_path:
                    success_count += 1
                    opts.fresh.add(post_id)

                    current_meta = load_meta(join(root, META_NAME))
                    source = post or group[0]
                    meta_title = (
                        f"{make_title(post) if post else ''} | {navigator_title}".strip(
                            " |"
                        )
                    )
                    current_meta.setdefault(str(post_id), {}).update(
                        {
                            "date": source.date.replace(tzinfo=None).isoformat(
                                timespec="minutes"
                            ),
                            "views": source.views or 0,
                            "title": meta_title,
                        }
                    )
                    save_meta(join(root, META_NAME), current_meta)

                    post_dir = join(root, POSTS_DIR, str(post_id))
                    makedirs(post_dir, exist_ok=True)
                    link = link_path(post_dir, final_path)
                    if not exists(link):
                        create_shortcuts([(abspath(link), abspath(final_path))])

                    rep.log(f"  ✅ Успешно: {navigator_title}")
                else:
                    # === ИСПРАВЛЕНИЕ: Показываем конкретную причину ошибки ===
                    error_msg = navigator_title or "Неизвестная ошибка"
                    rep.log(f"  ❌ {error_msg}")

            rep.log(
                f"Этап 4 завершен. Успешно: {success_count}, уже было: {skipped_count}, из {len(deferred_youtube)}"
            )

        # ----- 5. Этап 5: Финальное обновление Навигатора -----
        if not opts.dry_run:
            rep.log("Этап 5: Финальное обновление навигатора...")
            try:
                selected = (
                    opts.touched
                    if isinstance(opts.limit, DateRange)
                    else (opts.fresh if opts.fresh else None)
                )

                await to_thread(
                    build_navigator,
                    root,
                    rep,
                    opts.timezone,
                    selected,
                    date_range=opts.limit
                    if isinstance(opts.limit, DateRange)
                    else None,
                    deferred_youtube=None,
                )
            except PermissionError:
                rep.log(
                    "⚠️ Навигатор открыт в Excel! Данные сохранены в память. Перезапустите просмотр после закрытия Excel."
                )

        # ----- 6. Финальное уведомление -----
        downloaded = len(getattr(opts, "fresh", set()))
        notify_finished(
            title,
            root,
            entity.id,
            downloaded=downloaded,
            navigator_path=join(root, NAV_NAME),
        )
        rep.log("Готово.")
        return result

    except Cancelled:
        rep.log("⚠️ Скачивание остановлено пользователем!")

        # Если есть скачанные посты, обновляем навигатор, чтобы показать их
        if opts.fresh or opts.touched:
            rep.log("📊 Обновляю навигатор с уже скачанными постами...")
            try:
                # Выделяем только те посты, которые реально успели скачаться
                selected = opts.fresh if opts.fresh else opts.touched

                # Безопасно определяем date_range
                date_range = opts.limit if isinstance(opts.limit, DateRange) else None

                await to_thread(
                    build_navigator,
                    root,
                    rep,
                    opts.timezone,
                    selected,
                    date_range=date_range,  # <-- Передаем переменную, а не выражение
                    deferred_youtube=None,  # Не показываем заглушки для YouTube
                )
                rep.log("✅ Навигатор обновлен с уже скачанными постами.")
            except PermissionError:
                rep.log(
                    "⚠️ Навигатор открыт в Excel! Закройте Excel и нажмите 'Открыть навигатор' в программе."
                )
            except Exception as e:
                rep.log(f"⚠️ Не удалось обновить навигатор: {e}")

        rep.log("🧹 Очищаю временные и недокачанные файлы...")
        cleanup_temp_files(root, rep)
        rep.progress(100, 100, "Остановлено")
        raise
