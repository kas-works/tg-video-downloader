from datetime import datetime
from zoneinfo import ZoneInfo

# Текущее время в Казахстане (UTC+5)
kz_time = datetime.now(ZoneInfo('Asia/Almaty'))
print(f"{kz_time.hour}:{kz_time.minute}")


'''
# Создание конкретной даты и времени с таймзоной Казахстана
dt = datetime(2026, 11, 17, 12, 0, tzinfo=ZoneInfo('Asia/Almaty'))
print(dt)
'''
