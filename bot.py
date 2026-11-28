import asyncio
from pyrogram import Client, filters
from config import Config

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

app = Client(
    "account_store_bot",
    api_id=Config.API_ID,
    api_hash=Config.API_HASH,
    bot_token=Config.BOT_TOKEN,
    in_memory=True,
)


@app.on_message(filters.command("start"))
async def start_cmd(_, message):
    await message.reply_text("Bot chal raha hai! Test successful.")


@app.on_message(filters.private & filters.text)
async def echo_cmd(_, message):
    await message.reply_text(f"Mila: {message.text}")


if __name__ == "__main__":
    app.run()
