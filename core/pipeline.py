from asyncio import to_thread

from core.common import DateRange
from core.media import save_media
from core.navigator import build_navigator
from core.notify import notify_finished, notify_start
from core.posts import save_posts
from core.tidy import tidy_texts
from core.utils import channel_folder


def scope_label(limit):
    """Что запрашивали в этом запуске: подпись для заметки в навигаторе."""
    if isinstance(limit, DateRange):
        return f"период {limit.label()}"
    if limit:
        return f"последние {limit} постов"
    return "все посты"


async def download_channel(client, entity, opts, rep):
    """Полный цикл для одного канала: проверка → скачивание → навигатор → уведомление."""
    from os.path import isdir, join

    from core.layout import NAV_NAME, POSTS_DIR
    from core.notify import notify_finished, notify_start
    from core.posts import (
        iter_posts,  # если iter_posts лежит в другом файле — поправь импорт
    )

    title = getattr(entity, "title", str(entity.id))
    rep.log(f"Канал: {title}")
    result = {"texts": None, "media": None}
    root = channel_folder(opts.out_dir, entity)

    if not hasattr(opts, "touched"):
        opts.touched = set()
    if not hasattr(opts, "fresh"):
        opts.fresh = set()

    # ----- 1. Предварительная проверка: сколько новых постов -----
    # Пост считаем уже скачанным, если есть папка 0_посты/{id}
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
        new_ids = None  # неизвестно — будем качать как обычно

    new_count = len(new_ids) if new_ids is not None else None
    channel_exists = isdir(root)

    # ----- 2. Уведомление о старте (только если есть что качать) -----
    if new_count == 0 and channel_exists:
        # Ничего нового — сразу финальное уведомление, без скачивания
        rep.log("Новых постов нет, скачивание не требуется.")
        nav_path = join(root, NAV_NAME)
        notify_finished(
            title,
            root,
            entity.id,
            downloaded=0,
            navigator_path=nav_path if isdir(root) else None,
        )
        rep.log("Готово.")
        return result

    if new_count and new_count > 0 and channel_exists:
        notify_start(title, new_count=new_count)
    else:
        notify_start(title)  # новый канал или не удалось посчитать

    # ----- 3. Обычное скачивание -----
    if not opts.dry_run:
        rep.log("Строю навигатор...")
        try:
            from core.common import DateRange

            # Если задан период дат, передаем его целиком.
            # Навигатор сам проверит даты и выделит все подходящие посты (даже старые).
            # Если задано "последние N", передаем только реально скачанные (fresh).
            if isinstance(opts.limit, DateRange):
                await to_thread(
                    build_navigator,
                    root,
                    rep,
                    opts.timezone,
                    selected=None,
                    date_range=opts.limit,
                )
            else:
                await to_thread(
                    build_navigator,
                    root,
                    rep,
                    opts.timezone,
                    selected=opts.fresh if opts.fresh else None,
                    date_range=None,
                )
        except PermissionError:
            rep.log(
                "Не удалось записать 0_navigator.xlsx: закройте его в Excel и повторите."
            )

    if opts.texts:
        rep.log("Сохраняю тексты постов...")
        result["texts"] = await save_posts(client, entity, opts, rep)
        rep.check()

    if opts.photos or opts.videos:
        rep.log("Скачиваю медиа...")
        result["media"] = await save_media(client, entity, opts, rep)
        rep.check()

    if not opts.dry_run:
        rep.log("Строю навигатор...")
        try:
            # Если был задан период дат, выделяем все посты, попавшие в этот период.
            # Если было задано "последние N", выделяем только те, что реально скачались.
            from core.common import DateRange

            if isinstance(opts.limit, DateRange):
                selected = opts.touched if opts.touched else None
            else:
                selected = opts.fresh if opts.fresh else None

            await to_thread(build_navigator, root, rep, opts.timezone, selected)
        except PermissionError:
            rep.log(
                "Не удалось записать 0_navigator.xlsx: закройте его в Excel и повторите."
            )

    # ----- 4. Финальное уведомление -----
    downloaded = len(getattr(opts, "fresh", set()))
    nav_path = join(root, NAV_NAME)

    notify_finished(
        title,
        root,
        entity.id,
        downloaded=downloaded,
        navigator_path=nav_path,
    )

    rep.log("Готово.")
    return result
