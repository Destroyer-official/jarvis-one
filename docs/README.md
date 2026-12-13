# Documentation Index

| Document | Purpose |
|---|---|
| [`architecture/master-plan.md`](architecture/master-plan.md) | Full unification plan: architecture, phases, timeline, risks |
| [`adr/ADR-001-unified-architecture.md`](adr/ADR-001-unified-architecture.md) | Kernel + plugin mesh decision record |
| [`reports/phase-0.md`](reports/phase-0.md) | Phase 0 — freeze, backup, baseline |
| [`reports/phase-5.md`](reports/phase-5.md) | Phase 5 — vision (YOLO plugin, gateway routes, events) |
| [`BASELINE.md`](BASELINE.md) | Generated code/dependency audit (re-runnable) |
| [`baseline.json`](baseline.json) | Machine-readable audit snapshot |

## Regenerate the baseline

```powershell
python scripts\baseline_audit.py
```

## Conventions

- ADRs are numbered and immutable once accepted; supersede rather than edit.
- Phase reports are written at the end of each phase.
- The plan is the source of truth for scope; the baseline is the source of
  truth for what currently compiles.
