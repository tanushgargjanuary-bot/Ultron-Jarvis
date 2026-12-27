#!/usr/bin/env python3
"""Mathematical bug hunter for ultron_workers — finding bugs by maths, not guessing.

Example tests only cover inputs a human imagined. This hunter minimises the
human part to stating each module's *contract* (the spec oracles below) and
then derives everything else mechanically:

- **AST constant mining**: every numeric literal in the target modules is
  extracted from the source — no boundary value is guessed. For each constant
  c the hunt domains include c-1, c, c+1 (ints) or nextafter(c, ±inf)
  (floats): the classic off-by-one / threshold-crossing points.
- **Covering arrays**: multi-parameter domains are sampled with a greedy
  t-way covering array (Rust core engine when built, pure-Python fallback
  otherwise), and the ledger *recounts* tuples covered / tuples possible
  from the returned rows — the generator is never trusted.
- **State-graph exploration**: CircuitBreaker and ModelSwitcher are explored
  as transition graphs — BFS computes the reachable graph from a reference
  model, then every transition is replayed on the real object.
- **Exhaustive domains** where small: booleans × boundary numerics for the
  emergency ladder, the full gate truth table, every x for pixel mapping,
  every truncation offset of generated GGUF blobs.
- **Grammar fuzzing with ground-truth oracles**: GGUF blobs are generated
  from their grammar, so the expected parse is known by construction.
- **Generic shrinking**: any counterexample is delta-minimised automatically
  (ints→0, lists→sublists, strings→prefixes...) before being reported.
- **Mutant self-test**: six planted faults must be *killed* by the hunts —
  proof the machinery finds bugs nobody hand-wrote cases for.
- **AST mutation scoring**: operator flips and bound-constant ±1 mutants
  generated from the subject source must also be killed (differentially).
- **Line coverage**: subject lines executed during the hunts are measured
  and reported (guidance only, never gated).

Oracles still come from the documented contracts (docstrings/specs) — that
is the irreducible human input. Everything else — cases, coverage,
minimisation, verdicts — is computed.

Usage (repo root):
    python tools/math_bug_hunter.py [--scale quick|full] [--seed N]
                                    [--hunts substr,...] [--t-way 2|3|4]
                                    [--self-test|--no-self-test]
                                    [--no-coverage] [--no-mutation]
                                    [--json report.json]
Exit code 0 = no violations, no surviving mutants, no vacuous hunts;
1 = any of those; 2 = usage error (e.g. unknown hunt filter).
Deterministic for a given seed. Stdlib only (optional Rust core).
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import copy
import dataclasses
import itertools
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from collections import deque
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "python"))

import ultron_workers.computer_use as CU          # noqa: E402
import ultron_workers.context_manager as CM       # noqa: E402
import ultron_workers.emergencies as EM           # noqa: E402
import ultron_workers.model_discovery as MD       # noqa: E402

DEFAULT_SEED = 20261226


# ===========================================================================
# Engine: mining, boundaries, covering arrays, shrinking, case running
# ===========================================================================

def mine_constants(module) -> list:
    """Every numeric literal in a module's source, via AST. No guessing."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    values = {n.value for n in ast.walk(tree)
              if isinstance(n, ast.Constant) and isinstance(n.value, (int, float))
              and not isinstance(n.value, bool)}
    return sorted(values)


def _unique(seq):
    seen, out = set(), []
    for v in seq:
        key = repr(v)
        if key not in seen:
            seen.add(key)
            out.append(v)
    return out


def _boundary_keep(v, lo, hi) -> bool:
    """True if a pooled value survives the lo/hi window (non-numbers always do)."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return True
    if lo is not None and v < lo:
        return False
    if hi is not None and v > hi:
        return False
    return True


def boundary_pool(constants, lo=None, hi=None, extra=()) -> list:
    """c-1/c/c+1 for ints, nextafter neighbours for non-integral floats.

    The numeric neighbour generation is delegated to the Rust core engine
    when its binary is present (identical semantics); the pure-Python path
    below is the fallback. Tolerates unhashable extras (type-jungle values
    like []): dedup is by repr, and the lo/hi filter only applies to numbers."""
    ints: list[int] = []
    floats: list[float] = []
    for c in constants:
        if isinstance(c, bool):
            continue
        if isinstance(c, float) and not float(c).is_integer():
            floats.append(c)
        else:
            ints.append(int(c))
    vals = None
    if _RUST_BIN and not _RUST_STATE["disabled"]:
        try:
            vals = [0, 1, -1, 2] + _rust_boundaries(ints, floats)
        except Exception:
            _RUST_STATE["disabled"] = True
            vals = None  # engine absent/broken: disable + pure-Python fallback
    if vals is None:
        vals = [0, 1, -1, 2]
        for ci in ints:
            vals += [ci - 1, ci, ci + 1]
        for c in floats:
            vals += [c, math.nextafter(c, math.inf), math.nextafter(c, -math.inf)]
    vals += list(extra)
    out = [v for v in _unique(vals) if _boundary_keep(v, lo, hi)]
    try:
        return sorted(out)
    except TypeError:
        return sorted(out, key=repr)


def _pair_universe(dims):
    """Every (i, j, a, b) pair across dimension pairs, repr-keyed."""
    uncovered = {}
    for i in range(len(dims)):
        for j in range(i + 1, len(dims)):
            for a in dims[i]:
                for b in dims[j]:
                    uncovered[(i, j, repr(a), repr(b))] = (a, b)
    return uncovered


def _pair_gain(row, k, rv, uncovered, unset):
    """How many still-uncovered pairs placing value rv at dimension k closes."""
    gain = 0
    for (x, y, ra, rb), (_va, _vb) in uncovered.items():
        if x == k and rb == rv and row[y] is not unset and repr(row[y]) == rb:
            gain += 1
        elif y == k and ra == rv and row[x] is not unset and repr(row[x]) == ra:
            gain += 1
    return gain


def _best_pair_value(row, k, dom_k, uncovered, unset):
    best, best_gain = dom_k[0], -1
    for v in dom_k:
        gain = _pair_gain(row, k, repr(v), uncovered, unset)
        if gain > best_gain:
            best_gain, best = gain, v
    return best


def pairwise(dim_values, rng: random.Random):
    """Greedy pairwise covering array. Returns (rows, total_pairs).

    Guaranteed to cover every pair: each row is seeded with a still-uncovered
    pair, so uncovered strictly decreases until empty (100% by construction,
    verified by the caller-visible total).
    """
    dims = [_unique(list(v)) for v in dim_values]
    # repr-keyed so unhashable jungle values ([]) can appear in domains
    uncovered = _pair_universe(dims)
    total = len(uncovered)
    rows = []
    unset = object()  # NOT None: None is a legitimate domain value
    while uncovered:
        seed_key = rng.choice(sorted(uncovered, key=repr))
        i, j = seed_key[0], seed_key[1]
        a, b = uncovered[seed_key]
        row = [unset] * len(dims)
        row[i], row[j] = a, b
        for k in range(len(dims)):
            if row[k] is not unset:
                continue
            row[k] = _best_pair_value(row, k, dims[k], uncovered, unset)
        rows.append(tuple(row))
        # Removal must be repr-exact like the keys: == would conflate
        # 1 / True / 1.0 (type-jungle domains) and drop genuinely
        # uncovered pairs, understating coverage while claiming 100%.
        uncovered = {k2: v2 for k2, v2 in uncovered.items()
                     if not (repr(row[k2[0]]) == k2[2] and repr(row[k2[1]]) == k2[3])}
    return rows, total


def cartesian(dim_values, cap: int):
    dims = [_unique(list(v)) for v in dim_values]
    total = 1
    for d in dims:
        total *= len(d)
    if total > cap:
        return None
    return [tuple(r) for r in itertools.product(*dims)]


def _shrink_bool(x):
    if x:
        yield False


def _shrink_int(x):
    seen = set()
    for v in (0, 1, -1, 2, x // 2 if x >= 0 else -((-x) // 2)):
        if v != x and v not in seen:
            seen.add(v)
            yield v


def _shrink_float(x):
    for v in (0.0, x / 2):
        if v != x and not (isinstance(v, float) and math.isnan(v)):
            yield v


def _shrink_text(x):
    if x:
        yield x[:0]
        yield x[: len(x) // 2]
        yield x[:-1]


def _shrink_seq(x):
    seq_type = type(x)
    if len(x):
        yield seq_type()
        yield x[: len(x) // 2]
        yield x[1:]
        yield x[:-1]
        for idx, el in enumerate(x):
            for v in _shrink_variants(el):
                if seq_type is tuple:
                    yield x[:idx] + (v,) + x[idx + 1:]
                else:
                    yield x[:idx] + [v] + x[idx + 1:]


def _shrink_dict(x):
    if x:
        for k in list(x):
            d = dict(x)
            del d[k]
            yield d
        for k, v in list(x.items()):
            for nv in _shrink_variants(v):
                d = dict(x)
                d[k] = nv
                yield d


def _shrink_set(x):
    if x:
        yield set()
        for el in list(x)[:1]:
            yield x - {el}


_SHRINKERS = [
    (lambda x: isinstance(x, bool), _shrink_bool),
    (lambda x: isinstance(x, int) and not isinstance(x, bool), _shrink_int),
    (lambda x: isinstance(x, float), _shrink_float),
    (lambda x: isinstance(x, str), _shrink_text),
    (lambda x: isinstance(x, bytes), _shrink_text),
    (lambda x: isinstance(x, (list, tuple)), _shrink_seq),
    (lambda x: isinstance(x, dict), _shrink_dict),
    (lambda x: isinstance(x, set), _shrink_set),
]


def _shrink_variants(x):
    """One-step simplifications of a case, recursively. Lazy generator."""
    for pred, fn in _SHRINKERS:
        if pred(x):
            yield from fn(x)
            return


def shrink(case, violates, max_evals: int = 250):
    """Greedy delta-minimisation: accept any simpler variant that still violates."""
    best = case
    evals = 0
    improved = True
    while improved and evals < max_evals:
        improved = False
        for cand in _shrink_variants(best):
            evals += 1
            if evals > max_evals:
                break
            try:
                if violates(cand):
                    best = cand
                    improved = True
                    break
            except Exception:
                continue
    return best


@dataclasses.dataclass
class HuntResult:
    name: str
    cases: int = 0
    violations: int = 0
    examples: list = dataclasses.field(default_factory=list)  # (shrunk_case, detail)
    coverage: dict = dataclasses.field(default_factory=dict)


def run_cases(name, cases, checker, coverage=None, max_report=3) -> HuntResult:
    """checker(case) -> None (ok) | detail str (violation). Exceptions inside
    checker are the checker's own bug and are reported as such, loudly."""
    result = HuntResult(name=name, coverage=coverage or {})
    for case in cases:
        result.cases += 1
        try:
            detail = checker(case)
        except Exception as exc:
            detail = f"CHECKER CRASHED {type(exc).__name__}: {exc}"
        if detail is None:
            continue
        result.violations += 1
        if len(result.examples) < max_report:
            def _viol(c, _ch=checker):
                try:
                    return _ch(c) is not None
                except Exception:
                    return False
            try:
                minimal = shrink(case, _viol)
                result.examples.append((minimal, checker(minimal) or detail))
            except Exception:
                result.examples.append((case, detail))
    return result


def explore_graph(name, initial_state, ops, ref_apply, make_real, real_apply, key):
    """BFS the reference transition graph, then replay every transition on the
    real object. ref_apply(state, op) -> (new_state, exc_name|None);
    real_apply(obj, op) -> observed state (or raises). Returns HuntResult."""
    seqs = {key(initial_state): ((), initial_state)}
    graph = {}
    queue = deque([initial_state])
    while queue:
        state = queue.popleft()
        sk = key(state)
        for op in ops:
            ns, _exc = ref_apply(state, op)
            nk = key(ns)
            graph[(sk, op)] = nk
            if nk not in seqs:
                seqs[nk] = (seqs[sk][0] + (op,), ns)
                queue.append(ns)
    result = HuntResult(name=name, cases=0,
                        coverage={"transitions": f"{len(graph)}/{len(graph)} reachable",
                                  "states": f"{len(seqs)} reachable"})
    for (sk, op), _nk in sorted(graph.items(), key=repr):
        seq = seqs[sk][0] + (op,)
        result.cases += 1
        real = make_real()
        ref_state = initial_state
        bad = None
        for step_op in seq:
            exp_state, exp_exc = ref_apply(ref_state, step_op)
            try:
                obs, got_exc = real_apply(real, step_op), None
            except Exception as exc:
                obs, got_exc = None, type(exc).__name__
            if got_exc != exp_exc:
                bad = f"op {step_op!r}: exception {got_exc!r} != expected {exp_exc!r}"
                break
            if exp_exc is None and obs != exp_state:
                bad = f"op {step_op!r}: state {obs!r} != expected {exp_state!r}"
                break
            ref_state = exp_state
        if bad:
            result.violations += 1
            if len(result.examples) < 3:
                result.examples.append((seq, bad))
    return result


