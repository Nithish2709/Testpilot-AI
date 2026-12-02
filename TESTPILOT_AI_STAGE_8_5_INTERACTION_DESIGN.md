# TestPilot AI --- Stage 8.5: Interaction Design and User Feedback

**Document type:** Software design specification\
**Stage:** 8 --- UI/UX Design\
**Substage:** 8.5 --- Interaction Design\
**Status:** Design baseline

------------------------------------------------------------------------

## 1. Purpose

Define how the interface responds to user actions, background work,
validation, errors, and state changes.

Interaction design is especially important in TestPilot AI because
requirement analysis, persona generation, workflow generation, test
execution, and report generation may take time and may fail
independently.

## 2. Interaction principles

1.  Every actionable control must have a clear result.
2.  Show immediate feedback when an action is accepted.
3.  Distinguish accepted, queued, running, completed, failed, and
    cancelled states.
4.  Do not imply that a background task has completed when it has only
    been submitted.
5.  Prevent duplicate submissions where repeated actions could create
    duplicate jobs or records.
6.  Preserve user input when validation or recoverable errors occur.
7.  Confirm destructive or irreversible actions.
8.  Provide actionable recovery information.
9.  Keep long-running operations independent of the page currently open.
10. Keep UI interaction separate from deterministic execution logic and
    AI reasoning.

## 3. Interaction state model

### 3.1 General asynchronous action

``` text
Idle
  |
  v
Submitting
  | accepted
  v
Queued
  |
  v
Running
  | success             | error
  v                     v
Completed              Failed
                          |
                          v
                    Retry / Recover
```

Cancellation may be available while queued or running, depending on the
backend job state and permission.

### 3.2 Start Testing interaction

  -----------------------------------------------------------------------
  State                               UI behavior
  ----------------------------------- -----------------------------------
  Idle                                Start Testing action enabled when
                                      configuration is valid

  Submitting                          Disable repeated submission and
                                      show progress feedback

  Queued                              Show that the backend accepted the
                                      job but execution has not
                                      necessarily begun

  Running                             Show available live status and
                                      metrics

  Failed                              Show failure reason and available
                                      recovery actions

  Completed                           Show results and report actions

  Cancelled                           Show cancellation state and any
                                      partial results retained
  -----------------------------------------------------------------------

A successful HTTP response indicating acceptance must not be presented
as completed execution. A long-running job may return an accepted
response and a job identifier.

## 4. Key interaction flows

### 4.1 Project creation

1.  User opens Create Project.
2.  User enters project information.
3.  Frontend validates required fields.
4.  Backend validates and creates the project.
5.  UI confirms creation and navigates to the project workspace.
6.  Target application registration remains a separate operation.

### 4.2 Application registration

1.  User opens the project's Application section.
2.  User provides target URL and required application details.
3.  UI explains authorization requirements.
4.  Client-side validation checks basic input format.
5.  Backend performs authoritative validation and security checks.
6.  UI displays registered application details or actionable errors.

The UI must not imply that client-side URL validation is sufficient to
prevent SSRF or unauthorized testing.

### 4.3 Requirement analysis

1.  User provides feature descriptions, roles, business rules, and
    expected behavior.
2.  User starts analysis.
3.  UI shows submission and background progress.
4.  UI displays findings, missing information, and warnings when
    available.
5.  User reviews and corrects the requirements.
6.  Incomplete requirements should be surfaced rather than silently
    invented.

### 4.4 Persona generation

1.  User requests persona generation.
2.  UI shows the generation state.
3.  Generated personas are displayed as reviewable records.
4.  User can edit or reject unsuitable personas where permitted.
5.  Personas remain behavior profiles, not execution instances.

### 4.5 Workflow generation and approval

1.  User requests workflow generation.
2.  UI displays generated workflows and validation results.
3.  User inspects steps, conditions, and expected outcomes.
4.  User edits or rejects invalid workflows.
5.  User explicitly approves workflows before execution.
6.  Workflow version is visible and preserved.

### 4.6 Apply a template

1.  User opens the Template Library.
2.  User selects a built-in or custom template.
3.  User reviews the template type, version, generic settings, and
    limitations.
4.  User selects a destination project.
5.  UI identifies destination-specific fields and incompatible workflow
    references.
