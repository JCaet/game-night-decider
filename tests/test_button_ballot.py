"""Voting through button ballots: a message with buttons in each player's private chat."""

import re
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from telegram.constants import ChatType
from telegram.error import BadRequest

from src.bot.button_ballot import (
    BUTTON_BALLOT,
    MINE_TAB,
    BallotVotes,
    build_catalog,
    render_ballot,
)
from src.bot.handlers import ballot_button_callback, custom_poll_action_callback, start
from src.core import db
from src.core.models import (
    Collection,
    Game,
    GameNightPoll,
    PollBallot,
    PollVote,
    Session,
    SessionPlayer,
    User,
    VoteType,
)
from src.core.poll_service import PollService

CHAT_ID = 12345
POLL_ID = "poll_12345_1"
POLL_MESSAGE = 999
ALICE, BOB = 111, 222
NO_VOTES = BallotVotes(my_games=(), my_levels=())


# ============================================================================
# Drawing
# ============================================================================


def _catalog(*specs, starred=()):
    """A catalog from (id, name, complexity) triples."""
    games = [Game(id=i, name=n, complexity=c) for i, n, c in specs]
    return build_catalog("Crew", games, set(starred))


def _many(count, complexity=2.5):
    return [(i, f"Game {i:03}", complexity) for i in range(1, count + 1)]


def _labels(keyboard):
    return [[b.text for b in row] for row in keyboard.inline_keyboard]


def _data(keyboard):
    return [[b.callback_data for b in row] for row in keyboard.inline_keyboard]


def test_opens_on_the_heaviest_level_with_its_random_row_first():
    catalog = _catalog((1, "Azul", 1.8), (2, "Brass", 3.9), (3, "Homebrew", None))

    text, keyboard = render_ballot(catalog, NO_VOTES)

    assert _data(keyboard) == [
        ["ballot_level:3"],
        ["ballot_game:2"],
        [f"ballot_view:{MINE_TAB}:0", "ballot_view:3:0", "ballot_view:1:0", "ballot_view:0:0"],
    ]
    assert _labels(keyboard)[-1] == ["✅", "· 3 ·", "1", "N/A"]
    assert "Complexity 3 of 5" in text and "0 votes" in text


def test_shows_picks_stars_tallies_and_the_limit():
    catalog = _catalog((1, "Azul", 3.1), (2, "Brass", 3.9), starred=[2])
    votes = BallotVotes({2}, {3}, limit=5, game_counts={2: 4, 1: 1}, level_counts={3: 1})

    text, keyboard = render_ballot(catalog, votes)

    assert [row[0] for row in _labels(keyboard)[:3]] == [
        "✅ 🎲 Random complexity 3 game (1)",
        "✅ ⭐ Brass (4)",
        "Azul (1)",
    ]
    assert "2/5 votes" in text
    assert "✅ Brass" in text and "✅ 🎲 Random complexity 3 game" in text


def test_hidden_results_show_no_counts():
    votes = BallotVotes({1}, (), game_counts=None, level_counts=None)

    _, keyboard = render_ballot(_catalog((1, "Azul", 1.8)), votes)

    assert "✅ Azul" in _labels(keyboard)[1]


def test_own_picks_tab_lists_only_what_was_picked():
    catalog = _catalog((1, "Azul", 1.8), (2, "Brass", 3.9))
    votes = BallotVotes({1}, {3})

    text, keyboard = render_ballot(catalog, votes, MINE_TAB)

    assert _data(keyboard)[:-1] == [["ballot_level:3"], ["ballot_game:1"]]
    empty, _ = render_ballot(catalog, NO_VOTES, MINE_TAB)
    assert "Your votes" in text and "Nothing yet." in empty


def test_votes_for_games_no_longer_listed_are_not_counted():
    text, _ = render_ballot(_catalog((1, "Azul", 1.8)), BallotVotes({1, 77}, {5}, limit=3))

    assert "1/3 votes" in text


