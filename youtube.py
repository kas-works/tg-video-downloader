import logging
import os
import re
import shutil
from typing import Optional

import yt_dlp

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - [YouTubeDownloader] - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler("youtube_download.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)


def sanitize_filename(name: str) -> str:
    """Очищает имя файла от запрещенных в Windows символов."""
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()


def check_ffmpeg() -> bool:
    """Проверяет, доступен ли ffmpeg в системе."""
    if shutil.which("ffmpeg") is None:
        logging.error("❌ КРИТИЧЕСКАЯ ОШИБКА: FFmpeg не найден в системе!")
        logging.error(
            "Для скачивания 1080p (склейки видео и аудио) необходимо установить FFmpeg."
        )
        logging.error(
            "Скачайте сборку с https://www.gyan.dev/ffmpeg/builds/ и добавьте её в PATH."
        )
        return False
    return True


def download_youtube_video(
    url: str, output_dir: str, filename_prefix: str = ""
) -> bool:
    """
    Скачивает видео с YouTube, максимально стараясь получить 1080p.
    Честно сообщает в лог, если 1080p был недоступен и скачалось меньшее качество.
    """
    if not check_ffmpeg():
        return False

    if not os.path.exists(output_dir):
        os.makedirs(output_dir, exist_ok=True)

    # СТРОГАЯ логика выбора формата:
    # 1. Идеал: 1080p видео (mp4) + лучшее аудио (m4a)
    # 2. Запасной: лучшее видео ДО 1080p (mp4) + лучшее аудио
    # 3. Аварийный: лучшее единое видео ДО 1080p (если раздельных потоков нет)
    format_string = (
        "bestvideo[height=1080][ext=mp4]+bestaudio[ext=m4a]/"
        "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/"
        "bestvideo[height<=1080]+bestaudio/"
        "best[height<=1080]"
    )

    ydl_opts = {
        "format": format_string,
        "merge_output_format": "mp4",  # Принудительно склеиваем в mp4
        "outtmpl": os.path.join(output_dir, f"{filename_prefix}_%(title)s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "progress_hooks": [lambda d: _progress_hook(d, url)],
    }

    try:
        logging.info(f"Начало обработки: {url}")

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)

            if info:
                # ЧИТАЕМ РЕАЛЬНЫЕ ДАННЫЕ СКАЧАННОГО ФАЙЛА
                actual_height = info.get("height")
                format_note = info.get("format_note", "Unknown")
                title = sanitize_filename(info.get("title", "video"))

                if actual_height == 1080:
                    logging.info(
                        f"✅ УСПЕХ: Видео '{title}' скачано в целевом качестве 1080p (Формат: {format_note})"
                    )
                    return True
                elif actual_height and actual_height < 1080:
                    logging.warning(
                        f"⚠️ ВНИМАНИЕ: 1080p не был доступен для '{title}'. Скачано лучшее доступное: {actual_height}p (Формат: {format_note})"
                    )
                    return True  # Возвращаем True, так как скачивание все равно состоялось успешно
                else:
                    logging.info(
                        f"✅ УСПЕХ: Видео '{title}' скачано. Разрешение: {actual_height}p (Формат: {format_note})"
                    )
                    return True

    except yt_dlp.utils.DownloadError as e:
        error_msg = str(e).lower()
        if (
            "private" in error_msg
            or "unavailable" in error_msg
            or "does not exist" in error_msg
        ):
            logging.error(
                f"❌ ОШИБКА: Видео недоступно, удалено или приватно. Ссылка: {url}"
            )
        elif "http error 403" in error_msg:
            logging.error(
                f"❌ ОШИБКА: YouTube заблокировал запрос (403 Forbidden). Возможно, временный бан IP или требуется обход. Ссылка: {url}"
            )
        else:
            logging.error(f"❌ ОШИБКА загрузки YouTube: {e}")
        return False

    except Exception as e:
        logging.error(f"❌ НЕПРЕДВИДЕННАЯ ОШИБКА при загрузке {url}: {str(e)}")
        return False


def _progress_hook(d: dict, url: str):
    """Хук для отслеживания статуса (чтобы не спамить лог, пишем только ключевые этапы)."""
    if d["status"] == "downloading":
        # Пишем в лог только когда загрузка началась или закончилась, чтобы не забивать файл сотнями строк
        if d.get("_percent_str") == "0.0%":
            logging.info(f"⏳ Загрузка началась: {url}")
    elif d["status"] == "finished":
        logging.info(
            f"⏳ Загрузка завершена, начинается склейка видео и аудио через FFmpeg..."
        )


# ==========================================
# Пример использования
# ==========================================
if __name__ == "__main__":
    TEST_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    TEST_DIR = "./downloads"
    TEST_PREFIX = "2026-12-10_TestPost"

    success = download_youtube_video(TEST_URL, TEST_DIR, TEST_PREFIX)
    print(
        f"\nИтог теста: {'ПРОЙДЕН' if success else 'ПРОВАЛЕН'}. См. youtube_download.log"
    )
