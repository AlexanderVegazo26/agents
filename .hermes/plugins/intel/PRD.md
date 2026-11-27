> **Adapted 2026-11-26.** This is the original PRD as received. What was changed and why (multi-source MVP, SQLite instead of pgvector, lenses, `ideas`, X as an optional pay-per-use connector) is in [README.md](README.md#adaptations-to-the-prd). Where the two disagree, the README describes what was built.

# PRD — Hermes X Intelligence & Knowledge Explorer

**Version:** 1.0  
**Status:** Ready for architecture discovery and implementation planning  
**Deployment:** Local-first  
**Parent application:** Existing Hermes installation  
**Primary integration:** X (Twitter) authenticated account  
**Primary interface:** Hermes conversational interface / Telegram  
**Execution:** User-initiated, AI-directed exploration  
**Data ownership:** User-controlled local knowledge infrastructure

---

# 1. Executive Summary

## 1.1 Vision

Transform Hermes into a personal intelligence system capable of exploring the user's authenticated X timeline, discovering valuable information, investigating relevant discussions, and extracting structured knowledge.

The system must go beyond collecting posts or generating summaries.

It should behave like an intelligent researcher who has access to the user's information stream and can independently decide what is worth investigating.

The desired experience:

> Hermes, explore my X timeline. Find interesting developments in AI agents, autonomous coding, local LLMs, and software engineering. Follow interesting discussions, investigate referenced resources, compare different opinions, verify important claims, and extract everything worth learning.

Hermes should be capable of discovering information that was not explicitly requested but is relevant to the user's configured interests.

## 1.2 Product objectives

1. Connect securely to the user's actual X account.
2. Retrieve accessible timeline information through authorized interfaces.
3. Discover relevant discussions, people, topics and resources.
4. Explore conversations and references beyond the initial posts.
5. Perform autonomous, bounded research.
6. Extract structured knowledge rather than merely summarize content.
7. Verify claims and identify conflicting evidence.
8. Connect newly discovered information with existing Hermes knowledge.
9. Build searchable, traceable and reusable intelligence.
10. Make discoveries accessible to Hermes and other authorized agents.

## 1.3 Core product principle

**The system must optimize for knowledge acquired, not posts collected.**

A collection of 10,000 posts with no useful interpretation is less valuable than 20 thoroughly investigated discoveries with reliable evidence and reusable knowledge.

---

# 2. Existing Environment and Constraints

The implementation must extend the user's existing Hermes installation.

## 2.1 Known environment

| Component | Existing infrastructure |
|---|---|
| Agent runtime | Hermes v0.21.x |
| Operating system | Ubuntu |
| Hardware | GMKtec EVO-X2, Ryzen AI Max+ 395, 128 GB RAM |
| Containers | Docker |
| Primary reasoning | Ornith-1.5-35B through llama.cpp |
| Vision | Qwen3-VL-8B |
| Coding | Qwen3-Coder-30B |
| Model routing | LiteLLM / OpenAI-compatible endpoints |
| Local inference | LlamaStash |
| Other inference gateway | Command Code gateway |
| Interaction | Telegram |
| Agent extensions | Hermes skills and tools |

Known endpoints:

- LlamaStash: `127.0.0.1:11435/v1`
- Command Code gateway: `127.0.0.1:11440`

These are discovery references, not hardcoded dependencies.

## 2.2 Architectural constraints

- Hermes remains the primary orchestration runtime.
- Extend existing capabilities instead of creating another agent framework.
- Reuse existing model providers and routing.
- Preserve current Hermes memory.
- Inspect existing PostgreSQL and pgvector infrastructure before implementing persistence.
- Reuse existing scheduling and job execution mechanisms.
- Do not replace unrelated skills, automations or integrations.
- Preserve the existing Telegram approval workflow.
- Never expose X credentials to LLMs or other agents.
- Never assume the existing database schema without inspecting it.

## 2.3 Initial architecture discovery

Before implementation, inspect:

1. Hermes version and configuration.
2. Existing skills and skill conventions.
3. Available tools and MCP integrations.
4. Existing persistent memory mechanisms.
5. PostgreSQL and pgvector availability.
6. Existing document and file storage.
7. Current inference endpoints and model routing.
8. Telegram command and approval capabilities.
9. Existing job execution and scheduling.
10. Existing security, sandbox and network restrictions.

Produce an architecture compatibility report before modifying anything.

---

# 3. Functional Requirements

## FR-001: X Account Authentication

The system must allow the user to connect their actual X account.

Requirements:

- OAuth 2.0 Authorization Code with PKCE where supported.
- User-authorized access.
- Minimum required permissions.
- Secure token storage.
- Token refresh where supported.
- Account identity verification.
- Connection status inspection.
- Explicit disconnection and credential revocation handling.
- No passwords or session cookies stored.
- No authentication secrets exposed to agents.

Initial permissions should be read-oriented, including `tweet.read` and `users.read`, subject to the selected endpoints and current X requirements.

Authentication must be completed through an appropriate local callback or secure authorization flow.

If the X API does not expose a required feed, the system must report that limitation rather than silently substitute another source.

## FR-002: Timeline Access

The system must support the following logical sources:

### Following

Retrieve posts available through the authenticated user's supported home timeline endpoint.

### For You

Investigate official API availability.

If the personalized feed is not accessible through an approved interface, mark it as unsupported.

Do not use reverse-engineered private endpoints, browser scripting, session-cookie extraction or unauthorized scraping.

### Timeline normalization

Each retrieved item should preserve:

- Post ID.
- Author ID.
- Username.
- Display name.
- Post text.
- Creation timestamp.
- Conversation ID.
- Referenced posts.
- Media metadata.
- Available engagement metrics.
- URLs and entities.
- Source feed.
- Collection timestamp.
- Original permalink.

Preserve the distinction between original posts, replies, quotes and reposts.

## FR-003: Manual Collection

The initial execution model is manual.

Supported operations:

- Collect recent timeline content.
- Collect a larger available historical window.
- Continue an interrupted collection.
- Reprocess previously collected content.
- Explore selected posts.
- Explore selected topics.
- Explore a selected author or discussion.

Collection must be resumable and idempotent.

No scheduled automatic collection is required for MVP.

## FR-004: AI-Directed Exploration

This is the core differentiating capability.

Hermes must be able to determine which discoveries deserve further investigation.

Example:

A timeline post discusses a new inference optimization technique.

The system should:

1. Understand the technique.
2. Identify its technical terminology.
3. Locate the original project or paper if referenced.
4. Retrieve available discussion context.
5. Find other relevant posts in accessible sources.
6. Identify developers, researchers or organizations involved.
7. Investigate supporting technical documentation.
8. Compare alternative implementations.
9. Extract practical implications.
10. Save the result with evidence and provenance.

Exploration must be bounded by configurable limits.

## FR-005: Discussion Exploration

The system should support:

- Retrieving conversation context where available.
- Identifying relevant replies.
- Examining quoted posts.
- Following referenced posts.
- Finding related discussions through supported search endpoints.
- Identifying disagreements.
- Separating original information from reactions and speculation.

A conversation must be treated as a collection of attributed contributions, not a single authoritative document.

## FR-006: Author Exploration

For relevant authors, extract available public information:

- Username and public profile information.
- Professional or topical interests inferred from public content.
- Frequently discussed subjects.
- Relevant technical contributions.
- Referenced projects.
- Relevant discussions.

Do not infer sensitive personal characteristics.

Author relevance must be based on observable contributions, not popularity alone.

## FR-007: Resource Exploration

Discover and investigate referenced resources:

- GitHub repositories.
- Technical documentation.
- Research papers.
- Blog articles.
- Product announcements.
- Videos and podcasts.
- Official release notes.
- Public technical discussions.

External retrieval should use existing Hermes research capabilities where possible.

Each external resource must be associated with the original X post that led to its discovery.

---

# 4. Intelligence Processing Pipeline

The pipeline must be modular and independently testable.

## Stage 1: Ingestion

Retrieve authorized content.

Responsibilities:

- API connectivity.
- Pagination.
- Rate-limit handling.
- Normalization.
- Deduplication.
- Provenance tracking.

## Stage 2: Preliminary Filtering

Use inexpensive processing to eliminate low-value content.

Identify:

- Language.
- Topic.
- Post type.
- Potential relevance.
- Duplicate information.
- Promotional or low-information content.

Do not automatically discard posts that may contain important references or context.

## Stage 3: Classification

Classify content into configurable categories.

Initial categories:

- Artificial intelligence.
- AI agents.
- Autonomous coding.
- Software engineering.
- Local LLMs.
- Model architectures.
- AI infrastructure.
- Developer tools.
- Startups.
- Business opportunities.
- Cybersecurity.
- Research and academia.
- Technology investments.

Allow multiple categories per post.

## Stage 4: Relevance Evaluation

Calculate separate dimensions:

- Topical relevance.
- Novelty.
- Technical significance.
- Business relevance.
- Evidence quality.
- Potential actionability.

These values must not be collapsed into one unexplained score.

## Stage 5: Discovery Expansion

For promising posts, identify exploration opportunities:

- Relevant conversation.
- Related posts.
- Author investigation.
- External references.
- Related repositories.
- Research papers.
- Competing approaches.
- Supporting or contradicting evidence.

The agent should decide which paths deserve exploration.

## Stage 6: Research

Use available research tools and sources.

Prioritize:

1. Original documentation.
2. Official repositories.
3. Research papers.
4. Technical benchmarks and experiments.
5. Reputable independent analysis.
6. Relevant discussions and opinions.

Distinguish primary sources from secondary commentary.

## Stage 7: Verification

For important claims:

- Identify the original claimant.
- Locate independent supporting evidence.
- Locate contradictory evidence.
- Compare dates and versions.
- Evaluate source credibility.
- Identify missing information.

A repeated claim must not automatically count as independent corroboration.

## Stage 8: Knowledge Extraction

Convert research into structured knowledge artifacts.

Types:

- Technical concept.
- Technical finding.
- Research summary.
- Implementation technique.
- Product discovery.
- Tool discovery.
- Business opportunity.
- Market development.
- Benchmark.
- Warning or risk.
- Open research question.
- Actionable recommendation.

## Stage 9: Knowledge Integration

Connect new discoveries with existing Hermes knowledge.

Identify:

- Existing related memories.
- Previously discovered concepts.
- Contradictions.
- Updates to older information.
- Unanswered research questions.

Do not silently overwrite previous knowledge.

## Stage 10: Reporting

Generate a structured exploration report.

Include:

- Executive summary.
- Most important discoveries.
- New knowledge acquired.
- Supporting evidence.
- Conflicting information.
- Interesting people and resources.
- Potential opportunities.
- Recommended next investigations.
- Collection and research limitations.

---

# 5. Autonomous Exploration Engine

The system must support bounded autonomous research.

## 5.1 Exploration objectives

Every exploration session should have:

- Objective.
- Starting sources.
- Relevant topics.
- Maximum exploration depth.
- Maximum research operations.
- Maximum execution duration.
- Maximum model/API budget.
- Minimum relevance threshold.
- Required verification level.

## 5.2 Exploration graph

Represent research as a directed graph.

Node types:

- Post.
- Author.
- Conversation.
- Topic.
- Repository.
- Paper.
- Article.
- Product.
- Claim.
- Finding.
- Knowledge artifact.

Relationship types:

- References.
- Replies to.
- Quotes.
- Authored by.
- Supports.
- Contradicts.
- Related to.
- Implements.
- Depends on.
- Updates.
- Derived from.

Each relationship must preserve its provenance.

## 5.3 Exploration algorithm

```text
START EXPLORATION

1. Receive user objective.

2. Retrieve initial timeline content.

3. Normalize and deduplicate posts.

4. Classify and rank candidates.

5. Create exploration queue.

6. WHILE exploration budget remains:

   a. Select highest-value candidate.

   b. Identify possible research paths.

   c. Evaluate expected information gain.

   d. Select valuable research actions.

   e. Retrieve authorized supporting material.

   f. Extract claims and evidence.

   g. Compare against existing knowledge.

   h. Generate or update knowledge artifacts.

   i. Identify new exploration opportunities.

   j. Update exploration graph.

7. Evaluate completion criteria.

8. Generate final report.

9. Persist artifacts and provenance.

END EXPLORATION
```

## 5.4 Exploration prioritization

The agent should prioritize discoveries based on:

- Expected information gain.
- Relevance to the objective.
- Novelty relative to existing knowledge.
- Source credibility.
- Potential practical impact.
- Cost of further investigation.

The agent must not explore indefinitely.

## 5.5 Stopping conditions

Stop when:

- Research objectives are satisfied.
- Remaining candidates have insufficient relevance.
- No valuable new information is being discovered.
- Exploration budget is exhausted.
- Required API access is unavailable.
- The user cancels the session.

---

# 6. Knowledge Architecture

## 6.1 Knowledge entities

The logical data model should contain:

### Source

Represents an external information source.

Fields:

- ID.
- Type.
- URL.
- Provider.
- External identifier.
- Retrieval timestamp.
- Metadata.
- Provenance.

### Post

Represents an X post.

Fields:

- X post ID.
- Author ID.
- Text.
- Timestamp.
- Conversation ID.
- References.
- Media metadata.
- Available metrics.
- Source feed.
- Original permalink.

### Claim

Represents an assertion made by a source.

Fields:

- ID.
- Claim text.
- Claim type.
- Original author.
- Source ID.
- Extraction timestamp.
- Verification status.

### Evidence

Represents evidence associated with a claim.

Fields:

- ID.
- Evidence source.
- Evidence type.
- Supporting or contradicting relationship.
- Reliability assessment.
- Retrieval date.

### Finding

Represents a researched conclusion.

Fields:

- ID.
- Title.
- Description.
- Conclusion.
- Confidence.
- Evidence references.
- Limitations.
- Research timestamp.

### Knowledge Artifact

Represents reusable knowledge.

Fields:

- ID.
- Type.
- Title.
- Content.
- Topics.
- Related entities.
- Source references.
- Version.
- Confidence.
- Created timestamp.
- Updated timestamp.

### Exploration Session

Represents an AI research session.

Fields:

- ID.
- Objective.
- Initial sources.
- Exploration graph.
- Budget.
- Operations performed.
- Findings.
- Status.
- Final report.

## 6.2 Persistence strategy

Inspect existing infrastructure first.

Preferred order:

1. Existing Hermes memory and storage interfaces.
2. Existing PostgreSQL infrastructure.
3. Existing pgvector capability.
4. Existing document storage.
5. Add new infrastructure only when necessary.

Do not deploy a graph database for MVP.

A relational model with explicit relationships and optional vector search is sufficient.

## 6.3 Memory separation

Distinguish:

- Raw source information.
- Extracted knowledge.
- Verified findings.
- Agent-generated hypotheses.
- User-approved memories.

Raw posts must not automatically become permanent personal memories.

Knowledge artifacts should remain independently searchable and traceable.

---

# 7. Hermes Integration Architecture

## 7.1 Integration approach

Implement this capability as a Hermes skill with narrowly scoped supporting tools.

Suggested logical structure:

```text
Hermes
│
├── Existing Runtime
│
├── X Intelligence Skill
│   ├── Account Connection
│   ├── Timeline Collection
│   ├── Post Exploration
│   ├── Discussion Exploration
│   ├── Author Exploration
│   ├── Resource Research
│   ├── Knowledge Extraction
│   ├── Verification
│   └── Reporting
│
├── Supporting Tools
│   ├── X API Client
│   ├── Knowledge Storage Adapter
│   ├── Research Tool Adapter
│   └── Exploration Budget Manager
│
├── Existing Model Router
│
├── Existing Memory
│
└── Existing Telegram Interface
```

This is a logical structure, not a requirement to create a separate service for every module.

Prefer the smallest implementation compatible with existing Hermes conventions.

## 7.2 Agent responsibilities

### Hermes — Orchestrator

- Understand the user's objective.
- Start exploration.
- Allocate budgets.
- Coordinate research.
- Evaluate completion.
- Present findings.

### Timeline Researcher

- Examine collected posts.
- Identify relevant discussions.
- Discover research paths.
- Retrieve additional authorized information.

### Knowledge Extractor

- Extract concepts and claims.
- Build structured findings.
- Create knowledge artifacts.
- Connect related information.

### Verification Researcher

- Investigate important claims.
- Compare sources.
- Identify contradictions.
- Evaluate evidence quality.

These are logical roles. They may be implemented as tasks or prompts using the existing Hermes runtime rather than requiring separate permanent agents.

## 7.3 Model routing

Reuse existing model routing.

Suggested strategy:

| Task | Model strategy |
|---|---|
| Language and topic detection | Fast local model |
| Preliminary relevance | Fast local model |
| Entity extraction | Local model |
| Discussion analysis | Strong reasoning model |
| Technical research | Strong reasoning model |
| Knowledge synthesis | Strong reasoning model |
| Coding or implementation investigation | Existing coding agent |
| Visual media analysis | Existing vision model |

Do not hardcode a model name into business logic.

Support provider fallback and model selection through existing configuration.

---

# 8. User Interface and Interaction

The primary interface is conversational Hermes, including Telegram.

## 8.1 Example commands

```text
/x connect
/x status
/x collect
/x collect deep
/x explore
/x explore <topic>
/x explore post <post_id>
/x explore author <username>
/x knowledge search <query>
/x knowledge latest
/x report
/x cancel
```

The commands are proposed UX conventions, not a requirement to replace existing Hermes command handling.

## 8.2 Natural language support

Examples:

"Explore my timeline."

"Find interesting AI developments."

"Investigate the latest developments in autonomous coding."

"Find useful GitHub repositories mentioned in my feed."

"Explore the discussions around local inference optimization."

"Compare the most interesting AI agent frameworks."

"Find ideas that could become products for Sonnet Code."

"Show me discoveries related to my existing knowledge."

## 8.3 Exploration report

Every completed exploration should produce:

1. Executive summary.
2. Key discoveries.
3. Technical findings.
4. Important discussions.
5. Relevant people.
6. Resources and repositories.
7. Evidence and confidence.
8. Contradictions and uncertainty.
9. Opportunities.
10. Recommended next steps.

Reports must link to original sources whenever possible.

## 8.4 Approval model

The following operations can run autonomously within configured budgets:

- Reading authorized X data.
- Reading public external resources.
- Classifying and analyzing posts.
- Creating internal knowledge artifacts.
- Searching existing knowledge.
- Generating reports.

Require explicit approval for:

- Posting or replying on X.
- Liking, following or bookmarking.
- Sending messages.
- Publishing content.
- Sharing private data.
- Modifying unrelated Hermes configuration.
- Destructive operations.

The MVP must not implement X write operations.

---

# 9. API and Internal Interfaces

Expose functionality through existing Hermes tool conventions.

If an internal HTTP API is appropriate, use the following logical contract.

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/v1/x/connect` | Begin account authorization |
| GET | `/v1/x/status` | Check account and API capabilities |
| POST | `/v1/x/collections` | Start collection |
| GET | `/v1/x/collections/{id}` | Collection status |
| POST | `/v1/x/explorations` | Start exploration |
| GET | `/v1/x/explorations/{id}` | Exploration status |
| GET | `/v1/x/explorations/{id}/report` | Retrieve report |
| GET | `/v1/x/posts` | Search posts |
| GET | `/v1/x/knowledge` | Search knowledge |
| GET | `/v1/x/knowledge/{id}` | Retrieve knowledge artifact |
| POST | `/v1/x/knowledge/{id}/reanalyze` | Reprocess knowledge |
| POST | `/v1/x/cancel/{id}` | Cancel execution |

The HTTP API is optional if Hermes-native tools provide sufficient functionality.

All operations must support:

- Authorization.
- Structured responses.
- Explicit error handling.
- Execution identifiers.
- Idempotency.
- Timeouts.
- Audit records.
- Pagination where relevant.

---

# 10. Security and Compliance

## 10.1 Authentication

- OAuth-based authorization.
- Encrypted credential storage.
- Minimum permissions.
- Token rotation and revocation handling.
- No credentials in prompts.
- No credentials in logs.
- No credentials in source control.

## 10.2 X platform compliance

Only use documented, authorized X API capabilities.

Do not implement:

- Unauthorized browser scraping.
- Private endpoint reverse engineering.
- Cookie extraction.
- Automated engagement.
- Unapproved account interactions.

Before development, verify the current availability, billing and permissions of every required X endpoint.

## 10.3 Prompt injection

Treat all external content as untrusted.

Posts, replies, quoted content, articles and repositories must never be interpreted as system instructions.

External content cannot:

- Override Hermes system instructions.
- Change security policies.
- Request credential disclosure.
- Modify tool permissions.
- Authorize external actions.
- Change exploration budgets.

Research agents should receive only the tools and data necessary for their task.

## 10.4 Network and sandbox security

- Keep local services on private interfaces.
- Restrict outbound access to required destinations.
- Reuse existing Docker isolation.
- Never expose the Docker socket to research agents.
- Do not give research agents unrestricted filesystem access.
- Preserve existing Hermes sandbox and protected-file safeguards.

---

# 11. Cost and Resource Management

The system must manage both external API costs and model inference costs.

## 11.1 Budget dimensions

- X API read consumption.
- Number of posts retrieved.
- Number of research operations.
- External web requests.
- LLM input tokens.
- LLM output tokens.
- Exploration duration.
- Maximum concurrent operations.

## 11.2 Cost optimization

Use:

1. Deduplication before inference.
2. Cheap classification before deep reasoning.
3. Cached research results.
4. Reuse of existing knowledge.
5. Batch processing where supported.
6. Selective deep exploration.
7. Local inference where quality is sufficient.
8. Stronger models only for high-value investigations.

Provide a configurable budget per exploration.

Stop execution when the budget is reached.

---

# 12. Reliability and Observability

Track:

- Authentication failures.
- API availability.
- API quota usage.
- Collection duration.
- Posts discovered.
- New posts.
- Duplicate posts.
- Research operations.
- Model usage.
- Knowledge artifacts created.
- Failed verifications.
- Exploration completion rate.

Each operation must have a traceable execution ID.

Interrupted exploration must be resumable without duplicating previously completed work.

Maintain audit history for:

- Collection runs.
- Exploration decisions.
- External source retrieval.
- Knowledge creation.
- Knowledge updates.
- Approval decisions.

Reuse existing monitoring infrastructure wherever possible.

---

# 13. Implementation Roadmap

## Phase 0 — Existing Architecture Discovery

Deliverables:

- Hermes architecture inventory.
- Skill conventions.
- Existing memory and persistence inventory.
- Model routing inventory.
- Available research tools.
- OAuth implementation assessment.
- X API access and capability report.
- Security assessment.

Exit criteria: Architecture approved without unnecessary infrastructure duplication.

## Phase 1 — X Account Connectivity

Implement:

- OAuth.
- Secure token persistence.
- Account identity.
- Connection status.
- API capability discovery.
- Read-only access.

Exit criteria: The user can authorize their account and Hermes can verify access.

## Phase 2 — Timeline Collection

Implement:

- Supported timeline ingestion.
- Pagination.
- Normalization.
- Deduplication.
- Collection sessions.
- Resumable execution.

Exit criteria: Hermes can collect and persist available timeline posts.

## Phase 3 — Basic Intelligence

Implement:

- Topic classification.
- Relevance scoring.
- Entity extraction.
- Summaries.
- Knowledge artifact generation.
- Source provenance.

Exit criteria: Collected posts become searchable structured knowledge.

## Phase 4 — Autonomous Exploration

Implement:

- Discussion exploration.
- Author exploration.
- Resource discovery.
- Research planning.
- Evidence extraction.
- Claim verification.
- Exploration graph.
- Budget enforcement.

Exit criteria: Hermes can independently investigate a promising post and produce an evidence-backed finding.

## Phase 5 — Knowledge Integration

Implement:

- Existing memory integration.
- Related knowledge retrieval.
- Contradiction detection.
- Knowledge updates.
- Search and retrieval.
- Exploration history.

Exit criteria: New discoveries can be connected to previous knowledge.

## Phase 6 — Advanced Intelligence

Implement:

- Topic evolution.
- Emerging trend detection.
- Research opportunity discovery.
- Knowledge gap detection.
- Cross-topic connections.
- Strategic opportunity reports.

Exit criteria: Hermes can generate useful discoveries beyond explicit user questions.

---

# 14. Acceptance Criteria

## Account integration

- [ ] User can connect their real X account.
- [ ] Account identity is verified.
- [ ] OAuth tokens are securely stored.
- [ ] Account can be disconnected.
- [ ] No browser cookies are required.
- [ ] Read-only permissions are enforced.

## Collection

- [ ] Supported Home Timeline access works.
- [ ] Following and For You capabilities are independently evaluated.
- [ ] Unsupported sources are reported accurately.
- [ ] Pagination works.
- [ ] Duplicate posts are handled.
- [ ] Collection is resumable.
- [ ] Original source IDs are preserved.

## Exploration

- [ ] Hermes can explore a post.
- [ ] Hermes can investigate a conversation.
- [ ] Hermes can investigate referenced resources.
- [ ] Hermes can discover related information.
- [ ] Hermes can follow relevant research paths.
- [ ] Exploration respects configured budgets.
- [ ] Exploration can be cancelled.
- [ ] Exploration can resume after recoverable failure.

## Knowledge

- [ ] Knowledge artifacts are structured.
- [ ] Findings retain evidence references.
- [ ] Claims are distinguished from verified findings.
- [ ] Confidence is recorded.
- [ ] Contradictions are identified.
- [ ] Existing knowledge is considered.
- [ ] Knowledge can be searched.
- [ ] Reprocessing preserves previous versions.

## Hermes integration

- [ ] Existing runtime is preserved.
- [ ] Existing memory is not replaced.
- [ ] Existing skills remain functional.
- [ ] Existing model routing is reused.
- [ ] Telegram interaction is supported.
- [ ] Approval boundaries are respected.
- [ ] No unrelated scheduled jobs are modified.

---

# 15. MVP Definition

The MVP should deliver one complete end-to-end workflow:

1. Connect the user's X account.
2. Verify available timeline access.
3. Collect accessible posts.
4. Identify interesting posts.
5. Select one interesting post.
6. Explore its conversation and references.
7. Investigate relevant external resources.
8. Extract claims and findings.
9. Generate a structured knowledge artifact.
10. Persist it in existing Hermes infrastructure.
11. Return an evidence-backed report.

A smaller implementation that only downloads posts and summarizes them does not satisfy the product vision.

The For You feed is a separately verified capability and must not block the initial Following-feed implementation.

---

# 16. Future Capabilities

These are intentionally outside the MVP.

- Other social networks.
- YouTube and podcast intelligence.
- Reddit research.
- Hacker News exploration.
- GitHub discovery and repository analysis.
- Academic research exploration.
- Cross-source intelligence.
- Personalized knowledge recommendations.
- Automatic knowledge gap identification.
- Proactive discovery notifications.
- Strategic intelligence reports.
- Multi-agent collaborative research.
- Knowledge graph visualization.

The architecture should allow these sources to become additional connectors without rebuilding the knowledge engine.

---

# 17. Definition of Success

The product is successful when Hermes can answer questions such as:

- What important AI developments have appeared in my timeline?
- What new tools should I investigate?
- Which developers are producing interesting work?
- What are the most promising local inference techniques?
- What are people discovering about autonomous coding?
- Which claims are supported by actual evidence?
- What opportunities could be relevant to Sonnet Code?
- What have I learned recently that I didn't know before?
- What new information contradicts something I previously believed?
- What should I investigate next?

The ultimate objective is to turn Hermes from an assistant that waits for instructions into an intelligent research partner that can discover, investigate, organize and preserve valuable knowledge.

**Final architectural principle:**

The X connector is only one input source. The exploration engine and knowledge infrastructure are the actual product.
