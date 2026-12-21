\# REORDERLY

\## Software Requirements Specification (SRS)



\*\*Project Title:\*\* Reorderly – Agentic AI-Powered Retail Inventory \& Wastage Management System



\*\*Version:\*\* 1.0



\*\*Project Type:\*\* Portfolio-grade, deployable software application



\*\*Business Domain:\*\* Retail Supermarket Inventory Management



\*\*Operating Model:\*\* Single physical supermarket, simulated environment



\---



\# 1. INTRODUCTION



\## 1.1 Purpose



Reorderly is an AI-powered supermarket inventory management and wastage reduction platform designed to improve retail inventory operations through intelligent demand forecasting, inventory optimisation, batch-level stock management, and multi-agent AI orchestration.



The platform combines conventional inventory management functionality with statistical forecasting, machine learning, and agentic AI to support better replenishment decisions and reduce inventory losses.



The system will initially operate as a simulated single-supermarket environment using synthetic operational data.



\## 1.2 Project Objectives



The primary objectives are:



1\. Automate inventory tracking and stock updates.

2\. Implement batch-level inventory management.

3\. Apply FEFO (First Expired, First Out) inventory allocation.

4\. Provide manual POS checkout for cashiers.

5\. Monitor expiry dates and potential wastage.

6\. Forecast future product demand using statistical and ML models.

7\. Calculate reorder points and safety stock.

8\. Implement a four-agent AI architecture for intelligent inventory recommendations.

9\. Provide real-time inventory visibility.

10\. Generate actionable alerts and replenishment recommendations.

11\. Provide a professional dashboard for supermarket owners and inventory staff.



\## 1.3 Project Scope



Reorderly will include:



\- Product catalogue management.

\- Manual cashier POS checkout.

\- Real-time inventory updates.

\- Batch-level inventory tracking.

\- FEFO allocation.

\- Goods receiving.

\- Simulated payment processing.

\- Returns and stock adjustments.

\- Expiry and wastage monitoring.

\- Demand forecasting.

\- Inventory optimisation.

\- Four-agent AI orchestration.

\- Dashboard analytics.

\- In-app and email notifications.

\- Audit logging.

\- Role-based access control.



\## 1.4 Scope Exclusions



The following features are excluded from the initial version:



\- Barcode scanner.

\- Real payment gateway.

\- Shopify integration.

\- External POS integration.

\- Supplier API integration.

\- Multi-store support.

\- Offline mode.

\- Automated purchase orders.

\- Kafka.

\- Kubernetes.

\- Microservices.



\---



\# 2. SYSTEM OVERVIEW



\## 2.1 System Description



Reorderly simulates the inventory operations of a physical supermarket.



The system allows supermarket staff to manage products, receive goods, process customer purchases, monitor stock, and track inventory movements.



The AI subsystem analyses historical sales data, predicts future demand, calculates inventory requirements, and generates replenishment recommendations.



FreshGuard independently monitors expiry dates and potential wastage.



\## 2.2 Primary Users



\### Store Owner



Responsibilities:



\- Manage products and categories.

\- Monitor inventory.

\- Approve manual batch overrides.

\- Configure expiry alert windows.

\- View sales and analytics.

\- Review AI recommendations.

\- Manage users.

\- Monitor wastage and expiry alerts.



\### Inventory Staff



Responsibilities:



\- Manage inventory operations.

\- Receive goods.

\- Record batch details.

\- Process sales through POS.

\- Submit manual batch override requests.

\- View relevant alerts.

\- Record stock adjustments and returns according to permissions.



\## 2.3 System Workflow



1\. Owner or staff manages the product catalogue.

2\. Staff receives new goods and records batch information.

3\. Cashier searches for products and performs manual checkout.

4\. System validates stock and applies FEFO allocation.

5\. Simulated payment is processed.

6\. Successful sales update inventory and the movement ledger atomically.

7\. FreshGuard monitors expiry and wastage risk.

8\. Forecasting agents analyse historical sales.

9\. Inventory Agent calculates replenishment recommendations.

10\. Planner Agent coordinates results and generates explainable recommendations.

11\. Owner reviews alerts, reports, and inventory recommendations.



\---



\# 3. TECHNOLOGY STACK



\## 3.1 Frontend



\- React 19

\- TypeScript

\- Vite

\- Tailwind CSS

\- shadcn/ui

\- TanStack Query

\- Apache ECharts



\## 3.2 Backend



\- Python

\- FastAPI

\- Pydantic

\- SQLAlchemy 2

\- Alembic



\## 3.3 Database



\- PostgreSQL



\## 3.4 Background Jobs



\- Procrastinate using PostgreSQL



\## 3.5 Forecasting and Machine Learning



\- StatsForecast

\- Prophet

\- LightGBM



\## 3.6 Optimisation



\- SciPy

\- PuLP



\## 3.7 Agentic AI



\- LLM tool calling

\- Typed Python services

\- LangGraph only if required by genuine workflow complexity



\## 3.8 Testing



\- Pytest

\- Vitest

\- React Testing Library

\- Playwright



