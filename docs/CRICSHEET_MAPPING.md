# CricStatX

# Cricsheet Mapping Specification

> *The Cricsheet Mapping Specification defines how external cricket data is transformed into the CricStatX domain model. It is the authoritative contract between the Cricsheet dataset and the CricStatX database.*

---

| Property | Value |
|----------|-------|
| Document | Cricsheet Mapping Specification |
| Version | 1.0 |
| Status | Active |
| Product | CricStatX |
| Owner | Engineering Team |
| Last Updated | 01 August 2026 |

---

# Table of Contents

1. Purpose
2. Mapping Philosophy
3. Source Dataset Overview
4. Import Order
5. General Mapping Rules
6. Match Information Mapping
7. Team Mapping
8. Player Mapping
9. Innings Mapping
10. Delivery Mapping
11. Wicket Mapping
12. Fielder Mapping
13. Enumeration Mapping
14. Validation Rules
15. Transformation Rules
16. Error Handling
17. Unsupported Fields
18. Future Extensions
19. Closing Statement

---

# Chapter 1 — Purpose

This document defines how information from the Cricsheet dataset is transformed into the CricStatX relational database.

It serves as the authoritative mapping specification for the ETL pipeline.

Every imported field must have:

- A documented destination
- A transformation rule
- A validation strategy

The objective of this document is to eliminate ambiguity during ETL implementation and ensure that every import remains consistent, repeatable, and maintainable.

---

# Chapter 2 — Mapping Philosophy

The ETL pipeline follows several guiding principles.

## Single Destination

Every imported field must have one clearly defined destination.

---

## Normalize Whenever Possible

Repeated information should be stored only once and referenced through relationships.

---

## Preserve Meaning

Data transformations should never alter the semantic meaning of the original dataset.

---

## Validate Before Loading

Invalid records should be rejected before persistence.

---

## Prefer References

Existing entities should be reused whenever possible rather than duplicated.

---

## Deterministic Imports

Importing the same dataset multiple times should produce identical database state.

---

# Chapter 3 — Source Dataset Overview

Cricsheet organizes match information hierarchically.

```text
Match

│

├── Metadata

├── Teams

├── Registry

└── Innings

      │

      └── Overs

             │

             └── Deliveries

                     │

                     ├── Runs

                     ├── Extras

                     └── Wickets

                             │

                             └── Fielders
```

The ETL pipeline traverses this hierarchy from top to bottom.

---

# Chapter 4 — Import Order

Entities must always be imported in the following sequence.

```text
League

↓

Season

↓

Venue

↓

Teams

↓

Players

↓

Match

↓

Innings

↓

Deliveries

↓

Delivery Wickets

↓

Delivery Fielders
```

This order guarantees that every foreign key references an existing record.

---

# Chapter 5 — General Mapping Rules

## Strings

- Trim leading and trailing whitespace.
- Preserve original capitalization.
- Store as UTF-8.

---

## Dates

- Convert to ISO-8601 format.
- Store as PostgreSQL DATE or TIMESTAMP.

---

## Enumerations

- Validate against supported enum values.
- Reject unknown values.

---

## Missing Values

Optional values become NULL.

Required values trigger validation failure.

---

## References

Lookup existing entities before creating new ones.

---

# Chapter 6 — Match Information Mapping

| Cricsheet JSON | Database Table | Column | Action | Notes |
|----------------|---------------|--------|--------|------|
| info.city | matches | city | Direct | Nullable |
| info.venue | venues | name | Lookup or Create | Unique |
| info.gender | matches | gender | Enum | Validate |
| info.match_type | matches | match_type | Enum | Validate |
| info.dates[0] | matches | match_date | Parse | ISO Date |
| info.toss.winner | teams | id | Lookup | Foreign Key |
| info.toss.decision | matches | toss_decision | Enum | Required |
| info.outcome | matches | result | Transform | Structured Mapping |

---

# Chapter 7 — Team Mapping

| Cricsheet JSON | Database | Action |
|----------------|----------|--------|
| info.teams[] | teams | Lookup or Create |
| innings[].team | innings | Lookup Team |

Teams are uniquely identified and reused across all matches.

---

# Chapter 8 — Player Mapping

