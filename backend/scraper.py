import os
from dotenv import load_dotenv
import discord

load_dotenv()
user_token = os.getenv("SCRAPER_TOKEN")

client = discord.Client()

@client.event
async def on_ready():
    print(f"Logged in as {client.user}")
    channel = client.get_channel(535250426061258753)
    async for message in channel.history(limit=200):
        print(f"Historical proof: {message.content}")

@client.event
async def on_message(message):
    if message.channel.id == 535250426061258753:
        print(f"New proof: {message.content}")

client.run(user_token)