def _rng_for(name: str, seed: int) -> random.Random:
    return random.Random((seed ^ zlib.crc32(name.encode())) & 0xFFFFFFFF)


def _pick(scale: str, full: int, quick: int) -> int:
    return full if scale == "full" else quick


# Mined constants (computed once, shared by hunts + ledger).
MINED = {m.__name__.rsplit(".", 1)[-1]: mine_constants(m) for m in (MD, CM, EM, CU)}


# ===========================================================================
# Hybrid engine dispatch: Rust core (crates/math-hunter) when built, else
# pure-Python fallback. The Rust side works on value *indices* only (no value
# marshalling); Python recounts coverage from returned rows, so the engine
# is never trusted blindly. Protocol: one command per invocation, stdin ->
# stdout lines. Commands: BOUNDARIES, COVER (t-way), CARTESIAN.
# ===========================================================================

TWAY = 2  # covering strength, set by main (--t-way)


def _find_rust_engine():
    candidates = [
        os.environ.get("MATH_HUNTER_BIN"),
        _ROOT / "target" / "release" / "math-hunter",
        _ROOT / "target" / "debug" / "math-hunter",
        _ROOT / "crates" / "math-hunter" / "target" / "release" / "math-hunter",
        _ROOT / "crates" / "math-hunter" / "target" / "debug" / "math-hunter",
        shutil.which("math-hunter"),
    ]
    for cand in candidates:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


_RUST_BIN = _find_rust_engine()
_RUST_STATE = {"disabled": False}  # set when the engine misbehaves: stop paying for it


def _rust_call(payload: str) -> str:
    proc = subprocess.run([_RUST_BIN], input=payload, capture_output=True,
                          text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"rust engine rc={proc.returncode}: {proc.stderr[:200]}")
    return proc.stdout


def _rust_boundaries(ints, floats) -> list:
    bits = [struct.unpack("<Q", struct.pack("<d", f))[0] for f in floats]
    payload = "BOUNDARIES %d %s %d %s\n" % (
        len(ints), " ".join(str(i) for i in ints),
        len(bits), " ".join(str(b) for b in bits))
    toks = _rust_call(payload).split()
    ni = int(toks[0])
    out_ints = [int(x) for x in toks[1:1 + ni]]
    rest = toks[1 + ni:]
    nf = int(rest[0])
    out_floats = [struct.unpack("<d", struct.pack("<Q", int(b)))[0]
                  for b in rest[1:1 + nf]]
    return out_ints + out_floats


def _rust_cover(sizes, seed: int, t: int) -> list:
    payload = "COVER %d %d %s\n" % (seed, t, " ".join(str(s) for s in sizes))
    lines = _rust_call(payload).splitlines()
    if not lines:
        raise RuntimeError("empty engine reply")
    if lines[0].split()[0] == "TOOLARGE":
        raise RuntimeError("domain too large for engine")
    return [[int(x) for x in ln.split()] for ln in lines[1:] if ln.strip()]


def _count_coverage_idx(rows_idx, sizes, t: int):
    """Independent recount of covered t-tuples from index rows."""
    covered = set()
    for row in rows_idx:
        for combo in itertools.combinations(range(len(sizes)), t):
            covered.add(tuple((d, row[d]) for d in combo))
    total = 0
    for combo in itertools.combinations(range(len(sizes)), t):
        n = 1
        for d in combo:
            n *= sizes[d]
        total += n
    return len(covered), total


def _count_coverage_values(rows, dims, t: int):
    index_maps = [{repr(v): i for i, v in enumerate(d)} for d in dims]
    rows_idx = [tuple(index_maps[d][repr(v)] for d, v in enumerate(row)) for row in rows]
    return _count_coverage_idx(rows_idx, [len(d) for d in dims], t)


def cover(dim_values, rng: random.Random, t=None):
    """Unified covering-array generation: Rust engine (any t<=4) if built,
    else the Python pairwise fallback (t=2 only, degraded honestly).
    Returns (rows_as_value_tuples, covered, total, t_used) with coverage
    RECOUNTED in Python from the returned rows."""
    t = TWAY if t is None else t
    dims = [_unique(list(v)) for v in dim_values]
    sizes = [len(d) for d in dims]
    t_used = max(1, min(t, len(dims))) if dims else t
    rows_idx = None
    if _RUST_BIN and not _RUST_STATE["disabled"] and dims:
        try:
            rows_idx = _rust_cover(sizes, rng.randrange(0, 2 ** 63), t_used)
        except Exception as exc:
            rows_idx = None
            if "too large" not in str(exc):
                _RUST_STATE["disabled"] = True  # broken engine: stop paying timeouts
    if rows_idx is not None:
        covered, total = _count_coverage_idx(rows_idx, sizes, t_used)
        rows = [tuple(dims[d][idx] for d, idx in enumerate(row)) for row in rows_idx]
        return rows, covered, total, t_used
    if t_used != 2:
        t_used = 2
    rows, _pairs = pairwise(dims, rng)
    covered, total = _count_coverage_values(rows, dims, 2)
    return rows, covered, total, t_used


# ===========================================================================
# Spec oracles (the irreducible human input: documented contracts)
# ===========================================================================

def _ladder_measurements(s):
    context_ratio = s.context_ratio
    if isinstance(context_ratio, float) and math.isnan(context_ratio):
        context_ratio = 1.0 if s.context_known else 0.0
    free_disk_gb = s.free_disk_gb
    if isinstance(free_disk_gb, float) and math.isnan(free_disk_gb):
        free_disk_gb = 0.0
    free_ram_gb = s.free_ram_gb
    if isinstance(free_ram_gb, float) and math.isnan(free_ram_gb):
        free_ram_gb = 0.0
    return context_ratio, free_disk_gb, free_ram_gb


def ref_ladder_kind(s, loop_threshold: int, failure_limit: int) -> str:
    """evaluate()'s documented precedence, transcribed as the oracle."""
    context_ratio, free_disk_gb, free_ram_gb = _ladder_measurements(s)
    if s.user_interrupted:
        return "safe_stop"
    if s.repeated_actions >= loop_threshold:
        return "pause_and_ask_user"
    if s.consecutive_failures >= failure_limit:
        return "safe_stop"
    if s.protected_overflow or context_ratio >= 1.0:
        return "split_task"
    if not s.context_known:
        return "pause_and_ask_user"
    if context_ratio >= 0.8:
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
    if free_disk_gb < 1.0:
        return "pause_and_ask_user"
    if free_ram_gb < 0.5:
        return "pause_and_ask_user"
    return "continue"


def ref_gate(kind, category, mode, keys) -> str:
    """PolicyGate's documented fail-closed contract as oracle."""
    if not isinstance(kind, str) or kind not in CU.ACTION_KINDS:
        return "block"
    if kind not in CU.MUTATING_KINDS:
        return "allow"
    if mode == "read_only":
        return "block"
    sensitive = (
        not isinstance(category, str)
        or category in CU.SENSITIVE_CATEGORIES
        or any(isinstance(k, str) and k.strip().casefold() in {"delete", "backspace"} for k in keys)
        or any(not isinstance(k, str) for k in keys))
    return "review" if sensitive else "allow"


def _carryover_bound(ctx: int, ratio: float, heading_len: int) -> int:
    budget = int(ctx * (1.0 - ratio) * 4 * 0.9) if ctx > 0 else 8000
    return heading_len + max(256, budget - heading_len)


# ===========================================================================
# Hunts
# ===========================================================================

