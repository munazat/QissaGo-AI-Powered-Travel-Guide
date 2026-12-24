<div align="center">

# QissaGo

### AI-Powered Conversational Travel Guide

A multi-agent system that turns a short conversation into three ranked, validated, day-by-day travel itineraries. It can also replan a saved itinerary from a plain request.

![Backend](https://img.shields.io/badge/backend-FastAPI-009688?style=flat-square)
![Frontend](https://img.shields.io/badge/frontend-Flutter-02569B?style=flat-square)
![Database](https://img.shields.io/badge/database-PostgreSQL%2016-336791?style=flat-square)
![LLM](https://img.shields.io/badge/LLM-Ollama%20%7C%20Qwen%202.5-333333?style=flat-square)
![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF?style=flat-square)

</div>

---

## Team

| Name | Student ID |
| --- | --- |
| Munaza Tariq | 23i-2545 |
| Dania Waseem | 23i-2622 |
| Wajeeha Khalid | 23i-2610 |

**Supervisor:** Mr. Sohail Abbas

FAST NUCES Islamabad | Final Year Project F26-200

---

## Features

- Chatbot that collects trip details and answers travel questions
- Three ranked itineraries with costs, weather and hotel tiers
- Replanning of a saved itinerary: preview first, then apply
- Version history with restore
- Narration of heritage places, and questions about a stop answered only from its sources
- Travel video of a plan in three styles (highlight reel, day-by-day recap, story), with photo credits
- PDF export, saved trips and password reset by email

## Architecture

### Components

<img width="2422" height="1615" alt="component_diagram" src="https://github.com/user-attachments/assets/60a4bbbb-c109-4f0f-a074-b64901587dbe" />

### Agent pipeline

<img width="2422" height="1518" alt="agent_architecture" src="https://github.com/user-attachments/assets/8b06f45c-cb6f-40fc-b411-e62bde7930a7" />

### Replanning flow

<img width="2227" height="1989" alt="replan_flow" src="https://github.com/user-attachments/assets/076cd4d3-23b5-4074-82b4-5ef801215604" />

### Deployment

<img width="2604" height="1312" alt="deployment_diagram" src="https://github.com/user-attachments/assets/49bc4b49-39ee-4cba-9d75-7b080d10848d" />

### Data flow, level 1

<img width="2087" height="2403" alt="dfd_level1" src="https://github.com/user-attachments/assets/85667b20-1ec7-4979-bf45-a3653ffa383a" />

### Class diagram

<img width="2048" height="2142" alt="class_diagram" src="https://github.com/user-attachments/assets/bdbc9307-5f0a-4a7c-9eff-7ad019cdc0b5" />

## Tech stack

| Layer | Tools |
| --- | --- |
| App | Flutter, Dart |
| Backend | FastAPI, SQLAlchemy, Pydantic |
| Database | PostgreSQL 16 |
| Language model | Qwen 2.5 (3B) through Ollama |
| Data sources | Open-Meteo, OpenStreetMap, Wikipedia |
| DevOps | Docker, GitHub Actions |

## Folder structure

```
QissaGo/
├── backend/
│   ├── app/
│   │   ├── agents/        itinerary agents
│   │   ├── api/           routes
│   │   ├── core/          settings and security
│   │   ├── db/            models and sessions
│   │   ├── replanning/    replanning engine
│   │   ├── schemas/       request and response models
│   │   └── services/      weather, maps, email
│   └── tests/
├── frontend/
│   ├── lib/               screens, widgets, state
│   └── test/
├── diagrams/
├── docs/                  report, poster, images
├── test_results/
├── .github/workflows/     CI and deployment
└── docker-compose.yml
```

## Run locally

```bash
# Backend
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload

# App
cd frontend
flutter pub get
flutter run
```

## Tests and CI

```bash
cd backend && pytest
cd frontend && flutter test
```

Backend CI, Flutter CI and the deploy workflows run on every push and pull request. Test results are in `test_results/`.

---

<div align="center">
<sub>QissaGo | Final Year Project</sub>
</div>
