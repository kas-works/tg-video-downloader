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


def save_last_run(root, data):
    """Сохраняет информацию о последнем запуске (атомарно, с обработкой блокировок)."""
    import json
    import time
    from pathlib import Path

    path = Path(root) / "0_last_run.json"
    tmp = path.with_suffix(".json.tmp")

    # Записываем во временный файл
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    # Пытаемся переименовать с повторными попытками
    max_attempts = 5
    for attempt in range(max_attempts):
        try:
            tmp.replace(path)  # Атомарная замена
            return
        except PermissionError:
            if attempt < max_attempts - 1:
                time.sleep(0.5)  # Ждём полсекунды и пробуем снова
                continue
            else:
                # Если не удалось после 5 попыток — используем обычную запись
                try:
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False, indent=2)
                except Exception as e:
                    print(f"⚠️ Не удалось сохранить last_run: {e}")
                finally:
                    # Удаляем временный файл, если он остался
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except Exception:
                            pass
                return
        except Exception as e:
            print(f"⚠️ Ошибка при сохранении last_run: {e}")
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass
            return
