"""A quick answer's share of its question's budget, kept while optional steps spend the rest.

A deployment can give one question a small AI budget. The answer is the one
call a question cannot do without, so ``AnswerBudget`` plans it first and holds
its share while optional research steps spend from the same budget. A step the
user asked for (a comparison table, reading full texts, opening a paper, web
research, a workspace proposal) holds only the smallest useful answer, over
``MIN_ANSWER_SOURCES`` sources, so it has priority over sources beyond that; a
step the planner added on its own holds the answer over every source that fit
when it was planned, so it never costs the answer a source. A step runs only
when its projected cost and what it adds to the answer fit beside the share.
The final answer then takes as many ranked sources as the budget left can
carry over its exact prompt; if that call is refused, for instance because a
route's empty answer needs the pricier fallback route, it is sized once more
for the larger of the first two routes. Skipped and early-stopped steps are
named in one sentence below the answer; an answer that cannot fit at all ends
the question with a plain capacity message instead of a generic error.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field

from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.base import BudgetExceededError, TaskType
from sixsentences_server.llm.pool import LLMPool

# Native Gemini counts thinking as output, so the cap holds both; at 1,300
# tokens low thinking sometimes left room for only one sentence.
ANSWER_MAX_TOKENS = 2048
MIN_ANSWER_SOURCES = 3
CHARS_PER_OUTPUT_TOKEN = 4
SOURCES_HEADER = "Sources (cite by id in [brackets]):\n"

_STEP_NAMES = {
    "en": {
        "read_sources": "reading the full texts",
        "table": "the comparison table",
        "web": "the web research",
        "reader": "opening the paper",
        "workspace": "the detailed workspace proposal",
        "claim_check": "the check of the cited claims",
    },
    "de": {
        "read_sources": "das Lesen der Volltexte",
        "table": "die Vergleichstabelle",
        "web": "die Webrecherche",
        "reader": "das Öffnen des Papers",
        "workspace": "der ausführliche Vorschlag für den Arbeitsbereich",
        "claim_check": "die Prüfung der zitierten Aussagen",
    },
}
_SKIPPED = {
    "en": (
        "{steps} did not fit this question's AI capacity, so it was skipped",
        "{steps} did not fit this question's AI capacity, so they were skipped",
    ),
    "de": (
        "{steps} passte nicht in das KI-Kontingent dieser Frage und wurde übersprungen",
        "{steps} passten nicht in das KI-Kontingent dieser Frage und wurden übersprungen",
    ),
}
_STOPPED = {
    "en": (
        "{steps} stopped early because this question's AI capacity ran out",
        "{steps} stopped early because this question's AI capacity ran out",
    ),
    "de": (
        "{steps} wurde vorzeitig beendet, da das KI-Kontingent dieser Frage nicht ausreichte",
        "{steps} wurden vorzeitig beendet, da das KI-Kontingent dieser Frage nicht ausreichte",
    ),
}
_STOPPED_TOO = {
    "en": (
        "{steps} stopped early for the same reason",
        "{steps} stopped early for the same reason",
    ),
    "de": (
        "{steps} wurde aus demselben Grund vorzeitig beendet",
        "{steps} wurden aus demselben Grund vorzeitig beendet",
    ),
}
_JOIN = {"en": ", and ", "de": "; "}
_AND = {"en": "and", "de": "und"}
_CAPACITY_MESSAGE = {
    "en": (
        "This question needs more AI capacity than is left for one answer, so no answer "
        "was written. Ask a narrower question or try again with more capacity."
    ),
    "de": (
        "Für diese Frage reicht das verbleibende KI-Kontingent einer Antwort nicht aus, "
        "daher wurde keine Antwort geschrieben. Stelle eine engere Frage oder versuche "
        "es mit mehr Kontingent erneut."
    ),
}
CAPACITY_MESSAGES = frozenset(_CAPACITY_MESSAGE.values())


def _language(language: str) -> str:
    return language if language in _STEP_NAMES else "en"


def _listed(steps: Sequence[str], lang: str) -> str:
    names = [_STEP_NAMES[lang][step] for step in steps]
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} {_AND[lang]} {names[-1]}"


def skip_notice(skipped: Sequence[str], language: str, stopped: Sequence[str] = ()) -> str:
    """One sentence in ``language`` naming skipped and early-stopped steps; empty without any."""
    lang = _language(language)
    clauses = []
    if skipped:
        clauses.append(_SKIPPED[lang][len(skipped) > 1].format(steps=_listed(skipped, lang)))
    if stopped:
        template = (_STOPPED_TOO if skipped else _STOPPED)[lang][len(stopped) > 1]
        clauses.append(template.format(steps=_listed(stopped, lang)))
    if not clauses:
        return ""
    sentence = _JOIN[lang].join(clauses) + "."
    return sentence[0].upper() + sentence[1:]


def capacity_message(language: str) -> str:
    """Why a question ended without an answer, in ``language``."""
    return _CAPACITY_MESSAGE[_language(language)]


@dataclass
class AnswerBudget:
    """The answer's planned shares of the question's budget and the steps it cost."""

    pool: LLMPool
    system: str
    render: Callable[[list[WorkRecord]], str]
    minimum: str = ""
    full: str = ""
    added: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)

    def cost(self, prompt: str, *, fallback: bool = False) -> float:
        """The projected cost of the answer call over ``prompt``, or of its fallback."""
        return self.pool.projected_cost(
            TaskType.CHAT,
            system=self.system,
            prompt=prompt,
            max_tokens=ANSWER_MAX_TOKENS,
            fallback=fallback,
        )

    def sources(self, works: Sequence[WorkRecord], count: int) -> str:
        """The sources part over the strongest ``count`` works, saying so when it leaves some out."""
        part = SOURCES_HEADER + self.render(list(works[:count]))
        if count < len(works):
            part += (
                f"\n\nOnly the strongest {count} of the {len(works)} retrieved sources are "
                "listed here. The others were not shown to you: never say that they lack "
                "evidence."
            )
        return part

    def _prompt(
        self, parts: Sequence[str], works: Sequence[WorkRecord], slot: int | None, count: int
    ) -> str:
        filled = list(parts)
        if slot is not None:
            filled[slot] = self.sources(works, count)
        return "\n\n".join(filled)

    def fit(
        self,
        parts: Sequence[str],
        works: Sequence[WorkRecord],
        slot: int | None,
        *,
        fallback: bool = False,
    ) -> int | None:
        """How many ranked ``works`` the answer over ``parts`` can list within the budget left.

        ``slot`` is the index of the sources part in ``parts``; without one only
        the other parts are measured. With ``fallback`` the answer is sized for
        the pricier of its first two routes. None means that not even the
        smallest answer, over ``MIN_ANSWER_SOURCES`` sources, fits.
        """
        available = self.pool.budget.available_usd()
        low = min(len(works), MIN_ANSWER_SOURCES) if slot is not None else 0
        high = len(works) if slot is not None else 0

        def fits(count: int) -> bool:
            return (
                self.cost(self._prompt(parts, works, slot, count), fallback=fallback) <= available
            )

        if not fits(low):
            return None
        while low < high:
            middle = (low + high + 1) // 2
            if fits(middle):
                low = middle
            else:
                high = middle - 1
        return low

    def plan(self, parts: Sequence[str], works: Sequence[WorkRecord], slot: int | None) -> None:
        """Plan the smallest useful answer and the answer over every source that fits now."""
        floor = min(len(works), MIN_ANSWER_SOURCES) if slot is not None else 0
        self.minimum = self._prompt(parts, works, slot, floor)
        count = self.fit(parts, works, slot)
        self.full = self._prompt(parts, works, slot, floor if count is None else count)

    def share(self, adds: int = 0, *, priority: bool = True) -> float:
        """The planned answer's projected cost with what steps added and ``adds`` characters more.

        A step the user asked for (``priority``) is weighed against the smallest
        useful answer, any other step against the answer over every source.
        """
        base = self.minimum if priority else self.full
        return self.cost("\n\n".join([base, *self.added]) + " " * adds)

    def afford(self, cost: float, adds: int = 0, *, priority: bool = True) -> bool:
        """Whether a step of projected ``cost`` adding ``adds`` characters fits beside the share."""
        return self.share(adds, priority=priority) + cost <= self.pool.budget.available_usd()

    @contextmanager
    def optional(
        self, step: str, *, cost: float = 0.0, adds: int = 0, priority: bool = True
    ) -> Iterator[bool]:
        """Run an optional step beside the answer's held share; yields whether it may run.

        The step is skipped and named when its projected ``cost`` does not fit
        beside the share grown by its ``adds`` characters, when the share cannot
        be held, or when the budget refuses one of its calls; what the step
        finished before a refusal stays. The share is released however the step
        ends, an exception or a cancellation included.
        """
        share = self.share(adds, priority=priority)
        with ExitStack() as stack:
            held = share + cost <= self.pool.budget.available_usd()
            if held:
                try:
                    stack.enter_context(self.pool.budget.reserve(share))
                except BudgetExceededError:
                    held = False
            if not held:
                self.skip(step)
                yield False
                return
            try:
                yield True
            except BudgetExceededError:
                self.skip(step)

    def skip(self, step: str, *, partial: bool = False) -> None:
        """Name ``step`` once, as stopped early when it finished ``partial`` work, else as skipped."""
        for names in (self.skipped, self.stopped):
            if step in names:
                names.remove(step)
        (self.stopped if partial else self.skipped).append(step)

    def notice(self, language: str) -> str:
        """The sentence naming what this answer had to leave out, in ``language``."""
        return skip_notice(self.skipped, language, self.stopped)
