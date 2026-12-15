from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core.settings import display_name, profile_out_dir
from ui.toast import Toast


class SettingsDialog(QDialog):
    theme_changed = Signal(str)
    switch_requested = Signal()
    logout_requested = Signal()
    default_folder_changed = Signal(str)

    def __init__(self, parent, account_text, theme_name):
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.setModal(True)
        self.setMinimumWidth(440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 24)
        layout.setSpacing(14)

        title = QLabel("Настройки")
        title.setProperty("role", "h2")

        account = QLabel(account_text)
        account.setProperty("role", "muted")
        account.setWordWrap(True)

        layout.addWidget(title)
        layout.addWidget(account)

        layout.addSpacing(8)
        layout.addWidget(QLabel("Тема оформления"))
        self.theme = QComboBox()
        self.theme.addItem("Тёмная", "dark")
        self.theme.addItem("Светлая", "light")
        self.theme.setCurrentIndex(max(0, self.theme.findData(theme_name)))
        self.theme.currentIndexChanged.connect(self._on_theme)
        layout.addWidget(self.theme)

        # --- Секция: Папка сохранения по умолчанию ---
        layout.addSpacing(12)
        layout.addWidget(QLabel("Папка сохранения по умолчанию"))

        folder_row = QHBoxLayout()
        folder_row.setSpacing(10)

        self.change_folder_btn = QPushButton("Изменить…")
        self.change_folder_btn.clicked.connect(self._on_change_folder)
        folder_row.addWidget(self.change_folder_btn)

        # Кнопка-ссылка для открытия текущей папки в проводнике (эффект матового стекла)
        self.open_folder_btn = QPushButton("Не задана")
        self.open_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_folder_btn.setToolTip("Открыть папку в проводнике")
        self.open_folder_btn.clicked.connect(self._on_open_folder)

        self.open_folder_btn.setStyleSheet("""
            QPushButton {
                background-color: rgba(255, 255, 255, 0.08);
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 8px;
                color: rgba(255, 255, 255, 0.8);
                padding: 8px 14px;
                text-align: left;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 0.14);
                border: 1px solid rgba(255, 255, 255, 0.28);
                color: rgba(255, 255, 255, 0.95);
            }
            QPushButton:pressed {
                background-color: rgba(255, 255, 255, 0.20);
            }
            QPushButton:disabled {
                background-color: rgba(255, 255, 255, 0.03);
                border: 1px solid rgba(255, 255, 255, 0.08);
                color: rgba(255, 255, 255, 0.35);
            }
        """)

        folder_row.addWidget(self.open_folder_btn, 1)
        folder_row.addStretch(1)
        layout.addLayout(folder_row)

        # --- НОВАЯ ПОДСКАЗКА: показывает итоговый путь сохранения ---
        self.path_hint = QLabel()
        self.path_hint.setProperty("role", "muted")
        self.path_hint.setWordWrap(True)
        self.path_hint.setTextFormat(
            Qt.TextFormat.RichText
        )  # <-- ДОБАВЛЕНО: явно включаем HTML
        layout.addWidget(self.path_hint)
        # ---------------------------------------------------------------
        # -----------------------------------------------

        layout.addSpacing(12)
        switch = QPushButton("Сменить профиль")
        switch.clicked.connect(self._on_switch)
        layout.addWidget(switch)

        logout = QPushButton("Выйти из аккаунта")
        logout.setProperty("role", "danger")
        logout.clicked.connect(self._on_logout)
        layout.addWidget(logout)

        buttons = QHBoxLayout()
        close = QPushButton("Закрыть")
        close.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addSpacing(6)
        layout.addLayout(buttons)

        # Инициализируем отображение текущей папки и подсказки при открытии окна
        self._update_folder_button()
        self._update_path_hint()

    def _on_theme(self, index):
        self.theme_changed.emit(self.theme.itemData(index))

    def _on_change_folder(self):
        profile = getattr(self.parent(), "profile", None)
        current_dir = profile.get("out_dir", "") if profile else ""

        folder = QFileDialog.getExistingDirectory(
            self,
            "Выберите папку сохранения по умолчанию",
            current_dir,
        )
        if not folder:
            return

        # Предупреждение о том, что папка профиля не будет создаваться автоматически
        warning = QMessageBox(self)
        warning.setWindowTitle("Папка сохранения")
        warning.setIcon(QMessageBox.Icon.Warning)
        warning.setText("Папка выбрана.")
        warning.setInformativeText(
            f"Файлы каналов будут сохраняться напрямую в:\n{folder}\n\n"
            "Подпапка с именем профиля создаваться НЕ будет. "
            "Если у вас несколько профилей, их файлы могут перемешаться.\n\n"
            "Рекомендуем создать отдельную папку для каждого профиля "
            "(например, «Telegram/Профиль_1»).\n\n"
            "Использовать эту папку?"
        )
        use_btn = warning.addButton("Использовать", QMessageBox.ButtonRole.AcceptRole)
        warning.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        warning.exec()

        if warning.clickedButton() is not use_btn:
            return

        self.default_folder_changed.emit(folder)
        self._update_folder_button(folder)
        self._update_path_hint(folder)  # <-- Обновляем подсказку сразу после выбора

    def _on_open_folder(self):
        """Открывает текущую папку в проводнике или показывает toast, если папки нет."""
        from pathlib import Path

        profile = getattr(self.parent(), "profile", None)
        folder_path = profile.get("out_dir", "") if profile else ""

        if not folder_path:
            Toast(
                self,
                "Папка не задана. Выберите папку сохранения.",
                anchor_widget=self.open_folder_btn,  # <-- передаём кнопку
            ).show_toast()
            return

        if not Path(folder_path).exists():
            Toast(
                self,
                "Такой папки нет. Скачайте какой-нибудь канал, "
                "и папка создастся автоматически.",
                duration=3500,
                anchor_widget=self.open_folder_btn,  # <-- передаём кнопку
            ).show_toast()
            return

        QDesktopServices.openUrl(QUrl.fromLocalFile(folder_path))

    def _update_folder_button(self, new_folder=None):
        """Обновляет текст кнопки с путём к папке и её активность."""
        profile = getattr(self.parent(), "profile", None)
        folder_path = new_folder or (profile.get("out_dir", "") if profile else "")

        if not folder_path:
            self.open_folder_btn.setText("Не задана")
            self.open_folder_btn.setEnabled(False)
        else:
            self.open_folder_btn.setText(folder_path)
            self.open_folder_btn.setEnabled(True)

    def _update_path_hint(self, new_folder=None):
        """Обновляет текстовую подсказку о том, как будут сохраняться посты."""
        profile = getattr(self.parent(), "profile", None)
        if not profile:
            self.path_hint.setText("")
            return

        # Если пользователь только что выбрал новую папку, временно подставляем её,
        # чтобы подсказка обновилась мгновенно (до сохранения в settings)
        if new_folder:
            profile = dict(profile)  # копия, чтобы не менять оригинал
            profile["out_dir"] = new_folder

        settings = getattr(self.parent(), "settings", None)
        if not settings:
            self.path_hint.setText("")
            return

        # Получаем реальную папку, куда будут сохраняться каналы
        base_dir = profile_out_dir(settings, profile)

        self.path_hint.setText(
            f"Посты будут сохраняться в папке\n{base_dir}/<i>{{канал}}</i>"
        )

    def _on_switch(self):
        self.switch_requested.emit()
        self.accept()

    def _on_logout(self):
        self.logout_requested.emit()
        self.accept()
