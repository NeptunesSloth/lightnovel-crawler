"""One look for the whole app: a printed manga page.

The Reader, Tools and Downloads pages each carry their own styles; this is
added after them, so the three share the same ink, paper, lettering and panel
frames. What it draws is plain geometry (dots, rules, frames), made here: no
picture or lettering of anyone's series.

- Ink ground, paper text; frames are drawn in the text colour, so the Reader's
  Light and Sepia choices turn the page into ink on paper.
- Headings are set in a heavy condensed face, as on a cover. Only faces that
  come with Windows, macOS and iOS: the app has to work with no connection.
- A card is a panel: a ruled frame with a hard shadow, no blur.
- Five shelves, each with its own colour and spine: light novels, manga,
  manhwa, manhua and anime.
- The action yellow is kept for the thing to press next.
"""

THEME_CSS = """
  /* ===== the shared look: a printed manga page (see server/theme.py) ===== */
  :root {
    /* the Reader's names */
    --bg: #0c0c0e; --bar: rgba(12, 12, 14, .9); --panel: #17171b; --raised: #232329;
    --line: #3a3942; --text: #f4efe4; --dim: #b3aebb; --faint: #8b8794;
    --lamp: #ffd23f; --lamp-ink: #14110a; --link: #9fd8ff;
    --good: #6fe0a8; --warn: #ffc15e; --bad: #ff7d73; --shade: rgba(0, 0, 0, .6);
    /* the Tools page's names for the same things */
    --ink: #0c0c0e; --shelf: #121215; --paper: #f4efe4; --lamp-deep: #e6b800;
    --leaf: #6fe0a8; --rose: #ff7ab6; --sky: #9fd8ff;
    /* shared */
    --display: "Bahnschrift", "Avenir Next Condensed", "DIN Condensed", "Arial Narrow", Impact, sans-serif;
    --serif: var(--display);
    --frame: var(--text, #f4efe4);
    --drop: rgba(0, 0, 0, .55);
    --s-novel: #e9c46a; --s-manga: #f4efe4; --s-manhwa: #4fd1c5; --s-manhua: #e5484d; --s-anime: #ff7ab6;
    --dots: radial-gradient(circle, currentColor 1.1px, transparent 1.4px);
  }
  body.t-light, body.t-sepia { --drop: rgba(40, 30, 20, .28); --lamp: #ffd23f; --lamp-ink: #14110a; }

  /* lettering */
  h1, h2, .brand, .shelf-title, #novel-title, #reader-title, .libcard h3, .pick-head h3 {
    font-family: var(--display); font-weight: 700; font-stretch: condensed; letter-spacing: .012em;
  }
  .pane > h2, .pane > details > summary.title, .wrap > h1 {
    font-size: 34px; line-height: 1.1; position: relative; padding-bottom: 12px; margin-bottom: 14px;
  }
  /* a strip of dot shading under a page's title, as under a chapter heading */
  .pane > h2::after, .wrap > h1::after {
    content: ""; position: absolute; left: 0; bottom: 0; width: 132px; height: 7px;
    color: var(--frame); background: var(--dots) 0 0 / 7px 7px; opacity: .8;
  }
  .libcard h3 { font-size: 20px; line-height: 1.2; }

  /* panels: a ruled frame and a hard shadow */
  .card, .pick-hero, .pick-basket, .where, .notice, button.pick-card {
    border: 2px solid var(--frame); border-radius: 3px; box-shadow: 5px 5px 0 var(--drop);
  }
  .card { background: var(--panel); margin-bottom: 16px; }
  #lib-list:not(.grid) .card.libcard { transition: transform .1s, box-shadow .1s; }
  #lib-list:not(.grid) .card.libcard:hover { transform: translate(-2px, -2px); box-shadow: 7px 7px 0 var(--drop); }
  .libcard .cover, #novel-cover, .pick-art, .pick-head .pick-art {
    border-radius: 2px; border: 2px solid var(--frame);
  }
  button.pick-card .pick-art { border: 0; border-bottom: 2px solid var(--frame); }

  /* buttons: square, with the same hard shadow on the one to press */
  button, a.back, select, input[type=text], input[type=number], input[type=password], textarea {
    border-radius: 3px;
  }
  button.primary, .pane button:not(.secondary):not(.go):not(.pick-card):not(.browse),
  .pick-go button:not(.secondary), .pick-basket button:not(.secondary) {
    background: var(--lamp); color: var(--lamp-ink, #14110a); font-weight: 700;
    border: 2px solid var(--lamp-ink, #14110a); box-shadow: 3px 3px 0 var(--frame);
  }
  button.primary:active, .pane button:not(.secondary):not(.go):not(.pick-card):active {
    transform: translate(2px, 2px); box-shadow: 1px 1px 0 var(--frame);
  }
  .badge, .chip, .pick-chips span, .pick-kinds button { border-radius: 2px; }
  :focus-visible { outline: 3px solid var(--lamp); outline-offset: 2px; }

  /* the menu and the top bar are the page's margin: ruled off, not boxed */
  .menu { border-right: 2px solid var(--frame); }
  .topbar { border-bottom: 2px solid var(--frame); }
  .menu button.go[aria-current="page"] { border-left: 4px solid var(--lamp); border-radius: 0; }

  /* ----- the five shelves ----- */
  /* each has its colour and a pattern of its own:
     light novel: the edges of pages; manga: dot shading, black on paper;
     manhwa: one long strip, panel after panel; manhua: a seal;
     anime: the holes down the edges of a film */
  .shelf-novel { --shelf-c: var(--s-novel);
    --motif: repeating-linear-gradient(0deg, rgba(20,17,10,.3) 0 1px, transparent 1px 5px); --motif-size: auto; }
  .shelf-manga { --shelf-c: var(--s-manga);
    --motif: radial-gradient(circle, #14110a 1.1px, transparent 1.4px); --motif-size: 6px 6px; }
  .shelf-manhwa { --shelf-c: var(--s-manhwa);
    --motif: repeating-linear-gradient(180deg, transparent 0 26px, rgba(20,17,10,.55) 26px 29px); --motif-size: auto; }
  .shelf-manhua { --shelf-c: var(--s-manhua); --motif: none; --motif-size: auto; }
  .shelf-anime { --shelf-c: var(--s-anime);
    --motif: radial-gradient(circle at 4px 6px, #14110a 2.2px, transparent 2.6px),
             radial-gradient(circle at 24px 6px, #14110a 2.2px, transparent 2.6px);
    --motif-size: 30px 12px;
    /* along a band: the holes run down both of its edges */
    --band: radial-gradient(circle at 6px 4px, #14110a 2px, transparent 2.4px),
            radial-gradient(circle at 6px calc(100% - 4px), #14110a 2px, transparent 2.4px);
    --band-size: 12px 100%; }
  .shelf-manhwa { --band: repeating-linear-gradient(90deg, transparent 0 30px, rgba(20,17,10,.55) 30px 33px); }
  .spine { position: absolute; display: flex; overflow: hidden; color: #14110a; pointer-events: none; }
  .spine b {
    font-family: var(--display); font-stretch: condensed; font-size: 12.5px; letter-spacing: .08em;
    white-space: nowrap; background-color: var(--shelf-c); position: relative;
  }
  .shelf-manhua .spine { color: #fff3e6; }
  .shelf-manhua .spine::after {
    content: ""; position: absolute; aspect-ratio: 1; border: 2px solid currentColor;
    box-shadow: inset 0 0 0 2px var(--shelf-c), inset 0 0 0 4px currentColor;
  }

  /* in a list: a spine down the card's edge, as on a shelf of volumes */
  #lib-list:not(.grid) .card.libcard[class*="shelf-"] { padding-left: 46px; }
  #lib-list:not(.grid) .spine {
    left: 0; top: 0; bottom: 0; width: 30px; align-items: center; justify-content: center;
    background-color: var(--shelf-c); background-image: var(--motif); background-size: var(--motif-size);
    border-right: 2px solid var(--frame);
  }
  #lib-list:not(.grid) .spine b { writing-mode: vertical-rl; transform: rotate(180deg); padding: 6px 1px; }
  #lib-list:not(.grid) .shelf-manhua .spine::after { left: 6px; right: 6px; bottom: 7px; }

  /* as covers: the frame is the cover's, and the shelf is a band across its
     foot, like the paper band round a book */
  #lib-list.grid .libcard { box-shadow: none; }
  #lib-list.grid .card.libcard:hover { transform: none; box-shadow: none; }
  #lib-list.grid .libcard .cover { border-radius: 2px; border: 2px solid var(--frame); box-shadow: 5px 5px 0 var(--drop); }
  #lib-list.grid .libcard:hover .cover { transform: translate(-2px, -2px); box-shadow: 8px 8px 0 var(--drop); }
  #lib-list.grid .spine { left: 0; right: 0; top: 0; aspect-ratio: 2 / 3; align-items: flex-end; }
  #lib-list.grid .libcard:hover .spine { transform: translate(-2px, -2px); transition: transform .18s ease; }
  #lib-list.grid .spine b {
    flex: 1; text-align: center; padding: 4px 0 3px; margin: 0 2px 2px;
    background-image: var(--band, var(--motif)); background-size: var(--band-size, var(--motif-size));
    border-top: 2px solid #14110a;
  }
  /* the name on a plate of the shelf's colour, clear of the pattern */
  .spine b span { background: var(--shelf-c); padding: 1px 7px; }
  #lib-list:not(.grid) .spine b span { padding: 7px 1px; }
  #lib-list.grid .shelf-manhua .spine::after { left: 9px; bottom: 7px; height: 13px; }
  .shelf-key { display: inline-block; width: 10px; height: 10px; margin-right: 6px; background: var(--shelf-c); border: 1px solid var(--frame); }

  /* Browse and pick uses the shelves' colours */
  .pick { --kind: var(--s-anime); }
  .pick[data-kind="manga"] { --kind: var(--s-manga); }
  .pick[data-kind="novels"] { --kind: var(--s-novel); }
  .pick-kinds button, .pick-chips span, #pick-list.tiles label { border-radius: 2px; }
  .pick-art .initial { font-family: var(--display); }
  .pick-art { background-image: var(--dots); background-size: 8px 8px; color: var(--line); }
  .pick-art .initial { color: var(--kind); opacity: .9; }

  @media (prefers-reduced-motion: reduce) { .card.libcard, button { transition: none; } }
"""

