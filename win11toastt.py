from time import sleep

from win11toast import notify, toast, update_progress

notify(
    progress={
        "title": "Telegram скачивания",
        "status": "Идет скачивания...",
        "value": "0",
        "valueStringOverride": "0/10 постов",
    }
)

for i in range(1, 11):
    sleep(1)
    update_progress({"value": i / 10, "valueStringOverride": f"{i}/10 постов"})

update_progress({"status": "Скачивание завершилось успешно!"})

buttons = [
    {
        "activationType": "protocol",
        "arguments": "file:///C:/Users/PC-AMIR/Downloads",
        "content": "Открыть папку",
    }
]

toast("Готово", "Файлы сохранены", buttons=buttons)
