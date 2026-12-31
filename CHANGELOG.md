# Changelog

The version is written down once, in `app.py`. From there it reaches the
opening screen, the startup banner, and the `/api/health` probe.

That probe is also how a second launch finds the copy already running, so it
doubles as the version check that matters in practice: a running server serves
the code it was started with, so editing Gloss and relaunching hands you the old
one without a word, and the new code looks like it did nothing. When the running
copy's version differs from the launching one, the terminal now says so and says
how to restart.

Versions are `major.minor.patch` — the patch number moves for fixes, the minor
for refinements, the major for a change in how the reader itself works.

## 1.5.2 — 2026-12-31

- **A page of three columns keeps its columns apart.** Science lets an abstract,
  or a figure and its caption, run across two of its three columns. The two
  columns under or over it were then read as one, line by line across both: a
  paragraph lost its opening lines and picked up a line from the column beside
  it, and the last line above a figure was joined to the caption below.
- **A caption beside its figure is one piece, and stays out of the paragraph
  above it.** Set in a narrow strip inside a column, every line of it was taken
  for the start of a new paragraph, and the first was joined to the unfinished
  sentence above. A caption that starts beside its figure and finishes beneath
  it at full width is also kept whole.
- **A paper whose small print outweighs its text is read.** In a short Nature
  Communications paper the Methods and references hold more characters than
  the article does, and the article's own type size was then discarded, so no
  paragraph of the text got a card.
- **Headings are recognized in fonts that do not say they are bold.** Nature's
  "Results" and "References", and the Journal of Climate's numbered headings,
  are in fonts with no bold flag, so cards carried no section and reference
  lists were offered for summary. A numbered list item with a bold term in it is
  no longer taken for a heading.
- **A section label starts at its heading.** On a page cut into stacked regions
  — a table above two columns, say — a heading partway down a column labelled
  the paragraphs above it as well, and one in the right-hand column could be
  missed. In one paper that marked the Methods as references.

## 1.5.1 — 2026-12-27

- **A paragraph that continues past a figure or table stays one paragraph.**
  Only the very next block of text was ever tried as its continuation. When a
  figure sat at the top of the next page, that was the figure's labels or
  caption, so each half of the paragraph got a card of its own. A continuation
  that starts with a capital or a number still gets its own card, since nothing
  tells it apart from a new paragraph.
- **Tables, captions and running heads no longer end up inside a sentence.**
  Text as wide as the column was joined on even when it was set in a different
  size.
- **A line with very wide word spacing no longer breaks up its paragraph.** The
  gaps were wide enough for each word to be taken for a line of its own, and so
  for the start of a new paragraph. Text copied from such a line also comes out
  in the right order.
- **A figure caption is one piece, starting at its label.** Where the label
  ("Fig. 2.") is set apart from the text, it was read after the caption's first
  line and cut the caption there. A caption, or any other full-width paragraph,
  also keeps its last line when that line is short.

## 1.5.0 — 2026-12-26

- **Old papers are cleaned up when Gloss starts.** Nothing in
  `~/.cache/gloss/` was ever removed. Now a paper unopened for 30 days has its
  page images and summaries deleted, which reopening it makes again, and its
  dragged-in PDF moved to the Trash rather than deleted, since that copy may be
  the only one left. PDFs in the Recent list stay, and one opened with the file
  chooser is never touched. Reopening was not recorded before this version, so
  the first cleanup counts a PDF's age from the day it was dragged in.

## 1.4.2 — 2026-12-26

- **A paragraph that runs through three columns stays one paragraph.** One
  that began in a right-hand column and filled the left-hand column of the next
  page was cut off there, so its ending got a card of its own, summarized as if
  it started mid-sentence.

## 1.4.1 — 2026-12-26

- **Clicking anywhere on a summary card now works.** Where a card overlapped
  the page, the page's invisible text layer took the click, so only the part
  of the card past the edge of the paper responded.

## 1.4.0 — 2026-12-24

- **A summary card highlights only when clicked.** Moving the pointer across
  the margin used to move the highlight with it; now the card and its
  paragraph light up on a click. Hovering over the page text works as before.

## 1.3.1 — 2026-12-24

- **Newer default models.** TAMU AI now defaults to `claude-sonnet-5-5`, and
  the Anthropic provider to `claude-sonnet-5-6`. A `GLOSS_MODEL` already set in
  `.env` still wins, so an existing setup changes only when that line does.
  Summaries are cached by model, so a paper opened again after switching is
  summarized afresh.

## 1.3.0 — 2026-11-20

- **Every summary card has an Explain button.** It opens the Question panel
  on a fresh conversation and asks for that note in more detail. The note goes
  in the question, and the paragraph it summarizes is sent with it as
  the passage in focus -- whole, even where a long paper's other passages are
  trimmed -- so the explanation is worked from the paragraph itself rather
  than from a rewording of the note.
- **A question now follows on from the ones before it.** Each question used to
  be answered as if it were the first, so "why?" or "what does that mean for
  the totals?" had nothing to refer to. The panel now sends the conversation
  so far with every question, and on a long paper the passages earlier
  answers cited go along too. Clear, an Explain button, or opening another
  paper starts a new conversation, and an answer still being written when
  that happens is dropped rather than landing in the new one.

