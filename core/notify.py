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


def notify_start(channel_title: str, new_count: int | None = None) -> None:
    """
    Уведомление о начале скачивания.
    new_count — сколько новых постов нашли при проверке.
    """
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
) -> None:
    """
    Финальное уведомление с кнопками.
    """
    folder = str(Path(channel_folder).resolve())
    nav = str(Path(navigator_path).resolve()) if navigator_path else None
    avatar = channel_avatar_file(channel_id)

    if downloaded == 0:
        title = f"Папка канала «{channel_title}» уже сохранена"
        message = "Скачано: 0 постов"
    else:
        title = f"Папка канала «{channel_title}» обновлена"
        message = f"Скачано {downloaded} новых постов"

    buttons = [
        {
            "activationType": "protocol",
            "arguments": "http:open_folder",
            "content": "Открыть папку канала",
        }
    ]
    if nav and Path(nav).exists():
        buttons.append(
            {
                "activationType": "protocol",
                "arguments": "http:open_navigator",
                "content": "Открыть навигатор",
            }
        )

    def on_click(args):
        action = args.get("arguments", "")
        if action == "http:open_folder":
            _open_path(folder)
        elif action == "http:open_navigator" and nav:
            _open_path(nav)
        else:
            _open_path(folder)

    def _show():
        try:
            toast(
                title,
                message,
                icon=avatar,
                app_id=APP_ID,
                buttons=buttons,
                on_click=on_click,
                on_dismissed=lambda *args: None,
            )
        except Exception:
            pass

    threading.Thread(target=_show, daemon=True).start()
