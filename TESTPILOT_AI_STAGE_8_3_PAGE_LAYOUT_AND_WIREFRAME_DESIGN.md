# TestPilot AI --- Stage 8.3: Page Layout and Wireframe Design

**Document type:** Software design specification\
**Stage:** 8 --- UI/UX Design\
**Substage:** 8.3 --- Page Layout and Wireframe Design\
**Status:** Conceptual layout baseline

------------------------------------------------------------------------

## 1. Purpose

Define the structural layout of major TestPilot AI pages before detailed
visual styling and implementation.

**Core decision:** One application shell and one consistent design
language, but page-specific layouts. Do not force every page into a
generic SaaS dashboard made of a sidebar, KPI cards, and charts.

## 2. Layout architecture

``` text
TestPilot AI
├── Application Shell
│   ├── Authentication boundary
│   ├── Global navigation
│   ├── Project context switcher
│   ├── Notifications
│   └── User menu
└── Page-specific layouts
    ├── Dashboard overview
    ├── Project workspace
    ├── Split-pane review
    ├── Persona gallery
    ├── Workflow canvas editor
    ├── Guided configuration
    ├── Template library
    ├── Monitoring cockpit
    ├── Investigation workspace
    └── Document/report viewer
```

The application shell provides consistent navigation. The page layout is
selected according to the task being performed.

## 3. Global application shell

### Structure

-   Left global navigation on desktop.
-   Top bar for active project context, search where useful,
    notifications, and user menu.
-   Main content region.
-   Responsive navigation drawer or compact navigation on smaller
    screens.

The shell should not consume excessive space on pages that require a
wide canvas or detailed evidence.

## 4. Page-specific layout patterns

### 4.1 Dashboard --- overview layout

Purpose: Give users a concise view of their projects and recent
activity.

Suggested regions: - Welcome/context header. - Recent projects. - Recent
test runs and their statuses. - Important notifications or failed
runs. - Quick actions such as Create Project and Open Template Library.

Avoid treating every metric as a large KPI card. Show only information
that helps the user decide what to do next.

### 4.2 Project workspace --- project-centric layout

Purpose: Keep all information for one project together.

Suggested regions: - Project identity and associated target
application. - Project navigation. - Project readiness/lifecycle
summary. - Main section content. - Contextual actions appropriate to the
selected section.

The selected project must be obvious. A Project targets exactly one
TargetApplication.

### 4.3 Requirements --- split-pane review layout

Suggested structure: - Left pane: requirement document, feature list,
role/business-rule structure. - Right pane: AI analysis findings,
missing information, warnings, and review controls. - Top area: analysis
state, version, and actions.

On narrow screens, panes become sequential sections or tabs. AI findings
must not visually imply certainty where information is incomplete.

### 4.4 Persona management --- gallery/profile layout

Suggested structure: - Persona gallery/list. - Persona detail panel or
dedicated detail page. - Role, goals, behavior characteristics, and
associated workflows. - Edit/review actions.

Personas describe behavior profiles. They are not the same as the
virtual-user execution instances.

### 4.5 Workflow editor --- canvas layout

Suggested structure: - Left component/action palette. - Center workflow
canvas with nodes and connections. - Right properties/validation
panel. - Top toolbar for workflow name, version, validation, save, and
approval.

The workflow canvas is a specialized editor. It should not be replaced
by generic dashboard cards. Provide a usable fallback list/outline view
where a canvas is difficult to operate.

Generated workflows require review and approval before execution.

### 4.6 Test configuration --- guided configuration layout

Suggested sections: 1. Template selection or start from scratch. 2.
Workload and virtual-user allocation. 3. Duration and ramp-up. 4. Engine
selection (Locust and selected Playwright workflows). 5. Thresholds,
timeouts, retries, and supported options. 6. Application-specific
details and workflow mapping. 7. Validation and execution preview.

Use progressive disclosure for advanced settings. Explain the difference
between API-level virtual users and real browser sessions.

### 4.7 Template Library --- browse-and-compare layout

Suggested structure: - Page header and Create Template action. - Search
and filters. - Built-in Templates section. - My Templates section. -
Template cards or compact rows. - Template detail view with
configuration summary, version, portability notes, and Apply action.

A template must clearly distinguish reusable generic settings from
destination-application-specific details.

