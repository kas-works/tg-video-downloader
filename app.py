"""
TODO: Сделать такую фичу, чтоб в поле "Сколько постов, появился еще один пункт -
по датам с какого, по какого скачивать". Там нужно добавить тот самый пункт и
при клике будет отображаться календарь, мы будем сами выбирать интервал, с какого
по какое нужно скачать. По умолчанию при таком раскладе время будет 00:00 и до
и после

Мы сделали эту фичу, сейчас еще раз ее проверим на работоспособность
"""

from sys import argv
from sys import exit as sys_exit

from PySide6.QtWidgets import QApplication

from core.settings import load_settings
from ui.cursor import HandCursor
from ui.main_window import APP_TITLE, MainWindow
from ui.theme import apply_theme


def main():
    app = QApplication(argv)
    app.setApplicationName(APP_TITLE)
    app.installEventFilter(HandCursor(app))  # курсор-рука на кнопках и ссылках

    settings = load_settings()
    apply_theme(app, settings["theme"])

    window = MainWindow(settings)
    window.show()
    sys_exit(app.exec())


if __name__ == "__main__":
    print("Программа запущена!")
    main()
