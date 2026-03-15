---
name: audit
description: Run code audit and static analysis for bugs, unit mismatches, and formula errors
user-invocable: true
---

Perform a comprehensive code audit of the polymarket weather trading system.

1. Run `python -m scripts.agents.code_audit --verbose` to get the automated static analysis
2. Run `python -m scripts.agents.integration_test --verbose` to check data flow integrity
3. Run `python -m scripts.agents.unit_test --verbose` to check for unit mismatches and formula errors
4. Audit scheduler, collectors, models, trading, and any other relevant code for potential bugs or issues
5. Collect all findings from the above steps into a single report
6. Prioritize findings based on severity (critical, high, medium, low)
7. For critical and high severity issues, immediately investigate and fix them
8. Review the findings and investigate any bugs or warnings
9. For each bug found:
   - Read the relevant source file to understand the context
   - Determine if it's a real bug or false positive
   - If real, fix it directly
   - If the fix changes model behavior, note the impact
10. Produce a summary table of findings with severity, file, and status (fixed/acknowledged/false-positive)
11. Check if any fixes need the scheduler restarted (`launchctl unload/load ~/Library/LaunchAgents/com.polymarket.weather.plist`)
12. Update changelog and documentation for bugs found and fixed
13. Communicate findings and fixes to the team for awareness and future prevention