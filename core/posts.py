import re
from os import makedirs
from os.path import exists, join

from telethon.extensions import markdown as md

from core.layout import META_NAME, TEXTS_DIR
from core.meta import load_meta, save_meta
from core.protect import write_locked
from core.telegram import iter_posts, scan_size, step
from core.utils import channel_folder, is_skipped, make_title


def get_telegram_markdown(message) -> str:
    if not message:
        return ""

    # Берём самый сырой текст
    text = (
        getattr(message, "message", None)
        or getattr(message, "raw_text", None)
        or message.text
        or ""
    )
    if not text:
        return ""

    entities = message.entities or []
    return md.unparse(text, entities)


def clean_telegram_markdown(text: str) -> str:
    if not text:
        return text

    # 1. Убираем пробелы в конце строк
    text = re.sub(r"[ \t]+\n", "\n", text)

    # 2. Возвращаем закрывающие маркеры стилей на ту же строку
    text = re.sub(r"(\*\*)([^\n]+?)\n[ \t]*\*\*", r"\1\2\1\n", text)
    text = re.sub(r"(\*)([^\n]+?)\n[ \t]*\*", r"\1\2\1\n", text)
    text = re.sub(r"(~~)([^\n]+?)\n[ \t]*~~", r"\1\2\1\n", text)

    # 2.1 Выносим пробелы из-под маркеров: "**текст **" -> "**текст** "
    def _move_spaces(m):
        marker, inner = m.group(1), m.group(2)
        core = inner.strip(" \t")
        lead = inner[: len(inner) - len(inner.lstrip(" \t"))]
        trail = inner[len(inner.rstrip(" \t")) :]
        if not core:
            return lead + trail  # пустое выделение просто убираем
        return f"{lead}{marker}{core}{marker}{trail}"

    text = re.sub(r"(\*\*|~~)([^\n]+?)\1", _move_spaces, text)

    # 3. Убираем пустые ****
    text = re.sub(r"\*\*\*\*", "", text)

    # 4. Каждый перенос строки = новый абзац (пустая строка между ними)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n+", "\n\n", text)

    return text.strip()


async def save_posts(client, entity, opts, rep):
    """Тексты постов в «Текст постов» и данные постов в 0_meta.json."""
    root = channel_folder(opts.out_dir, entity)
    texts_dir = join(root, TEXTS_DIR)
    total, unit = await scan_size(client, entity, opts.limit)

    meta_path = join(root, META_NAME)
    meta = load_meta(meta_path)
    if not opts.dry_run:
        makedirs(texts_dir, exist_ok=True)

    done = count = 0
    try:
        async for group in iter_posts(client, entity, opts.limit):
            rep.check()
            done += step(group, opts.limit)

            post = next((m for m in group if m.text), None)
            if post and not any(is_skipped(m) for m in group):
                count += 1
                opts.touched.add(post.id)

                if not opts.dry_run:
                    text_path = join(texts_dir, f"{post.id}.md")
                    is_new = not exists(text_path)

                    # === ГЛАВНОЕ ИСПРАВЛЕНИЕ ===
                    # 1. Получаем текст со всеми маркерами Markdown (**, *, ссылки)
                    markdown_text = get_telegram_markdown(post)

                    # 2. Чиним возможные разрывы строк внутри маркеров
                    cleaned_markdown = clean_telegram_markdown(markdown_text)

                    # 3. Сохраняем.
                    # ВАЖНО: Если функция format_post в core.utils удаляет символы '*',
                    # её нужно будет отключить или изменить. Пока мы передаем ей уже готовый Markdown.
                    # final_text = (
                    #     cleaned_markdown
                    #     if "format_post" in globals()
                    #     else cleaned_markdown
                    # )
                    final_text = cleaned_markdown

                    write_locked(text_path, final_text)

                    if is_new:
                        opts.fresh.add(post.id)

                    meta.setdefault(str(post.id), {}).update(
                        {
                            "date": post.date.replace(tzinfo=None).isoformat(
                                timespec="minutes"
                            ),
                            "views": post.views or 0,
                            "title": make_title(post),
                            "length": len(cleaned_markdown),
                        }
                    )

            rep.progress(
                done, total, f"тексты: {unit} {done}/{total}, сохранено {count}"
            )
    finally:
        if not opts.dry_run:
            save_meta(meta_path, meta)

    if opts.dry_run:
        rep.log(f"Тексты (пробный режим): постов {count}")
    else:
        rep.log(f"Тексты: сохранено постов {count}")
    return count
