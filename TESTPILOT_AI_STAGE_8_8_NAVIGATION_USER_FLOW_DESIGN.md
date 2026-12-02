# TestPilot AI --- Stage 8.8: Navigation and User Flow Design

**Document type:** Software design specification\
**Stage:** 8 --- UI/UX Design\
**Substage:** 8.8 --- Navigation and User Flow Design\
**Status:** Design baseline

------------------------------------------------------------------------

## 1. Purpose

Connect the information architecture and page layouts into navigable
user journeys. This document defines how users move through the
application and how the testing lifecycle is represented.

## 2. Global navigation

Primary navigation: 1. Dashboard 2. Projects 3. Applications 4. Template
Library 5. Test Runs 6. Reports 7. Settings 8. Profile

Administration navigation, subject to role: - AI Provider Settings -
Users & Roles - Audit Logs

The Template Library is global because users may browse, create, and
manage templates without first opening a project.

## 3. Project-level navigation

Within a selected project: 1. Overview 2. Application 3. Requirements 4.
Personas 5. Workflows 6. Test Configurations 7. Test Runs 8. Results 9.
Reports

The UI must keep the active project visible. A Project targets exactly
one TargetApplication.

## 4. Main user journey

``` mermaid
flowchart TD
    A[Login / Register] --> B[Dashboard]
    B --> C[Create Project]
    C --> D[Register Target Application]
    D --> E[Provide Requirements]
    E --> F[Analyze Requirements]
    F --> G[Review Personas]
    G --> H[Review and Approve Workflows]
    H --> I[Create Configuration or Apply Template]
    I --> J[Validate Configuration]
    J --> K[Start Test Run]
    K --> L[Monitor Execution]
    L --> M[Investigate Results]
    M --> N[Generate Report]
```

A user may navigate directly to authorized pages. The journey represents
the typical lifecycle, not a mandatory route lock.

## 5. Template reuse journey

``` mermaid
flowchart TD
    A[Open Template Library] --> B[Browse Built-in or Custom Templates]
    B --> C[View Template Details]
    C --> D[Select Destination Project]
    D --> E[Review Generic Settings]
    E --> F[Map or Replace App-specific Workflows]
    F --> G[Enter Destination App Details]
    G --> H[Create New Test Configuration]
    H --> I[Review and Validate]
    I --> J[Start Test Run]
```

Applying a template must not mutate the source template. It must create
a new configuration for the destination project. Application-specific
URLs, credentials, sessions, and test data must not be copied blindly.

## 6. Navigation versus lifecycle progression

Navigation answers: **Where can the user go?**

Lifecycle progression answers: **What has happened, and what is ready to
happen next?**

Example lifecycle states:

  -----------------------------------------------------------------------
  Area                                Example states
  ----------------------------------- -----------------------------------
  Application                         Not registered, registered,
                                      validation issue

  Requirements                        Not started, analyzing, review
                                      required, completed, failed

  Personas                            Not generated, generating,
                                      generated, review required

  Workflows                           Draft, validating, approval
                                      required, approved, rejected

  Configuration                       Draft, invalid, ready

  Test run                            Queued, running, completed, failed,
                                      cancelled

  Results                             Pending, available, partial,
                                      unavailable

  Report                              Not generated, generating,
                                      generated, failed
  -----------------------------------------------------------------------

Exact state names must align with backend contracts. The UI must not
invent a lifecycle state that the backend does not support.

## 7. Route definitions

Frontend route examples:

``` text
/login
/register
/dashboard

/projects
/projects/new
/projects/:projectId/overview
/projects/:projectId/application
/projects/:projectId/requirements
/projects/:projectId/personas
/projects/:projectId/workflows
/projects/:projectId/test-configurations
/projects/:projectId/test-runs
/projects/:projectId/results

/applications
/applications/:applicationId

/templates
/templates/:templateId
/templates/new
/templates/:templateId/edit

/test-runs
/test-runs/:testRunId

/reports
/reports/:reportId

/profile
/settings
/settings/ai-providers

/admin/users
/admin/audit-logs
```

Routes are illustrative frontend paths and are separate from backend API
endpoints.

## 8. Breadcrumb examples

-   `Projects > Freelancing Platform > Requirements`
-   `Projects > Freelancing Platform > Workflows`
-   `Projects > Freelancing Platform > Test Configurations`
-   `Template Library > Standard Load Testing`
-   `Test Runs > Run 1042`
-   `Reports > Run 1042 Report`

## 9. Navigation behavior and edge cases

  -----------------------------------------------------------------------
  Scenario                            Expected behavior
  ----------------------------------- -----------------------------------
  User refreshes a page               Restore the route and reload
                                      authorized data

  User opens a project URL directly   Load project if it exists and user
                                      is authorized

  User switches projects              Update project context and
                                      project-specific content

  User has no projects                Show an empty state and Create
                                      Project action if permitted

  User opens unavailable result       Show a clear not-found/unavailable
                                      state

  User lacks permission               Show access-denied state; backend
                                      also enforces authorization

  User has unsaved edits              Warn before losing changes

  User leaves live execution page     Keep the test run active

  User loses connection during        Show stale/reconnecting state; do
  execution                           not infer run failure

  User opens a report before one      Explain report availability and
  exists                              required next action
  -----------------------------------------------------------------------

## 10. Role-aware navigation

Navigation visibility should reflect permissions, but hiding a link is
not security enforcement. Every backend operation must independently
verify authorization and resource ownership/access.

## 11. Stage completion criteria

-   [ ] Global navigation is defined.
-   [ ] Project navigation is defined.
-   [ ] Template Library navigation and reuse flow are defined.
-   [ ] Main lifecycle flow is documented.
-   [ ] Lifecycle states are distinguished from routes.
-   [ ] Frontend routes are documented.
-   [ ] Breadcrumbs and edge cases are documented.
-   [ ] Role-aware navigation rules are recorded.

------------------------------------------------------------------------
