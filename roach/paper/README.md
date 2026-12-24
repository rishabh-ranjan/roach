# roach.paper

A figure design system for papers, plus save helpers for figures, diagrams and
tables. Call `paper.apply()` before creating matplotlib figures.

- **Fonts**: Inter (vendored in [`roach/fonts/`](../fonts/), pinned so output
  is identical on any machine); STIX math; TrueType embedding.
- **Type scale** (print points): `LABEL_SIZE`/`TITLE_SIZE`/`LEGEND_SIZE` 7,
  `TICK_SIZE` 6, `FINE_SIZE` 5 (never data). Emphasis via weight and darkness,
  not size.
- **Palette**: `PRIMARY` / `OURS` (`CARDINAL_RED` `#8C1515`), `ACCENT`
  (`PALO_ALTO` `#175E54`), `NEUTRAL` (`COOL_GREY` `#53565A`), `AXIS_GREY`
  `#686B6E`, `BLACK` `#1A1A1A`, `WHITE`. Cardinal red is reserved for the
  paper's own method, whatever it is named: use `paper.PRIMARY` / `paper.OURS`
  for its curves, markers and text, and the same hex for its name in LaTeX.
  Every other method gets one fixed muted color, reused identically across
  figures. `shades(hex)` generates OKLCh tints (`base`, `light`, `pale`,
  `soft`), and `contrast(a, b)` computes WCAG contrast.
- **Chrome**: no top/right spines, no legend frames, 0.6 pt axes, 0.5 pt grid,
  1 pt data lines.
- **True-size saving**: generate each figure at its `\includegraphics` slot
  width so LaTeX applies no rescaling and point sizes render at true size.
  `save_at_width(fig, path, width_in)` pins the width and crops only
  vertically; for content that spans the full slot (e.g. an outside legend),
  `fit_to_width(fig, width_in, pad)` then `save_fig(fig, path, pad)`.
  `LINEWIDTH_IN = 5.5` is `\linewidth` for NeurIPS/ICLR.
- **Diagrams**: `html_to_pdf(src, path, canvas_w, canvas_h, width_in)` exports
  an HTML/SVG canvas to a true-size PDF with vendored Inter injected via
  `font_face_css()`.
- **Tables**: `save_tex`, `align_tex`, `table_pdf`, `save_table`.