## 1.2.0 — 2026-10-11

- **The Question panel has a Clear button.** Once a question was asked, its
  answer stayed in the panel for as long as the paper was open, with no way to
  start over short of closing the PDF. A Clear button now appears beside the
  close button as soon as there is something to clear, and empties the panel
  back to its opening hint.

## 1.1.1 — 2026-10-11

- **A PDF with a figure made of thousands of tiny images no longer takes
  minutes to open.** One page of a real paper stored its figure as 103,332
  image blocks, and every text line was tested against every one of them with
  pymupdf Rects -- 10 million intersections, 52 seconds for an 18-page paper.
  Opening now compares a line only with the images near it, in plain
  arithmetic: 4 seconds, with the same paragraphs found.

## 1.1.0 — 2026-08-22

- **The text on a page can now be selected and copied.** A page is a picture,
  so until now nothing on it could be. Gloss lays an invisible copy of the
  page's own words over the image, at the coordinates the glyphs occupy, and
  the selection you drag is over those -- the arrangement any PDF in a browser
  uses. Each page's words are fetched as the page comes near, the way its
  image is loaded, so a 200-page report costs what you read of it.
- **What lands on the clipboard is prose, not a column of fragments.** Copying
  out of a PDF usually hands over one line per line, hyphens and all. Every
  span here knows which paragraph and which line it came from, so a selection
  is put back together with the rule the extractor already uses: lines joined,
  a word split across a line break healed, a blank line between paragraphs.
  What you paste is what Gloss sent the model. Anything outside a paragraph --
  a heading, a table row -- keeps its line breaks, because running a table row
  together would be nonsense. A manuscript's line numbers are left out of the
  text layer altogether, so 24, 25, 26 never turn up threaded through a quote.
  Two things identify them, and neither would do alone: they share a right
  edge, and they count.
- **⌘C copies the whole paragraph under the pointer**, when nothing is
  selected -- the joined, dehyphenated text rather than the lines it happens
  to be set in. The passage flashes to say which one went.
- Under this, the transparent hit target over each paragraph is gone: the text
  layer now covers the page and would have swallowed the hover. Each page tests
  the pointer against its own paragraph rectangles instead, which is fewer
  elements than before, and the spans of a two-column page are put in reading
  order by column so a selection dragged down one column does not come back
  interleaved with the other.

## 1.0.2 — 2026-08-22

- **The summary cards sat a long way to the right of the text.** The margin
  column was placed against the edge of the widest page in the document, and
  every page is centred in that width -- so a paper carrying three landscape
  tables among 47 letter-size pages had all 131 of its cards pushed 162 px
  further right than the reading they annotate, with a leader line stretching
  across the gap to say so. Two things were being confused with each other: the
  edge of the paper and the end of the writing. Each page now reports where its
  ink actually stops, and the cards line up just past that -- on the middle
  page's column, so they stay in one straight line. A page whose text runs
  further right, and any card that comes to rest beside one, moves out far
  enough to keep off it; no card ever covers text.

## 1.0.1 — 2026-08-14

- **Every card in a Wiley paper was labelled "Abstract".** Wiley numbers its
  sections with a vertical bar padded by narrow no-break spaces — `3 | The
  Process of Scenario Planning` — and the extractor knew only the `3.` and `3)`
  forms. No heading after the abstract was recognized, so the running label
  never advanced and all 154 paragraphs of one paper claimed to be in its
  abstract. Nothing else was wrong with them, which is why it went unnoticed:
  the paragraphs, their positions and their notes were all correct, and only the
  section each one named was false — including in the prompt, where the wrong
  section is context the model is told to trust. Bars and spaced dashes now
  count as section numbering alongside periods and parens.
- **A section title that wrapped was cut off at the line break.** Only a
  heading's first line carries the number that identifies it, so the rest was
  discarded and the label read "2 | The Construction and Characteristics of".
  A heading now takes in the lines set directly beneath it in its own style.

Known gap, unchanged: a manuscript free to name its own sections — headings
that are neither a standard section word nor numbered — still has no heading
the extractor can recognize, and its cards all carry the first one found.

## 1.0 — 2026-08-12

First release.

Opens a PDF, recovers its paragraphs with their positions on the page, and
writes a note in the margin for each one, with the whole document as context.
Questions about the open document are answered from its text, with links back to
the passages the answer came from. Nothing leaves the machine but the paragraph
text sent to the configured model — and with a local provider, not even that.

Fixes that landed on the way here, each found on a real paper:

- **Elsevier papers produced no summaries at all.** Elsevier justifies text by
  stretching the spaces rather than the words, storing each stretched space as
  its own span at a larger font size than the words around it. Sizing a line by
  all of its spans sized it by its whitespace, so every line containing a space
  — the prose, all of it — missed the body size and was dropped as furniture.
  What survived was table cells and lone citations, enough of them that nothing
  reported the document as unreadable. Lines are now sized by their glyphs.
- **Launching twice started a second server.** Both worked, but each kept its
  own documents and summaries, so a paper opened in both windows was extracted
  and summarized twice over and half the margin notes arrived in a window that
  had been abandoned. A second launch now returns to the copy already running.
- **Summaries vanished when the zoom changed.** They stay on screen.
- **Recent documents** are capped at five.