6.  User supplies or confirms application-specific values and maps
    workflows where necessary.
7.  Applying the template creates a new TestConfiguration.
8.  The source template is not modified.
9.  The created configuration can be reviewed before execution.

### 4.7 Save a custom template

1.  User chooses Save as Template from an eligible configuration.
2.  UI previews which settings are reusable.
3.  Application-specific URLs, credentials, session values, and
    app-specific test data are excluded by default.
4.  User provides a name and description.
5.  Backend validates ownership and visibility permissions.
6.  UI confirms the template and its version.

### 4.8 Live execution

-   Show run-level status.
-   Show Locust/API and Playwright/browser status independently.
-   Display only metrics actually received.
-   Show events with timestamps where available.
-   Allow cancellation only when authorized and supported.
-   Leaving the page must not silently cancel the run.

### 4.9 Results investigation

-   Selecting a finding opens its detail and evidence.
-   Show expected versus actual behavior.
-   Separate observed facts from AI-suggested explanations.
-   Provide evidence references and related workflow/test-run context.
-   Do not label a hypothesis as a confirmed root cause.

### 4.10 Report generation

-   User requests report generation.
-   UI shows accepted/queued/running state as applicable.
-   On completion, show report availability and export actions.
-   On failure, show a recovery path.
-   Report content must use actual execution data.

## 5. Feedback mechanisms

  -----------------------------------------------------------------------
  Mechanism                           Use
  ----------------------------------- -----------------------------------
  Inline validation                   Invalid or missing form fields

  Toast                               Simple success/failure feedback for
                                      short actions

  Alert/banner                        Important warnings and contextual
                                      information

  Progress indicator                  Background operation with
                                      meaningful progress data

  Status badge with text              Lifecycle state

  Event stream                        Live execution events

  Confirmation dialog                 Destructive or high-impact action

  Empty state                         No projects, templates, runs, or
                                      findings yet

  Error panel                         Recoverable or blocking failure
                                      with next steps

  Skeleton/loading state              Content is being fetched
  -----------------------------------------------------------------------

## 6. Form behavior

-   Associate every input with a visible or programmatic label.
-   Identify required fields.
-   Explain accepted formats and constraints.
-   Preserve entered values after recoverable errors.
-   Put validation messages near the relevant field.
-   Do not rely only on color to show invalid input.
-   Avoid resetting the form after a failed submission.
-   Protect sensitive values and avoid echoing secrets in error
    messages.

## 7. Destructive and high-impact actions

Require confirmation or an equivalent deliberate safeguard for: -
Deleting projects, templates, or workflows. - Cancelling a running test
where partial results may be affected. - Removing credentials or
environment configuration. - Actions that may trigger load against a
target application.

Before starting a test, show a summary of the target, workload,
duration, engines, and authorization context. The backend must enforce
workload limits and authorization regardless of the UI.

## 8. Error and recovery scenarios

  -----------------------------------------------------------------------
  Scenario                            UI response
  ----------------------------------- -----------------------------------
  AI provider rate-limited            Show analysis unavailable/retrying
                                      state; preserve user input

  Requirement analysis fails          Show failure and retry/edit options

  Workflow validation fails           Highlight invalid steps and explain
                                      required correction

  Template workflow is incompatible   Ask user to map, replace, or omit
                                      it

  Target URL rejected                 Explain validation failure without
                                      exposing sensitive internal checks

  Locust worker fails                 Show API engine failure and
                                      preserve other engine
                                      status/results

  Playwright browser fails            Show browser engine failure and
                                      preserve API engine status/results

  Network connection drops            Indicate stale connection;
                                      reconnect without silently changing
                                      run state

  Report generation fails             Keep source results available and
                                      offer retry if safe
  -----------------------------------------------------------------------

## 9. Stage completion criteria

-   [ ] Key interaction flows are documented.
-   [ ] Async lifecycle states are defined.
-   [ ] Template save/apply interactions are included.
-   [ ] Feedback mechanisms are assigned.
-   [ ] Form validation rules are documented.
-   [ ] Destructive action safeguards are defined.
-   [ ] Error and recovery scenarios are documented.
-   [ ] UI does not claim backend work is complete before completion is
    confirmed.

------------------------------------------------------------------------
