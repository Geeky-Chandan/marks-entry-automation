"""Retry with backoff and a circuit breaker for portal automation.

Legacy portals fail in two different ways. Some failures are transient (an
overloaded server answers 503, a page load times out) and go away when the
same action is tried again a moment later; RetryPolicy handles those. Others
are systematic (the profile no longer matches the page, the portal rejects
every value) and repeating them only does damage; CircuitBreaker stops a run
after too many consecutive failures so the remaining records stay untouched
and the run can be resumed once the cause is fixed.

Retrying an action often needs a recovery first: the 503 page must be left
and the sheet reopened, an expired session signed in again. Recovery has a
budget of its own (recovery_attempts()), so a reload that meets another 503
does not use up the attempts of the action being retried: on a portal that
fails several requests in a row, the action still gets every attempt it was
given, and both budgets are bounded, so a run still ends.
"""
import random
import time
from typing import Callable, Optional, Tuple, Type, TypeVar

from .errors import SessionLostError, TransientPortalError

__all__ = ["CircuitBreaker", "RECOVERY_MIN_ATTEMPTS", "RetryPolicy", "SessionLostError",
           "TransientPortalError", "recovery_attempts"]

T = TypeVar("T")
RetryCallback = Callable[[int, BaseException, int], None]
# recover(exc, next_attempt) -> True when the failed attempt turned out to be done
RecoverCallback = Callable[[BaseException, int], bool]

# Fewest tries one recovery (sign in again, reopen the page) gets, whatever
# automation_retry_attempts says.
RECOVERY_MIN_ATTEMPTS = 3


def recovery_attempts(action_attempts: int) -> int:
    """Tries one recovery gets before the step it serves fails.

    The same as the action's attempts, and never fewer than
    RECOVERY_MIN_ATTEMPTS: a portal that answers three requests in a row with
    a 503 is common under load, and giving up on the reload then would end a
    run the portal is still serving. A step therefore makes at most
    action_attempts * (1 + recovery_attempts) requests, so a run always ends.
    """
    return max(RECOVERY_MIN_ATTEMPTS, int(action_attempts))


class RetryPolicy:
    """Exponential backoff with full jitter.

    Attempt n (1-based) that fails is followed by a pause drawn uniformly from
    [0, min(max_ms, base_ms * 2 ** (n - 1))] milliseconds ("full jitter"), which
    spreads retries of concurrent workers instead of hammering the portal in
    lock-step. `attempts` counts every try, including the first.
    """

    def __init__(self, attempts: int, base_ms: int, max_ms: int = 8000,
                 rng: Optional[random.Random] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.attempts = max(1, int(attempts))
        self.base_ms = max(0, int(base_ms))
        self.max_ms = max(0, int(max_ms))
        self.rng = rng or random.Random()
        self.sleep = sleep

    def delay_ms(self, attempt: int) -> int:
        """Pause after failed attempt `attempt` (1-based)."""
        ceiling = min(self.max_ms, self.base_ms * (2 ** (attempt - 1)))
        return int(self.rng.uniform(0, ceiling)) if ceiling > 0 else 0

    def call(self, fn: Callable[[], T], *,
             retry_on: Tuple[Type[BaseException], ...] = (TransientPortalError,),
             on_retry: Optional[RetryCallback] = None,
             recover: Optional[RecoverCallback] = None) -> Optional[T]:
        """Run fn(), retrying exceptions of the `retry_on` types.

        on_retry(next_attempt, exc, delay_ms) is called before each pause, with
        the number of the attempt about to be made (2, 3, ...). Exceptions of
        other types propagate at once; the last retryable one propagates when
        the attempts are used up.

        recover(exc, next_attempt), when given, runs after the pause and
        before the next attempt, to bring the target back to where fn can run
        again (leave an error page, sign in again). It is not an attempt of
        fn: it bounds its own retries, and whatever it raises propagates at
        once. It returns True when it found that the failed attempt had in
        fact done its work (the portal saved a page before the next one failed
        to load); fn is then not run again and call() returns None.
        """
        attempt = 1
        while True:
            try:
                return fn()
            except retry_on as exc:
                if attempt >= self.attempts:
                    raise
                failure = exc
            delay = self.delay_ms(attempt)
            attempt += 1
            if on_retry is not None:
                on_retry(attempt, failure, delay)
            if delay:
                self.sleep(delay / 1000.0)
            if recover is not None and recover(failure, attempt):
                return None


class CircuitBreaker:
    """Opens after `threshold` consecutive failures; any success closes it."""

    def __init__(self, threshold: int):
        self.threshold = max(1, int(threshold))
        self.consecutive_failures = 0

    def record_success(self) -> None:
        self.consecutive_failures = 0

    def record_failure(self) -> None:
        self.consecutive_failures += 1

    @property
    def is_open(self) -> bool:
        return self.consecutive_failures >= self.threshold
