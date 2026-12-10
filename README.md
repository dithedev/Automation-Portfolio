# Automation & AI Portfolio

> Seven demo business cases showcasing practical automation development with n8n, Python, APIs, databases, and LLMs.

![Portfolio](https://img.shields.io/badge/portfolio-Automation%20%26%20AI-2563EB?style=flat-square)
![Projects](https://img.shields.io/badge/projects-4%20%2F%207-F59E0B?style=flat-square)
![Status](https://img.shields.io/badge/status-in%20development-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-22C55E?style=flat-square)

## About This Portfolio

This repository is the central index for an Automation / AI Automation Specialist portfolio. It brings together seven independent projects and provides quick access to each business case, its architecture, source code, documentation, and demo.

The projects demonstrate the complete journey from analyzing a manual process to delivering a reproducible technical solution: receiving and validating data, integrating multiple systems, implementing deterministic business rules, applying AI where it adds value, handling failures, testing the result, and preparing the project for handoff.

These are demo implementations created for portfolio review and technical exploration. They are not ready-to-deploy production systems and require security review, configuration, and adaptation to the infrastructure and requirements of a specific organization.

## What This Collection Demonstrates

- business process analysis and automation design;
- n8n workflow development;
- Python backend development and API integration;
- webhooks, REST APIs, JSON, and binary file processing;
- integrations with PostgreSQL, Google Sheets, Gmail, Telegram, and CRM-like systems;
- Structured Outputs, RAG, AI agents, tool calling, and MCP;
- data validation, deduplication, and idempotency;
- retries, error paths, human review, and audit trails;
- testing, CI, and reproducible setup;
- secure open-source publishing without credentials or user data.

## Projects

Each project is organized in its own directory with a dedicated `README.md`, documentation, setup instructions, test data, and demo materials.

| # | Project | Type | Summary | Status |
|---:|---|---|---|---|
| 01 | [Invoice Processing & Review Workflow](01-invoice-processing-workflow/) | n8n + AI | Receives PDF invoices, extracts structured data with AI, validates results, prevents duplicates, and routes uncertain documents for human review. | Available |
| 02 | [AI Lead Intake & CRM Routing](02-ai-lead-routing-workflow/) | n8n + AI | Receives leads through a webhook, classifies and scores them, creates CRM records, and routes follow-up actions. | Available |
| 03 | [Automated News Intelligence Pipeline](03-automated-news-intelligence-pipeline/) | Python | Collects RSS sources, removes duplicates, stores articles in PostgreSQL, and delivers topic-based Telegram digests. | Available |
| 04 | [Knowledge Base RAG API](04-knowledge-base-rag-api/) | Python + AI | Ingests a knowledge base, creates embeddings, retrieves relevant context, returns cited answers, and evaluates retrieval quality. | Available |
| 05 | `ai-customer-support-orchestration` | n8n + Python API + AI | Classifies and prioritizes support requests, verifies customer identity and order data, applies deterministic resolution rules, drafts grounded responses, and routes risky cases for human approval. | Coming soon |
| 06 | `ai-front-desk-booking-agent` | n8n + Python + MCP + AI | Uses an AI agent to manage appointments, call booking tools, prevent scheduling conflicts, fill cancelled slots from a waitlist, and escalate exceptional cases to a human. | Coming soon |
| 07 | `customer-data-sync` | n8n, no AI | Synchronizes customer data, reconciles records, handles conflicts, and prevents duplicate operations through idempotent processing. | Coming soon |

Project names marked `Coming soon` will become active links when their repositories are published.

## Portfolio Tracks

| Track | Projects | Skills Demonstrated |
|---|---|---|
| n8n automation | 01, 02, 07 | Workflow design, integrations, branching, reliability, and idempotency |
| Python systems | 03, 04 | Backend development, APIs, databases, RAG, testing, and containerization |
| Hybrid architecture | 05, 06 | Connecting n8n workflows and AI agents with custom Python APIs, MCP tools, databases, and human escalation |

## How to Explore the Portfolio

1. Choose a project from the table above.
2. Open its dedicated repository.
3. Start with the project `README.md` and architecture diagram.
4. Review the demo, example input and output, and test cases.
5. Follow the setup guide if you want to run it with your own credentials.

> [!IMPORTANT]
> Do not use these demo projects in a production environment without an independent security review, appropriate access controls, and adaptation to your specific business requirements.

## Target Roles

This collection is designed to support applications for roles such as:

- Automation Specialist;
- n8n Automation Developer;
- AI Automation Specialist;
- Workflow Automation Engineer;
- Junior AI Integration / Backend Developer.

## Status

The portfolio is being developed incrementally. A project is added to this page after its implementation, documentation, tests, and demo materials have been completed and reviewed.

## License

The contents of this central repository are available under the [MIT License](./LICENSE). Each project also includes its own licensing information.
