"""Mathematical invariant tests for the ultron_workers contracts.

Example-based tests only see bugs the author already imagined. This suite
formalises each module's documented contract as equations / invariants and
checks them over exhaustive small domains plus seeded fuzzing, so un-imagined
corners surface as concrete counterexamples (assert messages print the exact
inputs). Invariant IDs (C*, E*, U*, M*) map to
``docs/ULTRON_MATH_INVARIANTS.md``. Deterministic: fixed seeds, stdlib only.

Bugs found by this suite (fixed alongside): GGUF RecursionError on deeply
nested arrays; prepare() ok_to_send while over budget; contentless summary
shells counted as summarised; kept verbatim turns popped for a lossy summary;
size-cap filter using the rounded GB display value; gate allowing unknown
action kinds; context-hint crash on inf / True accepted as 1.
"""

from __future__ import annotations

import dataclasses
import itertools
import random
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from ultron_workers.computer_use import (
    ACTION_KINDS,
    CATEGORIES,
    MUTATING_KINDS,
    SENSITIVE_CATEGORIES,
    Action,
    ComputerUseError,
    ComputerUseSession,
    PolicyGate,
    ScreenFrame,
    parse_action,
    to_pixels,
)
from ultron_workers.context_manager import (
    ContextManager,
    build_carryover,
    estimate_tokens,
    extractive_summary,
)
from ultron_workers.emergencies import (
    CATALOGUE,
    CircuitBreaker,
    DecisionKind,
    HealthSignals,
    evaluate,
)
from ultron_workers.model_discovery import (
    GgufInfo,
    LocalModel,
    ModelSwitcher,
    Requirements,
    _context_hint,
    _loopback_ok,
    classify,
    merge_models,
    parse_gguf_bytes,
    parse_ollama_tags,
    parse_openai_models,
    probe_local_servers,
    scan_disk_models,
    select_models,
    verify_model_load,
)

SEED = 20261226


def _rng(offset: int) -> random.Random:
    return random.Random(SEED + offset)


# ===========================================================================
# Context manager invariants (C0-C9)
# ===========================================================================

