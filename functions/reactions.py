import random

from telethon import functions, types
from functions.base import TelethonFunction


class ReactionsFunc(TelethonFunction):
    """Set or remove reactions on a message/post"""

    reactions = ['👍', '❤️', '🔥', '🥰', '👏', '😁', '🎉', '🤩', '👎', '🤯', '😱', '🤬', '😢', '🤮', '💩', '🙏']
    REMOVE = "remove"  # in place of a reaction: each worker takes its own off the message

    async def set_reaction(self, session, peer, message_id, report, reaction=None, comment=None):
        remove = reaction == self.REMOVE
        if not reaction:
            reaction = random.choice(self.reactions)
        # Telegram's reaction emoticons carry no variation selector: "❤️" is REACTION_INVALID
        reaction = reaction.replace("\ufe0f", "")

        async def act(me) -> str:
            chat, msg_id = await self.resolve_message(session, peer, message_id, comment)
            # safe_call waits out short FloodWaits so the reaction actually lands
            # (mass reactions on one post trip rate limits); a long wait raises
            # AccountLimited, reported as the worker's failure.
            await self.call(session, functions.messages.SendReactionRequest(
                peer=chat,
                msg_id=int(msg_id),
                # none: Telegram takes off this account's reactions (one that has none changes nothing)
                reaction=None if remove else [types.ReactionEmoji(emoticon=reaction)]
            ))
            return "реакция убрана" if remove else f"реакция «{reaction}» поставлена"

        await self.each_worker(session, report, act, "ошибка")

    async def run(self, link, reaction, report):
        peer, message_id = self.parse_message_link(link)
        comment = self.comment_id(link)  # a comment's link: the reaction goes on the comment

        await self.run_sequential(
            lambda session, report: self.set_reaction(session, peer, message_id, report,
                                                      reaction=reaction, comment=comment),
            report,
            pause="worker_gap",
        )
