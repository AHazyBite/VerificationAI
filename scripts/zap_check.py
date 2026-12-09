#!/usr/bin/env python3
"""Fail the build when the ZAP baseline report contains a high-risk alert."""
import json
import sys


def main(path: str) -> int:
    try:
        report = json.load(open(path))
    except (OSError, ValueError):
        print(f"zap: no readable report at {path} (did the scan run?)", file=sys.stderr)
        return 2
    high, other = [], 0
    for site in report.get("site", []):
        for alert in site.get("alerts", []):
            if int(alert.get("riskcode", 0)) >= 3:
                high.append(f"{alert.get('name')} ({len(alert.get('instances', []))} instances)")
            else:
                other += 1
    print(f"zap: {len(high)} high-risk alerts, {other} lower-risk alerts (see the HTML report)")
    for item in high:
        print(f"  HIGH: {item}", file=sys.stderr)
    return 1 if high else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "security-reports/zap-baseline.json"))
