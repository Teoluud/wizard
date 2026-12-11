"""A model of how the other players behave, to guess their hands and their plays.

Opponents are assumed to be roughly like us: they call what their hand is worth,
and then they play to hit that call (win the tricks they need, dump the strong
cards in the tricks they don't want).
"""

from collections.abc import Sequence
from math import exp

from src.ai.knowledge import (
    beats,
    card_power,
    card_strengths,
    led_color,
    legal_plays,
    winning_card,
)
from src.backend.cards import Card, Color

# The standard deviation of somebody's call from the actual hand worth.
CALL_SIGMA = 0.75
# The dealer can't usually call every number, their distribution is wider
DEALER_WIDENING = 1.8
# A call never rules a hand out completely: people misjudge their cards.
CALL_FLOOR = 0.002


def hand_strength(hand: Sequence[Card], trump: Color | None, players: int) -> float:
    """How many tricks `hand` is worth, as the opponents would judge it."""
    strengths = card_strengths(trump, players)
    return sum(strengths[card] for card in hand)


def call_likelihood(call: int, strength: float, sigma: float = CALL_SIGMA) -> float:
    """How likely somebody with a hand worth `strength` tricks is to call `call`."""
    z = (call - strength) / sigma
    return exp(-0.5 * z**2) + CALL_FLOOR


def predict_play(
    hand: Sequence[Card],
    plays: Sequence[tuple[str, Card]],
    trump: Color | None,
    wants_trick: bool,
) -> Card:
    """The card somebody with this hand is likely to play into the trick `plays`.

    Somebody who still needs tricks takes this one with their weakest winning
    card, or saves their strong cards if they can't win. Somebody who doesn't
    need one dumps their strongest card that doesn't win.
    """
    legal = legal_plays(hand, led_color(plays))
    holder = winning_card(plays, trump)

    def power(card: Card) -> int:
        return card_power(card, trump)

    if holder is None:  # they open the trick
        return max(legal, key=power) if wants_trick else min(legal, key=power)
    if wants_trick:
        winners = [card for card in legal if beats(card, holder, trump)]
        return min(winners or legal, key=power)
    losers = [card for card in legal if not beats(card, holder, trump)]
    return max(losers, key=power) if losers else min(legal, key=power)
