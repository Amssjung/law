import hashlib
import unittest
from pathlib import Path

from scripts.ai0 import model
from scripts.ai0.questions import CASES
from scripts.ai0.score import GOLD
from scripts.ai14.score import verify


def sample():
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(model.__file__).parent.glob("*.py")}
    rows = [{"options": model.OPTIONS, "model": "fixture", "files": hashes}]
    groups = {}
    for i, (label, refs) in enumerate(GOLD, 1):
        for run in (1, 2, 3):
            rows.append(dict(case=i, run=run, label=label, refs=refs, valid=True, ms=1))
            stats = groups.setdefault(CASES[i - 1][0], {"通过": 0})
            stats["通过"] += 1
    rows.append(dict(planned=90, validated_correct=90, accepted=90, accepted_wrong=0, errors={}, groups=groups,
                     failed=[], perfect=30, timed=90, median_ms=1, p95_ms=1))
    return rows


class ReportTests(unittest.TestCase):
    def test_recompute_all_three_rounds(self):
        self.assertEqual(verify(sample())["label_correct"], 90)

    def test_incomplete_duplicate_and_stale_scores_are_rejected(self):
        rows = sample()
        for changed in (rows[:3] + rows[4:], rows[:2] + [rows[1]] + rows[3:],
                        rows[:-1] + [{**rows[-1], "validated_correct": 91}],
                        [{**rows[0], "files": {**rows[0]["files"], "score.py": "old"}}] + rows[1:]):
            with self.assertRaises(ValueError):
                verify(changed)
