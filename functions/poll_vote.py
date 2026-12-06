

from telethon import functions
from functions.base import TelethonFunction


class PollVoteFunc(TelethonFunction):
    """Vote in poll"""

    async def vote(self, session, channel, post_id, option_number, report, comment=None):
        async def act(me) -> str:
            chat, msg_id = await self.resolve_message(session, channel, post_id, comment)
            message = await session.get_messages(chat, ids=msg_id)
            option = message.poll.poll.answers[option_number].option
            # safe_call waits out short FloodWaits so the vote lands; a long wait
            # raises AccountLimited, reported as the worker's failure.
            await self.call(session, functions.messages.SendVoteRequest(peer=chat, msg_id=msg_id, options=[option]))
            return "проголосовал"

        return await self.each_worker(session, report, act, "не проголосовал")

    async def answers(self, session, link) -> list[str]:
        """The poll's options as its voters see them (the bot offers them as buttons), read on `session`."""
        peer, message_id = self.parse_message_link(link)
        channel, post_id = await self.resolve_message(session, peer, message_id, self.comment_id(link))
        message = await session.get_messages(channel, ids=post_id)
        if message is None or message.poll is None:
            raise ValueError("в этом сообщении нет опроса")
        return [answer.text.text for answer in message.poll.poll.answers]

    async def run(self, link, option_number, report):
        channel, post_id = self.parse_message_link(link)
        comment = self.comment_id(link)  # a poll in a comment: its link carries ?comment=

        results = await self.run_sequential(
            lambda session, report: self.vote(session, channel, post_id, option_number, report, comment),
            report,
            pause="worker_gap",
        )

        # no ok/error keyword: the per-account lines above are what the job summary counts
        await report(f"Итого: {sum(results)}/{len(self.sessions)} воркеров")

        
