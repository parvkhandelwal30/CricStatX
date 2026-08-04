# CricStatX

# Database Reference

> *The CricStatX database is the canonical representation of professional cricket within the platform. Every statistic, visualization, and insight originates from the relationships preserved within this schema.*

---

| Property | Value |
|----------|-------|
| Document | Database Reference |
| Version | 1.0 |
| Status | Active |
| Product | CricStatX |
| Owner | Engineering Team |
| Last Updated | 01 August 2026 |

---

# Table of Contents

1. Purpose
2. Database Overview
3. Entity Relationship Diagram
4. Database Statistics
5. Naming Conventions
6. Entity Reference
7. Enumerations
8. Indexing Strategy
9. Constraints
10. Migration Strategy
11. Future Expansion
12. Closing Statement

---

# Chapter 1 — Purpose

This document serves as the authoritative technical reference for the CricStatX database.

Unlike **DATABASE_ARCHITECTURE.md**, which explains the philosophy and architectural principles behind the database design, this document focuses on the concrete implementation of the schema.

It documents every entity, its purpose, relationships, constraints, indexes, and intended usage.

Whenever the database schema changes, this document should be updated alongside the corresponding migration.

---

# Chapter 2 — Database Overview

CricStatX uses PostgreSQL as its primary relational database.

The schema models professional cricket at ball-by-ball granularity using a normalized relational structure.

The current database consists of the following core entities:

- League
- Season
- Team
- Venue
- Player
- Match
- Innings
- Delivery
- Delivery Wicket
- Delivery Fielder

Supporting objects include:

- Enumerations
- Indexes
- Foreign Keys
- Constraints
- Alembic Migrations

Every analytical capability within CricStatX is ultimately derived from these entities.

---

# Chapter 3 — Entity Relationship Diagram

> *(ER Diagram will be maintained here.)*

---

# Chapter 4 — Database Statistics

| Item | Value |
|------|-------|
| Database Engine | PostgreSQL |
| ORM | SQLAlchemy 2.x |
| Migration Tool | Alembic |
| Core Tables | 10 |
| Architecture | Third Normal Form (3NF) |
| Primary Keys | Integer Identity |
| Foreign Keys | Enforced |
| Timestamp Support | Yes |
| Soft Deletes | Not Currently |
| Source Dataset | Cricsheet |

---

# Chapter 5 — Naming Conventions

## Tables

Plural nouns.

Examples:

- players
- matches
- deliveries

---

## Primary Keys

Every table uses:

```
id
```

---

## Foreign Keys

```
<entity>_id
```

Examples:

- match_id
- player_id
- venue_id

---

## Enumerations

```
<domain>_enum
```

Examples:

- dismissal_kind_enum
- innings_type_enum
- result_type_enum

---

## Indexes

```
ix_<table>_<column>
```

Example:

```
ix_matches_match_date
```

---

## Timestamp Columns

Every mutable entity includes:

```
created_at

updated_at
```

---

# Chapter 6 — Entity Reference

---

# League

## Purpose

Represents a cricket competition.

Examples:

- IPL
- BBL
- PSL

---

## Business Responsibility

Competition Management

---

## Relationships

```
League

↓

Seasons
```

---

## Typical Queries

- Find league by name
- Retrieve all seasons
- List competitions

---

## Future Expansion

- Country
- Governing body
- Logo
- Official website

---

# Season

## Purpose

Represents a specific edition of a competition.

Example:

```
IPL 2025
```

---

## Business Responsibility

Competition Management

---

## Relationships

```
League

↓

Season

↓

Matches
```

---

## Typical Queries

- Matches in season
- Season summary
- Season statistics

---

## Future Expansion

- Sponsor
- Start date
- End date

---

# Team

## Purpose

Represents a cricket franchise or national team.

---

## Business Responsibility

Team Intelligence

---

## Relationships

Participates in multiple matches.

Referenced by Match.

---

## Typical Queries

- Team fixtures
- Win percentage
- Head-to-head analysis

---

## Future Expansion

- Coach
- Captain
- Home ground
- Team colors

---

# Venue

## Purpose

Represents the location where matches are played.

---

## Business Responsibility

Venue Intelligence

---

## Relationships

Venue

↓

Matches

---

## Typical Queries

- Venue statistics
- Average first innings score
- Toss analysis

---

## Future Expansion

- Coordinates
- Capacity
- Time zone

---

# Player

## Purpose

Represents an individual cricketer.

Acts as the primary identity for batting, bowling, fielding, and dismissal events.

