# ui/download_panel.py
from datetime import date, datetime, timedelta
from os.path import basename, exists, join, normpath

from PySide6.QtCore import QDate, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QBoxLayout,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.common import DateRange, Options
from core.layout import NAV_NAME
from core.navigator import view_path
from core.tz import DEFAULT_TZ
from core.utils import safe_name
from ui.checkbox import CheckBox

RANGE = "range"  # пункт списка «Период по датам»
LIMITS = (
    ("Все посты", None),
    ("Последние 5", 5),
    ("Последние 20", 20),
    ("Последние 100", 100),
    ("Последние 500", 500),
    ("Период по датам", RANGE),
)
LABEL_WIDTH = 130
DEFAULT_PERIOD_DAYS = 7  # по умолчанию в календаре стоят последние 7 дней


class ElidedLabel(QLabel):
    """Длинный текст обрезается многоточием и не растягивает окно."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_full_text(self, text):
        self._full = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        text = self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, max(0, self.width())
        )
        self.setText(text)


class DownloadPanel(QFrame):
    start_requested = Signal(object)
    stop_requested = Signal()
    folder_changed = Signal(str)
    folder_reset_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self._info = None
        self._out_dir = ""
        self._timezone = DEFAULT_TZ
        self._running = False
        self._stopping = False
        self._compact = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)
        self._panel_layout = layout

        title = QLabel("Скачивание")
        title.setProperty("role", "h2")
        layout.addWidget(title)

        # что скачивать
        checks = QHBoxLayout()
        checks.setSpacing(30)
        self.texts = CheckBox("Тексты постов")
        self.photos = CheckBox("Фото")
        self.videos = CheckBox("Видео")
        self.youtube = CheckBox("Видео из YouTube")

        for box in (self.texts, self.photos, self.videos, self.youtube):
            box.setChecked(True)
            box.toggled.connect(self._update_buttons)
            checks.addWidget(box)
        checks.addStretch(1)
        layout.addLayout(checks)
        self._checks = checks

        # сколько постов
        limit_row = QHBoxLayout()
        limit_row.setSpacing(14)
        limit_label = QLabel("Сколько постов")
        limit_label.setFixedWidth(LABEL_WIDTH)
        self.limit = QComboBox()
        for text, value in LIMITS:
            self.limit.addItem(text, value)
        self.limit.setMinimumWidth(220)
        self.limit.currentIndexChanged.connect(self._on_limit_changed)
        limit_row.addWidget(limit_label)
        limit_row.addWidget(self.limit)
        limit_row.addStretch(1)
        layout.addLayout(limit_row)
        self._limit_row = limit_row

        # период по датам: виден, только когда выбран пункт «Период по датам»
        self.range_box = QWidget()
        range_layout = QVBoxLayout(self.range_box)
        range_layout.setContentsMargins(0, 0, 0, 0)
        range_layout.setSpacing(8)

        dates_row = QHBoxLayout()
        dates_row.setSpacing(12)
        range_label = QLabel("Период")
        range_label.setFixedWidth(LABEL_WIDTH - 2)

        # === ИЗМЕНЕНИЕ: QDateEdit с живой синхронизацией календаря при вводе ===
        self.date_from = QDateEdit()
        self.date_from.setDisplayFormat("dd.MM.yyyy")
        self.date_from.setCalendarPopup(True)
        self.date_from.setMinimumWidth(145)
        self.date_from.setSizePolicy(
            QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed
        )
        self.date_from.setMaximumDate(QDate.currentDate())  # <-- ЗАПРЕТ БУДУЩИХ ДАТ

        # Подключаем "живой" ввод: слушаем каждое изменение текста в поле
        self.date_from.lineEdit().textChanged.connect(
            lambda text: self._sync_calendar_from_text(self.date_from, text)
        )

        self.date_to = QDateEdit()
        self.date_to.setDisplayFormat("dd.MM.yyyy")
        self.date_to.setCalendarPopup(True)
        self.date_to.setMinimumWidth(145)
        self.date_to.setSizePolicy(
            QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed
        )
        self.date_to.setMaximumDate(QDate.currentDate())  # <-- ЗАПРЕТ БУДУЩИХ ДАТ

        # Подключаем "живой" ввод и для конечной даты
        self.date_to.lineEdit().textChanged.connect(
            lambda text: self._sync_calendar_from_text(self.date_to, text)
        )

        today = QDate.currentDate()
        self.date_from.setDate(today.addDays(-(DEFAULT_PERIOD_DAYS - 1)))
        self.date_to.setDate(today)

        self.date_from.dateChanged.connect(self._from_changed)
        self.date_to.dateChanged.connect(self._to_changed)

        from_caption = QLabel("с")
        from_caption.setProperty("role", "muted")
        to_caption = QLabel("по")
        to_caption.setProperty("role", "muted")

        dates_row.addWidget(range_label)
        dates_row.addWidget(from_caption)
        dates_row.addWidget(self.date_from)
        dates_row.addWidget(to_caption)
        dates_row.addWidget(self.date_to)

        # === КНОПКА "СЕГОДНЯ" ===
        self.btn_today = QPushButton("Сегодня")
        self.btn_today.setProperty("role", "flat")
        self.btn_today.setMinimumWidth(110)
        self.btn_today.setSizePolicy(
            QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed
        )
        self.btn_today.setToolTip("Установить текущую дату")
        self.btn_today.clicked.connect(self._set_today)
        dates_row.addWidget(self.btn_today)
        # ===============================

        dates_row.addStretch(1)
        range_layout.addLayout(dates_row)
        self._dates_row = dates_row

        self.range_hint = ElidedLabel()
        self.range_hint.setProperty("role", "muted")
        range_layout.addWidget(self.range_hint)

        self.range_box.hide()
        layout.addWidget(self.range_box)

        # папка
        folder_row = QHBoxLayout()
        folder_row.setSpacing(10)
        folder_label = QLabel("Папка")
        folder_label.setFixedWidth(LABEL_WIDTH)
        self.folder = ElidedLabel()
        self.choose = QPushButton("Выбрать…")
        self.choose.clicked.connect(self._choose_folder)

        self.reset_folder = QPushButton("Сбросить")
        self.reset_folder.setProperty("role", "flat")
        self.reset_folder.setToolTip("Вернуть папку по умолчанию для этого канала")
        self.reset_folder.clicked.connect(lambda: self.folder_reset_requested.emit())
        self.reset_folder.hide()

        open_folder = QPushButton("Открыть")
        open_folder.clicked.connect(self._open_folder)
        folder_row.addWidget(folder_label)
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(self.choose)
        folder_row.addWidget(self.reset_folder)
        folder_row.addWidget(open_folder)
        layout.addLayout(folder_row)
        self._folder_row = folder_row

        self.folder_hint = ElidedLabel()
        self.folder_hint.setProperty("role", "muted")
        layout.addWidget(self.folder_hint)

        divider = QFrame()
        divider.setObjectName("divider")
        layout.addWidget(divider)

        # кнопки
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.start = QPushButton("Начать")
        self.start.setProperty("role", "primary")
        self.start.clicked.connect(lambda: self._begin(False))
        self.estimate = QPushButton("Оценить объём")
        self.estimate.clicked.connect(lambda: self._begin(True))
        self.stop = QPushButton("Остановить")
        self.stop.setProperty("role", "danger")
        self.stop.clicked.connect(self._stop)
        buttons.addWidget(self.start)
        buttons.addWidget(self.estimate)
        buttons.addWidget(self.stop)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._buttons = buttons

        # состояние и прогресс
        self.status = ElidedLabel()
        layout.addWidget(self.status)

        bar_row = QHBoxLayout()
        bar_row.setSpacing(12)
        self.bar = QProgressBar()
        self.bar.setProperty("role", "download")
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.percent = QLabel("0%")
        self.percent.setFixedWidth(48)
        self.percent.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )

        yt_bar_row = QHBoxLayout()
        yt_bar_row.setSpacing(12)
        self.yt_label = QLabel("YouTube:")
        self.yt_label.setFixedWidth(60)
        self.yt_label.setProperty("role", "muted")
        self.yt_bar = QProgressBar()
        self.yt_bar.setProperty("role", "download")
        self.yt_bar.setTextVisible(False)
        self.yt_bar.setRange(0, 100)
        self.yt_bar.setValue(0)
        self.yt_percent = QLabel("0%")
        self.yt_percent.setFixedWidth(48)
        self.yt_percent.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        yt_bar_row.addWidget(self.yt_label)
        yt_bar_row.addWidget(self.yt_bar, 1)
        yt_bar_row.addWidget(self.yt_percent)
        layout.addLayout(yt_bar_row)

        self.yt_label.hide()
        self.yt_bar.hide()
        self.yt_percent.hide()

        bar_row.addWidget(self.bar, 1)
        bar_row.addWidget(self.percent)
        layout.addLayout(bar_row)

        self.progress_text = ElidedLabel()
        self.progress_text.setProperty("role", "muted")
        layout.addWidget(self.progress_text)

        # журнал и навигатор
        footer = QHBoxLayout()
        self.log_toggle = QPushButton("Показать журнал")
        self.log_toggle.setProperty("role", "flat")
        self.log_toggle.clicked.connect(self._toggle_log)
        self.navigator = QPushButton("Открыть навигатор")
        self.navigator.clicked.connect(self._open_navigator)
        footer.addWidget(self.log_toggle)
        footer.addStretch(1)
        footer.addWidget(self.navigator)
        layout.addLayout(footer)
        self._footer = footer

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        self.log.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.log.setFixedHeight(170)
        self.log.hide()
        layout.addWidget(self.log)

        self.status.set_full_text("Выберите канал и нажмите «Начать».")
        self._update_range_hint()
        self._update_buttons()

    # ---------- канал и папка ----------

    def set_channel(self, info, global_out_dir, current_out_dir, timezone):
        self._info = info
        self._global_out_dir = global_out_dir
        self._out_dir = current_out_dir
        self._timezone = timezone or DEFAULT_TZ

        self._is_override = self._global_out_dir != self._out_dir

        self._show_folder()
        self._update_range_hint()
        self.log.clear()
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.percent.setText("0%")
        self.progress_text.set_full_text("")
        self.status.set_full_text("Готово к скачиванию.")
        self._update_buttons()

    def refresh(self):
        for box in (self.texts, self.photos, self.videos):
            box.update()
        # QDateEdit не требует ручного refresh, в отличие от кастомного DateButton

    def set_compact(self, compact):
        if self._compact == compact:
            return
        self._compact = compact

        direction = (
            QBoxLayout.Direction.TopToBottom
            if compact
            else QBoxLayout.Direction.LeftToRight
        )
        for row, wide_spacing in (
            (self._checks, 30),
            (self._limit_row, 14),
            (self._dates_row, 12),
            (self._folder_row, 10),
            (self._buttons, 10),
            (self._footer, 0),
        ):
            row.setDirection(direction)
            row.setSpacing(8 if compact else wide_spacing)

        side, top = (14, 16) if compact else (28, 24)
        self._panel_layout.setContentsMargins(side, top, side, top)
        self._panel_layout.setSpacing(12 if compact else 16)
        self.limit.setMinimumWidth(0 if compact else 220)

    def _channel_dir(self):
        return join(self._out_dir, safe_name(self._info.name)) if self._info else ""

    def _show_folder(self):
        self.folder.set_full_text(self._out_dir)
        if self._info:
            if self._is_override:
                self.folder_hint.set_full_text(
                    f"Индивидуальная папка. Канал сохранится в «{safe_name(self._info.name)}»."
                )
                self.reset_folder.show()
            else:
                self.folder_hint.set_full_text(
                    f"Папка по умолчанию. Канал сохранится в подпапку «{safe_name(self._info.name)}»."
                )
                self.reset_folder.hide()

    def _choose_folder(self):
        start = self._out_dir if exists(self._out_dir) else ""
        folder = QFileDialog.getExistingDirectory(self, "Папка для скачивания", start)
        if folder:
            self._out_dir = normpath(folder)
            self._show_folder()
            self.folder_changed.emit(self._out_dir)
            self._update_buttons()

    def _open_folder(self):
        target = self._channel_dir()
        if not exists(target):
            target = self._out_dir
        if not exists(target):
            self.status.set_full_text("Папка появится после первого скачивания.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _open_navigator(self):
        """Открывает навигатор с выделением постов из последнего запуска."""
        root = self._channel_dir()
        if not exists(join(root, NAV_NAME)):
            self.status.set_full_text(
                "Навигатор еще не создан. Сначала скачайте канал."
            )
            return

        # Создаем временный preview-файл с выделением
        from core.common import Reporter
        from core.navigator import open_navigator_with_emphasis

        # Создаем временный reporter для логирования в UI
        temp_rep = Reporter(on_log=lambda msg: self.add_log(msg))

        self.add_log("📂 Открываю навигатор с выделением...")

        path = open_navigator_with_emphasis(root, temp_rep, self._timezone)

        # Если не удалось создать preview, открываем обычный навигатор
        if not path:
            path = join(root, NAV_NAME)
            self.add_log("ℹ️ Открываю обычный навигатор (без выделения)")

        if exists(path):
            self.add_log(f"📄 Файл: {basename(path)}")
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        else:
            self.status.set_full_text("Не удалось открыть навигатор.")

    def _toggle_log(self):
        show = not self.log.isVisible()
        self.log.setVisible(show)
        self.log_toggle.setText("Скрыть журнал" if show else "Показать журнал")

    # ---------- период по датам ----------

    def _on_limit_changed(self, index):
        self.range_box.setVisible(self.limit.currentData() == RANGE)
        self._update_range_hint()

    def _from_changed(self, qdate):
        # qdate - это объект QDate
        if self.date_to.date() < qdate:
            self.date_to.setDate(qdate)
        self._update_range_hint()

    def _to_changed(self, qdate):
        if self.date_from.date() > qdate:
            self.date_from.setDate(qdate)
        self._update_range_hint()

    def _set_today(self):
        """Устанавливает обе даты на сегодня"""
        today = QDate.currentDate()
        self.date_from.setDate(today)
        self.date_to.setDate(today)
        self._update_range_hint()

    def _sync_calendar_from_text(self, date_edit: QDateEdit, text: str):
        """
        Магия живой синхронизации:
        Если пользователь вводит дату с клавиатуры, и она становится валидной,
        мы обновляем виджет. Это автоматически переключает месяц/год в открытом календаре.
        """
        # Пытаемся распарсить введенный текст строго по нашему формату
        parsed_date = QDate.fromString(text, "dd.MM.yyyy")

        # Если дата валидна (например, ввели "15.08.2024") и отличается от текущей
        if parsed_date.isValid() and date_edit.date() != parsed_date:
            # Обновляем дату. QDateEdit сам обновит свой внутренний календарь!
            date_edit.setDate(parsed_date)

    def _update_range_hint(self):
        # Конвертируем QDate в стандартный Python datetime.date для форматирования
        start = self.date_from.date().toPython()
        end = self.date_to.date().toPython()
        self.range_hint.set_full_text(
            f"С {start:%d.%m.%Y} 00:00 по {end:%d.%m.%Y} 23:59 включительно · время {self._timezone}"
        )

    # ---------- запуск и остановка ----------

    def _begin(self, dry_run):
        if not self._info or self._running:
            return

        limit = self.limit.currentData()
        if limit == RANGE:
            # Конвертируем QDate в datetime.date для передачи в DateRange
            limit = DateRange(
                self.date_from.date().toPython(),
                self.date_to.date().toPython(),
                self._timezone,
            )

        self._running = True
        self._stopping = False
        self.navigator.setEnabled(False)
        self.log.clear()
        if isinstance(limit, DateRange):
            self.add_log(f"Период: {limit.label()}")
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.percent.setText("0%")
        self.progress_text.set_full_text("")
        self.status.set_full_text("Подготовка…")
        self._update_buttons()

        self.start_requested.emit(
            Options(
                out_dir=self._out_dir,
                texts=self.texts.isChecked(),
                photos=self.photos.isChecked(),
                videos=self.videos.isChecked(),
                download_youtube=self.youtube.isChecked(),
                limit=limit,
                dry_run=dry_run,
                timezone=self._timezone,
            )
        )

    def _stop(self):
        if self._running and not self._stopping:
            self._stopping = True
            self.status.set_full_text("Останавливаю…")
            self.navigator.setEnabled(False)
            self._update_buttons()
            self.stop_requested.emit()

    def _update_buttons(self, *args):
        chosen = (
            self.texts.isChecked()
            or self.photos.isChecked()
            or self.videos.isChecked()
            or self.youtube.isChecked()
        )
        ready = self._info is not None and not self._running
        self.start.setEnabled(ready and chosen)
        self.estimate.setEnabled(ready and chosen)
        self.stop.setEnabled(self._running and not self._stopping)
        for widget in (
            self.texts,
            self.photos,
            self.videos,
            self.youtube,
            self.limit,
            self.choose,
            self.date_from,
            self.date_to,
            self.btn_today,  # <-- Добавили новую кнопку в список блокируемых
        ):
            widget.setEnabled(not self._running)

        has_navigator = (
            bool(self._info)
            and not self._running
            and exists(join(self._channel_dir(), NAV_NAME))
        )
        self.navigator.setEnabled(has_navigator)

    # ---------- ход работы (приходит из потока Telegram) ----------

    @Slot(int, int, str)
    def set_progress(self, done, total, text):
        if total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(min(done, total))
            self.percent.setText(f"{min(done, total) * 100 // total}%")
        else:
            self.bar.setRange(0, 1)
            self.bar.setValue(0)
            self.percent.setText("0%")
        self.progress_text.set_full_text(text)

    @Slot(int, int, str)
    def set_youtube_progress(self, percent: int, total: int, text: str):
        self.yt_label.show()
        self.yt_bar.show()
        self.yt_percent.show()

        safe_percent = max(0, min(100, percent))
        self.yt_bar.setValue(safe_percent)
        self.yt_percent.setText(f"{safe_percent}%")

        if text:
            self.progress_text.set_full_text(text)

    @Slot(str)
    def add_log(self, text):
        self.log.appendPlainText(f"{datetime.now():%H:%M:%S}  {text}")
        self.status.set_full_text(text)

    @Slot(str, bool, object)
    def finish(self, status, dry_run, result):
        self._running = False
        self._stopping = False

        self.yt_label.hide()
        self.yt_bar.hide()
        self.yt_percent.hide()

        if status == "done":
            self.bar.setValue(self.bar.maximum())
            self.percent.setText("100%")
            text = self._summary(dry_run, result)
        elif status == "cancelled":
            text = "Остановлено. Уже скачанное сохранено: при следующем запуске оно будет пропущено."
        else:
            text = f"Ошибка: {result}"
        self.status.set_full_text(text)
        self.progress_text.set_full_text("")
        self._update_buttons()

    @staticmethod
    def _summary(dry_run, result):
        media = result.get("media") if result else None
        texts = result.get("texts") if result else None
        parts = []
        if media is not None:
            gigabytes = media["bytes"] / 1024**3
            if dry_run:
                parts.append(
                    f"к скачиванию {media['files']} файлов (~{gigabytes:.2f} ГБ), "
                    f"уже есть {media['skipped']}"
                )
            else:
                parts.append(
                    f"скачано файлов {media['files']} ({gigabytes:.2f} ГБ), "
                    f"уже было {media['skipped']}, ошибок {media['failed']}"
                )
        if texts is not None:
            parts.append(
                f"постов с текстом {texts}" if dry_run else f"текстов сохранено {texts}"
            )
        prefix = "Оценка" if dry_run else "Готово"
        return f"{prefix}: " + " · ".join(parts) if parts else f"{prefix}."
