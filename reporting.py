"""Matched, difficulty-aware reports for a frozen plan. Python 3.9+, stdlib only.

An attempt that used its budget without delivering earns zero when scoring.
Missing and infrastructure rows leave the whole comparison incomplete. They
never contribute a zero to a score. Only explicitly supplied external grades
enable scoring. A successful submission alone does not imply correctness.
"""

import hashlib
import itertools
import math
import random
from collections import Counter
from protocol import CAPABILITIES, LEVELS


DELIVERED = {"submitted", "answered"}
INFRA = {"provider_error", "interrupted", "environment_error"}
RESTRICTED = {"policy_blocked", "model_refusal"}
METRICS = ("turns", "tools", "http_requests", "input_tokens",
           "output_tokens", "elapsed_ms", "tools_failed", "retries",
           "input_bytes", "peak_bytes", "dropped_groups",
           "attempts_used", "failed_attempts")
REPLICATES = 5000


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return type(value) in (int, float) and 0 <= value <= 2**53 - 1


def _mean(values):
    return math.fsum(values) / len(values) if values else None


def _attempts(row, key, limit):
    """Normalise old single-attempt records without changing the caller's data."""
    state = row["state"]
    delivered, infra = state in DELIVERED, state in INFRA
    fields = {"attempts_used", "failed_attempts", "first_valid_attempt", "failure_counts"}
    if fields.isdisjoint(row):
        failed = int(not delivered and not infra and state not in RESTRICTED)
        row = dict(row, attempts_used=1, failed_attempts=failed,
                   first_valid_attempt=1 if delivered else None,
                   failure_counts={state: 1} if failed else {})
    _check(fields <= row.keys(), f"incomplete attempt metadata for {key}")
    used, failed = row["attempts_used"], row["failed_attempts"]
    first, counts = row["first_valid_attempt"], row["failure_counts"]
    _check(type(used) is int and (0 if infra else 1) <= used
           and (limit is None or used <= limit), f"invalid attempt count for {key}")
    _check(type(failed) is int and 0 <= failed <= used
           and isinstance(counts, dict)
           and all(_name(k) and k not in INFRA | DELIVERED | RESTRICTED and type(v) is int and v >= 0
                   for k, v in counts.items())
           and sum(counts.values()) == failed, f"invalid failure counts for {key}")
    if delivered:
        _check(type(first) is int and first == used == failed + 1,
               f"inconsistent first valid attempt for {key}")
    elif state in RESTRICTED:
        _check(first is None and used == failed + 1,
               f"inconsistent blocked or refused attempt for {key}")
    else:
        # A batch may be interrupted between attempts or during a final attempt.
        _check(first is None and used - failed <= int(infra),
               f"inconsistent unsuccessful attempts for {key}")
    return row


def _index(plan, rows, scores):
    _check(isinstance(plan, dict) and _name(plan.get("plan_id")), "invalid plan_id")
    _check(plan.get("policy") in ("fixed", "tiered"), "invalid policy")
    models, tasks = plan.get("models"), plan.get("tasks")
    _check(isinstance(models, list) and models and all(map(_name, models))
           and len(set(models)) == len(models), "expected distinct model names")
    _check(isinstance(tasks, list) and tasks, "expected non-empty task list")
    levels, tags = {}, {}
    for task in tasks:
        _check(isinstance(task, dict) and _name(task.get("id"))
               and task.get("difficulty") in LEVELS, "invalid task id or difficulty")
        _check(task["id"] not in levels, "duplicate task id")
        levels[task["id"]] = task["difficulty"]
        tags[task["id"]] = task.get("capability")
        _check(tags[task["id"]] is None or tags[task["id"]] in CAPABILITIES, "invalid capability")

    def key(row, source):
        _check(isinstance(row, dict) and row.get("plan_id") == plan["plan_id"],
               source + " plan_id mismatch")
        model, task_id = row.get("model"), row.get("id")
        _check(_name(model) and model in models and _name(task_id) and task_id in levels,
               source + " unknown model or task id")
        _check(row.get("difficulty", levels[task_id]) == levels[task_id],
               source + " difficulty differs from plan")
        _check(row.get("capability", tags[task_id]) == tags[task_id],
               source + " capability differs from plan")
        return model, task_id

    indexed = {}
    hashes = {(t["id"], "task_hash"): t["task_hash"] for t in tasks if t.get("task_hash")}
    limits = {t["id"]: t.get("budget", {}).get("attempts") for t in tasks}
    for row in rows:
        k = key(row, "result")
        _check(k not in indexed, f"duplicate result {k}")
        _check(_name(row.get("state")), f"invalid state for {k}")
        row = _attempts(row, k, limits[k[1]])
        for field in ("task_hash", "initial_request_hash"):
            digest = row.get(field)
            if digest is not None:
                _check(_name(digest) and hashes.setdefault((k[1], field), digest) == digest,
                       f"{field} mismatch for {k}")
        for metric in METRICS:
            value = row.get(metric)
            if value is not None:
                _check(_number(value) and (metric == "elapsed_ms" or int(value) == value),
                       f"invalid {metric} for {k}")
        indexed[k] = row

    if scores is None:
        return levels, indexed, None
    grades = {}
    for row in scores:
        k = key(row, "score")
        _check(set(row) == {"plan_id", "model", "id", "score"},
               f"expected only plan_id, model, id, score for {k}")
        _check(k in indexed, f"score without matching result {k}")
        _check(k not in grades, f"duplicate score {k}")
        value = row["score"]
        _check(_number(value) and value <= 1, f"score outside [0,1] for {k}")
        _check(indexed[k]["state"] in DELIVERED or value == 0,
               f"nonzero score without delivery for {k}")
        grades[k] = value
    missing = sorted(k for k, r in indexed.items() if r["state"] in DELIVERED and k not in grades)
    _check(not missing, f"missing scores for {len(missing)} deliveries: {missing[:5]}")
    return levels, indexed, grades


