"""Service coverage must remain remote, precise, and protected across updates."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from loon_resources import content_rules, pinned_uri
from rolling_rules import catalog, eligible
from route_diagnostics import Router
from upstream_review import _overlap_index, parse_source, runtime_baseline

AGENTS = ('muse.ai', 'metaaivm.com', 'metaaiusercontent.com',
          'cue.im', 'manus.im', 'manuscdn.com')
DUOLINGO = ('duolingo.com', 'duolingo.cn')


class ServiceSubscriptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = json.loads((ROOT / 'build/profile.json').read_text())
        cls.router = Router(ROOT)
        cls.guards = set(json.loads((ROOT / 'rules/routing_guardrails.json').read_text())
                         ['protected_proxy_domains'])

    def test_existing_remote_owners_and_local_rules_remain_unchanged(self):
        remote = self.model['remote_rules']
        self.assertEqual(len(remote), 44)
        self.assertEqual([r['source_group'] for r in remote[:2]], ['AdBlock', 'Crypto'])
        self.assertEqual(remote[-1]['source_group'], 'ChinaDirect')
        self.assertFalse(any(r['value'] in AGENTS + DUOLINGO for r in self.model['rules']))
        self.assertFalse({'Muse', 'Cue', 'Duolingo'} & {g['name'] for g in self.model['groups']})
        for tag, policy, old_path, roots in (
            ('Our-AIScoped', 'AI', 'rules/releases/v7.0.3/AIScoped.lsr', AGENTS),
            ('Our-SharedInfrastructure', 'Proxy',
             'rules/releases/v7.0.16/SharedInfrastructure.lsr', DUOLINGO),
        ):
            with self.subTest(tag=tag):
                rows = [r for r in remote if r['tag'] == tag]
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertEqual(row['policy'], policy)
                ref = pinned_uri(row['uri'])
                self.assertRegex(ref['commit'], r'^[a-f0-9]{40}$')
                active = content_rules((ROOT / ref['path']).read_bytes())
                self.assertTrue(set(content_rules((ROOT / old_path).read_bytes())) <= set(active))
                self.assertTrue({'DOMAIN-SUFFIX,' + host for host in roots} <= set(active))
                self.assertEqual(len(active), len(set(active)))
                self.assertTrue(all(re.fullmatch(r'DOMAIN(?:-SUFFIX)?,[a-z0-9.-]+', r)
                                    for r in active))
        self.assertEqual(self.model['rules'][-2]['type'], 'GEOIP')
        self.assertEqual(self.model['rules'][-1]['type'], 'FINAL')

    def test_roots_and_subdomains_select_remote_owner_before_fallback(self):
        for roots, policy, resource in (
            (AGENTS, 'AI', '/AIScoped.lsr'),
            (DUOLINGO, 'Proxy', '/SharedInfrastructure.lsr'),
        ):
            for root in roots:
                for host in (root, 'www.' + root, 'api.' + root, 'cdn.assets.' + root):
                    for country in (None, 'CN', 'US'):
                        with self.subTest(host=host, country=country):
                            decision = self.router.match(host, country=country)
                            self.assertEqual(decision['predicted_policy'], policy)
                            self.assertTrue(decision['first_match']['source'].endswith(resource))
                            self.assertEqual(decision['first_match']['rule'], 'DOMAIN-SUFFIX,' + root)

    def test_domain_boundaries_do_not_capture_lookalikes(self):
        for root in AGENTS + DUOLINGO:
            for host in ('not' + root, root + '.unrelated.example'):
                with self.subTest(host=host):
                    decision = self.router.match(host)
                    rule = (decision['first_match'] or {}).get('rule')
                    self.assertNotEqual(rule, 'DOMAIN-SUFFIX,' + root)
        for host, policy in (
            ('taobao.com', 'DIRECT'), ('quark.cn', 'DIRECT'),
            ('binance.com', 'Crypto'), ('raw.githubusercontent.com', 'Proxy'),
            ('chatgpt.com', 'ChatGPT'), ('facebook.com', 'Facebook'),
            ('stripe.com', 'Proxy'), ('wikipedia.org', 'Proxy'),
        ):
            with self.subTest(host=host):
                self.assertEqual(self.router.match(host)['predicted_policy'], policy)

    def test_live_sources_use_existing_remote_owners(self):
        sources = {s['id']: s for s in catalog(ROOT, runtime_baseline(ROOT))}
        for name, group, policy in (
            ('meta-ai', 'AI', 'AI'), ('manus', 'AI', 'AI'),
            ('duolingo', 'SharedInfrastructure', 'Proxy'),
        ):
            source = sources['rolling-v2-' + name]
            self.assertEqual(source['group'], group)
            self.assertEqual(source['policy'], policy)
            self.assertEqual(source['format'], 'v2fly')
            self.assertTrue(source['enabled'])
            self.assertNotIn('path', source)
            self.assertEqual(source['url'],
                'https://raw.githubusercontent.com/v2fly/domain-list-community/master/data/' + name)
            self.assertEqual(set(source['skip_attrs']), {'ads', 'telemetry'})

    def test_cn_attribute_keeps_service_route_and_tracking_is_not_imported(self):
        source = next(s for s in catalog(ROOT, {'SharedInfrastructure'})
                      if s['id'] == 'rolling-v2-duolingo')
        rules, _ = parse_source(source, (
            'duolingo.com\nduolingo.cn @cn\n'
            'ads-api.duolingo.com @ads\n'
            'analytics.vpc.duolingo.com @ads @telemetry\n'
            'metrics.duolingo.com @telemetry\n').encode())
        self.assertEqual(rules, {'DOMAIN-SUFFIX,duolingo.com', 'DOMAIN-SUFFIX,duolingo.cn'})

    def test_rolling_updates_cannot_block_or_send_protected_services_direct(self):
        self.assertTrue(set(AGENTS + DUOLINGO) <= self.guards)
        baseline = {g: set() for g in ('AdBlock', 'ChinaDirect', 'DomesticCore',
                                       'DomesticAI', 'SteamCN')}
        lookup, domains = _overlap_index(baseline)
        for group in baseline:
            source = {'id': 'ok', 'group': group, 'status': 'PARSED_FOR_REVIEW',
                      'enabled': True, 'url': 'https://example.org/rules', 'sha256': '1' * 64}
            for root in AGENTS + DUOLINGO:
                for rule in ('DOMAIN-SUFFIX,' + root, 'DOMAIN,api.' + root):
                    with self.subTest(group=group, rule=rule):
                        row = {'rule': rule, 'review_tier': 'STANDARD',
                               'other_groups': [], 'source_ids': ['ok']}
                        ok, _, _ = eligible(group, row, {'ok': source}, set(), baseline,
                                            lookup, domains, self.guards)
                        self.assertFalse(ok)


if __name__ == '__main__':
    unittest.main()
