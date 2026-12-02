# TestPilot AI --- Stage 8.6: Responsive Design and Accessibility

**Document type:** Software design specification\
**Stage:** 8 --- UI/UX Design\
**Substage:** 8.6 --- Responsive Design and Accessibility\
**Status:** Design baseline

------------------------------------------------------------------------

## 1. Purpose

Define how TestPilot AI adapts to different screen sizes and how people
with different abilities can use the interface.

Responsive design does not mean shrinking every desktop page into a
narrow column. Each page must adapt according to its task.

## 2. Responsive breakpoints

Initial CSS breakpoint guidance:

  Range              Design category
  ------------------ -----------------
  Below 640px        Mobile
  640px--1023px      Tablet
  1024px and above   Desktop

These are starting breakpoints, not fixed device definitions. Validate
layouts against actual content and supported devices.

## 3. Page-specific responsive behavior

  -----------------------------------------------------------------------
  Page              Desktop           Tablet            Mobile
  ----------------- ----------------- ----------------- -----------------
  Dashboard         Multi-region      Reduced columns   Compact overview
                    overview                            and prioritized
                                                        activity

  Project workspace Project           Collapsible       Single-column
                    navigation and    project           project sections
                    content           navigation        

  Requirements      Split-pane review Adjustable or     Sequential
                                      stacked panes     sections/tabs

  Personas          Multi-column      Two-column or     Single-column
                    gallery and       list              list/detail
                    detail                              

  Workflow editor   Full canvas and   Canvas with       Read-only or
                    side panels       collapsible       limited editing;
                                      panels            offer accessible
                                                        outline

  Test              Grouped sections  Stacked sections  Single-column
  configuration     and advanced                        form
                    options                             

  Template Library  Grid/list with    Two-column or     Search and
                    filters           list              single-column
                                                        list

  Live execution    Monitoring        Stacked engine    Essential status
                    cockpit           panels            and metrics, with
                                                        details on demand

  Results           Findings list,    Adjustable panes  Finding list then
                    detail, evidence                    dedicated detail
                    panes                               view

  Reports           Document viewer   Narrow document   Responsive
                    with navigation   layout            document reading
  -----------------------------------------------------------------------

## 4. Responsive interaction rules

-   Avoid horizontal scrolling for ordinary page content.
-   Tables may use responsive column prioritization or a dedicated
    detail view.
-   Keep critical actions reachable on touch devices.
-   Provide adequate touch target size.
-   Do not depend on hover for essential functionality.
-   Menus and dialogs must fit within the viewport.
-   Keep labels and status visible when cards collapse.
-   Avoid hiding important failure or safety warnings on mobile.
-   Preserve user context when moving from list to detail and back.

## 5. Accessibility goals

The interface should aim to conform to WCAG 2.2 Level AA, subject to
formal accessibility testing.

### 5.1 Keyboard navigation

-   All interactive controls must be reachable by keyboard.
-   Focus order must follow a logical reading and task order.
-   Focus must be visible.
-   Dialogs must manage focus correctly.
-   Escape should close dismissible overlays where appropriate.
-   Do not trap keyboard focus outside modal dialogs.
-   Provide keyboard alternatives for complex workflow-canvas
    operations.

### 5.2 Screen reader support

-   Use semantic headings, landmarks, buttons, and form controls.
-   Give icon-only buttons accessible names.
-   Associate labels, hints, and errors with inputs.
-   Announce important asynchronous state changes appropriately.
-   Do not announce rapidly changing metrics so frequently that they
    become unusable.
-   Provide text alternatives or summaries for charts.

### 5.3 Color and contrast

-   Do not use color as the only indicator of status, error, or
    selection.
-   Include text labels and/or icons.
-   Validate text and non-text contrast in light and dark themes.
-   Avoid low-contrast metadata and disabled states that become
    unreadable.

### 5.4 Text and resizing

-   Support browser zoom and text resizing.
-   Avoid clipping content at larger text sizes.
-   Use responsive line lengths and line heights.
-   Do not encode important information only in images.

### 5.5 Motion

-   Respect reduced-motion preferences.
-   Avoid unnecessary animation.
-   Do not use flashing effects.
-   Ensure progress and state changes remain understandable without
    animation.

### 5.6 Forms and errors

-   Provide programmatic labels.
-   Identify required fields.
-   Explain errors in text.
-   Associate error messages with their fields.
-   Move focus appropriately after failed submission when useful.
-   Preserve entered information after recoverable errors.

## 6. Complex interface accessibility

### Workflow canvas

A visual node-and-edge editor can be difficult for keyboard and
screen-reader users. Provide: - Keyboard-accessible node selection and
movement where feasible. - A structured workflow outline/list view. - A
properties panel that exposes selected node information. - Text
descriptions of connections and execution order. - Clear validation
errors.

### Live monitoring

-   Do not rely on rapidly updating visual charts alone.
-   Provide textual summaries for important metrics.
-   Announce meaningful state transitions rather than every metric
    sample.
-   Allow users to pause or control noisy live updates where
    appropriate.

### Charts and evidence

-   Provide a text summary or data table for key chart values.
-   Provide descriptive names for screenshots and evidence items.
-   Ensure request/response details can be navigated without a mouse.

## 7. Example responsive CSS

``` css
.template-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 1rem;
}

@media (min-width: 640px) {
  .template-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (min-width: 1024px) {
  .template-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
```

This is an illustrative pattern. Each page may need a different
responsive strategy.

## 8. Validation checklist

-   [ ] Test at mobile, tablet, and desktop widths.
-   [ ] Test keyboard-only navigation.
-   [ ] Test visible focus indicators.
-   [ ] Test screen-reader labels and announcements.
-   [ ] Test contrast in each supported theme.
-   [ ] Test browser zoom and text resizing.
-   [ ] Test reduced-motion preference.
-   [ ] Test forms and validation errors.
-   [ ] Test workflow editor's non-canvas alternative.
-   [ ] Test live status without relying on color or animation.
-   [ ] Test touch interactions and dialogs on mobile.

## 9. Stage completion criteria

Responsive and accessibility behavior is documented for each major page,
with complex interactions receiving specific alternatives and validation
tasks.

------------------------------------------------------------------------
