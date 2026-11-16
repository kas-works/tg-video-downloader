from datetime import date, timedelta

from PySide6.QtCore import QDate, QLocale, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextCharFormat,
)
from PySide6.QtWidgets import QCalendarWidget, QPushButton, QToolButton

from ui import theme

EARLIEST = date(2013, 8, 1)  # Telegram появился в августе 2013
FIELD_HEIGHT = 46
FIELD_WIDTH = 190
ICON = 20
SHARPNESS = 2


def _canvas():
    pixmap = QPixmap(24 * SHARPNESS, 24 * SHARPNESS)
    pixmap.setDevicePixelRatio(SHARPNESS)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    return pixmap, painter


def _pen(color):
    pen = QPen(QColor(color), 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def calendar_icon(color):
    pixmap, painter = _canvas()
    painter.setPen(_pen(color))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(3.5, 5.0, 17.0, 15.5), 3.0, 3.0)
    painter.drawLine(QPointF(3.5, 10.0), QPointF(20.5, 10.0))
    painter.drawLine(QPointF(8.0, 3.0), QPointF(8.0, 6.5))
    painter.drawLine(QPointF(16.0, 3.0), QPointF(16.0, 6.5))
    painter.end()
    return QIcon(pixmap)


def arrow_icon(color, direction):
    pixmap, painter = _canvas()
    painter.setPen(_pen(color))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    if direction == "left":
        path.moveTo(14.5, 6.5)
        path.lineTo(9.0, 12.0)
        path.lineTo(14.5, 17.5)
    else:
        path.moveTo(9.5, 6.5)
        path.lineTo(15.0, 12.0)
        path.lineTo(9.5, 17.5)
    painter.drawPath(path)
    painter.end()
    return QIcon(pixmap)


def style_calendar(calendar):
    """Подгоняет календарь под тему."""
    colors = theme.palette()

    for name, direction in (
        ("qt_calendar_prevmonth", "left"),
        ("qt_calendar_nextmonth", "right"),
    ):
        button = calendar.findChild(QToolButton, name)
        if button is not None:
            button.setIcon(arrow_icon(colors["text"], direction))
            button.setIconSize(QSize(18, 18))

    header = QTextCharFormat()
    header.setForeground(QColor(colors["muted"]))
    calendar.setHeaderTextFormat(header)

    normal = QTextCharFormat()
    normal.setForeground(QColor(colors["text"]))
    for day in (Qt.DayOfWeek.Saturday, Qt.DayOfWeek.Sunday):
        calendar.setWeekdayTextFormat(day, normal)


class DisabledCalendar(QCalendarWidget):
    """Календарь, в котором будущие даты выглядят неактивными."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._today = date.today()

    def paintCell(self, painter, rect, qdate):
        day = qdate.toPython()

        # Будущие даты — полупрозрачные и без реакций
        if day > self._today:
            colors = theme.palette()
            painter.save()
            painter.setPen(QColor(colors["muted"]))
            # делаем сильно бледнее
            color = QColor(colors["muted"])
            color.setAlpha(90)          # чем меньше — тем прозрачнее
            painter.setPen(color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(day.day))
            painter.restore()
            return

        # Обычные даты рисуем стандартно
        super().paintCell(painter, rect, qdate)


def to_qdate(value):
    return QDate(value.year, value.month, value.day)


class DateButton(QPushButton):
    """Поле с датой: по клику открывается календарь."""

    changed = Signal(object)  # datetime.date

    def __init__(self, parent=None):
        super().__init__(parent)
        self._value = date.today()
        self._calendar = None
        self.setProperty("role", "date")
        self.setMinimumSize(FIELD_WIDTH, FIELD_HEIGHT)
        self.setIconSize(QSize(ICON, ICON))
        self.clicked.connect(self._open)
        self.refresh()

    def value(self):
        return self._value

    def set_value(self, value):
        """Задать дату программно (сигнал changed не отправляется)."""
        self._value = min(max(value, EARLIEST), date.today())
        self.refresh()

    def refresh(self):
        self.setText(f"{self._value:%d.%m.%Y}")
        self.setIcon(calendar_icon(theme.palette()["muted"]))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def _open(self):
        if self._calendar is not None:
            self._calendar.deleteLater()

        today = date.today()
        calendar = DisabledCalendar()
        calendar.setWindowFlags(Qt.WindowType.Popup)
        calendar.setLocale(QLocale(QLocale.Language.Russian))
        calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        calendar.setGridVisible(False)
        calendar.setVerticalHeaderFormat(
            QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader
        )
        calendar.setMinimumDate(to_qdate(EARLIEST))
        calendar.setMaximumDate(to_qdate(today))
        calendar.setSelectedDate(to_qdate(self._value))
        style_calendar(calendar)
        calendar.clicked.connect(self._picked)

        self._calendar = calendar
        calendar.move(self.mapToGlobal(QPoint(0, self.height() + 6)))
        calendar.show()

    def _picked(self, picked):
        value = picked.toPython()
        if value > date.today():  # дополнительная защита
            return
        if self._calendar is not None:
            self._calendar.close()
        self.set_value(value)
        self.changed.emit(self._value)