\## 3.9 Infrastructure



\- Docker

\- Docker Compose

\- GitHub Actions



\## 3.10 Architecture Decision



Reorderly will use a modular monolith architecture.



The application will consist of:



\- One FastAPI backend.

\- One React frontend.

\- One PostgreSQL database.

\- Separate Python modules for POS, inventory, forecasting, agents, FreshGuard, and notifications.

\- Background jobs using Procrastinate.



Kafka, Kubernetes, Redis, and multiple microservices will not be introduced in the initial architecture.



\---



\# 4. FUNCTIONAL REQUIREMENTS



\## FR-01: Authentication and Role Management



The system shall:



\- Provide secure login and logout.

\- Use password hashing.

\- Support role-based access control.

\- Support OWNER and INVENTORY\_STAFF roles.

\- Allow owners to manage users.

\- Allow owners to approve batch overrides.

\- Enforce permissions on the backend.



\## FR-02: Product Catalogue Management



The system shall:



\- Allow creation, viewing, editing, deactivation, and searching of products.

\- Assign products to categories.

\- Store SKU, product name, unit, selling price, cost price, and reorder threshold.

\- Support pieces, kilograms, litres, and other quantity units.

\- Search products by name or SKU.

\- Prevent duplicate SKUs.



\## FR-03: Goods Receiving



The system shall:



\- Allow staff to create goods receipts.

\- Record product, batch number, quantity, cost price, and expiry information.

\- Support manufacturer expiry dates and estimated spoilage dates.

\- Create or update inventory batches when a receipt is confirmed.

\- Update stock through inventory movement records.

\- Prevent draft or cancelled receipts from increasing available stock.



\## FR-04: POS Checkout



The system shall:



\- Allow cashiers to search products by name or SKU.

\- Allow manual batch selection.

\- Support automatic FEFO allocation.

\- Allow quantity entry.

\- Display current selling prices.

\- Support cart creation and modification.

\- Validate inventory during checkout.

\- Support simulated payment success and failure.

\- Generate unique sale numbers and receipts.

\- Exclude barcode scanning from the initial version.



\## FR-05: Batch Management



The system shall:



\- Track inventory at batch level.

\- Apply FEFO allocation by default.

\- Support allocation across multiple batches.

\- Exclude expired, damaged, quarantined, and unavailable batches from sellable stock.

\- Allow manual batch override only after owner approval.

\- Require a mandatory override reason.

\- Record requester, approver, requested batch, quantity, and decision.

\- Revalidate stock during final checkout.



\## FR-06: Inventory Management



The system shall:



\- Display on-hand and available stock.

\- Update inventory immediately after confirmed sales and goods receipts.

\- Maintain an immutable inventory movement ledger.

\- Support damage, expiry, return, and adjustment movements.

\- Prevent negative stock.

\- Support inventory reconciliation.



\## FR-07: FreshGuard – Expiry and Wastage Intelligence



FreshGuard shall operate as a deterministic business-intelligence module, not an LLM agent.



It shall:



\- Monitor batches nearing expiry.

\- Use configurable category-based warning windows.

\- Identify expired batches.

\- Identify potential wastage risk using remaining quantity and estimated demand.

\- Generate low-stock and out-of-stock alerts.

\- Deduplicate alerts.

\- Support acknowledgement and resolution.

\- Send in-app and email notifications.



\### Initial Expiry Warning Windows



| Category | Warning Window |

|---|---:|

| Dairy | 2 days |

| Bakery | 1 day |

| Fruits and vegetables | 2 days |

| Packaged food | 7 days |

| Frozen food | 14 days |

| Other | 7 days |



These are initial simulation defaults and must be configurable by the owner.



FreshGuard must distinguish actual manufacturer expiry dates from estimated spoilage dates.



\## FR-08: Demand Forecasting



The system shall:



\- Aggregate historical sales into daily product-level demand.

\- Support product-level and category-level forecasting.

\- Include baseline forecasting models.

\- Support statistical forecasting using StatsForecast and Prophet.

\- Support machine-learning forecasting using LightGBM.

\- Display forecast horizon and forecast timestamp.

\- Store forecast outputs for evaluation and analysis.

\- Identify insufficient historical data rather than generating misleading forecasts.



\## FR-09: Inventory Optimisation



The system shall:



\- Calculate reorder points.

\- Calculate safety stock.

\- Estimate recommended replenishment quantities.

\- Consider lead time and forecast uncertainty.

\- Identify stockout and overstock risks.

\- Provide explanations for recommendations.

\- Keep recommendations separate from actual inventory transactions.



\## FR-10: Agentic AI Orchestration



The system shall implement four specialised agents.



\### 1. Forecast Agent



Responsibilities:



\- Generate statistical demand forecasts.

\- Analyse historical sales patterns.

\- Provide structured forecast outputs.



\### 2. ML Forecast Agent



Responsibilities:



\- Generate machine-learning-based demand predictions.

\- Analyse demand trends.

\- Provide model outputs and evaluation information.



\### 3. Inventory Agent



Responsibilities:



\- Calculate reorder points.

\- Calculate safety stock.

