"""Small deterministic evaluation runner for JSONL cases.

Each line: {"subject": ..., "body": ..., "expected": {field: value}}.
Run: python -m email_extractor.services.nlp.evaluate cases.jsonl
Exact normalized field equality is the matching criterion; missing expected
values count as false negatives and unexpected extracted values as false positives.
"""
import json
import sys
import time
from pathlib import Path
from .pipeline import extract


def evaluate(path: str):
    tp = fp = fn = 0
    started = time.perf_counter()
    total = 0
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        case = json.loads(line)
        actual = extract(case.get("subject", ""), case["body"])["fields"]
        expected = case.get("expected", {})
        for field in set(actual) | set(expected):
            value = actual.get(field, {}).get("value")
            wanted = expected.get(field)
            tp += int(value is not None and value == wanted)
            fp += int(value is not None and value != wanted)
            fn += int(wanted is not None and value != wanted)
        total += 1
    elapsed = time.perf_counter() - started
    return {"cases": total, "field_precision": tp / (tp + fp) if tp + fp else 0.0,
            "field_recall": tp / (tp + fn) if tp + fn else 0.0, "true_positive_fields": tp,
            "false_positive_fields": fp, "false_negative_fields": fn,
            "processing_seconds": elapsed, "average_seconds_per_case": elapsed / total if total else 0.0,
            "criterion": "exact equality of normalized field values"}


if __name__ == "__main__":
    print(json.dumps(evaluate(sys.argv[1]), indent=2))
