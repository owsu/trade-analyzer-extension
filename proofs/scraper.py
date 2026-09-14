from __future__ import annotations

import asyncio
import json
import os

import discord
from dotenv import load_dotenv

from parser import ProofParseError, parse_proof


load_dotenv()

CHANNEL_ID = int(os.getenv("PROOF_CHANNEL_ID", "535250426061258753"))
BACKFILL_LIMIT = int(os.getenv("PROOF_BACKFILL_LIMIT", "5"))
PARSER_COOLDOWN_SECONDS = float(os.getenv("PROOF_PARSER_COOLDOWN", "2"))


class ProofBot(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)

        self.proof_queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
        self._worker_task: asyncio.Task | None = None
        self._did_backfill = False

    async def setup_hook(self) -> None:
        self._worker_task = asyncio.create_task(self._proof_worker())

    async def close(self) -> None:
        if self._worker_task:
            self._worker_task.cancel()
        await super().close()

    async def on_ready(self) -> None:
        print(f"Logged in as {self.user}")

        # on_ready can fire more than once after reconnects. Backfill once only.
        if self._did_backfill:
            return
        self._did_backfill = True

        channel = self.get_channel(CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.fetch_channel(CHANNEL_ID)
            except discord.DiscordException as exc:
                print(f"Could not access proof channel {CHANNEL_ID}: {exc}")
                return

        if not hasattr(channel, "history"):
            print(f"Channel {CHANNEL_ID} does not support message history")
            return

        async for message in channel.history(limit=BACKFILL_LIMIT, oldest_first=True):
            await self._enqueue_message(message)

    async def on_message(self, message: discord.Message) -> None:
        if message.author == self.user:
            return
        if message.channel.id != CHANNEL_ID:
            return
        await self._enqueue_message(message)

    async def _enqueue_message(self, message: discord.Message) -> None:
        content = (message.content or "").strip()
        if content:
            await self.proof_queue.put((message.id, content))

    async def _proof_worker(self) -> None:
        while True:
            message_id, content = await self.proof_queue.get()
            try:
                # Gemini's SDK call here is synchronous. Running it in a worker
                # thread keeps Discord's event loop responsive.
                proof = await asyncio.to_thread(parse_proof, content)
                print(
                    json.dumps(
                        {
                            "discord_message_id": message_id,
                            **proof.model_dump(mode="json"),
                        },
                        indent=2,
                    )
                )
            except ProofParseError as exc:
                print(f"Proof {message_id} could not be parsed: {exc}")
            except Exception as exc:
                # Keep the worker alive if one message/API call fails.
                print(f"Proof {message_id} failed: {type(exc).__name__}: {exc}")
            finally:
                self.proof_queue.task_done()

            # Simple single-worker pacing. Replace with a proper rate limiter
            # later if you scale proof ingestion.
            await asyncio.sleep(PARSER_COOLDOWN_SECONDS)


def main() -> None:
    # Intentionally require a BOT token. Do not automate a normal user account.
    token = os.getenv("DISCORD_BOT_TOKEN")
    if not token:
        raise RuntimeError(
            "DISCORD_BOT_TOKEN is missing. Use a Discord bot token, not a normal user token."
        )

    client = ProofBot()
    client.run(token)


if __name__ == "__main__":
    main()