\- Estimate replenishment quantities.

\- Evaluate stockout and overstock risks.



\### 4. Planner Agent



Responsibilities:



\- Coordinate outputs from other agents.

\- Compare forecasting results.

\- Evaluate recommendations.

\- Generate prioritised and explainable inventory decisions.

\- Handle tool execution failures.



\### Agent Requirements



\- Use structured input and output schemas.

\- Expose deterministic calculations as tools.

\- Track agent execution status and errors.

\- Allow the Planner Agent to compare forecast outputs.

\- Provide explanations and confidence information.

\- Maintain human approval for consequential inventory actions.

\- Never allow an LLM to directly modify inventory quantities or commit sales.



The Planner Agent must invoke relevant tools, evaluate results, handle failures, and decide which recommendation to present.



Simply executing several ML models sequentially is not sufficient to demonstrate meaningful agentic orchestration.



\## FR-11: Dashboard and Analytics



The dashboard shall display:



\- Total products.

\- Total available inventory.

\- Low-stock products.

\- Expiring batches.

\- Wastage-risk products.

\- Daily, weekly, and monthly sales.

\- Sales trends.

\- Inventory value.

\- Forecast versus actual demand.

\- Replenishment recommendations.

\- Agent execution history.

\- Recent inventory movements.



\## FR-12: Notifications



The system shall:



\- Provide an in-app notification centre.

\- Support email notifications.

\- Display alert severity and status.

\- Track notification delivery status.

\- Support deduplication and cooldown.

\- Target notifications to relevant owners and staff.



\## FR-13: Returns Management



The system shall:



\- Record returns against original sales.

\- Inspect returned products.

\- Classify returned products as restockable, damaged, expired, or quarantined.

\- Restock only eligible returned products.

\- Record inventory movements and return history.



\---



\# 5. NON-FUNCTIONAL REQUIREMENTS



| ID | Requirement |

|---|---|

| NFR-01 | All APIs must validate input and return structured errors. |

| NFR-02 | All protected endpoints must enforce authentication and permissions. |

| NFR-03 | Sale and inventory updates must be transactionally consistent. |

| NFR-04 | Duplicate checkout requests must not create duplicate sales. |

| NFR-05 | Concurrent checkout requests must not cause negative inventory. |

| NFR-06 | All timestamps must be stored in UTC and displayed in the store's local timezone. |

| NFR-07 | Monetary values must use decimal database types, not floating-point arithmetic. |

| NFR-08 | Inventory quantities must support fractional units. |

| NFR-09 | Important business actions must be auditable. |

| NFR-10 | The application must be deployable using Docker. |

| NFR-11 | The application must have automated backend and frontend tests. |

| NFR-12 | Secrets and API keys must be stored in environment variables. |



\---



\# 6. DATABASE REQUIREMENTS



Use PostgreSQL as the source of truth.



\## 6.1 Identity and Access



\### users



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | User identifier |

| full\_name | VARCHAR | Display name |

| email | VARCHAR UNIQUE | Login identity |

| password\_hash | TEXT | Hashed password |

| role | ENUM | OWNER, INVENTORY\_STAFF |

| is\_active | BOOLEAN | Account status |

| created\_at | TIMESTAMPTZ | Creation time |

| updated\_at | TIMESTAMPTZ | Last update |



\## 6.2 Product Catalogue



\### product\_categories



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Category identifier |

| name | VARCHAR UNIQUE | Category name |

| expiry\_warning\_days | INTEGER | FreshGuard warning window |

| created\_at | TIMESTAMPTZ | Creation time |



\### products



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Product identifier |

| category\_id | UUID FK | Product category |

| sku | VARCHAR UNIQUE | Internal SKU |

| name | VARCHAR | Product name |

| description | TEXT | Optional description |

| unit | VARCHAR | Piece, kg, litre, etc. |

| selling\_price | NUMERIC(12,2) | Current selling price |

| cost\_price | NUMERIC(12,2) | Purchase cost |

| reorder\_level | NUMERIC(12,3) | Low-stock threshold |

| is\_active | BOOLEAN | Product status |

| created\_at | TIMESTAMPTZ | Creation time |

| updated\_at | TIMESTAMPTZ | Last update |



Product pricing must be separate from historical sale prices. Completed sale items must retain their original price snapshot.



\## 6.3 Inventory and Batches



\### inventory\_batches



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Batch identifier |

| product\_id | UUID FK | Product |

| batch\_number | VARCHAR | Batch identifier |

| received\_quantity | NUMERIC(12,3) | Quantity initially received |

| remaining\_quantity | NUMERIC(12,3) | Current physical quantity |

| cost\_price | NUMERIC(12,2) | Batch purchase cost |

| expiry\_date | DATE NULL | Expiry or estimated spoilage date |

| expiry\_date\_type | ENUM | MANUFACTURER, ESTIMATED, NONE |

| status | ENUM | ACTIVE, QUARANTINED, DAMAGED, EXPIRED, CLOSED |

| received\_at | TIMESTAMPTZ | Receipt timestamp |