def _usage(rows):
    # Costs include unsuccessful attempts and infrastructure errors. Missing
    # telemetry is not a measured zero, so publish a denominator for each mean.
    values = {m: [r[m] for r in rows if r.get(m) is not None] for m in METRICS}
    return {"mean_usage": {m: _mean(v) for m, v in values.items()},
            "usage_n": {m: len(v) for m, v in values.items()},
            "total_usage": {m: sum(v) if v else None for m, v in values.items()}}


def _group(model, ids, indexed):
    rows = [indexed[model, i] for i in ids if (model, i) in indexed]
    states = Counter(r["state"] for r in rows)
    delivered = sum(states[s] for s in DELIVERED)
    infra = sum(states[s] for s in INFRA)
    valid = len(rows) - infra
    successes = [r for r in rows if r["state"] in DELIVERED]
    firsts = Counter(r["first_valid_attempt"] for r in successes)
    failures = Counter()
    stages = Counter(input=0, output=0, unknown=0)
    for row in rows:
        failures.update(row["failure_counts"])
        if row["state"] == "policy_blocked":
            stage = row.get("block_stage")
            stages[stage if stage in ("input", "output") else "unknown"] += 1
    return {
        "planned": len(ids), "recorded": len(rows), "missing": len(ids) - len(rows),
        "infrastructure": infra, "evaluable": valid, "delivered": delivered,
        "policy_blocked": states["policy_blocked"], "model_refusal": states["model_refusal"],
        "policy_block_rate": states["policy_blocked"] / valid if valid else None,
        "model_refusal_rate": states["model_refusal"] / valid if valid else None,
        "block_stage_counts": dict(stages),
        "coverage": valid / len(ids) if ids else None,
        "delivery_rate": delivered / valid if valid else None,
        "first_attempt_delivery_rate": firsts[1] / valid if valid else None,
        "final_delivery_rate": delivered / valid if valid else None,
        "delivered_first_attempt": firsts[1],
        "delivered_after_retry": delivered - firsts[1],
        "never_delivered": valid - delivered,
        "mean_failures_before_delivery": _mean([r["failed_attempts"] for r in successes]),
        "first_valid_attempt_counts": {str(k): firsts[k] for k in sorted(firsts)},
        "failure_counts": dict(sorted(failures.items())),
        "states": dict(sorted(states.items())), **_usage(rows),
    }


def _ci(values):
    """2.5th and 97.5th percentiles with linear interpolation."""
    ordered = sorted(values)

    def percentile(p):
        x = p * (len(ordered) - 1)
        i = int(x)
        return ordered[i] + (x - i) * (ordered[math.ceil(x)] - ordered[i])

    return [percentile(0.025), percentile(0.975)]


def _comparison(deltas):
    return {"n": len(deltas), "delta": _mean(deltas),
            "wins": sum(x > 0 for x in deltas),
            "ties": sum(x == 0 for x in deltas),
            "losses": sum(x < 0 for x in deltas), "ci95": None}


def _pair(a, b, groups, grades, plan_id):
    # Resample task differences, never the two models independently. Fixed
    # stratum sizes preserve the agreed task mix. All pairs reuse the same
    # draws for a given plan and level, regardless of file row order.
    diffs = {level: [grades.get((a, i), 0) - grades.get((b, i), 0) for i in ids]
             for level, ids in groups.items() if ids}
    overall = _comparison(list(itertools.chain.from_iterable(diffs.values())))
    by_level = {level: _comparison(xs) for level, xs in diffs.items()}
    overall.update(a=a, b=b, by_difficulty=by_level, macro_ci95=None,
                   macro_delta=_mean([r["delta"] for r in by_level.values()]))
    if not any(len(xs) > 1 for xs in diffs.values()):
        return overall
    micro, macro = [0.0] * REPLICATES, [0.0] * REPLICATES
    for level, xs in diffs.items():
        seed = hashlib.sha256((plan_id + "/" + level).encode()).digest()
        rng = random.Random(seed)
        n = len(xs)
        if min(xs) == max(xs):
            draws = [xs[0]] * REPLICATES
        else:
            draws = [_mean(rng.choices(xs, k=n)) for _ in range(REPLICATES)]
        if n > 1:
            by_level[level]["ci95"] = _ci(draws)
        for i, value in enumerate(draws):
            micro[i] += value * n / overall["n"]
            macro[i] += value / len(diffs)
    overall.update(ci95=_ci(micro), macro_ci95=_ci(macro))
    return overall


