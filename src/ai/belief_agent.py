from collections.abc import Callable
from random import Random

from src.ai.beliefs import CANDIDATES, OpponentBeliefs
from src.ai.heuristic_agent import HeuristicAgent
from src.ai.knowledge import beats, reshape_chances, trick_winner, winning_card
from src.ai.opponents import CALL_SIGMA, predict_play
from src.backend.cards import Card
from src.backend.events import GameEvent
from src.backend.rules import ZERO_STREAK_BONUS, PassRule, ZeroStreakBonus
from src.backend.view import PlayerView

# How much the opponents' calls say about how many tricks they will really win.
CALL_TRUST = 0.15
# How many opponent hands are imagined before choosing a card.
SAMPLES = 40


class BeliefAgent(HeuristicAgent):
    """A bot that pays attention to the other players.

    It plays like the `HeuristicAgent`, with two differences:

    * Its call depends on what the players before it called. Calls that add up
      to less than the tricks of the round mean that somebody will be forced to
      win the rest (maybe it); calls that add up to more mean a fight for them.
    * Before it plays a card, it imagines what the opponents who play after it
      hold, using what they called, the suits they ran out of and the cards it
      passed them, and plays their cards out the way somebody who needs (or
      doesn't need) tricks would. That tells it how likely every card is to win.
    """

    def __init__(
        self,
        zero_streak: ZeroStreakBonus | None = ZERO_STREAK_BONUS,
        seed: int | None = None,
        call_trust: float = CALL_TRUST,
        samples: int = SAMPLES,
        candidates: int = CANDIDATES,
        call_sigma: float = CALL_SIGMA,
    ) -> None:
        super().__init__(zero_streak)
        self._beliefs = OpponentBeliefs(candidates, call_sigma)
        self._rng = Random(seed)
        self._call_trust = call_trust
        self._samples = samples

    async def on_event(self, event: GameEvent) -> None:
        self._beliefs.on_event(event)
        await super().on_event(event)

    async def ask_card_to_pass(
        self, view: PlayerView, rule: PassRule, recipient: str
    ) -> list[Card]:
        cards = await super().ask_card_to_pass(view, rule, recipient)
        self._beliefs.note_pass(recipient, cards)
        return cards

    # --- calling --------------------------------------------------------------

    def _trick_chances(self, view: PlayerView) -> list[float]:
        chances = super()._trick_chances(view)
        if view.own_hand is None or not chances:
            return chances  # blind rounds: the calls tell it nothing about its cards
        shift = self._call_shift(view)
        if shift == 0.0:
            return chances
        return reshape_chances(chances, sum(chances) + shift)

    def _call_shift(self, view: PlayerView) -> float:
        """How many tricks more (or fewer) than usual our hand should win.

        Those who have already called are expected to win about what they
        called (pulled towards their fair share, since calls are often wrong);
        whatever is left goes to us and the players who haven't called yet.
        """
        players = len(view.players)
        share = view.round_number / players
        called = [
            status
            for status in view.players
            if status.name != view.player_name and status.call is not None
        ]
        if not called:
            return 0.0
        trust = self._call_trust
        taken = sum(share + trust * ((s.call or 0) - share) for s in called)
        left = max(view.round_number - taken, 0.0)
        return left / (players - len(called)) - share

    # --- playing --------------------------------------------------------------

    def _hold_chance(self, view: PlayerView) -> Callable[[Card], float]:
        base = super()._hold_chance(view)
        hand = view.own_hand
        opponents_left = len(view.players) - 1 - len(view.table)
        if hand is None or opponents_left == 0 or self._samples <= 0:
            return base  # nobody left to guess: the plain odds are exact

        trump = view.trump.color
        # The players are listed in play order, starting with whoever led the trick.
        names = [status.name for status in view.players]
        after = view.players[names.index(view.player_name) + 1 :]
        hands = self._beliefs.sample(
            view,
            self.unseen_for(view),
            [status.name for status in after],
            self._rng,
            self._samples,
        )
        wins = {card: 0 for card in hand}
        for imagined in hands:
            for card in wins:
                plays = [*view.table, (view.player_name, card)]
                for status in after:
                    needed = (status.call or 0) - status.tricks_won
                    wants = 0 < needed <= status.card_count
                    chosen = predict_play(imagined[status.name], plays, trump, wants)
                    plays.append((status.name, chosen))
                if trick_winner(plays, trump) == view.player_name:
                    wins[card] += 1

        leader = winning_card(view.table, trump)

        def hold(card: Card) -> float:
            if leader is not None and not beats(card, leader, trump):
                return 0.0
            if card not in wins:
                return base(card)
            return (wins[card] + 0.5) / (len(hands) + 1)

        return hold
