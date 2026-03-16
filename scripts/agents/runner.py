"""
Agent Runner — Execute operational agents individually or together.

Usage:
    python -m scripts.agents.runner                          # all agents
    python -m scripts.agents.runner --agents health_ops edge_analysis
    python -m scripts.agents.runner --list
    python -m scripts.agents.runner --resolve
"""

import inspect
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

AGENT_REGISTRY = {
    "health_ops": {
        "module": "scripts.agents.health_ops",
        "description": "Pipeline health, collector freshness, dry-run P&L",
        "category": "Operations/Monitoring",
        "schedule": "Every 30 minutes",
    },
    "code_audit": {
        "module": "scripts.agents.code_audit",
        "description": "Static analysis for bugs, unit mismatches, formula errors",
        "category": "Quality/Safety",
        "schedule": "Daily at 06:00 UTC",
    },
    "edge_analysis": {
        "module": "scripts.agents.edge_analysis",
        "description": "Backtest edge, P&L calibration, model vs market comparison",
        "category": "Strategy/Analytics",
        "schedule": "Weekly (Sunday 00:00 UTC)",
    },
    "integration_test": {
        "module": "scripts.agents.integration_test",
        "description": "Schema validation, data flow checks, migration verification",
        "category": "Integration Testing",
        "schedule": "On-demand",
    },
}


def run_agent(name, **kwargs):
    info = AGENT_REGISTRY[name]
    module = __import__(info["module"], fromlist=["run"])
    start = time.time()
    try:
        sig = inspect.signature(module.run)
        valid_kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
        report, exit_code = module.run(**valid_kwargs)
        return report, exit_code, int((time.time() - start) * 1000)
    except Exception as e:
        return {"agent": name, "error": str(e)}, 2, int((time.time() - start) * 1000)


def run(agents=None, as_json=False, resolve=False):
    if agents is None:
        agents = list(AGENT_REGISTRY.keys())
    combined = {
        "runner": "ops_agents",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "agents_run": agents,
        "results": {},
    }
    overall_code = 0
    for name in agents:
        if name not in AGENT_REGISTRY:
            print(f"Unknown agent: {name}. Available: {list(AGENT_REGISTRY.keys())}")
            continue
        if not as_json:
            print(f"\n{'━' * 60}")
            print(f"  Running: {name} — {AGENT_REGISTRY[name]['description']}")
            print(f"{'━' * 60}")
        kwargs = {"as_json": False}
        if name == "health_ops":
            kwargs["resolve"] = resolve
        if name == "code_audit":
            kwargs["verbose"] = True
        report, code, ms = run_agent(name, **kwargs)
        combined["results"][name] = {
            "exit_code": code,
            "duration_ms": ms,
            "overall": report.get("overall", "?"),
        }
        if as_json:
            combined["results"][name]["report"] = report
        overall_code = max(overall_code, code)
    combined["overall_exit_code"] = overall_code
    if not as_json:
        print(f"\n{'━' * 60}")
        print("  COMBINED RESULTS")
        print(f"{'━' * 60}")
        icons = {
            "HEALTHY": "OK",
            "CLEAN": "OK",
            "PASS": "OK",
            "EDGE_CONFIRMED": "OK",
            "WARNING": "!!",
            "WARNINGS": "!!",
            "WARN": "!!",
            "EDGE_MARGINAL": "!!",
            "CRITICAL": "XX",
            "BUGS_FOUND": "XX",
            "FAIL": "XX",
            "NO_EDGE": "XX",
        }
        for name, res in combined["results"].items():
            s = res["overall"]
            print(f"  [{icons.get(s, '??')}] {name:<20} {s:<18} ({res['duration_ms']}ms)")
    else:
        print(json.dumps(combined, indent=2, default=str))
    return combined, overall_code


def list_agents():
    print("\nAvailable Agents:")
    print(f"{'Name':<20} {'Category':<22} {'Schedule':<25} Description")
    print("-" * 95)
    for name, info in AGENT_REGISTRY.items():
        print(f"{name:<20} {info['category']:<22} {info['schedule']:<25} {info['description']}")


if __name__ == "__main__":
    if "--list" in sys.argv:
        list_agents()
        sys.exit(0)
    agents = None
    if "--agents" in sys.argv:
        idx = sys.argv.index("--agents")
        agents = [a for a in sys.argv[idx + 1 :] if not a.startswith("--")]
    _, code = run(agents=agents, as_json="--json" in sys.argv, resolve="--resolve" in sys.argv)
    sys.exit(code)
