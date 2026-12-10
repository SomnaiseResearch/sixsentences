"""The usage policy: what a workspace may use, and how a refused operation is answered.

The community ledger in ``core/entitlements.py`` does the accounting: it reserves
capacity, records usage and enforces every limit. The usage policy decides the
inputs. It gives a workspace its profile (limits and capabilities), the weights
that turn work into units, the window usage is counted in, and the allowance of
that window plus any extra allowance beyond it; it learns of every unit and every
provider cost the ledger records, immediately before the ledger row is written in
the same transaction; and it chooses how a limit is answered.

``CommunityUsagePolicy`` is the policy without extensions: the community profile
and weights, a monthly window anchored on the workspace, the profile's allowance
and nothing beyond it, no records of its own, and the community's answers. An
enabled extension may provide another one, usually a subclass that changes part
of it. ``usage_policy()`` returns the policy in use; the answers of an extension's
policy are checked, and one that fails or answers the wrong type stops the
metered operation with an ``ExtensionError`` that names the extension, so nothing
is admitted or recorded on a guess. A limit answer is the exception: the
operation is refused either way, so a failing one is logged and the community
answer goes out.
"""

from __future__ import annotations

import calendar
import inspect
import json
import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, runtime_checkable

from sixsentences_server import extensions
from sixsentences_server.core.plans import (
    COMMUNITY_CAPACITY_PROFILE,
    CapacityProfile,
    Plan,
    get_plan,
)
from sixsentences_server.extensions import ExtensionError

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sixsentences_server.core.db import Org
    from sixsentences_server.core.entitlements import EntitlementError

logger = logging.getLogger(__name__)
_Answer = TypeVar("_Answer")


@dataclass(frozen=True)
class Allowance:
    """What a workspace may use: what its window includes, and extra beyond the window.

    ``included_units`` are the workflow units of the current window, None when
    workflow units are unmetered, and ``included_spend_usd`` the provider spend of
    the window. ``extra_units`` and ``extra_spend_usd`` are what the workspace has
    beyond its window right now and does not get again with the next window, such
    as capacity granted separately; the ledger uses them only once the window's
    own allowance is used up.
    """

    included_units: int | None
    included_spend_usd: float
    extra_units: int = 0
    extra_spend_usd: float = 0.0

    def __post_init__(self) -> None:
        if self.included_units is not None and not _count(self.included_units):
            raise ValueError(
                f"included units are None or a whole number of at least 0, "
                f"not {self.included_units!r}"
            )
        if not _count(self.extra_units):
            raise ValueError(
                f"extra units are a whole number of at least 0, not {self.extra_units!r}"
            )
        for name in ("included_spend_usd", "extra_spend_usd"):
            value = getattr(self, name)
            if not _amount(value):
                raise ValueError(f"{name} is a finite amount of at least 0, not {value!r}")


@runtime_checkable
class UsagePolicy(Protocol):
    """Decides what a workspace may use; the community ledger does the accounting.

    ``profile`` gives a workspace its ``Plan``. ``weights`` gives the units of a
    profile or of a profile name that work stored when it started
    (``str(plan.tier)``). ``window`` gives the start of the current usage window
    and its end, None for a window that does not end, for an aware ``now``.
    ``allowance`` gives what the workspace may use. ``record`` learns of units or
    provider spend immediately before the ledger writes them, in the same
    transaction. ``limit_response`` receives a limit and the community's answer to
    it and returns the answer to give.
    """

    def profile(self, org: Org) -> Plan: ...

    def weights(self, profile: Plan | str) -> CapacityProfile: ...

    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]: ...

    def allowance(self, session: Session, org: Org, profile: Plan) -> Allowance: ...

    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None: ...

    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]: ...


class CommunityUsagePolicy:
    """The community's policy: one profile, a monthly window anchored on the workspace.

    The window renews each month on the day of ``capacity_cycle_anchor``, or of the
    workspace's creation without one. Subclass it to change only part of it.
    """

    def profile(self, org: Org) -> Plan:
        return get_plan(org.plan)

    def weights(self, profile: Plan | str) -> CapacityProfile:
        return COMMUNITY_CAPACITY_PROFILE

    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]:
        start = _anchored_month(org, now.year, now.month)
        if start > now:
            year, month = _shift_month(now.year, now.month, -1)
            start = _anchored_month(org, year, month)
        end_year, end_month = _shift_month(start.year, start.month, 1)
        return (start, _anchored_month(org, end_year, end_month))

    def allowance(self, session: Session, org: Org, profile: Plan) -> Allowance:
        return profile_allowance(profile)

    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None:
        return None

    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        return (status, detail)


COMMUNITY_USAGE_POLICY = CommunityUsagePolicy()


def profile_allowance(profile: Plan) -> Allowance:
    """The allowance a profile names itself: its window's units and spend, nothing extra."""
    return Allowance(
        included_units=profile.monthly_credits,
        included_spend_usd=profile.monthly_ai_cost_usd,
    )