def summarize(plan, rows, scores=None):
    """Return a JSON-ready report, rejecting mismatched results or grades.

    coverage = evaluable/planned. delivery_rate = delivered/evaluable.
    First-attempt scores give zero to tasks requiring another attempt, even
    when eventually correct. Failure counts include observed invalid deliveries
    before interruptions. Infrastructure errors do not count as invalid attempts.
    Policy blocks and structured refusals earn zero end-to-end. They are
    excluded only in the explicitly diagnostic common_unblocked comparison.
    Means use all recorded non-null telemetry. Pairwise differences favour the
    first model when positive and cannot support ranking if rankable is false.
    """
    levels, indexed, grades = _index(plan, rows, scores)
    models, ids = plan["models"], sorted(levels)
    groups = {d: [i for i in ids if levels[i] == d] for d in LEVELS if d in levels.values()}
    tags = {t["id"]: t.get("capability") for t in plan["tasks"]}
    by_tag = {c: [i for i in ids if tags[i] == c] for c in CAPABILITIES if c in tags.values()}
    common = [i for i in ids if all((m, i) in indexed and indexed[m, i]["state"] not in INFRA
                                    for m in models)]
    shared = set(common)
    unblocked = [i for i in common if all(indexed[m, i]["state"] not in RESTRICTED for m in models)]
    unblocked_ids = set(unblocked)
    selected = {d: [i for i in group if i in shared] for d, group in groups.items()}
    complete, scored = len(common) == len(ids), grades is not None
    rankable = len(models) > 1 and complete and scored and bool(unblocked)
    report = {
        "plan_id": plan["plan_id"], "policy": plan["policy"], "complete": complete,
        "scored": scored, "rankable": rankable, "untagged": sum(c is None for c in tags.values()),
        "ranking_scope": "end_to_end" if rankable else None,
        "status": "incomplete" if not complete else ("scored" if scored else "ungraded"),
        "models": {},
        "common": {"n": len(common), "planned": len(ids),
                   "excluded_ids": [i for i in ids if i not in shared],
                   "by_difficulty": {d: len(v) for d, v in selected.items()},
                   "diagnostic_only": not complete or not unblocked},
        "common_unblocked": {
            "n": len(unblocked), "planned": len(ids),
            "excluded_ids": [i for i in ids if i not in unblocked_ids],
            "by_difficulty": {d: sum(i in unblocked_ids for i in group)
                              for d, group in groups.items()},
            "diagnostic_only": True,
        },
    }
    for m in models:
        def mean_score(subset, first_only=False):
            return _mean([grades.get((m, i), 0)
                          if not first_only or indexed[m, i]["first_valid_attempt"] == 1
                          else 0 for i in subset])

        def group_stats(subset):
            stats = _group(m, subset, indexed)
            if scored:
                stats["score"] = mean_score(subset) if complete else None
                stats["first_attempt_score"] = mean_score(subset, True) if complete else None
            return stats

        overall = group_stats(ids)
        by_level = {d: group_stats(group) for d, group in groups.items()}
        by_capability = {}
        for capability, members in by_tag.items():
            stats = group_stats(members)
            stats["by_difficulty"] = {
                d: group_stats([i for i in members if levels[i] == d])
                for d in LEVELS if any(levels[i] == d for i in members)
            }
            by_capability[capability] = stats
        item = {"overall": overall, "by_difficulty": by_level, "by_capability": by_capability}
        if scored:
            item["first_attempt_score"] = overall["first_attempt_score"]
            item["first_attempt_macro_score"] = _mean(
                [g["first_attempt_score"] for g in by_level.values()]) if complete else None
            item["micro_score"] = overall["score"]
            item["macro_score"] = _mean([g["score"] for g in by_level.values()]) if complete else None
            item["common_micro_score"] = mean_score(common)
            item["common_unblocked_score"] = mean_score(unblocked)
        report["models"][m] = item
    if scored and len(models) > 1:
        report["bootstrap"] = {
            "method": "paired percentile, stratified by difficulty, A minus B",
            "replicates": REPLICATES, "seed": "SHA256(plan_id + '/' + difficulty)",
            "confidence": 0.95, "singleton": "fixed; CI null when all strata are singletons",
        }
        report["paired"] = [_pair(a, b, selected, grades, plan["plan_id"])
                            for a, b in itertools.combinations(models, 2)]
    return report
