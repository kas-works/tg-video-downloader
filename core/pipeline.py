from asyncio import to_thread
from os import makedirs
from os.path import abspath, exists, isdir, join

from core.common import Cancelled, DateRange
from core.layout import META_NAME, NAV_NAME, PHOTO_DIR, POSTS_DIR, TEXTS_DIR, VIDEO_DIR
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

                # === УЛУЧШЕННАЯ ПРОВЕРКА ===
                # Проверяем не только папку поста, но и наличие медиафайлов
                post_dir = join(root, POSTS_DIR, str(post_id))
                photos_dir = join(root, PHOTO_DIR, str(post_id))
                videos_dir = join(root, VIDEO_DIR, str(post_id))

                # Считаем, что пост скачан, если:
                # 1. Есть папка поста И
                # 2. Есть хотя бы один медиафайл (фото или видео) ИЛИ есть текст
                post_exists = isdir(post_dir)
                has_media = (
                    isdir(photos_dir)
                    and any(
                        f.endswith((".jpg", ".jpeg", ".png", ".webp"))
                        for f in listdir(photos_dir)
                        if isfile(join(photos_dir, f))
                    )
                ) or (
                    isdir(videos_dir)
                    and any(
                        f.endswith((".mp4", ".mkv", ".webm", ".mov"))
                        for f in listdir(videos_dir)
                        if isfile(join(videos_dir, f))
                    )
                )
                has_text = exists(join(root, TEXTS_DIR, f"{post_id}.md"))

                # Если папки поста нет ИЛИ нет ни медиа, ни текста — считаем пост новым
                if not post_exists or (not has_media and not has_text):
                    new_ids.append(post_id)
                # =================================
        except Exception as error:
            rep.log(f"Не удалось выполнить предварительную проверку: {error}")
            new_ids = None

        new_count = len(new_ids) if new_ids is not None else None
        channel_exists = isdir(root)

        if new_count == 0 and channel_exists:
            rep.log("Новых постов нет, скачивание не требуется.")

            # === НОВОЕ: Даже если нет новых постов, сохраняем информацию о выделении ===
            if isinstance(opts.limit, DateRange) and not opts.dry_run:
                rep.log("🔍 Определяю посты указанного периода для выделения...")
                try:
                    from core.meta import load_last_run, save_last_run
                    from core.navigator import collect, to_row

                    data = await to_thread(collect, root, rep, opts.timezone)
                    emphasized_ids = []

                    if data:
                        for post_id in data.post_ids:
                            date, _, _, _ = to_row(data.entries[post_id], opts.timezone)
                            if date is not None:
                                if opts.limit.start <= date.date() <= opts.limit.end:
                                    emphasized_ids.append(post_id)

                    scope_text = f"период {opts.limit.label()}"

                    last_run = load_last_run(root)
                    last_run["emphasized_ids"] = emphasized_ids
                    last_run["scope_text"] = scope_text
                    save_last_run(root, last_run)

                    rep.log(
                        f"🎯 В навигаторе будет выделено {len(emphasized_ids)} постов ({scope_text})"
                    )
                    rep.log(f"💡 Нажмите «Открыть навигатор», чтобы увидеть их")
                except Exception as e:
                    rep.log(f"⚠️ Не удалось подготовить выделение: {e}")

            # === НОВОЕ: Проверяем и восстанавливаем ярлыки для существующих постов ===
            if not opts.dry_run:
                from core.media import restore_shortcuts

                await restore_shortcuts(root, rep, opts)
            # ========================================================================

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
                    opts.fresh.add(post_id)
                    continue

                rep.log(f"  [{idx}/{len(deferred_youtube)}] Скачиваю: {url}")

                # === Определяем, куда класть YouTube видео ===
                post_video_dir = join(root, VIDEO_DIR, str(post_id))
                if isdir(post_video_dir):
                    yt_output_dir = post_video_dir
                else:
                    yt_output_dir = join(root, VIDEO_DIR)

                def yt_log(msg: str):
                    rep.log(f"    {msg}")

                final_path, navigator_title = await to_thread(
                    download_video,
                    url=url,
                    output_dir=yt_output_dir,
                    post_id=post_id,
                    progress_callback=None,
                    timeout_callback=lambda sec: rep.log(f"    ⏳ Ожидание YouTube..."),
                    skip_live=True,
                    check_cancel=rep.check,
                    log_callback=yt_log,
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

                    # === СОЗДАЕМ ЯРЛЫКИ В ПАПКЕ ПОСТА ===
                    post_dir = join(root, POSTS_DIR, str(post_id))
                    makedirs(post_dir, exist_ok=True)

                    links_to_create = []

                    link = link_path(post_dir, final_path)
                    if not exists(link):
                        links_to_create.append((abspath(link), abspath(final_path)))

                    text_path = join(root, TEXTS_DIR, f"{post_id}.md")
                    if exists(text_path):
                        text_link = link_path(post_dir, text_path)
                        if not exists(text_link):
                            links_to_create.append(
                                (abspath(text_link), abspath(text_path))
                            )

                    if links_to_create:
                        error = create_shortcuts(links_to_create)
                        if error:
                            rep.log(
                                f"  ⚠️ Ошибка создания ярлыков для поста {post_id}: {error}"
                            )
                        else:
                            rep.log(
                                f"  🔗 Пост {post_id}: создано {len(links_to_create)} ярлыков"
                            )
                    else:
                        rep.log(f"  ℹ️ Пост {post_id}: ярлыки уже существуют")

                    rep.log(f"  ✅ Успешно: {navigator_title}")
                else:
                    error_msg = navigator_title or "Неизвестная ошибка"
                    if error_msg.startswith("❌"):
                        error_msg = error_msg[1:].strip()
                    rep.log(f"  ❌ {error_msg}")

            rep.log(
                f"Этап 4 завершен. Успешно: {success_count}, уже было: {skipped_count}, из {len(deferred_youtube)}"
            )

        # ----- 5. Этап 5: Финальное обновление Навигатора -----
        emphasized_count = 0
        scope_text = ""

        if not opts.dry_run:
            rep.log("Этап 5: Финальное обновление навигатора...")

            # Определяем, какие посты выделять
            emphasized_ids = []

            if isinstance(opts.limit, DateRange):
                # Для периода: собираем ВСЕ посты этого диапазона
                from core.navigator import collect, to_row

                data = await to_thread(collect, root, rep, opts.timezone)
                rep.log(
                    f"🔍 ОТЛАДКА: собрано постов в навигаторе: {len(data.post_ids) if data else 0}"
                )

                if data:
                    for post_id in data.post_ids:
                        date, _, _, _ = to_row(data.entries[post_id], opts.timezone)
                        if date is not None:
                            if opts.limit.start <= date.date() <= opts.limit.end:
                                emphasized_ids.append(post_id)
                scope_text = f"период {opts.limit.label()}"
                rep.log(f"🔍 ОТЛАДКА: найдено постов в периоде: {len(emphasized_ids)}")
            else:
                # Для "последних N постов": только те, что реально скачались
                emphasized_ids = list(opts.fresh) if opts.fresh else []
                scope_text = (
                    f"последние {len(emphasized_ids)} постов" if emphasized_ids else ""
                )

            # Сохраняем информацию о выделении в last_run
            from core.meta import load_last_run, save_last_run

            last_run = load_last_run(root)
            last_run["emphasized_ids"] = emphasized_ids
            last_run["scope_text"] = scope_text
            save_last_run(root, last_run)

            # === ОТЛАДКА: проверяем сохранение ===
            rep.log(
                f"🔍 ОТЛАДКА: сохранено emphasized_ids={len(emphasized_ids)} постов"
            )
            rep.log(f"🔍 ОТЛАДКА: scope_text='{scope_text}'")
            # =====================================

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
                rep.log("✅ Навигатор обновлен.")

                # Логируем информацию о выделении
                emphasized_count = len(emphasized_ids)
                if emphasized_count > 0:
                    rep.log(
                        f"🎯 В навигаторе выделено {emphasized_count} постов ({scope_text})"
                    )
                    rep.log(f"💡 Нажмите «Открыть навигатор», чтобы увидеть их")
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
            emphasized_count=emphasized_count,
            scope_text=scope_text,
        )
        rep.log("Готово.")
        return result

    except Cancelled:
        rep.log("⚠️ Скачивание остановлено пользователем!")

        # Если есть скачанные посты, обновляем навигатор, чтобы показать их
        if opts.fresh or opts.touched:
            rep.log("📊 Обновляю навигатор с уже скачанными постами...")
            try:
                selected = opts.fresh if opts.fresh else opts.touched
                date_range = opts.limit if isinstance(opts.limit, DateRange) else None

                await to_thread(
                    build_navigator,
                    root,
                    rep,
                    opts.timezone,
                    selected,
                    date_range=date_range,
                    deferred_youtube=None,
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
