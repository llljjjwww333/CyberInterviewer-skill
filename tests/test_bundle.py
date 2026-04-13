from __future__ import annotations

import importlib.util
import pathlib
import unittest
from unittest import mock
from urllib.error import URLError


ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_runtime():
    runtime_path = ROOT / "src" / "index.py"
    spec = importlib.util.spec_from_file_location("cyber_interviewer_runtime", runtime_path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


class BundleTests(unittest.TestCase):
    def test_manifest_has_required_fields(self):
        manifest = (ROOT / "manifest.yaml").read_text(encoding="utf-8")
        for field in [
            'name: "cyber-interviewer"',
            'version: "0.2.0"',
            'author: "junwe"',
            'runtime: "python"',
            'entry: "src/index.py"',
            'description:',
        ]:
            self.assertIn(field, manifest)

    def test_skill_frontmatter_has_no_todo(self):
        skill_md = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: cyber-interviewer", skill_md)
        self.assertNotIn("TODO", skill_md)

    def test_handler_returns_normalized_payload_in_dry_run(self):
        runtime = load_runtime()
        result = runtime.handler(
            {
                "resume_path": "resume.pdf",
                "repo_urls": [
                    "https://github.com/example/repo-a",
                    "https://github.com/example/repo-b",
                ],
                "target_role": "ml engineer",
                "mode": "both",
                "dry_run": True,
            }
        )
        self.assertEqual(result["skill"], "cyber-interviewer")
        normalized = result["normalized_input"]
        self.assertEqual(normalized["target_role"], "ml engineer")
        self.assertEqual(
            normalized["repo_urls"],
            [
                "https://github.com/example/repo-a",
                "https://github.com/example/repo-b",
            ],
        )
        self.assertGreaterEqual(len(normalized["search_queries"]), 3)
        self.assertNotIn("analysis", result)
        self.assertEqual(result["task_brief"]["required_outputs"][-1], "final_analysis_report_after_interview")

    def test_handler_requires_some_input(self):
        runtime = load_runtime()
        with self.assertRaises(ValueError):
            runtime.handler({"dry_run": True, "auto_find_resume": False})

    def test_single_repo_field_still_works(self):
        runtime = load_runtime()
        result = runtime.handler(
            {
                "resume_path": "resume.pdf",
                "repo_url": "https://github.com/example/repo",
                "dry_run": True,
            }
        )
        normalized = result["normalized_input"]
        self.assertEqual(normalized["repo_urls"], ["https://github.com/example/repo"])
        self.assertEqual(normalized["repo_url"], "https://github.com/example/repo")

    def test_github_username_discovers_public_repos(self):
        runtime = load_runtime()
        fake_payload = [
            {
                "name": "ZPblog",
                "html_url": "https://github.com/llljjjwww333/ZPblog",
                "fork": False,
            },
            {
                "name": "StockDashboard",
                "html_url": "https://github.com/llljjjwww333/StockDashboard",
                "fork": False,
            },
            {
                "name": "forked-project",
                "html_url": "https://github.com/llljjjwww333/forked-project",
                "fork": True,
            },
        ]
        with mock.patch.object(runtime, "_fetch_json", return_value=fake_payload):
            result = runtime.handler(
                {
                    "resume_path": "resume.pdf",
                    "github_username": "llljjjwww333",
                    "repo_limit": 5,
                    "dry_run": True,
                }
            )
        normalized = result["normalized_input"]
        self.assertEqual(normalized["github_username"], "llljjjwww333")
        self.assertEqual(
            normalized["repo_urls"],
            [
                "https://github.com/llljjjwww333/ZPblog",
                "https://github.com/llljjjwww333/StockDashboard",
            ],
        )
        self.assertIn("Discovered 2 public GitHub repositories", normalized["discovery_notes"][0])

    def test_github_username_can_filter_repo_names(self):
        runtime = load_runtime()
        fake_payload = [
            {
                "name": "ZPblog",
                "html_url": "https://github.com/llljjjwww333/ZPblog",
                "fork": False,
            },
            {
                "name": "StockDashboard",
                "html_url": "https://github.com/llljjjwww333/StockDashboard",
                "fork": False,
            },
        ]
        with mock.patch.object(runtime, "_fetch_json", return_value=fake_payload):
            result = runtime.handler(
                {
                    "github_username": "llljjjwww333",
                    "repo_names": ["StockDashboard"],
                    "dry_run": True,
                }
            )
        normalized = result["normalized_input"]
        self.assertEqual(
            normalized["repo_urls"],
            ["https://github.com/llljjjwww333/StockDashboard"],
        )

    def test_github_username_falls_back_to_html_discovery(self):
        runtime = load_runtime()
        fake_html = """
        <a href="/llljjjwww333/ZPblog" itemprop="name codeRepository">ZPblog</a>
        <a href="/llljjjwww333/StockDashboard" itemprop="name codeRepository">StockDashboard</a>
        """
        with mock.patch.object(runtime, "_fetch_json", side_effect=URLError("rate limited")):
            with mock.patch.object(runtime, "_fetch_text", return_value=fake_html):
                result = runtime.handler(
                    {
                        "github_username": "llljjjwww333",
                        "repo_limit": 5,
                        "dry_run": True,
                    }
                )
        normalized = result["normalized_input"]
        self.assertEqual(
            normalized["repo_urls"],
            [
                "https://github.com/llljjjwww333/ZPblog",
                "https://github.com/llljjjwww333/StockDashboard",
            ],
        )

    def test_full_handler_assembles_analysis(self):
        runtime = load_runtime()
        fake_analysis = {
            "candidate_snapshot": "snapshot",
            "resume_review": {"risks": [], "metric_count": 1, "name": "Tester"},
            "repositories": [],
            "checkout_notes": [],
            "current_interview_signals": [],
            "algorithm_plan": {
                "enabled": False,
                "reason": "disabled",
                "focus_areas": [],
                "implementation_language": "Python",
                "challenge_questions": [],
            },
            "avoidance_guide": [],
            "interview_protocol": {
                "report_timing": "after_all_questions",
                "live_feedback": False,
                "stop_when": ["ownership and scope"],
                "question_selection": "adaptive",
                "target_company_present": False,
                "signal_themes": [],
                "algorithm_enabled": False,
            },
            "question_ladder": [{"category": "warm-up", "question": "Q1"}],
            "mock_interview_plan": ["Warm-up"],
            "first_question": "Q1",
        }
        with mock.patch.object(runtime, "build_analysis", return_value=fake_analysis):
            result = runtime.handler(
                {
                    "resume_path": "resume.pdf",
                    "repo_url": "https://github.com/example/repo",
                }
            )
        self.assertIn("analysis", result)
        self.assertIn("report_markdown", result)
        self.assertEqual(result["analysis"]["first_question"], "Q1")

    def test_company_queries_prioritize_company_name(self):
        runtime = load_runtime()
        result = runtime.handler(
            {
                "resume_path": "resume.pdf",
                "repo_url": "https://github.com/example/repo",
                "target_role": "backend engineer",
                "target_company": "ByteDance",
                "dry_run": True,
            }
        )
        queries = result["normalized_input"]["search_queries"]
        self.assertTrue(all("ByteDance" in query for query in queries[:4]))
        self.assertTrue(all("site:" in query for query in queries[:4]))
        self.assertIn("nowcoder.com", " ".join(queries))

    def test_question_ladder_starts_from_code_detail(self):
        runtime = load_runtime()
        normalized = {
            "target_role": "backend engineer",
            "target_company": "ByteDance",
        }
        resume = {"risks": ["lack of metrics"]}
        repo_results = [
            {
                "name": "demo-repo",
                "status": "ok",
                "risks": ["No obvious tests directory was detected."],
                "key_files": [{"path": "E:/demo/main.py"}],
                "interview_questions": ["Walk through the control flow of main.py in demo-repo. What happens from input to output?"],
            }
        ]
        interview_signals = [{"title": "ByteDance backend engineer system design interview", "snippet": "", "url": ""}]
        questions = runtime.build_question_ladder(normalized, resume, repo_results, interview_signals)
        self.assertIn("main.py", questions[0]["question"])
        self.assertNotIn("60-second version", questions[0]["question"])
        self.assertTrue(any(item["category"] == "algorithm-pressure" for item in questions))

    def test_algorithm_plan_enabled_for_backend_roles(self):
        runtime = load_runtime()
        normalized = {"target_role": "backend engineer"}
        repo_results = [{"dominant_languages": ["Python (12 files)"]}]
        interview_signals = [{"title": "Backend engineer coding interview", "snippet": "includes leetcode", "url": ""}]
        plan = runtime.build_algorithm_plan(normalized, repo_results, interview_signals)
        self.assertTrue(plan["enabled"])
        self.assertEqual(plan["implementation_language"], "Python")
        self.assertGreaterEqual(len(plan["challenge_questions"]), 1)

    def test_algorithm_plan_disabled_for_product_roles(self):
        runtime = load_runtime()
        normalized = {"target_role": "product manager"}
        plan = runtime.build_algorithm_plan(normalized, [], [])
        self.assertFalse(plan["enabled"])
        self.assertEqual(plan["challenge_questions"], [])

    def test_search_results_prefer_allowed_domains(self):
        runtime = load_runtime()
        normalized = {
            "search_queries": ["site:nowcoder.com ByteDance backend engineer 面经"],
            "search_domains": ["nowcoder.com", "1point3acres.com"],
            "target_company": "ByteDance",
        }
        fake_results = [
            {"title": "Generic blog", "url": "https://example.com/post", "snippet": "ByteDance backend engineer"},
            {"title": "牛客面经", "url": "https://www.nowcoder.com/discuss/123", "snippet": "ByteDance 后端 面经"},
        ]
        with mock.patch.object(runtime, "search_duckduckgo", return_value=fake_results):
            results = runtime.search_interview_signals(normalized)
        self.assertEqual(len(results), 1)
        self.assertIn("nowcoder.com", results[0]["url"])


if __name__ == "__main__":
    unittest.main()