def test_every_game_is_reachable_exactly_once_by_paging():
    catalog = _catalog(*_many(34))
    seen, page, pages = [], 0, 0
    while True:
        _, keyboard = render_ballot(catalog, NO_VOTES, 2, page)
        seen += [d for row in _data(keyboard) for d in row if d.startswith("ballot_game:")]
        pages += 1
        # The last button of the arrow row is "next", which wraps at the end.
        page = int(_data(keyboard)[-2][2].split(":")[2])
        if page == 0:
            break

    assert pages == 4  # 34 games and the random row, ten to a page
    assert seen == [f"ballot_game:{i}" for i in range(1, 35)]


def test_single_page_has_no_arrows():
    _, keyboard = render_ballot(_catalog(*_many(9)), NO_VOTES)

    assert not any("◀" in row for row in _labels(keyboard))


@pytest.mark.parametrize(("tab", "page"), [(5, 0), (5, 9), (99, 3), (2, 50), (2, -4), (None, 0)])
def test_a_view_that_no_longer_exists_still_draws(tab, page):
    _, keyboard = render_ballot(_catalog(*_many(25)), NO_VOTES, tab, page)

    assert any(d.startswith("ballot_game:") for row in _data(keyboard) for d in row)


def test_worst_case_stays_inside_telegrams_limits():
    """Edited keyboards are cut at 100 buttons and 8 to a row, without any error."""
    name = "<&> " + "Ünïcode " * 60
    specs = [(10**9 + i, name + str(i), None if i % 6 == 0 else float(i % 6)) for i in range(600)]
    games = [Game(id=i, name=n, complexity=c) for i, n, c in specs]
    catalog = build_catalog("T" * 300, games, {i for i, _, _ in specs})
    ids = [i for i, _, _ in specs]
    votes = BallotVotes(
        ids, range(6), 999, dict.fromkeys(ids, 30), dict.fromkeys(range(6), 30), paused=True
    )

    for tab in (MINE_TAB, 0, 1, 2, 3, 4, 5):
        text, keyboard = render_ballot(catalog, votes, tab, 1)
        assert sum(len(row) for row in keyboard.inline_keyboard) <= 100
        assert max(len(row) for row in keyboard.inline_keyboard) <= 8
        assert all(
            len(b.callback_data.encode()) <= 64 for row in keyboard.inline_keyboard for b in row
        )
        # Telegram counts the text with its markup removed.
        assert len(re.sub(r"<[^>]+>", "", text)) <= 4096


def test_names_are_escaped_and_link_to_bgg():
    catalog = _catalog((7, "Tom & <Jerry>", 2.0), (-5, "My Homebrew", 2.0))

    text, keyboard = render_ballot(catalog, BallotVotes({7}, ()))

    assert '<a href="https://boardgamegeek.com/boardgame/7">Tom &amp; &lt;Jerry&gt;</a>' in text
    assert "<Jerry>" not in text
    # Manual games have made-up negative ids, so those search by name.
    assert "boardgame/-5" not in text and "q=My%20Homebrew" in text
    # Button labels are plain text.
    assert "✅ Tom & <Jerry>" in [row[0] for row in _labels(keyboard)]


def test_long_names_keep_their_vote_count_visible():
    catalog = _catalog((1, "Robinson Crusoe: Adventures on the Cursed Island", 3.8))

    _, keyboard = render_ballot(catalog, BallotVotes((), (), game_counts={1: 3}))

    label = _labels(keyboard)[1][0]
    assert label.endswith("… (3)") and len(label) < 40


# ============================================================================
# Flow
# ============================================================================


