import re


from functions.base import TelethonFunction
from functions.base.base import AccountLimited
from modules import login as sign_in
from modules import rich_message


def is_phone(peer: str) -> bool:
    """A phone number (+7 999 123-45-67), not a @username or a t.me link: a username never starts with a digit."""
    return re.fullmatch(r"\+?[\d\s()-]+", peer) is not None and sign_in.normalize_phone(peer) is not None


class PmBroadcastFunc(TelethonFunction):
    """Broadcast to PM"""

    async def broadcast(self, session, peer, content, by_phone_number, report):
        async def act(me) -> str:
            target = peer
            if by_phone_number:
                try:
                    users = await self.import_phone_contact(session, peer)
                except Exception as err:
                    raise LookupError(f"не удалось найти номер {peer}: {err}") from err
                if not users:
                    raise LookupError(f"не удалось найти номер {peer}")
                target = users[0]
            try:
                await rich_message.send(session, target, content, self.safe_call, report=report)
            except AccountLimited as err:
                raise RuntimeError(f"лимит: {err}") from err
            except Exception as err:
                raise RuntimeError(rich_message.refusal_reason(err) or str(err)) from err
            return "отправлено."

        await self.each_worker(session, report, act, "не отправлено")

    async def run(self, peer, content, by_phone_number, report):
        await self.run_sequential(
            lambda session, report: self.broadcast(session, peer, content, by_phone_number, report),
            report,
            pause="worker_gap",
        )