# The Downloads page names no colours of its own to restyle by: its few parts are restyled here.
DOWNLOADS_CSS = """
  body { background: var(--bg); color: var(--text); font-family: "Segoe UI Variable Text", "Segoe UI", system-ui, -apple-system, Roboto, sans-serif; }
  .sub, .bar-top label { color: var(--dim); }
  a.back { background: var(--raised); color: var(--text); border: 2px solid var(--frame); box-shadow: 3px 3px 0 var(--drop); }
  a.back:hover { background: var(--line); }
  .card { background: var(--panel); }
  .chip { background: var(--raised); color: var(--link); border: 1px solid var(--frame); }
  .chip.ok { background: transparent; color: var(--good); border-color: var(--good); }
  .chip.bad { background: transparent; color: var(--bad); border-color: var(--bad); }
  .chip.wait { background: transparent; color: var(--warn); border-color: var(--warn); }
  .chip.paused, .chip.queued { background: var(--raised); color: var(--dim); }
  /* progress is a bar of ink filling a ruled box */
  .progress { height: 10px; background: var(--raised); border: 1px solid var(--frame); border-radius: 0; }
  .progress > div, .progress .fill { background: var(--lamp); border-radius: 0; }
"""


# The look above was tried and turned down. It is kept for reference and is not
# applied: each page shows with its own styles, as before.
APPLIED = False


def themed(page: str, extra: str = "") -> str:
    """``page`` as it is; with the shared look added after its own styles when applied."""
    if not APPLIED:
        # the shelf marker on a library card belongs to that look: without it, not shown
        return page.replace("</style>", "  .spine { display: none; }\n</style>", 1)
    return page.replace("</style>", THEME_CSS + extra + "</style>", 1)
