# ReclaimCX---AI-Powered-Autonomous-Customer-Experience-Recovery-AI-System
# Autonomous Customer Experience Recovery

TCS Socially Relevant Project (Project 06), AI for Business. Initial sector: **e-commerce**.

> **Status:** planning. No code has been written yet.

## Problem

Closing a support ticket does not mean the customer’s problem is solved. This project aims to resolve e-commerce delivery and order complaints through policy-controlled actions, human escalation and verification of the outcome.

## Scope

Complaint types in the first version: delayed delivery, damaged item, missing or wrong item, and refund delay. All refunds and replacements are **simulated**.

## Workflow

Detect → Understand → Investigate → Decide → Act → Verify

The AI model reads complaints and drafts replies. Code-based rules decide which action is allowed.

## Features

### Must-have (MVP)

| ID | Requirement |
|---|---|
| FR-01 | Customer signs in, picks an order and submits a complaint |
| FR-02 | System identifies complaint type, urgency and sentiment |
| FR-03 | System fetches order, delivery, refund and complaint history |
| FR-04 | Policy rules choose the eligible action and show the reason |
| FR-05 | Simulated refund, replacement or priority ticket is executed |
| FR-06 | Refunds above ₹2,000, unclear complaints and conflicting records go to a human |
| FR-07 | Staff can approve, reject or override |
| FR-08 | System checks the action succeeded, asks the customer, and reopens if unresolved |
| FR-09 | Every step is logged |

### Should-have

Analytics dashboard, photo upload for damage claims (reviewed by a human), email notification.

### Later

Multilingual support, voice, social media, learning from outcomes.

## Quality targets (proposed)

- Complaint classification: macro-F1 of at least 0.85 on our test set
- No action breaks policy or runs twice for the same complaint
- 95% of requests get a response within 10 seconds
- Customers can see only their own orders

## Tech stack

| Part | Choice |
|---|---|
| Backend | Python, FastAPI |
| Frontend | React, Tailwind CSS |
| Database | PostgreSQL |
| Workflow | LangGraph |
| AI model | Local model through Ollama (Gemma 4 or Qwen 3.5, to be chosen by testing) |
| Testing and version control | pytest, Git, GitHub |

## Data

- Synthetic customers, orders, policies, refunds and complaints
- [Olist Brazilian E-Commerce dataset](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) as a reference for order data (CC BY-NC-SA 4.0, non-commercial)

All data used is synthetic or public, and the AI model runs locally.

## Evaluation

About 100 test complaints with known correct actions, comparing an LLM-only approach with LLM plus rules.

## Roadmap

- [ ] Research and requirements
- [ ] Architecture and database design
- [ ] Synthetic data and test set
- [ ] Backend, rules and workflow
- [ ] AI integration
- [ ] Frontend
- [ ] Testing and evaluation
- [ ] Documentation and demo

## Team

| Role | Member |
|---|---|
| Backend, database and policy rules | Tharnish Y|
| LangGraph, Ollama and evaluation | Sanjai R |
| Frontend and test data | Keerthana P |

Documentation and testing are shared.