| created\_at | TIMESTAMPTZ | Creation time |



Constraints:



\- Remaining quantity cannot be negative.

\- Remaining quantity cannot exceed received quantity unless a separately documented adjustment process permits it.

\- A product may have multiple batches.

\- Batch number uniqueness should be enforced per product using a composite constraint such as `(product\_id, batch\_number)`.



\### inventory\_movements



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Movement identifier |

| product\_id | UUID FK | Product |

| batch\_id | UUID FK | Affected batch |

| movement\_type | ENUM | OPENING, RECEIPT, SALE, DAMAGE, EXPIRY, RETURN, ADJUSTMENT |

| quantity\_change | NUMERIC(12,3) | Positive or negative quantity |

| reference\_type | VARCHAR | Related record type |

| reference\_id | UUID NULL | Related record identifier |

| reason | TEXT NULL | Explanation |

| performed\_by | UUID FK | User responsible |

| created\_at | TIMESTAMPTZ | Movement timestamp |



The inventory ledger must be append-only. Corrections must create compensating movements rather than editing old movements.



\## 6.4 Goods Receiving



\### goods\_receipts



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Receipt identifier |

| receipt\_number | VARCHAR UNIQUE | Human-readable receipt number |

| status | ENUM | DRAFT, CONFIRMED, CANCELLED |

| received\_by | UUID FK | Staff user |

| received\_at | TIMESTAMPTZ | Receipt date |

| notes | TEXT NULL | Optional notes |

| created\_at | TIMESTAMPTZ | Creation time |



\### goods\_receipt\_items



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Receipt line identifier |

| receipt\_id | UUID FK | Parent receipt |

| product\_id | UUID FK | Product received |

| batch\_id | UUID FK NULL | Created batch |

| batch\_number | VARCHAR | Entered batch number |

| quantity | NUMERIC(12,3) | Received quantity |

| cost\_price | NUMERIC(12,2) | Unit purchase cost |

| expiry\_date | DATE NULL | Batch expiry |

| expiry\_date\_type | ENUM | Actual or estimated |



Confirming a receipt must create or update the relevant batch and append a RECEIPT inventory movement. Draft receipts must not increase available stock.



\## 6.5 Sales and Payments



\### sales



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Sale identifier |

| sale\_number | VARCHAR UNIQUE | Human-readable sale number |

| cashier\_id | UUID FK | User handling sale |

| status | ENUM | Transaction lifecycle status |

| subtotal | NUMERIC(12,2) | Before discounts and tax |

| discount\_total | NUMERIC(12,2) | Discount total |

| tax\_total | NUMERIC(12,2) | Tax total |

| grand\_total | NUMERIC(12,2) | Final amount |

| completed\_at | TIMESTAMPTZ NULL | Completion time |

| created\_at | TIMESTAMPTZ | Creation time |



\### sale\_items



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Sale line identifier |

| sale\_id | UUID FK | Parent sale |

| product\_id | UUID FK | Product sold |

| quantity | NUMERIC(12,3) | Quantity sold |

| unit\_price | NUMERIC(12,2) | Price snapshot |

| discount\_amount | NUMERIC(12,2) | Discount snapshot |

| tax\_amount | NUMERIC(12,2) | Tax snapshot |

| line\_total | NUMERIC(12,2) | Final line amount |



\### sale\_batch\_allocations



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Allocation identifier |

| sale\_item\_id | UUID FK | Sale line |

| batch\_id | UUID FK | Batch used |

| quantity\_allocated | NUMERIC(12,3) | Quantity deducted |

| allocation\_type | ENUM | FEFO, MANUAL\_OVERRIDE |

| created\_at | TIMESTAMPTZ | Allocation timestamp |



A sale line may consume stock from multiple batches.



\### payments



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Payment identifier |

| sale\_id | UUID FK | Associated sale |

| payment\_reference | VARCHAR UNIQUE | Simulated reference |

| payment\_method | ENUM | CASH, CARD\_SIMULATED, UPI\_SIMULATED |

| amount | NUMERIC(12,2) | Payment amount |

| status | ENUM | PENDING, SUCCESS, FAILED, CANCELLED, REFUNDED |

| failure\_reason | TEXT NULL | Failure explanation |

| processed\_at | TIMESTAMPTZ NULL | Result timestamp |

| created\_at | TIMESTAMPTZ | Creation time |



A simulated payment success is not enough on its own to mark a sale complete. The final database transaction must commit all sale and inventory records together.



\## 6.6 Batch Override Approval



\### batch\_override\_requests



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Request identifier |

| sale\_id | UUID FK | Sale/cart context |

| sale\_item\_id | UUID FK | Product line |

| requested\_batch\_id | UUID FK | Requested batch |

| requested\_quantity | NUMERIC(12,3) | Requested quantity |

| reason | TEXT | Mandatory justification |

| status | ENUM | PENDING, APPROVED, REJECTED, CANCELLED, EXPIRED |

| requested\_by | UUID FK | Cashier |

| reviewed\_by | UUID FK NULL | Owner |

| reviewed\_at | TIMESTAMPTZ NULL | Review time |

