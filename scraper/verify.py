"""Check a scraped posts file against the live channel.

`scrape` walks the channel with `iter_messages` (messages.getHistory). This probes
every id that is *absent* from the scrape with `get_messages(ids=...)`
(messages.getMessages) — an independent API path — so a gap that is a real,
un-scraped post can be told apart from an ordinary deletion.
"""

import asyncio
import itertools
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd
from telethon.errors import ChannelPrivateError, FloodWaitError
from telethon.tl.types import MessageService

from scraper.config import Credentials
from scraper.errors import ScrapeError, ScrapeInterrupted
from scraper.datafiles import read_table, resolve_inputs, save_table
from scraper.channels import _channel_ref, _resolve_topic, _topic_id, _warm_channel
from scraper.scrape import connect, NET_ERRORS, RETRYABLE_RPC, SEP, StopSignal, watch_stop

ID_BATCH = 200          # messages.getMessages accepts up to 200 ids per call
BATCH_PAUSE = 0.3       # gentle spacing between probe batches
BOUND_PROBE_CAP = 5000  # cap the id sweep beyond the scraped range


@dataclass
class VerifyParams:
    input: str
    channel: str
    date_min: datetime
    date_max: datetime
    output: str = ""
    # set from outside the run (the bot's ⏹) to stop it (it ends as interrupted)
    stop: StopSignal | None = None
    # called with (checked, total) after each batch of the absent-id probe: the bot's 📊 button
    on_progress: Callable[[int, int], None] | None = None


def _chunks(iterable, n):
    """Yield successive lists of up to `n` items. Works on a list or a lazy
    generator, so a huge id range can be probed without materialising it."""
    it = iter(iterable)
    while batch := list(itertools.islice(it, n)):
        yield batch


def _load_saved(pattern: str, group: str) -> pd.DataFrame:
    """The saved posts' ids - never the posts' text: a giant scrape's file is read by its few
    needed columns only."""
    columns = ["Group", "Message ID", "Reactor ID"]
    frames = []
    for p in resolve_inputs(pattern):
        df = read_table(p, columns=columns)
        # a folder input also holds the run's _reactors / _participants files
        if "Reactor ID" in df.columns or "Message ID" not in df.columns:
            print(f"  - skipped {p.name}: not a posts file")
            continue
        if keyword := df.attrs.get("keyword"):  # its posts without the word were left out on purpose
            raise ScrapeError(f"{p.name}: парсинг собран с фильтром по слову «{keyword}» — верификация сверяет "
                             "полный парсинг и покажет каждый пост без этого слова как пропущенный. "
                             "Проверяйте парсинг без фильтра.")
        frames.append(df)
    if not frames:
        raise ScrapeError(f"{pattern}: нет файла постов парсинга — укажите файл *_posts, а не *_reactors")
    df = pd.concat(frames, ignore_index=True)
    if "Group" in df.columns:  # a multi-channel scrape: ids of other channels are not ours
        groups = df["Group"].astype(str)
        df = df[groups.str.lower() == group.lower()]
        if df.empty:
            raise ScrapeError(f"{pattern}: нет строк для {group}; группы в файле: "
                             f"{sorted(set(groups.dropna()))}")
    df = df[df["Message ID"].notna()].copy()
    # dedup on the int: _posts files store the id as str, _until_ snapshots as int
    df["_id"] = df["Message ID"].astype(int)
    return df.drop_duplicates(subset="_id")


async def _classify_absent(client, entity, ids, params: VerifyParams, on_batch=None, topic=None):
    """Probe `ids`; return ([(id, date), ...] real in-window posts, counts dict).
    on_batch(checked) is called after each batch. With `topic` (a forum topic's scrape) the
    other topics' messages are not missed posts."""
    missed, counts = [], {"deleted": 0, "service": 0, "out_of_window": 0, "other_topic": 0}
    checked = 0
    for batch in _chunks(ids, ID_BATCH):
        for mid, m in zip(batch, await client.get_messages(entity, ids=batch), strict=True):
            if m is None:
                counts["deleted"] += 1
            elif isinstance(m, MessageService) or getattr(m, "action", None) is not None:
                counts["service"] += 1
            elif not (params.date_min <= m.date <= params.date_max):
                counts["out_of_window"] += 1
            elif topic is not None and _topic_id(m, True) != topic:
                counts["other_topic"] += 1
            else:
                missed.append((mid, m.date))
        checked += len(batch)
        if on_batch is not None:
            on_batch(checked)
        await asyncio.sleep(BATCH_PAUSE)
    return missed, counts


