# 6-File Clean-Room Specification Schemas

Generate the 6 root files in **Layer 1 → Layer 2 → Layer 3** order using the exact schemas below. Populate every section with concrete facts extracted in Phase 1—never leave placeholders or generic templates.

---

## Single-Source Ownership Matrix (No Spider-Web Duplication)

Each file owns one domain and references upstream layers in one direction only:

| Order | Layer | File | Owns (Single Source of Truth) | Reads From | Must Not Duplicate |
| :---: | :--- | :--- | :--- | :--- | :--- |
| **1** | Spec | **`prd.md`** | Features, routes, user flows, acceptance criteria, roadmap | Live Audit (1.1, 1.2) | CSS tokens, folder trees, build checklist |
| **2** | Spec | **`design.md`** | CSS tokens, typography, component specs, breakpoints, brand layer | Live Audit (1.3) | Route logic, TypeScript types, build steps |
| **3** | System | **`architecture.md`** | Stack, folder tree, module registry schema, workers, layouts | `prd.md` + Audit (1.4) | Full feature prose, color hex values |
| **4** | System | **`rules.md`** | Code standards, privacy boundary, token enforcement, agent loop | `architecture.md`, `design.md` | Full token lists, full route catalogs |
| **5** | Build | **`tasks.md`** | Phased `[ ]`/`[/]`/`[x]` checklist + verification criteria | Layers 1 & 2 | Long architectural prose, raw CSS dumps |
| **6** | Build | **`memory.md`** | Audit snapshot, ADRs, quirks, unverified gaps, handoff state | Audit + Layers 1–3 | Full task list, duplicate specs |

---

## Layer 1: Source Specification Contracts

### 1. `prd.md` — Product Requirements

- **Product Vision & Parity Baseline:** Exact scope of the 1:1 clean-room replica of `<TARGET_URL>` and its core value proposition (speed, offline/local capability, UX clarity).
- **Complete Feature Matrix:** Every global capability (search, `Cmd+K`/`Ctrl+K` command palette, filtering, sorting, favorites, recents, clipboard/file I/O, shareable URL state, keyboard navigation, responsive behavior).
- **Exhaustive Feature & Route Catalog:** Complete, categorized inventory of **every single page, tool, or interactive widget** from Phase 1—grouped by category with URL slug, inputs, processing/state behavior, options/toggles, outputs, and edge cases.
- **User Flows & Acceptance Criteria:** Step-by-step flows for discovering a feature, interacting with inputs, handling invalid/large payloads, and exporting or saving results.
- **Improvisation & Extension Roadmap (Post-Clone):** Dedicated extension points for custom branding, new modules, chained workflows, or post-baseline features once 1:1 QA passes.

### 2. `design.md` — UI/UX Direction & Tokens

- **Aesthetic Philosophy & Visual Audit Summary:** Breakdown of visual style, information density, contrast, and layout rhythm extracted from `<TARGET_URL>`.
- **Design Tokens Specification:** Copy-ready CSS custom properties / Tailwind config covering light & dark colors (surfaces, text, accents, semantics, borders), typography scale, spacing scale, border widths, border radii, shadows, and z-index layers. Flag near-duplicate extracted values (e.g., `#1a1a1a` vs `#1b1b1b`, `15px` vs `16px`) under an **Open Token Questions** note for user resolution instead of publishing conflicting duplicate tokens.
- **Component & Anatomy Blueprints:** Concrete structural specs for Navbar, Sidebar, Search Bar, Command Palette, Filter Bar, Cards, Workspace Header, Input/Output Panes, Action Toolbars, Badges, Toasts, and Empty/Error States.
- **Responsive & Interaction Matrix:** Exact grid column counts at `1440px`, `768px`, and `390px`; mobile drawer behavior; hover/focus/active transitions; and loading skeleton rules.
- **Rebranding Layer:** Explicit mapping of the CSS variables governing brand identity (primary accent, logo, display font, corner radius, shadow style) so the entire application can be reskinned cleanly.

---

## Layer 2: System & Engineering Blueprint

