"""Rolling updates decide per matcher, preserving the curated formal baseline."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rolling_rules import catalog, covered, eligible, next_version
from upstream_review import _overlap_index, runtime_baseline


class RollingRulesTests(unittest.TestCase):
    def test_current_catalog_has_explicit_owner_for_every_live_group(self):
        baseline = runtime_baseline(ROOT)
        items = catalog(ROOT, baseline)
        self.assertEqual(len(items), len({s["id"] for s in items}))
        self.assertEqual(set(baseline) - {s["group"] for s in items}, {"DomesticAI"})
        self.assertEqual(next(s["group"] for s in items if s["id"] == "bm-openai"), "ChatGPT")
        self.assertEqual(next(s["group"] for s in items if s["id"] == "v2-anthropic"), "Claude")

    def test_independent_safe_addition_is_not_blocked_by_other_source(self):
        baseline = {"YouTube": {"DOMAIN-SUFFIX,youtube.com"},
                    "Google": {"DOMAIN-SUFFIX,google.com"},
                    "__local__": {"DOMAIN-SUFFIX,github.com"}}
        lookup, domains = _overlap_index(baseline)
        sources = {
            "ok": {"id": "ok", "group": "YouTube", "status": "PARSED_FOR_REVIEW",
                   "enabled": True, "url": "https://example.org", "sha256": "1" * 64},
            "broken": {"id": "broken", "group": "YouTube", "enabled": True,
                       "status": "UNAVAILABLE_OR_INVALID"},
        }
        def decide(rule, historical=(), owner_conflict=False, ids=("ok",)):
            return eligible("YouTube", {"rule": rule, "review_tier": "STANDARD",
                            "other_groups": ["Google"] if owner_conflict else [],
                            "source_ids": list(ids)}, sources, set(historical),
                            baseline, lookup, domains, set())[0]
        self.assertTrue(decide("DOMAIN,new-video.example.org"))
        self.assertFalse(decide("DOMAIN,new-video.example.org", ids=("broken",)))
        self.assertFalse(decide("DOMAIN,api.google.com"))
        self.assertFalse(decide("DOMAIN,api.github.com"))
        self.assertFalse(decide("DOMAIN-SUFFIX,youtube.com"))
        self.assertFalse(decide("DOMAIN,new-video.example.org", {"DOMAIN,new-video.example.org"}))
        self.assertFalse(decide("DOMAIN-KEYWORD,video"))
        self.assertFalse(decide("DOMAIN,new-video.example.org", owner_conflict=True))

    def test_protected_scope_is_not_blocked_or_sent_direct(self):
        baseline = {"AdBlock": set(), "ChinaDirect": set()}
        lookup, domains = _overlap_index(baseline)
        for group in baseline:
            source = {"id": "ok", "group": group, "status": "PARSED_FOR_REVIEW",
                      "enabled": True, "url": "https://example.org", "sha256": "1" * 64}
            row = {"rule": "DOMAIN,login.secure-bank.org", "review_tier": "STANDARD",
                   "other_groups": [], "source_ids": ["ok"]}
            self.assertFalse(eligible(group, row, {"ok": source}, set(), baseline,
                                      lookup, domains, {"secure-bank.org"})[0])

    def test_suffix_coverage_and_version_progress(self):
        self.assertTrue(covered("DOMAIN,cdn.service.com", {"DOMAIN-SUFFIX,service.com"}))
        self.assertFalse(covered("DOMAIN-SUFFIX,service.com", {"DOMAIN,service.com"}))
        self.assertFalse(covered("DOMAIN,notservice.com", {"DOMAIN-SUFFIX,service.com"}))
        self.assertEqual(next_version("v7.0.16"), "v7.0.17")


if __name__ == "__main__":
    unittest.main()
