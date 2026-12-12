# Documentation Index

| Document | Purpose |
|---|---|
| [`../MASTER_PLAN.md`](../MASTER_PLAN.md) | Full unification plan: architecture, phases, timeline, risks |
| [`PHASE0_REPORT.md`](PHASE0_REPORT.md) | Phase 0 actions, findings, acceptance, next steps |
| [`BASELINE.md`](BASELINE.md) | Generated code/dependency audit (re-runnable) |
| [`baseline.json`](baseline.json) | Machine-readable audit snapshot |
| [`adr/ADR-001-unified-architecture.md`](adr/ADR-001-unified-architecture.md) | Kernel + plugin mesh decision record |

## Regenerate the baseline

```powershell
python scripts\baseline_audit.py
```

## Conventions

- ADRs are numbered and immutable once accepted; supersede rather than edit.
- Phase reports are written at the end of each phase.
- The plan is the source of truth for scope; the baseline is the source of
  truth for what currently compiles.
