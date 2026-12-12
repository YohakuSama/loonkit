#!/usr/bin/env python3
"""Roll forward the current formal configuration, preserving immutable releases.

Use the existing audited parsers and per-matcher risk evidence. Historical
curation stays intact; only rules admitted by this updater may be withdrawn.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess

import profile_model
import release_engine
import runtime_assets
from loon_resources import ROOT, content_rules, pinned_uri
from upstream_review import (
    build_report, runtime_baseline, _overlap_index, _semantic_expansion,
    _quality_flags, _domain_risk, canonical, fields, digest,
)
from rule_engine import filter_rule

STATE = "rules/rolling/state.json"
SOURCE_REMAP = {
    "bm-openai": "ChatGPT", "v2-openai": "ChatGPT",
    "bm-claude": "Claude", "v2-anthropic": "Claude",
    "bm-gemini": "Gemini", "v2-google-deepmind": "Gemini",
}
EXTRA_BM = {
    "GitHub": "GitHub", "Cloudflare": "Cloudflare",
    "Speedtest": "Speedtest", "Crypto": "Crypto",
}
# Additional live inputs for existing remote owners; the historical source
# catalog and published snapshots remain immutable.
EXTRA_V2 = {
    "AI": ("AI", ("meta-ai", "manus")),
    "SharedInfrastructure": ("Proxy", ("wikimedia", "duolingo")),
}
PARSED = {"PARSED_FOR_REVIEW", "PARSED_WITH_DOCUMENTED_EXCLUSIONS"}
# These scopes are deliberately maintained from reviewed local evidence.
# Do not invent an authoritative general-purpose domestic AI source.
CURATED = {"DomesticAI"}
SAFE_KINDS = {"DOMAIN", "DOMAIN-SUFFIX"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def catalog(root, owners):
    result = []
    for entry in read_json(root / "rules/sources.json")["sources"]:
        entry = dict(entry)
        if entry["id"] in SOURCE_REMAP:
            entry["group"] = entry["policy"] = SOURCE_REMAP[entry["id"]]
        if entry["group"] in owners:
            result.append(entry)
    for group, name in EXTRA_BM.items():
        if group in owners:
            result.append({
                "id": "rolling-bm-" + name.lower(), "group": group,
                "policy": group, "format": "loon", "enabled": True,
                "min_rules": 1, "role": "baseline",
                "url": "https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Loon/"
                       + name + "/" + name + ".list",
            })
    for group, (policy, names) in EXTRA_V2.items():
        if group not in owners:
            continue
        for name in names:
            result.append({
                "id": "rolling-v2-" + name, "group": group,
                "policy": policy, "format": "v2fly", "enabled": True,
                "min_rules": 1, "role": "baseline",
                "skip_attrs": ["ads", "telemetry"],
                "url": "https://raw.githubusercontent.com/v2fly/domain-list-community/master/data/" + name,
            })
    missing = set(owners) - {r["group"] for r in result}
    if missing - CURATED:
        raise ValueError("undeclared current source groups: " + repr(sorted(missing)))
    return result


def covered(rule, rules):
    if rule in rules:
        return True
    kind, host = fields(rule)
    if kind not in SAFE_KINDS:
        return False
    labels = host.split(".")
    return any("DOMAIN-SUFFIX," + ".".join(labels[i:]) in rules
               for i in range(len(labels)))


def local_domains(model):
    return {row["type"] + "," + row["value"] for row in model["rules"]
            if row["type"] in SAFE_KINDS}


def eligible(group, row, sources, historical, current, lookup, domains, protected):
    """Independent per-rule decision, never an all-or-nothing group gate."""
    rule = row["rule"]
    kind, host = fields(rule)
    if kind not in SAFE_KINDS:
        return False, "BROAD_OR_UNSUPPORTED_MATCHER", []
    if covered(rule, current[group]):
        return False, "ALREADY_COVERED", []
    if covered(rule, historical):
        return False, "HISTORICAL_CURATED_EXCLUSION", []
    if row.get("review_tier") != "STANDARD" or row.get("other_groups"):
        return False, "UPSTREAM_RISK_OR_OWNER_CONFLICT", []
    if _quality_flags(rule) or _semantic_expansion(rule, group, current, lookup, domains):
        return False, "CURRENT_EFFECTIVE_SCOPE_CONFLICT", []
    # Do not translate an ad suffix into a broader block without explicit evidence.
    if group == "AdBlock" and kind != "DOMAIN":
        return False, "ADBLOCK_SUFFIX_SCOPE", []
    risks = set(_domain_risk(rule, group, tuple(protected)))
    risks -= {"ADBLOCK_NEW_RULE_REQUIRES_EVIDENCE"}
    if risks:
        return False, "PROTECTED_SCOPE", []
    if group in {"AdBlock", "ChinaDirect", "DomesticCore", "DomesticAI", "SteamCN"} and any(
            host == p or host.endswith("." + p)
            or (kind == "DOMAIN-SUFFIX" and p.endswith("." + host))
            for p in protected):
        return False, "PROTECTED_DOMAIN_SCOPE", []
    if group == "Crypto" and kind == "DOMAIN-SUFFIX":
        # Keep the independently curated finance catalog free of nested roots.
        if any(fields(existing)[0] == "DOMAIN-SUFFIX"
               and fields(existing)[1].endswith("." + host)
               for existing in current[group]):
            return False, "CRYPTO_PARENT_SCOPE_EXPANSION", []
    filtered, reason, _ = filter_rule(group, rule, tuple(protected))
    if filtered != rule or reason:
        return False, "EXISTING_RULE_POLICY", []
    provenance = [
        sources[sid] for sid in row.get("source_ids", [])
        if sid in sources and sources[sid]["group"] == group
        and sources[sid].get("enabled") and sources[sid]["status"] in PARSED
        and sources[sid].get("sha256") and sources[sid].get("url")
    ]
    if not provenance:
        return False, "NO_VALID_UPSTREAM_PROVENANCE", []
    return True, "ACCEPTED", [
        {k: item[k] for k in ("id", "url", "sha256")} for item in provenance
    ]


def history_for(root, group, proposals, complete):
    # Frozen merged inputs provide a conservative exclusion baseline, not a
    # claim that every historic matcher came from a particular source.
    name = "AnimeCrazy" if group == "動畫瘋" else group
    old_name = "AI" if group in {"ChatGPT", "Claude", "Gemini"} else name
    old = root / "rules/inputs" / (old_name + ".list")
    seed = root / "rules/rolling/baselines" / (name + ".list")
    if old.exists():
        return {canonical(r) for r in content_rules(old.read_bytes())}
    if seed.exists():
        return set(content_rules(seed.read_bytes()))
    # New source families must establish a known initial baseline; otherwise
    # every intentionally excluded historic rule would look like a new rule.
    if complete:
        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_text("# Initial upstream scope; existing curated rules retained.\n"
                        + "\n".join(sorted(proposals)) + "\n", encoding="utf-8")
    return set(proposals)


def next_version(version):
    major, minor, patch = version.split(".")
    return ".".join((major, minor, str(int(patch) + 1)))


def group_asset(model, group):
    rows = [r for r in model["remote_rules"] if r["source_group"] == group]
    if len(rows) == 1:
        return rows[0]
    preferred = {"DomesticCore": "Our-DomesticCore", "Steam": "Our-Steam"}
    return next(r for r in rows if r["tag"] == preferred[group])


def prepare(root, output):
    release_engine.check(root)
    model = profile_model.load(root)
    baseline = runtime_baseline(root)
    spec = read_json(root / "build/release_spec.json")
    version = next_version(spec["stable_release_version"])
    sources = catalog(root, baseline)
    report, snapshots, evidence = build_report(root, baseline_rules=baseline,
                                              catalog_sources=sources)
    # Archive exact inputs and full rule-level evidence, not just a summary.
    for sid, data in snapshots.items():
        p = output / "snapshots" / (sid + ".txt")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    for name, data in evidence["include_snapshots"].items():
        p = output / "includes" / (name + ".txt")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    write_json(output / "full-diff.json", evidence["deltas"])
    write_json(output / "full-risk-audit.json", evidence["full_risk_audit"])
    rows = {r["id"]: r for r in report["sources"]}
    by_group = defaultdict(list)
    for row in rows.values():
        if row.get("enabled"):
            by_group[row["group"]].append(row)
    previous = root / STATE
    state = read_json(previous) if previous.exists() else {"schema_version": 1, "managed": {}}
    if state.get("schema_version") != 1:
        raise ValueError("unknown rolling state schema")
    managed = state["managed"]
    protected_file = root / "rules/routing_guardrails.json"
    guards = read_json(protected_file)
    protected = set(guards["protected_proxy_domains"])
    protected_before = set(protected)
    effective = {g: set(rules) for g, rules in baseline.items()}
    effective["__local__"] = local_domains(model)
    lookup, domains = _overlap_index(effective)
    changes, accepted, withheld, removed = [], {}, {}, {}
    for group, current in sorted(baseline.items()):
        proposals = evidence["unapproved_proposals"][group]
        group_rows = by_group[group]
        complete = bool(group_rows) and all(r["status"] in PARSED for r in group_rows)
        lossless = complete and all(r["status"] == "PARSED_FOR_REVIEW" for r in group_rows)
        history = history_for(root, group, proposals, complete)
        known = managed.get(group, {})
        additions = {}
        rejected = {}
        # A failure or excluded expression in one source never blocks an
        # independent match whose own source parsed and passed its checks.
        for row in evidence["full_risk_audit"][group]["additions"]:
            ok, reason, provenance = eligible(group, row, rows, history, effective,
                                              lookup, domains, protected)
            rule = row["rule"]
            if not ok:
                rejected[rule] = reason
                continue
            additions[rule] = provenance
        # Avoid redundant rules within a newly accepted batch (including nested suffixes).
        batch = set(additions)
        for rule in sorted(batch):
            if covered(rule, batch - {rule}):
                del additions[rule]
                rejected[rule] = "REDUNDANT_WITH_ACCEPTED_BATCH"
        # Only remove rules introduced by rolling updates, never inherited
        # reviewed rules. Require two complete observations of absence.
        deletions = set()
        for rule, info in list(known.items()):
            if rule not in current:
                del known[rule]
            elif covered(rule, proposals):
                info["missing_runs"] = 0
            elif lossless and all(
                    p["id"] in rows and rows[p["id"]]["status"] == "PARSED_FOR_REVIEW"
                    for p in info["sources"]):
                info["missing_runs"] = info.get("missing_runs", 0) + 1
                if info["missing_runs"] >= 2:
                    deletions.add(rule)
            else:
                info["missing_runs"] = 0
        for rule, provenance in additions.items():
            known[rule] = {"sources": provenance, "missing_runs": 0}
            # Crypto routes are explicitly proxy-protected in the formal model.
            if group == "Crypto":
                protected.add(fields(rule)[1])
        if additions or deletions:
            asset = group_asset(model, group)
            source_path = root / pinned_uri(asset["uri"])["path"]
            raw = source_path.read_text(encoding="utf-8")
            existing = set(content_rules(raw.encode()))
            if not deletions <= existing:
                raise ValueError("managed rules moved to another resource; no silent deletion")
            lines = [line for line in raw.splitlines() if line.strip() not in deletions]
            if additions:
                lines += ["# Rolling upstream additions; provenance: rules/rolling/state.json",
                          "# Upstream licenses: rules/LICENSE.GPL-2.0, LICENSE.MIT-V2FLY, LICENSE.WTFPL-FELIXONMARS"]
                lines += sorted(additions)
            payload = ("\n".join(lines) + "\n").encode()
            destination = Path("rules/releases") / version / source_path.name
            target = root / destination
            if target.exists():
                raise ValueError("refusing to overwrite released asset: " + str(destination))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            changes.append({"tag": asset["tag"], "old_uri": asset["uri"],
                            "path": destination.as_posix(), "sha256": digest(payload)})
            for rule in deletions:
                del known[rule]
        if known:
            managed[group] = known
        else:
            managed.pop(group, None)
        if additions:
            accepted[group] = sorted(additions)
        if deletions:
            removed[group] = sorted(deletions)
        if rejected:
            withheld[group] = rejected
    if state["managed"] or previous.exists():
        write_json(previous, state)
    if protected != protected_before:
        guards["protected_proxy_domains"] = sorted(protected)
        write_json(protected_file, guards)
    plan = {"base_version": spec["stable_release_version"], "version": version,
            "changes": changes, "accepted": accepted, "removed": removed,
            "withheld": withheld, "curated_without_upstream": sorted(set(baseline) - set(by_group)),
            "source_count": len(sources), "incomplete_sources": report["incomplete_sources"]}
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "report.json", report)
    write_json(output / "plan.json", plan)
    print(json.dumps({"sources": len(sources), "groups": len(baseline),
                      "added": sum(map(len, accepted.values())),
                      "removed": sum(map(len, removed.values())),
                      "withheld": sum(map(len, withheld.values())),
                      "changed_resources": len(changes)}, ensure_ascii=False))
    return plan


def activate(root, plan, asset_commit):
    if not re.fullmatch(r"[a-f0-9]{40}", asset_commit):
        raise ValueError("asset commit must be immutable")
    if not plan["changes"]:
        return
    if read_json(root / "build/release_spec.json")["stable_release_version"] != plan["base_version"]:
        raise ValueError("formal version changed during preparation")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    if head != asset_commit:
        raise ValueError("activation must use the exact prepared asset commit")
    release_engine.start_next(root, plan["version"])
    model = profile_model.load(root)
    by_tag = {row["tag"]: row for row in model["remote_rules"]}
    for change in plan["changes"]:
        row = by_tag[change["tag"]]
        path = change["path"]
        if row["uri"] != change["old_uri"] or digest((root / path).read_bytes()) != change["sha256"]:
            raise ValueError("stale or altered rolling resource")
        row["uri"] = "https://raw.githubusercontent.com/YohakuSama/loonkit/" + asset_commit + "/" + path
    profile_model.validate(model)
    # Preserve model ordering; sorting its keys would change General rendering.
    (root / "build/profile.json").write_bytes(release_engine.json_bytes(model))
    release_engine.write(root)
    (root / runtime_assets.LOCK).write_bytes(release_engine.json_bytes(runtime_assets.build_lock(root)))
    notes = root / "docs" / ("RELEASE_NOTES_" + plan["version"] + ".md")
    notes.write_text("# LoonKit " + plan["version"] + "\n\n"
                     "自动滚动规则更新，保留策略组、顺序与历史资源。\n\n"
                     "新增：" + str(sum(map(len, plan["accepted"].values()))) + " 条。\n\n"
                     "移除：" + str(sum(map(len, plan["removed"].values()))) + " 条（仅滚动机制管理的规则）。\n",
                     encoding="utf-8")
    release_engine.check(root)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("operation", choices=("prepare", "activate"))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--asset-commit")
    args = p.parse_args()
    if args.operation == "prepare":
        prepare(ROOT, args.output)
    else:
        activate(ROOT, read_json(args.output / "plan.json"), args.asset_commit or "")