def hunt_estimate(rng, scale, seed):
    pool = [v for v in boundary_pool(MINED["context_manager"], 0, 10 ** 6,
                                     extra=list(range(0, 300)) + [4096, 8192, 100000, 10 ** 6])
            if isinstance(v, int) and not isinstance(v, bool)]
    def checker(n):
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            return None  # shrunk out of domain
        got = CM.estimate_tokens("x" * n)
        want = 0 if n == 0 else max(1, (n + 3) // 4)
        return None if got == want else f"estimate_tokens(len={n})={got}, want {want}"
    return run_cases("estimate", _unique(pool), checker,
                     {"lengths": f"0..299 + mined boundaries ({len(pool)} values)"})


def _text_of(size: int, style: int) -> str:
    if style == 0:
        return "x" * size
    if style == 1:
        return " ".join(["word"] * (size // 5 + 1))
    return ("alpha beta\n gamma  delta " * (size // 24 + 1))[:size]


def hunt_extractive(rng, scale, seed):
    caps = boundary_pool([c for c in MINED["context_manager"] if isinstance(c, int)],
                         0, 5000, extra=[0, 1, 240, 1200])
    dims = [[0, 1, 2, 3, 5], [0, 3, 50, 240, 241, 600], caps, [0, 1, 2]]
    rows, covered, total, t_used = cover(dims, rng)
    def checker(case):
        count, size, cap, style = case
        texts = [_text_of(size, style)] * count
        out = CM.extractive_summary(texts, max_chars=cap)
        if out != CM.extractive_summary(texts, max_chars=cap):
            return "nondeterministic"
        cleans = [" ".join(t.split()) for t in texts]
        blocks = [c[:240] for c in cleans if c]
        if not blocks:
            return None if out == "" else f"expected empty, got {out[:40]!r}"
        prefix = "[earlier context, extractive summary] "
        if not out.startswith(prefix):
            return f"missing label: {out[:40]!r}"
        got = out[len(prefix):].split(" | ") if out[len(prefix):] else []
        if got != blocks[len(blocks) - len(got):]:
            return f"suffix property broken: got {got!r} from {blocks!r}"
        if sum(len(b) + 1 for b in blocks) <= cap and len(got) != len(blocks):
            return "completeness: everything fits the cap but blocks were dropped"
        return None
    return run_cases("extractive", rows, checker,
                     {"pairwise": f"t={t_used} {covered}/{total}", "rows": len(rows)})


def _raise(_t):
    raise RuntimeError("summariser down")


_SUMMARISERS = {
    0: None,
    1: lambda _t: "sum",
    2: _raise,
    3: lambda _t: "",
    4: lambda _t: "H" * 100000,
}


def _ctx_build(case):
    """Build the manager for a context case; None for invalid domain points."""
    ctx, prot_sizes, epis_sizes, summ = case
    try:
        cm = CM.ContextManager(ctx, summariser=_SUMMARISERS[summ % len(_SUMMARISERS)])
    except (ValueError, TypeError):
        return None  # invalid domain point (e.g. negative ctx after shrinking)
    kinds = ["system", "goal", "episodic"]
    for i, s in enumerate(prot_sizes):
        kind = kinds[i % 3]
        cm.add("user", "P" * s, kind=kind, protected=(kind == "episodic"))
    for s in epis_sizes:
        cm.add("user", "m" * s, kind="episodic")
    return ctx, cm, prot_sizes, epis_sizes, cm.messages


def _ctx_usable_violation(ctx, cm):
    # usable formula (C0b) — part of the documented contract
    want_usable = 0 if ctx == 0 else int(ctx * 0.8)
    if cm.usable_tokens != want_usable:
        return f"usable_tokens={cm.usable_tokens} != formula {want_usable}"
    return None


def _ctx_budget_violation(cm, p, before):
    if cm.messages != before:
        return "prepare() mutated manager state"
    if p.estimated_tokens != sum(m.tokens for m in p.messages):
        return "estimated_tokens != sum of message tokens"
    if p.emergency is None and p.estimated_tokens > p.usable_tokens:
        return f"OVER BUDGET but ok: est={p.estimated_tokens} usable={p.usable_tokens}"
    return None


def _ctx_protected_violation(p, expect_prot):
    sent_prot = [m.content for m in p.messages if m.is_protected]
    if sent_prot != expect_prot:
        return f"protected not preserved verbatim: {sent_prot!r} != {expect_prot!r}"
    return None


def _ctx_overflow_outcome(p, expect_prot):
    """(handled, detail): an emergency short-circuits the remaining checks."""
    if p.emergency is not None and p.emergency.kind == "protected_overflow":
        if [m.content for m in p.messages] != expect_prot:
            return True, "protected_overflow leaked episodic content"
        return True, None
    if p.emergency is not None:
        return True, None
    return False, None


def _ctx_maximal_violation(cm, p, before, epis_sizes, kept):
    if len(kept) < len(epis_sizes):
        budget_left = cm.usable_tokens - sum(m.tokens for m in before if m.is_protected)
        nxt = CM.estimate_tokens("m" * epis_sizes[len(epis_sizes) - len(kept) - 1])
        if sum(m.tokens for m in kept) + nxt <= budget_left:
            return "kept suffix is not maximal for the budget"
    return None


def _ctx_conservation_violation(cm, p, before, epis_sizes):
    kept = [m for m in p.messages if m.kind == "episodic" and not m.is_protected]
    if len(kept) + p.summarised_count + p.dropped_count != len(epis_sizes):
        return (f"conservation broken: kept={len(kept)} summarised={p.summarised_count} "
                f"dropped={p.dropped_count} episodic={len(epis_sizes)}")
    if [m.content for m in kept] != ["m" * s for s in epis_sizes[len(epis_sizes) - len(kept):]]:
        return "kept turns are not the episodic suffix"
    summaries = [m for m in p.messages if m.kind == "summary"]
    if len(summaries) > 1:
        return "more than one summary message"
    if p.summarised_count and (len(summaries) != 1 or not summaries[0].content.strip()):
        return "summarised_count > 0 without a non-empty summary message"
    return _ctx_maximal_violation(cm, p, before, epis_sizes, kept)


def _context_case_violation(case):
    built = _ctx_build(case)
    if built is None:
        return None
    ctx, cm, prot_sizes, epis_sizes, before = built
    detail = _ctx_usable_violation(ctx, cm)
    if detail is not None:
        return detail
    p = cm.prepare()
    detail = _ctx_budget_violation(cm, p, before)
    if detail is not None:
        return detail
    expect_prot = ["P" * s for s in prot_sizes]
    detail = _ctx_protected_violation(p, expect_prot)
    if detail is not None:
        return detail
    done, detail = _ctx_overflow_outcome(p, expect_prot)
    if done:
        return detail
    return _ctx_conservation_violation(cm, p, before, epis_sizes)


def _context_row_case(row):
    ctx, np_, psize, ne, esize, style, summ = row
    prot = tuple(psize for _ in range(np_))
    if style == 0:
        epis = tuple(esize for _ in range(ne))
    elif style == 1:
        epis = tuple(esize * (i + 1) // 2 for i in range(ne))
    else:
        epis = tuple(esize * (ne - i) for i in range(ne))
    return (ctx, prot, epis, summ)


def _context_random_cases(rng, scale, ctx_pool):
    out = []
    for _ in range(_pick(scale, 2500, 700)):
        out.append((
            rng.choice(ctx_pool),
            tuple(rng.choice([0, 1, 5, 60, 400, 4000]) for _ in range(rng.randrange(0, 4))),
            tuple(rng.choice([0, 1, 50, 400, 3000]) for _ in range(rng.randrange(0, 9))),
            rng.randrange(0, 5),
        ))
    return out


def _kept_episodic_count(ctx, prot, epis):
    cm = CM.ContextManager(ctx)
    for i, s in enumerate(prot):
        cm.add("user", "P" * s, kind="system" if i == 0 else "goal")
    for s in epis:
        cm.add("user", "m" * s, kind="episodic")
    p = cm.prepare()
    return 0 if p.emergency else sum(
        1 for m in p.messages if m.kind == "episodic" and not m.is_protected)


def _context_ladder_check(result, rng, scale, ladder):
    """C7: kept-count monotonicity along the ctx ladder, per conversation."""
    mono_violations = 0
    for _ in range(_pick(scale, 120, 40)):
        prot = tuple(rng.choice([0, 5, 60]) for _ in range(rng.randrange(0, 3)))
        epis = tuple(rng.choice([0, 50, 400]) for _ in range(rng.randrange(1, 7)))
        prev = -1
        for ctx in ladder:
            case = (ctx, prot, epis, 0)
            # count kept via a fresh manager (checker only validates; recount here)
            kept = _kept_episodic_count(ctx, prot, epis)
            result.cases += 1
            if kept < prev:
                mono_violations += 1
                if len(result.examples) < 3:
                    result.examples.append((case, f"kept count fell {prev}->{kept} at ctx={ctx}"))
            prev = max(prev, kept)
    return mono_violations


def hunt_context(rng, scale, seed):
    ctx_pool = _unique(boundary_pool([c for c in MINED["context_manager"] if isinstance(c, int)],
                                     0, 200000,
                                     extra=[5, 10, 50, 100, 500, 2000, 8192, 32768, 100000]))
    dims = [ctx_pool, [0, 1, 2, 3], [0, 5, 60, 400, 4000], [0, 1, 2, 5, 8],
            [0, 1, 60, 400, 3000], [0, 1, 2], [0, 1, 2, 3, 4]]
    rows, covered, total, t_used = cover(dims, rng)
    cases = [_context_row_case(r) for r in rows]
    cases += _context_random_cases(rng, scale, ctx_pool)
    result = run_cases("context", cases, _context_case_violation,
                       {"pairwise": f"t={t_used} {covered}/{total}", "rows": len(rows)})
    # C7: kept-count monotonicity along the ctx ladder, per conversation.
    ladder = [c for c in [1, 3, 10, 50, 100, 500, 2000, 8192, 100000] if c in ctx_pool] or [100]
    result.violations += _context_ladder_check(result, rng, scale, ladder)
    result.coverage["ctx_ladder"] = f"{len(ladder)} contexts x {_pick(scale, 120, 40)} conversations"
    return result


def _carryover_violation(row):
    ctx, ratio, heading, n, size, style = row
    turns = ["t" * size for _ in range(n)]
    if style == 2:
        turns = ["", "  "] + turns
    clean = [t.strip() for t in turns if t.strip()]
    out = CM.build_carryover(turns, ctx, output_reserve_ratio=ratio, heading=heading)
    if not clean:
        return None if out == "" else f"expected empty carryover, got {out[:40]!r}"
    if not out.startswith(heading):
        return "carryover missing heading"
    if len(out) > _carryover_bound(ctx, ratio, len(heading)):
        return f"carryover len {len(out)} > bound {_carryover_bound(ctx, ratio, len(heading))}"
    lines = out[len(heading):].split("\n") if out[len(heading):] else []
    if lines and lines[-1] != clean[-1]:
        if not (len(lines) == 1 and clean[-1].endswith(lines[-1])):
            return "newest line not preserved (even truncated)"
    elif lines != clean[len(clean) - len(lines):]:
        return "selected lines are not a suffix"
    return None


def _carryover_ladder(result, rng, scale):
    """Monotonicity chain over known contexts + unknown-context equivalence."""
    ladder = [1, 10, 100, 1000, 4096, 8192, 131072]
    for _ in range(_pick(scale, 60, 20)):
        turns = ["t" * rng.choice([1, 50, 500]) for _ in range(rng.randrange(1, 8))]
        prev = -1
        for ctx in ladder:
            out = CM.build_carryover(turns, ctx, heading="[H]\n")
            result.cases += 1
            if len(out) < prev:
                result.violations += 1
                if len(result.examples) < 3:
                    result.examples.append(((ctx, tuple(len(t) for t in turns)),
                                            f"carryover shrank for larger ctx at {ctx}"))
            prev = max(prev, len(out))
        # unknown-context equivalence
        outs = {CM.build_carryover(turns, c, heading="[H]\n") for c in (-5, -1, 0)}
        result.cases += 1
        if len(outs) != 1:
            result.violations += 1
            result.examples.append((("unknown-ctx",), "ctx<=0 behaviours diverge"))


def hunt_carryover(rng, scale, seed):
    ctx_pool = _unique(boundary_pool([c for c in MINED["context_manager"] if isinstance(c, int)],
                                     -10, 200000, extra=[10, 100, 1000, 8192, 131072]))
    dims = [ctx_pool, [0.0, 0.2, 0.5, 0.9, 0.99], ["", "[H]\n", "x" * 300],
            [0, 1, 3, 7], [0, 1, 10, 300, 5000], [0, 1, 2]]
    rows, covered, total, t_used = cover(dims, rng)
    result = run_cases("carryover", rows, _carryover_violation,
                       {"pairwise": f"t={t_used} {covered}/{total}"})
    _carryover_ladder(result, rng, scale)
    return result


def hunt_handoff(rng, scale, seed):
    dims = [[0, 100, 8192], [0, 1, 3], [0, 5, 400], [0, 1, 4, 8], [0, 50, 400]]
    rows, covered, total, t_used = cover(dims, rng)

    def checker(row):
        ctx, np_, psize, ne, esize = row
        cm = CM.ContextManager(ctx)
        for i in range(np_):
            cm.add("user", "P" * psize, kind="system" if i % 2 else "goal")
        epis = ["m" * esize for _ in range(ne)]
        for c in epis:
            cm.add("user", c, kind="episodic")
        h = cm.handoff()
        if h["goal"] != "\n".join(["P" * psize] * np_):
            return "handoff goal is not protected verbatim"
        older_len = max(1, ne // 2) if ne else 0
        if h["recent_turns"] != epis[older_len:]:
            return "handoff recent_turns are not the newer partition"
        want_summary = CM.extractive_summary(epis[:older_len]) if older_len else ""
        if h["progress_summary"] != want_summary:
            return "handoff progress_summary mismatch"
        return None

    return run_cases("handoff", rows, checker, {"pairwise": f"t={t_used} {covered}/{total}"})


def hunt_emergencies(rng, scale, seed):
    bool_fields = ["user_interrupted", "protected_overflow", "context_known",
                   "side_effect_unknown", "permission_denied", "modality_ok",
                   "model_alive", "model_responsive"]
    ratio_pool = _unique(boundary_pool([0.8, 1.0], 0.0, 3.0, extra=[0.0, 0.5, 2.0]))
    disk_pool = _unique(boundary_pool([1.0], 0.0, 200.0, extra=[0.0, 99.0]))
    ram_pool = _unique(boundary_pool([0.5], 0.0, 200.0, extra=[0.0, 99.0]))
    dims = [[0, 1, 2, 3, 4, 6], [0, 1, 2, 3, 4, 6], ratio_pool, disk_pool, ram_pool,
            [1, 2, 3, 5], [1, 2, 3, 5]]
    numeric_rows, covered, total, t_used = cover(dims, rng)
    if scale == "quick":
        numeric_rows = numeric_rows[:48]
        covered, total = _count_coverage_values(numeric_rows, dims, t_used)
    catalogue_ids = {s.emergency_id for s in EM.CATALOGUE}
    cases = []
    for bools in itertools.product([False, True], repeat=8):
        for num in numeric_rows:
            cases.append((bools, num))

    def checker(case):
        bools, (repeated, failures, ratio, disk, ram, lt, fl) = case
        s = EM.HealthSignals(repeated_actions=repeated, consecutive_failures=failures,
                             context_ratio=ratio, free_disk_gb=disk, free_ram_gb=ram,
                             **dict(zip(bool_fields, bools, strict=False)))
        d = EM.evaluate(s, loop_threshold=lt, failure_limit=fl)
        want = ref_ladder_kind(s, lt, fl)
        if d.kind.value != want:
            return f"kind={d.kind.value} != documented ladder {want} for {s} lt={lt} fl={fl}"
        if not set(d.emergency_ids) <= catalogue_ids:
            return f"unknown emergency ids {d.emergency_ids}"
        return None

    return run_cases("emergencies", cases, checker,
                     {"bools": "256/256", "numeric_cover": f"t={t_used} {covered}/{total}",
                      "numeric_rows": len(numeric_rows)})


def hunt_breaker(rng, scale, seed):
    result = HuntResult(name="breaker")
    for limit in (1, 3):
        def ref_apply(state, op, _lim=limit):
            count, _last = state
            if op == "F":
                ns = min(count + 1, _lim)
                return (ns, ns >= _lim), None
            return (0, None), None

        def real_apply(obj, op, _lim=limit):
            ret = None
            if op == "F":
                ret = obj.record_failure()
            elif op == "S":
                obj.record_success()
            else:
                obj.reset()
            return (min(obj.consecutive_failures, _lim), ret)

        sub = explore_graph(f"breaker-graph-limit{limit}", (0, None), ["F", "S", "R"],
                            ref_apply, lambda limit=limit: EM.CircuitBreaker(limit), real_apply,
                            key=lambda s: s)
        result.cases += sub.cases
        result.violations += sub.violations
        result.examples += sub.examples[:1]
        result.coverage[f"limit{limit}"] = sub.coverage["transitions"]
    # exhaustive short sequences vs exact counter (return values + exact counts)
    def seq_checker(case):
        limit, seq = case
        br = EM.CircuitBreaker(limit)
        ref = 0
        for op in seq:
            if op == "F":
                ret = br.record_failure()
                ref += 1
                if ret != (ref >= limit):
                    return f"record_failure returned {ret} at count {ref} limit {limit}"
            elif op == "S":
                br.record_success()
                ref = 0
            else:
                br.reset()
                ref = 0
            if (br.consecutive_failures, br.tripped, br.allow_attempt()) != (ref, ref >= limit, ref < limit):
                return f"state drift after {seq} limit={limit}"
        return None

    cases = [(lim, seq) for lim in (1, 3)
             for k in range(0, 8) for seq in itertools.product("FSR", repeat=k)]
    sub = run_cases("breaker-sequences", cases, seq_checker)
    result.cases += sub.cases
    result.violations += sub.violations
    result.examples += sub.examples[:2]
    return result


def hunt_switcher(rng, scale, seed):
    ops = [("begin", None), ("begin", "a:8b"), ("begin", "b:2b"), ("end", None),
           ("switch", "a:8b"), ("switch", "b:2b"), ("switch_em", "a:8b"), ("switch_em", "b:2b")]

    def ref_apply(state, op):
        cur, in_task, pending = state
        name, arg = op
        if name == "begin":
            if in_task:
                return state, "RuntimeError"
            return ((arg if arg else cur), True, pending), None
        if name == "end":
            if pending:
                return (pending, False, None), None
            return (cur, False, pending), None
        if in_task and name == "switch":
            return (cur, True, arg), None
        return (arg, in_task, None), None

    def real_apply(obj, op):
        name, arg = op
        if name == "begin":
            obj.begin_task(arg)
        elif name == "end":
            obj.end_task()
        elif name == "switch":
            obj.request_switch(arg)
        else:
            obj.request_switch(arg, emergency=True)
        return (obj.current_id, obj.in_task, obj.pending_id)

    result = explore_graph("switcher-graph", ("a:8b", False, None), ops, ref_apply,
                           lambda: MD.ModelSwitcher(current_id="a:8b"), real_apply,
                           key=lambda s: s)
    result.name = "switcher"
    # empty target validation (directed micro-cases)
    sub = run_cases("switcher-validation", [("",), (None,)],
                    lambda c: None if _raises_value_error(c[0]) else "empty target accepted")
    result.cases += sub.cases
    result.violations += sub.violations
    result.examples += sub.examples
    return result


def _raises_value_error(target) -> bool:
    try:
        MD.ModelSwitcher().request_switch(target)
        return False
    except ValueError:
        return True
    except Exception:
        return False


def hunt_gate(rng, scale, seed):
    kinds = sorted(CU.ACTION_KINDS) + ["bogus", "", "CLICK", None, 123]
    cats = sorted(CU.CATEGORIES) + ["bogus", "DELETE", None, 5]
    key_classes = [(), ("a",), ("Delete",), ("BACKSPACE",), ("shift", "delete"),
                   ("a", "b", "Delete"), (1,), ("",)]
    cases = list(itertools.product(kinds, cats, ["read_only", "supervised"], key_classes))
    cases += [([], "general", "supervised", ()), ("click", [], "supervised", ()),
              ("click", {}, "read_only", ()), ("key", "general", "supervised", [None])]

    def checker(case):
        if not isinstance(case, tuple) or len(case) != 4:
            return None
        kind, category, mode, keys = case
        if mode not in ("read_only", "supervised"):
            return None  # shrunk out of domain (mode is hunter-controlled)
        action = CU.Action(kind=kind, category=category,
                           keys=tuple(keys) if isinstance(keys, (list, tuple)) else keys)
        try:
            got = CU.PolicyGate(mode).decide(action).verdict
        except Exception as exc:
            return f"decide raised {type(exc).__name__}: {exc} for {case}"
        want = ref_gate(kind, category, mode, action.keys)
        return None if got == want else f"verdict {got} != spec {want} for {case}"

    result = run_cases("gate", cases, checker, {"grid": f"{len(cases)} cartesian+directed"})
    # danger monotonicity, derived from the module's own SENSITIVE set
    rank = {"allow": 0, "review": 1, "block": 2}
    mono_bad = 0
    for kind in CU.MUTATING_KINDS:
        for mode in ("read_only", "supervised"):
            gate = CU.PolicyGate(mode)
            base = rank[gate.decide(CU.Action(kind=kind, category="general", keys=("a",))).verdict]
            sens = rank[gate.decide(CU.Action(kind=kind, category="delete", keys=("a",))).verdict]
            delkey = rank[gate.decide(CU.Action(kind=kind, category="general", keys=("Delete",))).verdict]
            result.cases += 2
            if base > sens or base > delkey:
                mono_bad += 1
                result.examples.append(((kind, mode), "danger monotonicity broken"))
    result.violations += mono_bad
    return result


def _spec_coord_ok(v) -> bool:
    return not (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 1000)


def _spec_keys_ok(a) -> bool:
    return (1 <= len(a.keys) <= 4
            and all(k.strip() and len(k.strip()) <= 32 for k in a.keys))


def _spec_scroll_ok(a) -> bool:
    return (-1000 <= a.dx <= 1000 and -1000 <= a.dy <= 1000 and (a.dx or a.dy))


def _spec_valid(a) -> bool:
    """parse_action contract bounds. Constants asserted mined from source."""
    bounds = {1000, 2000, 4, 32, 500, 5000}
    assert bounds <= set(MINED["computer_use"]), "spec bounds must be mined constants"
    if a.kind not in CU.ACTION_KINDS or a.category not in CU.CATEGORIES:
        return False
    if a.kind in {"click", "move"}:
        if not all(_spec_coord_ok(v) for v in (a.x, a.y)):
            return False
    if a.kind == "type" and not (isinstance(a.text, str) and 1 <= len(a.text) <= 2000):
        return False
    if a.kind == "key" and not _spec_keys_ok(a):
        return False
    if a.kind == "scroll" and not _spec_scroll_ok(a):
        return False
    if a.kind == "wait" and not (0 <= a.duration_ms <= 5000):
        return False
    if not (isinstance(a.reason, str) and len(a.reason) <= 500):
        return False
    return True


def hunt_parse(rng, scale, seed):
    coord_pool = boundary_pool([1000], -2, 1002, extra=[True, False, 1.0, "5", None, []])
    text_pool = ["", "x", "x" * 2000, "x" * 2001, None, 5, []]
    keys_pool = [[], ["a"], ["a", "b", "c", "d"], ["a"] * 5, [""], [" "],
                 ["x" * 32], ["x" * 33], "a", [1], [None], None, ("a",), [" Delete "]]
    scroll_pool = [-1000, -1, 0, 1, 1000, 1001, True, 1.5, "1", None]
    dur_pool = [-1, 0, 1, 500, 5000, 5001, True, None, "500"]
    cat_pool = sorted(CU.CATEGORIES) + ["bogus", "DELETE", None, [], 5]
    reason_pool = ["", "ok", "x" * 500, "x" * 501, None, 5]
    cases: list[dict] = []

    def add_pairwise(dims):
        rows, _c, _t, _tu = cover(dims, rng)
        return rows

    for row in add_pairwise([[ "click", "move"], coord_pool, coord_pool, cat_pool, reason_pool]):
        kind, x, y, cat, reason = row
        cases.append({"type": kind, "x": x, "y": y, "category": cat, "reason": reason})
    for row in add_pairwise([text_pool, cat_pool]):
        cases.append({"type": "type", "text": row[0], "category": row[1]})
    for row in add_pairwise([keys_pool, cat_pool]):
        cases.append({"type": "key", "keys": row[0], "category": row[1]})
    for row in add_pairwise([scroll_pool, scroll_pool, cat_pool]):
        cases.append({"type": "scroll", "dx": row[0], "dy": row[1], "category": row[2]})
    for row in add_pairwise([dur_pool, cat_pool]):
        cases.append({"type": "wait", "duration_ms": row[0], "category": row[1]})
    for row in add_pairwise([cat_pool, reason_pool, [0, 1]]):
        raw = {"type": "done", "category": row[0], "reason": row[1]}
        if row[2]:
            raw["evil"] = 1
        cases.append(raw)
    # type-field jungle against a valid base payload
    for tval in [None, 5, [], "bogus", "CLICK", True]:
        cases.append({"type": tval, "x": 1, "y": 1})
    # unknown-field metamorphic on known-valid templates
    for tmpl in [
        {"type": "click", "x": 1, "y": 2}, {"type": "type", "text": "hi"},
        {"type": "key", "keys": ["a"]}, {"type": "scroll", "dy": 5},
        {"type": "wait"}, {"type": "done"}, {"type": "move", "x": 0, "y": 0},
    ]:
        cases.append(dict(tmpl, evil=1, _expect_raise=True))

    def checker(raw):
        expect_raise = bool(raw.get("_expect_raise")) if isinstance(raw, dict) else False
        raw = {k: v for k, v in raw.items() if k != "_expect_raise"}
        try:
            action = CU.parse_action(raw)
        except CU.ComputerUseError:
            return None  # raising is correct for invalid input AND for _expect_raise cases
        except Exception as exc:
            return f"raised {type(exc).__name__} (not ComputerUseError): {exc} raw={raw!r}"
        if expect_raise:
            return f"unknown field accepted: {raw!r}"
        return None if _spec_valid(action) else f"out-of-spec action {action!r} from {raw!r}"

    return run_cases("parse", cases, checker, {"cases": "pairwise per kind + directed"})


def hunt_pixels(rng, scale, seed):
    widths = [1, 2, 3, 4, 5, 7, 10, 100, 999, 1000, 1001, 1920, 3333, 10 ** 6]
    cases = [(w, x) for w in widths for x in range(0, 1001)]
    cases += [("chain", w) for w in widths]
    cases += [("invalid", w) for w in (0, -1, -100)]

    def checker(case):
        if case[0] == "chain":
            w = case[1]
            prev = -1
            for x in range(0, 1001):
                px, _ = CU.to_pixels(CU.Action(kind="click", x=x, y=0), w, w)
                if px < prev:
                    return f"non-monotone at w={w} x={x}"
                prev = px
            return None
        if case[0] == "invalid":
            try:
                CU.to_pixels(CU.Action(kind="click", x=1, y=1), case[1], 100)
                return f"width {case[1]} accepted"
            except CU.ComputerUseError:
                return None
            except Exception as exc:
                return f"wrong exception {type(exc).__name__}"
        w, x = case
        px, py = CU.to_pixels(CU.Action(kind="click", x=x, y=1000 - x), w, w)
        if not (0 <= px <= w - 1 and 0 <= py <= w - 1):
            return f"out of frame w={w} x={x} -> ({px},{py})"
        if x == 0 and px != 0:
            return "left endpoint moved"
        if x == 1000 and px != w - 1:
            return "right endpoint moved"
        return None

    return run_cases("pixels", cases, checker, {"x": "0..1000 exhaustive", "widths": len(widths)})


class _FakeScreen:
    def capture(self):
        return CU.ScreenFrame(b"frame", 100, 100, 0)


class _FakeModel:
    def __init__(self, script, repeat_last=False):
        self.script = list(script)
        self.repeat_last = repeat_last
        self.last = {"type": "done"}

    def propose(self, frame, goal, history):
        if self.script:
            self.last = self.script.pop(0)
        elif not self.repeat_last:
            return {"type": "done"}
        if isinstance(self.last, Exception):
            raise self.last
        return self.last


class _FakeExec:
    def __init__(self, fail_at=None):
        self.calls = []
        self.fail_at = fail_at

    def execute(self, action, width, height):
        if self.fail_at is not None and len(self.calls) == self.fail_at:
            raise RuntimeError("executor died")
        self.calls.append(action)


def _script_for(cls):
    wait = {"type": "wait", "duration_ms": 1}
    done = {"type": "done"}
    click = {"type": "click", "x": 1, "y": 1}
    sens = {"type": "click", "x": 1, "y": 1, "category": "delete"}
    return {
        "done": ([done], False), "waits_done": ([wait, wait, done], False),
        "never_done": ([wait], True), "invalid": ([{"type": "bogus"}], False),
        "model_raises": ([RuntimeError("model down")], False),
        "mutating": ([click, done], False), "sensitive": ([sens, done], False),
    }[cls]


def hunt_sessions(rng, scale, seed):
    approvers = {
        "none": None, "true": (lambda a, r: True), "false": (lambda a, r: False),
        "raising": _raise_approver,
    }
    dims = [["done", "waits_done", "never_done", "invalid", "model_raises", "mutating", "sensitive"],
            ["read_only", "supervised"], list(approvers), [1, 2, 5, 50], [None, 0, 1]]
    cases = cartesian(dims, cap=100000) or []

    def checker(case):
        script_cls, mode, appr_cls, max_steps, fail_at = case
        script, repeat = _script_for(script_cls)
        executor = _FakeExec(fail_at=fail_at)
        session = CU.ComputerUseSession(
            screen=_FakeScreen(), model=_FakeModel(script, repeat_last=repeat),
            executor=executor, gate=CU.PolicyGate(mode, approver=approvers[appr_cls]),
            max_steps=max_steps)
        try:
            result = session.run("goal")
        except Exception as exc:
            return f"run() raised {type(exc).__name__}: {exc} case={case}"
        if result.steps != len(result.history) or len(executor.calls) != len(result.history):
            return f"accounting drift steps={result.steps} hist={len(result.history)} exec={len(executor.calls)}"
        if [a["step"] for a in result.audit] != list(range(1, len(result.audit) + 1)):
            return "audit steps not contiguous"
        if result.outcome not in {"completed", "blocked", "step_limit", "interrupted",
                                  "screen_failed", "model_failed", "invalid_action",
                                  "execution_failed"}:
            return f"unknown outcome {result.outcome!r}"
        for action in executor.calls:
            if CU.PolicyGate(mode).decide(action).verdict == "block":
                return f"blocked action executed: {action}"
            if mode == "read_only" and action.kind in CU.MUTATING_KINDS:
                return f"mutating action executed in read_only: {action}"
            sensitive = (action.category in CU.SENSITIVE_CATEGORIES
                         or {k.casefold() for k in action.keys if isinstance(k, str)}
                         & {"delete", "backspace"})
            if sensitive and appr_cls != "true":
                return f"sensitive action executed with approver={appr_cls}"
        return None

    return run_cases("sessions", cases, checker, {"cartesian": f"{len(cases)} combinations"})


def _raise_approver(action, reason):
    raise RuntimeError("approver died")


# --- GGUF grammar + oracle -------------------------------------------------

def _enc_string(text: str) -> bytes:
    raw = str(text).encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _enc_value(vtype: int, val) -> bytes:
    if vtype == 8:
        return _enc_string(val)
    if vtype == 9:
        _tag, etype, vals = val
        return struct.pack("<IQ", etype, len(vals)) + b"".join(_enc_value(etype, v) for v in vals)
    fmt = MD._INT_FORMATS.get(vtype)
    if fmt:
        return struct.pack(fmt, val)
    if vtype == 6:
        return struct.pack("<f", val)
    if vtype == 12:
        return struct.pack("<d", val)
    if vtype == 7:
        return bytes([1 if val else 0])
    return b"\x00" * MD._FIXED_SIZES.get(vtype, 0)


def _gguf_blob(spec, kv_count=None) -> bytes:
    parts = []
    for key, vtype, val in spec:
        parts.append(_enc_string(key) + struct.pack("<I", vtype) + _enc_value(vtype, val))
    count = len(spec) if kv_count is None else kv_count
    return b"GGUF" + struct.pack("<IQQ", 3, 0, count) + b"".join(parts)


def _gguf_oracle(spec):
    name, arch, ctx = "", "", 0
    for key, _vt, val in spec:
        if key == "general.name" and isinstance(val, str):
            name = val[:160]
        elif key == "general.architecture" and isinstance(val, str):
            arch = val[:80]
        elif key.endswith("context_length") and isinstance(val, int) \
                and not isinstance(val, bool) and val > 0:
            ctx = int(val)
    return name, arch, ctx


def _gguf_filler_value(rng, vt):
    if vt == 8:
        return rng.choice(["s", "hello", ""])
    elif vt in (6, 12):
        return rng.choice([0.5, -1.25, 3.0])
    elif vt == 7:
        return rng.choice([0, 1])
    elif vt in (1, 3, 5, 11):
        return rng.choice([-5, 0, 7])
    return rng.choice([0, 1, 7, 65535])


def _gguf_cases(rng, scale, seed):
    fixed_types = sorted(MD._FIXED_SIZES.keys())
    name_pool = ["", "m", "café-モデル", "x" * 159, "x" * 160, "x" * 161, "n" * 300]
    ctx_pool = [0, 1, -1, 512, 4096, 32768, 131072, 2 ** 32, 2 ** 64 - 1]
    ctx_keys = ["llama.context_length", "qwen3.context_length", "x.context_length"]
    cases: list = []
    for _ in range(_pick(scale, 800, 250)):
        spec = [("general.name", 8, rng.choice(name_pool)),
                ("general.architecture", 8, rng.choice(name_pool[:4]))]
        if rng.random() < 0.85:
            if rng.random() < 0.5:
                spec.append((rng.choice(ctx_keys), 10, rng.choice(ctx_pool)))
            else:
                spec.append((rng.choice(ctx_keys), 5, rng.choice([0, 1, 4096, -1, -8192])))
        for i in range(rng.randrange(0, 5)):
            vt = rng.choice(fixed_types + [8])
            spec.append((f"filler.{i}", vt, _gguf_filler_value(rng, vt)))
        if rng.random() < 0.4:
            spec.append(("filler.arr", 9, ("arr", 4, [1, 2, 3])))
        if rng.random() < 0.3:
            spec.append(("filler.arrs", 9, ("arr", 8, ["aa", "bb"])))
        perm = rng.randrange(0, 10 ** 6) if rng.random() < 0.5 else -1
        cases.append(("oracle", tuple(spec), perm))
    rich_specs = [
        (("general.name", 8, "prefix-model"), ("llama.context_length", 10, 8192),
         ("filler.arr", 9, ("arr", 4, [1, 2, 3]))),
        (("general.architecture", 8, "llama"), ("qwen3.context_length", 4, 4096),
         ("general.name", 8, "second-model-8b")),
    ]
    blobs = [(_gguf_blob(spec), _gguf_oracle(spec)) for spec in rich_specs]
    for idx, (blob, _want) in enumerate(blobs):
        for offset in range(len(blob) + 1):
            cases.append(("prefix", idx, offset))
    for depth in _unique(boundary_pool([32], 0, 6000, extra=[100, 1000, 5000])):
        cases.append(("nest", depth))
    for fake_seed in range(_pick(scale, 3000, 1000)):
        cases.append(("garbage", seed * 100000 + fake_seed, rng.choice([0, 1, 23, 24, 25, 100, 300])))
    for count in [0, 1, 2, 3, 511, 512, 513, 10 ** 6, 2 ** 64 - 1]:
        cases.append(("kvcount", count))
    for vt in [13, 999, 2 ** 32 - 1]:
        cases.append(("badtype", vt))
    return cases, blobs


def _gguf_check_oracle(case, blobs):
    _k, spec, perm = case
    lst = list(spec)
    if perm >= 0:
        random.Random(perm).shuffle(lst)
    try:
        blob = _gguf_blob(lst)
    except Exception:
        return None  # shrunk into a non-encodable spec: not a product case
    r = MD.parse_gguf_bytes(blob)
    if r is None:
        return "valid blob parsed as None"
    want = _gguf_oracle(spec)
    got = (r.name, r.architecture, r.context_tokens)
    if got != want or not r.metadata_ok:
        return f"oracle mismatch got={got} ok={r.metadata_ok} want={want}"
    return None


def _gguf_check_prefix(case, blobs):
    _k, idx, offset = case
    blob, want = blobs[idx]
    r = MD.parse_gguf_bytes(blob[:offset])
    if r is None:
        return None
    if len(r.name) > 160 or len(r.architecture) > 80 or r.context_tokens < 0:
        return f"field caps broken at prefix {offset}"
    if r.metadata_ok and (r.name, r.architecture, r.context_tokens) != want:
        return f"prefix {offset}: metadata_ok but fields != full parse"
    return None


def _gguf_check_nest(case, blobs):
    depth = case[1]
    blob = b"GGUF" + struct.pack("<IQQ", 3, 0, 1)
    blob += _enc_string("x") + struct.pack("<I", 9)
    for _ in range(depth):
        blob += struct.pack("<IQ", 9, 1)
    blob += struct.pack("<IQ", 0, 1) + b"\x07"
    r = MD.parse_gguf_bytes(blob)
    if r is None:
        return "nested blob parsed as None"
    # blob depth D nests D+1 arrays; deepest parser call is D+1, cap is >32
    if depth > 31 and r.metadata_ok:
        return f"depth {depth} nesting accepted as ok"
    if depth <= 31 and not r.metadata_ok:
        return f"depth {depth} nesting wrongly rejected"
    return None


def _gguf_check_garbage(case, blobs):
    _k, fake_seed, length = case
    r = random.Random(fake_seed)
    data = b"GGUF" + bytes(r.randrange(256) for _ in range(length))
    got = MD.parse_gguf_bytes(data)
    if got is not None and (got.context_tokens < 0 or len(got.name) > 160):
        return "garbage produced insane fields"
    return None


def _gguf_check_kvcount(case, blobs):
    count = case[1]
    spec = (("general.name", 8, "m"), ("llama.context_length", 10, 2048))
    r = MD.parse_gguf_bytes(_gguf_blob(spec, kv_count=count))
    if r is None:
        return "kvcount blob parsed as None"
    if count > 2:
        return None if not r.metadata_ok else "huge kv_count claimed ok"
    want = _gguf_oracle(spec[:count])
    if r.metadata_ok and (r.name, r.architecture, r.context_tokens) != want:
        return "kvcount partial fields wrong"
    return None


def _gguf_check_badtype(case, blobs):
    vt = case[1]
    blob = _gguf_blob((("general.name", vt, 0),))
    r = MD.parse_gguf_bytes(blob)
    if r is None or r.metadata_ok:
        return f"bad vtype {vt} not fail-soft"
    return None


_GGUF_NEED = {"oracle": 3, "prefix": 3, "nest": 2, "garbage": 3, "kvcount": 2, "badtype": 2}
_GGUF_CHECKERS = {"oracle": _gguf_check_oracle, "prefix": _gguf_check_prefix,
                  "nest": _gguf_check_nest, "garbage": _gguf_check_garbage,
                  "kvcount": _gguf_check_kvcount, "badtype": _gguf_check_badtype}


def _gguf_violation(case, blobs):
    if not isinstance(case, tuple) or not case:
        return None  # shrunk below case shape: not a product case
    fn = _GGUF_CHECKERS.get(case[0])
    if fn is None or len(case) < _GGUF_NEED[case[0]]:
        return None
    try:
        return fn(case, blobs)
    except RecursionError:
        return f"RecursionError escaped parser on {case[0]}"
    except Exception as exc:
        return f"parser raised {type(exc).__name__}: {exc} case={case[0]}"


def hunt_gguf(rng, scale, seed):
    cases, blobs = _gguf_cases(rng, scale, seed)
    return run_cases("gguf", cases, lambda case: _gguf_violation(case, blobs),
                     {"prefixes": "every offset of 2 rich blobs",
                      "nest_depths": "boundary around mined cap 32"})


def _classify_size_params(size):
    gb = size / (1024 ** 3)
    return 2.0 if gb <= 2.2 else 4.0 if gb <= 5.5 else 7.0 if gb <= 9.0 else 14.0 if gb <= 16 else 32.0


def _classify_violation(case):
    p, suffix, size, upper = case
    base = f"model-{p!r}b" if p is not None else "modelplain"
    name = (base + suffix)
    if upper:
        name = name.upper()
    params, vision, code, tier = MD.classify(name, size)
    want_params = float(p) if p is not None else (_classify_size_params(size) if size > 0 else 0.0)
    if params != want_params:
        return f"params {params} != oracle {want_params} name={name} size={size}"
    want_vision = "vl" in suffix
    if vision != want_vision:
        return f"vision {vision} != {want_vision} name={name}"
    if code != ("coder" in suffix):
        return f"code mismatch name={name}"
    want_tier = "vision" if want_vision else (
        "fast" if want_params and want_params <= 3.5 else
        "heavy" if want_params > 14.0 else "smart")
    if tier != want_tier:
        return f"tier {tier} != {want_tier} name={name} params={params}"
    return None


def hunt_classify(rng, scale, seed):
    planted = [None, 0.5, 2.0, 3.5, math.nextafter(3.5, math.inf), math.nextafter(3.5, -math.inf),
               8.0, 14.0, math.nextafter(14.0, math.inf), 32.0]
    suffixes = ["", "-vl", "-coder", "-instruct", "-vl-coder"]
    sizes = _unique(boundary_pool([2.2, 5.5, 9.0, 16.0], 0, 2 ** 40, extra=[0])) + \
        [int(g * 1024 ** 3) for g in (2.2, 5.5, 9.0, 16.0)] + \
        [int(g * 1024 ** 3) + d for g in (2.2, 5.5, 9.0, 16.0) for d in (-1, 1)]
    dims = [planted, suffixes, sizes, [0, 1]]
    rows, covered, total, t_used = cover(dims, rng)
    result = run_cases("classify", rows, _classify_violation, {"pairwise": f"t={t_used} {covered}/{total}"})
    # monotone size sweep for number-free names
    prev = -1.0
    for size in sorted(set(sizes)):
        params, *_ = MD.classify("plainmodel", size)
        result.cases += 1
        if params < prev:
            result.violations += 1
            result.examples.append(((size,), "size->params non-monotone"))
        prev = max(prev, params)
    return result


def _model(**kw):
    base = dict(name="m-8b", provider_id="p", source="disk", running=False,
                size_bytes=0, context_tokens=0, has_vision=False, has_code=False,
                header_ok=True)
    base.update(kw)
    return MD.LocalModel(**base)


def _selection_justified(header_ok, vision, code, need_v, need_c, cap, size):
    return (not header_ok or (need_v and not vision) or (need_c and not code)
            or (cap > 0 and size and size / (1024 ** 3) > cap))


def _selection_selected_violation(m, req, sm, ctx, min_ctx, size, vision, code,
                                  header_ok, need_v, need_c, cap):
    if not header_ok:
        return "corrupt model selected"
    if need_v and not vision:
        return "vision need ignored"
    if need_c and not code:
        return "code need ignored"
    if cap > 0 and size and size / (1024 ** 3) > cap:
        return "size cap violated (exact bytes)"
    if min_ctx > 0:
        sibling = MD.select_models([dataclasses.replace(m, context_tokens=min_ctx)],
                                   req)[0].score
        if ctx == 0 and not (sm.score < sibling):
            return "unknown context not penalised vs meeting minimum"
    return None


def _selection_violation(case):
    ctx, min_ctx, size, vision, code, header_ok, running, need_v, need_c, cap = case
    m = _model(context_tokens=ctx, size_bytes=size, has_vision=vision,
               has_code=code, header_ok=header_ok, running=running)
    req = MD.Requirements(min_context_tokens=min_ctx, need_vision=need_v,
                          need_code=need_c, max_size_gb=cap)
    sel = MD.select_models([m], req)
    if not sel:
        # exclusion must be justified by a hard filter
        justified = _selection_justified(header_ok, vision, code, need_v, need_c, cap, size)
        return None if justified else "model excluded without a hard-filter reason"
    return _selection_selected_violation(
        m, req, sel[0], ctx, min_ctx, size, vision, code, header_ok, need_v, need_c, cap)


def _selection_perm_violation(crng):
    models = [_model(name=f"m-{i}", provider_id=crng.choice(["a", "b"]),
                     context_tokens=crng.choice([0, 4096, 32768]),
                     size_bytes=crng.choice([0, 10 ** 9]),
                     has_vision=crng.random() < 0.5, header_ok=True)
              for i in range(crng.randrange(1, 9))]
    req = MD.Requirements(min_context_tokens=crng.choice([0, 8192]))
    out1 = MD.select_models(models, req)
    keys = [(-s.score, s.model.provider_id, s.model.name) for s in out1]
    if keys != sorted(keys):
        return "selection output not sorted by (-score, provider, name)"
    shuffled = list(models)
    crng.shuffle(shuffled)
    out2 = MD.select_models(shuffled, req)
    if [s.model.model_id for s in out1] != [s.model.model_id for s in out2]:
        return "selection not permutation-invariant"
    return None


def _selection_ctxchain_violation(crng):
    base = _model(has_vision=crng.random() < 0.5, running=crng.random() < 0.5,
                  size_bytes=crng.choice([0, 2 * 10 ** 9]))
    min_ctx = crng.choice([0, 4096])
    scores = []
    for ctx in [0, 1, 2048, 4095, 4096, 8192, 32768, 131072]:
        sel = MD.select_models([dataclasses.replace(base, context_tokens=ctx)],
                               MD.Requirements(min_context_tokens=min_ctx))
        scores.append(sel[0].score if sel else None)
    present = [s for s in scores if s is not None]
    if present != sorted(present):
        return f"score non-monotone in context: {scores}"
    return None


def _selection_chain_violation(case, seed):
    kind, idx = case
    crng = random.Random(seed * 7919 + idx * 131 + (0 if kind == "perm" else 17))
    if kind == "perm":
        return _selection_perm_violation(crng)
    return _selection_ctxchain_violation(crng)


def hunt_selection(rng, scale, seed):
    dims = [
        [0, 1, 2047, 2048, 4095, 4096, 8192, 131072],          # context
        [0, 4096],                                              # min_context
        [0, 1024**3 - 1, 1024**3, 1024**3 + 1, 4 * 1024**3, 9 * 1024**3],  # size bytes
        [False, True], [False, True], [False, True], [False, True],        # vision/code/header/running
        [False, True], [False, True],                          # need_vision/need_code
        [0.0, 1.0, 4.0],                                       # max_size_gb
    ]
    rows, covered, total, t_used = cover(dims, rng)
    result = run_cases("selection", rows, _selection_violation,
                       {"pairwise": f"t={t_used} {covered}/{total}", "rows": len(rows)})
    # sorting + permutation + score-monotonicity chains
    chain_cases = [("perm", i) for i in range(_pick(scale, 200, 60))] + \
                  [("ctxchain", i) for i in range(_pick(scale, 120, 40))]
    sub = run_cases("selection-chains", chain_cases,
                    lambda case: _selection_chain_violation(case, seed))
    result.cases += sub.cases
    result.violations += sub.violations
    result.examples += sub.examples
    return result


def _merge_group_violation(crng):
    groups = []
    for _ in range(crng.randrange(1, 4)):
        group = []
        for _ in range(crng.randrange(0, 8)):
            group.append(_model(
                name=crng.choice(["a-8b", "b-2b", "c-7b"]),
                provider_id=crng.choice(["ollama", "lmstudio"]),
                running=crng.random() < 0.5, size_bytes=crng.randrange(1, 10 ** 6)))
        groups.append(group)
    merged = MD.merge_models(*groups)
    keys = [(m.provider_id, m.name) for m in merged]
    if len(keys) != len(set(keys)):
        return "merge produced duplicate keys"
    flat = [m for g in groups for m in g]
    expect = []
    for m in flat:
        if (m.provider_id, m.name) not in expect:
            expect.append((m.provider_id, m.name))
    if keys != expect:
        return "merge order is not first-seen"
    for m in merged:
        same = [x for x in flat if (x.provider_id, x.name) == (m.provider_id, m.name)]
        if m.running != any(x.running for x in same):
            return "merge lost the running entry"
    return None


def _verify_violation(idx):
    # verify: header_ok x reply class x runner class, generated
    header_ok = idx % 2 == 0
    reply = ["OK", "", "   ", None, "0"][idx % 5]
    calls = []

    def runner(model, prompt, _r=reply):
        calls.append(1)
        return _r

    m = _model(header_ok=header_ok)
    r = MD.verify_model_load(m, runner)
    if not header_ok:
        if calls:
            return "runner called for corrupt model"
        return None if not r.ok else "corrupt model verified ok"
    want = bool(reply and str(reply).strip())
    return None if r.ok == want else f"verify reply={reply!r} ok={r.ok} want={want}"


def _merge_verify_violation(case, seed):
    kind, idx = case
    if kind == "merge":
        crng = random.Random(seed * 104729 + idx)
        return _merge_group_violation(crng)
    return _verify_violation(idx)


def hunt_merge_verify(rng, scale, seed):
    cases = [("merge", i) for i in range(_pick(scale, 500, 150))] + \
            [("verify", i) for i in range(40)]
    return run_cases("merge-verify", cases,
                     lambda case: _merge_verify_violation(case, seed),
                     {"fuzz": "seeded groups + reply table"})


def _scan_blob(name):
    return _gguf_blob([("general.name", 8, name),
                       ("llama.context_length", 10, 4096)])


def _scan_tree(tmp, with_link):
    root = Path(tmp) / "r"
    (root / "a" / "b").mkdir(parents=True)
    (root / ".git").mkdir()
    home = Path(tmp) / "home"
    home.mkdir()
    (root / "top-8b.gguf").write_bytes(_scan_blob("top-8b"))
    (root / "a" / "mid-8b.gguf").write_bytes(_scan_blob("mid-8b"))
    (root / "a" / "b" / "deep-8b.gguf").write_bytes(_scan_blob("deep-8b"))
    (root / ".git" / "hid-8b.gguf").write_bytes(_scan_blob("hid-8b"))
    if with_link:
        (root / "a" / "link-8b.gguf").symlink_to(root / "a" / "mid-8b.gguf")
    return root, home


def _scan_caps_violation(res, max_files, max_models):
    if len(res.models) > max_models:
        return f"models {len(res.models)} > cap {max_models}"
    if res.scanned_files > max_files:
        return f"scanned {res.scanned_files} > cap {max_files}"
    if res.truncated and res.scanned_files < max_files and len(res.models) < max_models:
        return "truncated dishonestly (no cap binding)"
    return None


def _scan_names_violation(res, max_depth, max_files, max_models):
    names = {m.name for m in res.models}
    if "hid-8b" in names:
        return "model inside .git was scanned"
    if "link-8b" in names:
        return "symlinked model file was scanned"
    generous = max_files >= 100000 and max_models >= 100
    if generous:
        if "top-8b" not in names:
            return "top-level model missed with generous caps"
        if max_depth >= 1 and "mid-8b" not in names:
            return "mid model missed at depth>=1"
        if max_depth >= 2 and "deep-8b" not in names:
            return "deep model missed at depth>=2"
        if max_depth == 0 and "mid-8b" in names:
            return "depth cap ignored"
    return None


def _scan_violation(case):
    max_depth, max_files, max_models, with_link = case
    with tempfile.TemporaryDirectory() as tmp:
        root, home = _scan_tree(tmp, with_link)
        res = MD.scan_disk_models(extra_roots=[root], home=home, max_depth=max_depth,
                                  max_files=max_files, max_models=max_models)
        detail = _scan_caps_violation(res, max_files, max_models)
        if detail is not None:
            return detail
        detail = _scan_names_violation(res, max_depth, max_files, max_models)
        if detail is not None:
            return detail
        res2 = MD.scan_disk_models(extra_roots=[root], home=home, max_depth=max_depth,
                                   max_files=max_files, max_models=max_models)
        sig1 = [(m.provider_id, m.name, m.context_tokens, m.header_ok) for m in res.models]
        sig2 = [(m.provider_id, m.name, m.context_tokens, m.header_ok) for m in res2.models]
        if sig1 != sig2:
            return "scan not deterministic"
        return None


def hunt_scan(rng, scale, seed):
    dims = [[0, 1, 2, 8], [0, 1, 3, 10, 100000], [0, 1, 2, 100], [0, 1]]
    cases = cartesian(dims, cap=100000) or []
    return run_cases("scan", cases, _scan_violation, {"grid": f"{len(cases)} cap/depth/symlink combinations"})


def _garbage(rng, depth=0):
    scalars = [None, True, False, 0, -1, 1.5, float("inf"), float("nan"), "x", 8192]
    if depth > 3 or rng.random() < 0.4:
        return rng.choice(scalars)
    if rng.random() < 0.5:
        return [_garbage(rng, depth + 1) for _ in range(rng.randrange(0, 4))]
    keys = ["data", "models", "id", "name", "size", "max_context_length", "context_length"]
    return {rng.choice(keys): _garbage(rng, depth + 1) for _ in range(rng.randrange(0, 4))}


def _loopback_conjuncts_hold(url) -> bool:
    """Independent loopback spec: http + literal loopback IP + allowed port +
    no userinfo/query/fragment. Returns True iff url is acceptable."""
    import ipaddress
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(url))
        ip = ipaddress.ip_address(p.hostname or "")
        return (p.scheme == "http" and ip.is_loopback
                and p.port in MD._ALLOWED_LOOPBACK_PORTS
                and not p.username and not p.password and not p.query and not p.fragment)
    except (ValueError, TypeError):
        return False


def _parsers_garbage(seed, scale):
    def garbage_checker(fake_seed):
        grng = random.Random(fake_seed)
        data = _garbage(grng)
        try:
            outs = (MD.parse_openai_models("p", data, "http://127.0.0.1:8000"),
                    MD.parse_ollama_tags(data, "http://127.0.0.1:11434"))
        except Exception as exc:
            return f"parser raised {type(exc).__name__}: {exc}"
        for models in outs:
            if len(models) > 256:
                return "parser exceeded 256 cap"
            for m in models:
                if not (m.name and len(m.name) <= 160 and m.name == m.name.strip()):
                    if len(m.name) != 160:
                        return f"insane name {m.name!r}"
                if isinstance(m.context_tokens, bool) or m.context_tokens < 0:
                    return f"insane context {m.context_tokens!r}"
                if not m.running:
                    return "parser model not marked running"
        return None

    return run_cases("parsers-garbage",
                     [seed * 100003 + i for i in range(_pick(scale, 3000, 900))],
                     garbage_checker)


_HINT_KEYS = ("max_context_length", "context_length", "max_model_len", "context_tokens")


def _context_hint_oracle(item):
    # first positive numeric (non-bool, finite int) by key order
    for k in _HINT_KEYS:
        v = item.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        try:
            iv = int(v)
        except (OverflowError, ValueError):
            continue
        if iv > 0:
            return iv
    return 0


def _parsers_hint(seed, scale):
    value_pool = [0, 1, -1, 8192, 2 ** 31, float("inf"), float("nan"), 0.5, 8192.9,
                  True, False, "8192", None, -0.5]
    hint_cases = []
    for _i, kv in enumerate(itertools.product(range(len(value_pool)), repeat=1)):
        hint_cases.append((("max_context_length", value_pool[kv[0]]),))
    crng = random.Random(seed ^ 0x1117)
    for _ in range(_pick(scale, 1500, 500)):
        n = crng.randrange(0, 5)
        hint_cases.append(tuple((crng.choice(_HINT_KEYS), crng.choice(value_pool))
                                for _ in range(n)))

    def hint_checker(case):
        item = dict(case)
        try:
            got = MD._context_hint(item)
        except Exception as exc:
            return f"_context_hint raised {type(exc).__name__}: {exc} item={item!r}"
        want = _context_hint_oracle(item)
        return None if got == want else f"hint {got} != oracle {want} item={item!r}"

    return run_cases("context-hint", hint_cases, hint_checker)


def _parsers_loopback(rng, scale, seed):
    # loopback component space (pairwise) + probe behaviour
    dims = [
        ["http", "https", "HTTP", ""],
        ["127.0.0.1", "127.0.0.2", "::1", "8.8.8.8", "localhost", "127.0.0.1.evil.com", "0x7f000001"],
        ["11434", "8000", "9999", "0", "99999", "abc", ""],
        ["", "user@", "user:pw@"],
        ["/v1/models", ""],
        ["", "?x=1"],
        ["", "#f"],
    ]
    rows, covered, total, t_used = cover(dims, rng)

    def loopback_checker(row):
        scheme, host, port, userinfo, path, query, frag = row
        host_part = f"[{host}]" if ":" in host else host
        url = f"{scheme}://{userinfo}{host_part}"
        if port:
            url += f":{port}"
        url += path + query + frag
        try:
            accepted = MD._loopback_ok(url)
        except Exception as exc:
            return f"_loopback_ok raised {type(exc).__name__} on {url!r}"
        if accepted and not _loopback_conjuncts_hold(url):
            return f"accepted non-conforming URL {url!r}"
        if _loopback_conjuncts_hold(url) and not accepted:
            return f"rejected conforming URL {url!r}"
        return None

    sub = run_cases("loopback", rows, loopback_checker,
                    {"pairwise": f"t={t_used} {covered}/{total}"})
    return sub, f"t={t_used} {covered}/{total}"


def _merge_sub(result, sub):
    result.cases += sub.cases
    result.violations += sub.violations
    result.examples += sub.examples[:1]


def hunt_parsers(rng, scale, seed):
    result = HuntResult(name="parsers")
    _merge_sub(result, _parsers_garbage(seed, scale))
    _merge_sub(result, _parsers_hint(seed, scale))
    sub, loopback_cov = _parsers_loopback(rng, scale, seed)
    _merge_sub(result, sub)
    result.coverage = {"garbage_fuzz": str(_pick(scale, 3000, 900)),
                       "loopback_pairs": loopback_cov}
    return result


HUNTS = [
    ("estimate", hunt_estimate),
    ("extractive", hunt_extractive),
    ("context", hunt_context),
    ("carryover", hunt_carryover),
    ("handoff", hunt_handoff),
    ("emergencies", hunt_emergencies),
    ("breaker", hunt_breaker),
    ("switcher", hunt_switcher),
    ("gate", hunt_gate),
    ("parse", hunt_parse),
    ("pixels", hunt_pixels),
    ("sessions", hunt_sessions),
    ("gguf", hunt_gguf),
    ("classify", hunt_classify),
    ("selection", hunt_selection),
    ("merge-verify", hunt_merge_verify),
    ("scan", hunt_scan),
    ("parsers", hunt_parsers),
]


# ===========================================================================
# Mutant self-test: planted faults the hunts must kill
# ===========================================================================

def _restore(obj, name, old):
    def _r():
        setattr(obj, name, old)
    return _r


def _patch_estimate():
    orig = CM.estimate_tokens
    CM.estimate_tokens = lambda t: orig(t) + (1 if t else 0)
    return _restore(CM, "estimate_tokens", orig)


def _patch_usable():
    orig = CM.ContextManager.usable_tokens
    CM.ContextManager.usable_tokens = property(
        lambda self: orig.fget(self) + (1 if self.context_tokens else 0))
    return _restore(CM.ContextManager, "usable_tokens", orig)


def _patch_gate():
    orig = CU.PolicyGate.decide
    def mutant(self, action):
        if not isinstance(action.kind, str) or action.kind not in CU.ACTION_KINDS:
            return CU.GateDecision("allow", "mutant-allow")
        return orig(self, action)
    CU.PolicyGate.decide = mutant
    return _restore(CU.PolicyGate, "decide", orig)


def _patch_ladder():
    orig = EM.evaluate
    def mutant(s, loop_threshold=3, failure_limit=3):
        if s.repeated_actions >= loop_threshold and not s.user_interrupted:
            return EM.Decision(EM.DecisionKind.CONTINUE, ("mutant",))
        return orig(s, loop_threshold=loop_threshold, failure_limit=failure_limit)
    EM.evaluate = mutant
    return _restore(EM, "evaluate", orig)


def _patch_gguf():
    orig = MD.parse_gguf_bytes
    def mutant(buf):
        r = orig(buf)
        return dataclasses.replace(r, metadata_ok=True) if r is not None else r
    MD.parse_gguf_bytes = mutant
    return _restore(MD, "parse_gguf_bytes", orig)


def _patch_breaker():
    orig = EM.CircuitBreaker.tripped
    EM.CircuitBreaker.tripped = property(lambda self: self.consecutive_failures > self.limit)
    return _restore(EM.CircuitBreaker, "tripped", orig)


MUTANTS = [
    ("estimate+1", _patch_estimate, ["estimate"]),
    ("usable+1", _patch_usable, ["context"]),
    ("gate-unknown-allow", _patch_gate, ["gate"]),
    ("ladder-swap", _patch_ladder, ["emergencies"]),
    ("gguf-ok-flip", _patch_gguf, ["gguf"]),
    ("breaker-off-by-one", _patch_breaker, ["breaker"]),
]

_HUNT_BY_NAME = dict(HUNTS)


def run_self_test(seed: int, only=None) -> dict:
    """Apply each planted mutant, run its hunt (quick), report kill/survive."""
    outcomes = {}
    for name, patch, hunt_names in MUTANTS:
        if only and name not in only:
            continue
        restore = patch()
        killed = False
        detail = ""
        try:
            for hn in hunt_names:
                try:
                    res = _HUNT_BY_NAME[hn](_rng_for(hn, seed), "quick", seed)
                except Exception as exc:
                    detail = f"{hn} crashed under mutant: {type(exc).__name__}: {exc}"
                    break
                if res.violations > 0:
                    killed = True
                    detail = f"{hn}: {res.violations} violations, e.g. {res.examples[:1]}"
                    break
        finally:
            restore()
        outcomes[name] = {"killed": killed, "detail": detail}
    return outcomes


# ===========================================================================
# Line coverage of subject modules (measurement only, settrace-based)
# ===========================================================================

class _LineTracer:
    """Counts executed lines in subject files via sys.settrace."""

    def __init__(self, paths):
        self.files = {str(Path(pth).resolve()) for pth in paths}
        self.hits = {f: set() for f in self.files}
        self._resolve_cache: dict[str, str] = {}

    def _resolve(self, name):
        hit = self._resolve_cache.get(name)
        if hit is None:
            try:
                hit = str(Path(name).resolve())
            except Exception:
                hit = name
            self._resolve_cache[name] = hit
        return hit

    def _global(self, frame, event, arg):
        if event != "call":
            return None
        fn = self._resolve(frame.f_code.co_filename)
        return self._local if fn in self.files else None

    def _local(self, frame, event, arg):
        if event == "line":
            fn = self._resolve(frame.f_code.co_filename)
            bucket = self.hits.get(fn)
            if bucket is not None:
                bucket.add(frame.f_lineno)
        return self._local

    def __enter__(self):
        sys.settrace(self._global)
        return self

    def __exit__(self, *exc):
        sys.settrace(None)
        return False


def _executable_lines(path):
    code = compile(Path(path).read_text(encoding="utf-8"), str(path), "exec")
    lines: set = set()
    stack = [code]
    while stack:
        current = stack.pop()
        for _start, _end, lineno in current.co_lines():
            if lineno is not None:
                lines.add(lineno)
        for const in current.co_consts:
            if hasattr(const, "co_lines"):
                stack.append(const)
    return lines


def _coverage_report(tracer) -> dict:
    report = {}
    names = {str(Path(m.__file__).resolve()): m.__name__.rsplit(".", 1)[-1]
             for m in (MD, CM, EM, CU)}
    for fpath, short in sorted(names.items(), key=lambda kv: kv[1]):
        exec_lines = _executable_lines(fpath)
        hit = tracer.hits.get(fpath, set()) & exec_lines
        report[short] = {
            "hit": len(hit), "executable": len(exec_lines),
            "pct": round(100.0 * len(hit) / len(exec_lines), 1) if exec_lines else 0.0}
    return report


# ===========================================================================
# AST mutation scoring: comparison-operator flips in evaluate() / decide()
# and bound-constant +-1 mutants in parse_action(), killed by differential
# comparison against the original module on generated inputs. Survivors are
# printed; only documented equivalents (EXPECTED_SURVIVORS) are tolerated.
# ===========================================================================

_CMP_FLIPS = {ast.GtE: ast.Gt, ast.Gt: ast.GtE, ast.LtE: ast.Lt, ast.Lt: ast.LtE,
              ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In}
_PARSE_BOUNDS = {1000, 2000, 4, 32, 500, 5000}
EXPECTED_SURVIVORS: dict[str, str] = {}  # desc-substring -> why equivalent


def _walk_funcs(node, func=None):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        func = node.name
    yield node, func
    for child in ast.iter_child_nodes(node):
        yield from _walk_funcs(child, func)


def _is_cmp_target(node):
    return (isinstance(node, ast.Compare) and len(node.ops) == 1
            and type(node.ops[0]) in _CMP_FLIPS)


def _is_const_target(node):
    return (isinstance(node, ast.Constant) and isinstance(node.value, int)
            and not isinstance(node.value, bool) and node.value in _PARSE_BOUNDS)


def _mutant_targets(base_tree, func_names, kinds):
    targets = []
    ordinals = {"cmp": 0, "const": 0}
    for node, func in _walk_funcs(base_tree):
        if func not in func_names:
            continue
        if "cmp" in kinds and _is_cmp_target(node):
            targets.append(("cmp", func, node.lineno,
                            type(node.ops[0]).__name__, ordinals["cmp"]))
            ordinals["cmp"] += 1
        elif "const" in kinds and _is_const_target(node):
            targets.append(("const", func, node.lineno, str(node.value), ordinals["const"]))
            ordinals["const"] += 1
    return targets


def _apply_mutant(tree, kind, func, ordinal, delta):
    counts = {"cmp": 0, "const": 0}
    for node2, func2 in _walk_funcs(tree):
        if func2 != func:
            continue
        if kind == "cmp" and _is_cmp_target(node2):
            if counts["cmp"] == ordinal:
                node2.ops[0] = _CMP_FLIPS[type(node2.ops[0])]()
                break
            counts["cmp"] += 1
        elif kind == "const" and _is_const_target(node2):
            if counts["const"] == ordinal:
                node2.value = node2.value + delta
                break
            counts["const"] += 1


def _mutant_desc(module, kind, func, lineno, detail, delta):
    if kind == "cmp":
        return (f"{module.__name__}:{func} L{lineno} "
                f"{detail}->{_CMP_FLIPS[getattr(ast, detail)].__name__}")
    return f"{module.__name__}:{func} L{lineno} const {detail}{delta:+d}"


def _load_mutant_module(tree, modname, path):
    """Write the mutant tree to a temp file and import it as a module.

    Loading through the import system (instead of exec'ing a compiled
    string) keeps each mutant a real module whose __file__ a traceback
    can point at."""
    ast.fix_missing_locations(tree)
    path.write_text(ast.unparse(tree), encoding="utf-8")
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(modname, None)
        return None
    return mod


def _ast_mutants(module, func_names, kinds):
    """Yield (desc, module_namespace, modname) for each single-site mutant."""
    src_path = Path(module.__file__)
    base_tree = ast.parse(src_path.read_text(encoding="utf-8"))
    targets = _mutant_targets(base_tree, func_names, kinds)
    counter = 0
    with tempfile.TemporaryDirectory() as td:
        for kind, func, lineno, detail, ordinal in targets:
            deltas = (1, -1) if kind == "const" else (0,)
            for delta in deltas:
                counter += 1
                tree = copy.deepcopy(base_tree)
                _apply_mutant(tree, kind, func, ordinal, delta)
                desc = _mutant_desc(module, kind, func, lineno, detail, delta)
                modname = f"__mh_mutant_{counter}"
                mod = _load_mutant_module(tree, modname, Path(td) / f"{modname}.py")
                if mod is None:
                    continue
                yield desc, mod, modname


def _eval_inputs():
    fields = ["user_interrupted", "protected_overflow", "context_known",
              "side_effect_unknown", "permission_denied", "modality_ok",
              "model_alive", "model_responsive"]
    numerics = [(0, 0, 0.0, 99.0, 99.0), (2, 2, 0.7, 99.0, 99.0),
                (3, 3, 0.8, 99.0, 99.0), (0, 3, 1.0, 99.0, 99.0),
                (5, 1, 0.79, 0.5, 0.4), (1, 4, 0.99, 1.0, 0.5),
                (0, 0, 0.8, 99.0, 99.0),   # exact 0.8 context boundary, unmasked
                (0, 0, 0.0, 1.0, 99.0),    # exact disk boundary
                (0, 0, 0.0, 99.0, 0.5)]    # exact RAM boundary
    out = []
    for bools in itertools.product([False, True], repeat=8):
        base = dict(zip(fields, bools, strict=False))
        for rep, fail, ratio, disk, ram in numerics:
            for lt, fl in ((3, 3), (1, 5)):
                out.append((EM.HealthSignals(
                    repeated_actions=rep, consecutive_failures=fail,
                    context_ratio=ratio, free_disk_gb=disk, free_ram_gb=ram, **base), lt, fl))
    return out


def _gate_inputs():
    out = []
    for kind in sorted(CU.ACTION_KINDS) + ["bogus", ""]:
        for cat in ("general", "delete", "pay"):
            for mode in ("read_only", "supervised"):
                for keys in [(), ("a",), ("Delete",), ("ctrl", "s")]:
                    out.append((CU.Action(kind=kind, category=cat, keys=keys), mode))
    return out


def _parse_inputs():
    cases = []
    for x in (999, 1000, 1001):
        cases.append({"type": "click", "x": x, "y": 0})
        cases.append({"type": "move", "x": 0, "y": x})
    for n in (2000, 2001):
        cases.append({"type": "type", "text": "x" * n})
    for n in (1, 4, 5):
        cases.append({"type": "key", "keys": ["a"] * n})
    for n in (32, 33):
        cases.append({"type": "key", "keys": ["x" * n]})
    for d in (-1001, -1000, -1, 0, 1, 1000, 1001):
        cases.append({"type": "scroll", "dx": d, "dy": 0})
    for n in (500, 501):
        cases.append({"type": "wait", "reason": "x" * n})
    for n in (5000, 5001):
        cases.append({"type": "wait", "duration_ms": n})
    cases.append({"type": "done"})
    return cases


def _outcome(fn):
    try:
        result = fn()
    except Exception as exc:
        return ("raise", type(exc).__name__)
    if dataclasses.is_dataclass(result) and not isinstance(result, type):
        return ("ok", dataclasses.astuple(result))
    return ("ok", getattr(result, "kind", result))


def run_mutation_score() -> dict:
    """Kill rate over generated operator/constant mutants (differential)."""
    total = 0
    killed = 0
    survivors: list[str] = []

    def judge(desc, mod, modname, inputs, run_one):
        nonlocal total, killed
        total += 1
        is_killed = False
        try:
            for inp in inputs:
                if run_one(inp, mutant=True) != run_one(inp, mutant=False):
                    is_killed = True
                    break
        except Exception:
            is_killed = True  # mutant crashed where original did not (or vice versa)
        finally:
            sys.modules.pop(modname, None)
        if is_killed:
            killed += 1
        else:
            survivors.append(desc)

    eval_inputs = _eval_inputs()
    for desc, mod, modname in list(_ast_mutants(EM, {"evaluate"}, {"cmp"})):
        def run_eval(inp, mutant, _mod=mod):
            s, lt, fl = inp
            fn = _mod.evaluate if mutant else EM.evaluate
            d = fn(s, loop_threshold=lt, failure_limit=fl)
            return (d.kind.value, d.emergency_ids, d.reasons)
        judge(desc, mod, modname, eval_inputs, run_eval)

    gate_inputs = _gate_inputs()
    for desc, mod, modname in list(_ast_mutants(CU, {"decide"}, {"cmp"})):
        def run_gate(inp, mutant, _mod=mod):
            action, mode = inp
            cls = _mod.PolicyGate if mutant else CU.PolicyGate
            d = cls(mode).decide(action)
            return (d.verdict, d.reason)
        judge(desc, mod, modname, gate_inputs, run_gate)

    parse_inputs = _parse_inputs()
    for desc, mod, modname in list(_ast_mutants(CU, {"parse_action"}, {"const"})):
        def run_parse(inp, mutant, _mod=mod):
            fn = _mod.parse_action if mutant else CU.parse_action
            return _outcome(lambda: fn(inp))
        judge(desc, mod, modname, parse_inputs, run_parse)

    return {"total": total, "killed": killed, "survivors": survivors}


# ===========================================================================
# CLI
# ===========================================================================

def _parse_args(argv):
    parser = argparse.ArgumentParser(description="Mathematical bug hunter for ultron_workers")
    parser.add_argument("--scale", choices=["quick", "full"], default="full")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--hunts", type=str, default="",
                        help="comma-separated substrings to filter hunt names; "
                             "the token 'selftest' runs only the mutant self-test")
    parser.add_argument("--t-way", type=int, default=2, choices=[2, 3, 4],
                        help="covering-array strength (engine permitting)")
    parser.add_argument("--self-test", action="store_true",
                        help="run planted mutants + AST mutation score "
                             "(also runs when scale=quick or no hunt filter)")
    parser.add_argument("--no-self-test", action="store_true")
    parser.add_argument("--no-coverage", action="store_true",
                        help="skip subject line-coverage measurement")
    parser.add_argument("--no-mutation", action="store_true",
                        help="skip AST mutation scoring in the self-test")
    parser.add_argument("--json", type=str, default="")
    return parser.parse_args(argv)


def _select_hunts(args):
    filters = [f.strip() for f in args.hunts.split(",") if f.strip()]
    selftest_token = "selftest" in filters
    hunt_filters = [f for f in filters if f != "selftest"]
    selected = [(n, f) for n, f in HUNTS
                if (hunt_filters and any(x in n for x in hunt_filters))
                or (not filters)]
    return selected, hunt_filters, selftest_token


def _run_selected(selected, args, tracer):
    def _run_hunts():
        out = []
        for name, fn in selected:
            t0 = time.time()
            res = fn(_rng_for(name, args.seed), args.scale, args.seed)
            res.name = name
            res.coverage["_seconds"] = round(time.time() - t0, 2)
            out.append(res)
        return out

    if tracer is not None:
        with tracer:
            return _run_hunts()
    return _run_hunts()


def _print_hunt_results(results, vacuous):
    for res in results:
        is_vacuous = res.cases == 0
        if is_vacuous:
            vacuous.append(res.name)
        status = "OK  " if (res.violations == 0 and not is_vacuous) else "FAIL"
        cov = " ".join(f"{k}={v}" for k, v in res.coverage.items() if not k.startswith("_"))
        print(f"[{status}] {res.name:<14} cases={res.cases:<7} violations={res.violations:<3} "
              f"({res.coverage.get('_seconds', 0)}s)  {cov}")
        if is_vacuous:
            print("       VACUOUS HUNT: 0 cases executed — treating as failure")
        for case, detail in res.examples:
            print(f"       counterexample: {repr(case)[:220]}")
            print(f"                     -> {detail[:220]}")


def _print_coverage(coverage_report):
    if coverage_report:
        print("-" * 100)
        print("subject line coverage during hunts (measurement only):")
        for mod_name, stats in coverage_report.items():
            print(f"  {mod_name:<18} {stats['hit']}/{stats['executable']} lines ({stats['pct']}%)")


def _run_self_test_section(args, hunt_filters, selftest_token):
    """Printed self-test; returns (outcomes, survivors, mutation_report, unexpected)."""
    mutant_outcomes = {}
    survivors = []
    mutation_report = None
    unexpected_survivors: list[str] = []
    want_self_test = (args.self_test or selftest_token or args.scale == "quick"
                      or not hunt_filters)
    if not args.no_self_test and want_self_test:
        print("-" * 100)
        print("SELF-TEST (planted mutants must be killed):")
        mutant_outcomes = run_self_test(args.seed)
        for mname, outcome in mutant_outcomes.items():
            mark = "KILLED  " if outcome["killed"] else "SURVIVED"
            if not outcome["killed"]:
                survivors.append(mname)
            print(f"  [{mark}] {mname:<22} {outcome['detail'][:160]}")
        if not args.no_mutation:
            mutation_report = run_mutation_score()
            unexpected_survivors = [
                s for s in mutation_report["survivors"]
                if not any(key in s for key in EXPECTED_SURVIVORS)]
            score = (100.0 * mutation_report["killed"] / mutation_report["total"]
                     if mutation_report["total"] else 100.0)
            print(f"AST MUTATION SCORE: {mutation_report['killed']}/{mutation_report['total']} "
                  f"killed ({score:.1f}%)")
            for s in mutation_report["survivors"]:
                tag = "equivalent (documented)" if s not in unexpected_survivors else "SURVIVED"
                print(f"  [{tag}] {s}")
    return mutant_outcomes, survivors, mutation_report, unexpected_survivors


def _final_totals(results, mutant_outcomes):
    total_cases = sum(r.cases for r in results)
    total_violations = sum(r.violations for r in results)
    killed = sum(1 for o in mutant_outcomes.values() if o["killed"])
    return total_cases, total_violations, killed


def _emit_json_report(args, engine_desc, coverage_report, results,
                      mutant_outcomes, mutation_report, passed, elapsed):
    payload = {
        "seed": args.seed, "scale": args.scale, "t_way": TWAY,
        "engine": engine_desc, "elapsed_s": round(elapsed, 2),
        "mined_constants": {k: len(v) for k, v in MINED.items()},
        "line_coverage": coverage_report,
        "hunts": [
            {"name": r.name, "cases": r.cases, "violations": r.violations,
             "coverage": r.coverage,
             "examples": [(repr(c), d) for c, d in r.examples]}
            for r in results
        ],
        "mutants": mutant_outcomes,
        "mutation_score": mutation_report,
        "passed": passed,
    }
    Path(args.json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"report written: {args.json}")


def main(argv=None) -> int:
    args = _parse_args(argv)

    global TWAY
    TWAY = args.t_way

    print(f"MATH BUG HUNTER  seed={args.seed} scale={args.scale} t-way={TWAY}")
    mined_total = sum(len(v) for v in MINED.values())
    print("constants mined from AST: " +
          ", ".join(f"{k}={len(v)}" for k, v in sorted(MINED.items())) +
          f"  (total {mined_total}; domains use c-1/c/c+1 around each)")
    engine_desc = f"rust core ({_RUST_BIN})" if _RUST_BIN else "python fallback (no rust binary found)"
    print(f"engine: {engine_desc}")
    print("-" * 100)

    selected, hunt_filters, selftest_token = _select_hunts(args)
    if hunt_filters and not selected:
        print(f"error: no hunts match filter {hunt_filters}", file=sys.stderr)
        return 2

    started = time.time()
    tracer = None if args.no_coverage else _LineTracer(
        [MD.__file__, CM.__file__, EM.__file__, CU.__file__])
    results = _run_selected(selected, args, tracer)

    vacuous = []
    _print_hunt_results(results, vacuous)
    coverage_report = _coverage_report(tracer) if tracer is not None else {}
    _print_coverage(coverage_report)

    mutant_outcomes, survivors, mutation_report, unexpected_survivors = \
        _run_self_test_section(args, hunt_filters, selftest_token)

    elapsed = time.time() - started
    total_cases, total_violations, killed = _final_totals(results, mutant_outcomes)
    print("-" * 100)
    print(f"TOTAL cases={total_cases} violations={total_violations} "
          f"mutants_killed={killed}/{len(mutant_outcomes) if mutant_outcomes else '-'} "
          f"time={elapsed:.1f}s")
    if not results and not mutant_outcomes and mutation_report is None:
        vacuous.append("(entire run)")
        print("VACUOUS RUN: no hunts and no self-test executed — treating as failure")
    passed = (total_violations == 0 and not survivors and not vacuous
              and not unexpected_survivors)
    print(f"RESULT: {'PASS' if passed else 'FAIL'}")

    if args.json:
        _emit_json_report(args, engine_desc, coverage_report, results,
                          mutant_outcomes, mutation_report, passed, elapsed)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