| review\_note | TEXT NULL | Owner's explanation |

| created\_at | TIMESTAMPTZ | Request time |



Approval must be scoped to the exact product, batch, quantity, and sale line.



If any of these change, the request must be invalidated or resubmitted.



The backend must recheck batch eligibility and stock before checkout.



\## 6.7 Returns and Stock Corrections



\### returns



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Return identifier |

| sale\_id | UUID FK | Original sale |

| return\_number | VARCHAR UNIQUE | Return reference |

| processed\_by | UUID FK | Staff member |

| status | ENUM | PENDING, APPROVED, REJECTED, COMPLETED |

| reason | TEXT | Return reason |

| created\_at | TIMESTAMPTZ | Return timestamp |



\### return\_items



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Return line |

| return\_id | UUID FK | Parent return |

| sale\_item\_id | UUID FK | Original sale line |

| batch\_id | UUID FK NULL | Original batch, if identifiable |

| quantity | NUMERIC(12,3) | Returned quantity |

| inspection\_status | ENUM | RESTOCKABLE, DAMAGED, EXPIRED, QUARANTINED |

| notes | TEXT NULL | Inspection notes |



Returned items must be inspected before being added to sellable inventory.



Only RESTOCKABLE returns can increase sellable stock, and they must generate a RETURN inventory movement.



\### stock\_adjustments



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Adjustment identifier |

| batch\_id | UUID FK | Affected batch |

| quantity\_change | NUMERIC(12,3) | Signed adjustment |

| reason | TEXT | Mandatory explanation |

| adjusted\_by | UUID FK | User making adjustment |

| approved\_by | UUID FK NULL | Approving owner, if required |

| created\_at | TIMESTAMPTZ | Adjustment time |



Adjustments must be recorded in the inventory ledger. Never silently overwrite batch quantity.



\## 6.8 FreshGuard Alerts and Notifications



\### alerts



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Alert identifier |

| product\_id | UUID FK | Related product |

| batch\_id | UUID FK NULL | Related batch |

| alert\_type | ENUM | EXPIRY\_APPROACHING, EXPIRED, WASTAGE\_RISK, LOW\_STOCK, OUT\_OF\_STOCK |

| severity | ENUM | INFO, WARNING, CRITICAL |

| status | ENUM | ACTIVE, ACKNOWLEDGED, RESOLVED |

| title | VARCHAR | Alert heading |

| description | TEXT | Alert explanation |

| deduplication\_key | VARCHAR | Unique active-alert identity |

| acknowledged\_by | UUID FK NULL | User acknowledging |

| acknowledged\_at | TIMESTAMPTZ NULL | Acknowledgement time |

| resolved\_at | TIMESTAMPTZ NULL | Resolution time |

| created\_at | TIMESTAMPTZ | Creation time |



\### notifications



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Notification identifier |

| alert\_id | UUID FK NULL | Related alert |

| user\_id | UUID FK | Recipient |

| channel | ENUM | IN\_APP, EMAIL |

| status | ENUM | PENDING, SENT, FAILED, READ |

| subject | VARCHAR | Notification subject |

| message | TEXT | Notification content |

| sent\_at | TIMESTAMPTZ NULL | Delivery timestamp |

| read\_at | TIMESTAMPTZ NULL | Read timestamp |

| created\_at | TIMESTAMPTZ | Creation time |



\## 6.9 Audit and Duplicate-Request Protection



\### audit\_logs



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Audit event |

| user\_id | UUID FK NULL | Actor |

| action | VARCHAR | Action performed |

| entity\_type | VARCHAR | Affected entity |

| entity\_id | UUID | Affected record |

| old\_values | JSONB NULL | Previous values |

| new\_values | JSONB NULL | New values |

| reason | TEXT NULL | Explanation |

| created\_at | TIMESTAMPTZ | Event timestamp |



\### idempotency\_keys



| Column | Type | Purpose |

|---|---|---|

| id | UUID PK | Record identifier |

| key | VARCHAR UNIQUE | Client request key |

| user\_id | UUID FK | Requesting user |

| operation | VARCHAR | Operation name |

| request\_hash | VARCHAR | Request payload fingerprint |

| response\_status | INTEGER NULL | Stored HTTP status |

| response\_body | JSONB NULL | Stored response |

| created\_at | TIMESTAMPTZ | Request time |

| expires\_at | TIMESTAMPTZ | Key expiry |



A repeated checkout request with the same key and payload must return the original result rather than create another sale.



Reusing a key with a different payload must be rejected.



\---



\# 7. DATABASE RELATIONSHIPS



The primary entity relationships are:



\- One user can handle multiple sales.

\- One user can record multiple goods receipts.

\- One user can request multiple batch overrides.

\- One product category can contain multiple products.

\- One product can have multiple inventory batches.

\- One product can appear in multiple sale items.

\- One goods receipt can contain multiple goods receipt items.

\- One sale can contain multiple sale items.

\- One sale can have multiple payment records.

\- One sale item can have multiple batch allocations.

\- One inventory batch can have multiple inventory movements.

\- One sale can have multiple batch override requests.

