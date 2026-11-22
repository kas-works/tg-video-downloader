from asyncio import to_thread
from datetime import datetime

from core.common import DateRange
from core.media import save_media
from core.meta import save_last_run
from core.navigator import build_navigator, known_posts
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
    """Полный цикл для одного канала: порядок, тексты, медиа, навигатор.
    Возвращает {"texts": число постов или None, "media": статистика или None}.
    Остановка: rep.cancel() -> Cancelled."""
    title = getattr(entity, "title", str(entity.id))
    rep.log(f"Канал: {title}")
    result = {"texts": None, "media": None}
    root = channel_folder(opts.out_dir, entity)

    # какие посты уже лежали в папке до этого запуска: нужно, чтобы потом показать «уже скачано»
    known_before = await to_thread(known_posts, root)
    opts.touched.clear()
    opts.fresh.clear()

    if not opts.dry_run:
        # тексты из старых мест переезжают в «Текст постов», копии в папках постов убираются
        await to_thread(tidy_texts, root, rep)
        rep.check()

    if opts.texts:
        rep.log("Сохраняю тексты постов...")
        result["texts"] = await save_posts(client, entity, opts, rep)
        rep.check()

    if opts.photos or opts.videos:
        rep.log("Скачиваю медиа...")
        result["media"] = await save_media(client, entity, opts, rep)
        rep.check()

    if not opts.dry_run:
        selected = sorted(
            opts.touched
        )  # последняя выборка: посты, которые запрошены в этом запуске
        # «уже скачано» = запрошено, было в папке раньше и ничего нового для него не скачано
        already = sorted((opts.touched & known_before) - opts.fresh)
        await to_thread(
            save_last_run,
            root,
            {
                "when": datetime.now().isoformat(timespec="seconds"),
                "scope": scope_label(opts.limit),
                "requested": len(selected),
                "selected": selected,
                "already": already,
            },
        )
        if already:
            rep.log(
                f"Уже скачано раньше: {len(already)} из {len(selected)} запрошенных постов."
            )

        rep.log("Строю навигатор...")
        try:
            await to_thread(build_navigator, root, rep, opts.timezone, selected)
        except PermissionError:
            rep.log(
                "Не удалось записать 0_navigator.xlsx: закройте его в Excel и повторите."
            )

    rep.log("Готово.")
    return result