async def _verify(creds: Credentials, params: VerifyParams):
    ref = _channel_ref(params.channel)
    # before connecting: ⏹ must work while a dead proxy is retried for hours
    watcher = watch_stop(params.stop)
    try:
        client = await connect(creds)
    except BaseException:  # a stop lands in run(), which reports it as interrupted
        if watcher is not None:
            watcher.cancel()
        raise

    flagged = []          # (id, date, reason)
    try:
        await _warm_channel(client, ref, dialogs_loaded=False)
        try:
            entity = await client.get_entity(ref.arg)
        except (ValueError, ChannelPrivateError) as exc:  # unknown username, or a chat this account is not in
            raise ScrapeError(f"{params.channel}: {exc}") from exc
        ref, _ = await _resolve_topic(client, ref, entity)  # a topic's scrape has its own Group
        df = _load_saved(params.input, f"@{ref.slug}")
        saved = set(df["_id"])
        id_min, id_max = min(saved), max(saved)
        newest = await client.get_messages(entity, limit=1)
        oldest = await client.get_messages(entity, limit=1, reverse=True)
        total = (await client.get_messages(entity, limit=0)).total
        newest = newest[0] if newest else None
        oldest = oldest[0] if oldest else None

        print(SEP)
        print(f'verify "{params.input}"  vs  {params.channel} '
              f'("{getattr(entity, "title", "")}")')
        print(f"  saved posts:   {len(saved):>8}   (id {id_min}..{id_max})")
        print(f"  channel total: {total:>8}   "
              f"(newest id {getattr(newest, 'id', '?')}, oldest id {getattr(oldest, 'id', '?')})")
        print(SEP)

        # check: every id absent from the scrape, within the scraped range. Stream the
        # ids (id_min..id_max can span millions): the count is exact arithmetically
        # (id_min/id_max are min/max of the saved set, so every saved id is in range).
        n_absent = (id_max - id_min + 1) - len(saved)
        absent = (i for i in range(id_min, id_max + 1) if i not in saved)
        note = "  (this will take a few minutes)" if n_absent > 20_000 else ""
        print(f"id range {id_min}..{id_max}: {n_absent} absent id(s), probing...{note}")
        if params.on_progress is not None:
            params.on_progress(0, n_absent)
        missed, counts = await _classify_absent(
            client, entity, absent, params,
            on_batch=None if (progress := params.on_progress) is None
            else (lambda checked: progress(checked, n_absent)),
            topic=ref.topic)
        other = f"{counts['other_topic']} other topics, " if ref.topic is not None else ""
        print(f"  {counts['deleted']} deleted/never existed, {counts['service']} service, "
              f"{counts['out_of_window']} outside dates, {other}{len(missed)} REAL POSTS MISSED")
        for mid, mdate in missed:
            print(f"    ! missed id {mid}  {mdate:%Y-%m-%d %H:%M}")
            flagged.append((mid, mdate, "missed"))

        # check: the scrape reached the oldest in-window message. The window starts
        # right after the last message older than date_min (or at the channel's first).
        before = await client.get_messages(entity, limit=1, offset_date=params.date_min)
        lo_start = before[0].id + 1 if before else getattr(oldest, "id", id_min)
        if lo_start < id_min:
            capped = id_min - lo_start > BOUND_PROBE_CAP
            lo = range(lo_start, min(id_min, lo_start + BOUND_PROBE_CAP))
            lo_missed, _ = await _classify_absent(client, entity, list(lo), params, topic=ref.topic)
            print(f"lower bound: window starts at id {lo_start} < first saved {id_min} -> "
                  f"{'>=' if capped else ''}{len(lo_missed)} in-window post(s) before the scrape")
            for mid, mdate in lo_missed:
                flagged.append((mid, mdate, "before-first-saved"))

        # check: nothing in-window newer than the last saved id (offset_date is exclusive)
        last_in = await client.get_messages(entity, limit=1,
                                            offset_date=params.date_max + timedelta(seconds=1))
        if last_in and last_in[0].id > id_max:
            capped = last_in[0].id - id_max > BOUND_PROBE_CAP
            hi = range(id_max + 1, min(last_in[0].id + 1, id_max + 1 + BOUND_PROBE_CAP))
            hi_missed, _ = await _classify_absent(client, entity, list(hi), params, topic=ref.topic)
            print(f"upper bound: {'>=' if capped else ''}{len(hi_missed)} in-window post(s) "
                  f"after the last saved id {id_max}")
            for mid, mdate in hi_missed:
                flagged.append((mid, mdate, "after-last-saved"))
    finally:
        if watcher is not None:
            watcher.cancel()
        await client.disconnect()

    return flagged


def run(creds: Credentials, params: VerifyParams) -> int:
    """How many posts the scrape missed (written to params.output, if any); ScrapeInterrupted for a run cut short,
    ScrapeError for an input it can't check."""
    try:
        flagged = asyncio.run(_verify(creds, params))
    except (KeyboardInterrupt, asyncio.CancelledError, *NET_ERRORS, FloodWaitError,
            *RETRYABLE_RPC) as exc:  # CancelledError: a stop, which must not escape the thread
        print(SEP)
        print(f"Verification interrupted ({type(exc).__name__}) — re-run to finish.")
        raise ScrapeInterrupted() from None
    print(SEP)

    if params.output and flagged:
        rows = [{"Message ID": i, "Date": d, "Reason": r} for i, d, r in flagged]
        out = save_table(pd.DataFrame(rows), params.output, "parquet")
        print(f"flagged ids -> {out}")

    if flagged:
        print(f"RESULT: {len(flagged)} message(s) missed by the scrape — re-scrape "
              f"the affected date range(s).")
    else:
        print("RESULT: 0 posts missed — the scrape is complete for this id range.")
    return len(flagged)
