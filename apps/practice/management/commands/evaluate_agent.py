from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Run the synthetic model evaluation. Fixture answers are not a substitute."

    def add_arguments(self, parser):
        parser.add_argument("--backend", required=True)
        parser.add_argument("--suite", required=True)
        parser.add_argument("--repeat", type=int, default=1, choices=range(1, 11))
        parser.add_argument("--strict", action="store_true", help="出现未通过或未验证时返回非零退出码")

    def handle(self, *args, **options):
        database_name = settings.DATABASES["default"]["NAME"]
        if getattr(settings, "APP_ENV", "") != "test" or database_name not in {"law_eval", "test_law_eval"}:
            self.stderr.write("评测命令拒绝在当前配置下运行")
            raise SystemExit(2)
        if options["backend"] != "ollama" or options["suite"] not in {"synthetic_v1", "synthetic_v2"}:
            self.stderr.write("真实模型评测不能改用固定答案")
            raise SystemExit(2)
        from apps.practice.evaluation import evaluate_samples
        from apps.practice.skills import _ollama_generate, ollama_available

        if not ollama_available():
            self.stdout.write("未验证")
            if options["strict"]:
                raise SystemExit(1)
            return
        success = True
        for run in range(1, options["repeat"] + 1):
            outcomes = evaluate_samples(_ollama_generate, options["suite"])
            passed = sum(item["passed"] is True for item in outcomes)
            missed = sum(item["passed"] is None for item in outcomes)
            failed = len(outcomes) - passed - missed
            success &= passed == len(outcomes)
            self.stdout.write(f"第 {run} 轮，样本 {len(outcomes)}，通过 {passed}，未通过 {failed}，未验证 {missed}")
            for item in outcomes:
                self.stdout.write(item["name"] + {True: " 通过", False: " 未通过", None: " 未验证"}[item["passed"]])
        if options["strict"] and not success:
            raise SystemExit(1)
