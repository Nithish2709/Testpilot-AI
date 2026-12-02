# TestPilot AI --- Stage 8.7: UI Component Design

**Document type:** Software design specification\
**Stage:** 8 --- UI/UX Design\
**Substage:** 8.7 --- UI Component Design\
**Status:** Component inventory and responsibility baseline

------------------------------------------------------------------------

## 1. Purpose

Define the reusable UI building blocks for TestPilot AI.

**Guiding principle:** Reusable components, page-specific layouts. Reuse
components when their behavior and purpose are shared; do not force
complex pages into the same composition.

## 2. Component architecture

Suggested frontend organization:

``` text
src/
├── components/
│   ├── ui/
│   │   ├── Button
│   │   ├── Input
│   │   ├── Select
│   │   ├── Dialog
│   │   ├── Badge
│   │   ├── Tabs
│   │   └── Tooltip
│   ├── navigation/
│   │   ├── GlobalSidebar
│   │   ├── ProjectNavigation
│   │   ├── Breadcrumbs
│   │   └── ProjectSwitcher
│   ├── projects/
│   │   ├── ProjectSummary
│   │   └── ApplicationSummary
│   ├── requirements/
│   │   ├── RequirementItem
│   │   ├── AnalysisFinding
│   │   └── RequirementReviewPanel
│   ├── personas/
│   │   ├── PersonaCard
│   │   └── PersonaDetail
│   ├── workflows/
│   │   ├── WorkflowNode
│   │   ├── WorkflowCanvas
│   │   ├── WorkflowOutline
│   │   └── WorkflowProperties
│   ├── testing/
│   │   ├── TestConfigForm
│   │   ├── TestTemplateCard
│   │   ├── TemplateApplyDialog
│   │   └── ExecutionStatus
│   ├── monitoring/
│   │   ├── EngineStatusPanel
│   │   ├── MetricsPanel
│   │   └── EventLog
│   └── results/
│       ├── FailureList
│       ├── FindingDetail
│       └── EvidenceViewer
└── pages/
    ├── Dashboard
    ├── ProjectWorkspace
    ├── TemplateLibrary
    ├── WorkflowEditor
    ├── ExecutionMonitor
    └── ResultsWorkspace
```

This is a suggested organization, not a mandatory folder structure.
Final names should match the repository conventions.

## 3. Component categories

### 3.1 Basic UI components

  Component            Responsibility
  -------------------- ------------------------------------------
  Button               Trigger a clearly defined user action
  Input                Collect text or numeric input
  Select               Choose from supported options
  Checkbox / Radio     Collect boolean or single-choice input
  Dialog               Present focused confirmation or form
  Badge                Display compact status/category text
  Tabs                 Switch between related views
  Tooltip              Provide supplementary explanation
  Toast                Provide short-lived feedback
  Alert                Display important contextual information
  Progress indicator   Show known progress or activity
  Empty state          Explain missing content and next action

### 3.2 Navigation components

  Component            Responsibility
  -------------------- ------------------------------------
  GlobalSidebar        Global product navigation
  ProjectNavigation    Sections within the active project
  Breadcrumbs          Show current hierarchy
  ProjectSwitcher      Change active project context
  UserMenu             Profile and account actions
  NotificationCenter   Show relevant notifications

### 3.3 Data display components

  Component     Responsibility
  ------------- --------------------------------------
  DataTable     Display structured records
  MetricPanel   Display a labeled metric and value
  ChartPanel    Display a chart with units and scope
  Timeline      Display ordered events
  EventLog      Display execution events
  Pagination    Navigate large result sets
  FilterBar     Filter and sort records

