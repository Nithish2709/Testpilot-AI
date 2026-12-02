# TestPilot AI --- Stage 8.2: Information Architecture

**Document type:** Software design specification\
**Stage:** 8 --- UI/UX Design\
**Substage:** 8.2 --- Information Architecture\
**Status:** Design baseline

------------------------------------------------------------------------

## 1. Purpose

Define how TestPilot AI information and features are grouped, named, and
connected. This document defines the navigation hierarchy and
information structure, not the final visual styling of each page.

## 2. Information architecture principles

1.  Separate global platform navigation from project-specific
    navigation.
2.  Keep project creation separate from target application registration.
3.  Keep the project workspace focused on one selected project.
4.  Treat the Template Library as a global capability because templates
    can be browsed and managed independently of a project.
5.  Keep test runs and reports discoverable from both global navigation
    and relevant project contexts.
6.  Show only navigation items permitted by the user's role.
7.  Do not use navigation visibility as a substitute for backend
    authorization.

## 3. Global application structure

### 3.1 Primary navigation

  -----------------------------------------------------------------------
  Navigation item                     Purpose
  ----------------------------------- -----------------------------------
  Dashboard                           Cross-project overview and recent
                                      activity

  Projects                            Browse, create, and select projects

  Applications                        Browse registered target
                                      applications where permitted

  Template Library                    Browse built-in templates and
                                      manage custom templates

  Test Runs                           Browse test executions across
                                      authorized projects

  Reports                             Browse available reports

  Settings                            User and application preferences

  Profile                             Account information
  -----------------------------------------------------------------------

### 3.2 Administration navigation

Visible only to appropriately authorized platform administrators:

-   AI Provider Settings
-   Users & Roles
-   Audit Logs
-   Platform/operational settings, if exposed in the product UI

Administrative items should not be shown to ordinary project users
unless explicitly granted.

## 4. Project workspace structure

A Project targets exactly one TargetApplication. A TargetApplication may
be associated with multiple Projects. The project workspace must
therefore clearly identify the active project and its associated target
application.

  -----------------------------------------------------------------------
  Project section                     Main content
  ----------------------------------- -----------------------------------
  Overview                            Project summary, readiness, recent
                                      runs, key activity

  Application                         Target application details, URL,
                                      authorization context, environment
                                      information

  Requirements                        Feature descriptions, expected
                                      behavior, analysis findings,
                                      missing information

  Personas                            Generated user behavior profiles
                                      and review actions

  Workflows                           Workflow list, versions, editor,
                                      approval state

  Test Configurations                 Saved configurations and
                                      configuration creation

  Test Runs                           Runs belonging to the project

  Results                             Processed findings, metrics,
                                      evidence and comparisons where
                                      supported

  Reports                             Reports generated for the project
  -----------------------------------------------------------------------

## 5. Template Library information structure

The Template Library is a global destination.

### Main sections

-   All Templates
-   Built-in Templates
-   My Templates
-   Template Details
-   Create Template
-   Edit Template

### Proposed built-in template categories

  -----------------------------------------------------------------------
  Template                            Purpose
  ----------------------------------- -----------------------------------
  Smoke Testing                       Quickly validate selected critical
                                      workflows

  Standard Load Testing               Evaluate expected or normal traffic

  Stress Testing                      Increase workload to explore system
                                      limits

  Spike Testing                       Evaluate sudden workload increases

  Endurance Testing                   Sustain workload to observe
                                      long-running degradation

  Browser Workflow Testing            Validate selected user journeys
                                      using Playwright
  -----------------------------------------------------------------------

These are starting configurations. Users must review and adapt them
before execution.

### Custom template actions

-   Create from a supported generic configuration.
-   View details and version.
-   Apply to a selected project.
-   Edit or duplicate, subject to ownership and permissions.
-   Delete, subject to retention and reference rules.

## 6. Template portability rules

### Reusable generic settings

Examples: - Virtual-user count. - Test duration. - Ramp-up strategy. -
Execution engine preference. - Performance thresholds. - Retry and
timeout settings. - Generic workload distribution settings, where
supported.

### Application-specific settings

Examples: - Target URL and environment. - Authentication credentials and
session data. - Application-specific workflows and selectors. -
Application-specific test data and business rules. -
Application-specific API routes and identifiers.

Application-specific data must not be copied blindly from one
application to another.

Applying a template must: 1. Require the destination project/application
context. 2. Create a new TestConfiguration rather than mutating the
template. 3. Leave destination application details to the destination
project or explicit user input. 4. Detect workflow references that do
not belong to the destination application. 5. Ask the user to map,
replace, or omit incompatible workflows. 6. Preserve the template
version used as the source for the new configuration. 7. Preserve an
immutable configuration snapshot for each TestRun.

The exact persistence model and API contract must be reconciled with the
existing Stage 5 schema and Stage 7 API design before implementation.

## 7. Proposed route hierarchy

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

These are frontend routes, not backend API endpoints. Route names may be
adjusted to match the final routing implementation, but the information
hierarchy should remain clear.

## 8. Navigation hierarchy diagram

``` mermaid
flowchart TD
    A[TestPilot AI] --> B[Global Navigation]
    B --> C[Dashboard]
    B --> D[Projects]
    B --> E[Applications]
    B --> F[Template Library]
    B --> G[Test Runs]
    B --> H[Reports]
    B --> I[Settings]
    D --> J[Project Workspace]
    J --> K[Overview]
    J --> L[Application]
    J --> M[Requirements]
    J --> N[Personas]
    J --> O[Workflows]
    J --> P[Test Configurations]
    J --> Q[Test Runs]
    J --> R[Results]
    J --> S[Reports]
    F --> T[Built-in Templates]
    F --> U[My Templates]
    F --> V[Template Details]
```

## 9. Role-aware visibility

  -----------------------------------------------------------------------------------------
  Area                              Developer /       Viewer            Platform
                                    Project Owner                       Administrator
  --------------------------------- ----------------- ----------------- -------------------
  Dashboard                         Authorized        Read-only data    Platform overview
                                    project data                        as permitted

  Projects                          Create/manage     View permitted    Administrative
                                    within            projects          access as defined
                                    permissions                         

  Application                       Manage permitted  View              Manage as
                                    application                         authorized
                                    context                             

  Requirements/personas/workflows   Review and modify View              Access for support
                                    if permitted                        if permitted

  Test configuration                Create/manage if  View              Access as
                                    permitted                           authorized

  Start/cancel test                 Permission        No by default     Permission/policy
                                    required                            required

  Results/reports                   View              View              View as authorized

  Template Library                  Browse/apply;     Browse/apply only Manage built-in
                                    manage owned      if granted        templates
                                    templates                           

  Users and audit logs              No by default     No                Admin-only
  -----------------------------------------------------------------------------------------

Final permission names and policies belong to the authorization design.

## 10. Breadcrumb behavior

Examples: - `Projects > Freelancing Platform > Workflows` -
`Projects > Freelancing Platform > Test Configurations` -
`Template Library > Standard Load Testing` - `Test Runs > Run 1042` -
`Reports > Run 1042 Report`

Breadcrumbs should identify the user's current context and provide
navigation to valid parent pages.

## 11. Stage completion criteria

-   [ ] Global navigation is defined.
-   [ ] Project workspace sections are defined.
-   [ ] Template Library is included globally.
-   [ ] Template portability rules are documented.
-   [ ] Route hierarchy is documented.
-   [ ] Role-aware visibility is outlined.
-   [ ] Breadcrumb behavior is defined.

------------------------------------------------------------------------