async def _seed(complexities=(3.9, 3.7, 1.8), players=(ALICE, BOB), **session_kwargs):
    """A running poll: games 1..n at the given complexities, owned by every player."""
    async with db.AsyncSessionLocal() as session:
        session.add(Session(chat_id=CHAT_ID, is_active=True, **session_kwargs))
        session.add_all(User(telegram_id=p, telegram_name=f"User{p}") for p in players)
        await session.flush()
        games = [
            Game(id=i, name=f"Game{i}", min_players=1, max_players=6, playing_time=60, complexity=c)
            for i, c in enumerate(complexities, start=1)
        ]
        session.add_all(games)
        await session.flush()
        for p in players:
            session.add_all(Collection(user_id=p, game_id=g.id) for g in games)
            session.add(SessionPlayer(session_id=CHAT_ID, user_id=p))
        session.add(
            GameNightPoll(
                poll_id=POLL_ID,
                chat_id=CHAT_ID,
                message_id=POLL_MESSAGE,
                shuffle_seed=7,
                chat_title="Crew",
            )
        )
        await session.commit()


async def _add_row(user_id, message_id, catalog_hash=BUTTON_BALLOT, tab=None, page=0):
    async with db.AsyncSessionLocal() as session:
        session.add(
            PollBallot(
                poll_id=POLL_ID,
                user_id=user_id,
                message_id=message_id,
                catalog_hash=catalog_hash,
                tab=tab,
                page=page,
            )
        )
        await session.commit()


async def _votes():
    async with db.AsyncSessionLocal() as session:
        rows = (await session.execute(select(PollVote))).scalars().all()
        return [(v.user_id, v.vote_type, v.game_id or v.category_level) for v in rows]


async def _rows():
    async with db.AsyncSessionLocal() as session:
        rows = (await session.execute(select(PollBallot))).scalars().all()
        return {r.user_id: r for r in rows}


async def _leave(user_id):
    async with db.AsyncSessionLocal() as session:
        row = await session.scalar(select(SessionPlayer).where(SessionPlayer.user_id == user_id))
        await session.delete(row)
        await session.commit()


class Voter:
    """Opens and taps a button ballot the way Telegram would deliver it."""

    def __init__(self, context):
        self.context = context
        self.answer = AsyncMock()
        ids = iter(range(7000, 8000))
        context.bot.send_message = AsyncMock(
            side_effect=lambda **_: MagicMock(message_id=next(ids))
        )

    async def open(self, update, user_id=ALICE, poll_id=POLL_ID):
        update.effective_user.id = user_id
        update.effective_chat.type = ChatType.PRIVATE
        self.context.args = [f"b_{poll_id}"]
        await start(update, self.context)

    async def tap(self, data, user_id=ALICE, message_id=7000):
        """Tap a button and return the popup shown, if any."""
        update = MagicMock()
        query = update.callback_query
        query.data = data
        query.from_user.id = user_id
        query.from_user.first_name = "Voter"
        query.from_user.last_name = query.from_user.username = None
        query.message.message_id = message_id
        query.answer = self.answer = AsyncMock()
        await ballot_button_callback(update, self.context)
        query.answer.assert_awaited_once()
        return query.answer.await_args.args[0]

    def edits(self, chat_id):
        return [
            c.kwargs
            for c in self.context.bot.edit_message_text.call_args_list
            if c.kwargs["chat_id"] == chat_id
        ]


@pytest.fixture
def voter(mock_context):
    return Voter(mock_context)


@pytest.mark.asyncio
async def test_vote_link_sends_a_ballot(mock_update, mock_context, voter):
    await _seed()
    mock_update.message.delete = AsyncMock()

    await voter.open(mock_update)

    sent = mock_context.bot.send_message.call_args.kwargs
    assert sent["chat_id"] == ALICE and "Crew" in sent["text"]
    # Widgets are refused by Telegram, so nothing may go near them.
    mock_context.bot.do_api_request.assert_not_called()
    row = (await _rows())[ALICE]
    assert (row.message_id, row.catalog_hash) == (7000, BUTTON_BALLOT)
    mock_update.message.delete.assert_awaited_once()
    mock_update.message.reply_text.assert_not_called()


