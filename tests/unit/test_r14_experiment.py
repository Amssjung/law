"""R14 离线验收。仅使用预标短句和模拟回执，不要求 GPU、模型服务或数据库。"""
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.r10 import semantics
from scripts.r14 import audit, collect, experiment as exp, read, score


class Cases(TestCase):
    def test_balanced_blocks_and_orders(self):
        groups = []
        for half, probes in enumerate(exp.trials()):
            families = {p.family for p, _ in probes}
            self.assertEqual(len(families), 16)
            groups.append(families)
            counts = Counter((p.group, p.label, swap) for p, swap in probes)
            self.assertEqual((len(counts), set(counts.values())), (64, {2}))
            original = {p.key: p for p, swap in probes if not swap}
            for p, swap in probes:
                if swap:
                    other = original[p.key]
                    self.assertEqual(p.texts, other.texts[::-1])
                    self.assertEqual(p.refs, {"A": "B", "B": "A"}.get(other.refs, other.refs))
                    if p.label == "冲突":
                        self.assertNotEqual(p.first_stance, other.first_stance)
            plan = list(exp.requests(half))
            self.assertEqual(len({r["prompt_sha256"] for r, _ in plan}), 512)
            for (p, fields), (ids, prompt) in zip(exp.plan(half), plan, strict=True):
                self.assertNotIn(p.key, prompt)
                self.assertEqual(ids["prompt_sha256"], exp.digest(prompt))
                rule = semantics.RULE if fields["method"] == "joint" else semantics.PAGE_RULE
                content = json.loads(prompt.removeprefix(rule))
                if fields["mode"] == "structured":
                    self.assertIn("抽取线索", content)
                    content.pop("抽取线索")
                self.assertEqual(content, {"命题": p.claim, "A": p.texts[0], "B": p.texts[1]})
        self.assertFalse(groups[0] & groups[1])

    def test_frozen_inputs(self):
        with patch.object(exp, "EXPECTED", "changed"), self.assertRaises(ValueError):
            exp.trials()
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "manifest.json"
            path.write_text(json.dumps(dict(exp.header(), think=0)), encoding="utf-8")
            with self.assertRaises(ValueError):
                collect.check(folder)

    def test_fixed_local_model_only(self):
        reply = dict(model=exp.LARGE, done=True, done_reason="stop", prompt_eval_count=50, eval_count=11,
                     load_duration=45000, response='{"label":"支持","refs":"B"}')
        with patch.object(collect.local, "api", return_value=reply) as api:
            result = collect.observe(exp.LARGE, "虚构", "joint")
            self.assertEqual(result["answer"]["refs"], "B")
            self.assertEqual(api.call_args.args[1]["model"], exp.LARGE)
            for text in ('{"label":"支持","refs":"A","refs":"B"}', '{"label":"支持","refs":"C"}',
                         '{"label":"支持","refs":"B","extra":"x"}', '[]'):
                reply["response"] = text
                self.assertEqual(collect.observe(exp.LARGE, "虚构", "joint")["error"], "invalid")
            with self.assertRaises(RuntimeError):
                collect.observe(exp.SMALL, "虚构", "joint")
            reply["remote_host"] = "unexpected"
            with self.assertRaises(RuntimeError):
                collect.observe(exp.LARGE, "虚构", "joint")
        with patch.object(collect.local, "api", side_effect=TimeoutError):
            self.assertEqual(collect.observe(exp.LARGE, "虚构", "pages")["error"], "connection")


