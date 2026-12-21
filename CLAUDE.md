\# REORDERLY — MASTER PROJECT INSTRUCTIONS



\## 1. Project Identity



Project Name: Reorderly



Project Type: Agentic AI-Powered Retail Inventory \& Wastage Management System



Build a portfolio-grade, deployable supermarket inventory management platform that combines retail operations, batch-level inventory management, demand forecasting, inventory optimisation, and multi-agent AI orchestration.



This is a simulated single-supermarket environment. Grace Supermarket is an operational reference only. Do not assume access to its internal data, APIs, POS, or systems.



The project must be engineered as a real software product, not a static dashboard or tutorial application.



\## 2. Development Principles



\- Work incrementally.

\- Follow the approved architecture and SRS.

\- Prioritise correctness of business logic over visual polish.

\- Use clean, modular, maintainable code.

\- Avoid unnecessary dependencies.

\- Never introduce microservices without a demonstrated requirement.

\- Never fabricate AI or forecasting results.

\- Never use hardcoded dashboard metrics as production data.

\- Never silently change business rules.

\- Do not implement deferred features without approval.

\- Write tests for important business logic.

\- Document significant architectural decisions.

\- Maintain a working application at every development milestone.



Before implementing a phase, explain its scope, affected modules, database changes, and acceptance criteria.



\## 3. Approved Technology Stack



Frontend:

\- React 19

\- TypeScript

\- Vite

\- Tailwind CSS

\- shadcn/ui

\- TanStack Query

\- Apache ECharts



Backend:

\- Python

\- FastAPI

\- Pydantic

\- SQLAlchemy 2

\- Alembic



Database:

\- PostgreSQL



Background jobs:

\- Procrastinate using PostgreSQL



Forecasting and ML:

\- StatsForecast

\- Prophet

\- LightGBM



Optimisation:

\- SciPy

\- PuLP



Agentic AI:

\- LLM tool calling

\- Typed Python services

\- LangGraph only if required by genuine workflow complexity



Testing:

\- Pytest

\- Vitest

\- React Testing Library

\- Playwright



Infrastructure:

\- Docker

\- Docker Compose

\- GitHub Actions



Do not introduce Kafka, Kubernetes, or Redis in the initial architecture.



\## 4. Architecture



Build a modular monolith.



Suggested structure:



reorderly/

&#x20; frontend/

&#x20; backend/

&#x20;   app/

&#x20;     core/

&#x20;     modules/

&#x20;       auth/

&#x20;       products/

&#x20;       inventory/

&#x20;       receiving/

&#x20;       pos/

&#x20;       payments/

&#x20;       approvals/

&#x20;       returns/

&#x20;       freshguard/

&#x20;       notifications/

&#x20;       forecasting/

&#x20;       agents/

&#x20;       audit/

&#x20;     shared/

&#x20;     main.py

&#x20;   tests/

&#x20; data/

&#x20;   synthetic/

&#x20;   benchmarks/

&#x20; docs/

&#x20; scripts/

&#x20; docker-compose.yml

&#x20; .env.example

&#x20; README.md

&#x20; AGENTS.md



Each module should have clearly separated:

\- Models

\- Schemas

\- Routes

\- Services

\- Tests



Do not put all business logic in API route handlers.



\## 5. Core Business Requirements



\### Product catalogue

\- Product name, SKU, category, unit, selling price, cost price and reorder threshold.

\- Search by name and SKU.

\- Support fractional quantities.



\### Goods receiving

\- Record product, batch number, quantity, cost and expiry information.

\- Draft receipts do not increase stock.

\- Confirmed receipts create batches and inventory movements.



\### POS

\- Manual product search.

\- Manual batch selection.

\- Quantity entry.

\- Cart management.

\- Simulated payment.

\- Unique sale receipt.

\- No barcode scanner in the initial version.



\### Batch management

\- FEFO allocation by default.

\- Support allocation across multiple batches.

\- Manual override requires owner approval.

\- Mandatory override reason.

\- Record requester, approver, requested batch and quantity.

\- Approved overrides must be revalidated during checkout.

\- Never sell expired, damaged, quarantined or unavailable stock.



\### Inventory

\- Batch-level stock tracking.

\- Real-time updates after confirmed sales and receipts.

\- Immutable inventory movement ledger.

\- No negative stock.

\- No backorders.

\- No partial fulfilment.

\- No stock reservation in the initial version.



\### Simulated payments

\- Support simulated success and failure.

\- Failed payment must not deduct inventory.

\- Prevent duplicate checkout processing.

\- Never store real card credentials.



\### FreshGuard

\- Category-based expiry warning windows.

\- Detect expiry approaching and expired batches.

\- Identify potential wastage risk.

\- Generate low-stock and out-of-stock alerts.

\- Support acknowledgement and resolution.

\- Send in-app and email notifications.

\- Implement deduplication and cooldown.



Initial warning windows:

\- Dairy: 2 days

\- Bakery: 1 day

\- Fruits and vegetables: 2 days

\- Packaged food: 7 days

\- Frozen food: 14 days

\- Other: 7 days



These values must be configurable by the owner.



