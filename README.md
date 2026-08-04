# 🏏 CricStatX

> **Project Goal**
>
> Build a scalable cricket analytics platform that demonstrates backend engineering, data engineering, relational database design, and full-stack application development using modern Python technologies.
> **A modern cricket analytics platform powered by Data Engineering, FastAPI, PostgreSQL, and React.**

CricStatX is a full-stack cricket analytics platform that transforms raw cricket match data into a structured, queryable database and provides rich statistical insights through a REST API and an interactive web interface.

The project is built around the philosophy that every ball in a cricket match is valuable data. By leveraging Cricsheet's ball-by-ball datasets, CricStatX creates a scalable analytics platform capable of powering player statistics, team analysis, match insights, and advanced cricket visualizations.

---

## ✨ Features

### Current Features

- ✅ Fully normalized PostgreSQL database schema
- ✅ SQLAlchemy 2.0 ORM models
- ✅ Alembic database migrations
- ✅ Professional database design with referential integrity
- ✅ Modular backend architecture
- ✅ Support for complete ball-by-ball match data

### Planned Features

- 🔄 Cricsheet ETL pipeline
- 📊 Player statistics dashboard
- 🏏 Team performance analytics
- 📈 Venue insights
- 📉 Match scorecards
- 📍 Wagon Wheel visualizations
- 🎯 Bowling analytics
- 🤝 Partnership analysis
- 📊 Manhattan & Worm charts
- 🔍 Advanced player search
- 🚀 RESTful Analytics API

---

## 🏗 Tech Stack

### Backend

- FastAPI
- SQLAlchemy 2.0
- PostgreSQL
- Alembic
- Pydantic

### Frontend

- React
- TypeScript
- Vite
- Tailwind CSS

### Data Engineering

- Python
- Cricsheet Dataset
- ETL Pipeline (Planned)

### Development Tools

- Docker
- Git
- GitHub

# 🎯 Why CricStatX?

Modern cricket generates an enormous amount of ball-by-ball data, but transforming that raw information into meaningful insights requires much more than simply storing match records. It demands a scalable data model, efficient data ingestion, and an analytics layer capable of answering complex cricketing questions.

CricStatX was built to bridge that gap.

The project combines modern software engineering practices with data engineering principles to create a platform that can ingest raw Cricsheet datasets, organize them into a normalized PostgreSQL database, and expose powerful analytics through a REST API and an interactive web application.

Rather than being just another CRUD application, CricStatX focuses on designing a reliable data platform that serves as the foundation for cricket analytics.

Whether the goal is to analyze a player's career, compare team performances, explore venue trends, or build advanced visualizations, CricStatX is designed to provide an extensible and efficient backend capable of supporting those use cases.

## ✨ Key Features

- 🏏 Complete ball-by-ball cricket database built from Cricsheet datasets.
- 🗄️ Fully normalized PostgreSQL schema designed for long-term scalability.
- ⚡ FastAPI-powered REST API for serving cricket analytics.
- 🔄 Modular ETL pipeline for importing and transforming raw match data.
- 📊 Advanced player, team, match, and venue statistics.
- 📈 Interactive React dashboard for exploring cricket insights.
- 🔒 Database integrity using foreign keys, constraints, and migrations.
- 🐳 Docker-based development environment for consistent setup.
- 🧩 Modular architecture following clean software engineering principles.
- 🚀 Designed to be easily extended with new competitions, seasons, and analytics.

## 🛠 Tech Stack

| Category             | Technologies                          |
|----------------------|---------------------------------------|
| **Backend**          | FastAPI, SQLAlchemy 2.0, Pydantic     |
| **Database**         | PostgreSQL, Alembic                   |
| **Frontend**         | React, TypeScript, Vite, Tailwind CSS |
| **Data Engineering** | Python, Cricsheet Dataset             |
| **Development**      | Docker, Git, GitHub                   |

## 📂 Project Structure

```text
CricStatX/
│
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── database/
│   │   ├── enums/
│   │   ├── models/
│   │   ├── schemas/
│   │   └── services/
│   │
│   ├── migrations/
│   ├── etl/
│   └── requirements.txt
│
├── frontend/
│
└── README.md
```