class Results(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probes = {p.label: p for p, swap in exp.trials()[0] if not swap}
        cls.meta = exp.header()
        cls.rows = [dict(block=0, model=exp.SMALL, digest=exp.WEIGHTS[exp.SMALL],
                         manifest=exp.digest(json.dumps(cls.meta, sort_keys=True)))]
        for i, (fields, _) in enumerate(exp.requests(0), 1):
            row = dict(**fields, error="connection", ms=1)
            if i % 16 == 0:
                row["sample"] = dict(card_mib=None, resident_bytes=None)
            cls.rows.append(row)
        cls.rows.append({"complete": True})

    def test_incomplete_mixed_or_invalid_records_rejected(self):
        head, first, *tail = self.rows
        for rows in (self.rows[:-1], self.rows[:-1] + [{"complete": 1}], [dict(head, block=False), first, *tail],
                     [head, tail[0], *tail], [head, dict(first, swap=True), *tail],
                     [head, dict(first, ms=float("nan")), *tail], [head, dict(first, answer={}), *tail],
                     [head, dict(first, prompt_sha256="stale"), *tail]):
            with self.assertRaises(ValueError):
                list(read.block(rows, 0, self.meta))
        with self.assertRaises(ValueError):
            list(read.block(self.rows, 1, self.meta))

    def test_prelabels_match_source_text_for_both_methods(self):
        expected = audit.gold()
        for part in exp.trials():
            for probe, _ in part:
                for method in ("joint", "pages"):
                    answer = (dict(label=probe.label, refs=probe.refs) if method == "joint"
                              else {k: expected[probe.claim][v] for k, v in zip("AB", probe.texts, strict=True)})
                    self.assertTrue(audit.check_entry(expected, probe, dict(method=method, answer=answer)))
                    self.assertFalse(audit.check_entry(expected, probe, dict(method=method, error="invalid")))
                    fields = dict(method=method, swap=0)
                    raw = dict(**fields, ms=12, answer=answer, tokens=110, output=6, load_ms=0)
                    result = read.validate(raw, fields, False)
                    self.assertTrue(score.assess(probe, result)["exact"])

    def test_invalid_answer_and_telemetry_rejected(self):
        fields = dict(method="joint", swap=0)
        good = dict(**fields, ms=10, answer=dict(label="支持", refs="A"), tokens=12, output=6, load_ms=1)
        with self.assertRaises(ValueError):
            read.validate(good, fields, True)
        for patch_row in ({"tokens": True}, {"load_ms": -1}, {"answer": {"A": "不足", "B": "支持"}},
                          {"answer": {"label": "反驳", "refs": "C"}}, {"error": "invalid"}):
            with self.assertRaises(ValueError):
                read.validate({**good, **patch_row}, fields, False)
        with self.assertRaises(ValueError):
            read.validate(dict(good, sample=dict(card_mib=32, resident_bytes=-1)), fields, True)

    def test_failures_in_denominator(self):
        group = {key: sample for (_, method, mode), key, sample in read.block(self.rows, 0, self.meta)
                 if (method, mode) == ("pages", "plain")}
        result, stats = score.describe(group)
        totals = result["totals"]
        self.assertEqual((len(group), totals["failures"], totals["n"]), (128, 128, 128))
        self.assertEqual(totals["exact"] + totals["both"] + totals["comparable"] + totals["extra_wrong"], 0)
        self.assertEqual(score.agreement(group, group, stats, stats)["shared"], 0)

    def test_risks_and_consensus(self):
        p = self.probes["冲突"]
        other = "反驳" if p.first_stance == "支持" else "支持"
        backward = dict(label="冲突", refs="AB", A=other, B=p.first_stance)
        wrong = score.assess(p, backward)
        self.assertTrue(wrong["risk"] and wrong["common"] and not wrong["exact"])
        self.assertFalse(wrong["extra_wrong"])
        direct = dict(label="冲突", refs="AB")
        a, b = {1: (p, direct, {})}, {1: (p, backward, {})}
        self.assertEqual(score.agreement(a, b, {1: score.assess(p, direct)}, {1: wrong}),
                         dict(shared=1, wrong=1, risk=1))
        lost = score.assess(p, dict(label="支持", refs="A"))
        self.assertTrue(lost["risk"] and lost["conflict_to_one"])
        refused = score.assess(p, dict(label="不足", refs=""))
        self.assertTrue(refused["wrong_insufficient"] and not refused["risk"])
        extra = score.assess(self.probes["不足"], dict(A="支持", B="支持", label="支持", refs="AB"))
        self.assertTrue(extra["invalid"] and extra["asserted_on_insufficient"] and extra["same_side_extra"])

    def test_swapped_direction_and_refs(self):
        left = dict(label="反驳", refs="A", A="反驳", B="不足")
        right = dict(label="反驳", refs="B", A="不足", B="反驳")
        self.assertEqual(score.canonical(left, 0), score.canonical(right, 1))
        self.assertNotEqual(score.canonical(left, 0), score.canonical(right, 0))

    def test_paired_draws_preserve_whole_cases_and_strata(self):
        data = {(p.key, swap): (p, {}, {}) for part in exp.trials() for p, swap in part}
        strata = {p.family: p.group for p, _, _ in data.values()}
        draws = score.resamples(data, 100)
        self.assertEqual(draws, score.resamples(data, 100))
        for draw in draws:
            self.assertEqual(Counter(strata[f] for f in draw), Counter(strata.values()))
        old, new = {k: {"x": False} for k in data}, {k: {"x": True} for k in data}
        net = score.difference(data, old, new, "x", draws)
        self.assertEqual((net["cases_up"], net["up"], net["interval"]), (32, 256, [100, 100]))
        self.assertEqual(len(set(score.comparisons())), 12)
