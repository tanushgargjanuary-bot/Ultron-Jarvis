"""custom_jarvis/metacog.py — knowing what it knows, and learning how it learns.

Two capabilities, one small store.

META-COGNITION is knowledge about its own knowledge. Not a mood: a number with a
provenance. Every claim the assistant makes can be recorded with the confidence it
claimed, and later resolved against what actually happened. From those pairs this
module answers three useful questions:

    how reliable am I at this kind of question, with an honest lower bound?
    where am I overconfident — the buckets where I say 90% and I am right 60%?
    given that, should I answer, verify first, or ask?

The lower bound is Wilson's, from `core.numerics`, and deliberately not the raw
ratio: 3-for-3 is not "100% reliable", it is "at least 44%, probably better". An
assistant that reports 100% after three successes is the failure this exists to
prevent.

META-LEARNING is changing behaviour after a mistake. `record_lesson` writes one
sentence — the trigger, the mistake, the rule — and `lessons_for` ranks the stored
rules against a new task by token overlap. `record_attempt` / `choose_strategy`
keep a per-task-type record of which strategy worked, and pick with the same
lower-bound rule, exploring an untried strategy first.

DELIBERATE LIMITS
    No model call, no embeddings, no network. Ranking is token overlap, which is
    boring, inspectable and instant — and it is enough for a store of a few hundred
    lessons.
    Nothing here acts. It records, ranks and advises; the decision stays with the
    caller and the risk tables.
    Bounded: at most MAX_PREDICTIONS resolved rows and MAX_LESSONS rules are kept,
    oldest first out, so this file cannot grow without limit on a machine that
    runs for months.
"""

from __future__ import annotations

import atexit
import json
import re
import threading
import time
import uuid
from pathlib import Path

from core.bandit import UCB1
from core.numerics import wilson_lower
from custom_jarvis.shortlist import rank

MAX_PREDICTIONS = 500
MAX_LESSONS = 300
RECENT_ATTEMPTS = 20
HALF_LIFE_DAYS = 30.0
MAX_ATTEMPTS_PER_STRATEGY = 200

OUTCOMES = {"correct": 1.0, "partly": 0.5, "wrong": 0.0}

_WORD = re.compile(r"[a-z0-9_]+")
_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "it", "this",
    "that", "is", "was", "be", "with", "as", "at", "by", "from", "i", "we", "it's",
    "when", "then", "than", "so", "if", "not", "no", "do", "did", "does",
}

# A confidence below this, once resolved, is not worth prompting about; above the
# high mark the assistant should say it plainly and show the number.
HIGH = 0.90
FAIR = 0.75


def _reliability_buckets(rows: list[dict]) -> list[dict]:
    """A calibration table: group resolved predictions by the confidence they were stated with (50 to
    60 percent, 60 to 70, and so on up to 100) and report for each group how many there were, the
    average confidence said, and the share that turned out right.
    """
    buckets = []
    for low in (0.5, 0.6, 0.7, 0.8, 0.9):
        upper = round(low + 0.1, 1)
        members = [row for row in rows
                   if low <= _clamp(row["confidence"]) < upper
                   or (upper == 1.0 and _clamp(row["confidence"]) == 1.0)]
        if members:
            buckets.append({
                "range": f"{int(low * 100)}-{int((low + 0.1) * 100)}%",
                "n": len(members),
                "said": round(sum(_clamp(row["confidence"]) for row in members)
                              / len(members), 3),
                "was_right": round(sum(OUTCOMES[row["outcome"]] for row in members)
                                   / len(members), 3),
            })
    return buckets


def _calibration_verdict(bound: float) -> str:
    """Turn a lower bound on how often the predictions were right into advice: reliable (state it
    plainly), usually right (say the number and offer to check), unreliable (verify before
    asserting), or not yet evidence (ask, or go and check).
    """
    if bound >= HIGH:
        return "reliable — state it plainly, cite the record"
    if bound >= FAIR:
        return "usually right — say the number, offer to check"
    if bound >= 0.5:
        return "unreliable — verify before asserting"
    return "not yet evidence — ask, or go and check"