### 4.8 Live execution --- monitoring cockpit

Suggested structure: - Run identity and lifecycle state. - Overall
progress where a reliable progress measure exists. - Locust/API
execution panel. - Playwright/browser execution panel. - Current
workload and key performance metrics. - Event/log stream. - Stop/cancel
action with confirmation and permission checks.

The two engines must have independent statuses. A failure in one engine
must not automatically hide or erase results from the other. Do not
fabricate progress percentages when the backend cannot provide them.

### 4.9 Results --- investigation workspace

Suggested structure: - Left: findings/failure list with filters and
severity. - Center: selected finding summary and observed behavior. -
Right or lower panel: evidence such as request/response, logs,
screenshots, timestamps, and related workflow. - AI explanation shown
separately and labeled as a hypothesis when unverified.

The layout should help users move from a finding to the evidence
supporting it.

### 4.10 Reports --- document-centric layout

Suggested structure: - Report title, project, test-run reference,
generated time, and export actions. - Table of contents or section
navigation. - Executive summary. - Functional, performance, and
concurrency results. - Evidence and recommendations. - Limitations and
missing data.

Reports must use actual execution metrics and evidence. Missing metrics
must be identified as unavailable rather than invented.

## 5. Wireframe-level page sketches

### Requirements review

``` text
+--------------------------------------------------------------+
| Project / Requirements              Analysis status | Review |
+--------------------------+-----------------------------------+
| Requirement document    | AI analysis findings              |
|                          |                                   |
| - Feature A              | - Confirmed requirement            |
| - Feature B              | - Missing expected behavior       |
| - User roles             | - Questions / warnings             |
| - Business rules         | - Evidence / source references     |
|                          |                                   |
+--------------------------+-----------------------------------+
```

### Workflow editor

``` text
+--------------------------------------------------------------+
| Workflow name | Version | Validate | Save | Approve          |
+---------------+------------------------------+---------------+
| Action palette|       Workflow canvas        | Properties    |
|               |                              |               |
| Login         | [Start] -> [Login] -> [Browse]| Selected node |
| Navigate      |                    -> [Apply]| Inputs        |
| Submit form   |                              | Assertions    |
| Assert        |                              | Validation    |
+---------------+------------------------------+---------------+
```

### Live execution

``` text
+--------------------------------------------------------------+
| Run 1042                         RUNNING       Cancel         |
+--------------------------------------------------------------+
| Overall run state / elapsed time / configured workload       |
+------------------------------+-------------------------------+
| API / Locust                 | Browser / Playwright           |
| Status, users, requests      | Status, selected sessions      |
| Latency, throughput, errors  | Workflow status, screenshots   |
+------------------------------+-------------------------------+
| Events / Logs / Warnings                                     |
+--------------------------------------------------------------+
```

### Results investigation

``` text
+--------------------------------------------------------------+
| Test Run 1042 / Results                                      |
+----------------------+----------------------+----------------+
| Findings             | Finding details      | Evidence       |
| - Payment 500        | Observed behavior    | Request        |
| - Duplicate hire     | Expected vs actual   | Response       |
| - Slow endpoint      | Impact / scope       | Logs           |
|                      | AI hypothesis        | Screenshot     |
+----------------------+----------------------+----------------+
```

## 6. Layout behavior rules

-   Use a page-specific layout rather than repeating one generic
    pattern.
-   Keep primary actions near the context in which they apply.
-   Preserve the user's project context while navigating within a
    project.
-   Use split panes only when comparing related information is useful.
-   Use tables for dense structured records; use cards for items that
    benefit from scanning and comparison.
-   Use a canvas only for tasks that genuinely involve spatial
    relationships or connected steps.
-   Provide a keyboard-accessible alternative to complex canvas
    interactions.
-   Keep destructive actions visually distinct and confirm them.
-   Do not hide critical warnings in tooltips or hover-only content.

## 7. Stage completion criteria

-   [ ] Application shell is defined.
-   [ ] Major pages have page-specific layout patterns.
-   [ ] Workflow editor has a dedicated canvas layout.
-   [ ] Live execution separates Locust and Playwright status.
-   [ ] Results layout prioritizes evidence.
-   [ ] Template Library layout supports browsing and reuse.
-   [ ] Responsive layout changes are considered.

------------------------------------------------------------------------