\- One sale can have multiple returns.

\- One return can contain multiple return items.

\- One product can trigger multiple alerts.

\- One alert can generate multiple notifications.



Use foreign keys and appropriate indexes to enforce these relationships.



\---



\# 8. DATABASE CONSTRAINTS AND INDEXES



\## 8.1 Constraints



\- remaining\_quantity >= 0.

\- received\_quantity >= 0.

\- Sale and receipt line quantities must be positive.

\- quantity\_allocated must be positive.

\- Monetary values must be non-negative.

\- expiry\_warning\_days >= 0.

\- Product SKU must be unique.

\- Sale number must be unique.

\- Payment reference must be unique.

\- Idempotency key must be unique.

\- Foreign keys must prevent orphaned sale, batch, and movement records.

\- A sale cannot be completed without successful payment and valid allocations.

\- Completed sales cannot be edited as ordinary drafts.

\- Inventory movements must be append-only.



\## 8.2 Indexes



| Table | Index |

|---|---|

| products | name, sku, category\_id |

| inventory\_batches | (product\_id, expiry\_date), status |

| sales | (status, created\_at), cashier\_id |

| sale\_items | sale\_id, product\_id |

| inventory\_movements | (batch\_id, created\_at), (product\_id, created\_at) |

| batch\_override\_requests | (status, created\_at), requested\_by |

| alerts | (status, severity), product\_id, batch\_id |

| notifications | (user\_id, status, created\_at) |



For alert deduplication, use a partial unique index on deduplication\_key for unresolved alerts.



\---



\# 9. TRANSACTION BUSINESS RULES



\## 9.1 Transaction Lifecycle



The sale transaction shall follow these states:



1\. DRAFT

2\. PENDING\_APPROVAL

3\. VALIDATING

4\. PAYMENT\_PENDING

5\. COMPLETED

6\. FAILED

7\. CANCELLED



A sale must not be marked COMPLETED until stock deduction and all related records commit successfully.



\## 9.2 FEFO Allocation



FEFO means First Expired, First Out.



The allocation process shall:



1\. Consider only active, sellable, non-expired batches.

2\. Sort eligible batches by earliest expiry date.

3\. Allocate quantity from the earliest-expiring batch first.

4\. Continue to subsequent eligible batches if required.

5\. Record every batch allocation separately.



\## 9.3 Manual Batch Override



\- Cashier submits requested batch and mandatory reason.

\- System creates an override request.

\- Owner approves or rejects.

\- Approval is tied to the exact sale, product, batch, and quantity.

\- Stock is revalidated at checkout.

\- The decision is recorded in the audit log.

\- Approved overrides cannot be reused for different sales or quantities.

\- Rejected requests return to FEFO allocation or allow a new request.



Owner approval must never bypass expired, quarantined, damaged, or unavailable batch restrictions.



\## 9.4 Inventory Rules



\- No negative stock.

\- No backorders.

\- No partial fulfilment.

\- Cart creation does not reserve stock.

\- Stock is revalidated at checkout.

\- Sale, payment, allocation, and movement records commit atomically.

\- Duplicate checkout requests must be prevented.

\- Sale price and batch allocation must be snapshotted.

\- Inventory ledger is immutable.

\- Corrections require new adjustment or reversal movements.



\## 9.5 Quantity Definitions



On-hand:

Physical stock recorded in the store.



Reserved:

Stock temporarily held for confirmed reservations. Initially zero because Reorderly does not reserve stock.



Available:

Sellable on-hand stock minus reserved stock, excluding expired, damaged, and quarantined batches.



Available stock must be calculated using batch-level records. The backend must not trust quantity values submitted by the frontend.



\## 9.6 Simulated Payment



\- Support simulated payment success and failure.

\- Store a unique payment reference.

\- Store payment method, amount, status, and timestamp.

\- Failed payment must not deduct inventory.

\- Successful payment triggers the final atomic sale transaction.

\- Prevent duplicate processing using idempotency.

\- Do not store card numbers, CVVs, or real payment credentials.



Payment statuses:



\- PENDING

\- SUCCESS

\- FAILED

\- CANCELLED

\- REFUNDED



\## 9.7 Alert Lifecycle



Alert lifecycle:



ACTIVE → ACKNOWLEDGED → RESOLVED



\- Deduplicate alerts by relevant product/batch and alert type.

\- Re-evaluate alerts when stock, expiry status, or category rules change.

\- Record acknowledgement and resolution users.

\- Send in-app and email notifications.

\- Use configurable cooldown to prevent repeated emails for unresolved alerts.



\---



\# 10. CHECKOUT IMPLEMENTATION REQUIREMENTS



Checkout must be concurrency-safe.



The backend must:



1\. Receive checkout request and idempotency key.

2\. Check whether the request has already been processed.

3\. Validate sale lines and approved batch override requests.

4\. Lock eligible batch rows in a consistent order.

5\. Recalculate available stock.

6\. Allocate quantities using FEFO or approved override.

7\. Validate that every line can be fulfilled in full.

8\. Record successful simulated payment.

