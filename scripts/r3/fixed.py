"""按固定版本调用现有 synthetic_v2 评分，独立于 R1 四分类任务。"""
import argparse
import os

import django

from scripts.r3.bench import MODELS, header


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("model", choices=MODELS)
    args = parser.parse_args()
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    django.setup()
    from apps.practice import model_gateway as gateway
    from apps.practice.evaluation import evaluate_samples
    from apps.practice.models import ModelPurpose

    if gateway.local_endpoint() != ("127.0.0.1", 11434):
        raise SystemExit("仅支持本机回环服务")
    fingerprint = header(args.model, "quote")["model"]
    print(args.model, fingerprint, flush=True)

    def generate(prompt, *, skill):
        request = gateway.ModelRequest(skill, "synthetic", ModelPurpose.METRICS, args.model, prompt,
                                       digest=fingerprint)
        result = gateway.invoke(request, lambda: None)
        print(skill, result.status, result.input_tokens, result.output_tokens, flush=True)
        return result.text

    total = 0
    for n in range(1, 4):
        results = evaluate_samples(generate, "synthetic_v2")
        total += sum(result["passed"] is True for result in results)
        print(n, results, flush=True)
    print("passed", total, "/ 15")
    if total != 15:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