\### Demand forecasting

\- Daily product-level demand aggregation.

\- Seasonal naive baseline.

\- Statistical forecasting.

\- Prophet.

\- LightGBM.

\- Rolling-origin backtesting.

\- WAPE, MASE and bias metrics.

\- Display insufficient-data conditions honestly.



\### Inventory optimisation

\- Reorder point.

\- Safety stock.

\- Recommended reorder quantity.

\- Lead-time consideration.

\- Forecast uncertainty.

\- Stockout and overstock risk.



\### Agentic AI



Implement four specialised agents:



1\. Forecast Agent — statistical forecasting.

2\. ML Forecast Agent — machine-learning forecasting.

3\. Inventory Agent — inventory calculations and optimisation.

4\. Planner Agent — coordinates tools, evaluates results and creates explainable recommendations.



FreshGuard is a separate deterministic module, not a fifth LLM agent.



The agents must use structured inputs and outputs. The Planner Agent should invoke tools, compare results, handle errors and produce recommendations.



Never allow an LLM to directly modify inventory quantities, complete a sale, or bypass owner approval.



\## 6. Database



Use PostgreSQL with SQLAlchemy 2 and Alembic.



Core entities:

\- users

\- product\_categories

\- products

\- inventory\_batches

\- inventory\_movements

\- stock\_adjustments

\- goods\_receipts

\- goods\_receipt\_items

\- sales

\- sale\_items

\- sale\_batch\_allocations

\- payments

\- batch\_override\_requests

\- returns

\- return\_items

\- alerts

\- notifications

\- audit\_logs

\- idempotency\_keys



Use UUID primary keys, foreign keys, constraints and indexes.



Use NUMERIC for money and inventory quantities.



Completed sales must retain historical price snapshots.



Inventory movements must be append-only.



\## 7. Critical Checkout Consistency



Checkout must be transactionally safe.



\- Use database transactions.

\- Use row locks or safe conditional updates.

\- Revalidate batch stock at checkout.

\- Prevent duplicate requests using idempotency keys.

\- Deduct stock only after successful simulated payment.

\- Commit sale, payment, allocations and movements atomically.

\- Roll back all inventory changes if the transaction fails.



Never hold a database transaction open while waiting for approval or external payment.



\## 8. Frontend



Navigation:

\- Overview

\- POS Checkout

\- Products

\- Inventory and Batches

\- Goods Receiving

\- FreshGuard

\- AI Insights

\- Replenishment Recommendations

\- Alerts and Notifications

\- Sales and Returns

\- Settings



Build a minimal, professional retail SaaS interface.



Implement responsive layouts, reusable components, accessible forms, loading states, empty states and error states.



\## 9. Testing



At minimum, test:

\- Authentication and role permissions.

\- Product creation and search.

\- Goods receipt confirmation.

\- FEFO allocation.

\- Multi-batch allocation.

\- Manual override approval and rejection.

\- Expired batch rejection.

\- Insufficient stock rejection.

\- Failed simulated payment.

\- Successful checkout.

\- Duplicate checkout requests.

\- Concurrent checkout attempts.

\- Inventory ledger consistency.

\- Returns and stock classification.

\- FreshGuard alert deduplication.

\- Forecast evaluation.



\## 10. Deferred Features



Do not implement these in the initial version:

\- Barcode scanner.

\- Real payment gateway.

\- Shopify.

\- External POS integration.

\- Supplier API integration.

\- Multi-store support.

\- Offline mode.

\- Automated purchase orders.

\- Kafka.

\- Kubernetes.

\- Microservices.



\## 11. Execution Strategy



Implement in these phases:



Phase 1: Foundation and Docker environment.



Phase 2: Authentication and product catalogue.



Phase 3: Inventory batches and goods receiving.



Phase 4: POS, simulated payments, FEFO and approval workflow.



Phase 5: FreshGuard and notifications.



Phase 6: Demand forecasting and evaluation.



Phase 7: Four-agent orchestration and inventory optimisation.



Phase 8: Dashboard analytics and integration.



Phase 9: Automated testing, documentation and deployment.



Do not start the next phase until the current phase meets its acceptance criteria.



\## 12. AI Coding Agent Behaviour



Before writing code:

1\. Inspect the repository.

2\. Read this instruction file and the SRS.

3\. Identify existing implementation and avoid overwriting working code.

4\. Propose a phase-specific implementation plan.

5\. Identify database changes and tests.



During development:

1\. Implement small, reviewable changes.

2\. Run relevant tests.

3\. Fix errors before continuing.

4\. Update documentation.

5\. Report files created or changed.

6\. Explain important architectural decisions.



Do not:

\- Generate the entire application in one response.

\- Invent successful test results.

\- Skip database migrations.

\- Use mock data to conceal missing backend functionality.

\- Replace the approved stack without justification.

\- Implement business rules only in frontend code.



At the end of each phase, report:

\- Completed functionality.

\- Files and modules changed.

\- Database changes.

\- Tests executed and their actual results.

\- Known limitations.

\- Recommended next phase.



The objective is a reliable, well-tested and demonstrable portfolio-grade application.