| Cricsheet JSON | Database | Action |
|----------------|----------|--------|
| registry.people | players | Lookup or Create |
| batter | players | Lookup |
| bowler | players | Lookup |
| non_striker | players | Lookup |
| player_out | players | Lookup |
| fielders[] | players | Lookup |

Players should never be duplicated.

The Cricsheet registry identifier is the preferred external identifier.

---

# Chapter 9 — Innings Mapping

| Cricsheet JSON | Database | Action |
|----------------|----------|--------|
| innings[].team | innings.team_id | Lookup |
| innings[] | innings | Create |
| overs[] | ETL | Iterate |

Each innings belongs to exactly one match.

---

# Chapter 10 — Delivery Mapping

| Cricsheet JSON | Database | Transformation |
|----------------|----------|---------------|
| batter | batter_id | Player Lookup |
| bowler | bowler_id | Player Lookup |
| non_striker | non_striker_id | Player Lookup |
| runs.batter | batter_runs | Direct |
| runs.extras | extras | Direct |
| runs.total | total_runs | Direct |
| extras.wides | wides | Nullable |
| extras.noballs | no_balls | Nullable |
| extras.byes | byes | Nullable |
| extras.legbyes | leg_byes | Nullable |

The Delivery entity represents the atomic unit of CricStatX.

Every analytical capability originates from deliveries.

---

# Chapter 11 — Wicket Mapping

| Cricsheet JSON | Database | Action |
|----------------|----------|--------|
| wickets[].player_out | player_out_id | Player Lookup |
| wickets[].kind | dismissal_kind | Enum Mapping |
| wickets[] | delivery_wickets | Create |

A delivery may contain zero or more wicket events.

---

# Chapter 12 — Fielder Mapping

| Cricsheet JSON | Database | Action |
|----------------|----------|--------|
| wickets[].fielders[] | delivery_fielders | Create |

One dismissal may involve multiple fielders.

Each participating fielder is stored independently.

---

# Chapter 13 — Enumeration Mapping

## Toss Decision

| Cricsheet | Database |
|------------|----------|
| bat | BAT |
| field | FIELD |

---

## Result Type

| Cricsheet | Database |
|------------|----------|
| runs | RUNS |
| wickets | WICKETS |
| tie | TIE |
| no result | NO_RESULT |

---

## Dismissal Kind

Each Cricsheet dismissal type maps directly to the corresponding PostgreSQL enumeration.

Unknown dismissal types should be rejected.

---

# Chapter 14 — Validation Rules

The ETL validates all incoming data before persistence.

Examples include:

- Match date must exist.
- Teams must exist.
- Required enum values must be valid.
- Deliveries must belong to an innings.
- Wickets must belong to a delivery.
- Foreign key references must resolve successfully.

Validation failures prevent insertion.

---

# Chapter 15 — Transformation Rules

The ETL performs only deterministic transformations.

These include:

- String normalization
- Date parsing
- Enumeration conversion
- Foreign key lookup
- Entity creation
- Relationship resolution

Business meaning must never change during transformation.

---

# Chapter 16 — Error Handling

The ETL records and reports:

- Invalid JSON
- Missing required fields
- Unknown enumeration values
- Duplicate imports
- Referential integrity failures
- Database errors

Errors should be logged with sufficient context for debugging.

---

# Chapter 17 — Unsupported Fields

The following Cricsheet fields are not currently imported.

Examples include:

- Officials
- Reviews
- Super Subs
- Ball Tracking
- Weather
- Broadcast Metadata

These fields may be incorporated in future platform versions.

---

# Chapter 18 — Future Extensions

The mapping specification is designed to support future datasets including:

- Live scoring feeds
- Ball tracking systems
- Hawkeye integrations
- Weather providers
- Fantasy sports APIs
- AI-generated insights

Future mappings should extend this specification without modifying existing contracts.

---

# Chapter 19 — Closing Statement

The Cricsheet Mapping Specification represents the formal contract between external cricket datasets and the CricStatX domain model.

Every transformation performed by the ETL pipeline should be traceable to this document.

Maintaining a single, authoritative mapping specification ensures that data ingestion remains transparent, deterministic, and maintainable as the platform evolves.

---

> **"Reliable analytics begin with reliable data ingestion."**