"""The poll ballot as an ordinary message with buttons.

Stands in for the HTML widget (src/bot/widgets.py), which Telegram stopped
letting ordinary bots send on 2026-11-13. Like the widget it lives in each
voter's private chat, so its tab and page are theirs alone.

Everything here is plain data in, text and keyboard out: no database and no
Telegram calls. A button names its game by id rather than by position, so a
ballot drawn from an older game list can never record a vote for the wrong game.
"""

import html
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from src.core.logic import ballot_order
from src.core.models import Game

# Stored in PollBallot.catalog_hash for a ballot of this kind. A widget's hash
# is 16 hex digits, so the two can never be mistaken for one another, and each
# kind sees the other's ballots as out of date and replaces them.
BUTTON_BALLOT = "buttons"

# Tab holding the voter's own picks. The other tabs are complexity levels, 0-5.
MINE_TAB = -1

_ROWS_PER_PAGE = 10
# A full-width button shows about this much on a phone. Past it the app cuts
# the end off, which is where the vote count is.
_LABEL_NAME_LIMIT = 32
# Names can be typed in by hand, and the message has a length limit of its own.
_TEXT_NAME_LIMIT = 80
_PICKS_LISTED = 10

# BGG's complexity ("weight") scale. Level 0 holds the games it has no rating for.
_WEIGHTS = ("", "light", "medium-light", "medium", "medium-heavy", "heavy")


@dataclass(frozen=True)
class BallotGame:
    id: int
    name: str
    starred: bool


@dataclass(frozen=True)
class BallotCatalog:
    """What can be voted for: a title, and games by complexity level, heaviest first.

    Copied out of the ORM objects, so it stays readable after a rollback has
    expired them.
    """

    title: str
    games: Mapping[int, Sequence[BallotGame]]

    @property
    def game_ids(self) -> set[int]:
        return {g.id for group in self.games.values() for g in group}

    @property
    def levels(self) -> set[int]:
        return set(self.games)


@dataclass(frozen=True)
class BallotVotes:
    """One voter's view of the votes. Tallies are None while results are hidden."""

    my_games: Collection[int]
    my_levels: Collection[int]
    limit: int | None = None
    game_counts: Mapping[int, int] | None = None
    level_counts: Mapping[int, int] | None = None
    # Set while the voter is out of the lobby: votes are kept but not counted.
    paused: bool = False


def build_catalog(
    title: str,
    games: Sequence[Game],
    priority_ids: Collection[int],
    shuffle_seed: int | None = None,
) -> BallotCatalog:
    ordered = ballot_order(games, priority_ids, shuffle_seed)
    return BallotCatalog(
        title=title,
        games={
            level: tuple(BallotGame(g.id, g.name, g.id in priority_ids) for g in group)
            for level, group in ordered.items()
        },
    )


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _level_name(level: int) -> str:
    return f"🎲 Random {f'complexity {level}' if level else 'unrated'} game"


def _bgg_link(game: BallotGame) -> str:
    # Manually entered games have made-up negative ids, so those search by name.
    path = (
        f"boardgame/{game.id}"
        if game.id > 0
        else "geeksearch.php?action=search&objecttype=boardgame&q="
        + quote(_short(game.name, _TEXT_NAME_LIMIT))
    )
    url = html.escape(f"https://boardgamegeek.com/{path}")
    return f'<a href="{url}">{html.escape(_short(game.name, _TEXT_NAME_LIMIT))}</a>'


# A row of the ballot: a game, or a level standing for "any game of this level".
_Row = BallotGame | int


def _rows(catalog: BallotCatalog, votes: BallotVotes, tab: int) -> list[_Row]:
    if tab != MINE_TAB:
        return [tab, *catalog.games[tab]]
    picked: list[_Row] = [lv for lv in catalog.games if lv in votes.my_levels]
    picked.extend(g for group in catalog.games.values() for g in group if g.id in votes.my_games)
    return picked


