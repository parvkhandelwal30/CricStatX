# CricStatX

# Architectural Decision Records (ADR)

> *Every long-lived software product is shaped by thousands of decisions. The quality of those decisions determines the quality of the product.*

---

| Property | Value |
|----------|-------|
| Document | Architectural Decision Records |
| Version | 1.0 |
| Status | Active |
| Product | CricStatX |
| Owner | Engineering Team |
| Last Updated | 31 July 2026 |

---

# Table of Contents

1. Purpose
2. What is an ADR?
3. ADR Lifecycle
4. ADR Template
5. Accepted Decisions
6. Pending Decisions
7. ADR Governance

---

# Chapter 1 — Purpose

Architectural Decision Records (ADRs) preserve the reasoning behind the major technical and architectural decisions made during the development of CricStatX.

Software architecture is not defined solely by code. It is the result of countless decisions regarding technology, data modeling, scalability, product boundaries, engineering practices, and long-term direction.

Without documenting those decisions, future contributors lose the context behind the system and risk introducing inconsistency or unnecessary redesign.

This document serves as the institutional memory of CricStatX.

It explains not only **what decisions were made**, but also **why they were made**, the alternatives that were considered, and the long-term consequences of each choice.

---

# Chapter 2 — What is an ADR?

An Architectural Decision Record captures a significant engineering decision that affects the platform.

Examples include:

- Technology selection
- Database architecture
- System architecture
- Product architecture
- Engineering workflow
- Scalability strategy
- Security approach
- API philosophy

Minor implementation details do **not** require an ADR.

Only decisions that influence the long-term evolution of CricStatX belong here.

---

# Chapter 3 — ADR Lifecycle

Every architectural decision follows the same lifecycle.

```text
Idea
    │
    ▼
Discussion
    │
    ▼
Alternatives
    │
    ▼
Decision
    │
    ▼
ADR Created
    │
    ▼
Implementation
    │
    ▼
Review
```

An architectural decision is **not considered complete until an ADR has been written and approved.**

---

# Chapter 4 — ADR Template

Every decision follows a consistent format.

```
ADR-XXX

Title

Status

Context

Decision

Alternatives Considered

Consequences

Related Documents

Date

Owner
```

---

# Chapter 5 — Accepted Decisions

---

# ADR-001

## Documentation-First Engineering

**Status**

Accepted

### Context

Complex software systems become difficult to maintain when implementation progresses faster than design.

Undocumented assumptions eventually become technical debt.

### Decision

CricStatX adopts a Documentation-First Engineering workflow.

Every significant capability follows:

```text
Idea

↓

Product Decision

↓

Documentation

↓

Architecture

↓

Design

↓

Implementation

↓

Testing

↓

Release
```

### Alternatives Considered

- Code-first development
- Prototype-first development
- Documentation after implementation

### Consequences

Positive

- Better consistency
- Reduced technical debt
- Easier onboarding
- Better architectural discussions
- Strong documentation culture

Negative

- Additional planning effort

### Related Documents

- PRODUCT.md
- ENGINEERING_PRINCIPLES.md

---

# ADR-002

## PostgreSQL as the Primary Database

**Status**

Accepted

### Context

Cricket data contains deeply interconnected entities:

- Matches
- Innings
- Deliveries
- Players
- Teams
- Venues

The platform requires strong relational integrity and analytical querying.

### Decision

Use PostgreSQL as the primary data store.

### Alternatives Considered

- MongoDB
- MySQL
- SQLite

### Consequences

Positive

- ACID compliance
- Referential integrity
- Excellent analytical SQL
- Mature indexing
- Scalability

Negative

- More schema planning
- Higher learning curve

### Related Documents

DATABASE.md

---

# ADR-003

## Fully Normalized Cricket Database

**Status**

Accepted

### Context

The CricStatX data model represents highly connected cricket entities.

A normalized schema provides flexibility, consistency, and efficient analytics.

### Decision

Store all major cricket entities as independent relational tables connected through foreign keys.

### Alternatives Considered

- Nested JSON storage
- Denormalized match documents
- Hybrid document model

### Consequences

Positive

- Better data integrity
- Easier analytics
- Reduced redundancy
- Clear relationships