## 🎯 Design Principles

CricStatX is built around the following engineering principles:

- **Normalization First** – Eliminate redundancy while preserving data integrity.
- **Modular Architecture** – Separate ETL, API, and frontend responsibilities.
- **Scalability** – Design to support thousands of matches and millions of deliveries.
- **Maintainability** – Clear project structure, version-controlled migrations, and clean code practices.
- **Extensibility** – Make it easy to add new competitions, analytics, and visualizations in the future.
## 📈 Project Status

### ✅ Completed

- Database design
- SQLAlchemy ORM models
- Alembic migrations
- Relational schema implementation

### 🚧 In Progress

- ETL pipeline
- Cricsheet importer

### 📅 Planned

- Analytics REST API
- React dashboard
- Advanced visualizations
- Machine learning insights

## 🏛️ System Architecture

```text
                    Cricsheet Dataset
                           │
                           ▼
                    ETL Pipeline (Python)
                           │
                           ▼
                     PostgreSQL Database
                           │
                           ▼
                  FastAPI REST Backend
                           │
                           ▼
                  React + TypeScript UI
                           │
                           ▼
                       End Users
```

The platform follows a layered architecture where each component has a well-defined responsibility.

- **ETL Pipeline** ingests and transforms raw Cricsheet data into a normalized relational database.
- **PostgreSQL** acts as the central source of truth for all cricket data.
- **FastAPI** exposes high-performance REST APIs for analytics and data retrieval.
- **React** provides an interactive user interface for exploring statistics and visualizations.

This separation of concerns makes the system modular, maintainable, and scalable.

## 🗄️ Database Design

The database is designed using normalization principles to eliminate redundancy while maintaining efficient querying for cricket analytics.

Core entities include:

- League
- Season
- Venue
- Team
- Player
- Match
- Innings
- Delivery
- Delivery Wicket
- Delivery Fielder

Each delivery is stored as an individual record, allowing CricStatX to generate highly granular player, team, and match statistics directly from ball-by-ball data.

Database migrations are managed using Alembic, ensuring version-controlled schema evolution throughout development.

## 🚀 Getting Started

### Prerequisites

- Python 3.12+
- PostgreSQL 16+
- Docker (Optional)
- Git

### Clone Repository

```bash
git clone https://github.com/<your-username>/CricStatX.git

cd CricStatX
```

### Create Virtual Environment

```bash
python -m venv .venv
```

Activate:

Windows

```bash
.venv\Scripts\activate
```

Linux / macOS

```bash
source .venv/bin/activate
```

### Install Dependencies

```bash
pip install -r requirements.txt
```

## ⚙️ Environment Variables

Create a `.env` file inside the backend directory.

Example:

```env
DATABASE_URL=postgresql+psycopg://username:password@localhost:5432/cricstatx
```

## 🛢️ Database Migrations

Generate a migration

```bash
alembic revision --autogenerate -m "migration message"
```

Apply migrations

```bash
alembic upgrade head
```

Rollback one migration

```bash
alembic downgrade -1
```

## 🧪 Development Progress

### Backend

- [x] Database schema
- [x] SQLAlchemy models
- [x] Alembic migrations
- [ ] ETL pipeline
- [ ] REST APIs

### Frontend

- [ ] React setup
- [ ] Dashboard
- [ ] Visualizations

### Data Engineering

- [ ] JSON parser
- [ ] Import pipeline
- [ ] Data validation
- [ ] Bulk loader

### Analytics

- [ ] Player statistics
- [ ] Team statistics
- [ ] Venue analytics
- [ ] Match scorecards

## 🛣️ Roadmap

- Complete ETL pipeline
- Import complete IPL dataset
- Build analytics REST APIs
- Develop React dashboard
- Add advanced cricket visualizations
- Implement player comparison engine
- Add predictive analytics and machine learning features

## 🤝 Contributing

Contributions, suggestions, and feedback are welcome.

If you would like to contribute:

1. Fork the repository.
2. Create a feature branch.
3. Commit your changes.
4. Open a Pull Request.

## 📜 License

This project is licensed under the MIT License.