9\. Create sale and sale-item records.

10\. Create batch-allocation records.

11\. Deduct batch quantities.

12\. Append inventory movement records.

13\. Mark sale COMPLETED.

14\. Persist the idempotent response and commit.



If any database operation fails, the transaction must roll back.



Payment simulation should happen before the final inventory commit. Do not hold a database transaction open while waiting for payment simulation or approval.



If a real payment provider is introduced later, use a payment state machine and reconciliation/outbox pattern rather than holding a database transaction open during an external payment call.



\---



\# 11. API REQUIREMENTS



Use REST APIs under `/api/v1`.



| Module | Endpoint | Purpose |

|---|---|---|

| Authentication | POST /auth/login | Login |

| Authentication | GET /auth/me | Current user |

| Products | GET /products | List products |

| Products | POST /products | Create product |

| Products | GET /products/search | Search products |

| Inventory | GET /inventory | Inventory overview |

| Inventory | GET /inventory/batches | Batch information |

| Inventory | GET /inventory/movements | Movement history |

| Receiving | POST /receipts | Create receipt |

| Receiving | POST /receipts/{id}/confirm | Confirm receipt |

| POS | POST /sales | Process checkout |

| POS | GET /sales | List sales |

| POS | GET /sales/{id} | Sale details |

| Payments | POST /payments/simulate | Simulate payment |

| Approvals | POST /batch-overrides | Request override |

| Approvals | POST /batch-overrides/{id}/approve | Approve override |

| Approvals | POST /batch-overrides/{id}/reject | Reject override |

| FreshGuard | GET /alerts | List alerts |

| FreshGuard | POST /alerts/{id}/acknowledge | Acknowledge alert |

| Forecasting | POST /forecasts/run | Run forecasting |

| Forecasting | GET /forecasts | Retrieve forecasts |

| Agents | POST /agents/run | Run agent workflow |

| Agents | GET /agents/runs | Agent execution history |

| Optimisation | POST /inventory/recommendations/run | Generate recommendations |

| Optimisation | GET /inventory/recommendations | View recommendations |

| Returns | POST /returns | Create return |

| Returns | POST /returns/{id}/complete | Complete return |

| Dashboard | GET /dashboard/overview | Overview metrics |

| Dashboard | GET /dashboard/sales | Sales analytics |

| Dashboard | GET /dashboard/inventory | Inventory analytics |



The endpoint list is an initial contract. Request and response schemas must be refined before implementation.



\---



\# 12. USER INTERFACE REQUIREMENTS



The application shall include the following navigation modules:



1\. Overview Dashboard

2\. POS Checkout

3\. Products

4\. Inventory and Batches

5\. Goods Receiving

6\. FreshGuard

7\. AI Insights and Forecasting

8\. Replenishment Recommendations

9\. Alerts and Notifications

10\. Sales and Returns

11\. User and System Settings (Owner only)



\## UI Guidelines



\- Minimal, professional retail SaaS interface.

\- Responsive layout.

\- Consistent design tokens.

\- Reusable components.

\- Clear status labels.

\- Confirmation dialogs for important actions.

\- Loading, empty, error, and success states.

\- Accessible forms and keyboard navigation.

\- Avoid decorative charts without meaningful data.

\- Do not use hardcoded dashboard metrics once backend integration is available.



\---



\# 13. DATA STRATEGY



The initial system shall use synthetic supermarket data.



Generate realistic sample data for:



\- Products and categories.

\- Batch numbers and expiry dates.

\- Historical sales.

\- Goods receipts.

\- Inventory movements.

\- Wastage and damaged stock.

\- Lead times.

\- Product demand patterns.



Use a public retail forecasting dataset such as M5 as a separate forecasting benchmark.



M5 must not be treated as supermarket batch or expiry data because it does not provide those operational details.



The application must clearly distinguish:



1\. Synthetic operational data used to simulate the supermarket.

2\. Public benchmark data used to evaluate forecasting models.



Do not imply that synthetic records are actual Grace Supermarket records.



\---



\# 14. FORECASTING EVALUATION REQUIREMENTS



Forecasting performance must be evaluated using measurable metrics.



Required metrics:



\- WAPE — Weighted Absolute Percentage Error.

\- MASE — Mean Absolute Scaled Error.

\- Forecast bias.

\- Prediction interval coverage, if probabilistic forecasting is implemented.

\- Simulated stockout and overstock impact.



Use rolling-origin backtesting, with training data strictly preceding test data.



Compare:



1\. Seasonal naive baseline.

2\. ETS or another statistical baseline.

3\. Prophet.

4\. LightGBM.

5\. Combined Planner Agent recommendation, where applicable.



Display model performance by product category and demand pattern where the dataset permits.



Do not claim forecasting accuracy without evaluation evidence.



\---



\# 15. SECURITY AND RELIABILITY REQUIREMENTS



\- Use secure password hashing.

\- Protect all private routes.

\- Validate user roles on the backend.

\- Store database credentials and LLM API keys in environment variables.

\- Add rate limits to authentication endpoints.

\- Use database transactions for checkout and receiving.

