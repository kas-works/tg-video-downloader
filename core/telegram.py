from core.common import DateRange
from core.utils import is_skipped


def is_post(group):
    """Настоящий пост: есть текст, фото или видео. Служебные сообщения (закрепление, смена фото канала)
    и заглушки про авторские права постом не считаются."""
    if any(getattr(msg, "action", None) for msg in group):
        return False
    if any(is_skipped(msg) for msg in group):
        return False
    return any(msg.text or msg.photo or msg.video for msg in group)


async def _groups(client, entity, reverse):
    """Сообщения канала, сгруппированные в посты: альбом (общий grouped_id) идёт одной группой."""
    group, group_id = [], None
    async for msg in client.iter_messages(entity, reverse=reverse):
        if msg.grouped_id and msg.grouped_id == group_id:
            group.append(msg)
            continue
        if group:
            yield group
        group, group_id = [msg], msg.grouped_id
    if group:
        yield group


async def _groups_in_range(client, entity, period):
    """Посты за период, от новых к старым. Дальше начала периода не заходим.
    Альбом не обрываем: его сообщения идут подряд и отличаются на секунды, а граница могла пройти между ними."""
    group, group_id = [], None
    async for msg in client.iter_messages(entity, offset_date=period.end_utc):
        if msg.date < period.start_utc:
            if group and msg.grouped_id and msg.grouped_id == group_id:
                group.append(msg)
                continue
            break
        if msg.grouped_id and msg.grouped_id == group_id:
            group.append(msg)
            continue
        if group:
            yield group
        group, group_id = [msg], msg.grouped_id
    if group:
        yield group


async def iter_posts(client, entity, limit=None):
    """Отдаёт посты как списки сообщений.
    limit=None: все посты подряд. limit=число: только настоящие посты, начиная с новых, не больше N.
    limit=DateRange: посты за период, от новых к старым."""
    if isinstance(limit, DateRange):
        async for group in _groups_in_range(client, entity, limit):
            yield group
        return

    posts = 0
    async for group in _groups(client, entity, reverse=limit is None):
        if not limit:
            yield group
            continue
        if not is_post(group):
            continue
        yield group
        posts += 1
        if posts >= limit:
            return


async def _newest_before(client, entity, moment):
    """Самое новое сообщение, вышедшее раньше указанного момента (или None)."""
    async for msg in client.iter_messages(entity, offset_date=moment, limit=1):
        return msg
    return None


async def _range_total(client, entity, period):
    """Сколько номеров сообщений занимает период: по ним считаем ход работы без полного прохода.
    Удалённые сообщения тоже занимают номера, поэтому число приблизительное."""
    newest = await _newest_before(client, entity, period.end_utc)
    if newest is None or newest.date < period.start_utc:
        period.begin(0)
        return 0  # в этом периоде сообщений нет
    older = await _newest_before(client, entity, period.start_utc)
    period.begin(newest.id)
    return newest.id + 1 - (older.id if older else 0)


async def scan_size(client, entity, limit):
    """(всего, единица) для прогресса: период и обычный режим считаем по сообщениям, N последних по постам."""
    if isinstance(limit, DateRange):
        return await _range_total(client, entity, limit), "сообщений"
    if limit:
        return limit, "постов"
    return (await client.get_messages(entity, limit=0)).total, "сообщений"


def step(group, limit):
    """На сколько продвинулся прогресс после этой группы."""
    if isinstance(limit, DateRange):
        return limit.advance(group)
    return 1 if limit else len(group)
