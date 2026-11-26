"""A worker's 2FA (cloud) password, set so that a seller's goes with its recovery email: a change keeps the email
(Telethon's edit_2fa leaves it as it was), the password taken off takes it along. The warmup (functions/warmup.py)
and 🔐 2FA (functions/2fa.py) set it so."""
import os

from telethon import functions


def warmup_password() -> str:
    """The warmup's password, every warmed worker's: WARMUP_2FA_PASSWORD in .env (a secret: never in the code or the
    README); "" if none is set."""
    return os.getenv("WARMUP_2FA_PASSWORD", "").strip()


async def set_password(client, current: str | None, new: str, has_password: bool) -> bool:
    """`new` as the password; the one there is (`current`) taken off first, its recovery email with it. True if an
    email is still there. One there the bot doesn't know (`current` None): refused before anything — Telethon would
    take nothing off. The old one taken off and the new one failed: said so — the account is without one until it is
    run again (no password to know then)."""
    if has_password:
        if current is None:
            raise ValueError("пароль 2FA стоит, но боту он неизвестен — сменить нельзя")
        await client.edit_2fa(current_password=current, new_password=None)
    try:
        await client.edit_2fa(new_password=new)
    except Exception as err:
        if has_password:
            raise RuntimeError(f"старый пароль снят, новый не поставлен — аккаунт сейчас без 2FA, "
                               f"запустите ещё раз ({err})") from err
        raise
    return bool((await client(functions.account.GetPasswordRequest())).has_recovery)