Negative

- More joins
- Larger schema

---

# ADR-004

## Delivery as the Atomic Unit

**Status**

Accepted

### Context

Every measurable cricket event originates from a single delivery.

### Decision

The Delivery entity becomes the atomic unit of CricStatX.

All analytics are derived from deliveries.

### Consequences

This enables:

- Player statistics
- Team statistics
- Partnerships
- Strike rate
- Economy
- Dot balls
- Wagon Wheels
- Pitch Maps
- Win Probability
- Advanced Analytics

Everything begins with a delivery.

---

# ADR-005

## Intelligence Workspaces Instead of Pages

**Status**

Accepted

### Context

Traditional applications organize functionality around pages.

CricStatX exists to encourage exploration.

### Decision

The product is organized around Intelligence Workspaces.

Examples:

- Player Intelligence
- Team Intelligence
- Venue Intelligence
- League Intelligence

### Reason

Pages display information.

Workspaces encourage exploration.

This reinforces the core philosophy of CricStatX.

---

# ADR-006

## IPL as the Initial Product Scope

**Status**

Accepted

### Context

Supporting every cricket competition from day one would significantly increase development complexity.

### Decision

Version 1 focuses exclusively on the Indian Premier League.

### Consequences

Positive

- Faster development
- Better product quality
- Easier validation
- Reusable architecture

Future leagues will reuse the same platform.

---

# ADR-007

## Documentation as the Source of Truth

**Status**

Accepted

### Decision

Documentation and implementation must evolve together.

If implementation changes architecture, the documentation must be updated before the change is considered complete.

Outdated documentation is treated as a defect.

---

# ADR-008

## Documentation Hierarchy

**Status**

Accepted

### Decision

Documentation is organized into layers.

```
Vision

↓

Principles

↓

Architecture

↓

Product Design

↓

Engineering

↓

Operations
```

Each document has a single responsibility.

Duplication between documents should be avoided.

---

# ADR-013

## Analytics Engine Architecture, Cricket Domain Rules & Multi-Competition Extensibility

**Status**

Accepted

### Context

Milestone 1 completed validated, idempotent ingestion of 1,243 IPL matches (2,514 innings, 295,732 deliveries, 14,705 wickets, and 11,266 fielder records) into PostgreSQL 17. Per ADR-002 (`PostgreSQL as the Primary Database`), ADR-003 (`Fully Normalized Cricket Database`), and ADR-004 (`Delivery as the Atomic Unit`), CricStatX requires an analytics engine capable of serving accurate match scorecards, player/team intelligence workspaces (ADR-005), matchup splits, phase analytics, and future multidimensional queries.

Per ADR-006 (`IPL as the Initial Product Scope`), Version 1 focuses on the IPL while requiring future competitions to reuse the same platform. Current data and domain realities establish four architectural pressures:
1. Cricket rules (overs per side, balls per over, official powerplays, tie-breakers, points systems) vary across competitions and change across seasons within a competition.
2. Combining `deliveries`, `delivery_wickets`, and `delivery_fielders` in flat ungrouped SQL joins causes row multiplication that silently inflates runs, balls, and wickets.
3. Verified dataset characteristics include `34` Super Over innings (including 6-innings double Super Over `1216517`), `23` D/L matches, `16` tied matches decided by Super Over, `9` no-result matches, `19` `retired hurt` and `6` `retired out` records, and distinct players sharing `full_name` (`Harmeet Singh` across `2a72fd4f` and `0bf15e52`). All `295,732` IPL deliveries contain at most one wicket (`0` multi-wicket deliveries verified across all `1,243` source JSON files).
4. Several source attributes (`runs.non_boundary`, D/L revised `innings.target`, official `innings.powerplays`, substitute fielder flags, and external batting-hand/bowling-style metadata) are not yet persisted.

Without explicit invariants for grain safety, player identity, partnership event boundaries and run allocation, separated ruleset/calculation versioning with immutable reproducibility, and metric-level quality descriptors, analytics risk silent inaccuracy and IPL-locked coupling.

### Decision

CricStatX adopts the following Analytics Engine architecture and domain invariants:

#### 1. Four-Layer Read-Only Analytics Architecture
- `backend/app/analytics/domain/`: Pure Python cricket definitions, rate formulas, partnership/FOW/overs helpers, versioned ruleset resolver, and `MetricQuality` descriptors (no SQLAlchemy session or FastAPI dependencies).
- `backend/app/analytics/queries/`: Read-only SQLAlchemy 2.x PostgreSQL aggregation queries enforcing strict grain isolation.
- `backend/app/analytics/services/`: Orchestration combining dimension filters, deterministic historical ruleset resolution, query projections, and domain calculations.
- `backend/app/schemas/analytics/` & `backend/app/api/`: Versioned Pydantic response schemas and thin FastAPI routes delegating all logic to services.

#### 2. Canonical Player Identity & Future Multi-Provider Mapping
- **`players.id` (surrogate primary key) is the canonical internal player identity** across all analytics queries, joins, caches, and internal contracts.
- `players.source_id` is treated strictly as a source-specific external identifier (currently the Cricsheet registry ID), never as a universal cross-provider identity.
- All analytics groupings and filters must bind to `players.id` (or resolve cleanly to `players.id` from a source/API identifier), never `players.full_name`.
- When multiple external providers are introduced in future milestones (out of P0 scope), identity resolution will extend via `Internal Player ID (players.id) -> Source Provider -> External Player ID`, preserving `players.id` stability across all historical deliveries and analytics.

#### 3. Deterministic Historical Rule-Set Selection & Multi-Competition Extensibility
The engine explicitly separates five competition concepts without adding unnecessary P0 database tables:
- **Competition identity** (`leagues.id`)
- **Season identity** (`seasons.id` per `(league_id, year)`)
- **Match format** (e.g., T20, ODI, Test, 100-ball)
- **Competition playing conditions** (`balls_per_over`, `max_overs`, official phase rules, Super Over / tie-breaker conventions, standings points)
- **Immutable recorded ruleset versions** (`ruleset_version`) scoped by `(league_id, match_format)` and effective `season_year` / `match_date` bounds.

For every historical match, the engine deterministically resolves the playing conditions active for `(match.season.league_id, match_format, match.season.year, match.match_date)` and records the immutable `ruleset_version` alongside the match/metric result. Future rule updates add a new versioned entry for the new effective period rather than mutating historical rulesets. Where an unmapped competition or format lacks verified playing conditions, official phase/points metrics are withheld rather than falling back to IPL assumptions. Historical franchise identities remain distinct `teams.id` rows unless consolidated by a separately approved ADR (`GEMINI.md` Rule 8 / pending `ADR-018: Multi-League Strategy`).

#### 4. Separated Versioning Systems & Immutable Reproducibility
CricStatX maintains two strictly independent version identifiers:
- **Cricket ruleset version (`ruleset_version`):** Identifies the encoded competition playing conditions and rule definitions applied to the match or competition scope.
- **Analytics calculation implementation version (`calculation_version`):** Semantic version (`MAJOR.MINOR.PATCH`) identifying the mathematical formulas, edge-case implementations, and query semantics in `backend/app/analytics/domain/`.

They evolve independently: adding or amending season playing conditions changes `ruleset_version` without altering calculation code, while refining an analytical formula updates `calculation_version` across existing rulesets. Initial version numbers are assigned upon implementation rather than hardcoding premature version strings in this ADR.

**Immutable reproducibility invariant:**
- Every calculated historical analytics result must retain the exact `ruleset_version` and `calculation_version` used to produce it.
- Updating the ruleset registry or calculation implementation must never silently alter previously recorded analytics outputs.
- Recalculating any historical output under a newer `ruleset_version` or `calculation_version` must be an explicit, traceable operation that preserves version attribution, without introducing unnecessary database schema tables before P0.