### 3. `architecture.md` — Project Architecture

- **Tech Stack & Dependencies:** Exact framework, styling engine, icon pack, rich editor/syntax highlighter, and lightweight packages required to replicate all features in `prd.md`.
- **Directory & File Tree:** Complete, modular folder hierarchy engineered for scale without code bloat.
- **Declarative Module / Route Registry Pattern:** Exact TypeScript schema (`ModuleMetadata`, `Category`, lazy-loaded component entry) so every route/feature self-registers into navigation, search index, sidebar, sitemap, and router automatically.
- **Execution & Performance Layer:** Code-splitting/lazy-loading strategy, Web Worker offloading for heavy client-side tasks, client persistence schema (`localStorage`/`IndexedDB`), offline PWA/caching setup, and bundle-size budgets.
- **Workspace Archetypes:** Reusable layout templates (e.g., `SplitPaneLayout`, `DashboardLayout`, `PlaygroundLayout`, `InspectorLayout`) that eliminate duplicated UI boilerplate.

### 4. `rules.md` — Engineering Rules & Boundaries

- **Strict Engineering Standards:** TypeScript strictness, naming conventions, file/component modularity limits, and pure-function isolation (all processing logic in testable `/lib/*.ts` modules decoupled from UI components).
- **Privacy & Network Boundary Enforcement:** Hard rules documenting which features must execute 100% browser-locally with zero external uploads, explicitly isolating any feature that requires network calls.
- **Design Token Enforcement:** Zero hardcoded hex values or arbitrary pixel spacing—every component must consume semantic tokens defined in `design.md`.
- **Anti-Shortcut & Quality Rules:** Zero mock/placeholder implementations; every module must handle real edge cases, malformed input errors, empty states, sample data loading, and accessibility (ARIA labels, focus rings, keyboard navigation).
- **Agent Execution Discipline:** Mandatory loop for every future coding session—read `memory.md` and `tasks.md` first, implement one verified slice at a time, run typecheck/lint/build/tests, then update `tasks.md` and `memory.md`.

---

## Layer 3: Execution Plan & Living Context

### 5. `tasks.md` — Tasks & Progress

- **Execution Status Legend:** `[ ]` Pending | `[/]` In Progress | `[x]` Completed & Verified.
- **Phased, Granular Build Plan:**
  - **Phase 0:** Project scaffolding, tooling, linter, test runner, and CI/build checks.
  - **Phase 1:** Design system tokens (`design.md`), reusable UI primitives, and responsive app shell (Header, Sidebar, Footer, Command Palette).
  - **Phase 2:** Module Registry architecture, main directory/landing page, instant search, category filtering, and favorites/recents.
  - **Phase 3:** Reusable Workspace archetypes + batched implementation of **100% of audited features/routes** (enumerated explicitly by category and individual item—no grouping shortcuts).
  - **Phase 4:** Visual & functional 1:1 parity QA against `<TARGET_URL>` (desktop + mobile viewport checks, network audit, Lighthouse/offline checks).
  - **Phase 5:** Post-clone customization & improvisation slot (ready for user branding and feature extensions).
- **Verification Criteria:** Every milestone must end with a concrete **Verification Criteria** line.

### 6. `memory.md` — Project Context & ADRs

- **Audit Snapshot Metadata:** Audited URL (`<TARGET_URL>`), audit date, total routes/features cataloged, and any assets requiring fallback inspection.
- **Architecture Decision Records (ADRs):** Key technical decisions made and their rationale (e.g., library and workspace template choices).
- **Discovered Site Quirks & Edge Cases:** Non-obvious UX details, keyboard behaviors, styling nuances, near-duplicate token candidates requiring confirmation, or browser limitations uncovered during Phase 1.
- **Unverified Audit Gaps (`## Unverified Audit Gaps`):** Exact section listing any dynamic or gated elements that could not be inspected live, paired with the exact DevTools command to retrieve them.
- **Living State & Session Handoff Protocol:** Current phase, active blockers, verified dependencies, and exact instructions to resume seamlessly in a fresh AI session.