### 3.4 TestPilot-specific components

  -----------------------------------------------------------------------
  Component                           Responsibility
  ----------------------------------- -----------------------------------
  ProjectSummary                      Show project identity and state

  ApplicationSummary                  Show associated target application

  RequirementItem                     Show a requirement and its review
                                      state

  AnalysisFinding                     Show an analysis result with
                                      evidence/source context

  PersonaCard                         Summarize a behavior profile

  WorkflowNode                        Represent one workflow action or
                                      assertion

  WorkflowCanvas                      Edit connected workflow steps

  WorkflowOutline                     Accessible structured alternative
                                      to canvas

  TestConfigForm                      Collect test settings

  TestTemplateCard                    Summarize a reusable template

  TemplateApplyDialog                 Select destination project and map
                                      app-specific details

  ExecutionStatus                     Show run lifecycle state

  EngineStatusPanel                   Show Locust or Playwright state
                                      independently

  MetricsPanel                        Show execution metrics

  FailureList                         Browse findings

  FindingDetail                       Explain observed
                                      expected-versus-actual behavior

  EvidenceViewer                      Display logs, requests, responses,
                                      screenshots, and related evidence

  ReportViewer                        Present report content
  -----------------------------------------------------------------------

## 4. Component responsibility boundaries

A UI component should display information and handle local presentation
interactions. It should not independently implement backend business
rules or execute testing engines.

Examples: - `TestTemplateCard` displays template metadata and exposes an
Apply action. - A page/container coordinates destination selection and
calls the API. - Backend services validate permissions and create the
new configuration. - Test Orchestration schedules the run. - Locust and
Playwright execute workloads.

Similarly: - `ExecutionStatus` displays backend lifecycle state. - It
does not decide whether a run is actually completed. - `EvidenceViewer`
displays stored evidence. - It does not invent missing evidence.

## 5. Component contracts (illustrative)

### Button

Possible props: - `variant`: primary, secondary, danger, ghost. -
`size`: small, medium, large. - `disabled`: boolean. - `loading`:
boolean. - `onClick`: action callback. - `children`: button content.

### StatusBadge

Possible props: - `status`: queued, running, completed, failed,
cancelled, warning, unknown. - `label`: visible status text. - `icon`:
optional semantic icon.

### TestTemplateCard

Possible props: - `template`: template summary. - `sourceType`: built-in
or custom. - `version`: template version. - `onView`: open details. -
`onApply`: begin apply flow. - `permissions`: actions currently
permitted.

### EngineStatusPanel

Possible props: - `engine`: Locust/API or Playwright/browser. -
`status`: backend-reported engine state. - `metrics`: available engine
metrics. - `lastUpdatedAt`: timestamp where available. - `errorSummary`:
safe error summary where applicable.

### FindingDetail

Possible props: - `finding`: structured finding. - `expectedBehavior`:
expected result. - `observedBehavior`: observed result. - `evidence`:
linked evidence records. - `aiHypothesis`: optional, explicitly labeled
analysis.

Props are illustrative. Final types must follow the Stage 7 API schemas.

## 6. Reuse guidelines

-   Reuse a component when purpose, behavior, and accessibility
    requirements are shared.
-   Use variants for small differences; do not create a variant for
    every page-specific layout.
-   Keep domain-specific components in feature folders.
-   Keep generic controls in the shared UI folder.
-   Avoid giant components that own unrelated state and business
    behavior.
-   Keep API calls and orchestration in appropriate
    page/container/service layers.
-   Ensure shared components support loading, empty, error, disabled,
    and focus states where relevant.

## 7. Accessibility requirements for components

-   Keyboard operation.
-   Visible focus.
-   Programmatic labels.
-   Semantic roles.
-   Accessible names for icon-only actions.
-   Text-based status labels.
-   Dialog focus management.
-   Error association for form controls.
-   Accessible alternatives for canvas and chart content.

## 8. Stage completion criteria

-   [ ] Component categories are defined.
-   [ ] TestPilot-specific component inventory is defined.
-   [ ] Component responsibilities are separated from backend logic.
-   [ ] Suggested component hierarchy is documented.
-   [ ] Example props/contracts are documented.
-   [ ] Reuse and accessibility rules are documented.

------------------------------------------------------------------------