def _page_count(row_count: int) -> int:
    return max(1, math.ceil(row_count / _ROWS_PER_PAGE))


def _vote_button(row: _Row, votes: BallotVotes) -> InlineKeyboardButton:
    if isinstance(row, BallotGame):
        name = ("⭐ " if row.starred else "") + _short(row.name, _LABEL_NAME_LIMIT)
        picked = row.id in votes.my_games
        count = (votes.game_counts or {}).get(row.id, 0)
        data = f"ballot_game:{row.id}"
    else:
        name = _level_name(row)
        picked = row in votes.my_levels
        count = (votes.level_counts or {}).get(row, 0)
        data = f"ballot_level:{row}"
    label = ("✅ " if picked else "") + name + (f" ({count})" if count else "")
    return InlineKeyboardButton(label, callback_data=data)


def _view_button(label: str, tab: int, page: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=f"ballot_view:{tab}:{page}")


def render_ballot(
    catalog: BallotCatalog, votes: BallotVotes, tab: int | None = None, page: int = 0
) -> tuple[str, InlineKeyboardMarkup]:
    """Draw one page of a ballot as (HTML text, keyboard).

    tab=None, or a level that has since emptied, opens the heaviest level; a
    page past the end shows the last one. Both happen when the game list
    changes under a voter.
    """
    tabs = [MINE_TAB, *catalog.games]
    if tab not in tabs:
        tab, page = tabs[min(1, len(tabs) - 1)], 0
    rows = _rows(catalog, votes, tab)
    pages = _page_count(len(rows))
    page = max(0, min(page, pages - 1))
    shown = rows[page * _ROWS_PER_PAGE :][:_ROWS_PER_PAGE]

    # Text
    picks = _rows(catalog, votes, MINE_TAB)
    used = f"{len(picks)}/{votes.limit}" if votes.limit else f"{len(picks)}"
    unit = "vote" if used == "1" else "votes"
    lines = [f"🗳 <b>{html.escape(_short(catalog.title, _TEXT_NAME_LIMIT))}</b> · {used} {unit}"]
    if votes.paused:
        lines.append("⚠️ You're not in this game night. Join in the group to vote.")
    for pick in picks[:_PICKS_LISTED]:
        name = pick.name if isinstance(pick, BallotGame) else _level_name(pick)
        lines.append(f"✅ {html.escape(_short(name, _TEXT_NAME_LIMIT))}")
    if len(picks) > _PICKS_LISTED:
        lines.append(f"…and {len(picks) - _PICKS_LISTED} more")
    lines.append("")
    if tab == MINE_TAB:
        lines.append("<b>Your votes</b>")
        if not picks:
            lines.append("Nothing yet.")
    else:
        what = f"<b>Complexity {tab} of 5</b> ({_WEIGHTS[tab]})" if tab else "<b>Unrated on BGG</b>"
        count = len(catalog.games[tab])
        lines.append(f"{what} · {count} {'game' if count == 1 else 'games'}")
    # Buttons cannot hold both a vote and a link, and cut long names short.
    links = [_bgg_link(row) for row in shown if isinstance(row, BallotGame)]
    if links:
        lines.append("On BGG: " + " · ".join(links))

    # Keyboard. Navigation goes last: the bottom of the newest message stays put
    # on screen as pages change length, so the arrows stay under the thumb.
    keyboard = [[_vote_button(row, votes)] for row in shown]
    if pages > 1:
        keyboard.append(
            [
                _view_button("◀", tab, (page - 1) % pages),
                _view_button(f"{page + 1} / {pages}", tab, page),
                _view_button("▶", tab, (page + 1) % pages),
            ]
        )
    labels = {MINE_TAB: "✅", 0: "N/A"}
    keyboard.append(
        [
            _view_button(f"· {labels.get(t, t)} ·" if t == tab else str(labels.get(t, t)), t, 0)
            for t in tabs
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(keyboard)
