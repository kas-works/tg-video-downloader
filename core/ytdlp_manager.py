"""
Менеджер yt-dlp.exe: скачивает, обновляет и вызывает через subprocess.
Прогресс скачивания передаётся в реальном времени через callback.
ИСПРАВЛЕНО: добавлены таймауты сети, сокращено время ожидания, очищены логи ошибок,
добавлена функция is_video_too_long.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Optional

YTDLP_VERSION_URL = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
YTDLP_DOWNLOAD_URL = (
    "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
)

# Максимальное время ожидания: 5 минут (300 секунд).
# Если YouTube не отдает видео за это время, он этого не сделает и за час.
DOWNLOAD_TIMEOUT = 300


def get_ytdlp_path() -> Path:
    venv_path = Path(__file__).parent.parent / ".venv" / "Scripts" / "yt-dlp.exe"
    if venv_path.exists():
        return venv_path
    app_path = Path(__file__).parent.parent / "yt-dlp.exe"
    return app_path


def is_ytdlp_installed() -> bool:
    return get_ytdlp_path().exists()


def get_ytdlp_version() -> Optional[str]:
    ytdlp_path = get_ytdlp_path()
    if not ytdlp_path.exists():
        return None
    try:
        result = subprocess.run(
            [str(ytdlp_path), "--version"], capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return None


def download_ytdlp(
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> bool:
    ytdlp_path = get_ytdlp_path()
    with tempfile.NamedTemporaryFile(delete=False, suffix=".exe") as tmp:
        tmp_path = tmp.name
    try:
        if progress_callback:
            progress_callback(0, "Скачивание yt-dlp...")

        def reporthook(block_num, block_size, total_size):
            if total_size > 0 and progress_callback:
                downloaded = block_num * block_size
                percent = min(100, int(downloaded * 100 / total_size))
                progress_callback(percent, f"Скачивание: {percent}%")

        urllib.request.urlretrieve(YTDLP_DOWNLOAD_URL, tmp_path, reporthook)
        ytdlp_path.parent.mkdir(parents=True, exist_ok=True)
        if ytdlp_path.exists():
            ytdlp_path.unlink()
        shutil.move(tmp_path, str(ytdlp_path))
        if progress_callback:
            progress_callback(100, "yt-dlp обновлен!")
        return True
    except Exception as error:
        if progress_callback:
            progress_callback(0, f"Ошибка скачивания: {error}")
        return False
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def update_ytdlp(
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> tuple[bool, str]:
    current_version = get_ytdlp_version()
    if progress_callback:
        progress_callback(0, "Проверка обновлений...")
    try:
        req = urllib.request.Request(
            YTDLP_VERSION_URL, headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            latest_version = data.get("tag_name", "")
    except Exception as error:
        return False, f"Не удалось проверить обновления: {error}"

    if current_version and current_version == latest_version:
        return True, f"yt-dlp уже актуален (версия {current_version})"

    success = download_ytdlp(progress_callback)
    if success:
        new_version = get_ytdlp_version()
        return (
            True,
            f"yt-dlp обновлен: {current_version or 'не установлен'} → {new_version}",
        )
    return False, "Не удалось скачать yt-dlp"


def _parse_progress_line(line: str) -> Optional[tuple[float, str, str]]:
    if "[download]" not in line or "%" not in line:
        return None
    try:
        parts = line.split()
        percent = None
        speed = "N/A"
        eta = "N/A"
        for i, part in enumerate(parts):
            if "%" in part:
                try:
                    percent = float(part.strip("%"))
                except ValueError:
                    continue
                for j in range(i + 1, len(parts)):
                    if parts[j] == "at" and j + 1 < len(parts):
                        speed = parts[j + 1]
                        break
                if parts[-1].startswith("ETA") or ":" in parts[-1]:
                    eta = parts[-1]
                break
        if percent is not None:
            return percent, speed, eta
    except Exception:
        pass
    return None


class StderrCollector:
    def __init__(self, progress_callback: Optional[Callable[[int, int, str], None]]):
        self.progress_callback = progress_callback
        self.lines: list[str] = []
        self.last_activity = time.monotonic()

    def run(self, process: subprocess.Popen):
        try:
            for line in iter(process.stdout.readline, ""):
                self.last_activity = time.monotonic()
                line = line.strip()
                if not line:
                    continue
                self.lines.append(line)
                if self.progress_callback:
                    progress = _parse_progress_line(line)
                    if progress:
                        percent, speed, eta = progress
                        text = (
                            f"YouTube: {percent:.1f}% | Скорость: {speed} | ETA: {eta}"
                        )
                        self.progress_callback(int(percent), 100, text)
        except Exception:
            pass
        finally:
            if process.stdout:
                try:
                    process.stdout.close()
                except Exception:
                    pass

    def get_error_summary(self, max_lines: int = 3) -> str:
        if not self.lines:
            return "yt-dlp не вывел информации"
        error_lines = [l for l in self.lines if "ERROR:" in l or "error:" in l.lower()]
        if error_lines:
            return "; ".join(error_lines[-max_lines:])
        return "; ".join(self.lines[-max_lines:])


def _build_cmd(url: str, tmpdir: str, verbose: bool = False) -> list[str]:
    outtmpl = os.path.join(tmpdir, "video.%(ext)s")
    cmd = [
        str(get_ytdlp_path()),
        "--no-playlist",
        "--format",
        "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
        "--merge-output-format",
        "mp4",
        "--no-mtime",
        "--no-warnings",
        "--socket-timeout",
        "15",
        "--newline",
        "--retries",
        "10",
        "--fragment-retries",
        "10",
        "--concurrent-fragments",
        "4",
        "--output",
        outtmpl,
        "--user-agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]
    if verbose:
        cmd.append("--verbose")
    cmd.append(url)
    return cmd


def _check_video_info(url: str) -> tuple[bool, str, Optional[str]]:
    ytdlp_path = get_ytdlp_path()
    try:
        cmd = [
            str(ytdlp_path),
            "--dump-json",
            "--no-playlist",
            "--socket-timeout",
            "10",
            url,
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if result.returncode == 0:
            info = json.loads(result.stdout)
            return info.get("is_live", False), info.get("title", "Без названия"), None
        else:
            return False, "", result.stderr.strip()
    except subprocess.TimeoutExpired:
        return False, "", "Таймаут при проверке видео"
    except Exception as e:
        return False, "", str(e)


def is_video_too_long(url: str, max_duration_seconds: int = 1800) -> tuple[bool, str]:
    """
    Быстро проверяет, является ли видео слишком длинным (> 30 минут по умолчанию) или прямым эфиром.
    Возвращает (True, "причина"), если видео нужно пропустить.
    Возвращает (False, ""), если видео короткое и его можно качать.
    """
    ytdlp_path = get_ytdlp_path()
    if not ytdlp_path.exists():
        return False, ""

    try:
        cmd = [
            str(ytdlp_path),
            "--dump-json",
            "--no-playlist",
            "--socket-timeout",
            "10",
            url,
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if result.returncode == 0:
            info = json.loads(result.stdout)
            is_live = info.get("is_live", False)
            duration = info.get("duration", 0)

            if is_live:
                return True, "Прямой эфир"
            if duration and duration > max_duration_seconds:
                minutes = duration // 60
                return True, f"Длинное видео ({minutes} мин.)"

        return False, ""
    except Exception:
        return False, ""


def _run_ytdlp(
    cmd: list[str],
    progress_callback: Optional[Callable[[int, int, str], None]],
    timeout_callback: Optional[Callable[[int], None]] = None,
    timeout: int = 300,  # не используется, оставлен для совместимости
    check_cancel: Optional[Callable[[], None]] = None,
) -> tuple[int, StderrCollector]:
    IDLE_LIMIT = 180  # сек без единой строки от yt-dlp
    MAX_TOTAL = 4 * 3600  # страховка на всё скачивание

    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    collector = StderrCollector(progress_callback)
    stderr_thread = threading.Thread(target=collector.run, args=(process,), daemon=True)
    stderr_thread.start()

    started = time.monotonic()
    last_report = 0.0

    while True:
        # 1. Проверка отмены (кнопка "Стоп")
        if check_cancel is not None:
            try:
                check_cancel()
            except Exception:
                process.kill()
                process.wait()
                stderr_thread.join(timeout=1)
                collector.lines.append("ERROR: Скачивание прервано пользователем")
                return -2, collector

        # 2. Процесс завершился сам
        if process.poll() is not None:
            break

        # 3. Таймер по неактивности и общий лимит
        now = time.monotonic()
        idle = now - collector.last_activity
        if idle > IDLE_LIMIT or now - started > MAX_TOTAL:
            process.kill()
            process.wait()
            stderr_thread.join(timeout=1)
            collector.lines.append("ERROR: Превышено время ожидания (нет прогресса)")
            return -1, collector

        # 4. Сообщение в журнал: только если yt-dlp молчит, и не чаще раза в 15 сек
        if timeout_callback and idle > 15 and now - last_report >= 15:
            timeout_callback(int(IDLE_LIMIT - idle))
            last_report = now

        time.sleep(1.0)

    stderr_thread.join(timeout=1)
    return process.returncode, collector


def download_video(
    url: str,
    output_dir: str,
    post_id: int,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    timeout_callback: Optional[Callable[[int], None]] = None,
    skip_live: bool = True,
    check_cancel: Optional[Callable[[], None]] = None,  # <-- ДОБАВЛЯЕМ СЮДА
) -> tuple[Optional[str], Optional[str]]:
    ytdlp_path = get_ytdlp_path()
    if not ytdlp_path.exists():
        return None, "yt-dlp.exe не найден"

    try:
        test = subprocess.run(
            [str(ytdlp_path), "--version"], capture_output=True, text=True, timeout=10
        )
        if test.returncode != 0:
            return None, f"yt-dlp.exe не запускается: {test.stderr.strip()}"
    except Exception as e:
        return None, f"Не удалось запустить yt-dlp.exe: {e}"

    sys.stderr.write(f"[ytdlp] Проверяю видео: {url}\n")
    sys.stderr.flush()

    is_live, title, check_error = _check_video_info(url)

    # === КРИТИЧЕСКИ ВАЖНОЕ ИСПРАВЛЕНИЕ ===
    # Если проверка выдала ошибку, МГНОВЕННО прерываем функцию.
    # Мы не тратим 5 минут на попытку скачать заведомо битую ссылку.
    if check_error:
        if "Private" in check_error or "sign in" in check_error.lower():
            clean_err = "Видео приватное или требует авторизации"
        elif "403" in check_error or "Forbidden" in check_error:
            clean_err = "Доступ запрещен (видео удалено или заблокировано)"
        elif "404" in check_error or "Not Found" in check_error:
            clean_err = "Видео не найдено или удалено"
        elif "Таймаут" in check_error:
            clean_err = "Таймаут проверки (возможно, это плейлист или пост)"
        else:
            clean_err = f"Недоступно: {check_error[:80]}"

        sys.stderr.write(f"[ytdlp] ⏭️ Пропуск: {clean_err}\n")
        sys.stderr.flush()
        return None, clean_err  # <-- Возвращаем понятное сообщение

    if is_live and skip_live:
        sys.stderr.write("[ytdlp] ⏭️ Пропускаю live-стрим\n")
        sys.stderr.flush()
        return None, "Live-стрим пропущен"

    with tempfile.TemporaryDirectory() as tmpdir:
        sys.stderr.write("[ytdlp] Начинаю скачивание...\n")
        sys.stderr.flush()

        cmd = _build_cmd(url, tmpdir, verbose=False)

        # ПЕРЕДАЕМ check_cancel ВНУТРЬ
        returncode, collector = _run_ytdlp(
            cmd,
            progress_callback,
            timeout_callback,
            timeout=300,
            check_cancel=check_cancel,
        )

        # Если код -2, значит это отмена пользователя. Пробрасываем исключение дальше!
        if returncode == -2:
            from core.common import Cancelled

            raise Cancelled()

        if returncode != 0:
            error_summary = collector.get_error_summary()
            if "ERROR" not in error_summary and "error" not in error_summary.lower():
                cmd_verbose = _build_cmd(url, tmpdir, verbose=True)
                returncode_v, collector_v = _run_ytdlp(
                    cmd_verbose, None, None, timeout=60
                )
                if returncode_v != 0:
                    collector = collector_v

        if returncode != 0:
            raw_error = collector.get_error_summary(max_lines=3)

            if "Private video" in raw_error or "sign in" in raw_error.lower():
                clean_error = "Видео приватное или требует авторизации"
            elif "403" in raw_error or "Forbidden" in raw_error:
                clean_error = "Доступ запрещен (видео удалено или заблокировано)"
            elif "404" in raw_error or "Not Found" in raw_error:
                clean_error = "Видео не найдено или удалено"
            elif "Превышено время ожидания" in raw_error:
                clean_error = "Таймаут (YouTube блокирует или режет скорость)"
            else:
                clean_error = raw_error[:100]

            sys.stderr.write(f"[ytdlp] ❌ Ошибка: {clean_error}\n")
            sys.stderr.flush()
            return None, clean_error  # <-- Возвращаем понятное сообщение

        downloaded_file = None
        for name in os.listdir(tmpdir):
            path = os.path.join(tmpdir, name)
            if os.path.isfile(path) and name.endswith(
                (".mp4", ".mkv", ".webm", ".mov")
            ):
                downloaded_file = path
                break

        if not downloaded_file:
            sys.stderr.write(f"[ytdlp] Файл не найден после скачивания\n")
            sys.stderr.flush()
            return None, "Файл не найден после скачивания"

        if not title:
            video_title = "Без названия"
            try:
                info_result = subprocess.run(
                    [str(ytdlp_path), "--dump-json", "--no-playlist", url],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                if info_result.returncode == 0:
                    video_title = json.loads(info_result.stdout).get(
                        "title", "Без названия"
                    )
            except Exception:
                pass
        else:
            video_title = title

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        from core.media import sanitize_filename

        safe_title = sanitize_filename(video_title)
        final_filename = f"{post_id}_YouTube видео. {safe_title}.mp4"
        final_path = output_path / final_filename

        shutil.move(downloaded_file, str(final_path))
        navigator_title = f"YouTube видео. {video_title}"

        sys.stderr.write(f"[ytdlp] Успешно: {final_filename}\n")
        sys.stderr.flush()
        return str(final_path), navigator_title
