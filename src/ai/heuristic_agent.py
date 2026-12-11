from collections import Counter
from collections.abc import Callable
from itertools import combinations

from src.ai.knowledge import (
    beats,
    blind_win_chance,
    card_power,
    expected_score,
    expected_tricks,
    hold_chance,
    trick_chances,
    tricks_distribution,
    unseen_cards,
    winning_card,
)
from src.ai.streak import ZeroStreakWatch
from src.backend.cards import Card, Color
from src.backend.events import CardPlayed, GameEvent, RoundStarted
from src.backend.rules import ZERO_STREAK_BONUS, PassRule, ZeroStreakBonus
from src.backend.view import PlayerView

# When it wants a trick, the bot plays the weakest card that is at least this
# likely to still be winning once everybody has played.
WIN_THRESHOLD = 0.55
# Below this, a trick it needs is considered lost and it saves its good cards.
GIVE_UP_THRESHOLD = 0.25
# A card that wins with less than this chance is treated as a sure loser.
SURE_LOSER = 0.03


class HeuristicAgent:
    """A rule-based bot that plays the odds.

    It only uses what any player may know: its view and the cards played so far
    (it follows the game events, so the Game registers it as an observer on its
    own). It calls the number of tricks its hand is worth, then plays to hit
    that number: win the tricks it needs with the weakest card that holds, and
    get rid of its strong cards in the tricks it doesn't want.
    """

    def __init__(self, zero_streak: ZeroStreakBonus | None = ZERO_STREAK_BONUS) -> None:
        self._played: list[Card] = []
        self._streak = ZeroStreakWatch(zero_streak)

    async def on_event(self, event: GameEvent) -> None:
        self._streak.on_event(event)
        match event:
            case RoundStarted():
                self._played.clear()
            case CardPlayed(card=card):
                self._played.append(card)
            case _:
                pass

    async def ask_trump_color(self, view: PlayerView) -> Color:
        hand = view.own_hand
        if hand is not None:
            # The suit we are strongest in
            return max(
                Color,
                key=lambda c: sum(card.number for card in hand if card.color == c),
            )
        # Round 1: we can't see our card, so make the suit the others are weakest in.
        others = [card for _, cards in view.hands for card in cards]
        return min(
            Color, key=lambda c: sum(card.number for card in others if card.color == c)
        )

    async def ask_call(self, view: PlayerView, forbidden_call: int | None) -> int:
        chances = self._trick_chances(view)
        expected = sum(chances)
        allowed = [c for c in range(view.round_number + 1) if c != forbidden_call]
        usual = min(
            allowed, key=lambda call: (abs(call - expected), call)
        )  # closest to the expected tricks; the lower call wins a tie
        if usual == 0 or 0 not in allowed:
            return usual

        # Still on a perfect streak? Then a 0 may be worth more than the usual call.
        bonus = self._streak.zero_bonus(view.player_name, view.round_number)
        if bonus <= 0.0:
            return usual
        odds = tricks_distribution(chances)
        zero_value = expected_score(0, odds) + bonus * odds[0]
        return 0 if zero_value > expected_score(usual, odds) else usual

    async def ask_card_to_pass(
        self, view: PlayerView, rule: PassRule, recipient: str
    ) -> list[Card]:
        hand = view.own_hand
        if hand is None:
            raise ValueError("Can't choose cards to pass without seeing them.")
        trump = view.trump.color
        unseen = self.unseen_for(view)
        opponents = len(view.players) - 1
        call = view.status.call or 0
        # Every card we receive is worth about one fair share of a trick.
        incoming = rule.count / len(view.players)

        def key(kept: tuple[Card, ...]) -> tuple[float, int]:
            projected = expected_tricks(kept, unseen, trump, opponents) + incoming
            # On a tie, keep the stronger cards.
            strength = sum(card_power(c, trump) for c in kept)
            return (round(abs(projected - call), 6), -strength)

        kept = min(combinations(hand, len(hand) - rule.count), key=key)
        to_give = list(hand)
        for card in kept:
            to_give.remove(card)
        return to_give

    async def ask_card(self, view: PlayerView, legal_cards: list[Card]) -> Card:
        if len(legal_cards) == 1:
            return legal_cards[0]
        trump = view.trump.color
        hold = self._hold_chance(view)
        unseen = self.unseen_for(view)

        def power(card: Card) -> int:
            return card_power(card, trump)

        def lead_hold(card: Card) -> float:
            """The chance that `card` would win if it opened a trick."""
            return hold_chance(card, unseen, trump, len(view.players) - 1)

        status = view.status
        needed = (status.call or 0) - status.tricks_won
        if needed > 0:
            hand = view.own_hand or legal_cards
            return self._play_to_win(legal_cards, hold, power, lead_hold, hand, needed)
        return self._play_to_lose(legal_cards, hold, power)

    def _hold_chance(self, view: PlayerView) -> Callable[[Card], float]:
        """For any card, the chance that playing it now takes the trick."""
        trump = view.trump.color
        unseen = self.unseen_for(view)
        opponents_left = len(view.players) - 1 - len(view.table)
        leader = winning_card(view.table, trump)

        def hold(card: Card) -> float:
            if leader is not None and not beats(card, leader, trump):
                return 0.0
            return hold_chance(card, unseen, trump, opponents_left)

        return hold

    @staticmethod
    def _play_to_win(
        legal_cards: list[Card],
        hold: Callable[[Card], float],
        power: Callable[[Card], int],
        lead_hold: Callable[[Card], float],
        hand: list[Card],
        needed: int,
    ) -> Card:
        must = needed >= len(hand)
        decent = [card for card in legal_cards if hold(card) >= WIN_THRESHOLD]
        if decent and needed == 1 and len(hand) > 1:
            # This is the last trick we want: win with the worst losing card
            return max(decent, key=lambda card: (lead_hold(card), hold(card)))
        if decent:
            return min(decent, key=power)
        best = max(legal_cards, key=hold)
        if not (hold(best) <= 0.0 or (not must and hold(best) < GIVE_UP_THRESHOLD)):
            return best

        # We are giving up on this trick!
        # Protect our `needed` strongest cards in hand for future tricks;
        # among the rest, dump the strongest card that is guaranteed to lose.
        keepers = sorted(hand, key=power)[-needed:]
        safe_dumps = [
            c for c in legal_cards if c not in keepers and hold(c) <= SURE_LOSER
        ]
        if safe_dumps:
            return max(safe_dumps, key=power)
        return min(legal_cards, key=power)

    @staticmethod
    def _play_to_lose(
        legal_cards: list[Card],
        hold: Callable[[Card], float],
        power: Callable[[Card], int],
    ) -> Card:
        sure_losers = [card for card in legal_cards if hold(card) <= SURE_LOSER]
        if sure_losers:
            return max(sure_losers, key=power)  # dump the strongest card that loses.
        return min(legal_cards, key=lambda card: (hold(card), power(card)))

    def _trick_chances(self, view: PlayerView) -> list[float]:
        """The chance of winning each of the tricks of the round, one per card."""
        unseen = self.unseen_for(view)
        opponents = len(view.players) - 1
        hand = view.own_hand
        if hand is not None:
            return trick_chances(hand, unseen, view.trump.color, opponents)
        blind = blind_win_chance(view, unseen)
        if blind is not None:
            return [blind]  # round 1: we see the others' cards, not ours
        # fully blind: every trick is worth the fair share
        return [1 / len(view.players)] * view.round_number

    def unseen_for(self, view: PlayerView) -> list[Card]:
        """The cards that could still be in the opponents' hands."""
        # The table is part of the played cards, so take the larger count of each.
        known = Counter(self._played) | Counter(card for _, card in view.table)
        for _, cards in view.hands:
            known.update(cards)
        if view.trump.card is not None:
            known[view.trump.card] += 1
        return unseen_cards(known.elements())


class TestHeuristicAgent(HeuristicAgent):
    pass