def usage_policy() -> UsagePolicy:
    """The policy of the enabled extension that provides one, checked, or the community's."""
    provided = extensions.usage_policy()
    if provided is None:
        return COMMUNITY_USAGE_POLICY
    return _CheckedPolicy(*provided)


def limit_answer(
    error: EntitlementError, status: int, detail: Mapping[str, Any]
) -> tuple[int, dict[str, Any]]:
    """The status and detail to refuse an operation with, from the community answer given."""
    answered_status, answered_detail = usage_policy().limit_response(error, status, detail)
    return (answered_status, dict(answered_detail))


class _CheckedPolicy:
    """An extension's usage policy whose answers are checked before the ledger uses them."""

    def __init__(self, name: str, policy: UsagePolicy) -> None:
        self._name = name
        self._policy = policy

    def profile(self, org: Org) -> Plan:
        return self._typed("profile", Plan, self._policy.profile, org)

    def weights(self, profile: Plan | str) -> CapacityProfile:
        return self._typed("weights", CapacityProfile, self._policy.weights, profile)

    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]:
        answer = self._ask("window", self._policy.window, org, now)
        if not isinstance(answer, tuple) or len(answer) != 2:
            raise self._wrong("window", answer, "a (start, end) pair")
        start, end = answer
        if not isinstance(start, datetime) or not (end is None or isinstance(end, datetime)):
            raise self._wrong("window", answer, "a datetime and a datetime or None")
        start, end = _aware(start), None if end is None else _aware(end)
        if end is not None and end <= start:
            raise ExtensionError(
                f"the usage policy of extension {self._name!r} gave a window that ends "
                f"at {end.isoformat()}, not after its start {start.isoformat()}"
            )
        return (start, end)

    def allowance(self, session: Session, org: Org, profile: Plan) -> Allowance:
        return self._typed("allowance", Allowance, self._policy.allowance, session, org, profile)

    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None:
        answer = self._ask(
            "record", self._policy.record, session, org_id, units=units, spend_usd=spend_usd
        )
        if answer is not None:
            if inspect.iscoroutine(answer) or inspect.isgenerator(answer):
                answer.close()
            raise self._wrong("record", answer, "None")

    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        try:
            answer = self._policy.limit_response(error, status, MappingProxyType(dict(detail)))
        except Exception as exc:
            logger.error(
                "the usage policy of extension %r could not answer a limit (%s); "
                "the community answer goes out",
                self._name,
                type(exc).__name__,
            )
            return (status, detail)
        checked = _limit_response(answer)
        if checked is None:
            logger.error(
                "the usage policy of extension %r answered a limit with %s; "
                "the community answer goes out",
                self._name,
                type(answer).__name__,
            )
            return (status, detail)
        return checked

    def _ask(self, method: str, call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Call one method of the policy; an exception stops the operation, naming the extension."""
        try:
            return call(*args, **kwargs)
        except ExtensionError:
            raise
        except Exception as exc:
            raise ExtensionError(
                f"the usage policy of extension {self._name!r} failed in {method}: {exc}"
            ) from exc

    def _typed(
        self, method: str, kind: type[_Answer], call: Callable[..., Any], *args: Any
    ) -> _Answer:
        """Call one method of the policy and require an answer of ``kind``."""
        answer = self._ask(method, call, *args)
        if not isinstance(answer, kind):
            raise self._wrong(method, answer, kind.__name__)
        return answer

    def _wrong(self, method: str, answer: object, expected: str) -> ExtensionError:
        """The error for an answer of the wrong shape."""
        return ExtensionError(
            f"the usage policy of extension {self._name!r} answered {type(answer).__name__} "
            f"from {method}, not {expected}"
        )


def _limit_response(answer: object) -> tuple[int, dict[str, Any]] | None:
    """``answer`` as a client error status and a JSON object, or None if it is not one."""
    if not isinstance(answer, tuple) or len(answer) != 2:
        return None
    status, detail = answer
    if type(status) is not int or not 400 <= status <= 499 or not isinstance(detail, Mapping):
        return None
    if not all(isinstance(key, str) for key in detail):
        return None
    try:
        json.dumps(dict(detail), allow_nan=False)
    except (TypeError, ValueError):
        return None
    return (status, dict(detail))


def _anchored_month(org: Org, year: int, month: int) -> datetime:
    """The workspace's anchor day in ``year`` and ``month``, or that month's last day."""
    anchor = org.capacity_cycle_anchor or org.created_at
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=UTC)
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return anchor.replace(year=year, month=month, day=day)


def _shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
    """The year and month ``offset`` months after ``year`` and ``month``."""
    absolute = year * 12 + (month - 1) + offset
    return (absolute // 12, absolute % 12 + 1)


def _aware(moment: datetime) -> datetime:
    """``moment`` with UTC when it has no time zone, as stored timestamps are read."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _count(value: object) -> bool:
    """Whether ``value`` is a whole number of at least 0."""
    return type(value) is int and value >= 0


def _amount(value: object) -> bool:
    """Whether ``value`` is a finite amount of at least 0."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )
