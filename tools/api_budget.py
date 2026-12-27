"""One place that decides whether a patuh job may call the API yet.

patuh's jobs authenticate as one installation - the audit, the aggregate, the gate pin and the
contributor recorder all present the same token - so they spend one hourly pool. On 2026-12-27 the
fleet's own work spent it, and three jobs went red in their first API call with "API rate limit
exceeded for installation": the gate pin from 21:09 and the contributor recorder from 21:36, none
of them wrong about anything they were checking.

The pool is readable without spending anything. GET /rate_limit is not metered, so a job can ask
before it calls instead of discovering the wall with a 403; a guard that cost a request would be
its own small contribution to the problem. That is the whole reason this works: the count is free.

Two decisions, one wording, one bound:

    await_budget()  the pre-call check. Room in the shared pool, go. No room, wait for the window
                    the API names, up to WAIT_LIMIT, then go. A window further out than that is a
                    named failure, because a job that sleeps for an hour is a job the runner kills
                    with nothing in the log saying why.
    wait_or_fail()  the same decision from a 403's headers, for a job that met the wall mid-run.
                    One wait, one retry: a retry loop against a wall is how a two-minute failure
                    becomes a fifteen-minute one.

Every path says which happened - waited and read, or window too far and stopped - so a red run
carries its own reason (Irvan, app chat 2026-12-27 21:44).
"""
import json
import os
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
# The longest any job here sits and waits. The aggregate's bound, kept the same everywhere.
WAIT_LIMIT = 900.0
# What "room" means: not one more request, but a job's worth of them. A job that starts with three
# requests left fails a minute later instead of not starting.
FLOOR = int(os.environ.get("PATUH_BUDGET_FLOOR") or 200)


class BudgetTooFar(RuntimeError):
    """The window is further out than this job will wait."""


def reset_wait(headers):
    """Seconds until the API's window turns, from the headers a refusal carries."""
    try:
        reset = (headers or {}).get("X-RateLimit-Reset")
        if reset:
            return max(0.0, float(reset) - time.time())
        retry = (headers or {}).get("Retry-After")
        if retry:
            return max(0.0, float(retry))
    except (AttributeError, TypeError, ValueError):
        return None
    return None


def spent(headers):
    """True when a refusal is the shared budget rather than a refusal about this request.

    A 403 for a scope says nothing about the pool; a 403 whose count is zero says the pool is
    empty. The two need different answers, and only the second is worth waiting for.
    """
    try:
        return str((headers or {}).get("x-ratelimit-remaining", "")).strip() == "0"
    except (AttributeError, TypeError):
        return False


def pool(token, api=API, timeout=30):
    """(remaining, seconds until the window turns) from the unmetered rate-limit endpoint."""
    headers = {"User-Agent": "patuh-budget", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(api + "/rate_limit", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        doc = json.loads(r.read().decode("utf-8"))
    core = (doc.get("resources") or {}).get("core") or doc.get("rate") or {}
    remaining = core.get("remaining")
    reset = core.get("reset")
    left = None if reset is None else max(0.0, float(reset) - time.time())
    return (None if remaining is None else int(remaining)), left


def _too_far(where, remaining, wait, wait_limit):
    if wait is None:
        window = "the window is not named"
    else:
        window = "the window is %.0fs away, past the %.0fs this job will wait" % (wait, wait_limit)
    return BudgetTooFar(
        "%s: the installation's budget is spent (%s left) and %s; stopping without calling"
        % (where or "budget", "an unknown number" if remaining is None else "%d" % remaining, window))


def await_budget(token, floor=None, wait_limit=WAIT_LIMIT, log=print, sleep=time.sleep,
                 pool_fn=None, api=API, timeout=30):
    """Ask the shared pool before the first call. "read" if it called at once, "waited" if not."""
    floor = FLOOR if floor is None else floor
    try:
        remaining, wait = (pool_fn or pool)(token, api=api, timeout=timeout)
    except Exception as e:
        # Not knowing the count is not a reason to stop: the calls themselves answer for it.
        log("budget: the shared pool could not be read (%s); calling without waiting" % e)
        return "read"
    if remaining is None or remaining > floor:
        log("budget: %s left in the shared pool, floor %d; calling now"
            % ("an unread count" if remaining is None else "%d" % remaining, floor))
        return "read"
    if wait is None or wait > wait_limit:
        raise _too_far(api, remaining, wait, wait_limit)
    log("budget: %d left, under the floor of %d; waiting %.0fs for the window the API names"
        % (remaining, floor, wait))
    sleep(wait)
    log("budget: waited %.0fs for the window; reading now" % wait)
    return "waited"


def wait_or_fail(headers, where="", wait_limit=WAIT_LIMIT, log=print, sleep=time.sleep):
    """The same decision from a refusal's headers. Waits and returns "waited", or raises."""
    wait = reset_wait(headers)
    if wait is None or wait > wait_limit:
        raise _too_far(where, None, wait, wait_limit)
    log("budget: the API refused a call (%s); waiting %.0fs for the window, then one retry"
        % (where or "no url", wait))
    sleep(wait)
    return "waited"