@pytest.mark.asyncio
async def test_tapping_vote_again_keeps_the_ballot_already_there(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update)
    # Nothing new to show, which Telegram reports as an error.
    mock_context.bot.edit_message_text.side_effect = BadRequest("Message is not modified: ...")

    await voter.open(mock_update)

    mock_context.bot.send_message.assert_called_once()
    mock_context.bot.delete_message.assert_not_called()


@pytest.mark.asyncio
async def test_tapping_vote_again_resends_a_deleted_ballot(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update)
    mock_context.bot.edit_message_text.side_effect = BadRequest("Message to edit not found")

    await voter.open(mock_update)

    assert (await _rows())[ALICE].message_id == 7001


@pytest.mark.asyncio
async def test_failure_to_send_does_not_blame_the_voters_app(mock_update, mock_context, voter):
    await _seed()
    mock_context.bot.send_message.side_effect = BadRequest("nope")

    await voter.open(mock_update)

    reply = mock_update.message.reply_text.call_args.args[0]
    assert "couldn't open your ballot" in reply and "Update Telegram" not in reply
    assert await _rows() == {}


@pytest.mark.asyncio
async def test_losing_a_race_to_open_removes_the_extra_ballot(mock_update, mock_context, voter):
    await _seed()

    async def send(**_):
        await _add_row(ALICE, 6000)  # the other tap gets there first
        return MagicMock(message_id=6001)

    mock_context.bot.send_message.side_effect = send

    await voter.open(mock_update)

    assert (await _rows())[ALICE].message_id == 6000
    mock_context.bot.delete_message.assert_called_once_with(chat_id=ALICE, message_id=6001)


@pytest.mark.asyncio
async def test_tap_votes_and_second_tap_takes_it_back(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update)

    assert await voter.tap("ballot_game:2") is None
    assert await _votes() == [(ALICE, VoteType.GAME, 2)]
    ballot = voter.edits(ALICE)[-1]
    assert ballot["message_id"] == 7000 and "✅ Game2" in ballot["text"]
    # No job queue in tests, so the group tally is updated straight away.
    assert "**1** - Game2" in voter.edits(CHAT_ID)[-1]["text"]

    await voter.tap("ballot_game:2")
    assert await _votes() == []
    assert "✅ Game2" not in voter.edits(ALICE)[-1]["text"]


@pytest.mark.asyncio
async def test_random_row_votes_for_the_level(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update)

    await voter.tap("ballot_level:3")

    assert await _votes() == [(ALICE, VoteType.CATEGORY, 3)]


