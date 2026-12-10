from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from threading import Event

from core.tz import DEFAULT_TZ, load_tz


class Cancelled(Exception):
    """Операцию остановил пользователь."""


def _midnight(day, tz_name):
    """00:00 указанного дня в часовом поясе пользователя (дата со временным поясом).
    Если базы часовых поясов нет, берётся часовой пояс компьютера."""
    moment = datetime(day.year, day.month, day.day)
    tz = load_tz(tz_name)
    return moment.replace(tzinfo=tz) if tz else moment.astimezone()


@dataclass
class DateRange:
    """Период по датам, обе границы включительно: с 00:00 первого дня до конца последнего дня.
    Границы считаются по часовому поясу пользователя, как даты в навигаторе."""

    start: date
    end: date
    timezone: str = DEFAULT_TZ
    # Служебное: помогает считать ход работы по номерам сообщений (см. begin и advance)
    _cursor: int = field(default=0, init=False, repr=False, compare=False)

    @property
    def start_utc(self):
        """Начало периода (включительно), UTC: так даты хранит Telegram."""
        return _midnight(self.start, self.timezone).astimezone(dt_timezone.utc)

    @property
    def end_utc(self):
        """Конец периода (не включительно) = 00:00 следующего дня, UTC."""
        return _midnight(self.end + timedelta(days=1), self.timezone).astimezone(
            dt_timezone.utc
        )

    def label(self):
        return (
            f"{self.start:%d.%m.%Y} 00:00 — {self.end:%d.%m.%Y} 23:59 ({self.timezone})"
        )

    def begin(self, newest_id):
        """Старт отсчёта: номер самого нового сообщения периода."""
        self._cursor = newest_id + 1

    def advance(self, group):
        """На сколько номеров сообщений продвинулись, обработав очередную группу (идём от новых к старым)."""
        lowest = min(msg.id for msg in group)
        moved = max(0, self._cursor - lowest)
        self._cursor = min(self._cursor, lowest)
        return moved


@dataclass
class Options:
    out_dir: str = "posts"
    texts: bool = True
    photos: bool = True
    videos: bool = True
    # Что скачивать: None - все посты; число - последние N постов; DateRange - посты за период
    limit: "int | DateRange | None" = None
    only_with_text: bool = False  # True: медиа только у постов с текстом
    dry_run: bool = False  # True: только посчитать, ничего не писать на диск
    timezone: str = DEFAULT_TZ  # в каком часовом поясе показывать даты в навигаторе
    download_youtube: bool = True
    # Служебное: заполняется ядром во время запуска, очищается в pipeline.download_channel.
    # touched - посты, попавшие в выборку запуска; fresh - те, для которых скачалось что-то новое.
    touched: set[int] = field(
        default_factory=set, init=False, repr=False, compare=False
    )
    fresh: set[int] = field(default_factory=set, init=False, repr=False, compare=False)


class Reporter:
    """Связь ядра с интерфейсом: прогресс, журнал и остановка. Само ядро ничего не печатает."""

    def __init__(self, on_progress=None, on_log=None, cancel_event=None):
        self._on_progress = on_progress
        self._on_log = on_log
        self._cancel = cancel_event or Event()

    def progress(self, done, total, text=""):
        if self._on_progress:
            self._on_progress(done, total, text)

    def log(self, text):
        if self._on_log:
            self._on_log(text)

    def cancel(self):
        self._cancel.set()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def check(self):
        if self._cancel.is_set():
            raise Cancelled
