# 0001 – Record architecture decisions

- Status: accepted
- Date: 2026-11-28

## Context

The project has several non-obvious decisions (single-worker scheduling, a persistent
transfer queue, credential encryption, TLS defaults). These are easy to break later if
the reasoning is lost.

## Decision

Use numbered Architecture Decision Records in `docs/adr/`, one file per decision, with
status, context, decision, consequences and alternatives. `PLAN.md` holds the current
implementation plan; ADRs record decisions that outlive a plan revision.

## Consequences

- Decisions are reviewable and linkable from code and README.
- Superseded ADRs are kept and marked as such instead of being deleted.
- The small overhead of writing an ADR is accepted for changes that affect
  architecture, security or operations.

## Alternatives

- Only a README: too easy to lose rationale.
- Comments in code: poor discoverability for cross-cutting decisions.
