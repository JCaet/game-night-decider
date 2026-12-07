import logging
import os
import sys

from dotenv import load_dotenv

# Load env vars first
load_dotenv()

from telegram.ext import (  # noqa: E402
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from src.bot.handlers import (  # noqa: E402
    add_game,
    add_guest,
    ballot_button_callback,
    cancel_night,
    cancel_night_callback,
    create_poll,
    custom_poll_action_callback,
    cycle_vote_limit_callback,
    guest_game,
    help_command,
    join_lobby_callback,
    leave_lobby_callback,
    manage_collection,
    manage_collection_callback,
    poll_add_select_callback,
    poll_settings_callback,
    prompt_reply,
    restart_night_callback,
    resume_night_callback,
    set_bgg,
    start,
    start_night,
    start_poll_callback,
    test_mode,
    toggle_allow_adding_callback,
    toggle_hide_results_callback,
    toggle_hide_voters_callback,
    toggle_shuffle_callback,
    toggle_weights_callback,
    widget_query_callback,
)
from src.bot.widgets import WIDGET_QUERY_UPDATE, WidgetQueryHandler  # noqa: E402

# Telegram only sends update types newer than its defaults when asked, and
# python-telegram-bot has no constant for this one yet.
ALLOWED_UPDATES = ["message", "edited_message", "callback_query", WIDGET_QUERY_UPDATE]

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)


def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN not set!")
        sys.exit(1)

    # concurrent_updates lets votes from different users process in parallel
    # instead of serializing one-update-at-a-time. Safe here because cast_vote
    # uses a row-level lock (Postgres) + IntegrityError handling for races.
    app = ApplicationBuilder().token(token).concurrent_updates(True).build()

    # Handlers
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("setbgg", set_bgg))
    app.add_handler(CommandHandler("addgame", add_game))
    app.add_handler(CommandHandler("gamenight", start_night))
    app.add_handler(CommandHandler("poll", create_poll))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("testmode", test_mode))
    app.add_handler(CommandHandler("addguest", add_guest))
    app.add_handler(CommandHandler("guestgame", guest_game))
    app.add_handler(CommandHandler("manage", manage_collection))
    app.add_handler(CommandHandler("cancel", cancel_night))
    app.add_handler(CallbackQueryHandler(join_lobby_callback, pattern="^join_lobby$"))
    app.add_handler(CallbackQueryHandler(leave_lobby_callback, pattern="^leave_lobby$"))
    app.add_handler(CallbackQueryHandler(resume_night_callback, pattern="^resume_night$"))
    app.add_handler(CallbackQueryHandler(restart_night_callback, pattern="^restart_night$"))
    app.add_handler(CallbackQueryHandler(start_poll_callback, pattern="^start_poll$"))
    app.add_handler(CallbackQueryHandler(cancel_night_callback, pattern="^cancel_night$"))
    app.add_handler(CallbackQueryHandler(toggle_weights_callback, pattern="^toggle_weights$"))
    app.add_handler(CallbackQueryHandler(poll_settings_callback, pattern="^poll_settings$"))
    # Votes come from each player's ballot: button taps, or widget queries if
    # ballots are widgets.
    app.add_handler(CallbackQueryHandler(ballot_button_callback, pattern=r"^ballot_"))
    app.add_handler(WidgetQueryHandler(widget_query_callback))
    app.add_handler(CallbackQueryHandler(custom_poll_action_callback, pattern=r"^poll_guest:"))
    app.add_handler(CallbackQueryHandler(custom_poll_action_callback, pattern=r"^poll_mygame:"))
    # Those two buttons ask for a name; it arrives as a reply to their prompt.
    app.add_handler(MessageHandler(filters.REPLY & filters.TEXT & ~filters.COMMAND, prompt_reply))
    app.add_handler(CallbackQueryHandler(custom_poll_action_callback, pattern=r"^poll_close:"))
    app.add_handler(
        CallbackQueryHandler(toggle_hide_voters_callback, pattern=r"^toggle_hide_voters$")
    )
    app.add_handler(CallbackQueryHandler(cycle_vote_limit_callback, pattern=r"^cycle_vote_limit$"))
    app.add_handler(CallbackQueryHandler(toggle_shuffle_callback, pattern=r"^toggle_shuffle$"))
    app.add_handler(
        CallbackQueryHandler(toggle_hide_results_callback, pattern=r"^toggle_hide_results$")
    )
    app.add_handler(
        CallbackQueryHandler(toggle_allow_adding_callback, pattern=r"^toggle_allow_adding$")
    )
    app.add_handler(CallbackQueryHandler(custom_poll_action_callback, pattern=r"^poll_add:"))
    app.add_handler(CallbackQueryHandler(poll_add_select_callback, pattern=r"^poll_add_select:"))
    app.add_handler(CallbackQueryHandler(poll_add_select_callback, pattern=r"^poll_add_cancel:"))
    app.add_handler(CallbackQueryHandler(manage_collection_callback, pattern="^manage:"))

    if webhook_url := os.getenv("WEBHOOK_URL"):
        port = int(os.getenv("PORT", "8080"))
        webhook_secret = os.getenv("WEBHOOK_SECRET")
        if not webhook_secret:
            logger.error("WEBHOOK_SECRET is required when running in webhook mode")
            sys.exit(1)
        logger.info(f"Starting webhook on port {port}...")
        app.run_webhook(
            listen="0.0.0.0",
            port=port,
            url_path="telegram",
            webhook_url=f"{webhook_url}/telegram",
            secret_token=webhook_secret,
            allowed_updates=ALLOWED_UPDATES,
        )
    else:
        logger.info("Bot is polling...")
        app.run_polling(allowed_updates=ALLOWED_UPDATES)


if __name__ == "__main__":
    main()