---

## Business Responsibility

Player Intelligence

---

## Relationships

Referenced by:

- Deliveries (Batter)
- Deliveries (Bowler)
- Deliveries (Non-striker)
- Delivery Wicket (Player Out)
- Delivery Fielder (Fielder)

---

## Typical Queries

- Career statistics
- Strike rate
- Economy
- Partnerships
- Dismissal analysis

---

## Future Expansion

- Nationality
- Batting style
- Bowling style
- Date of birth
- Player profile

---

# Match

## Purpose

Represents one cricket match.

Acts as the root entity for innings and deliveries.

---

## Business Responsibility

Match Intelligence

---

## Relationships

```
Season

↓

Match

↓

Innings
```

---

## Typical Queries

- Match scorecard
- Toss analysis
- Match timeline

---

## Future Expansion

- Match officials
- Weather
- Broadcast metadata

---

# Innings

## Purpose

Represents one innings within a match.

---

## Business Responsibility

Match Intelligence

---

## Relationships

```
Match

↓

Innings

↓

Deliveries
```

---

## Typical Queries

- Innings score
- Run rate
- Wickets
- Partnerships

---

## Future Expansion

- Powerplays
- Strategic timeout
- Innings phases

---

# Delivery

## Purpose

Represents the atomic unit of cricket.

Every analytical capability originates from deliveries.

---

## Business Responsibility

Data Ingestion

---

## Relationships

```
Innings

↓

Delivery

↓

Delivery Wicket

↓

Delivery Fielder
```

---

## Typical Queries

- Ball-by-ball commentary
- Wagon wheel
- Pitch map
- Dot ball analysis
- Bowling analysis

---

## Future Expansion

- Ball tracking
- Speed
- Swing
- Seam movement

---

# Delivery Wicket

## Purpose

Represents a dismissal event occurring on a delivery.

---

## Business Responsibility

Match Intelligence

---

## Relationships

```
Delivery

↓

Delivery Wicket

↓

Delivery Fielders
```

---

## Typical Queries

- Bowling wickets
- Run outs
- Catches
- Dismissal breakdown

---

## Future Expansion

- Third umpire decision
- Review outcome

---

# Delivery Fielder

## Purpose

Represents every fielder involved in a dismissal.

Supports dismissals involving multiple fielders.

---

## Business Responsibility

Match Intelligence

---

## Relationships

Many fielders may belong to one wicket event.

---

## Typical Queries

- Catches
- Run-out assists
- Stumpings
- Fielding statistics

---

## Future Expansion

- Catch difficulty
- Fielding position
- Throw distance

---

# Chapter 7 — Enumerations

Current enumerations include:

| Enumeration | Purpose |
|-------------|---------|
| InningsType | Batting innings |
| TossDecision | Bat / Field |
| ResultType | Match result |
| DismissalKind | Method of dismissal |

Each enumeration is stored as a PostgreSQL ENUM type.

---

# Chapter 8 — Indexing Strategy

Indexes are created to optimize frequently executed analytical queries.

Common indexed columns include:

- Foreign Keys
- Match Date
- Player References
- Venue References
- Season References

Indexes are added only when supported by measurable query patterns.

---

# Chapter 9 — Constraints

The database maintains integrity through:

- Primary Keys
- Foreign Keys
- NOT NULL constraints
- UNIQUE constraints
- ENUM validation
- Cascading relationships where appropriate

Invalid relationships are rejected at the database level.

---

# Chapter 10 — Migration Strategy

Schema evolution is managed through Alembic.

Every schema modification follows the workflow:

```
Model Change

↓

Alembic Revision

↓

Migration Review

↓

Database Upgrade

↓

Documentation Update
```

Schema changes should never bypass migrations.

---

# Chapter 11 — Future Expansion

The schema is designed to support future entities including:

- Officials
- Awards
- Powerplays
- Decision Review System
- Ball Tracking
- Hawkeye
- Weather
- Fantasy Metadata
- Video Metadata
- AI Insights

Future entities should integrate through extension rather than redesign.

---

# Chapter 12 — Closing Statement

The CricStatX database is more than a collection of relational tables.

It is the canonical representation of the game within the platform.

Every entity, relationship, constraint, and index has been designed to preserve the context necessary to transform raw cricket events into meaningful, trustworthy, and interactive intelligence.

As CricStatX evolves, the database should continue to grow through careful extension while maintaining the principles of consistency, integrity, and analytical excellence established by this design.

---

> **"Great analytics begin with great data models."**