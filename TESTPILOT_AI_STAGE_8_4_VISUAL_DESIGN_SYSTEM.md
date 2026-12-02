# TestPilot AI --- Stage 8.4: Visual Design System

**Document type:** Software design specification\
**Stage:** 8 --- UI/UX Design\
**Substage:** 8.4 --- Visual Design System\
**Status:** Proposed design tokens; validate during implementation

------------------------------------------------------------------------

## 1. Purpose

Define shared visual rules so TestPilot AI feels consistent while
allowing each page to use the layout best suited to its task.

The visual system includes color semantics, typography, spacing,
borders, surfaces, iconography, data visualization, and theme behavior.

## 2. Design principles

1.  Clarity over decoration.
2.  Dense technical information must remain readable.
3.  Status meaning must be consistent throughout the application.
4.  Use restrained color; reserve strong colors for meaningful states.
5.  Use typography and spacing to establish hierarchy.
6.  Provide both light and dark themes if supported by the
    implementation plan.
7.  Avoid using color alone to communicate status.
8.  Evidence, metrics, and warnings must be visually distinguishable.

## 3. Color semantics

The following are semantic roles, not final locked hex values.

  -----------------------------------------------------------------------
  Token role                          Intended meaning
  ----------------------------------- -----------------------------------
  Primary                             Main actions, selected navigation,
                                      key interactive elements

  Success                             Completed, passed, healthy

  Danger                              Failed, destructive, critical issue

  Warning                             Caution, queued, needs attention,
                                      threshold warning

  Information                         Informational status, neutral
                                      guidance

  Neutral                             Text, borders, surfaces, secondary
                                      content
  -----------------------------------------------------------------------

### Status mapping

  State                   Semantic treatment               Text/icon label
  ----------------------- -------------------------------- -----------------------
  Completed / Passed      Success                          Completed / Passed
  Failed                  Danger                           Failed
  Running                 Informational or active accent   Running
  Queued                  Neutral or warning               Queued
  Cancelled               Neutral                          Cancelled
  Warning                 Warning                          Warning
  Unknown / unavailable   Neutral                          Unknown / Unavailable

Do not use a green dot alone to mean success or a red dot alone to mean
failure. Include readable text and, where useful, an icon.

## 4. Suggested palette tokens

A starting palette may use: - Primary: blue family. - Success: green
family. - Danger: red family. - Warning: amber family. - Information:
cyan/blue family. - Neutral: slate/gray family.

Exact values must be checked for text/background contrast in both
themes. Do not assume a color passes accessibility contrast simply
because it looks readable.

Example token names:

``` css
:root {
  --color-primary: #2563eb;
  --color-success: #16a34a;
  --color-danger: #dc2626;
  --color-warning: #d97706;
  --color-info: #0891b2;

  --surface-page: #ffffff;
  --surface-panel: #f8fafc;
  --surface-elevated: #ffffff;

  --text-primary: #0f172a;
  --text-secondary: #475569;
  --border-default: #e2e8f0;
}
```

These are illustrative starting values, not an approved final palette.
Validate contrast and adjust before implementation.

## 5. Typography

Suggested type roles: - Primary UI font: Geist or a similar highly
readable sans-serif. - Technical data font: JetBrains Mono or another
monospaced font. - Headings: clear weight and restrained size
progression. - Body: readable line length and line height. - Metadata:
smaller but still accessible. - Code, request IDs, timestamps, and
endpoint paths: monospaced treatment where it improves scanning.

Do not use small typography to fit excessive information into a panel.
Prefer pagination, progressive disclosure, or a detail view.

## 6. Spacing and sizing tokens

Use a consistent spacing scale based on 4px units.

  Token        Value
  ---------- -------
  space-1        4px
  space-2        8px
  space-3       12px
  space-4       16px
  space-6       24px
  space-8       32px
  space-12      48px

Use the scale consistently for padding, gaps, and component spacing.
Avoid arbitrary one-off values unless a layout genuinely requires them.

## 7. Borders, radius, and elevation

Suggested principles: - Use subtle borders to group related content. -
Use consistent corner-radius tokens. - Use elevation sparingly for
overlays, menus, and dialogs. - Do not put every piece of content inside
a card. - Prefer page structure, whitespace, and typography over
excessive boxes.

## 8. Iconography

-   Use one consistent icon family.
-   Icons that communicate actions must have accessible names.
-   Decorative icons should not create redundant screen-reader
    announcements.
-   Do not use an icon as the only indication of a critical state.
-   Maintain consistent icon size and stroke weight.

## 9. Data visualization

Charts should answer a specific testing question.

Examples: - Response-time trend over time. - Throughput over time. -
Error rate over time. - Virtual-user ramp-up. - Failure categories. -
Distribution of latency, including percentiles.

Rules: - Label axes and units. - Include time range and data scope. -
Distinguish missing data from zero. - Avoid misleading truncated axes. -
Provide a table or textual summary for important values. - Do not show
target-application infrastructure metrics unless authorized
instrumentation supplied them. - Clearly identify whether a chart
represents TestPilot's own infrastructure or the target application.

## 10. Page-specific visual emphasis

  Page               Visual emphasis
  ------------------ ---------------------------------------------------
  Dashboard          Clear overview and next actions
  Requirements       Document readability and finding hierarchy
  Personas           Distinguishable behavior profiles
  Workflows          Nodes, edges, validation and selection
  Configuration      Form grouping and safe defaults
  Template Library   Comparison, type, version and portability
  Live Execution     Status, trends, independent engine states
  Results            Severity, observed facts and evidence
  Reports            Reading hierarchy, charts and evidence references

## 11. Light and dark themes

If both themes are supported: - Define semantic tokens rather than
hard-coding colors in individual components. - Check contrast
independently in both themes. - Preserve status meaning across themes. -
Ensure charts remain distinguishable. - Respect system preference where
appropriate and allow user preference if product settings support it.

## 12. Stage completion criteria

-   [ ] Semantic color roles are defined.
-   [ ] Status mapping is consistent.
-   [ ] Typography roles are defined.
-   [ ] Spacing scale is defined.
-   [ ] Border and elevation principles are defined.
-   [ ] Icon rules are documented.
-   [ ] Data visualization principles are documented.
-   [ ] Light/dark theme requirements are recorded.
-   [ ] Contrast is scheduled for validation before release.

------------------------------------------------------------------------
