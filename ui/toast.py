"""
Toast-уведомление с плавной анимацией появления и исчезновения.
"""

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)


class Toast(QWidget):
    """Всплывающее уведомление с плавной анимацией."""

    def __init__(
        self,
        parent: QWidget,
        text: str,
        duration: int = 3000,
        anchor_widget: QWidget | None = None,
    ):
        super().__init__(parent)
        self._duration = duration
        self._anchor = anchor_widget

        # Настройка окна: без рамок, поверх родителя, прозрачный фон
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        # Основной контейнер с закруглёнными углами и тенью
        container = QWidget(self)
        container.setObjectName("toast_container")
        container.setStyleSheet("""
            #toast_container {
                background-color: rgba(30, 30, 30, 0.95);
                border: 1px solid rgba(255, 255, 255, 0.15);
                border-radius: 12px;
                padding: 14px 20px;
            }
        """)

        # Тень
        shadow = QGraphicsDropShadowEffect(container)
        shadow.setBlurRadius(20)
        shadow.setColor(QColor(0, 0, 0, 80))
        shadow.setOffset(0, 4)
        container.setGraphicsEffect(shadow)

        # Иконка (эмодзи) + текст
        layout = QHBoxLayout(container)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)

        icon = QLabel("⚠️")
        icon.setStyleSheet("font-size: 20px;")
        layout.addWidget(icon)

        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("""
            color: rgba(255, 255, 255, 0.9);
            font-size: 13px;
            line-height: 1.4;
        """)
        layout.addWidget(label, 1)

        # Внешний layout для позиционирования
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(container)

        # Анимация прозрачности
        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity)

        self._fade_in = QPropertyAnimation(self._opacity, b"opacity")
        self._fade_in.setDuration(250)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._fade_in.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._fade_out = QPropertyAnimation(self._opacity, b"opacity")
        self._fade_out.setDuration(250)
        self._fade_out.setStartValue(1.0)
        self._fade_out.setEndValue(0.0)
        self._fade_out.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade_out.finished.connect(self.close)

    def show_toast(self):
        """Показывает toast с анимацией, позиционируя его относительно anchor_widget."""
        parent = self.parentWidget()
        if not parent:
            return

        # Сначала показываем toast, чтобы он вычислил свой реальный размер
        self.show()
        self.raise_()

        # Небольшая задержка, чтобы Qt успел вычислить геометрию
        QTimer.singleShot(0, self._position_and_animate)

    def _position_and_animate(self):
        """Позиционирует toast и запускает анимацию."""
        parent = self.parentWidget()
        if not parent:
            return

        # 1. Гарантируем, что размер виджета вычислен корректно на основе контента
        self.adjustSize()
        toast_width = self.width()
        toast_height = self.height()

        # 2. Получаем границы родителя в ГЛОБАЛЬНЫХ координатах экрана
        # (это необходимо, так как из-за флага Qt.Tool виджет является окном верхнего уровня)
        parent_top_left = parent.mapToGlobal(parent.rect().topLeft())
        parent_bottom_right = parent.mapToGlobal(parent.rect().bottomRight())

        min_x = parent_top_left.x() + 10
        max_x = parent_bottom_right.x() - toast_width - 10

        if self._anchor:
            # Глобальные координаты нижнего края anchor
            anchor_bottom_left = self._anchor.mapToGlobal(
                self._anchor.rect().bottomLeft()
            )

            # ВАРИАНТ А: Привязка к левому краю кнопки (как в оригинале)
            x = anchor_bottom_left.x()
            y = anchor_bottom_left.y() + 8

            # ВАРИАНТ Б (Рекомендуемый): Центрирование toast относительно кнопки
            # Раскомментируй эти 2 строки и закомментируй 2 строки выше, если хочешь центрирования:
            # anchor_center_x = self._anchor.mapToGlobal(self._anchor.rect().center()).x()
            # x = anchor_center_x - (toast_width // 2)
            # y = anchor_bottom_left.y() + 8
        else:
            # Позиционирование в центре внизу родителя (в глобальных координатах)
            parent_width = parent_bottom_right.x() - parent_top_left.x()
            parent_height = parent_bottom_right.y() - parent_top_left.y()

            x = parent_top_left.x() + (parent_width - toast_width) // 2
            y = parent_bottom_right.y() - toast_height - 40

        # 3. Ограничиваем X, чтобы toast не вылезал за границы родителя
        # (используем встроенную функцию max/min для ограничения диапазона)
        x = max(min_x, min(x, max_x))

        # 4. move() для окон верхнего уровня принимает именно глобальные координаты!
        self.move(x, y)

        # 5. Запускаем анимацию
        self._fade_in.start()
        QTimer.singleShot(self._duration, self._start_fade_out)

    def _start_fade_out(self):
        self._fade_out.start()
