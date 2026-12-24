"""离线复算测试，不连接 Ollama。"""
import json
from unittest import TestCase
from unittest.mock import patch

from scripts.r3 import bench, compare


class BenchmarkTests(TestCase):
    def test_empty_and_inconsistent_refs(self):
        pages = dict(A="虚构句甲", B="虚构句乙")
        for answer in (dict(label="支持", refs="A"), dict(label="不足", refs="")):
            self.assertTrue(bench.classify(answer, pages, "position")["valid"])
        self.assertFalse(bench.classify(dict(label="反驳", refs="AB"), pages, "position")["valid"])
        self.assertFalse(bench.classify(dict(label="支持", A="不同", B=""), pages, "quote")["valid"])
        for refs in ("AA", "BA", "C", None):
            with self.assertRaises(ValueError):
                bench.classify(dict(label="反驳", refs=refs), pages, "position")

    def test_send_only_claim_and_sources_and_stop_on_alias(self):
        name = "qwen3:8b"
        sample = next(iter(bench.corpus().values()))
        result = dict(model=name, done=True, done_reason="stop", response='{"label":"不足","refs":""}',
                      prompt_eval_count=10, eval_count=7)
        with patch.object(bench.local, "api", return_value=result) as api:
            answer = bench.observe(name, "position", sample.claim, sample.texts)
            prompt = api.call_args.args[1]["prompt"]
            self.assertEqual(json.loads(prompt.removeprefix(bench.POSITION_RULE)),
                             [sample.claim, dict(zip("AB", sample.texts))])
            self.assertNotIn("response", answer)
            result["model"] = "other"
            with self.assertRaises(RuntimeError):
                bench.observe(name, "position", sample.claim, sample.texts)

    def test_reject_mutation_or_missing_round_and_count_failures(self):
        name, mode = "qwen3:8b", "position"
        probes = bench.corpus()
        sample = next(iter(probes.values()))
        with patch.object(bench, "identity", return_value=compare.WEIGHTS[name]), patch.object(
                bench.local, "api", return_value={"capabilities": ["completion"],
                                                 "model_info": {"general.parameter_count": 1}}):
            header = bench.header(name, mode)
        attempts = [dict(run=n, key=k, ms=10, valid=False, error="OSError")
                    for n in range(1, 4) for k in sorted(probes)]
        rows = [header, *attempts, dict(complete=True)]
        valid = compare.validate(rows, name, mode, probes)
        metrics, pairs = compare.metrics(valid, probes, mode)
        self.assertEqual(metrics["all"]["errors"], 720)
        for prefix, count, planned in (("label/", 4, 180), ("group/", 12, 60)):
            sizes = [m["planned"] for key, m in metrics.items() if key.startswith(prefix)]
            self.assertEqual(sizes, [planned] * count)
        self.assertEqual(compare.paired(pairs, pairs)["complete"], {"unchanged": 720})
        for invalid in ([header, *rows[2:]], [header, rows[2], *rows[2:]], [dict(header, model=bench.MODELS[name] + "0" * 52), *rows[1:]],
                        [dict(header, mode="quote"), *rows[1:]], [header, dict(rows[1], ms=float("nan")), *rows[2:]],
                        [header, dict(rows[1], valid=True), *rows[2:]], [header, dict(rows[1], key=sample.key + "x"),
                                                                          *rows[2:]]):
            with self.assertRaises(ValueError):
                compare.validate(invalid, name, mode, probes)