class EstimateTokenMathTests(unittest.TestCase):
    """C0: estimate_tokens is the synapse rule, monotone, with bounded error."""

    def test_exhaustive_lengths(self):
        for n in range(0, 5000):
            got = estimate_tokens("x" * n)
            want = 0 if n == 0 else max(1, (n + 3) // 4)
            self.assertEqual(got, want, f"len={n}")
            if n:
                self.assertTrue(0 <= got * 4 - n <= 3, f"len={n} tok={got}")

    def test_monotone_in_length(self):
        prev = 0
        for n in range(0, 2000):
            cur = estimate_tokens("y" * n)
            self.assertGreaterEqual(cur, prev)
            prev = cur


class ConstructorValidationTests(unittest.TestCase):
    """C0b: invalid budgets are rejected, usable formula is exact."""

    def test_negative_context_rejected(self):
        with self.assertRaises(ValueError):
            ContextManager(-1)

    def test_ratio_bounds(self):
        for bad in (-0.1, 1.0, 1.5):
            with self.assertRaises(ValueError, msg=f"ratio={bad}"):
                ContextManager(8192, output_reserve_ratio=bad)

    def test_usable_formula(self):
        for ctx in (0, 1, 3, 8192, 10 ** 6):
            for ratio in (0.0, 0.2, 0.5, 0.99):
                cm = ContextManager(ctx, output_reserve_ratio=ratio)
                want = 0 if ctx == 0 else int(ctx * (1.0 - ratio))
                self.assertEqual(cm.usable_tokens, want, f"ctx={ctx} ratio={ratio}")

    def test_needs_compaction_unknown_context(self):
        self.assertTrue(ContextManager(0).needs_compaction())


def _rand_conv(rng: random.Random):
    """(protected_specs, episodic_contents). Lengths straddle every boundary."""
    prot = []
    for _ in range(rng.randrange(0, 4)):
        n = rng.choice([0, 1, 4, 5, 40, 300, 4000])
        style = rng.randrange(3)
        content = ("p" * n) if style == 0 else (" ".join(["word"] * (n // 5 + 1))) if style == 1 else ("p" * n + " tail")
        kind = rng.choice(["system", "goal", "instruction", "episodic"])
        prot.append((kind, content, kind == "episodic"))  # last: pinned flag
    epis = []
    for _ in range(rng.randrange(0, 8)):
        n = rng.choice([0, 1, 3, 4, 50, 148, 394, 900, 3000])
        epis.append("m" * n if rng.random() < 0.7 else " ".join(["turn"] * (n // 5 + 1)))
    return prot, epis


def _build(cm: ContextManager, prot, epis) -> None:
    for kind, content, pinned in prot:
        cm.add("system" if pinned else kind, content, kind=kind, protected=pinned)
    for content in epis:
        cm.add("user", content, kind="episodic")


def _budget_left(cm: ContextManager) -> int:
    prot_tok = sum(m.tokens for m in cm.messages if m.is_protected)
    return cm.usable_tokens - prot_tok


class PrepareInvariantTests(unittest.TestCase):
    """C2-C7: soundness, conservation, protected preservation, order,
    kept-suffix maximality + monotonicity, no state mutation."""

    CTXS = [1, 3, 10, 50, 100, 500, 2000, 8192, 100000]

    def test_fuzz_invariants(self):
        rng = _rng(1)
        for trial in range(3000):
            prot, epis = _rand_conv(rng)
            prot_contents = [c for _, c, _ in prot]
            prev_kept = -1
            for ctx in self.CTXS:
                cm = ContextManager(ctx)
                _build(cm, prot, epis)
                before = cm.messages
                p = cm.prepare()
                tag = f"trial={trial} ctx={ctx} prot={[len(c) for c in prot_contents]} epis={[len(c) for c in epis]}"
                # C7b: prepare is pure (no mutation, repeatable).
                self.assertEqual(cm.messages, before, tag)
                self.assertEqual(cm.prepare(), p, tag)
                # C2: budget soundness — ok_to_send implies within usable budget.
                if p.emergency is None:
                    self.assertTrue(p.ok_to_send, tag)
                    self.assertLessEqual(p.estimated_tokens, p.usable_tokens, tag)
                else:
                    self.assertFalse(p.ok_to_send, tag)
                # estimated_tokens is exactly the sum over sent messages.
                self.assertEqual(p.estimated_tokens, sum(m.tokens for m in p.messages), tag)
                # C4: protected preserved verbatim, in order, always.
                sent_prot = [m.content for m in p.messages if m.is_protected and m.kind != "summary"]
                # summary messages are system/kind=summary, never protected-flagged:
                expect_prot = [c for (_, c, _) in prot]
                self.assertEqual(sent_prot, expect_prot, tag)
                if p.emergency is not None and p.emergency.kind == "protected_overflow":
                    self.assertEqual([m.content for m in p.messages], expect_prot, tag)
                    continue
                if p.emergency is not None:
                    continue
                kept = [m for m in p.messages if m.kind == "episodic" and not m.is_protected]
                # C3: conservation — every episodic turn accounted exactly once.
                self.assertEqual(len(kept) + p.summarised_count + p.dropped_count, len(epis), tag)
                summary_msgs = [m for m in p.messages if m.kind == "summary"]
                self.assertLessEqual(len(summary_msgs), 1, tag)
                if p.summarised_count:
                    self.assertEqual(len(summary_msgs), 1, tag)
                    self.assertTrue(summary_msgs[0].content.strip(), f"empty summary counted {tag}")
                    self.assertTrue(any(a.startswith("summarised:") for a in p.actions), tag)
                else:
                    self.assertEqual(len(summary_msgs), 0, tag)
                # C6: structure — protected (orig order) + [summary] + kept suffix (orig order).
                self.assertEqual([m.content for m in kept], epis[len(epis) - len(kept):] if kept else [], tag)
                # C7a: kept count monotone non-decreasing in context size.
                self.assertGreaterEqual(len(kept), prev_kept, tag)
                prev_kept = len(kept)
                # C7c: suffix maximality — kept is the longest suffix fitting budget_left.
                if len(kept) < len(epis):
                    nxt = estimate_tokens(epis[len(epis) - len(kept) - 1])
                    self.assertGreater(sum(m.tokens for m in kept) + nxt, _budget_left(cm), tag)

    def test_unknown_context_never_ok(self):
        cm = ContextManager(0)
        cm.add("system", "rules", kind="system")
        cm.add("user", "hello", kind="episodic")
        p = cm.prepare()
        self.assertFalse(p.ok_to_send)
        self.assertEqual(p.emergency.kind, "context_unknown")
        self.assertEqual(p.usable_tokens, 0)

    def test_protected_overflow_shape(self):
        cm = ContextManager(10)  # usable 8
        cm.add("system", "x" * 400, kind="system")
        cm.add("user", "hello", kind="episodic")
        p = cm.prepare()
        self.assertEqual(p.emergency.kind, "protected_overflow")
        self.assertEqual([m.content for m in p.messages], ["x" * 400])
        self.assertFalse(p.ok_to_send)

    def test_failing_summariser_equals_fallback(self):
        # Metamorphic: summariser that raises / returns empty == no summariser.
        prot, epis = _rand_conv(_rng(99))
        base_cm = ContextManager(200)
        _build(base_cm, prot, epis)
        base = base_cm.prepare()

        def boom(_text):
            raise RuntimeError("nope")

        for summariser in (boom, lambda _t: "", lambda _t: "   "):
            cm = ContextManager(200, summariser=summariser)
            _build(cm, prot, epis)
            self.assertEqual(cm.prepare(), base)


class ExtractiveSummaryMathTests(unittest.TestCase):
    """C1: no invented content, suffix property, completeness, determinism."""

    PREFIX = "[earlier context, extractive summary] "

    def test_fuzz(self):
        rng = _rng(2)
        for trial in range(1500):
            texts = []
            for _ in range(rng.randrange(0, 6)):
                n = rng.choice([0, 3, 50, 240, 241, 600])
                texts.append((" ".join(["w"] * (n // 2 + 1))) if rng.random() < 0.5 else ("x" * n))
            cap = rng.choice([0, 1, 50, 240, 1200, 100000])
            out = extractive_summary(texts, max_chars=cap)
            out2 = extractive_summary(texts, max_chars=cap)
            self.assertEqual(out, out2, f"trial={trial} nondeterministic")
            cleans = [" ".join(str(t).split()) for t in texts]
            blocks_in = [c[:240] for c in cleans if c]
            if not blocks_in:
                self.assertEqual(out, "", f"trial={trial}")
                continue
            self.assertTrue(out.startswith(self.PREFIX), f"trial={trial}: {out[:50]!r}")
            body = out[len(self.PREFIX):]
            got = body.split(" | ") if body else []
            # suffix property: got == last k input blocks, original order.
            k = len(got)
            self.assertEqual(got, blocks_in[len(blocks_in) - k:], f"trial={trial} cap={cap} got={got!r} in={blocks_in!r}")
            # completeness: if everything fits the cap, everything is kept.
            total_cost = sum(len(b) + 1 for b in blocks_in)
            if total_cost <= cap:
                self.assertEqual(k, len(blocks_in), f"trial={trial} completeness cap={cap}")

    def test_block_truncation_at_240(self):
        out = extractive_summary(["z" * 1000], max_chars=100000)
        self.assertEqual(out, self.PREFIX + "z" * 240)


class CarryoverMathTests(unittest.TestCase):
    """C8: build_carryover budget bound (differential), suffix property,
    monotonicity for known contexts, unknown-context equivalence."""

    HEADING = "[HEAD]\n"

    def _bound(self, ctx, ratio=0.20):
        budget = int(ctx * (1.0 - ratio) * 4 * 0.9) if ctx > 0 else 8000
        return len(self.HEADING) + max(256, budget - len(self.HEADING))

    def test_fuzz(self):
        rng = _rng(3)
        for trial in range(2000):
            turns = []
            for _ in range(rng.randrange(0, 8)):
                turns.append(rng.choice(["", "  ", "a" * rng.choice([1, 10, 300, 5000]), "hello world"]))
            clean = [t.strip() for t in turns if t.strip()]
            prev_len = -1
            for ctx in [1, 10, 100, 1000, 4096, 8192, 131072]:
                out = build_carryover(turns, ctx, heading=self.HEADING)
                tag = f"trial={trial} ctx={ctx} lens={[len(t) for t in turns]}"
                if not clean:
                    self.assertEqual(out, "", tag)
                    continue
                self.assertTrue(out.startswith(self.HEADING), tag)
                self.assertLessEqual(len(out), self._bound(ctx), tag)
                body = out[len(self.HEADING):]
                lines = body.split("\n") if body else []
                # suffix property (newest line may be tail-truncated only if alone).
                if lines and lines[-1] != clean[-1]:
                    self.assertEqual(len(lines), 1, tag)
                    self.assertTrue(clean[-1].endswith(lines[-1]), tag)
                    self.assertLess(len(lines[-1]), len(clean[-1]), tag)
                else:
                    self.assertEqual(lines, clean[len(clean) - len(lines):], tag)
                # monotonicity in known context.
                self.assertGreaterEqual(len(out), prev_len, tag)
                prev_len = len(out)
            # unknown-context equivalence: every ctx <= 0 behaves identically.
            outs = {build_carryover(turns, c, heading=self.HEADING) for c in (-100, -1, 0)}
            self.assertEqual(len(outs), 1, f"trial={trial} unknown equivalence")

    def test_custom_ratio_bound(self):
        out = build_carryover(["x" * 100] * 50, 4096, output_reserve_ratio=0.5, heading=self.HEADING)
        self.assertLessEqual(len(out), self._bound(4096, ratio=0.5))


class HandoffPartitionTests(unittest.TestCase):
    """C9: handoff partitions episodic turns; goal is protected verbatim."""

    def test_fuzz(self):
        rng = _rng(4)
        for trial in range(1000):
            prot, epis = _rand_conv(rng)
            cm = ContextManager(rng.choice([0, 100, 8192]))
            _build(cm, prot, epis)
            h = cm.handoff()
            tag = f"trial={trial}"
            self.assertEqual(h["goal"], "\n".join(c for _, c, _ in prot), tag)
            n = len(epis)
            older_len = max(1, n // 2) if n else 0
            older = epis[:older_len]
            self.assertEqual(h["recent_turns"], epis[older_len:], tag)
            self.assertEqual(h["progress_summary"],
                             extractive_summary(older) if older else "", tag)
            self.assertEqual(h["message_count"], len(prot) + n, tag)


# ===========================================================================
# Emergencies invariants (E1-E4)
# ===========================================================================

def _ref_ladder_kind(s: HealthSignals, loop_threshold: int, failure_limit: int) -> str:
    """Reference ladder transcribed from evaluate()'s documented precedence."""
    if s.user_interrupted:
        return "safe_stop"
    if s.repeated_actions >= loop_threshold:
        return "pause_and_ask_user"
    if s.consecutive_failures >= failure_limit:
        return "safe_stop"
    if s.protected_overflow or s.context_ratio >= 1.0:
        return "split_task"
    if not s.context_known:
        return "pause_and_ask_user"
    if s.context_ratio >= 0.8:
        return "compact_context"
    if s.side_effect_unknown:
        return "pause_and_ask_user"
    if s.permission_denied:
        return "pause_and_ask_user"
    if not s.modality_ok:
        return "pause_and_ask_user"
    if not s.model_alive or not s.model_responsive:
        return "restart_model"
    if s.consecutive_failures >= 2:
        return "restart_model"
    if s.free_disk_gb < 1.0:
        return "pause_and_ask_user"
    if s.free_ram_gb < 0.5:
        return "pause_and_ask_user"
    return "continue"


class EmergencyLadderTests(unittest.TestCase):
    """E1: evaluate() matches the documented precedence over the whole grid;
    every cited emergency id exists in the catalogue."""

    def test_exhaustive_grid(self):
        bool_fields = ["user_interrupted", "protected_overflow", "context_known",
                       "side_effect_unknown", "permission_denied", "modality_ok",
                       "model_alive", "model_responsive"]
        catalogue_ids = {s.emergency_id for s in CATALOGUE}
        checked = 0
        for bools in itertools.product([False, True], repeat=8):
            base = dict(zip(bool_fields, bools, strict=False))
            for repeated, failures, ratio, disk, ram in itertools.product(
                    [0, 3], [0, 2, 3], [0.0, 0.8, 1.0], [0.5, 1.0], [0.4, 0.5]):
                s = HealthSignals(repeated_actions=repeated, consecutive_failures=failures,
                                  context_ratio=ratio, free_disk_gb=disk, free_ram_gb=ram, **base)
                d = evaluate(s)
                self.assertEqual(d.kind.value, _ref_ladder_kind(s, 3, 3), f"signals={s}")
                self.assertTrue(set(d.emergency_ids) <= catalogue_ids, f"unknown ids {d.emergency_ids}")
                checked += 1
        self.assertEqual(checked, 256 * 72)

    def test_threshold_boundaries(self):
        cases = [
            (HealthSignals(repeated_actions=2), "continue"),          # below loop_threshold=3
            (HealthSignals(repeated_actions=3), "pause_and_ask_user"),
            (HealthSignals(consecutive_failures=1), "continue"),
            (HealthSignals(consecutive_failures=2), "restart_model"),  # below breaker, >=2 restart
            (HealthSignals(consecutive_failures=3), "safe_stop"),
            (HealthSignals(context_ratio=0.79), "continue"),
            (HealthSignals(context_ratio=0.8), "compact_context"),
            (HealthSignals(context_ratio=0.99), "compact_context"),
            (HealthSignals(context_ratio=1.0), "split_task"),
            (HealthSignals(free_disk_gb=1.0), "continue"),
            (HealthSignals(free_disk_gb=0.99), "pause_and_ask_user"),
            (HealthSignals(free_ram_gb=0.5), "continue"),
            (HealthSignals(free_ram_gb=0.49), "pause_and_ask_user"),
        ]
        for signals, want in cases:
            self.assertEqual(evaluate(signals).kind.value, want, f"{signals}")

    def test_parametrised_thresholds(self):
        rng = _rng(5)
        for _ in range(4000):
            lt = rng.choice([1, 2, 3, 5])
            fl = rng.choice([1, 2, 3, 5])
            s = HealthSignals(
                user_interrupted=rng.random() < 0.3,
                repeated_actions=rng.randrange(0, 7),
                consecutive_failures=rng.randrange(0, 7),
                protected_overflow=rng.random() < 0.3,
                context_known=rng.random() < 0.7,
                context_ratio=rng.choice([0.0, 0.5, 0.8, 1.0, 2.0]),
                side_effect_unknown=rng.random() < 0.3,
                permission_denied=rng.random() < 0.3,
                modality_ok=rng.random() < 0.7,
                model_alive=rng.random() < 0.7,
                model_responsive=rng.random() < 0.7,
                free_disk_gb=rng.choice([0.0, 0.5, 1.0, 9.0]),
                free_ram_gb=rng.choice([0.0, 0.4, 0.5, 9.0]),
            )
            self.assertEqual(evaluate(s, loop_threshold=lt, failure_limit=fl).kind.value,
                             _ref_ladder_kind(s, lt, fl), f"{s} lt={lt} fl={fl}")

    def test_safety_spot_invariants(self):
        """E2: independent of the reference — interrupt always stops safely,
        nominal always continues, protected overflow always splits."""
        rng = _rng(6)
        for _ in range(2000):
            s = HealthSignals(
                user_interrupted=True, repeated_actions=rng.randrange(0, 9),
                consecutive_failures=rng.randrange(0, 9), protected_overflow=rng.random() < 0.5,
                context_known=rng.random() < 0.5, context_ratio=rng.random() * 2,
                side_effect_unknown=rng.random() < 0.5, permission_denied=rng.random() < 0.5,
                modality_ok=rng.random() < 0.5, model_alive=rng.random() < 0.5,
                model_responsive=rng.random() < 0.5, free_disk_gb=rng.random() * 2,
                free_ram_gb=rng.random() * 2)
            self.assertEqual(evaluate(s).kind, DecisionKind.SAFE_STOP)
        self.assertEqual(evaluate(HealthSignals()).kind, DecisionKind.CONTINUE)
        self.assertEqual(evaluate(HealthSignals(protected_overflow=True)).kind, DecisionKind.SPLIT_TASK)
        self.assertEqual(evaluate(HealthSignals(context_ratio=1.0)).kind, DecisionKind.SPLIT_TASK)


class CatalogueTests(unittest.TestCase):
    """E3: catalogue is well-formed (unique ids, no empty fields)."""

    def test_catalogue_shape(self):
        ids = [s.emergency_id for s in CATALOGUE]
        self.assertEqual(len(ids), len(set(ids)), "duplicate emergency ids")
        self.assertGreaterEqual(len(ids), 20)
        for spec in CATALOGUE:
            for f in dataclasses.fields(spec):
                value = getattr(spec, f.name)
                self.assertIsInstance(value, str, f"{spec.emergency_id}.{f.name}")
                self.assertTrue(value.strip(), f"{spec.emergency_id}.{f.name} empty")


class CircuitBreakerMathTests(unittest.TestCase):
    """E4: exhaustive event sequences vs a reference counter machine."""

    def test_exhaustive_sequences(self):
        for limit in (1, 3):
            for length in range(0, 9):
                for seq in itertools.product("FSR", repeat=length):
                    br = CircuitBreaker(limit)
                    ref = 0
                    for op in seq:
                        if op == "F":
                            self.assertEqual(br.record_failure(), ref + 1 >= limit, f"{seq} limit={limit}")
                            ref += 1
                        elif op == "S":
                            br.record_success()
                            ref = 0
                        else:
                            br.reset()
                            ref = 0
                        self.assertEqual(br.consecutive_failures, ref, f"{seq} limit={limit}")
                        self.assertEqual(br.tripped, ref >= limit, f"{seq} limit={limit}")
                        self.assertEqual(br.allow_attempt(), ref < limit, f"{seq} limit={limit}")

    def test_limit_validation(self):
        with self.assertRaises(ValueError):
            CircuitBreaker(0)


# ===========================================================================
# Computer-use invariants (U1-U6)
# ===========================================================================

def _ref_verdict(kind: str, category: str, mode: str, keys) -> str:
    """Reference gate transcribed from PolicyGate's documented contract."""
    if kind not in ACTION_KINDS:
        return "block"
    if kind not in MUTATING_KINDS:
        return "allow"
    if mode == "read_only":
        return "block"
    sensitive = category in SENSITIVE_CATEGORIES or bool(
        {k.casefold() for k in keys} & {"delete", "backspace"})
    return "review" if sensitive else "allow"


class GateTruthTableTests(unittest.TestCase):
    """U1: exhaustive truth table; U2: danger monotonicity; U3: mode validation."""

    KEY_VARIANTS = [(), ("a",), ("Delete",), ("BACKSPACE",), ("shift", "delete"), ("ctrl", "s")]

    def test_exhaustive(self):
        for kind, category, mode, keys in itertools.product(
                sorted(ACTION_KINDS) + ["bogus", ""], sorted(CATEGORIES),
                ["read_only", "supervised"], self.KEY_VARIANTS):
            action = Action(kind=kind, category=category, keys=tuple(keys))
            got = PolicyGate(mode).decide(action).verdict
            self.assertEqual(got, _ref_verdict(kind, category, mode, keys),
                             f"kind={kind} cat={category} mode={mode} keys={keys}")

    def test_danger_monotonicity(self):
        rank = {"allow": 0, "review": 1, "block": 2}
        for kind in MUTATING_KINDS:
            for mode in ("read_only", "supervised"):
                gate = PolicyGate(mode)
                base = rank[gate.decide(Action(kind=kind, category="general", keys=("a",))).verdict]
                sens = rank[gate.decide(Action(kind=kind, category="delete", keys=("a",))).verdict]
                delkey = rank[gate.decide(Action(kind=kind, category="general", keys=("Delete",))).verdict]
                self.assertLessEqual(base, sens, f"{kind} {mode} sensitive-cat")
                self.assertLessEqual(base, delkey, f"{kind} {mode} delete-key")

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ComputerUseError):
            PolicyGate("yolo")


VALID_TEMPLATES = [
    {"type": "click", "x": 0, "y": 1000},
    {"type": "move", "x": 500, "y": 250},
    {"type": "type", "text": "hello"},
    {"type": "key", "keys": ["a"]},
    {"type": "scroll", "dx": 0, "dy": -100},
    {"type": "wait"},
    {"type": "done"},
]


def _action_within_spec(a: Action) -> bool:
    """Independent bounds validator mirroring parse_action's documented limits."""
    if a.kind not in ACTION_KINDS or a.category not in CATEGORIES:
        return False
    if a.kind in {"click", "move"}:
        if not (isinstance(a.x, int) and not isinstance(a.x, bool) and 0 <= a.x <= 1000):
            return False
        if not (isinstance(a.y, int) and not isinstance(a.y, bool) and 0 <= a.y <= 1000):
            return False
    if a.kind == "type" and not (isinstance(a.text, str) and 1 <= len(a.text) <= 2000):
        return False
    if a.kind == "key":
        if not (1 <= len(a.keys) <= 4 and all(k.strip() and len(k.strip()) <= 32 for k in a.keys)):
            return False
    if a.kind == "scroll":
        if not (-1000 <= a.dx <= 1000 and -1000 <= a.dy <= 1000 and (a.dx or a.dy)):
            return False
    if a.kind == "wait" and not (0 <= a.duration_ms <= 5000):
        return False
    return True


class ParseActionFuzzTests(unittest.TestCase):
    """U4: fuzzed raw actions either raise ComputerUseError or are in-spec;
    unknown fields always raise; booleans never pass as integers."""

    POOL = [None, True, False, 0, -1, 1000, 1001, 1.5, "x", "", [], ["a"], ["Delete"], {}, 100000]

    def test_mutation_fuzz(self):
        rng = _rng(7)
        for trial in range(4000):
            raw = dict(rng.choice(VALID_TEMPLATES))
            for _ in range(rng.randrange(0, 4)):
                op = rng.random()
                if op < 0.4 and raw:
                    raw.pop(rng.choice(list(raw)), None)
                elif op < 0.8:
                    raw[rng.choice(["x", "y", "text", "keys", "dx", "dy", "duration_ms",
                                    "category", "type", "reason"])] = rng.choice(self.POOL)
                else:
                    raw[rng.choice(["evil", "zzz", "extra"])] = rng.choice(self.POOL)
            try:
                action = parse_action(raw)
            except ComputerUseError:
                continue
            except Exception as exc:  # wrong exception types are bugs too
                self.fail(f"trial={trial} raw={raw!r} raised {type(exc).__name__}: {exc}")
            self.assertTrue(_action_within_spec(action), f"trial={trial} raw={raw!r} -> {action!r}")

    def test_unknown_field_always_rejected(self):
        for template in VALID_TEMPLATES:
            raw = dict(template, evil=1)
            with self.assertRaises(ComputerUseError, msg=f"{raw}"):
                parse_action(raw)

    def test_bool_never_int(self):
        bad = [
            {"type": "click", "x": True, "y": 1},
            {"type": "click", "x": 1, "y": False},
            {"type": "scroll", "dx": True, "dy": 1},
            {"type": "wait", "duration_ms": True},
        ]
        for raw in bad:
            with self.assertRaises(ComputerUseError, msg=f"{raw}"):
                parse_action(raw)

    def test_boundary_table(self):
        for x, ok in [(-1, False), (0, True), (1000, True), (1001, False)]:
            raw = {"type": "click", "x": x, "y": 0}
            if ok:
                self.assertEqual(parse_action(raw).x, x)
            else:
                with self.assertRaises(ComputerUseError):
                    parse_action(raw)


class PixelMathTests(unittest.TestCase):
    """U5: to_pixels is bounded, monotone, and exact at the endpoints."""

    def test_exhaustive(self):
        for width in [1, 2, 3, 10, 999, 1000, 1920, 3333]:
            prev = -1
            for x in range(0, 1001):
                px, py = to_pixels(Action(kind="click", x=x, y=1000 - x), width, width)
                self.assertTrue(0 <= px <= width - 1, f"w={width} x={x} px={px}")
                self.assertTrue(0 <= py <= width - 1, f"w={width} x={x} py={py}")
                self.assertGreaterEqual(px, prev, f"w={width} x={x} monotonicity")
                prev = px
            self.assertEqual(to_pixels(Action(kind="click", x=0, y=0), width, width), (0, 0))
            self.assertEqual(to_pixels(Action(kind="click", x=1000, y=1000), width, width),
                             (width - 1, width - 1))

    def test_invalid_inputs_raise(self):
        with self.assertRaises(ComputerUseError):
            to_pixels(Action(kind="click", x=1, y=1), 0, 100)
        with self.assertRaises(ComputerUseError):
            to_pixels(Action(kind="wait"), 100, 100)


class _FakeScreen:
    def __init__(self, fail=False):
        self.fail = fail

    def capture(self):
        if self.fail:
            raise RuntimeError("screen dead")
        return ScreenFrame(b"frame-bytes", 100, 100, 0)


class _ScriptModel:
    def __init__(self, script):
        self.script = list(script)

    def propose(self, frame, goal, history):
        if not self.script:
            return {"type": "done"}
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _RecExecutor:
    def __init__(self, fail_at=None):
        self.calls = []
        self.fail_at = fail_at

    def execute(self, action, width, height):
        if self.fail_at is not None and len(self.calls) == self.fail_at:
            raise RuntimeError("executor died")
        self.calls.append(action)


def _raising_approver(action, reason):
    raise RuntimeError("approver died")


class SessionInvariantTests(unittest.TestCase):
    """U6: sessions terminate within fuel; executor only sees gate-allowed
    actions; audit is contiguous; history == executed actions."""

    OUTCOMES = {"completed", "blocked", "step_limit", "interrupted",
                "screen_failed", "model_failed", "invalid_action", "execution_failed"}

    def _assert_invariants(self, result, executor, mode, approver_result, max_steps):
        self.assertIn(result.outcome, self.OUTCOMES)
        self.assertLessEqual(result.steps, max_steps)
        self.assertEqual(result.steps, len(result.history))
        self.assertEqual(len(executor.calls), len(result.history))
        self.assertEqual([c.kind for c in executor.calls], [h["kind"] for h in result.history])
        audit_steps = [a["step"] for a in result.audit]
        self.assertEqual(audit_steps, list(range(1, len(audit_steps) + 1)))
        self.assertIn(len(result.audit) - result.steps, (0, 1))
        for action in executor.calls:
            self.assertEqual(PolicyGate(mode).decide(action).verdict == "block", False,
                             f"blocked action executed: {action}")
            if mode == "read_only":
                self.assertNotIn(action.kind, MUTATING_KINDS)
            sensitive = action.category in SENSITIVE_CATEGORIES or bool(
                {k.casefold() for k in action.keys} & {"delete", "backspace"})
            if sensitive:
                self.assertTrue(approver_result, f"sensitive executed without approval: {action}")

    def _run(self, script, *, mode="read_only", approver=None, max_steps=5, fail_at=None,
             screen_fail=False, interrupt=False):
        executor = _RecExecutor(fail_at=fail_at)
        event = threading.Event()
        if interrupt:
            event.set()
        approver_result = None
        session_gate = PolicyGate(mode, approver=approver)
        session = ComputerUseSession(
            screen=_FakeScreen(fail=screen_fail), model=_ScriptModel(script),
            executor=executor, gate=session_gate, interrupt=event, max_steps=max_steps)
        result = session.run("do the thing")
        return result, executor, approver_result

    def test_scenarios(self):
        done = {"type": "done"}
        wait = {"type": "wait", "duration_ms": 1}
        click = {"type": "click", "x": 10, "y": 10}
        sens_click = {"type": "click", "x": 10, "y": 10, "category": "delete"}
        cases = [
            # (script, kwargs, outcome, approver_result)
            ([done], {}, "completed", None),
            ([wait, wait, done], {}, "completed", None),
            ([wait] * 10, {"max_steps": 3}, "step_limit", None),
            ([{"type": "bogus"}], {}, "invalid_action", None),
            ([RuntimeError("model down")], {}, "model_failed", None),
            ([done], {"screen_fail": True}, "screen_failed", None),
            ([click, done], {}, "blocked", None),  # read_only blocks mutation
            ([sens_click, done], {"mode": "supervised"}, "blocked", None),
            ([sens_click, done], {"mode": "supervised", "approver": lambda a, r: False}, "blocked", False),
            ([sens_click, done], {"mode": "supervised", "approver": lambda a, r: True}, "completed", True),
            ([sens_click, done], {"mode": "supervised", "approver": _raising_approver}, "blocked", False),
            ([done], {"interrupt": True}, "interrupted", None),
            ([wait, done], {"fail_at": 0}, "execution_failed", None),
            ([{"type": "key", "keys": ["Delete"]}, done],
             {"mode": "supervised", "approver": lambda a, r: True}, "completed", True),
        ]
        for script, kwargs, outcome, approver_result in cases:
            result, executor, _ = self._run(script, **kwargs)
            self.assertEqual(result.outcome, outcome, f"script={script} kwargs={kwargs}")
            self._assert_invariants(result, executor, kwargs.get("mode", "read_only"),
                                    approver_result, kwargs.get("max_steps", 5))

    def test_random_sessions(self):
        rng = _rng(8)
        for _trial in range(300):
            script = []
            for _ in range(rng.randrange(0, 7)):
                script.append(rng.choice(VALID_TEMPLATES + [{"type": "bogus"}, {"x": 1}]))
            mode = rng.choice(["read_only", "supervised"])
            approver = None
            approver_result = None
            if mode == "supervised" and rng.random() < 0.7:
                approver_result = rng.random() < 0.5

                def approver(a, r, v=approver_result):
                    return v
            max_steps = rng.randrange(1, 9)
            result, executor, _ = self._run(script, mode=mode, approver=approver, max_steps=max_steps)
            self._assert_invariants(result, executor, mode, approver_result, max_steps)

    def test_goal_and_budget_validation(self):
        session = ComputerUseSession(screen=_FakeScreen(), model=_ScriptModel([]),
                                     executor=_RecExecutor())
        for bad_goal in ("", "   ", None, 42):
            with self.assertRaises(ComputerUseError, msg=f"goal={bad_goal!r}"):
                session.run(bad_goal)
        for bad_steps in (0, 51, True, 1.5):
            with self.assertRaises(ComputerUseError, msg=f"max_steps={bad_steps!r}"):
                ComputerUseSession(screen=_FakeScreen(), model=_ScriptModel([]),
                                   executor=_RecExecutor(), max_steps=bad_steps)


# ===========================================================================
# Model discovery invariants (M1-M12)
# ===========================================================================

def _gguf_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _gguf_kv(key: str, vtype: int, payload: bytes) -> bytes:
    return _gguf_str(key) + struct.pack("<I", vtype) + payload


def _gguf_blob(kvs, kv_count=None) -> bytes:
    count = len(kvs) if kv_count is None else kv_count
    return b"GGUF" + struct.pack("<IQQ", 3, 0, count) + b"".join(kvs)


_FIXED_PAYLOADS = [
    (0, "<B", 7), (1, "<b", -3), (2, "<H", 60000), (3, "<h", -30000),
    (4, "<I", 4000000000), (5, "<i", -2000000000), (6, "<f", 0.5),
    (7, "<B", 1), (10, "<Q", 2 ** 63), (11, "<q", -(2 ** 62)), (12, "<d", -1.25),
]


class GgufMathTests(unittest.TestCase):
    """M1: encode->parse differential + permutation metamorphism.
    M2: every prefix parses without raising; ok implies fields are the full ones.
    M3: deep nesting and garbage never crash (regression: RecursionError)."""

    def test_encode_parse_differential_and_permutation(self):
        rng = _rng(9)
        for trial in range(600):
            arch = rng.choice(["llama", "qwen3", "falcon"])
            ctx_key = f"{arch}.context_length"
            ctx_val = rng.choice([512, 4096, 32768, 131072, 2 ** 32])
            name_val = rng.choice(["tiny-2b", "café-モデル-8b", "n" * 300, ""])
            arch_val = rng.choice(["llama", "a" * 200, ""])
            kvs = [
                _gguf_kv("general.name", 8, _gguf_str(name_val)),
                _gguf_kv("general.architecture", 8, _gguf_str(arch_val)),
                _gguf_kv(ctx_key, 10, struct.pack("<Q", ctx_val)),
            ]
            for i in range(rng.randrange(0, 6)):
                vtype, fmt, val = rng.choice(_FIXED_PAYLOADS)
                kvs.append(_gguf_kv(f"filler.{i}", vtype, struct.pack(fmt, val)))
            if rng.random() < 0.5:  # array of u32
                arr = struct.pack("<IQ", 4, 3) + b"".join(struct.pack("<I", v) for v in (1, 2, 3))
                kvs.append(_gguf_kv("filler.arr", 9, arr))
            if rng.random() < 0.5:  # array of strings
                arr = struct.pack("<IQ", 8, 2) + _gguf_str("aa") + _gguf_str("bb")
                kvs.append(_gguf_kv("filler.arrs", 9, arr))
            want = GgufInfo(name=name_val[:160], architecture=arch_val[:80],
                            context_tokens=ctx_val, metadata_ok=True)
            blob = _gguf_blob(kvs)
            self.assertEqual(parse_gguf_bytes(blob), want, f"trial={trial}")
            shuffled = list(kvs)
            rng.shuffle(shuffled)
            self.assertEqual(parse_gguf_bytes(_gguf_blob(shuffled)), want, f"trial={trial} permuted")
            garbage = bytes(rng.randrange(256) for _ in range(50))
            self.assertEqual(parse_gguf_bytes(blob + garbage), want, f"trial={trial} trailing")

    def test_every_prefix_never_raises(self):
        blob = _gguf_blob([
            _gguf_kv("general.name", 8, _gguf_str("prefix-model")),
            _gguf_kv("llama.context_length", 10, struct.pack("<Q", 8192)),
            _gguf_kv("filler.arr", 9, struct.pack("<IQ", 4, 3) + b"\x01\x00\x00\x00" * 3),
        ])
        full = parse_gguf_bytes(blob)
        self.assertTrue(full.metadata_ok)
        for n in range(len(blob) + 1):
            r = parse_gguf_bytes(blob[:n])
            if r is None:
                continue
            self.assertGreaterEqual(r.context_tokens, 0, f"prefix={n}")
            self.assertLessEqual(len(r.name), 160, f"prefix={n}")
            self.assertLessEqual(len(r.architecture), 80, f"prefix={n}")
            if r.metadata_ok:
                self.assertEqual(r, full, f"prefix={n} ok but fields differ")

    def test_deep_nesting_regression(self):
        def nested(depth):
            blob = b"GGUF" + struct.pack("<IQQ", 3, 0, 1)
            blob += _gguf_str("x") + struct.pack("<I", 9)
            for _ in range(depth):
                blob += struct.pack("<IQ", 9, 1)
            return blob + struct.pack("<IQ", 0, 1) + b"\x07"

        deep = parse_gguf_bytes(nested(5000))
        self.assertIsNotNone(deep)
        self.assertFalse(deep.metadata_ok)
        shallow = parse_gguf_bytes(nested(10))
        self.assertTrue(shallow.metadata_ok)

    def test_random_garbage_never_raises(self):
        rng = _rng(10)
        for _ in range(8000):
            data = b"GGUF" + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 300)))
            r = parse_gguf_bytes(data)
            if r is not None:
                self.assertGreaterEqual(r.context_tokens, 0)
                self.assertLessEqual(len(r.name), 160)
                self.assertLessEqual(len(r.architecture), 80)

    def test_huge_kv_count_is_clamped_and_fail_soft(self):
        blob = _gguf_blob([_gguf_kv("general.name", 8, _gguf_str("m"))], kv_count=10 ** 9)
        r = parse_gguf_bytes(blob)
        self.assertIsNotNone(r)
        self.assertFalse(r.metadata_ok)

    def test_context_value_rules(self):
        neg = _gguf_blob([_gguf_kv("llama.context_length", 5, struct.pack("<i", -5))])
        r = parse_gguf_bytes(neg)
        self.assertTrue(r.metadata_ok)
        self.assertEqual(r.context_tokens, 0)
        dup = _gguf_blob([
            _gguf_kv("a.context_length", 4, struct.pack("<I", 100)),
            _gguf_kv("b.context_length", 4, struct.pack("<I", 200)),
            _gguf_kv("c.context_length", 5, struct.pack("<i", -5)),
        ])
        self.assertEqual(parse_gguf_bytes(dup).context_tokens, 200)  # last positive wins


class ClassifyMathTests(unittest.TestCase):
    """M4: size->params step function monotone; tier boundaries; name wins;
    case metamorphism."""

    def test_size_sweep_monotone(self):
        prev = -1.0
        sizes = [0] + [int(gb * 1024 ** 3) for gb in
                       (0.5, 2.19, 2.2, 2.21, 5.5, 9.0, 16.0, 100.0)]
        sizes += [int(gb * 1024 ** 3) for gb in (0.1, 1, 3, 7, 12, 20, 500)]
        for size in sorted(sizes):
            params, _, _, _ = classify("plainmodel", size)
            self.assertGreaterEqual(params, prev, f"size={size}")
            prev = params

    def test_tier_boundaries(self):
        cases = [
            ("m-3.5b", "fast"), ("m-3.6b", "smart"), ("m-14b", "smart"),
            ("m-14.1b", "heavy"), ("m-32b", "heavy"), ("m-8b-vl", "vision"),
            ("m-vl-1b", "vision"),
        ]
        for name, tier in cases:
            _, _, _, got = classify(name)
            self.assertEqual(got, tier, name)

    def test_name_params_win_over_size(self):
        params, _, _, _ = classify("m-8b", 1024 ** 3 * 100)
        self.assertEqual(params, 8.0)

    def test_case_metamorphism(self):
        for name in ["Model-8B-VL", "Qwen2.5-7B-Instruct", "PLAIN"]:
            self.assertEqual(classify(name.upper()), classify(name.lower()), name)


def _rand_model(rng: random.Random, tag: int) -> LocalModel:
    return LocalModel(
        name=f"model-{tag}",
        provider_id=rng.choice(["ollama", "lmstudio", "generic"]),
        source="disk",
        running=rng.random() < 0.4,
        size_bytes=rng.choice([0, 10 ** 9, int(1.004 * 1024 ** 3), int(8 * 1024 ** 3)]),
        context_tokens=rng.choice([0, 2048, 8192, 32768, 131072]),
        has_vision=rng.random() < 0.3,
        has_code=rng.random() < 0.3,
        header_ok=rng.random() < 0.85,
    )


class SelectionMathTests(unittest.TestCase):
    """M5: hard filters exact (no rounded-size leakage, corrupt excluded).
    M6: score monotone in context; output sorted; permutation-invariant.
    M7: unknown context never counts as meeting a minimum."""

    def test_hard_filters(self):
        rng = _rng(11)
        for trial in range(800):
            models = [_rand_model(rng, i) for i in range(rng.randrange(0, 12))]
            req = Requirements(
                min_context_tokens=rng.choice([0, 4096, 32768]),
                need_vision=rng.random() < 0.5,
                need_code=rng.random() < 0.5,
                max_size_gb=rng.choice([0.0, 1.0, 4.0]),
            )
            for scored in select_models(models, req):
                m = scored.model
                tag = f"trial={trial} req={req} model={m}"
                self.assertTrue(m.header_ok, tag)
                if req.need_vision:
                    self.assertTrue(m.has_vision, tag)
                if req.need_code:
                    self.assertTrue(m.has_code, tag)
                if req.max_size_gb > 0 and m.size_bytes:
                    self.assertLessEqual(m.size_bytes / (1024 ** 3), req.max_size_gb, tag)

    def test_score_monotone_in_context(self):
        rng = _rng(12)
        ladder = [0, 1, 2048, 4095, 4096, 8192, 32768, 131072]
        for trial in range(300):
            base = _rand_model(rng, trial)
            for min_ctx in (0, 4096):
                scores = []
                for ctx in ladder:
                    m = dataclasses.replace(base, context_tokens=ctx, header_ok=True)
                    sel = select_models([m], Requirements(min_context_tokens=min_ctx))
                    self.assertEqual(len(sel), 1)
                    scores.append(sel[0].score)
                self.assertEqual(scores, sorted(scores), f"trial={trial} min={min_ctx} scores={scores}")

    def test_unknown_below_meets_ordering(self):
        # M7: with a minimum, unknown < known-below < meets (all else equal).
        def score(ctx):
            m = LocalModel(name="m-8b", provider_id="p", source="disk", context_tokens=ctx)
            return select_models([m], Requirements(min_context_tokens=8192))[0].score

        self.assertLess(score(0), score(4096))
        self.assertLess(score(4096), score(8192))

    def test_sorted_and_permutation_invariant(self):
        rng = _rng(13)
        for trial in range(300):
            models = [_rand_model(rng, i) for i in range(rng.randrange(1, 10))]
            req = Requirements(min_context_tokens=rng.choice([0, 8192]))
            out1 = select_models(models, req)
            keys = [(-s.score, s.model.provider_id, s.model.name) for s in out1]
            self.assertEqual(keys, sorted(keys), f"trial={trial} not sorted")
            shuffled = list(models)
            rng.shuffle(shuffled)
            out2 = select_models(shuffled, req)
            self.assertEqual([s.model.model_id for s in out1],
                             [s.model.model_id for s in out2], f"trial={trial} permutation")


class MergeMathTests(unittest.TestCase):
    """M8: merge dedups by (provider, name), running wins, first-seen order."""

    def test_fuzz(self):
        rng = _rng(14)
        for trial in range(600):
            groups = []
            for _gi in range(rng.randrange(1, 4)):
                group = []
                for _ in range(rng.randrange(0, 8)):
                    name = rng.choice(["a-8b", "b-2b", "c-7b"])
                    provider = rng.choice(["ollama", "lmstudio"])
                    group.append(LocalModel(name=name, provider_id=provider, source="disk",
                                            running=rng.random() < 0.5,
                                            size_bytes=rng.randrange(1, 10 ** 6)))
                groups.append(group)
            merged = merge_models(*groups)
            keys = [(m.provider_id, m.name) for m in merged]
            self.assertEqual(len(keys), len(set(keys)), f"trial={trial} dup keys")
            flat = [m for g in groups for m in g]
            expect_order = []
            for m in flat:
                if (m.provider_id, m.name) not in expect_order:
                    expect_order.append((m.provider_id, m.name))
            self.assertEqual(keys, expect_order, f"trial={trial} order")
            for m in merged:
                same = [x for x in flat if (x.provider_id, x.name) == (m.provider_id, m.name)]
                self.assertEqual(m.running, any(x.running for x in same), f"trial={trial} running {m}")
                first = same[0]
                first_running = next((x for x in same if x.running), None)
                self.assertIn(m.size_bytes, {first.size_bytes, (first_running or first).size_bytes},
                              f"trial={trial} winner {m}")


class VerifyLoadMathTests(unittest.TestCase):
    """M9: corrupt files never reach the runner; runner faults are data."""

    def test_corrupt_skips_runner(self):
        calls = []
        m = LocalModel(name="bad", provider_id="p", source="disk", header_ok=False)
        r = verify_model_load(m, lambda model, prompt: calls.append(1) or "OK")
        self.assertFalse(r.ok)
        self.assertEqual(calls, [])

    def test_reply_table(self):
        m = LocalModel(name="ok-8b", provider_id="p", source="disk")
        cases = [("OK", True), ("  answer ", True), ("", False), ("   ", False),
                 (None, False), ("0", True)]
        for reply, want in cases:
            r = verify_model_load(m, lambda model, prompt, v=reply: v)
            self.assertEqual(r.ok, want, f"reply={reply!r}")

    def test_runner_exception_is_data(self):
        def boom(model, prompt):
            raise RuntimeError("server died")

        m = LocalModel(name="ok-8b", provider_id="p", source="disk")
        r = verify_model_load(m, boom)
        self.assertFalse(r.ok)
        self.assertIn("RuntimeError", r.detail)


class SwitcherStateMachineTests(unittest.TestCase):
    """M10: ModelSwitcher vs reference state machine over random op sequences."""

    def test_random_sequences(self):
        rng = _rng(15)
        ids = ["a:8b", "b:2b", "c:32b"]
        for trial in range(300):
            sw = ModelSwitcher(current_id="a:8b")
            cur, in_task, pending = "a:8b", False, None
            for step in range(30):
                op = rng.choice(["begin", "begin_id", "end", "switch", "switch_em"])
                tag = f"trial={trial} step={step} op={op} state=({cur},{in_task},{pending})"
                if op in ("begin", "begin_id"):
                    arg = rng.choice(ids) if op == "begin_id" else None
                    if in_task:
                        with self.assertRaises(RuntimeError, msg=tag):
                            sw.begin_task(arg)
                    else:
                        sw.begin_task(arg)
                        if arg:
                            cur = arg
                        in_task = True
                elif op == "end":
                    got = sw.end_task()
                    in_task = False
                    want_applied = pending
                    if pending:
                        cur = pending
                        pending = None
                    self.assertEqual(got, want_applied, tag)
                else:
                    target = rng.choice(ids)
                    emergency = op == "switch_em"
                    decision = sw.request_switch(target, emergency=emergency)
                    if in_task and not emergency:
                        pending = target
                        self.assertFalse(decision.applied_now, tag)
                    else:
                        cur = target
                        pending = None
                        self.assertTrue(decision.applied_now, tag)
                self.assertEqual((sw.current_id, sw.in_task, sw.pending_id),
                                 (cur, in_task, pending), tag)

    def test_empty_target_rejected(self):
        with self.assertRaises(ValueError):
            ModelSwitcher().request_switch("")


class ScanBoundsTests(unittest.TestCase):
    """M11: scan honours caps, depth, skip-dirs, symlinks; deterministic;
    corrupt files found but flagged and excluded from selection."""

    def _tree(self, root: Path) -> None:
        (root / "a" / "deep").mkdir(parents=True)
        (root / ".git").mkdir()
        valid = _gguf_blob([
            _gguf_kv("general.name", 8, _gguf_str("model-8b")),
            _gguf_kv("llama.context_length", 10, struct.pack("<Q", 4096)),
        ])
        (root / "a" / "model-8b.gguf").write_bytes(valid)
        (root / "a" / "corrupt-2b.gguf").write_bytes(b"GGUF" + b"\xff" * 40)
        (root / "a" / "deep" / "deep-1b.gguf").write_bytes(valid)
        (root / ".git" / "hidden-8b.gguf").write_bytes(valid)
        (root / "a" / "notes.txt").write_text("not a model")
        (root / "a" / "link.gguf").symlink_to(root / "a" / "model-8b.gguf")
        (root / "dirlink").symlink_to(root / "a", target_is_directory=True)

    def test_bounds_and_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "models"
            root.mkdir()
            self._tree(root)
            home = Path(tmp) / "home"
            home.mkdir()
            full = scan_disk_models(extra_roots=[root], home=home)
            names = {m.name for m in full.models}
            self.assertIn("model-8b", names)
            self.assertIn("corrupt-2b", names)
            self.assertNotIn("hidden-8b", names)      # .git never descended
            self.assertNotIn("link", names)           # symlinked file skipped
            by_name = {m.name: m for m in full.models}
            self.assertEqual(by_name["model-8b"].context_tokens, 4096)
            self.assertFalse(by_name["corrupt-2b"].header_ok)
            self.assertEqual(by_name["corrupt-2b"].context_tokens, 0)
            # selection never surfaces the corrupt file.
            selected = {s.model.name for s in select_models(full.models)}
            self.assertNotIn("corrupt-2b", selected)
            # depth cap: max_depth=0 scans only the root folder itself.
            shallow = scan_disk_models(extra_roots=[root], home=home, max_depth=0)
            self.assertNotIn("model-8b", {m.name for m in shallow.models})
            # file cap honesty.
            capped = scan_disk_models(extra_roots=[root], home=home, max_files=3)
            self.assertLessEqual(capped.scanned_files, 3)
            self.assertTrue(capped.truncated)
            # model cap honesty.
            capped_m = scan_disk_models(extra_roots=[root], home=home, max_files=10 ** 6, max_models=1)
            self.assertLessEqual(len(capped_m.models), 1)
            self.assertTrue(capped_m.truncated)
            # determinism.
            again = scan_disk_models(extra_roots=[root], home=home)
            self.assertEqual([(m.provider_id, m.name) for m in full.models],
                             [(m.provider_id, m.name) for m in again.models])


class ServerParserRobustnessTests(unittest.TestCase):
    """M12: parsers never raise on garbage, caps hold, hints are sane;
    probing only ever touches allowed loopback URLs."""

    def _garbage(self, rng, depth=0):
        scalars = [None, True, False, 0, -1, 1.5, float("inf"), float("nan"), "x", 8192]
        if depth > 3 or rng.random() < 0.4:
            return rng.choice(scalars)
        if rng.random() < 0.5:
            return [self._garbage(rng, depth + 1) for _ in range(rng.randrange(0, 4))]
        keys = ["data", "models", "id", "name", "size", "max_context_length", "context_length"]
        return {rng.choice(keys): self._garbage(rng, depth + 1) for _ in range(rng.randrange(0, 4))}

    def test_parsers_never_raise_and_stay_sane(self):
        rng = _rng(16)
        for trial in range(2000):
            data = self._garbage(rng)
            for models in (parse_openai_models("p", data, "http://127.0.0.1:8000"),
                           parse_ollama_tags(data, "http://127.0.0.1:11434")):
                self.assertLessEqual(len(models), 256, f"trial={trial}")
                for m in models:
                    self.assertTrue(m.name and len(m.name) <= 160 and
                                    (m.name == m.name.strip() or len(m.name) == 160),
                                    f"trial={trial} name={m.name!r}")
                    self.assertIsInstance(m.context_tokens, int)
                    self.assertNotIsInstance(m.context_tokens, bool)
                    self.assertGreaterEqual(m.context_tokens, 0)
                    self.assertTrue(m.running)

    def test_context_hint_table(self):
        cases = [
            ({"max_context_length": 8192}, 8192),
            ({"max_context_length": 8192, "context_length": 4096}, 8192),  # key precedence
            ({"context_length": 4096}, 4096),
            ({"max_model_len": 1024}, 1024),
            ({"context_tokens": 2048}, 2048),
            ({"max_context_length": True, "context_length": 2048}, 2048),   # bool is not a hint
            ({"max_context_length": float("inf"), "max_model_len": 1024}, 1024),
            ({"max_context_length": float("nan")}, 0),
            ({"max_context_length": -5}, 0),
            ({"max_context_length": 0}, 0),
            ({"max_context_length": "8192"}, 0),
            ({"max_context_length": 8192.9}, 8192),
            ({}, 0),
        ]
        for item, want in cases:
            self.assertEqual(_context_hint(item), want, f"item={item}")

    def test_loopback_table(self):
        ok = ["http://127.0.0.1:11434", "http://127.0.0.1:8000/v1/models", "http://[::1]:8080"]
        bad = [
            "https://127.0.0.1:11434", "http://127.0.0.1:9999", "http://localhost:11434",
            "http://8.8.8.8:8000", "http://user@127.0.0.1:8000", "http://127.0.0.1:8000?q=1",
            "http://127.0.0.1:8000#frag", "http://127.0.0.1.evil.com:8000",
            "http://0x7f000001:8000", "", "::::", "http://[::1:8000",
            "http://127.0.0.1:99999", "http://2130706433:8000",
        ]
        for url in ok:
            self.assertTrue(_loopback_ok(url), url)
        for url in bad:
            self.assertFalse(_loopback_ok(url), url)

    def test_probe_never_calls_non_loopback_and_never_raises(self):
        called = []

        def fetcher(url):
            called.append(url)
            if "11434" in url:
                raise RuntimeError("ollama down")
            return {"data": [{"id": "m-8b", "max_model_len": 4096}]}

        servers = (
            ("ollama", "http://127.0.0.1:11434", "/api/tags"),
            ("vllm", "http://8.8.8.8:8000", "/v1/models"),       # non-loopback: must skip
            ("badport", "http://127.0.0.1:9999", "/v1/models"),  # disallowed port: must skip
            ("lmstudio", "http://127.0.0.1:1234", "/v1/models"),
        )
        found = probe_local_servers(fetcher=fetcher, servers=servers)
        self.assertTrue(all(_loopback_ok(u) for u in called), f"fetcher called with {called}")
        self.assertEqual([m.name for m in found], ["m-8b"])
        self.assertEqual(found[0].context_tokens, 4096)

        def always_raise(url):
            raise OSError("network gone")

        self.assertEqual(probe_local_servers(fetcher=always_raise, servers=servers), [])


if __name__ == "__main__":
    unittest.main()
