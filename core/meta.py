from json import JSONDecodeError, dump, load
from os import replace as replace_file
from os.path import exists, join

from core.layout import LAST_RUN_NAME


def load_meta(path):
    """Читает 0_meta.json: {id поста: {date, views, title, length}}."""
    if not exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return load(f)
    except (JSONDecodeError, OSError):
        return {}


def save_meta(path, meta):
    """Пишет через временный файл, чтобы не получить обрезанный JSON."""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        dump(meta, f, ensure_ascii=False, indent=1)
    replace_file(tmp, path)


def load_last_run(root):
    """Состояние последнего запуска в папке канала: {preview, preview_file, ...}.
    Нет файла или он повреждён -> {}, как при первом запуске."""
    return load_meta(join(root, LAST_RUN_NAME))


def save_last_run(root, last):
    """Сохраняет состояние последнего запуска атомарно."""
    save_meta(join(root, LAST_RUN_NAME), last)
