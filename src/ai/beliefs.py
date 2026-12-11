"""What a player can tell about the hands the opponents are still holding.

Only public information is used: the cards played, who didn't follow suit, the
cards the player passed to somebody else, and what everybody called.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from random import Random

from src.ai.knowledge import led_color
from src.ai.opponents import (
    CALL_SIGMA,
    DEALER_WIDENING,
    call_likelihood,
    hand_strength,
)
from src.backend.cards import Card, Color
from src.backend.events import (
    CardPlayed,
    GameEvent,
    GameStarted,
    RoundStarted,
    TrickWon,
)
from src.backend.rules import Visibility, rules_for
from src.backend.view import PlayerView

# How many hands are tried for an opponent before one is picked.
CANDIDATES = 12


class OpponentBeliefs:
    """Follows the round through its events and guesses the opponents' hands."""

    def __init__(
        self, candidates: int = CANDIDATES, call_sigma: float = CALL_SIGMA
    ) -> None:
        self._candidates = candidates
        self._call_sigma = call_sigma
        self._voids: dict[str, set[Color]] = {}
        self._played_by: dict[str, list[Card]] = {}
        self._given: dict[str, list[Card]] = {}
        self._trick: list[tuple[str, Card]] = []

    # --- what happened ------------------------------------------------------

    def on_event(self, event: GameEvent) -> None:
        match event:
            case GameStarted() | RoundStarted():
                self._voids.clear()
                self._played_by.clear()
                self._given.clear()
                self._trick.clear()
            case CardPlayed(player=player, card=card):
                led = led_color(self._trick)
                if card.color is not None and led is not None and card.color != led:
                    # They had to follow suit if they could: they have none left.
                    self._voids.setdefault(player, set()).add(led)
                self._played_by.setdefault(player, []).append(card)
                self._trick.append((player, card))
                held = self._given.get(player, [])
                if card in held:
                    held.remove(card)
            case TrickWon():
                self._trick.clear()
            case _:
                pass

    def note_pass(self, recipient: str, cards: Sequence[Card]) -> None:
        """We passed `cards` to `recipient`: until they play them, they hold them."""
        self._given[recipient] = list(cards)

    def voids(self, name: str) -> frozenset[Color]:
        """The suits `name` is known to have run out of."""
        return frozenset(self._voids.get(name, ()))

    def played_by(self, name: str) -> list[Card]:
        """The cards `name` has played in this round."""
        return list(self._played_by.get(name, ()))

    # --- what it means ------------------------------------------------------

    def sample(
        self,
        view: PlayerView,
        unseen: Sequence[Card],
        names: Sequence[str],
        rng: Random,
        count: int,
    ) -> list[dict[str, list[Card]]]:
        """`count` plausible hands for the opponents `names`, as {name: cards}.

        The cards are drawn from the `unseen` ones, keeping what is known:
        the size of every hand, the suits somebody has run out of, the cards we
        passed them, and (when the calls were made looking at the cards) what
        they called. Hands that fit somebody's call are more likely to be drawn.
        """
        visible = dict(view.hands)
        counts = {status.name: status.card_count for status in view.players}
        calls = {status.name: status.call for status in view.players}
        rules = rules_for(view.round_number)
        # Calls only say something about the hands if they were made looking at
        # them (not blind in round 6) and the hands were not swapped afterwards.
        weigh_calls = rules.call_visibility is Visibility.OWN and rules.passing is None
        players = len(view.players)

        pool = Counter(unseen)
        for cards in self._given.values():
            pool.subtract(cards)
        pool = +pool  # drop the cards that ran out
        base = list(pool.elements())

        samples: list[dict[str, list[Card]]] = []
        for _ in range(count):
            avail = list(base)
            rng.shuffle(avail)
            hands: dict[str, list[Card]] = {}
            order = [name for name in names if name not in visible]
            rng.shuffle(order)
            for name in order:
                call = calls.get(name) if weigh_calls else None
                sigma = self._call_sigma
                if name == view.dealer_name:
                    sigma *= DEALER_WIDENING
                fixed = list(self._given.get(name, ()))
                hands[name] = fixed + self._draw(
                    avail,
                    counts[name] - len(fixed),
                    self._voids.get(name, set()),
                    call,
                    sigma,
                    lambda cards, name=name: hand_strength(
                        [*cards, *fixed, *self._played_by.get(name, ())],
                        view.trump.color,
                        players,
                    ),
                    rng,
                )
            for name in names:
                if name in visible:
                    hands[name] = list(visible[name])
            samples.append(hands)
        return samples

    def _draw(
        self,
        avail: list[Card],
        size: int,
        voids: set[Color],
        call: int | None,
        sigma: float,
        strength: Callable[[Sequence[Card]], float],
        rng: Random,
    ) -> list[Card]:
        """Takes `size` cards out of `avail` for somebody, likely to fit their call."""
        if size <= 0:
            return []
        eligible = [
            i
            for i, card in enumerate(avail)
            if card.color is None or card.color not in voids
        ]
        if len(eligible) < size:  # the voids can't be respected: forget them
            eligible = list(range(len(avail)))
        size = min(size, len(eligible))
        if call is None:
            chosen = rng.sample(eligible, size)
        else:
            candidates = [rng.sample(eligible, size) for _ in range(self._candidates)]
            weights = [
                call_likelihood(call, strength([avail[i] for i in c]), sigma)
                for c in candidates
            ]
            chosen = rng.choices(candidates, weights=weights)[0]
        cards = [avail[i] for i in chosen]
        for i in sorted(chosen, reverse=True):
            avail.pop(i)
        return cards