@pytest.mark.asyncio
async def test_vote_limit_is_explained_in_a_popup(mock_update, mock_context, voter):
    await _seed(vote_limit=1)
    await voter.open(mock_update)
    await voter.tap("ballot_game:1")

    popup = await voter.tap("ballot_game:2")

    assert "Vote limit reached" in popup
    assert voter.answer.await_args.kwargs["show_alert"] is True
    assert await _votes() == [(ALICE, VoteType.GAME, 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("data", ["ballot_game:99", "ballot_level:5", "ballot_level:99"])
async def test_tap_on_something_no_longer_listed(mock_update, mock_context, voter, data):
    await _seed()
    await voter.open(mock_update)

    assert "no longer on this poll" in await voter.tap(data)

    assert await _votes() == []
    # The ballot is redrawn, so the stale button goes away.
    assert voter.edits(ALICE)


@pytest.mark.asyncio
@pytest.mark.parametrize("data", ["ballot_game:x", "ballot_view:1", "ballot_nope:1", "ballot_"])
async def test_garbled_button_does_nothing(mock_update, mock_context, voter, data):
    await _seed()
    await voter.open(mock_update)

    assert "no longer works" in await voter.tap(data)
    assert await _votes() == []


@pytest.mark.asyncio
async def test_a_changed_game_list_cannot_misdirect_a_vote(mock_update, mock_context, voter):
    """Buttons name games by id, so an outdated ballot still votes for what it shows."""
    await _seed()
    await voter.open(mock_update)
    async with db.AsyncSessionLocal() as session:
        session.add(
            Game(id=9, name="Aaa", min_players=1, max_players=6, playing_time=60, complexity=3.5)
        )
        session.add(Collection(user_id=BOB, game_id=9))
        await session.commit()

    await voter.tap("ballot_game:1")

    assert await _votes() == [(ALICE, VoteType.GAME, 1)]
    assert "Aaa" in voter.edits(ALICE)[-1]["text"]


@pytest.mark.asyncio
async def test_player_who_left_cannot_vote_and_is_told(mock_update, mock_context, voter):
    await _seed(players=(ALICE, BOB, 333))
    await voter.open(mock_update)
    await _leave(ALICE)

    assert "Join in the group" in await voter.tap("ballot_game:1")

    assert await _votes() == []
    assert "not in this game night" in voter.edits(ALICE)[-1]["text"]


@pytest.mark.asyncio
async def test_someone_elses_ballot_cannot_be_used(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update)

    assert await voter.tap("ballot_game:1", user_id=BOB) == "This poll is closed."
    assert await _votes() == []


@pytest.mark.asyncio
async def test_hidden_results_stay_hidden_on_other_ballots(mock_update, mock_context, voter):
    await _seed(hide_results=True)
    await voter.open(mock_update, ALICE)
    await _add_row(BOB, 6000)

    await voter.tap("ballot_game:1", ALICE)

    labels = [row[0] for row in _labels(voter.edits(BOB)[-1]["reply_markup"])]
    assert "Game1" in labels


@pytest.mark.asyncio
async def test_vote_still_redraws_after_cast_vote_rolls_back(
    mock_update, mock_context, voter, monkeypatch
):
    """A double tap can lose its insert; the rollback expires every ORM object in hand."""
    await _seed()
    await voter.open(mock_update)
    real = PollService.cast_vote

    async def collide(session, **kwargs):
        result = await real(session=session, **kwargs)
        await session.rollback()
        session.expire_all()
        return result

    monkeypatch.setattr(PollService, "cast_vote", collide)

    assert await voter.tap("ballot_game:1") is None

    assert "✅ Game1" in voter.edits(ALICE)[-1]["text"]


@pytest.mark.asyncio
async def test_failed_redraw_does_not_lose_the_vote(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update)
    mock_context.job_queue = MagicMock()
    mock_context.job_queue.get_jobs_by_name.return_value = ()
    mock_context.bot.edit_message_text.side_effect = BadRequest("boom")

    await voter.tap("ballot_game:1")

    assert await _votes() == [(ALICE, VoteType.GAME, 1)]
    mock_context.job_queue.run_once.assert_called_once()


# --- Tabs and pages ----------------------------------------------------------


@pytest.mark.asyncio
async def test_changing_tab_is_remembered_and_is_not_a_vote(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update)

    assert await voter.tap("ballot_view:1:0") is None

    row = (await _rows())[ALICE]
    assert (row.tab, row.page) == (1, 0)
    assert "Complexity 1 of 5" in voter.edits(ALICE)[-1]["text"]
    assert await _votes() == [] and voter.edits(CHAT_ID) == []


@pytest.mark.asyncio
async def test_other_peoples_votes_leave_a_voter_where_they_were(mock_update, mock_context, voter):
    """This is what ruled out paging on the shared group message."""
    await _seed(complexities=[2.5] * 25)
    await voter.open(mock_update, ALICE)
    await voter.tap("ballot_view:2:2")
    await _add_row(BOB, 6000)

    await voter.tap("ballot_game:25", user_id=BOB, message_id=6000)

    alice = voter.edits(ALICE)[-1]
    labels = [b.text for row in alice["reply_markup"].inline_keyboard for b in row]
    assert "3 / 3" in labels
    # Bob stays on his own first page.
    bob = voter.edits(BOB)[-1]
    assert "1 / 3" in [b.text for row in bob["reply_markup"].inline_keyboard for b in row]


@pytest.mark.asyncio
async def test_tally_update_in_flight_cannot_undo_a_page_change(mock_context, voter, refresh_poll):
    """A render loads every ballot up front; a voter may page before it gets to theirs."""
    await _seed(complexities=[2.5] * 25)
    await _add_row(BOB, 6000)
    await _add_row(ALICE, 7000)

    async def page_while_bobs_ballot_is_updated(**kwargs):
        if kwargs["chat_id"] == BOB:
            await voter.tap("ballot_view:2:1", ALICE)

    mock_context.bot.edit_message_text.side_effect = page_while_bobs_ballot_is_updated

    await refresh_poll(POLL_ID)

    drawn = [
        [b.text for row in e["reply_markup"].inline_keyboard for b in row]
        for e in voter.edits(ALICE)
    ]
    assert len(drawn) == 2  # her own tap, then the render
    assert all("2 / 3" in labels for labels in drawn)


# --- Keeping ballots in step with the poll -----------------------------------


@pytest.mark.asyncio
async def test_one_unreachable_voter_does_not_block_the_rest(
    mock_update, mock_context, voter, refresh_poll
):
    await _seed()
    await _add_row(ALICE, 6000)
    await _add_row(BOB, 6001)

    async def flaky(**kwargs):
        if kwargs["chat_id"] == ALICE:
            raise BadRequest("Forbidden: bot was blocked by the user")

    mock_context.bot.edit_message_text.side_effect = flaky

    await refresh_poll(POLL_ID)

    assert len(voter.edits(BOB)) == 1


@pytest.mark.asyncio
async def test_a_widget_in_a_running_poll_becomes_a_button_ballot(
    mock_context, voter, refresh_poll
):
    """Polls opened before Telegram withdrew widgets still have widgets on record."""
    await _seed()
    await _add_row(ALICE, 6000, catalog_hash="0123456789abcdef")

    await refresh_poll(POLL_ID)

    sent = mock_context.bot.send_message.call_args.kwargs
    assert sent["chat_id"] == ALICE and sent["disable_notification"] is True
    mock_context.bot.delete_message.assert_called_once_with(chat_id=ALICE, message_id=6000)
    row = (await _rows())[ALICE]
    assert (row.message_id, row.catalog_hash) == (7000, BUTTON_BALLOT)


@pytest.mark.asyncio
async def test_switching_widgets_back_on_replaces_button_ballots(
    mock_context, voter, ballot, refresh_poll
):
    await _seed()
    await _add_row(ALICE, 6000)

    await refresh_poll(POLL_ID)

    (sent,) = ballot.api_calls("sendWidget")
    assert sent["chat_id"] == ALICE
    mock_context.bot.delete_message.assert_called_once_with(chat_id=ALICE, message_id=6000)
    assert (await _rows())[ALICE].catalog_hash != BUTTON_BALLOT


# --- Closing -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_closing_the_poll_retires_both_kinds_of_ballot(mock_update, mock_context, voter):
    await _seed()
    await voter.open(mock_update, ALICE)
    await voter.tap("ballot_game:2")
    await _add_row(BOB, 6000, catalog_hash="0123456789abcdef")
    mock_update.callback_query.data = f"poll_close:{POLL_ID}"
    mock_update.callback_query.message.chat.id = CHAT_ID

    await custom_poll_action_callback(mock_update, mock_context)

    closed = voter.edits(ALICE)[-1]
    assert closed["text"] == "🛑 Poll closed. Winner: Game2"
    assert "reply_markup" not in closed  # the buttons go
    widget = mock_context.bot.do_api_request.call_args
    assert widget.args[0] == "editMessageWidgetData"
    assert widget.kwargs["api_kwargs"]["chat_id"] == BOB
    assert await _rows() == {}


@pytest.mark.asyncio
async def test_tap_on_a_ballot_of_a_finished_poll_says_so(mock_context, voter):
    await _seed()

    assert await voter.tap("ballot_game:1", message_id=4242) == "This poll is closed."

    closed = voter.edits(ALICE)[-1]
    assert closed["message_id"] == 4242 and "reply_markup" not in closed