#### 5. Aggregation Grain & Join-Safety Invariant (Non-Negotiable)
**Delivery-level (`deliveries`), wicket-level (`delivery_wickets`), and fielder-participation-level (`delivery_fielders`) aggregates MUST be computed at their respective grains in isolated CTEs or subqueries before joining or combining results.**
- Direct ungrouped joins across `deliveries -> delivery_wickets -> delivery_fielders` in a single aggregation are forbidden because multi-fielder dismissals or multi-wicket deliveries multiply delivery and wicket rows.
- Multi-wicket parser note: Scan evidence across all `1,243` IPL Cricsheet files confirms `0` multi-wicket deliveries (`295,732` deliveries, `14,705` wicket deliveries). Generalizing `DeliveryParser` (`wickets[0]`) and `DeliveryDTO` (`wicket` -> `wickets`) is deferred for IPL P0, is a **mandatory prerequisite before importing any source containing multiple wickets per delivery**, and all analytics queries must already join against `DeliveryWicket` assuming `0..N` rows per delivery.

#### 6. Canonical Cricket-Domain Policies
- **Balls faced:** `wide_runs = 0` (includes no-balls; excludes wides). Never use `is_legal_delivery` for batting balls faced.
- **Legal balls & overs:** `is_legal_delivery = TRUE` (`wide_runs = 0 AND noball_runs = 0`). Store integer `legal_balls`; derive `overs_display` (`{balls // bpo}.{balls % bpo}`) and `overs_decimal` (`balls / bpo`).
- **Bowler runs conceded:** `SUM(batter_runs + wide_runs + noball_runs)` (excludes `bye_runs`, `legbye_runs`, and `penalty_runs`, including byes/leg-byes off no-balls).
- **Wickets & dismissals:**
  - Bowler wickets: `DeliveryWicket.is_bowler_wicket = TRUE` (per `DismissalKind.is_bowler_wicket`).
  - Batting dismissals: `DeliveryWicket.player_out_id = player_id` excluding `dismissal_kind = 'retired hurt'` (`retired out` and non-striker run-outs count as batter dismissals and team wickets).
  - Innings batted: distinct `innings_id` where `(batter_id = player_id OR non_striker_id = player_id)`.
  - Scorecard team wickets: derived from `DeliveryWicket` excluding `'retired hurt'` (because ETL `Innings.wickets` currently includes `retired hurt` rows).
- **Super Overs:** Excluded (`innings.is_super_over = FALSE`) from standard career, season, team, phase, and matchup stats by default; surfaced via dedicated Super Over scorecard sections and views (`innings_number >= 3`, including multiple Super Overs).
- **Caught-and-bowled attribution:** Attribute fielding catches via `DISTINCT delivery_wicket.id` across `DeliveryFielder.fielder_id` (`dismissal_kind = 'caught'`) unioned with `Delivery.bowler_id` (`dismissal_kind = 'caught and bowled'`).
- **Maiden overs:** Per `(innings_id, over_number, bowler_id)` in regulation innings where legal deliveries equal `ruleset.balls_per_over` and `SUM(batter_runs + wide_runs + noball_runs) = 0`. Incomplete/bowler-split overs do not qualify; byes/leg-byes/penalties do not break a maiden.

#### 7. Partnership Semantics & Run Allocation
Partnership reconstruction separates two distinct structures over deliveries ordered by `(innings_id, ball_number)`:
- **Wicket partnership (`WicketPartnership`):** An analytical stand capturing runs accumulated between successive **actual team wickets** (`DeliveryWicket` excluding `'retired hurt'`), or until the end of the innings (unbroken final stand).
- **Batter-pair stint (`BatterPairStint`):** A continuous delivery segment within a `WicketPartnership` where one specific pair of batters occupies the crease together.
- **Analytical run allocation & reconciliation convention** *(explicitly an internal analytical model convention rather than a universal official scorecard rule)*:
  - **Team innings total:** Sum of `total_runs` across all deliveries in the innings (`batter_runs + wide_runs + noball_runs + bye_runs + legbye_runs + penalty_runs`).
  - **Batter-specific runs:** Derived strictly from `batter_runs` credited to `batter_id` within each `BatterPairStint`.
  - **Delivery-associated extras:** Non-penalty extras (`wide_runs`, `noball_runs`, `bye_runs`, `legbye_runs`) may contribute to `WicketPartnership` runs and `BatterPairStint` runs, but must **not** be credited to an individual batter.
  - **Penalty runs (`penalty_runs`):** Must **not** be silently assigned to an individual batter, `BatterPairStint`, or `WicketPartnership`. Penalty runs are tracked separately in team-total reconciliation and excluded from partnership and stint totals unless a separately documented cricket-domain rule explicitly establishes their attribution, ensuring team innings totals reconcile exactly (`innings_runs = sum(wicket_partnership_runs) + sum(penalty_runs)`) with zero lost or double-counted runs.