\- Use row-level locking or safe conditional updates for inventory deductions.

\- Use idempotency keys for checkout.

\- Log application errors without exposing credentials or sensitive information.

\- Back up the database before production deployment.



\---



\# 16. DEVELOPMENT PHASES



\## Phase 1: Project Foundation



Deliverables:



\- React frontend.

\- FastAPI backend.

\- PostgreSQL.

\- Docker Compose.

\- SQLAlchemy.

\- Alembic.

\- Environment configuration.

\- Health-check endpoints.

\- Basic testing infrastructure.



Exit criteria:



\- Frontend, backend, and database run successfully.

\- Frontend communicates with backend.

\- Database connection works.

\- Health checks work.

\- Initial tests pass.



\## Phase 2: Authentication and Product Catalogue



Deliverables:



\- Authentication.

\- Role-based access control.

\- User management.

\- Product CRUD.

\- Category management.

\- Product search.



\## Phase 3: Inventory and Goods Receiving



Deliverables:



\- Inventory batch management.

\- Goods receipt workflow.

\- Inventory movement ledger.

\- Stock adjustment.

\- Batch status management.



\## Phase 4: POS and Transaction Processing



Deliverables:



\- Manual POS checkout.

\- Cart functionality.

\- FEFO allocation.

\- Multi-batch allocation.

\- Batch override approval.

\- Simulated payments.

\- Atomic inventory deduction.

\- Idempotency.



\## Phase 5: FreshGuard



Deliverables:



\- Expiry monitoring.

\- Category-based warning windows.

\- Wastage-risk detection.

\- Low-stock alerts.

\- Out-of-stock alerts.

\- Alert acknowledgement and resolution.

\- Email and in-app notifications.



\## Phase 6: Demand Forecasting



Deliverables:



\- Historical sales aggregation.

\- Baseline forecasting.

\- StatsForecast integration.

\- Prophet integration.

\- LightGBM integration.

\- Forecast evaluation.

\- Forecast analytics.



\## Phase 7: Agentic AI and Inventory Optimisation



Deliverables:



\- Forecast Agent.

\- ML Forecast Agent.

\- Inventory Agent.

\- Planner Agent.

\- Structured agent outputs.

\- Tool orchestration.

\- Replenishment recommendations.

\- Explainable recommendations.

\- Agent execution history.



\## Phase 8: Dashboard and Integration



Deliverables:



\- Overview dashboard.

\- Sales analytics.

\- Inventory analytics.

\- Forecast visualisation.

\- Agent insights.

\- Alert integration.

\- Notifications integration.



\## Phase 9: Testing and Deployment



Deliverables:



\- Backend tests.

\- Frontend tests.

\- End-to-end tests.

\- Integration testing.

\- Performance and concurrency testing.

\- Docker deployment.

\- GitHub Actions.

\- Documentation.

\- Deployment guide.



Phase 4 is the most important business-logic milestone. Do not proceed to advanced forecasting agents until stock deductions, batch allocation, and payment consistency are reliable.



\---



\# 17. PROJECT ACCEPTANCE CRITERIA



The system shall be considered functionally complete when:



1\. Users can authenticate using assigned roles.

2\. Products and categories can be managed.

3\. Goods receipts create inventory batches.

4\. Cashiers can process manual checkout.

5\. FEFO allocation works correctly.

6\. Manual batch overrides require owner approval.

7\. Simulated payment failure does not deduct inventory.

8\. Successful checkout updates stock atomically.

9\. Duplicate requests cannot create duplicate sales.

10\. Inventory movements are correctly recorded.

11\. FreshGuard identifies expiry and wastage risks.

12\. Alerts can be acknowledged and resolved.

13\. Forecasting models generate measurable predictions.

14\. Forecasting models are evaluated against baselines.

15\. Four agents coordinate inventory recommendations.

16\. Recommendations are explainable.

17\. Dashboard displays actual backend data.

18\. Automated tests cover important business rules.

19\. Application can run using Docker.

20\. Project documentation is complete.



\---



\# 18. FINAL ARCHITECTURAL PRINCIPLES



1\. Build Reorderly as a modular monolith.

2\. PostgreSQL is the source of truth.

3\. Inventory changes must be auditable.

4\. Batch-level inventory is mandatory.

5\. FEFO is the default batch allocation strategy.

6\. Manual batch override requires owner approval.

7\. Simulated payments are used initially.

8\. FreshGuard is a deterministic module.

9\. Four specialised agents implement agentic intelligence.

10\. LLMs must not directly modify inventory or bypass business rules.

11\. Forecasting performance must be evaluated using proper backtesting.

12\. Build the operational inventory engine before the advanced AI layer.

13\. Keep the architecture extensible for future barcode scanning, real payment integration, and multi-store support.



\*\*Final Project Definition:\*\*



Reorderly is an Agentic AI-Powered Retail Inventory and Wastage Management System that combines real-time batch-level inventory tracking, FEFO-based stock allocation, demand forecasting, inventory optimisation, and multi-agent AI orchestration to improve supermarket replenishment decisions and reduce inventory losses.

