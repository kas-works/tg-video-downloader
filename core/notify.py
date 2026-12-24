import os
import threading
from pathlib import Path

from win11toast import toast

from core.avatars import channel_avatar_file

APP_ID = "Telegram Downloader"


def _open_path(path: str) -> None:
    try:
        os.startfile(path)
    except Exception:
        pass


def _resolve_navigator(folder: str, stable_nav: str | None) -> str | None:
    """Путь к навигатору с выделением при клике на уведомление."""
    try:
        from core.common import Reporter
        from core.navigator import open_navigator_with_emphasis
        from core.tz import DEFAULT_TZ

        # Создаем временный reporter (логи никуда не идут)
        temp_rep = Reporter(on_log=lambda msg: None)

        # Создаем preview с выделением
        path = open_navigator_with_emphasis(folder, temp_rep, DEFAULT_TZ)
        if path and Path(path).exists():
            return path
    except Exception:
        pass

    # Если не удалось создать preview, возвращаем обычный навигатор
    return stable_nav if stable_nav and Path(stable_nav).exists() else None


def notify_start(channel_title: str, new_count: int | None = None) -> None:
    """Уведомление о начале скачивания."""
    if new_count is None:
        title = "Начинаю скачивание"
        message = f"Канал «{channel_title}»"
    else:
        title = f"Появились {new_count} новых постов!"
        message = f"Начинаю скачивание\nКанал «{channel_title}»"

    def _show():
        try:
            toast(
                title,
                message,
                app_id=APP_ID,
                duration="short",
                on_dismissed=lambda *args: None,
            )
        except Exception:
            pass

    threading.Thread(target=_show, daemon=True).start()


def notify_finished(
    channel_title: str,
    channel_folder: str | Path,
    channel_id: int | str,
    downloaded: int = 0,
    navigator_path: str | Path | None = None,
    emphasized_count: int = 0,
    scope_text: str = "",
) -> None:
    """Финальное уведомление с кнопками.
    Кнопка «Открыть навигатор» одноразовая: после нажатия уведомление
    пересоздаётся уже без неё."""
    folder = str(Path(channel_folder).resolve())
    stable_nav = str(Path(navigator_path).resolve()) if navigator_path else None
    avatar = channel_avatar_file(channel_id)

    # Формируем текст уведомления
    if downloaded == 0:
        title = f"Папка канала «{channel_title}» уже сохранена"
        if emphasized_count > 0 and scope_text:
            message = f"Скачано: 0 новых постов\nВ навигаторе выделено {emphasized_count} постов ({scope_text})"
        else:
            message = "Скачано: 0 постов"
    else:
        title = f"Папка канала «{channel_title}» обновлена"
        if emphasized_count > 0 and scope_text:
            message = f"Скачано {downloaded} новых постов\nВ навигаторе выделено {emphasized_count} постов ({scope_text})"
        else:
            message = f"Скачано {downloaded} новых постов"

    def _buttons(with_navigator: bool):
        buttons = [
            {
                "activationType": "protocol",
                "arguments": "http:open_folder",
                "content": "Открыть папку канала",
            }
        ]
        if with_navigator:
            buttons.append(
                {
                    "activationType": "protocol",
                    "arguments": "http:open_navigator",
                    "content": "Открыть навигатор",
                }
            )
        return buttons

    def _replace_without_navigator():
        """Показываем то же уведомление, но без кнопки навигатора."""

        def _show():
            try:
                toast(
                    title,
                    f"{message}\nНавигатор открыт",
                    icon=avatar,
                    app_id=APP_ID,
                    duration="short",
                    buttons=_buttons(False),
                    on_click=lambda args: _open_path(folder),
                    on_dismissed=lambda *args: None,
                )
            except Exception:
                pass

        threading.Thread(target=_show, daemon=True).start()

    def on_click(args):
        action = args.get("arguments", "")
        if action == "http:open_navigator":
            path = _resolve_navigator(folder, stable_nav)
            _open_path(path or folder)
            _replace_without_navigator()  # кнопка «исчезает»
        else:
            _open_path(folder)

    def _show():
        try:
            toast(
                title,
                message,
                icon=avatar,
                app_id=APP_ID,
                buttons=_buttons(bool(stable_nav and Path(stable_nav).exists())),
                on_click=on_click,
                on_dismissed=lambda *args: None,
            )
        except Exception:
            pass

    threading.Thread(target=_show, daemon=True).start()