- **Retirement & simultaneous-dismissal semantics:**
  - `'retired hurt'` is a participation/exit event, **not** a team wicket. It closes the active `BatterPairStint` without terminating the `WicketPartnership` or incrementing `wickets_fallen`; the incoming partner opens a new `BatterPairStint` within the **same** `WicketPartnership`. If the retired-hurt batter returns later, that return opens a new `BatterPairStint` inside whichever `WicketPartnership` is active at return, preserving all stints cleanly without merging disconnected segments or double-counting wickets.
  - `'retired out'` is an actual dismissal/team wicket event (`is_bowler_wicket = FALSE`) that closes both the `BatterPairStint` and the `WicketPartnership` and increments `wickets_fallen`.
  - **Simultaneous / multiple dismissals on one delivery:** Attribute the delivery's runs **exactly once** to the partnership active immediately before that delivery, process each actual dismissal event separately and sequentially, and never duplicate delivery runs, partnership runs, or team wickets. Do **not** manufacture an artificial batter partnership between simultaneous dismissals merely to represent an intermediate zero-run stand; preserve the dismissal event sequence and resulting batter participation cleanly.
- **Participants, boundaries & continuity validation:** A `WicketPartnership` exposes its constituent `BatterPairStint`s and ordered participants (`2` in ordinary stands; `3+` when a `'retired hurt'` transition occurs). Boundary counts within partnerships remain withheld until `non_boundary` is ingested. The sorted batter pair `(LEAST(batter_id, non_striker_id), GREATEST(batter_id, non_striker_id))` acts strictly as a **continuity validation guard**: if the pair transitions between consecutive deliveries without a preceding dismissal or `'retired hurt'` event, a new `BatterPairStint` is opened and a metric-level quality warning (`"unattributed_pair_transition"`) is recorded rather than silently merging invalid states or miscounting team wickets.

#### 8. Win Percentage & Result Classification
Raw match outcomes are preserved separately: `wins_ordinary`, `losses_ordinary`, `super_over_ties_won`, `super_over_ties_lost`, `unresolved_ties` (`result_type = 'TIE' AND winner_id IS NULL`), and `no_results` (`result_type = 'NO_RESULT'`).
- **Unresolved ties are never counted as losses.**
- Primary `decided_win_pct`: `100.0 * (wins_ordinary + super_over_ties_won) / NULLIF(wins_ordinary + losses_ordinary + super_over_ties_won + super_over_ties_lost, 0)` (excludes `no_results` and `unresolved_ties`). Configurable ruleset modes may compute `tie_weighted_win_pct` (e.g., `0.5` credit for `unresolved_ties`) or strict ordinary-only W/L without altering raw counts. Competition standings and points follow `CompetitionRuleSet` rules independently of global win percentage.

#### 9. Phases & Official Powerplays
- **Official Powerplay:** Derived strictly from ingested official powerplay intervals or verified competition playing conditions matching the actual innings length; withheld on shortened matches lacking powerplay records.
- **Fixed-Over Analytical Splits:** Fixed intervals (e.g., `over_number` `0..5`, `6..14`, `15..19`) explicitly tagged as `"fixed_over_phase"`, never labeled as official powerplays.
- **Configurable Analytical Phases:** Custom caller-supplied `(start_over, end_over)` windows tagged `"custom_phase"`.

#### 10. Metric-Level Data Quality & Future Metadata Architecture
Every individual metric or result block carries a structured `MetricQuality` descriptor separating calculation accuracy from source completeness:
- `accuracy`: `"exact"` | `"estimated"` | `"withheld"`
- `source_completeness`: `"complete"` | `"partial"` | `"missing"`
- `sample_coverage`: `float` (`0.0–1.0` ratio of eligible source scope represented)
- `included_count`: `int`
- `excluded_count`: `int`
- `exclusion_reasons`: `list[str]`
- `calculation_version`: `str`
- `ruleset_version`: `str | list[str]`

