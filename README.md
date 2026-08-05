<div align="center">

# 🏏 CricStatX

### Open-Source Cricket Analytics & Intelligence Platform

Transforming ball-by-ball cricket data into actionable insights through modern data engineering, analytics, and software engineering.

<p>

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-336791?style=flat-square&logo=postgresql&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0-D71F00?style=flat-square)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-success?style=flat-square)

</p>

**Data Engineering • Analytics • FastAPI • PostgreSQL • Docker • Open Source**

</div>

---

# 📖 Overview

**CricStatX** is an open-source cricket analytics platform designed to transform raw **Cricsheet** match data into a structured, analytics-ready database.

The platform follows a modern data engineering architecture consisting of an ETL pipeline, relational database, analytics engine, REST API, and interactive dashboard.

Rather than being another scorecard application, CricStatX aims to become a complete cricket intelligence platform capable of generating advanced player statistics, team analytics, match insights, and future AI-powered analysis.

---

# 🎯 Vision

Our goal is to build an extensible platform that enables:

- 📊 Advanced player analytics
- 🏏 Team performance insights
- 📈 Match trend analysis
- 🔍 Powerful statistical queries
- 🤖 AI-assisted cricket insights
- 🌐 REST APIs for developers
- 📱 Interactive dashboards

---

# ✨ Features

## ✅ Completed

- Modular ETL architecture
- YAML match reader
- Immutable DTO domain model
- Modular parser pipeline
- SQLAlchemy ORM models
- Alembic database migrations
- Docker development environment
- Structured logging
- Command-line import utility
- Comprehensive documentation

---

## 🚧 In Progress

- Complete Cricsheet metadata support
- Validation engine
- Database transformation layer

---

## 🔜 Planned

- Bulk import pipeline
- Analytics engine
- REST API
- React dashboard
- Machine learning insights
- Advanced search and filtering

---

# 🏗 System Architecture

```text
                  Cricsheet YAML Files
                          │
                          ▼
                  YAML Match Reader
                          │
                          ▼
                   ETL Parser Layer
                          │
                          ▼
                 Validation Engine
                          │
                          ▼
               Transformation Layer
                          │
                          ▼
                     PostgreSQL
                          │
                          ▼
                  Analytics Engine
                          │
                          ▼
                  FastAPI REST API
                          │
                          ▼
                    React Dashboard
```

---

# 📊 Project Status

| Component | Status |
|------------|--------|
| Project Setup | ✅ |
| Documentation | ✅ |
| Docker Environment | ✅ |
| Database Schema | ✅ |
| ETL Infrastructure | ✅ |
| Parser Layer | ✅ |
| Validation Engine | 🚧 |
| Transformation Layer | ⏳ |
| Database Loader | ⏳ |
| Analytics Engine | ⏳ |
| REST API | ⏳ |
| React Dashboard | ⏳ |

---

# 🛠 Technology Stack

| Category | Technologies |
|-----------|--------------|
| Programming Language | Python 3.11 |
| Backend Framework | FastAPI |
| Database | PostgreSQL |
| ORM | SQLAlchemy 2.0 |
| Database Migrations | Alembic |
| Containerization | Docker & Docker Compose |
| Testing | Pytest |
| Dataset | Cricsheet |
| Version Control | Git & GitHub |

---

# 📂 Project Structure

```text
CricStatX
│
├── backend/
│   ├── app/
│   │   ├── database/
│   │   ├── etl/
│   │   ├── enums.py
│   │   └── ...
│   │
│   ├── tests/
│   └── alembic/
│
├── data/
│   ├── raw/
│   ├── processed/
│   └── test/
│
├── docs/
├── docker/
├── wireframes/
│
├── docker-compose.yml
├── README.md
└── LICENSE
```

---

# 🚀 Getting Started

## Clone the Repository

```bash
git clone https://github.com/parvkhandelwal30/CricStatX.git
cd CricStatX
```

---

## Create a Virtual Environment

### Windows

```bash
python -m venv .venv
.venv\Scripts\activate
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
```

---

## Install Dependencies

```bash
pip install -r requirements.txt
```

---

## Start Docker Services

```bash
docker compose up -d
```

---

## Apply Database Migrations

```bash
alembic upgrade head
```

---

## Import a Sample Match

```bash
python -m app.etl.cli.import_match ../data/test/sample_match.yaml
```

---

# 📚 Documentation

Project documentation is available in the `docs/` directory.

| Document | Description |
|----------|-------------|
| Architecture | System design and architecture |
| Database | Database schema and relationships |
| ETL | ETL pipeline documentation |
| Roadmap | Development roadmap |

---

# 🗺 Roadmap

- [x] Project Setup
- [x] Docker Environment
- [x] Database Schema
- [x] ETL Infrastructure
- [x] Parser Layer
- [ ] Complete Cricsheet Metadata
- [ ] Validation Engine
- [ ] Transformation Layer
- [ ] Database Loader
- [ ] Analytics Engine
- [ ] REST API
- [ ] React Dashboard
- [ ] AI-powered Cricket Insights

---

# 🤝 Contributing

Contributions are welcome!

If you'd like to contribute:

1. Fork the repository.
2. Create a feature branch.
3. Commit your changes.
4. Add or update tests.
5. Open a Pull Request.

Please follow the project's coding standards and keep documentation up to date.

---

# 📜 License

This project is licensed under the **MIT License**.

See the [LICENSE](LICENSE) file for more details.

---

<div align="center">

### ⭐ Support CricStatX

If you find this project useful, consider giving it a **star** on GitHub.

It helps others discover the project and supports its continued development.

---

**Built with ❤️ for the Cricket & Open-Source Community**

</div>