from zlib import crc32

from PySide6.QtCore import QSize, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ui.avatar import show_avatar
from ui.download_panel import DownloadPanel
from ui.widgets import ROW_HEIGHT, ChannelDelegate, StatCard, make_avatar

SIDEBAR_WIDTH = 330
USER_AVATAR = 38

# --- адаптивная вёрстка ---
COMPACT_BREAK = 640  # окно уже этого — одна колонка
EXPAND_BREAK = 664  # окно шире этого — снова две (зазор против мигания на границе)
SIDEBAR_MIN = 220
SIDEBAR_MAX = 340
SIDEBAR_RATIO = 0.32
ICON_ONLY_WIDTH = 300  # сайдбар уже этого — «Обновить» становится иконкой
PANEL_COMPACT_BREAK = 600  # правая колонка уже этого — панель в столбик
NO_LIMIT = 16777215  # QWIDGETSIZE_MAX: снять ограничение ширины


def fmt(number):
    return f"{number:,}".replace(",", " ")


class MainView(QWidget):
    channel_selected = Signal(object)  # ChannelInfo
    settings_requested = Signal()
    refresh_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._current_id = None
        self._summary_text = ""
        self._user = ""
        self._compact = False  # одна колонка
        self._detail = False  # в узком режиме открыт канал
        self._panel_compact = False
        self._refresh_icon = False
        self._sizing = False  # защита от повторного входа при смене минимумов
        self.panel = DownloadPanel()

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = self._build_sidebar()
        self.content = self._build_content()
        root.addWidget(self.sidebar)
        root.addWidget(self.content, 1)

    # ---------- левая панель ----------

    def _build_sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(10, 14, 10, 10)
        layout.setSpacing(8)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск каналов")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)

        summary_row = QHBoxLayout()
        summary_row.setContentsMargins(6, 0, 0, 0)
        summary_row.setSpacing(6)

        self.summary = QLabel("")
        self.summary.setProperty("role", "muted")
        self.summary.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )

        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.setProperty("role", "flat")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.setToolTip("Обновить список каналов")
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)

        summary_row.addWidget(self.summary)
        summary_row.addWidget(self.refresh_btn)
        layout.addLayout(summary_row)

        self.list = QListWidget()
        self.list.setItemDelegate(ChannelDelegate(self.list))
        self.list.setMouseTracking(True)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list.currentItemChanged.connect(self._on_current)
        # клик открывает канал в узком режиме, даже если он уже выделен
        self.list.itemClicked.connect(self._on_item_clicked)
        self.list.itemActivated.connect(self._on_item_clicked)
        layout.addWidget(self.list, 1)

        divider = QFrame()
        divider.setObjectName("divider")
        layout.addWidget(divider)

        footer = QHBoxLayout()
        footer.setContentsMargins(4, 4, 0, 0)
        footer.setSpacing(10)
        self.user_avatar = make_avatar(USER_AVATAR)
        self.user_name = QLabel("")
        self.user_name.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        settings = QPushButton("Настройки")
        settings.setProperty("role", "flat")
        settings.clicked.connect(lambda: self.settings_requested.emit())
        footer.addWidget(self.user_avatar)
        footer.addWidget(self.user_name, 1)
        footer.addWidget(settings)
        layout.addLayout(footer)
        return sidebar

    # ---------- правая часть ----------

    def _build_content(self):
        self.pages = QStackedWidget()

        # страница 0: ничего не выбрано
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch(1)
        empty_title = QLabel("Выберите канал слева")
        empty_title.setProperty("role", "h2")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_hint = QLabel("Здесь появятся сведения о канале и панель скачивания.")
        empty_hint.setProperty("role", "muted")
        empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(empty_title)
        empty_layout.addWidget(empty_hint)
        empty_layout.addStretch(1)
        self.pages.addWidget(empty)

        # страница 1: сведения о канале и скачивание
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(40, 36, 40, 36)
        layout.setSpacing(22)
        self._page_layout = layout

        header = QHBoxLayout()
        header.setSpacing(18)
        self.avatar = make_avatar(76)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        self.title = QLabel("")
        self.title.setProperty("role", "title")
        self.title.setWordWrap(True)
        self.title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.subtitle = QLabel("")
        self.subtitle.setProperty("role", "muted")
        # длинный username не должен распирать окно на узкой ширине
        self.subtitle.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.id_label = QLabel("")
        self.id_label.setProperty("role", "muted")
        self.id_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        texts.addWidget(self.title)
        texts.addWidget(self.subtitle)
        texts.addWidget(self.id_label)
        header.addWidget(self.avatar)
        header.addLayout(texts, 1)
        layout.addLayout(header)

        stats = QHBoxLayout()
        stats.setSpacing(16)
        self.photos_card = StatCard("фото")
        self.videos_card = StatCard("видео")
        stats.addWidget(self.photos_card)
        stats.addWidget(self.videos_card)
        stats.addStretch(1)
        layout.addLayout(stats)
        self._stats_row = stats

        layout.addWidget(self.panel)
        layout.addStretch(1)

        # окно может быть невысоким: вместо обрезания появляется прокрутка
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        page.setAutoFillBackground(False)  # после setWidget: Qt включает заливку сам
        scroll.viewport().setAutoFillBackground(False)
        self.pages.addWidget(scroll)

        # полоса «назад»: видна только в узком режиме, когда открыт канал.
        # Она снаружи прокрутки, поэтому не уезжает вместе с содержимым.
        self.back_btn = QPushButton("←  Назад")
        self.back_btn.setProperty("role", "flat")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.setToolTip("Вернуться к списку каналов")
        self.back_btn.clicked.connect(self.show_list)

        self.back_bar = QWidget()
        self.back_bar.setObjectName("backBar")
        back_layout = QHBoxLayout(self.back_bar)
        back_layout.setContentsMargins(8, 8, 8, 0)
        back_layout.setSpacing(0)
        back_layout.addWidget(self.back_btn)
        back_layout.addStretch(1)
        self.back_bar.hide()

        container = QWidget()
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.back_bar)
        outer.addWidget(self.pages, 1)
        return container

    # ---------- адаптивная вёрстка ----------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_width()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_width()

    def _apply_width(self):
        """Пересчитывает колонки от текущей ширины. Вызывается только от Qt, не рекурсивно."""
        if self._sizing:
            return
        self._sizing = True
        try:
            width = self.width()

            if self._compact and width >= EXPAND_BREAK:
                self._compact = False
                self._detail = False
            elif not self._compact and width < COMPACT_BREAK:
                self._compact = True
                # узкое окно: сразу показываем выбранный канал,
                # список уходит за стрелку «назад»
                self._detail = self._current_id is not None

            if self._compact:
                # сайдбар должен занять всю ширину, а не остаться фиксированным
                self.sidebar.setMinimumWidth(0)
                self.sidebar.setMaximumWidth(NO_LIMIT)
                sidebar_width = width
            else:
                sidebar_width = max(
                    SIDEBAR_MIN, min(SIDEBAR_MAX, round(width * SIDEBAR_RATIO))
                )
                self.sidebar.setFixedWidth(sidebar_width)

            content_width = width if self._compact else max(0, width - sidebar_width)
            self._set_panel_compact(content_width < PANEL_COMPACT_BREAK)
            self._set_refresh_icon(self._compact or sidebar_width < ICON_ONLY_WIDTH)
            self._apply_visibility()
        finally:
            self._sizing = False

    def _set_panel_compact(self, compact):
        """Правая колонка узкая: отступы меньше, карточки и панель в столбик."""
        if self._panel_compact == compact:
            return
        self._panel_compact = compact
        side, top = (12, 16) if compact else (40, 36)
        self._page_layout.setContentsMargins(side, top, side, top)
        self._page_layout.setSpacing(16 if compact else 22)
        self._stats_row.setDirection(
            QBoxLayout.Direction.TopToBottom
            if compact
            else QBoxLayout.Direction.LeftToRight
        )
        self.panel.set_compact(compact)

    def _set_refresh_icon(self, icon_only):
        if self._refresh_icon == icon_only:
            return
        self._refresh_icon = icon_only
        self.refresh_btn.setText("↻" if icon_only else "Обновить")
        self.refresh_btn.setProperty("role", "icon" if icon_only else "flat")
        # динамическое свойство меняется только после переприменения стиля
        self.refresh_btn.style().unpolish(self.refresh_btn)
        self.refresh_btn.style().polish(self.refresh_btn)

    def _apply_visibility(self):
        """В узком режиме видна ровно одна колонка: скрытый виджет занимает 0 px."""
        if self._compact:
            # канала нет — показывать нечего, остаётся список
            detail = self._detail and self._current_id is not None
            self.sidebar.setVisible(not detail)
            self.content.setVisible(detail)
            self.back_bar.setVisible(detail)
        else:
            self.sidebar.setVisible(True)
            self.content.setVisible(True)
            self.back_bar.setVisible(False)

    @Slot()
    def show_list(self):
        """Стрелка «назад»: выходим из канала и снимаем выделение в списке,
        чтобы при следующем сужении окна канал не открывался сам."""
        self._detail = False
        self._current_id = None
        if self.list.currentItem() is not None:
            self.list.setCurrentItem(
                None
            )  # сбрасывает текущий элемент -> _on_current(None)
        self.list.clearSelection()  # убирает подсветку строки
        self.pages.setCurrentIndex(0)
        self._apply_visibility()

    def _on_item_clicked(self, item):
        if self._compact and item is not None:
            self._detail = True
            self._apply_visibility()

    # ---------- данные ----------

    def _set_summary(self, text):
        self._summary_text = text
        self.summary.setText(text)

    def set_user(self, name, image=None):
        """Имя профиля и фото аккаунта (путь к файлу или None) внизу слева."""
        self._user = name
        self.user_name.setText(name)
        self.set_user_avatar(image)
        self._set_summary("Загрузка списка…")

    def set_user_avatar(self, image):
        # crc32 вместо hash(): цвет буквы не меняется от запуска к запуску
        show_avatar(
            self.user_avatar, self._user, crc32(self._user.encode()), USER_AVATAR, image
        )

    @Slot(object)
    def set_channels(self, channels):
        self.list.clear()
        for info in channels:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, info)
            item.setSizeHint(QSize(0, ROW_HEIGHT))
            self.list.addItem(item)

        self._current_id = None
        self.pages.setCurrentIndex(0)
        self._set_summary(
            f"Каналов и групп: {len(channels)}" if channels else "Каналов не найдено"
        )
        self._filter(self.search.text())
        self.set_refreshing(False)
        self._detail = False  # список обновился — в узком режиме показываем его
        self._apply_visibility()

    @Slot(object, int, int)
    def set_counts(self, channel_id, photos, videos):
        if channel_id == self._current_id:
            self.photos_card.set_value(fmt(photos))
            self.videos_card.set_value(fmt(videos))

    @Slot(object)
    def set_counts_failed(self, channel_id):
        if channel_id == self._current_id:
            self.photos_card.set_value("—")
            self.videos_card.set_value("—")

    @Slot(object, str)
    def set_channel_avatar(self, channel_id, path):
        """Обновляет аватарку конкретного канала в списке и справа, если канал выбран."""
        for row in range(self.list.count()):
            item = self.list.item(row)
            info = item.data(Qt.ItemDataRole.UserRole)
            if info and info.id == channel_id:
                info.avatar_path = path
                item.setData(Qt.ItemDataRole.UserRole, info)
                self.list.viewport().update()

                # если этот канал сейчас выбран — обновляем большую аватарку
                if channel_id == self._current_id:
                    show_avatar(self.avatar, info.name, info.id, 76, path)
                break

    def current_info(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def refresh(self):
        self.list.viewport().update()
        self.panel.refresh()

    # ---------- внутреннее ----------

    def _filter(self, text):
        query = text.strip().lower()
        for row in range(self.list.count()):
            item = self.list.item(row)
            info = item.data(Qt.ItemDataRole.UserRole)
            haystack = f"{info.name} {info.username} {info.id}".lower()
            item.setHidden(bool(query) and query not in haystack)

    def _on_current(self, current, previous):
        if current is None:
            self._current_id = None
            self.pages.setCurrentIndex(0)
            self._detail = False  # выделения нет — в узком режиме остаётся список
            self._apply_visibility()
            return

        info = current.data(Qt.ItemDataRole.UserRole)
        self._current_id = info.id

        show_avatar(
            self.avatar, info.name, info.id, 76, getattr(info, "avatar_path", None)
        )

        self.title.setText(info.name)
        username = f"@{info.username}" if info.username else "приватный, без username"
        self.subtitle.setText(f"{info.kind} · {username}")
        self.id_label.setText(f"ID: {info.id}")
        self.photos_card.set_value("…")
        self.videos_card.set_value("…")
        self.pages.setCurrentIndex(1)
        self.channel_selected.emit(info)

    def set_refreshing(self, refreshing: bool):
        """Блокирует кнопку и меняет текст во время обновления."""
        self.refresh_btn.setEnabled(not refreshing)
        if refreshing:
            self.summary.setText("Обновление…")

    def set_locked(self, locked):
        """Пока идёт скачивание, выбрать другой канал нельзя."""
        self.list.setEnabled(not locked)
        self.search.setEnabled(not locked)
        self.refresh_btn.setEnabled(not locked)
        self.summary.setText("Идёт скачивание…" if locked else self._summary_text)
