# Architecture Index

This page is the architecture entry point for NovaLake.

Start with `docs/evolution.md`: the current architecture and data flow, and how each module and tool changed the platform.

## Baseline

- Module 1 formal architecture: `docs/architecture/module_01_lakehouse_foundation.md`
- Module 2 formal architecture: `docs/architecture/module_02_storage_evolution.md`
- Module 3 formal architecture: `docs/architecture/module_03_catalog_metadata_foundation.md`
- Module 3.5 formal architecture: `docs/architecture/module_03_5_agent_ready_baseline.md`
- Module 4 formal architecture: `docs/architecture/module_04_asset_orchestration.md`
- Module 5 formal architecture: `docs/architecture/module_05_wap_and_duckdb.md`
- Module 6 formal architecture: `docs/architecture/module_06_contracts_and_lineage.md`
- Module 7 formal architecture: `docs/architecture/module_07_mcp_agent_operator.md`
- Module 8 formal architecture: `docs/architecture/module_08_cdc_ingestion.md`
- Module 9 formal architecture: `docs/architecture/module_09_agent_builder.md`
- Module 10 formal architecture: `docs/architecture/module_10_semantic_layer_bi.md`
- Module 11 formal architecture: `docs/architecture/module_11_platform_console.md`
- Module 11 phase 6 plan (environments, feature branches, and actions from the console, ADR-024 accepted): `docs/architecture/module_11_phase_6_environments.md`
- Module 11 phase 7 plan (platform wiki in the console and one guide per tool): `docs/architecture/module_11_phase_7_wiki.md`
- Module 12 plan (reliable operations: freshness, schedule, change feed, alerts, backups): `docs/architecture/module_12_reliable_operations.md`

Module 11 (Platform Gateway and Console) is the current baseline of the project.

Architecture diagrams (D2, ADR-017):
- Current platform: `docs/diagrams/platform.svg` (source `docs/diagrams/src/platform.d2`)
- Platform after each module: `docs/diagrams/evolution/<module>.svg`, animated in `docs/diagrams/evolution.gif`
- Regenerate: `.\scripts\render_diagrams.ps1` or `./scripts/render_diagrams.sh`

Historical diagram references (Modules 1 and 2):
- Module 1 diagram: `docs/diagrams/module-1.png`
- Module 2 storage evolution diagram: `docs/diagrams/module-2 Storage Evolution.png`

## Supporting Architecture Artifacts

- Use case: `docs/use_case.md`
- Domain model: `docs/domain_model.md`
- Requirements: `docs/requirements.md`
- Metadata contract: `metadata/datasets.yaml`
- Architectural decisions (ADRs): `docs/decisions.md`
- Stabilization notes: `docs/stabilization.md`
- Roadmap: `docs/roadmap.md`

## Historical Source Diagrams

- Module 1: `docs/diagrams/module1-v1.mmd`
- Module 2 storage evolution stub: `docs/diagrams/module2-storage-evolution-stub.mmd`