Exact calculations executed over partial data (e.g., chase metrics excluding `23` D/L matches lacking revised targets) must declare `accuracy="exact"` alongside `source_completeness="partial"` and exact `sample_coverage`/`excluded_count`. Estimated metrics are never silently presented as `"exact"`.
- **Withheld / Deferred policies preserved:** Exact boundary counts (`4s`/`6s`) are withheld until `runs.non_boundary` is ingested; D/L chase-pressure/target analytics are deferred until `innings.target` is persisted; pace/spin and handedness splits are withheld until a future source-attributed `player_attributes` table (mapping `players.id`, `source_name`, `source_record_id`, `verification_status`, `is_primary`, effective dates, explicit `"unknown"` values) is evaluated and ingested.

#### 11. Multidimensional Querying & Performance Discipline
- Queries use composable SQLAlchemy predicates supporting progressive filtering across player, future style/handedness, venue, innings order, opposition, competition, season, format, phase, and match-situation dimensions without building a generic OLAP/EAV layer.
- Baseline SQL latency benchmarks against the Stage 6D 295k-delivery PostgreSQL corpus are mandatory **before** introducing materialized views, summary tables, or external caches.

### Alternatives Considered
- Treating `retired hurt` as terminating a wicket partnership or attributing penalty runs directly to batters: Rejected because cricket laws do not credit a team wicket on `'retired hurt'` or batter credit for penalty runs, which would misalign partnership runs/numbers with Fall of Wickets and batting totals.
- Using `players.source_id` as a universal cross-provider ID: Rejected because external providers use distinct ID namespaces.
- Mixing ruleset versions and software calculation versions into one tag or silently mutating historical outputs: Rejected because playing-condition additions must stay reproducible and distinct from formula changes.
- Single response-level or accuracy-only quality flags: Rejected because exact calculations on incomplete source datasets must transparently report both accuracy and completeness/coverage.

### Consequences
- Positive: Aligns partnerships and run allocation strictly with cricket laws, protects against join multiplication, guarantees immutable historical reproducibility across ruleset and implementation updates, prevents misleading "exact" reporting over partial data, and avoids premature infrastructure in P0.
- Negative: Requires event-ordered two-level partnership structures (`WicketPartnership` + `BatterPairStint`) in domain code and disciplined `MetricQuality` and version attribution propagation across analytics endpoints.

### Related Documents
- `GEMINI.md`
- `docs/ARCHITECTURAL_DECISION_RECOREDS.md` (`ADR-001`–`ADR-008`, pending `ADR-018`)
- `docs/DATABASE.md`
- `docs/SYSTEM_ARCHITECTURE.md`
- `docs/ETL_ARCHITECTURE.md`
- `docs/CRICSHEET_MAPPING.md`

**Date:** 2026-12-14  
**Owner:** CricStatX Engineering Team

---

# Chapter 6 — Pending Decisions

Future ADRs include:

| ADR | Decision |
|------|----------|
| ADR-009 | ETL Architecture |
| ADR-010 | API Versioning |
| ADR-011 | Caching Strategy |
| ADR-012 | Search Architecture |
| ADR-014 | Deployment Strategy |
| ADR-015 | Authentication & Authorization |
| ADR-016 | Observability & Monitoring |
| ADR-017 | Background Processing |
| ADR-018 | Multi-League Strategy |

---

# Chapter 7 — ADR Governance

Architectural Decision Records are living documents.

Every major engineering decision that affects the long-term structure of CricStatX must be documented through an ADR.

Before approving a decision, engineers should ask:

- Does this support the product vision?
- Does this align with our engineering principles?
- Will this remain maintainable?
- Can it scale?
- Is the reasoning documented?
- Will another engineer understand this decision two years from now?

If the answer to any of these questions is **No**, the decision should be revisited.

---

# Closing Statement

Architectural excellence is not achieved by making perfect decisions.

It is achieved by making thoughtful decisions, documenting them clearly, and continuously improving them as the product evolves.

Every ADR represents a commitment to building CricStatX as a platform that remains understandable, maintainable, and scalable for years to come.

---

*"Good architecture is remembered by its reasoning, not by its diagrams."*