def _tokens(text: str) -> set[str]:
    return {word for word in _WORD.findall(str(text or "").lower())
            if word not in _STOP and len(word) > 1}


def _clamp(value, low=0.0, high=1.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


class Ledger:
    """The metacognitive record. One JSON file, written atomically.

    Writes are batched (see _save): record_* calls coalesce into one
    write per SAVE_DELAY_S window, flushed at most SAVE_MAX_WAIT_S late
    under a continuous burst, and always on flush()/close()/exit.
    In-memory reads always see the latest state; a hard crash inside
    the window can lose the most recent rows. This ledger is learning
    state, not the evidence store - evidence durability is unchanged.
    """

    SAVE_DELAY_S = 0.5
    SAVE_MAX_WAIT_S = 2.0

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data = self._load()
        self._dirty = False
        self._dirty_since: float | None = None
        self._save_timer: threading.Timer | None = None
        self._save_error = ""
        atexit.register(self._flush_quietly)

    # ------------------------------------------------------------------ storage
    def _empty(self) -> dict:
        return {"version": 1, "predictions": [], "lessons": [], "strategies": {}}

    def _load(self) -> dict:
        """Read the ledger file and keep only the well-formed parts: the prediction and lesson rows
        that are dicts, and the strategies dict. A missing or damaged file gives an empty ledger.
        """
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._empty()
        if not isinstance(raw, dict):
            return self._empty()
        data = self._empty()
        for key in ("predictions", "lessons"):
            rows = raw.get(key)
            data[key] = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        strategies = raw.get("strategies")
        data["strategies"] = strategies if isinstance(strategies, dict) else {}
        return data

    def _save(self) -> None:
        """Mark the ledger dirty and schedule a batched write. Callers hold the lock.

        Trailing debounce: repeated records within SAVE_DELAY_S coalesce
        into one write; SAVE_MAX_WAIT_S caps how long a continuous burst
        can defer it. Only the file lags - in-memory state is current.
        The one exception: while no file exists yet, the first record
        writes through, so the ledger is its one local file from its
        first use (later records batch as above).
        """
        now = time.monotonic()
        if self._dirty_since is None:
            self._dirty_since = now
        self._dirty = True
        if not self.path.exists():
            self._write_now_locked()
            return
        if now - self._dirty_since >= self.SAVE_MAX_WAIT_S:
            self._write_now_locked()
            return
        if self._save_timer is not None:
            self._save_timer.cancel()
        timer = threading.Timer(self.SAVE_DELAY_S, self._flush_from_timer)
        timer.daemon = True
        self._save_timer = timer
        timer.start()

    def _flush_from_timer(self) -> None:
        try:
            self.flush()
        except OSError as exc:
            with self._lock:
                self._save_error = f"{type(exc).__name__}: {exc}"
                # stays dirty: the next record or flush retries the write

    def flush(self) -> None:
        """Write the ledger now if dirty. Safe from any thread."""
        with self._lock:
            self._write_now_locked()

    def _flush_quietly(self) -> None:
        try:
            self.flush()
        except Exception:
            pass  # an atexit hook must never raise or print

    def close(self) -> None:
        """Flush pending state and drop the exit hook. Idempotent."""
        atexit.unregister(self._flush_quietly)
        self.flush()

    def verify(self) -> dict:
        """Flush, reload from disk, and compare against memory — aloud.

        This is the ledger self-check: debounced writes trade a crash
        window for speed, so the receipt for that trade is a read-back
        comparison, not an assumption. Returns a plain dict (JSON-ready):
        ``ok`` is True only when the on-disk ledger exactly matches the
        in-memory one (predictions, lessons, strategies); counts are
        reported either way so any loss is sized, not hidden. A failed
        flush is reported as ``ok: False`` with the error in ``detail``.
        """
        try:
            self.flush()
        except OSError as exc:
            return {"ok": False,
                    "detail": f"flush failed: {type(exc).__name__}: {exc}",
                    "memory_predictions": 0, "disk_predictions": 0,
                    "memory_lessons": 0, "disk_lessons": 0,
                    "memory_strategies": 0, "disk_strategies": 0}
        with self._lock:
            memory = self._data
            disk = self._load()
            ok = disk == memory
            return {
                "ok": ok,
                "memory_predictions": len(memory["predictions"]),
                "disk_predictions": len(disk["predictions"]),
                "memory_lessons": len(memory["lessons"]),
                "disk_lessons": len(disk["lessons"]),
                "memory_strategies": len(memory["strategies"]),
                "disk_strategies": len(disk["strategies"]),
                "detail": ("on-disk ledger matches memory" if ok else
                           "on-disk ledger differs from memory (see counts)"),
            }

    def _write_now_locked(self) -> None:
        """The atomic write itself. Caller holds the lock; no-op when clean."""
        if self._save_timer is not None:
            self._save_timer.cancel()
            self._save_timer = None
        if not self._dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._data, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        temporary.replace(self.path)
        self._dirty = False
        self._dirty_since = None
        self._save_error = ""

    # -------------------------------------------------------------- predictions
    def record_prediction(self, claim: str, confidence: float, domain: str = "general") -> dict:
        """Store one claim with the confidence it was stated at."""
        text = str(claim or "").strip()
        if not text:
            raise ValueError("a prediction needs the claim it is about")
        row = {
            "id": uuid.uuid4().hex[:12],
            "claim": text[:400],
            "confidence": round(_clamp(confidence), 3),
            "domain": (str(domain or "general").strip().lower()[:40] or "general"),
            "created": time.time(),
            "outcome": "",
        }
        with self._lock:
            self._data["predictions"].append(row)
            self._prune_predictions()
            self._save()
        return row

    def resolve_prediction(self, record_id: str, outcome: str) -> dict:
        """Say what actually happened: correct, partly, or wrong."""
        key = str(outcome or "").strip().lower()
        if key not in OUTCOMES:
            raise ValueError("outcome must be one of: correct, partly, wrong")
        wanted = str(record_id or "").strip()
        with self._lock:
            for row in self._data["predictions"]:
                if row.get("id") == wanted:
                    row["outcome"] = key
                    row["resolved"] = time.time()
                    self._save()
                    return row
        raise ValueError(f"no prediction with id {wanted!r}")

    def open_predictions(self, domain: str = "", limit: int = 10) -> list[dict]:
        """The latest `limit` predictions that have no outcome yet, optionally for one domain."""
        wanted = str(domain or "").strip().lower()
        rows = [row for row in self._data["predictions"]
                if not row.get("outcome")
                and (not wanted or row.get("domain") == wanted)]
        return rows[-limit:]

    def _prune_predictions(self) -> None:
        """Keep the ledger bounded: when there are more than `MAX_PREDICTIONS`, drop the oldest
        resolved rows. An open prediction is never dropped, because it is still a question about the
        world.
        """
        rows = self._data["predictions"]
        if len(rows) <= MAX_PREDICTIONS:
            return
        # Resolved rows are the ones that can be forgotten; an open prediction is
        # still a question about the world and is never dropped.
        resolved = [row for row in rows if row.get("outcome")]
        keep_open = [row for row in rows if not row.get("outcome")]
        overflow = len(rows) - MAX_PREDICTIONS
        drop = {id(row) for row in resolved[:overflow]}
        self._data["predictions"] = [row for row in rows if id(row) not in drop]

    # ------------------------------------------------------------- calibration
    def calibration(self, domain: str = "", days: int | None = None) -> dict:
        """Brier score, reliability buckets, and an honest lower bound.

        When `days` is supplied, include only predictions resolved within that
        many days. Resolution time is used rather than creation time: an old
        prediction resolved today is evidence about today's calibration.
        """
        wanted = str(domain or "").strip().lower()
        window = None
        if days is not None:
            try:
                window = int(days)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("days must be an integer from 1 to 3650") from exc
            if window < 1 or window > 3650:
                raise ValueError("days must be an integer from 1 to 3650")
            cutoff = time.time() - window * 86400
        else:
            cutoff = None
        def is_in_window(row: dict) -> bool:
            if cutoff is None:
                return True
            try:
                return float(row.get("resolved", 0.0) or 0.0) >= cutoff
            except (TypeError, ValueError, OverflowError):
                return False

        rows = [
            row for row in self._data["predictions"]
            if row.get("outcome")
            and (not wanted or row.get("domain") == wanted)
            and is_in_window(row)
        ]
        if not rows:
            return {
                "domain": wanted or "all", "window_days": window, "n": 0,
                "reliability": None, "lower_bound": None, "brier": None,
                "verdict": "no resolved predictions in this period — nothing to be confident about",
                "buckets": [],
            }
        hits = sum(OUTCOMES[row["outcome"]] == 1.0 for row in rows)
        brier = sum((_clamp(row["confidence"]) - OUTCOMES[row["outcome"]]) ** 2
                    for row in rows) / len(rows)
        bound = wilson_lower(hits, len(rows))
        return {
            "domain": wanted or "all", "window_days": window, "n": len(rows), "hits": hits,
            "accuracy": round(hits / len(rows), 3),
            "lower_bound": round(bound, 3), "brier": round(brier, 4),
            "verdict": _calibration_verdict(bound),
            "buckets": _reliability_buckets(rows),
        }

    def summary(self) -> dict:
        """One compact dict: what to trust, what to watch."""
        return {
            "all": self.calibration(),
            "open": len(self.open_predictions(limit=999)),
            "lessons": len(self._data["lessons"]),
            "domains": sorted({row.get("domain", "general")
                               for row in self._data["predictions"]})[:12],
        }

    def coverage(self, domains: list[str]) -> dict:
        """Show which caller-supplied domains have evidence and which remain unknown."""
        if not isinstance(domains, list) or len(domains) > 50:
            raise ValueError("domains must be a list of at most 50 domain names")
        names = []
        for value in domains:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("each domain must be a non-empty string")
            name = value.strip().lower()[:40]
            if name not in names:
                names.append(name)
        if not names:
            raise ValueError("provide at least one domain to measure")
        results = []
        for name in names:
            rows = [
                row for row in self._data["predictions"]
                if row.get("domain", "general") == name
            ]
            resolved = sum(bool(row.get("outcome")) for row in rows)
            total = len(rows)
            results.append({
                "domain": name,
                "predictions": total,
                "resolved": resolved,
                "open": total - resolved,
                "status": (
                    "no_evidence" if total == 0
                    else "pending_only" if resolved == 0
                    else "has_evidence"
                ),
                "calibration": self.calibration(name),
            })
        return {"requested": len(names), "domains": results}

    # ------------------------------------------------------------------ lessons
    def record_lesson(self, trigger: str, mistake: str, rule: str,
                      domain: str = "general") -> dict:
        """One mistake, one rule. A lesson without a rule is a diary entry."""
        rule_text = str(rule or "").strip()
        if not rule_text:
            raise ValueError("a lesson needs a rule that changes the next attempt")
        row = {
            "id": uuid.uuid4().hex[:12],
            "trigger": str(trigger or "").strip()[:300],
            "mistake": str(mistake or "").strip()[:400],
            "rule": rule_text[:400],
            "domain": (str(domain or "general").strip().lower()[:40] or "general"),
            "created": time.time(),
            "hits": 0,
        }
        with self._lock:
            self._data["lessons"].append(row)
            if len(self._data["lessons"]) > MAX_LESSONS:
                del self._data["lessons"][: len(self._data["lessons"]) - MAX_LESSONS]
            self._save()
        return row

    def lessons_for(self, task: str, limit: int = 5) -> list[dict]:
        """Rank stored rules against a new task: BM25 relevance, then use, then age.

        BM25 rather than a count of shared words, because a word that appears in
        every lesson ("tests") ranks nothing, and a rare word that appears three
        times in one lesson ranks more. `shortlist.py` holds the arithmetic.
        """
        wanted = _tokens(task)
        rows = self._data["lessons"]
        if not rows:
            return []
        if not wanted:
            # No task was given, so relevance cannot decide; use and age can.
            ordered = sorted(rows, key=lambda row: (int(row.get("hits", 0)),
                                                   row.get("created", 0.0)), reverse=True)
            chosen = ordered[: max(1, int(limit))]
        else:
            documents = [{"id": index, "trigger": row.get("trigger", ""),
                          "rule": row.get("rule", ""), "domain": row.get("domain", ""),
                          "row": row} for index, row in enumerate(rows)]
            # The trigger says when the rule applies, so it counts double. The
            # domain is context, so it counts half.
            chosen = [item["document"]["row"]
                      for item in rank(task, documents, limit=max(1, int(limit)),
                                       fields={"trigger": 2.0, "rule": 1.0,
                                               "domain": 0.5})]
        if chosen:
            with self._lock:
                for row in chosen:
                    row["hits"] = int(row.get("hits", 0)) + 1
                self._save()
        return chosen

    def record_post_mortem(self, tool_name: str, attempts: int = 1) -> dict:
        """Record a terminal planner failure without retaining user task data.

        Only the tool identifier and attempt count are stored. Goals, arguments,
        file paths and raw error text can contain private content and are omitted.
        Repeated failures at the same tool update one bounded lesson instead of
        filling the ledger with duplicates.
        """
        name = re.sub(r"[^a-z0-9_.-]+", "", str(tool_name or "").strip().lower())[:60]
        name = name or "unknown_tool"
        try:
            count = max(1, min(int(attempts), 999))
        except (TypeError, ValueError, OverflowError):
            count = 1
        trigger = f"planner terminal failure at {name}"
        rule = (
            "Do not repeat the same tool call unchanged; inspect the failure "
            "evidence and validate preconditions before retrying or choosing "
            "an alternative."
        )
        mistake = f"The {name} step ended in failure after {count} attempt(s)."
        with self._lock:
            for row in reversed(self._data["lessons"]):
                if (row.get("domain") == "planner"
                        and row.get("trigger") == trigger
                        and row.get("rule") == rule):
                    row["mistake"] = mistake
                    row["occurrences"] = int(row.get("occurrences", 1)) + 1
                    row["last_seen"] = time.time()
                    self._save()
                    return row
            row = self.record_lesson(trigger, mistake, rule, domain="planner")
            row["occurrences"] = 1
            row["last_seen"] = row["created"]
            self._save()
            return row

    # --------------------------------------------------------------- strategies
    def record_attempt(self, task_type: str, strategy: str, success: bool) -> dict:
        kind = str(task_type or "general").strip().lower()[:40] or "general"
        name = str(strategy or "").strip().lower()[:40]
        if not name:
            raise ValueError("an attempt needs the strategy that was used")
        with self._lock:
            table = self._data["strategies"].setdefault(kind, {})
            row = table.setdefault(name, {"tries": 0, "wins": 0})
            row["tries"] = min(int(row.get("tries", 0)) + 1, MAX_ATTEMPTS_PER_STRATEGY)
            if success:
                row["wins"] = min(int(row.get("wins", 0)) + 1, MAX_ATTEMPTS_PER_STRATEGY)
            # A strategy is not a fixed thing: code changes, a dependency moves,
            # and the method that worked in March may fail in November. The last
            # twenty attempts are kept with their times so the choice can weigh
            # what is recent more heavily than what is old.
            recent = row.get("recent")
            if not isinstance(recent, list):
                recent = []
            recent.append({"ok": bool(success), "at": round(time.time(), 1)})
            row["recent"] = recent[-RECENT_ATTEMPTS:]
            self._save()
            return {"task_type": kind, "strategy": name, **row,
                    "lower_bound": round(wilson_lower(row["wins"], row["tries"]), 3)}

    def choose_strategy(self, task_type: str, options: list[str] | None = None) -> dict:
        """Best known strategy by lower bound; try an untried one first."""
        kind = str(task_type or "general").strip().lower()[:40] or "general"
        table = self._data["strategies"].get(kind, {})
        names = [str(option).strip().lower()[:40] for option in (options or []) if str(option).strip()]
        names = [name for name in names if name] or list(table)
        if not names:
            return {"task_type": kind, "strategy": "", "why": "no strategy recorded for this task type",
                    "lower_bound": None}
        untried = [name for name in names if not table.get(name, {}).get("tries")]
        if untried:
            return {"task_type": kind, "strategy": untried[0], "lower_bound": None,
                    "why": "untried — worth one attempt before trusting the rest"}

        # UCB1: mean + an optimism bonus for the option tried least. It is the
        # same decision rule the rest of the project uses for provider choice,
        # and it is the reason a 6-of-6 and a 1-of-6 are not treated as equally
        # trustworthy. Aggregate counts are replayed as individual rewards,
        # because the bandit scores per attempt and not per summary.
        bandit = UCB1(names)
        for name in names:
            row = table[name]
            history = row.get("recent")
            if isinstance(history, list) and history:
                # Decayed replay: a reward halves every HALF_LIFE days, so a
                # method that stopped working loses its lead instead of keeping
                # it for ever.
                for attempt in history[-RECENT_ATTEMPTS:]:
                    age_days = max(0.0, (time.time() - float(attempt.get("at", 0.0)))
                                   / 86400.0)
                    weight = 0.5 ** (age_days / HALF_LIFE_DAYS)
                    bandit.update(name, 1.0 if attempt.get("ok") else 0.0, weight=weight)
            else:
                for _ in range(int(row["wins"])):
                    bandit.update(name, 1.0)
                for _ in range(int(row["tries"]) - int(row["wins"])):
                    bandit.update(name, 0.0)
        best = bandit.choose() or names[0]
        upper = dict(bandit.scores()).get(best, 0.0)
        row = table[best]
        return {"task_type": kind, "strategy": best, "tries": row["tries"], "wins": row["wins"],
                "lower_bound": round(wilson_lower(row["wins"], row["tries"]), 3),
                "ucb": None if upper == float("inf") else round(upper, 3),
                "recent": len(row.get("recent") or []),
                "why": (f"{row['wins']}/{row['tries']} on record, lower bound "
                        f"{wilson_lower(row['wins'], row['tries']):.2f}; chosen by UCB1, "
                        "which pays a bonus to the option tried least")}

    # ------------------------------------------------------------------- report
    def self_review(self, task: str = "") -> dict:
        """What to do differently, right now, before starting."""
        calibration = self.calibration()
        lessons = self.lessons_for(task, limit=5) if task else []
        watch = []
        for bucket in calibration.get("buckets", []):
            if bucket["n"] >= 3 and bucket["said"] - bucket["was_right"] >= 0.15:
                watch.append(
                    f"overconfident in the {bucket['range']} bucket "
                    f"(said {bucket['said']:.0%}, right {bucket['was_right']:.0%})")
        return {
            "calibration": calibration,
            "lessons": [{"rule": row.get("rule", ""), "trigger": row.get("trigger", "")}
                        for row in lessons],
            "watch": watch,
            "advice": calibration.get("verdict", ""),
        }
